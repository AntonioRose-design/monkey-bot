"""Monkey Bot API for account registry and activity logging."""
from datetime import datetime, timezone, timedelta
import asyncio
import hashlib
import json
import secrets
import socket
import shlex
import threading
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
import hmac
import os
import logging
import re
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlite3 import IntegrityError
from .database import connect, database_path, initialize_database
from .maintenance import reconcile_stale_instances
from .automation import router as automation_router, CATALOG, canonical_routine_key, routine_order_for_profile
from .emulator_scanner import (
    WINDOWS_ONLY, LINUX_HOST, scan_host_emulators, scan_host_emulators_with_status, connect_adb_device,
    launch_emulator_instance, launch_ant_legion_for_emulator,
    find_adb_for_console, resolve_ldplayer_adb_serial, probe_monkey_emulator,
)
from . import monkey_emulator_manager
from .process_utils import run_hidden
from .network_guard import refresh_direct_pc_states
from .execution_logs import record_execution_log, get_execution_logs
from .log_files import (
    configure_file_logging, flush_file_logging, log_file_status,
    tail_log_records,
)
from .telemetry import recent_routine_runs, routine_stats
from .diagnostics import (
    build_diagnostics_bundle, collect_failure_artifacts, first_run_health,
    redact_text,
)
from .auto_harvester import AutoHarvester
from .rotation_scheduler import rotation_scheduler
from .self_healing_auto import AutoAdbHealer, auto_heal_enabled, auto_heal_interval
from .self_healing_repair import read_self_heal_audit, repair_adb_target
from .beta_auth import is_compromised_beta_access_key, resolve_beta_access_key, router as beta_auth_router, is_authorized_bearer, _is_local_guest_request
from .character_switcher import CharacterSwitcher, character_key, summarize_scan_roster
from .commander_intent import router as commander_intent_router
from .event_intelligence import router as event_intelligence_router
from .fleet_command import router as fleet_command_router
from .fleet_canonical import (
    canonical_fleet, is_canonical, is_disk_backed, is_named_ldplayer9,
    ldplayer_slot,
)
from .protected_slots import (
    PROTECTED_CODE, PROTECTED_MESSAGE, bots_on_label, display_name,
    is_protected_character, is_protected_instance,
)
from .scan_delivery import router as scan_delivery_router
from .remote_gateway import (
    router as remote_gateway_router, configured_remote_agent, set_active_remote_agent, stop_configured_agent,
)
from .universe_vpn import router as universe_vpn_router, start_vpn_reconnect_monitor, stop_vpn_reconnect_monitor
from .version import APP_VERSION, VISION_LABEL, VISION_VERSION
from .build_info import resolve_build_info

# Vision and OCR are optional at API boot. A missing native/image wheel must
# disable only the affected intelligence routes, never the local login API.
try:
    from .ui_brain import router as ui_brain_router
    from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan
except ImportError as exc:
    logging.getLogger(__name__).warning("UI Brain unavailable; continuing without vision routes: %s", exc)
    ui_brain_router = None
    _capture_instance = _screen_from_bytes = _ocr_scan = None

try:
    from .vision_intelligence_v3 import router as vision_intelligence_v3_router, vision_v3
except ImportError as exc:
    logging.getLogger(__name__).warning("Vision Intelligence v3 unavailable: %s", exc)
    vision_intelligence_v3_router = vision_v3 = None

try:
    from .vision_intelligence_v4 import router as vision_intelligence_v4_router, vision_intelligence_v4
except ImportError as exc:
    logging.getLogger(__name__).warning("Vision Intelligence v4 unavailable: %s", exc)
    vision_intelligence_v4_router = vision_intelligence_v4 = None

try:
    from .vision_intelligence_v5 import router as vision_intelligence_v5_router
except ImportError as exc:
    logging.getLogger(__name__).warning("Vision Intelligence v5 unavailable: %s", exc)
    vision_intelligence_v5_router = None

try:
    from .vision_verifier import router as vision_verifier_router
except ImportError as exc:
    logging.getLogger(__name__).warning("Vision verifier unavailable: %s", exc)
    vision_verifier_router = None

try:
    from .vision_intelligence_v7 import router as vision_intelligence_v7_router
    from .vlm_fallback import router as vlm_fallback_router
    from .tactical_brain import router as tactical_brain_router
    from .threat_guard import router as threat_guard_router
    from .event_mapper import router as event_mapper_router
except ImportError as exc:
    logging.getLogger(__name__).warning("Vision Intelligence 7.0 unavailable: %s", exc)
    vision_intelligence_v7_router = vlm_fallback_router = tactical_brain_router = None
    threat_guard_router = event_mapper_router = None


_STARTUP_DISCOVERY_ATTEMPTED = False
_REDISCOVERY_LOCK = threading.Lock()
_REDISCOVERY_LAST_ATTEMPT = 0.0
_REDISCOVERY_RUNNING = False
_FRAME_CAPTURE_TIMES: dict[str, float] = {}
_FRAME_CAPTURE_LOCK = threading.Lock()
harvester = AutoHarvester()
# Stop is idempotent per instance: concurrent/duplicate Stop Bot and
# Emulator Stop calls serialize on one re-entrant lock so the transition
# (and its single log event) happens exactly once.
_STOP_LOCKS: dict[str, threading.RLock] = {}
_STOP_LOCKS_GUARD = threading.Lock()


def _stop_lock(instance_id: str) -> threading.RLock:
    key = str(instance_id)
    with _STOP_LOCKS_GUARD:
        lock = _STOP_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STOP_LOCKS[key] = lock
        return lock


def _has_character_roster(db, instance_id: str) -> bool:
    return bool(db.execute(
        "SELECT 1 FROM instance_characters WHERE instance_id=? LIMIT 1",
        (instance_id,)).fetchone())
_DESKTOP_AUTH_FILE = Path(__file__).resolve().parents[1] / "data" / "desktop_auth.json"
_RUNTIME_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def _load_runtime_dotenv() -> None:
    """Load .env for direct Uvicorn starts without overriding process settings."""
    try:
        lines = Path(_RUNTIME_ENV_FILE).read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except OSError as exc:
        logging.getLogger(__name__).warning("Could not read runtime .env file: %s", exc)
        lines = []
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value.startswith("export "):
            value = value[7:].lstrip()
        key, separator, raw_value = value.partition("=")
        key = key.strip()
        if not separator or not key or not (key[0].isalpha() or key[0] == "_"):
            continue
        if not all(char.isalnum() or char == "_" for char in key):
            continue
        if os.environ.get(key, "").strip():
            continue
        try:
            parts = shlex.split(raw_value.strip(), comments=True, posix=True)
            parsed_value = " ".join(parts)
        except ValueError:
            parsed_value = raw_value.strip().strip("\\\"'")
        if parsed_value:
            os.environ[key] = parsed_value


DEFAULT_DISCORD_REDIRECT_URI = "http://localhost:8000/api/auth/discord/callback"


def _configure_discord_redirect_uri() -> str:
    """Return the exact registered Discord callback; desktop defaults to localhost:8000."""
    configured = os.getenv("DISCORD_REDIRECT_URI", "").strip()
    if not configured:
        configured = DEFAULT_DISCORD_REDIRECT_URI
        os.environ["DISCORD_REDIRECT_URI"] = configured
    return configured


def _bootstrap_desktop_auth() -> dict[str, str]:
    """Ensure local API auth works even when Uvicorn is launched without a .env file."""
    auth_path = Path(_DESKTOP_AUTH_FILE)
    data_dir = auth_path.parent
    data_dir.mkdir(parents=True, exist_ok=True)
    stored: dict[str, object] = {}
    try:
        loaded = json.loads(auth_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            stored = loaded
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as exc:
        logging.getLogger(__name__).warning(
            "Local desktop auth file could not be read; regenerating auth values: %s", exc
        )

    session_secret = (
        os.getenv("MONKEY_BOT_SESSION_SECRET", "").strip()
        or str(stored.get("MONKEY_BOT_SESSION_SECRET", "") or "").strip()
        or secrets.token_urlsafe(48)
    )
    env_beta_access_key = os.getenv("MONKEY_BOT_BETA_ACCESS_KEY", "").strip()
    stored_beta_access_key = str(stored.get("MONKEY_BOT_BETA_ACCESS_KEY", "") or "").strip()
    if is_compromised_beta_access_key(env_beta_access_key) or is_compromised_beta_access_key(
        stored_beta_access_key
    ):
        logging.getLogger(__name__).warning(
            "Configured beta access key matches the compromised former default; "
            "rotating to a fresh per-install key. Update any environment or "
            "external copy of the old key."
        )
    # No hardcoded default: reuse a configured/stored key, otherwise
    # generate a per-install key and persist it below.
    beta_access_key = resolve_beta_access_key(env_beta_access_key, stored_beta_access_key)
    credentials = {
        "MONKEY_BOT_SESSION_SECRET": session_secret,
        "MONKEY_BOT_BETA_ACCESS_KEY": beta_access_key,
    }
    os.environ.update(credentials)

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=data_dir,
            prefix=".desktop-auth-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump({"version": 1, **credentials}, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, auth_path)
        try:
            os.chmod(auth_path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise RuntimeError(
            f"Could not persist local authentication credentials in {auth_path}: {exc}"
        ) from exc
    return credentials


class UTF8StaticFiles(StaticFiles):
    """Serve static HTML and JavaScript with an explicit UTF-8 charset."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        content_type = response.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        javascript_path = path.lower().endswith((".js", ".mjs", ".cjs"))
        javascript_type = media_type in {"text/javascript", "application/javascript"}
        # CSS, the PWA manifest, and JSON data (What's New) are part of the
        # same UI build as the HTML/JS: revalidate them too, or a hard
        # reload still pairs the new page with a stale stylesheet.
        text_asset_path = path.lower().endswith(
            (".css", ".webmanifest", ".json")
        )
        text_asset_type = media_type in {
            "text/css",
            "application/manifest+json",
            "application/json",
        }
        if (
            media_type == "text/html"
            or javascript_path
            or javascript_type
            or text_asset_path
            or text_asset_type
        ):
            if not media_type and javascript_path:
                media_type = "application/javascript"
            if media_type:
                response.headers["content-type"] = f"{media_type}; charset=utf-8"
            # Local server, cheap revalidation: after a pull the webview
            # must never pair fresh (no-store) HTML with stale cached JS
            # (identity/telemetry) -- that mix looks like a half-applied
            # redesign and needed Ctrl+F5 to clear. ETag still 304s.
            response.headers["cache-control"] = "no-cache"
        return response


app = FastAPI(title='Monkey Bot API', version=APP_VERSION)

_AUTO_SETUP_JOBS: dict[str, dict[str, Any]] = {}
_AUTO_SETUP_LOCK = threading.Lock()

_REMOTE_GATEWAY_AGENT = None
_REMOTE_GATEWAY_AGENT_TASK: asyncio.Task | None = None


@app.on_event("startup")
async def _start_remote_gateway_agent() -> None:
    """Start the outbound WSS connector only when explicitly enabled."""
    global _REMOTE_GATEWAY_AGENT, _REMOTE_GATEWAY_AGENT_TASK
    try:
        _REMOTE_GATEWAY_AGENT = configured_remote_agent()
        set_active_remote_agent(_REMOTE_GATEWAY_AGENT)
        if _REMOTE_GATEWAY_AGENT is not None:
            _REMOTE_GATEWAY_AGENT_TASK = asyncio.create_task(
                _REMOTE_GATEWAY_AGENT.run_forever(),
                name="monkeybot-remote-gateway-agent",
            )
    except Exception:
        logging.exception("Remote gateway agent configuration is invalid; remote relay remains disabled.")

    try:
        start_vpn_reconnect_monitor()
    except Exception:
        logging.exception("Per-nest VPN reconnect monitor could not start; configured kill-switches remain unchanged.")


@app.on_event("shutdown")
async def _stop_remote_gateway_agent() -> None:
    global _REMOTE_GATEWAY_AGENT, _REMOTE_GATEWAY_AGENT_TASK
    if _REMOTE_GATEWAY_AGENT is not None:
        _REMOTE_GATEWAY_AGENT.stop()
    if _REMOTE_GATEWAY_AGENT_TASK is not None:
        _REMOTE_GATEWAY_AGENT_TASK.cancel()
        try:
            await _REMOTE_GATEWAY_AGENT_TASK
        except asyncio.CancelledError:
            pass
    _REMOTE_GATEWAY_AGENT = None
    _REMOTE_GATEWAY_AGENT_TASK = None
    await stop_configured_agent()
    set_active_remote_agent(None)
    stop_vpn_reconnect_monitor()


def _set_auto_setup_job(job_id: str, **updates: Any) -> None:
    with _AUTO_SETUP_LOCK:
        current = _AUTO_SETUP_JOBS.get(job_id)
        if current is None:
            return
        log_message = updates.get("message")
        log_stage = updates.get("stage", current.get("stage"))
        log_progress = updates.get("progress", current.get("progress"))
        current.update(updates)
        current["updated_at"] = now()
        if log_message:
            logs = current.setdefault("logs", [])
            entry = {"at": current["updated_at"], "stage": log_stage,
                     "progress": log_progress, "message": str(log_message)[:700]}
            if not logs or any(logs[-1].get(key) != entry.get(key)
                               for key in ("stage", "progress", "message")):
                logs.append(entry)
                del logs[:-300]


def _run_auto_setup_job(job_id: str, finalize: bool, api_token: str) -> None:
    _set_auto_setup_job(
        job_id, state="running", stage="starting", progress=2,
        message="Starting the local QEMU and Android provisioning pipeline.",
    )

    def report(stage: str, progress: int, message: str) -> None:
        _set_auto_setup_job(job_id, state="running", stage=stage,
                            progress=max(0, min(99, int(progress))), message=str(message)[:400])

    try:
        result = monkey_emulator_manager.auto_provision_all(
            finalize=finalize, progress_callback=report, api_token=api_token
        )
        completed = bool(result.get("success"))
        stage_name = str(result.get("stage") or "complete")
        _stage_next_steps = {
            "android_base_ready": "Open MonkeyEmu-01, sign in to Google Play yourself and install Ant Legion (com.global.antgame) from the official store, then click 1-Click Auto-Setup again to verify it. MonkeyBot does not transfer APKs.",
            "android_boot_not_verified": "Android did not pass ADB boot verification. Click 1-Click Auto-Setup again to retry the boot check; no installed marker was written.",
            "game_not_verified": "Android booted but Ant Legion was not verified in the guest. Install/update it from the official Google Play Store inside MonkeyEmu-01, then click 1-Click Auto-Setup again.",
            "ready": "MonkeyEmu-01 is verified. Create or start your nest from Your instances.",
        }
        next_step = str(result.get("next_step") or _stage_next_steps.get(stage_name) or
                        ("MonkeyEmu-01 is ready." if completed else
                         "Click 1-Click Auto-Setup again to continue from stage '" + stage_name + "'."))
        message = str(result.get("message") or
                      ("Runtime verified. Host heartbeat enrollment result is available." if completed
                       else next_step))
        result = {**result, "message": message, "next_step": next_step}
        _set_auto_setup_job(
            job_id, state="completed" if completed else "needs_action",
            stage=stage_name,
            progress=100 if completed else min(99, int(_AUTO_SETUP_JOBS.get(job_id, {}).get("progress") or 0)),
            message=message[:400], next_step=next_step[:400],
            result=result,
        )
    except (ValueError, FileNotFoundError, TimeoutError, RuntimeError) as exc:
        _set_auto_setup_job(
            job_id, state="failed", stage="error",
            progress=min(99, int(_AUTO_SETUP_JOBS.get(job_id, {}).get("progress") or 0)),
            message=str(exc)[:700], error=str(exc)[:700], error_type=type(exc).__name__,
        )
    except Exception as exc:
        logging.exception("Unexpected Monkey Emulator Auto-Setup failure")
        _set_auto_setup_job(
            job_id, state="failed", stage="error",
            progress=min(99, int(_AUTO_SETUP_JOBS.get(job_id, {}).get("progress") or 0)),
            message="Unexpected setup failure. See the local MonkeyBot logs for details.",
            error=f"{type(exc).__name__}: {str(exc)[:500]}",
            error_type=type(exc).__name__,
        )
app.include_router(automation_router)
app.include_router(ui_brain_router)
app.include_router(beta_auth_router)
app.include_router(commander_intent_router)
app.include_router(event_intelligence_router)
app.include_router(fleet_command_router)
app.include_router(scan_delivery_router)
app.include_router(remote_gateway_router)
app.include_router(universe_vpn_router)
for _optional_router in (
    ui_brain_router,
    vision_intelligence_v3_router,
    vision_intelligence_v4_router,
    vision_intelligence_v5_router,
    vision_verifier_router,
    vision_intelligence_v7_router,
    vlm_fallback_router,
    tactical_brain_router,
    threat_guard_router,
    event_mapper_router,
):
    if _optional_router is not None:
        app.include_router(_optional_router)


class RoutineRecordingTap(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    x: int = Field(ge=0, le=10000)
    y: int = Field(ge=0, le=10000)
    wait_ms: int = Field(default=900, ge=100, le=10000)


@app.get("/api/routines/{routine_id}/recording")
def get_routine_recording(routine_id: str):
    from .visual_routine_recorder import get_recording
    routine_id = canonical_routine_key(routine_id)
    if routine_id not in CATALOG:
        raise HTTPException(404, "Unknown routine slot.")
    return {"routine_id": routine_id, "recording": get_recording(routine_id)}


@app.post("/api/routines/{routine_id}/recording")
def record_routine_tap(routine_id: str, payload: RoutineRecordingTap):
    """Capture a user-directed preview tap as a before/after verified visual step."""
    routine_id = canonical_routine_key(routine_id)
    if routine_id not in CATALOG:
        raise HTTPException(404, "Unknown routine slot.")
    from .visual_routine_recorder import PROTECTED_RECORDING_ROUTINES
    if routine_id in PROTECTED_RECORDING_ROUTINES:
        raise HTTPException(
            403, "Recording blocked: this routine is protected from "
            "unattended visual recording and replay by its "
            "confirmation/inventory-only policy.")
    if any(item is None for item in (_capture_instance, _screen_from_bytes, _ocr_scan)):
        raise HTTPException(503, "Live ADB capture/OCR is unavailable.")
    from .universal_game_signals import detect_notification_badges, detect_action_buttons
    from .visual_routine_recorder import append_step
    try:
        adb_path, serial, before_raw = _capture_instance(payload.instance_id)
        before = _screen_from_bytes(before_raw)
        width, height = before.size
        if payload.x >= width or payload.y >= height:
            raise HTTPException(422, "Tap coordinates are outside the current screen.")
        def crop_ocr(crop):
            _regions, text, _status = _ocr_scan(crop)
            return text
        buttons = detect_action_buttons(before, ocr=crop_ocr)
        containing = [b for b in buttons if b["left"] <= payload.x <= b["left"]+b["width"]
                      and b["top"] <= payload.y <= b["top"]+b["height"]]
        if any(not b.get("cost_safe") for b in containing):
            raise HTTPException(409, "Recording blocked: the tapped button contains purchase/currency cost evidence.")
        serial_text = str(serial).strip()
        result = run_hidden([str(adb_path), "-s", serial_text, "shell", "input", "tap",
                             str(payload.x), str(payload.y)],
                            capture_output=True, text=True, timeout=8, check=False)
        if result.returncode != 0:
            raise RuntimeError("ADB rejected the requested preview tap.")
        time.sleep(payload.wait_ms / 1000)
        _adb2, _serial2, after_raw = _capture_instance(payload.instance_id)
        after = _screen_from_bytes(after_raw)
        evidence = {
            "action_button_present": bool(containing),
            "action_button_kind": containing[0]["kind"] if containing else None,
            "badge_present": bool(detect_notification_badges(before)),
            "badge_kinds": sorted({b["kind"] for b in detect_notification_badges(before)}),
            "button_cost_safe": all(b.get("cost_safe") for b in containing),
        }
        step = append_step(routine_id, before, after, payload.x, payload.y,
                           wait_ms=payload.wait_ms, signal_evidence=evidence)
        return {"ok": True, "routine_id": routine_id, "step": step,
                "step_count": len((get_routine_recording(routine_id).get("recording") or {}).get("steps", []))}
    except HTTPException:
        raise
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(400, str(exc)[:300]) from exc


@app.delete("/api/routines/{routine_id}/recording")
def remove_routine_recording(routine_id: str):
    from .visual_routine_recorder import delete_recording
    routine_id = canonical_routine_key(routine_id)
    if routine_id not in CATALOG:
        raise HTTPException(404, "Unknown routine slot.")
    return {"ok": delete_recording(routine_id), "routine_id": routine_id}



@app.get('/api/vision-intelligence/live')
def get_live_vision_hud(instance_id: str):
    """Classify the current mirror frame and advance temporal telemetry from that same frame."""
    if any(item is None for item in (_capture_instance, _screen_from_bytes, _ocr_scan, vision_intelligence_v4, vision_v3)):
        raise HTTPException(503, "Vision dependencies are unavailable; the local API is still running.")
    try:
        _adb_path, _serial, raw = _capture_instance(instance_id)
        image = _screen_from_bytes(raw)
        regions, screen_text, _ocr_status = _ocr_scan(image)
        threat_result = None
        try:
            from .threat_guard import handle_threat, _load_profiles
            from .vision_detectors import detect_incoming_attack_border, detect_red_dots
            from .runtime_worker import _pause_outbound_for_emergency
            profile = (_load_profiles().get(str(instance_id)) or {})
            edge_alert = detect_incoming_attack_border(image).get("alert")
            top_left_alert = any(
                float(dot.get("left", 0)) + float(dot.get("width", 0)) / 2 <= image.width * 0.28
                and float(dot.get("top", 0)) + float(dot.get("height", 0)) / 2 <= image.height * 0.28
                for dot in detect_red_dots(image)
            )
            alert_words = ("incoming scout", "scouted", "rally incoming", "rally against you", "under attack", "incoming attack", "attack warning")
            threat_result = handle_threat(
                str(instance_id), str(screen_text or ""), profile,
                edge_flash=bool(edge_alert),
                alert_indicator=top_left_alert or any(word in str(screen_text or "").casefold() for word in alert_words),
                pause_routines=lambda target: _pause_outbound_for_emergency(
                    target, "Vision Intelligence 7.0 Threat Guard confirmed an incoming threat."
                ),
            )
        except Exception as exc:
            logging.getLogger(__name__).warning("Vision 7.0 live threat monitor skipped: %s", str(exc)[:180])
        classified = vision_intelligence_v4.classify(instance_id, image, regions, screen_text)
        confidence = float(classified.get('confidence') or 0.0)
        temporal = vision_v3.observe_frame(
            instance_id, image, regions, screen_text,
            screen_state=str(classified.get('scene') or 'unknown'),
            confidence=confidence, active=True,
        )
        return {
            'instance_id': instance_id,
            'scene': classified.get('scene') or 'unknown',
            'scene_confidence': confidence,
            'scene_confidence_pct': round(confidence * 100.0, 1),
            'active_screen_state': temporal.get('active_screen_state') or classified.get('scene') or 'unknown',
            'temporal_state': temporal.get('temporal_state') or 'Stable',
            'last_verified_action': temporal.get('last_verified_action') or 'No verified action yet',
            'vision7_threat': threat_result,
            'captured_at': datetime.now(timezone.utc).isoformat(),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Live Vision HUD refresh failed: {str(exc)[:180]}") from exc

@app.middleware('http')
async def require_api_token(request: Request, call_next):
    # Keep health public for uptime checks; protect all data APIs and API docs.
    # Instance heartbeats use their own per-instance credential, not the admin token.
    instance_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/instances/') and
        (request.url.path.endswith('/heartbeat') or
         request.url.path.endswith('/runtime-heartbeat') or
         (request.method == 'POST' and request.url.path.endswith('/screen')) or
         (request.method == 'POST' and request.url.path.endswith('/network-health'))))
    host_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/hosts/') and
        request.url.path.endswith(('/heartbeat', '/metrics', '/alerts')))
    # Per-instance event ingestion authenticates against the instance heartbeat
    # credential inside the route; read/clear operations remain admin-token only.
    instance_log_event = request.method == 'POST' and request.url.path == '/api/logs'
    protected = (request.url.path.startswith('/api/') and
        request.url.path not in {'/api/health'} and
        not instance_heartbeat and not host_heartbeat and not instance_log_event) or request.url.path in {
        '/docs', '/redoc', '/openapi.json'
    }
    public_auth_paths = {
        '/api/auth/options', '/api/auth/beta', '/api/auth/beta-key',
        '/api/auth/guest', '/api/auth/discord/start', '/api/auth/discord/login',
        '/api/auth/discord/callback', '/api/auth/verify', '/api/desktop/build', '/api/build-info', '/api/universe/launch-desktop', '/api/remote/session',
    }
    if request.url.path in public_auth_paths:
        protected = False
    # Host enrollment authenticates with the relay operator session inside
    # the route itself; the MonkeyBot bearer middleware must not block it,
    # or Save & Test / Connect can never enroll against a relay running
    # this same app (the operator session is not a MonkeyBot session).
    if request.method == 'POST' and request.url.path == '/api/remote/hosts':
        protected = False
    # Desktop scan-all delivery: loopback only. The route saves the bundle
    # locally and forwards with the enrolled relay host credential, which
    # AccountMaster verifies server-side; an expired desktop session must
    # not silently break the scan press (Beard 2026-12-25).
    if request.method == 'POST' and request.url.path == '/api/scan-report':
        client_host = str(getattr(getattr(request, 'client', None), 'host', '') or '')
        if client_host in {'127.0.0.1', '::1', 'localhost'}:
            protected = False
    if protected:
        configured_token = os.getenv('MONKEY_BOT_API_TOKEN', '')
        supplied = request.headers.get('authorization', '')
        bearer = supplied[7:].strip() if supplied.lower().startswith('bearer ') else ''
        if not bearer:
            bearer = request.cookies.get('monkeybot_session', '')
        # Browser <img> elements cannot attach Authorization headers. Permit the
        # same session token as a query parameter only for the two read-only PNG
        # delivery routes; all other API routes remain header/cookie authenticated.
        if not bearer and (request.url.path == '/api/harvest/image' or request.url.path.startswith('/api/harvester/media/')):
            bearer = request.query_params.get('token', '')
        if not is_authorized_bearer(bearer, configured_token):
            if not configured_token and not os.getenv('MONKEY_BOT_SESSION_SECRET') and not os.getenv('MONKEY_BOT_BETA_ACCESS_KEY') and not os.getenv('DISCORD_CLIENT_SECRET'):
                return JSONResponse(
                    status_code=503,
                    content={'detail': 'Authentication is not configured. Set MONKEY_BOT_SESSION_SECRET and a beta access key or Discord OAuth credentials.'}
                )
            return JSONResponse(status_code=401, content={'detail': 'Missing, invalid, or expired MonkeyBot session'})
    return await call_next(request)

# CORS must wrap the token middleware so browser OPTIONS preflights are answered
# before bearer-token validation. Origins are exact matches, never wildcards.
DEFAULT_CORS_ORIGINS = (
    'https://pages.dev',
    'https://ant-legion-multiverse.pages.dev',
    'http://localhost:5173',
)

def configured_cors_origins():
    override = os.getenv('MONKEY_BOT_CORS_ORIGINS', '').strip()
    if not override:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip().rstrip('/') for origin in override.split(',') if origin.strip()]
    if not origins or '*' in origins:
        raise RuntimeError('MONKEY_BOT_CORS_ORIGINS must contain exact origins; wildcard origins are not allowed.')
    return origins

_desktop_mode = os.getenv('MONKEY_BOT_DESKTOP', '').strip() == '1'
# Localhost and IPv4 loopback are distinct browser origins. Both are valid
# local desktop hosts for authentication; hosted origins remain HTTPS-only.
_local_cors_regex = r'https?://(?:localhost|127\.0\.0\.1)(?::\d+)?'
_hosted_cors_regex = r'https://(?:(?:[a-z0-9-]+\.)?pages\.dev|(?:[a-z0-9-]+\.)+ant-legion-multiverse\.pages\.dev|[a-z0-9-]+\.trycloudflare\.com)'
_allowed_cors_origin_regex = rf'^(?:{_local_cors_regex}|{_hosted_cors_regex})\Z'
app.add_middleware(
    CORSMiddleware,
    allow_origins=[] if _desktop_mode else configured_cors_origins(),
    allow_origin_regex=_allowed_cors_origin_regex,
    allow_credentials=False,
    allow_private_network=True,
    allow_methods=['GET', 'POST', 'PATCH', 'PUT', 'DELETE', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type', 'Bypass-Tunnel-Reminder', 'X-Content-SHA256', 'X-File-Name'],
    max_age=600,
)

@app.middleware('http')
async def pair_private_network_permission_with_allowed_origin(request: Request, call_next):
    """Expose PNA permission only when the CORS layer approved the exact origin."""
    response = await call_next(request)
    if request.method == 'OPTIONS' and request.headers.get('access-control-request-private-network', '').strip().lower() == 'true':
        if response.headers.get('access-control-allow-origin'):
            response.headers['Access-Control-Allow-Private-Network'] = 'true'
        else:
            try:
                del response.headers['Access-Control-Allow-Private-Network']
            except KeyError:
                pass
    return response

@app.on_event('startup')
def startup():
    global _STARTUP_DISCOVERY_ATTEMPTED
    _load_runtime_dotenv()
    # Rotating structured log file (redacted before writing); failure to
    # open it must never block startup -- status lands in diagnostics.
    configure_file_logging()
    logging.getLogger(__name__).info(
        "MonkeyBot API starting; structured log files %s",
        "enabled" if log_file_status()["enabled"] else "disabled")
    _configure_discord_redirect_uri()
    _bootstrap_desktop_auth()
    initialize_database()
    # Discovery is best-effort and runs once per server process. TestClient can
    # start the same app repeatedly inside one test process; rescanning Windows
    # install roots on every client startup would be wasteful.
    if (WINDOWS_ONLY or LINUX_HOST) and not _STARTUP_DISCOVERY_ATTEMPTED:
        _STARTUP_DISCOVERY_ATTEMPTED = True
        try:
            discover_and_register_instances()
        except Exception:
            logging.getLogger(__name__).exception("Startup emulator discovery failed")


@app.on_event('startup')
async def start_automation_scheduler():
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return
    from .runtime_worker import scheduler_loop
    app.state.automation_scheduler_task = asyncio.create_task(scheduler_loop())


async def _run_ant_legion_update_check_once():
    """Run one opt-in version/OCR update check; disabled settings perform no package scan."""
    host_status = await asyncio.to_thread(probe_monkey_emulator)
    settings = host_status.get("ant_legion_update_settings") or {}
    if not bool(settings.get("auto_update_enabled")):
        return {"success": True, "skipped": True, "reason": "auto_update_disabled"}

    vision_required = False
    running = next((item for item in (host_status.get("instances") or [])
                    if item.get("running") and item.get("id")), None)
    if running:
        try:
            from .vision_intelligence_v5 import detect_ant_legion_update_required
            detection = await asyncio.to_thread(
                detect_ant_legion_update_required, str(running["id"])
            )
            vision_required = bool(detection.get("detected"))
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Ant Legion Vision update check failed: %s", str(exc)[:300]
            )

    if vision_required:
        return await asyncio.to_thread(
            monkey_emulator_manager.run_cli,
            "sync-game-update", "--vision-update-required", timeout=7200,
        )
    return await asyncio.to_thread(
        monkey_emulator_manager.run_cli, "sync-game-update", timeout=7200
    )


async def _ant_legion_update_monitor_loop():
    """Poll the opt-in version and Vision update checks on a bounded interval."""
    try:
        interval = int(os.getenv("ANT_LEGION_UPDATE_POLL_SECONDS", "900"))
    except (TypeError, ValueError):
        interval = 900
    interval = max(60, min(interval, 86400))
    while True:
        await asyncio.sleep(interval)
        # Shield the in-flight check: shutdown cancellation must wait for
        # its worker thread (and any DB handle it holds) to finish instead
        # of abandoning it -- an orphaned handle blocks Windows cleanup.
        check = asyncio.ensure_future(_run_ant_legion_update_check_once())
        try:
            await asyncio.shield(check)
        except asyncio.CancelledError:
            try:
                await check
            except Exception:
                logging.getLogger(__name__).warning("Ant Legion background update check failed during shutdown")
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning("Ant Legion background update check failed: %s", str(exc)[:400])


@app.on_event('startup')
async def start_ant_legion_update_monitor():
    if os.getenv("ANT_LEGION_UPDATE_MONITOR", "1").strip().lower() in {"0", "false", "off", "no"}:
        return
    app.state.ant_legion_update_task = asyncio.create_task(_ant_legion_update_monitor_loop())


@app.on_event('shutdown')
async def stop_ant_legion_update_monitor():
    task = getattr(app.state, "ant_legion_update_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def _self_heal_targets() -> list[dict[str, Any]]:
    """Known/registered ADB targets the auto-healer may repair.

    Only bot-enabled instances that are (believed) running: a stopped
    emulator is an operator choice, not a fault to fight. A target with
    an active task lease is reported leased so the healer defers.
    """
    now = datetime.now(timezone.utc).isoformat()
    targets: list[dict[str, Any]] = []
    with connect() as db:
        rows = db.execute(
            """SELECT i.id, i.endpoint, i.adb_port,
                      EXISTS(SELECT 1 FROM automation_tasks t
                             WHERE t.instance_id=i.id
                               AND t.status IN ('claimed','running')
                               AND (t.lease_expires_at IS NULL OR t.lease_expires_at>?))
                          AS leased
               FROM android_instances i
               WHERE i.bot_enabled=1
                 AND (i.emulator_state='running' OR i.emulator_state IS NULL)
                 AND (i.endpoint IS NOT NULL OR i.adb_port IS NOT NULL)""",
            (now,),
        ).fetchall()
    for row in rows:
        endpoint = str(row["endpoint"] or "").strip()
        serial = endpoint if endpoint else f"127.0.0.1:{int(row['adb_port'])}"
        targets.append({
            "serial": serial, "instance_id": row["id"], "leased": bool(row["leased"]),
        })
    return targets


auto_healer = AutoAdbHealer(
    _self_heal_targets, interval_seconds=auto_heal_interval(),
)


@app.on_event('startup')
async def start_self_healing_auto():
    if auto_heal_enabled():
        auto_healer.start()


@app.on_event('shutdown')
async def stop_self_healing_auto():
    auto_healer.stop()


@app.on_event('shutdown')
async def stop_automation_scheduler():
    harvester.stop_all()
    rotation_scheduler.stop()
    from .runtime_worker import direct_runtime_manager
    direct_runtime_manager.stop_all()
    task = getattr(app.state, 'automation_scheduler_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class HostCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str | None = Field(default=None, max_length=60)
    architecture: str | None = Field(default=None, max_length=60)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    capacity_slots: int = Field(default=0, ge=0, le=1000000)


class HostStatusUpdate(BaseModel):
    status: Literal['planned', 'ready', 'offline', 'error']
    capacity_slots: int | None = Field(default=None, ge=0, le=1000000)
    active_guests: int | None = Field(default=None, ge=0, le=1000000)


class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

class HarvesterStart(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    interval_seconds: float = Field(default=2.0, ge=1.0, le=15.0)


class RotationStart(BaseModel):
    instance_ids: list[str] = Field(min_length=1)
    max_concurrent_slots: int = Field(default=3, ge=1, strict=True)
    # Frosty (manual-play protected) is excluded unless this explicit
    # override is sent; no UI control sends it.
    explicit_protected_override: bool = False


class RotationPause(BaseModel):
    paused: bool


class AdbRepairRequest(BaseModel):
    serial: str = Field(min_length=1, max_length=128)


class CharacterRotationUpdate(BaseModel):
    included_character_ids: list[str] = Field(default_factory=list, max_length=1000)
    explicit_protected_override: bool = False


class CharacterIncludeUpdate(BaseModel):
    include_in_rotation: bool
    explicit_protected_override: bool = False


def _diagnostics_payload(instance_id: str | None, limit: int,
                         *, include_context: bool) -> dict:
    bounded = max(1, min(int(limit), 200))
    try:
        events = get_execution_logs(instance_id=instance_id, limit=bounded)
    except Exception as exc:  # export degrades per-section, never 500 wholesale
        events = [{"level": "ERROR", "label": "Diagnostics",
                   "message": f"[diagnostics_events_unavailable] {redact_text(exc, limit=300)}"}]
    failure_dir = Path(__file__).resolve().parents[1] / "logs" / "failures"
    telemetry = health = None
    if include_context:
        # Export must never fail wholesale because one probe did; the
        # failure itself is diagnostic, redacted like everything else.
        try:
            telemetry = routine_stats(instance_id=instance_id)
        except Exception as exc:  # noqa: BLE001
            telemetry = {"error": redact_text(exc, limit=300)}
        try:
            health = first_run_health()
        except Exception as exc:  # noqa: BLE001
            health = {"error": redact_text(exc, limit=300)}
    flush_file_logging()
    return build_diagnostics_bundle(
        version=APP_VERSION, instance_id=instance_id, events=events,
        failure_artifacts=collect_failure_artifacts(failure_dir),
        telemetry=telemetry, health=health,
        log_files={**log_file_status(),
                   "recent_records": tail_log_records(50)})


@app.get("/api/diagnostics/bundle")
def ai_diagnostic_bundle(instance_id: str | None = None, limit: int = 100):
    """Bounded, secret-redacted support bundle for the dashboard copy action.

    Redaction happens at export in app/diagnostics.py over every string,
    including failure tracebacks and last-log lines.
    """
    return _diagnostics_payload(instance_id, limit, include_context=False)


@app.get("/api/diagnostics/export")
def diagnostics_export(instance_id: str | None = None, limit: int = 150):
    """Downloadable diagnostics bundle (events + failures + telemetry
    + first-run health + rotating log-file status/recent records),
    redacted.  This file is the thing to attach when asking for help."""
    payload = _diagnostics_payload(instance_id, limit, include_context=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition":
                 f'attachment; filename="monkeybot-diagnostics-{stamp}.json"'})


@app.get("/api/health/first-run")
def first_run_health_check():
    """First-run readiness: database, ADB, emulator, OCR, RAM headroom.

    Authenticated like every data API (only /api/health is public);
    read-only and fast -- no emulator scan is triggered.
    """
    return first_run_health()


@app.get("/api/telemetry/routines")
def telemetry_routine_stats(routine_key: str | None = None,
                            instance_id: str | None = None,
                            account_id: str | None = None,
                            character_id: str | None = None):
    """Per-routine structured telemetry: success rates, durations,
    failure-code breakdown, popup survival, Dev Verified eligibility."""
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "filters": {"routine_key": routine_key, "instance_id": instance_id,
                    "account_id": account_id, "character_id": character_id},
        "routines": routine_stats(
            routine_key=routine_key, instance_id=instance_id,
            account_id=account_id, character_id=character_id),
    }


@app.get("/api/telemetry/runs")
def telemetry_recent_runs(limit: int = 50, routine_key: str | None = None,
                          instance_id: str | None = None,
                          include_events: bool = False):
    """Newest structured routine runs, optionally with step events."""
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "runs": recent_routine_runs(
            limit=limit, routine_key=routine_key, instance_id=instance_id,
            include_events=include_events),
    }


def _membership_local_request(request: Request) -> bool:
    import ipaddress
    host = request.client.host if request.client else ""
    try: return ipaddress.ip_address(host).is_loopback
    except ValueError: return host.casefold() == "localhost"

@app.get("/api/membership/status")
def membership_status(request: Request):
    from .licensing import TIERS, PROMO_CODES, effective_membership, membership_catalog
    if not _membership_local_request(request):
        raise HTTPException(403, "Membership status is available only to the local desktop engine.")
    with connect() as db:
        membership = effective_membership(db)
    tier = membership["tier"]
    promo = {code: {"discount_usd": amount, "first_time_only": True}
             for code, amount in PROMO_CODES.items()}
    catalog = membership_catalog()
    return {**membership,
            "monthly_usd": TIERS[tier]["monthly_usd"] if tier in TIERS else None,
            "promos": promo, "catalog": catalog,
            "tier_profiles": catalog["tiers"]}

@app.post("/api/membership/reserve")
def reserve_membership(payload: dict[str, Any], request: Request):
    """Record founding-tier interest locally. No payment, no card data,
    nothing leaves this PC — there is no membership server yet."""
    from .licensing import record_reserve_interest
    if not _membership_local_request(request):
        raise HTTPException(403, "Membership reserve is available only to the local desktop engine.")
    forbidden = [k for k in payload
                 if any(word in str(k).casefold()
                        for word in ("card", "payment", "cvv", "expiry_date", "billing"))]
    if forbidden:
        raise HTTPException(422, "Membership is coming soon: no payment details are accepted.")
    try:
        with connect() as db:
            result = record_reserve_interest(
                db, str(payload.get("tier") or ""),
                contact=str(payload.get("contact") or "") or None,
                founding_offer_code=str(payload.get("founding_offer_code") or "") or None)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {**result, "coming_soon": True, "charging_enabled": False,
            "message": ("Interest saved on this PC only. Membership is coming "
                        "soon — no payment was taken and no paid slot is "
                        "reserved until checkout launches.")}

@app.post("/api/membership/activate")
def activate_membership(payload: dict[str, Any], request: Request):
    from .licensing import classify_license_key, key_hash, PROMO_CODES, TIERS, effective_membership
    if not _membership_local_request(request):
        raise HTTPException(403, "License activation is available only to the local desktop engine.")
    key = str(payload.get("license_key") or "").strip()
    classified = classify_license_key(key)
    # Distinct states, distinct answers — never one blended error.
    if classified["state"] == "offline":
        raise HTTPException(503, "License cannot be verified on this host yet (membership verification is not configured here). Your key was not rejected as invalid.")
    if classified["state"] == "invalid":
        raise HTTPException(400, "License key is invalid. Check for typos and try again.")
    if classified["state"] == "expired":
        raise HTTPException(410, "License key has expired beyond the grace period. Renewal is coming soon; beta access remains grandfathered meanwhile.")
    verified = classified
    promo = str(payload.get("promo_code") or "").strip().upper()
    if promo and promo not in PROMO_CODES:
        raise HTTPException(400, "Promo code is not recognized.")
    from datetime import datetime, timezone
    expires = (datetime.fromtimestamp(verified["expires_at"], timezone.utc).isoformat()
               if verified.get("expires_at") else None)
    digest = key_hash(key)
    with connect() as db:
        prior_row = db.execute(
            "SELECT status FROM membership_licenses WHERE license_key_hash=?",
            (digest,)).fetchone()
        if prior_row and prior_row["status"] == "revoked":
            raise HTTPException(403, "This license key has been revoked and cannot be reactivated.")
        if promo:
            prior = db.execute("SELECT license_key_hash FROM membership_licenses WHERE promo_code=? LIMIT 1", (promo,)).fetchone()
            if prior and prior["license_key_hash"] != digest:
                raise HTTPException(409, "This first-time promo code has already been redeemed.")
        db.execute("""INSERT INTO membership_licenses
            (license_id,license_key_hash,tier,status,activated_at,expires_at,promo_code,metadata_json)
            VALUES(?,?,?,'active',?,?,?, '{}')
            ON CONFLICT(license_key_hash) DO UPDATE SET status='active',expires_at=excluded.expires_at,promo_code=excluded.promo_code""",
            (str(uuid4()), digest, verified["tier"], datetime.now(timezone.utc).isoformat(), expires, promo or None))
        membership = effective_membership(db)
    tier = verified["tier"]
    discount = PROMO_CODES.get(promo, 0)
    return {**membership, "monthly_usd": TIERS[tier]["monthly_usd"],
            "license_state": classified["state"],
            "promo_discount_usd": discount,
            "first_month_display_price_usd": max(0, TIERS[tier]["monthly_usd"] - discount)}

@app.get("/api/membership/checkout/config")
def membership_checkout_config(request: Request):
    """Secret-free checkout readiness. Test mode only; see app/checkout.py."""
    from .checkout import checkout_config
    if not _membership_local_request(request):
        raise HTTPException(403, "Checkout config is available only to the local desktop engine.")
    return checkout_config()

@app.post("/api/membership/checkout")
def membership_checkout(payload: dict[str, Any], request: Request):
    """Create a Stripe-hosted TEST checkout session. No card data here,
    no live charge possible: live keys are refused in app/checkout.py."""
    from .checkout import CheckoutNotConfigured, create_checkout_session
    if not _membership_local_request(request):
        raise HTTPException(403, "Checkout is available only to the local desktop engine.")
    forbidden = [k for k in payload
                 if any(word in str(k).casefold()
                        for word in ("card", "payment", "cvv", "billing"))]
    if forbidden:
        raise HTTPException(422, "Card details are never accepted here; Stripe hosts checkout.")
    try:
        return create_checkout_session(
            str(payload.get("tier") or ""),
            founding=bool(payload.get("founding")))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except CheckoutNotConfigured as error:
        raise HTTPException(503, str(error)) from error

@app.post("/api/membership/stripe/webhook")
async def membership_stripe_webhook(request: Request):
    """Stripe webhook (test mode). Signature-verified; livemode rejected.
    Not loopback-gated because Stripe calls it — the HMAC signature is
    the gate, exactly as Stripe documents."""
    from .checkout import WebhookRejected, handle_webhook_event, verify_webhook_signature
    payload = await request.body()
    try:
        event = verify_webhook_signature(
            payload, request.headers.get("stripe-signature", ""))
        with connect() as db:
            result = handle_webhook_event(db, event)
    except WebhookRejected as error:
        raise HTTPException(400, str(error)) from error
    return {"received": True, **result}

@app.post("/api/membership/checkout/claim")
def membership_checkout_claim(payload: dict[str, Any], request: Request):
    """One-time local claim of the license key for a paid test checkout."""
    from .checkout import claim_license_key
    if not _membership_local_request(request):
        raise HTTPException(403, "License claim is available only to the local desktop engine.")
    try:
        with connect() as db:
            return claim_license_key(db, str(payload.get("session_id") or ""))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except PermissionError as error:
        raise HTTPException(409, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error

@app.get('/health')
@app.get('/api/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': APP_VERSION, 'vision_version': VISION_VERSION}


@app.post('/api/universe/launch-desktop')
def launch_universe_desktop(request: Request):
    """Launch the installed native Ant Legion Multiverse desktop app from the trusted web portal."""
    origin = request.headers.get('origin', '').strip().rstrip('/')
    if not re.fullmatch(r'https://(?:[a-z0-9-]+\.)?ant-legion-multiverse\.pages\.dev', origin, flags=re.IGNORECASE):
        raise HTTPException(403, 'The Multiverse desktop launcher only accepts the trusted HTTPS Pages portal.')
    root = Path(__file__).resolve().parents[1]
    launcher = root / 'app' / 'universe_desktop_launcher.py'
    if not launcher.is_file():
        raise HTTPException(503, 'Ant Legion Multiverse Desktop is not installed. Run the platform installer first.')
    command = [sys.executable, '-m', 'app.universe_desktop_launcher']
    options = {
        'cwd': str(root),
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
        'close_fds': os.name != 'nt',
    }
    if os.name == 'nt':
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        process = subprocess.Popen(command, **options)
    except OSError as exc:
        logging.getLogger(__name__).exception('Could not start Ant Legion Multiverse Desktop.')
        raise HTTPException(503, f'Could not start the native desktop application: {str(exc)[:160]}') from exc
    return {'status': 'launched', 'application': 'Ant Legion Multiverse', 'pid': process.pid}


RELEASE_NOTES_PATH = Path(__file__).resolve().parents[1] / "data" / "release_notes.json"


def _release_note_cards() -> list[dict[str, str]]:
    """Load the versioned release-card feed from the repository data directory."""
    try:
        payload = json.loads(RELEASE_NOTES_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logging.getLogger(__name__).warning("Release notes file is missing: %s", RELEASE_NOTES_PATH)
        return []
    except (OSError, ValueError, TypeError) as exc:
        logging.getLogger(__name__).warning("Release notes file could not be read: %s", exc)
        return []
    cards = payload.get("cards", []) if isinstance(payload, dict) else []
    if not isinstance(cards, list):
        return []
    validated: list[dict[str, str]] = []
    for item in cards:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").strip()[:80]
        title = str(item.get("title") or "").strip()[:120]
        description = str(item.get("description") or "").strip()[:1000]
        if category and title and description:
            card = {
                "category": category,
                "title": title,
                "description": description,
            }
            date = str(item.get("date") or "").strip()[:40]
            if date:
                card["date"] = date
            validated.append(card)
    return validated


def _latest_git_commits() -> list[dict[str, str]]:
    """Return the ten latest checkout commits without making the API depend on Git."""
    root = Path(__file__).resolve().parents[1]
    try:
        result = subprocess.run(
            [
                "git", "log", "-n", "10", "--date=short",
                "--pretty=format:%h|%ad|%s",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger(__name__).warning("Could not read recent Git commits for What's New: %s", exc)
        return []
    if result.returncode != 0:
        return []
    commits: list[dict[str, str]] = []
    for line in result.stdout.splitlines()[:10]:
        commit_hash, separator, remainder = line.partition("|")
        date, date_separator, subject = remainder.partition("|")
        if not separator or not date_separator or not commit_hash.strip():
            continue
        commits.append({
            "hash": commit_hash.strip()[:16],
            "date": date.strip()[:20],
            "subject": subject.strip()[:240],
        })
    return commits


def _release_history() -> list[dict[str, str]]:
    """Return chronological project history; packaged installs fall back to release cards."""
    root = Path(__file__).resolve().parents[1]
    try:
        result = subprocess.run(
            ["git", "log", "--all", "--reverse", "--date=short",
             "--pretty=format:%h|%ad|%s"],
            cwd=root, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15.0, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            rows = []
            for line in result.stdout.splitlines():
                commit_hash, sep, remainder = line.partition("|")
                date, sep2, subject = remainder.partition("|")
                if sep and sep2 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date.strip()):
                    rows.append({"hash": commit_hash.strip()[:16],
                                 "date": date.strip(),
                                 "subject": subject.strip()[:240],
                                 "kind": "commit"})
            if rows:
                return rows
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger(__name__).warning("Full Git history unavailable; using packaged release manifest: %s", exc)
    return [
        {"hash": "", "date": str(card.get("date") or "Undated"),
         "subject": str(card.get("title") or "Release"),
         "description": str(card.get("description") or ""),
         "kind": "release"}
        for card in reversed(_release_note_cards())
    ]


@app.get('/api/release-notes')
def release_notes():
    """Serve curated release cards, ten latest commits, and full chronological history."""
    return {
        "cards": _release_note_cards(),
        "commits": _latest_git_commits(),
        "history": _release_history(),
        "commit_limit": 10,
    }


@app.get('/api/desktop/build')
def desktop_build():
    """Expose non-secret build metadata, including before the user signs in."""
    commit_hash = os.getenv('MONKEY_BOT_DESKTOP_COMMIT', '').strip()
    if not commit_hash:
        try:
            result = subprocess.run(
                ['git', 'rev-parse', '--short', 'HEAD'],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=1.5, check=False,
            )
            if result.returncode == 0:
                commit_hash = result.stdout.strip()[:12]
        except (OSError, subprocess.TimeoutExpired):
            pass
    update_status = os.getenv('MONKEY_BOT_DESKTOP_UPDATE_STATUS', '').strip()
    if not update_status:
        update_status = 'Local Checkout' if os.getenv('MONKEY_BOT_DESKTOP', '').strip() == '1' else 'Build Metadata'
    info = resolve_build_info(Path(__file__).resolve().parents[1])
    return {
        'app_version': APP_VERSION,
        'vision_version': VISION_VERSION,
        'vision_label': VISION_LABEL,
        'commit_hash': commit_hash or (
            info['commitShort'] if info['commitShort'] != 'unknown'
            else 'v' + APP_VERSION),
        'commit': info['commit'],
        'build_id': info['buildId'],
        'platform': info['platform'],
        'update_status': update_status,
    }


# Boot commit: the code this process actually loaded. After an auto-pull
# the checkout moves ahead of it until restart; build-info says so
# honestly instead of claiming the new build is already running.
_BOOT_BUILD = resolve_build_info(Path(__file__).resolve().parents[1])


@app.get('/api/build-info')
def build_info():
    """Shared build identity (all universes/platforms, same schema).

    Public and secret-free so launchers, the PWA watcher and the scan
    can prove which build a screen is running before sign-in.
    """
    checkout = resolve_build_info(Path(__file__).resolve().parents[1])
    return {
        **checkout,
        'runningCommit': _BOOT_BUILD['commit'],
        'runningBuildId': _BOOT_BUILD['buildId'],
        'restartPending': (
            _BOOT_BUILD['commit'] != 'unknown'
            and checkout['commit'] != 'unknown'
            and _BOOT_BUILD['commit'] != checkout['commit']
        ),
    }


@app.post('/api/system/restart-engine')
def restart_engine(request: Request):
    """Relaunch this engine process onto the current checkout.

    Authenticated by the normal API-token middleware and loopback-only.
    Used after an auto-update pull when another shell owns port 8000:
    exec replaces this process (launcher or uvicorn) with a fresh one
    running the new code, instead of every window attaching to stale
    code until someone kills it by hand.
    """
    client_host = str(getattr(getattr(request, 'client', None), 'host', '') or '')
    if client_host not in {'127.0.0.1', '::1', 'localhost'}:
        raise HTTPException(403, 'Engine restart is loopback-only.')
    checkout = resolve_build_info(Path(__file__).resolve().parents[1])

    def _relaunch() -> None:
        time.sleep(0.35)  # let this response flush first
        os.execv(sys.executable, [sys.executable, *sys.argv])

    threading.Thread(target=_relaunch, name='monkeybot-engine-restart', daemon=True).start()
    return {'success': True, 'restarting': True,
            'fromBuildId': _BOOT_BUILD['buildId'], 'toBuildId': checkout['buildId']}

@app.post('/api/system/create-linux-shortcut')
def create_linux_desktop_shortcut():
    """Register the native Linux .desktop launcher using the bundled installer script."""
    if not LINUX_HOST:
        raise HTTPException(501, "Linux desktop shortcut creation is available only on Linux hosts.")
    root = Path(__file__).resolve().parents[1]
    script = root / "Create-MonkeyBot-Desktop.sh"
    if not script.is_file():
        raise HTTPException(404, "Create-MonkeyBot-Desktop.sh was not found in this installation.")
    try:
        result = subprocess.run(
            ["bash", str(script)], cwd=root, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=45, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Linux desktop shortcut creation timed out.") from exc
    except OSError as exc:
        raise HTTPException(500, f"Could not start the Linux shortcut script: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Shortcut script failed.").strip()[:1200]
        raise HTTPException(500, detail)
    return {"success": True, "message": "MonkeyBot Desktop shortcut created.", "output": (result.stdout or "").strip()[-1200:]}


@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

def _instance_response(row):
    item = dict(row)
    console_path = item.pop('console_path', None)
    # Keep the legacy field for older clients while exposing a provider-neutral name.
    item['ldconsole_path'] = console_path
    item['launcher_path'] = console_path
    item['protected_manual'] = is_protected_instance(item)
    # Guard truth, not stale DB truth: Frosty is BOT OFF unless an
    # explicit override started it (no UI path does).
    item['bot_enabled'] = bool(item.get('bot_enabled', 1)) and not item['protected_manual']
    item['bot_guard_code'] = PROTECTED_CODE if item['protected_manual'] else None
    item['explicitly_linked'] = bool(item.get('explicitly_linked'))
    item['adb_status'] = item.get('adb_status') or 'unknown'
    item['adb_message'] = item.get('adb_message') or ''
    provider = str(item.get('provider') or '')
    engine = str(item.get('emulator_engine') or '')
    prefix = re.match(r'^\[([^\]]+)\]', str(item.get('name') or ''))
    item['provider_badge'] = item.get('provider_badge') or (
        prefix.group(1) if prefix else None
    ) or (
        'BS5' if engine == 'BlueStacks' else
        'MEmu' if engine == 'MEmu' else
        'Nox' if engine == 'Nox' else
        'ADB' if engine == 'ADB' else
        'LD' if engine == 'LDPlayer' else provider
    )
    # Named slots truth, server-side: named LDPlayer9 nests only.
    item['named_ldplayer9'] = is_named_ldplayer9(
        {**item, 'console_path': console_path})
    # Launch contract for the UI: can_launch says whether a Launch/Open
    # action exists at all, launch_reason always explains it in plain
    # language, and launch_via says which route the button must call.
    discovery_key = str(item.get('discovery_key') or '')
    managed_id = discovery_key.split(':', 1)[1] if discovery_key.startswith('monkeyemu:') else None
    item['managed_instance_id'] = managed_id
    running = str(item.get('emulator_state') or '').lower() == 'running'
    external = engine in {'LDPlayer', 'BlueStacks', 'MEmu', 'Nox'}
    if managed_id or engine == 'MonkeyEmu':
        item['can_launch'] = True
        item['launch_via'] = 'monkey_emulator'
        item['launch_reason'] = (
            'Already running — Open brings Ant Legion forward.'
            if running else 'Ready to start this managed nest.'
        )
        item['can_delete'] = not running
        item['delete_reason'] = (
            'Stop this nest before deleting it.' if running
            else 'Stopped managed nest can be deleted.'
        )
    elif external:
        item['launch_via'] = 'instance'
        if engine == 'BlueStacks' and item.get('adb_status') == 'disabled':
            item['can_launch'] = False
            item['launch_reason'] = item.get('adb_message') or (
                'Enable ADB access in BlueStacks settings, then rescan.'
            )
        elif not console_path or not Path(console_path).is_file():
            item['can_launch'] = False
            item['launch_reason'] = (
                f"{engine} launcher was not found on this PC. "
                'Rescan after reinstalling or moving it.'
            )
        elif item.get('emulator_index') is None:
            item['can_launch'] = False
            item['launch_reason'] = (
                f"{engine} did not report a slot index for this nest. Rescan to refresh it."
            )
        else:
            item['can_launch'] = True
            item['launch_reason'] = (
                f"Already running in {engine} — Open brings Ant Legion forward."
                if running else f"Ready to launch in {engine} and open Ant Legion."
            )
        item['can_delete'] = False
        item['delete_reason'] = (
            f"External {engine} nest — delete it inside {engine}; "
            'MonkeyBot only mirrors it.'
        )
    elif engine == 'ADB' or provider == 'ADB':
        item['can_launch'] = False
        item['launch_via'] = None
        item['launch_reason'] = (
            'ADB-only device: no emulator manager is attached, so MonkeyBot '
            'cannot power it on. Start it in its own emulator, then rescan.'
        )
        item['can_delete'] = False
        item['delete_reason'] = 'ADB-only device — disconnect it to remove it from the fleet.'
    else:
        item['can_launch'] = False
        item['launch_via'] = None
        item['launch_reason'] = (
            'Planned nest with no emulator attached yet. '
            'Create a managed nest or rescan to attach one.'
        )
        item['can_delete'] = not running
        item['delete_reason'] = (
            'Stop this nest before deleting it.' if running
            else 'Planned nest can be deleted.'
        )
    state = str(item.get('emulator_state') or '').lower()
    if state == 'running':
        item['state_label'] = 'Running' if item.get('status') == 'online' else 'Running — not verified'
    elif state == 'starting':
        item['state_label'] = 'Starting'
    elif state == 'error':
        item['state_label'] = 'Error'
    elif item.get('status') == 'planned':
        item['state_label'] = 'Planned'
    else:
        item['state_label'] = 'Stopped'
    return item


def _linked_instance_ids(db) -> set[str]:
    """Instances explicitly linked via an active account assignment."""
    try:
        return {str(row[0]) for row in db.execute(
            "SELECT instance_id FROM assignments WHERE released_at IS NULL")}
    except Exception:
        return set()


def _canonical_responses(rows, linked_ids, include_external=False):
    """Default counts/cards: disk-backed canonical fleet only.

    One truth, in fleet_canonical: discovered LDPlayer rows whose
    leidian<N> folder is gone from this PC are stale (deleted slots and
    deleted installs alike), phantoms are excluded, and duplicates of one
    slot collapse to one card.  /api/instances and /api/state both serve
    exactly this list, so Named slots can never drift from the cards.
    """
    return [_instance_response(row) for row in canonical_fleet(
        [dict(row) for row in rows],
        include_external=include_external,
        linked_ids=linked_ids, disk_truth=True)]


def _fleet_counts(instances: list[dict]) -> dict:
    """Honest KPI counts computed from the exact rows being returned."""
    return {
        'total': len(instances),
        'named_ldplayer9': sum(1 for row in instances
                               if row.get('named_ldplayer9')),
        'running': sum(1 for row in instances
                       if str(row.get('emulator_state') or '').lower() == 'running'
                       or row.get('running')),
        'stopped': sum(1 for row in instances
                       if str(row.get('emulator_state') or '').lower() != 'running'
                       and not row.get('running')),
        'managed': sum(1 for row in instances if row.get('managed_instance_id')
                       or row.get('emulator_engine') == 'MonkeyEmu'),
        'external': sum(1 for row in instances
                        if row.get('emulator_engine') in {'LDPlayer', 'BlueStacks', 'MEmu', 'Nox'}),
        'launchable': sum(1 for row in instances if row.get('can_launch')),
        'bots_on': sum(1 for row in instances if row.get('bot_enabled')),
        'bots_on_label': bots_on_label(instances),
        'bots_on_names': [display_name(row) for row in instances
                          if row.get('bot_enabled')],
    }


def discover_and_register_instances(include_external=False,
                                    linked_discovery_keys=None, db_path=None):
    """Synchronize the canonical fleet (LDPlayer + Monkey-managed).

    External Nox/generic-ADB rows are excluded and pruned unless explicitly
    linked (active account assignment, explicitly_linked flag, or a key the
    caller passes as explicitly linked) or ``include_external`` is set.
    """
    if not (WINDOWS_ONLY or LINUX_HOST):
        return {'supported': False, 'discovered': 0, 'running': 0, 'stopped': 0, 'instances': []}
    global _REDISCOVERY_LAST_ATTEMPT
    _REDISCOVERY_LAST_ATTEMPT = time.monotonic()
    linked_keys = {str(k) for k in (linked_discovery_keys or set())}
    linked_ids: set[str] = set()
    try:
        with connect(db_path) as db:
            linked_ids = _linked_instance_ids(db)
            linked_keys |= {str(row[0]) for row in db.execute(
                """SELECT discovery_key FROM android_instances
                   WHERE discovery_key IS NOT NULL AND (
                       explicitly_linked=1 OR id IN (
                           SELECT instance_id FROM assignments
                           WHERE released_at IS NULL))""")}
    except Exception:
        pass
    discovered, scanned_manager_paths = scan_host_emulators_with_status(
        include_external=include_external, linked_discovery_keys=linked_keys)
    # Defense in depth: never register phantoms/duplicates even if a scanner
    # (or a stale build) still reports them.
    discovered = canonical_fleet(
        discovered, include_external=include_external, linked_keys=linked_keys)
    checked_at = now()
    managed_providers = {'LDPlayer', 'BlueStacks', 'MEmu', 'Nox'}
    discovered_managed_keys = {
        record['discovery_key'] for record in discovered
        if record.get('provider') in managed_providers
    }

    with connect(db_path) as db:
        db.execute("""UPDATE android_instances
            SET emulator_state='stopped',status='offline',updated_at=?
            WHERE discovery_key IS NOT NULL""", (checked_at,))

        for record in discovered:
            existing = db.execute(
                'SELECT id FROM android_instances WHERE discovery_key=?',
                (record['discovery_key'],)
            ).fetchone()

            # Keep IDs stable for the previous LDPlayer path-qualified discovery key.
            if not existing and record['provider'] == 'LDPlayer':
                existing = db.execute(
                    """SELECT id FROM android_instances
                       WHERE provider='LDPlayer' AND console_path=? AND emulator_index=?
                         AND discovery_key LIKE 'ldplayer:%' LIMIT 1""",
                    (record.get('console_path'), record.get('emulator_index'))
                ).fetchone()

            if existing:
                db.execute("""UPDATE android_instances SET name=?,provider=?,status=?,
                    endpoint=?,updated_at=?,emulator_engine=?,emulator_index=?,adb_port=?,
                    emulator_state=?,console_path=?,discovery_key=?,adb_status=?,adb_message=?,
                    explicitly_linked=MAX(explicitly_linked,?)
                    WHERE id=?""",
                    (record['name'], record['provider'], record['status'],
                     record.get('endpoint'), checked_at, record['emulator_engine'],
                     record.get('emulator_index'), record.get('adb_port'),
                     record['emulator_state'], record.get('console_path'),
                     record['discovery_key'], record.get('adb_status', 'unknown'),
                     record.get('adb_message', ''),
                     1 if record['discovery_key'] in linked_keys else 0,
                     existing['id']))
            else:
                db.execute("""INSERT INTO android_instances
                    (id,name,provider,region,status,endpoint,created_at,updated_at,
                     discovery_key,emulator_engine,emulator_index,adb_port,emulator_state,
                     console_path,adb_status,adb_message,explicitly_linked)
                    VALUES(?,?,?,NULL,?,?,?, ?,?,?,?,?,?,?,?,?,?)""",
                    (str(uuid4()), record['name'], record['provider'], record['status'],
                     record.get('endpoint'), checked_at, checked_at,
                     record['discovery_key'], record['emulator_engine'],
                     record.get('emulator_index'), record.get('adb_port'),
                     record['emulator_state'], record.get('console_path'),
                     record.get('adb_status', 'unknown'), record.get('adb_message', ''),
                     1 if record['discovery_key'] in linked_keys else 0))

        # A persisted standalone ADB row can survive after its transport becomes
        # manager-owned (for example the SM_G973N / V2218A aliases). Retire or
        # remove those stale rows using confirmed console + ADB port aliases.
        managed_transport_ports: set[int] = set()
        for record in discovered:
            engine = str(record.get("emulator_engine") or record.get("provider") or "").casefold()
            if engine == "adb":
                continue
            raw_port = record.get("adb_port")
            if raw_port is not None and str(raw_port).isdigit():
                port = int(raw_port)
                if 1 <= port <= 65535:
                    managed_transport_ports.add(port)
            endpoint = str(record.get("endpoint") or "").strip()
            tcp = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d{1,5})", endpoint, re.IGNORECASE)
            emulator = re.fullmatch(r"emulator-(\d{1,5})", endpoint, re.IGNORECASE)
            if tcp:
                managed_transport_ports.add(int(tcp.group(1)))
            elif emulator:
                console_port = int(emulator.group(1))
                managed_transport_ports.update((console_port, console_port + 1))
            raw_index = record.get("emulator_index")
            if engine in {"ldplayer", "bluestacks", "memu", "nox"} and raw_index is not None:
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    index = -1
                if index >= 0:
                    console_port = 5554 + index * 2
                    managed_transport_ports.update((console_port, console_port + 1))

        discovered_keys = {record['discovery_key'] for record in discovered}
        if True:
            # Prune stale external rows (Nox phantoms, generic ADB aliases
            # such as SM G973N / V2218A) whether or not their manager was
            # scanned: unlinked Nox/ADB is not part of the canonical fleet.
            # Explicitly linked rows (flag or active assignment) survive.
            stale_adb_rows = db.execute("""SELECT id,name,provider,endpoint,adb_port,
                    discovery_key,explicitly_linked FROM android_instances
                WHERE provider IN ('ADB','Nox')
                  AND discovery_key IS NOT NULL""").fetchall()
            for stale in stale_adb_rows:
                alias_ports = set()
                if stale["adb_port"] is not None:
                    try:
                        alias_ports.add(int(stale["adb_port"]))
                    except (TypeError, ValueError):
                        pass
                endpoint = str(stale["endpoint"] or "").strip()
                tcp = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d{1,5})", endpoint, re.IGNORECASE)
                emulator = re.fullmatch(r"emulator-(\d{1,5})", endpoint, re.IGNORECASE)
                if tcp:
                    alias_ports.add(int(tcp.group(1)))
                elif emulator:
                    alias_ports.add(int(emulator.group(1)) + 1)
                if stale["discovery_key"] in discovered_keys:
                    continue
                if stale["explicitly_linked"] or stale["id"] in linked_ids:
                    continue
                # Unlinked external row absent from canonical discovery is
                # stale/phantom regardless of port aliasing.
                _ = alias_ports
                references = db.execute(
                    'SELECT COUNT(*) AS total FROM assignments WHERE instance_id=?',
                    (stale["id"],)
                ).fetchone()["total"]
                if references:
                    db.execute(
                        """UPDATE assignments SET released_at=COALESCE(released_at,?)
                           WHERE instance_id=? AND released_at IS NULL""",
                        (checked_at, stale["id"])
                    )
                    db.execute(
                        """UPDATE android_instances SET name=?,provider=?,
                           status='offline',emulator_state='stopped',discovery_key=NULL,
                           bot_enabled=0,adb_status='unknown',
                           adb_message='External Nox/ADB row is not part of the canonical fleet (LDPlayer + managed) unless explicitly linked.',
                           updated_at=? WHERE id=?""",
                        (f"[Retired] {stale['name']}",
                         f"{stale['provider']} (retired)",
                         checked_at, stale["id"])
                    )
                else:
                    db.execute('DELETE FROM android_instances WHERE id=?', (stale["id"],))

        # Retire stale manager-owned rows only after their own manager was scanned
        # successfully, or when the referenced launcher file is definitely gone.
        saved_managed = db.execute("""SELECT id,name,provider,console_path,emulator_index,discovery_key
            FROM android_instances
            WHERE discovery_key IS NOT NULL
              AND provider IN ('LDPlayer','BlueStacks','MEmu','Nox')""").fetchall()
        for saved in saved_managed:
            if saved['discovery_key'] in discovered_managed_keys:
                continue
            name = str(saved['name'] or '').strip()
            console_path = str(saved['console_path'] or '')
            console_key = ''
            console_exists = False
            if console_path:
                console = Path(console_path)
                try:
                    console_key = str(console.resolve()).casefold()
                except OSError:
                    console_key = console_path.casefold()
                console_exists = console.is_file()

            successful_scan_missed_row = console_key in scanned_manager_paths
            missing_launcher = bool(console_path) and not console_exists
            missing_ld_vm = (
                saved['provider'] == 'LDPlayer'
                and saved['emulator_index'] is not None
                and console_path
                and not (
                    Path(console_path).parent / 'vms' /
                    f"leidian{int(saved['emulator_index'])}"
                ).is_dir()
            )
            saved_slot = ldplayer_slot(dict(saved))
            duplicate_of_discovered = any(
                record.get('provider') == saved['provider']
                and record.get('emulator_index') is not None
                and saved['emulator_index'] is not None
                and int(record['emulator_index']) == int(saved['emulator_index'])
                and (str(record.get('console_path') or '').casefold()
                     == console_path.casefold()
                     or (saved_slot is not None
                         and ldplayer_slot(record) == saved_slot))
                for record in discovered)
            if not (successful_scan_missed_row or missing_launcher
                    or missing_ld_vm or duplicate_of_discovered):
                continue

            references = db.execute(
                'SELECT COUNT(*) AS total FROM assignments WHERE instance_id=?',
                (saved['id'],)
            ).fetchone()['total']
            if references:
                db.execute(
                    """UPDATE assignments SET released_at=COALESCE(released_at,?)
                       WHERE instance_id=? AND released_at IS NULL""",
                    (checked_at, saved['id'])
                )
                retired_provider = f"{saved['provider']} (retired)"
                db.execute(
                    """UPDATE android_instances SET name=?,provider=?,status='offline',
                       emulator_state='stopped',discovery_key=NULL,bot_enabled=0,
                       adb_status='unknown',adb_message='Emulator manager no longer reports this instance.',
                       updated_at=? WHERE id=?""",
                    (f"[Retired] {name}", retired_provider, checked_at, saved['id'])
                )
            else:
                db.execute('DELETE FROM android_instances WHERE id=?', (saved['id'],))

        # Delete duplicates, clean: a canonical, disk-backed row the
        # canonical fleet dropped can only be a duplicate twin of a kept
        # slot (renamed / moved-console / legacy-key copy).  Remove it from
        # the DB so no other surface can resurrect it; retire instead of
        # delete when account assignments reference it.
        all_rows = [dict(row) for row in db.execute(
            """SELECT id,name,provider,discovery_key,emulator_engine,
                      emulator_index,adb_port,endpoint,status,emulator_state,
                      console_path,bot_enabled,explicitly_linked,updated_at
               FROM android_instances WHERE discovery_key IS NOT NULL""")]
        kept_ids = {str(row.get('id')) for row in canonical_fleet(
            all_rows, include_external=include_external,
            linked_ids=linked_ids, linked_keys=linked_keys, disk_truth=True)}
        for dup in all_rows:
            if str(dup.get('id')) in kept_ids:
                continue
            if not (is_disk_backed(dup) and is_canonical(
                    dup, include_external=include_external,
                    linked_ids=linked_ids, linked_keys=linked_keys)):
                continue
            references = db.execute(
                'SELECT COUNT(*) AS total FROM assignments WHERE instance_id=?',
                (dup['id'],)).fetchone()['total']
            if references:
                db.execute(
                    """UPDATE assignments SET released_at=COALESCE(released_at,?)
                       WHERE instance_id=? AND released_at IS NULL""",
                    (checked_at, dup['id']))
                db.execute(
                    """UPDATE android_instances SET name=?,provider=?,
                       status='offline',emulator_state='stopped',
                       discovery_key=NULL,bot_enabled=0,adb_status='unknown',
                       adb_message='Duplicate of a canonical fleet slot; removed so the slot counts once.',
                       updated_at=? WHERE id=?""",
                    (f"[Retired] {dup['name']}",
                     f"{dup['provider']} (retired)", checked_at, dup['id']))
            else:
                db.execute('DELETE FROM android_instances WHERE id=?',
                           (dup['id'],))

        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at,discovery_key,emulator_engine,emulator_index,adb_port,
            emulator_state,console_path,characters_scanned_at,bot_enabled,adb_status,adb_message,
            explicitly_linked
            FROM android_instances WHERE discovery_key IS NOT NULL
            ORDER BY provider,name,emulator_index''').fetchall()

    instances = _canonical_responses(rows, linked_ids, include_external)
    counts = _fleet_counts(instances)
    return {
        'supported': True,
        'discovered': counts['total'],
        'running': counts['running'],
        'stopped': counts['stopped'],
        'counts': counts,
        'instances': instances,
    }

def _maybe_rediscover_instances() -> bool:
    """Pick up emulators started after MonkeyBot without a manual rescan.

    The fleet UI polls /api/instances every few seconds, but that route only
    re-read the DB; discovery ran once at startup (or on manual Scan), so a
    nest started later (e.g. Beard of Oz on its home screen) stayed
    "not running" and the selector never saw it. Kick a throttled,
    single-flight background rediscovery; the next poll reflects it.
    """
    global _REDISCOVERY_LAST_ATTEMPT, _REDISCOVERY_RUNNING
    if not (WINDOWS_ONLY or LINUX_HOST):
        return False
    if os.getenv('MONKEY_BOT_AUTO_REDISCOVER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return False
    # Same headless/test isolation as the automation scheduler: when the
    # scheduler is off, a fleet poll must not spawn a background host scan
    # that mutates the DB under the caller (Windows CI: slow scan racing
    # test teardown/assertions, marking rows stopped/pruning them).
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return False
    try:
        interval = max(5.0, float(os.getenv('MONKEY_BOT_AUTO_REDISCOVER_SECONDS', '10')))
    except ValueError:
        interval = 10.0
    with _REDISCOVERY_LOCK:
        if _REDISCOVERY_RUNNING:
            return False
        if time.monotonic() - _REDISCOVERY_LAST_ATTEMPT < interval:
            return False
        _REDISCOVERY_RUNNING = True
        _REDISCOVERY_LAST_ATTEMPT = time.monotonic()

    # Capture the DB this poll belongs to: the background scan must never
    # write into a different database if MONKEY_BOT_DB changes while the
    # (slow, Windows) host scan is still running.
    captured_db_path = database_path()

    def _run():
        global _REDISCOVERY_RUNNING
        try:
            discover_and_register_instances(db_path=captured_db_path)
        except Exception:
            logging.getLogger(__name__).exception("Background emulator rediscovery failed")
        finally:
            with _REDISCOVERY_LOCK:
                _REDISCOVERY_RUNNING = False

    threading.Thread(target=_run, name='monkeybot-emulator-rediscovery', daemon=True).start()
    return True


@app.post('/api/instances/discover')
def discover_instances(include_external: bool = False):
    try:
        return discover_and_register_instances(
            include_external=include_external)
    except Exception as exc:
        logging.getLogger(__name__).exception("Emulator discovery failed")
        raise HTTPException(500, 'Emulator discovery failed. Check the Monkey Bot host logs.') from exc


@app.get('/api/monkey-emulator/status')
def monkey_emulator_status():
    """Return read-only Monkey Emulator prerequisites and fail-closed runtime readiness."""
    status = probe_monkey_emulator()
    with _AUTO_SETUP_LOCK:
        status["auto_setup_jobs"] = [dict(job) for job in list(_AUTO_SETUP_JOBS.values())[-12:]]
    return status


MANAGED_ADB_PORT_START = 16555
_AUTO_SETUP_NEXT_STEP = 'Run Auto-Setup first, then try again.'


def _auto_setup_required(missing: list[str]) -> HTTPException:
    return HTTPException(409, {
        'code': 'auto_setup_required',
        'message': ("Monkey MultiPlayer isn't set up yet — missing "
                    + ', '.join(missing) + '.'),
        'next_step': _AUTO_SETUP_NEXT_STEP,
        'missing': missing,
    })


def _create_preflight(require_base: bool = True) -> dict[str, Any]:
    """Fail Create Nest fast with a human 409 instead of a raw path error."""
    probe = probe_monkey_emulator()
    missing: list[str] = []
    if not probe.get('cli_path'):
        missing.append('the Monkey MultiPlayer engine')
    if not probe.get('qemu_available'):
        missing.append('QEMU')
    if not probe.get('qemu_img_available'):
        missing.append('qemu-img')
    if require_base and not probe.get('base_image_verified'):
        missing.append('the verified Android base image')
    if missing:
        raise _auto_setup_required(missing)
    return probe


def _port_listening(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', int(port)))
    except OSError:
        return True
    return False


def _fleet_reserved_ports(probe: dict[str, Any] | None = None) -> set[int]:
    reserved: set[int] = set()
    try:
        with connect() as db:
            rows = db.execute(
                'SELECT adb_port,endpoint,emulator_index,emulator_engine '
                'FROM android_instances'
            ).fetchall()
    except Exception:
        rows = []
    for row in rows:
        if row['adb_port'] is not None:
            try:
                reserved.add(int(row['adb_port']))
            except (TypeError, ValueError):
                pass
        endpoint = str(row['endpoint'] or '')
        match = re.fullmatch(r'(?:127\.0\.0\.1|localhost):(\d{1,5})', endpoint, re.IGNORECASE)
        if match:
            reserved.add(int(match.group(1)))
        if row['emulator_engine'] in {'LDPlayer', 'BlueStacks', 'MEmu', 'Nox'} \
                and row['emulator_index'] is not None:
            try:
                console_port = 5554 + int(row['emulator_index']) * 2
                reserved.update((console_port, console_port + 1))
            except (TypeError, ValueError):
                pass
    for item in (probe or {}).get('instances') or []:
        if isinstance(item, dict):
            for key in ('adb_port', 'vnc_port'):
                if item.get(key) is not None:
                    try:
                        reserved.add(int(item[key]))
                    except (TypeError, ValueError):
                        pass
    return reserved


def _allocate_port(start: int, reserved: set[int]) -> int:
    for port in range(max(1024, int(start)), 65536):
        if port not in reserved and not _port_listening(port):
            return port
    raise HTTPException(409, 'No free local port is available for this nest.')


def _allocate_managed_adb_port(requested: int | None,
                               probe: dict[str, Any] | None = None) -> int:
    """Managed ADB ports live at/above 16555, skipping fleet/listening ports.

    A legacy/default request inside the LDPlayer range (5555-5643) is
    remapped rather than colliding with an external emulator.
    """
    start = max(MANAGED_ADB_PORT_START, int(requested or MANAGED_ADB_PORT_START))
    return _allocate_port(start, _fleet_reserved_ports(probe))


def _sanitize_cli_detail(detail: str) -> str:
    text = re.sub(r"[A-Za-z]:\\[^\s'\"]+", '<path>', str(detail))
    text = re.sub(r"/(?:[\w.+-]+/)+[\w.+-]*", '<path>', text)
    return text[:500]


def _monkey_emulator_cli(command: str, *args: str, timeout: int = 180) -> dict[str, Any]:
    """Run a validated local Monkey Emulator CLI operation and decode its JSON result."""
    status = probe_monkey_emulator()
    cli = status.get("cli_path")
    if not cli:
        raise HTTPException(503, "Monkey Emulator CLI is not installed or discoverable on this host.")
    try:
        cli_command = [sys.executable, str(cli)] if Path(str(cli)).suffix.lower() == ".py" else [str(cli)]
        completed = run_hidden(
            [*cli_command, command, *[str(value) for value in args]],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(5, min(int(timeout), 7200)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, f"Monkey Emulator {command} timed out.") from exc
    except OSError as exc:
        raise HTTPException(503, f"Could not start Monkey Emulator CLI: {exc}") from exc
    output = (completed.stdout or "").strip()
    if completed.returncode != 0:
        detail = (completed.stderr or output or f"CLI exited with {completed.returncode}").strip()
        try:
            detail = json.loads(detail).get("error", detail)
        except (ValueError, AttributeError):
            pass
        detail = str(detail)
        lowered = detail.lower()
        if 'base image' in lowered or 'auto-setup' in lowered:
            raise _auto_setup_required(['the verified Android base image'])
        if 'stop this nest before deleting' in lowered:
            raise HTTPException(409, {
                'code': 'instance_running',
                'message': 'Stop this nest before deleting it.',
                'next_step': 'Stop the nest, then delete it.',
            })
        if 'unknown ant legion instance' in lowered or 'unknown instance' in lowered:
            raise HTTPException(404, 'Managed nest was not found.')
        if 'already assigned' in lowered or 'already running' in lowered:
            raise HTTPException(409, _sanitize_cli_detail(detail))
        raise HTTPException(502, _sanitize_cli_detail(detail))
    try:
        result = json.loads(output) if output else {}
    except ValueError as exc:
        raise HTTPException(502, "Monkey Emulator CLI returned invalid JSON.") from exc
    return result if isinstance(result, dict) else {"result": result}


def _monkey_emulator_action(command: str, *args: str, timeout: int = 180) -> dict[str, Any]:
    result = _monkey_emulator_cli(command, *args, timeout=timeout)
    readiness = probe_monkey_emulator()
    return {"success": True, "operation": command, "result": result, "readiness": readiness}


@app.get('/api/monkey-emulator/game-update')
def monkey_emulator_game_update():
    """Read-only version comparison across connected ADB sources and configured HTTPS manifest."""
    return {"success": True, **_monkey_emulator_cli("check-update", timeout=120)}


@app.post('/api/monkey-emulator/extract-local-apk')
def monkey_emulator_extract_local_apk(payload: dict[str, Any] | None = None):
    """Disabled: Ant Legion is official-Google-Play-only inside the guest."""
    raise HTTPException(409, {
        "code": "official_store_only",
        "message": ("MonkeyBot does not pull or transfer Ant Legion APKs from "
                    "other emulators/devices. Install it from the official "
                    "Google Play Store inside MonkeyEmu-01 (manual sign-in), "
                    "then run Auto-Setup again to verify."),
        "store_url": "https://play.google.com/store/apps/details?id=com.global.antgame",
    })


@app.post('/api/monkey-emulator/sync-game-update')
def monkey_emulator_sync_game_update(payload: dict[str, Any] | None = None):
    """Persist opt-in updater settings and run one guarded Ant Legion version sync."""
    payload = payload or {}
    args: list[str] = []
    auto_enabled = payload.get("auto_update_enabled")
    if auto_enabled is not None:
        if type(auto_enabled) is not bool:
            raise HTTPException(400, "auto_update_enabled must be a boolean.")
        args.extend(["--auto-update-enabled", "true" if auto_enabled else "false"])
    serial = str(payload.get("source_serial") or "").strip()
    if len(serial) > 160 or any(ord(char) < 32 for char in serial):
        raise HTTPException(400, "ADB source serial is invalid.")
    if serial:
        args.extend(["--serial", serial])
    for field, flag in (
        ("update_url", "--update-url"),
        ("update_sha256", "--update-sha256"),
        ("update_version_name", "--update-version-name"),
    ):
        value = payload.get(field)
        if value is not None:
            text_value = str(value).strip()
            if len(text_value) > 2048:
                raise HTTPException(400, f"{field} is too long.")
            args.extend([flag, text_value])
    if payload.get("update_version_code") not in (None, ""):
        try:
            version_code = int(payload["update_version_code"])
        except (TypeError, ValueError):
            raise HTTPException(400, "update_version_code must be an integer.")
        if version_code < 0:
            raise HTTPException(400, "update_version_code must be non-negative.")
        args.extend(["--update-version-code", str(version_code)])
    apply_update = payload.get("apply", False)
    vision_check = payload.get("vision_check", False)
    if type(apply_update) is not bool or type(vision_check) is not bool:
        raise HTTPException(400, "apply and vision_check must be booleans.")
    if apply_update:
        args.append("--apply")

    vision_detection = None
    if vision_check:
        instance_id = str(payload.get("instance_id") or "").strip()
        settings_enabled = auto_enabled
        snapshot = None
        if not instance_id or settings_enabled is None:
            snapshot = probe_monkey_emulator()
        if not instance_id:
            active = next((item for item in (snapshot or {}).get("instances", [])
                           if item.get("running") and item.get("id")), None)
            instance_id = str(active.get("id") or "") if active else ""
        if settings_enabled is None:
            settings_enabled = bool(((snapshot or {}).get("ant_legion_update_settings") or {}).get("auto_update_enabled"))
        if instance_id:
            try:
                from .vision_intelligence_v5 import detect_ant_legion_update_required
                vision_detection = detect_ant_legion_update_required(instance_id)
            except Exception as exc:
                vision_detection = {"detected": False, "error": str(exc)[:240]}
        else:
            vision_detection = {"detected": False, "reason": "no_running_monkey_emulator_instance"}
        if vision_detection and vision_detection.get("detected") and (settings_enabled or apply_update):
            args.append("--vision-update-required")

    result = _monkey_emulator_action("sync-game-update", *args, timeout=7200)
    if vision_detection is not None:
        result["vision_detection"] = vision_detection
    return result


@app.post('/api/monkey-emulator/create')
def monkey_emulator_create(payload: dict[str, Any]):
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 48:
        raise HTTPException(400, "Instance name must be 1–48 characters.")
    try:
        requested_port = payload.get("adb_port")
        requested_port = int(requested_port) if requested_port is not None else None
        vnc_port = payload.get("vnc_port")
        vnc_port = int(vnc_port) if vnc_port is not None else None
    except (TypeError, ValueError):
        raise HTTPException(400, "ADB and VNC ports must be integers.")
    display = str(payload.get("display") or "auto")
    if display not in {"auto", "gtk", "sdl", "vnc", "none"}:
        raise HTTPException(400, "Unsupported display mode.")
    if (requested_port is not None and not 1024 <= requested_port <= 65535) or \
            (vnc_port is not None and not 5900 <= vnc_port <= 65535):
        raise HTTPException(400, "ADB ports must be 1024–65535; VNC ports must be 5900–65535.")
    if display == "vnc" and vnc_port is None:
        raise HTTPException(400, "VNC display requires vnc_port (5900–65535).")
    probe = _create_preflight(require_base=True)
    adb_port = _allocate_managed_adb_port(requested_port, probe)
    if vnc_port is not None:
        vnc_port = _allocate_port(vnc_port, _fleet_reserved_ports(probe) | {adb_port})
    args = [name, "--adb-port", str(adb_port), "--display", display]
    if vnc_port is not None:
        args.extend(["--vnc-port", str(vnc_port)])
    result = _monkey_emulator_action("create", *args, timeout=180)
    result["adb_port"] = (result.get("result") or {}).get("adb_port", adb_port)
    result["vnc_port"] = vnc_port
    return result


@app.post('/api/monkey-emulator/clone')
def monkey_emulator_clone(payload: dict[str, Any]):
    instance_id = str(payload.get("instance_id") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid source instance_id is required.")
    if len(name) > 48:
        raise HTTPException(400, "Clone name must be at most 48 characters.")
    try:
        requested_port = payload.get("adb_port")
        requested_port = int(requested_port) if requested_port is not None else None
        vnc_port = payload.get("vnc_port")
        vnc_port = int(vnc_port) if vnc_port is not None else None
    except (TypeError, ValueError):
        raise HTTPException(400, "ADB and VNC ports must be integers.")
    if requested_port is not None and not 1024 <= requested_port <= 65535:
        raise HTTPException(400, "ADB ports must be 1024–65535.")
    if vnc_port is not None and not 5900 <= vnc_port <= 65535:
        raise HTTPException(400, "VNC ports must be 5900–65535.")
    probe = _create_preflight(require_base=False)
    adb_port = _allocate_managed_adb_port(requested_port, probe)
    if vnc_port is not None:
        vnc_port = _allocate_port(vnc_port, _fleet_reserved_ports(probe) | {adb_port})
    args = [instance_id, name, "--adb-port", str(adb_port)]
    if vnc_port is not None:
        args.extend(["--vnc-port", str(vnc_port)])
    result = _monkey_emulator_action("clone", *args, timeout=180)
    result["adb_port"] = (result.get("result") or {}).get("adb_port", adb_port)
    result["vnc_port"] = vnc_port
    return result


@app.post('/api/monkey-emulator/start')
def monkey_emulator_start(payload: dict[str, Any]):
    instance_id = str(payload.get("instance_id") or "").strip()
    if not instance_id:
        raise HTTPException(400, "instance_id is required.")
    try:
        boot_timeout = int(payload.get("boot_timeout", 240))
    except (TypeError, ValueError):
        raise HTTPException(400, "boot_timeout must be an integer.")
    if not 1 <= boot_timeout <= 900:
        raise HTTPException(400, "boot_timeout must be between 1 and 900 seconds.")
    args = [instance_id, "--boot-timeout", str(boot_timeout)]
    if payload.get("launch_game") is False:
        args.append("--no-launch")
    try:
        launched = _monkey_emulator_action("start", *args, timeout=boot_timeout + 120)
    except HTTPException as exc:
        # Legacy CLI builds raised "already running"; Open must be
        # idempotent, so treat a live guest as success, never an error.
        if exc.status_code == 409 and 'already running' in str(exc.detail).lower():
            launched = {"success": True, "operation": "start",
                        "result": {"id": instance_id, "already_running": True,
                                   "running": True, "boot_verified": False},
                        "readiness": probe_monkey_emulator()}
        else:
            raise
    early = launched.get("result") or {}
    if early.get("qemu_exited_early"):
        raise HTTPException(502, {
            'code': 'qemu_exited_early',
            'message': early.get("message") or 'QEMU exited immediately before Android could boot.',
            'next_step': early.get("next_step") or 'Try Start again; if it repeats, run Auto-Setup to repair QEMU.',
            'exit_code': early.get("exit_code"),
        })
    result = launched.get("result") or {}
    adb_link = None
    discovery = None
    if result.get("boot_verified"):
        try:
            snapshot = _monkey_emulator_cli("status", timeout=60)
            item = next((entry for entry in snapshot.get("instances", [])
                         if str(entry.get("id")) == instance_id), None)
            if item:
                serial = f"127.0.0.1:{int(item['adb_port'])}"
                output = connect_adb_device(serial)
                adb_link = {"connected": True, "serial": serial, "output": output}
                discovery = discover_and_register_instances()
        except Exception as exc:
            logging.getLogger(__name__).warning("Monkey MultiPlayer guest booted but ADB fleet linking failed: %s", exc)
            adb_link = {"connected": False, "error": str(exc)[:240]}
    return {**launched, "adb_link": adb_link, "fleet_discovery": discovery}

@app.post('/api/monkey-emulator/stop')
def monkey_emulator_stop(payload: dict[str, Any]):
    instance_id = str(payload.get("instance_id") or "").strip()
    if not instance_id:
        raise HTTPException(400, "instance_id is required.")
    return _monkey_emulator_action("stop", instance_id, timeout=45)


def _delete_managed_nest(managed_id: str) -> dict[str, Any]:
    """Delete one managed QEMU nest via CLI; refuses while it is running."""
    if not managed_id or len(managed_id) > 100 or "/" in managed_id or "\\" in managed_id:
        raise HTTPException(400, "A valid instance_id is required.")
    result = _monkey_emulator_action("delete", managed_id, timeout=120)
    with connect() as db:
        db.execute("DELETE FROM android_instances WHERE discovery_key=?",
                   (f"monkeyemu:{managed_id}",))
    return {**result, "deleted": True, "id": managed_id,
            "message": (result.get("result") or {}).get("message")
                       or "Deleted managed nest."}


@app.delete('/api/monkey-emulator/instance/{instance_id}')
@app.delete('/api/monkey-emulator/instances/{instance_id}')
def monkey_emulator_delete(instance_id: str):
    return _delete_managed_nest(instance_id)


@app.delete('/api/instances/{instance_id}')
def delete_instance(instance_id: str):
    """Delete a managed/planned nest. External emulators are refused.

    Accepts the fleet (DB) id from /api/instances or /api/state; a managed
    guest id is also accepted for direct MultiPlayer callers.
    """
    with connect() as db:
        row = db.execute(
            "SELECT id,name,provider,emulator_engine,emulator_state,discovery_key "
            "FROM android_instances WHERE id=?", (instance_id,),
        ).fetchone()
    if row is None:
        # Direct managed-guest id (not yet mirrored into the fleet DB).
        return _delete_managed_nest(instance_id)
    discovery_key = str(row["discovery_key"] or "")
    engine = str(row["emulator_engine"] or row["provider"] or "")
    if discovery_key.startswith("monkeyemu:") or engine == "MonkeyEmu":
        if str(row["emulator_state"] or "").lower() == "running":
            raise HTTPException(409, {
                "code": "instance_running",
                "message": "Stop this nest before deleting it.",
                "next_step": "Stop the nest, then delete it.",
            })
        managed_id = discovery_key.split(":", 1)[1] if ":" in discovery_key else instance_id
        result = _delete_managed_nest(managed_id)
        return {**result, "id": instance_id, "managed_instance_id": managed_id}
    if engine in {"LDPlayer", "BlueStacks", "MEmu", "Nox", "ADB"} or discovery_key:
        raise HTTPException(409, {
            "code": "external_instance",
            "message": (f"External {engine or 'emulator'} nest — delete it inside "
                        "that emulator; MonkeyBot only mirrors it."),
            "next_step": "Remove it in its own emulator, then rescan.",
        })
    if str(row["emulator_state"] or "").lower() == "running":
        raise HTTPException(409, {
            "code": "instance_running",
            "message": "Stop this nest before deleting it.",
            "next_step": "Stop the nest, then delete it.",
        })
    with connect() as db:
        db.execute("DELETE FROM android_instances WHERE id=?", (instance_id,))
    return {"success": True, "deleted": True, "id": instance_id,
            "message": f"Deleted planned nest {row['name']}."}


@app.get('/api/monkey-emulator/instances')
def monkey_emulator_instances():
    """List Monkey MultiPlayer groups and live guest/process status."""
    result = _monkey_emulator_cli("instance-manager-status", timeout=90)
    for item in result.get("instances", []):
        with _FRAME_CAPTURE_LOCK:
            last = _FRAME_CAPTURE_TIMES.get(str(item.get("id")))
            item["fps"] = (round(min(60.0, 1.0 / max(0.01, time.monotonic() - last)), 1)
                            if item.get("running") and last is not None
                            and time.monotonic() - last <= 5 else None)
        if not item.get("running"):
            item["cpu_percent"] = item["ram_mb"] = item["fps"] = None
            item["state_label"] = "Stopped"
            item["can_delete"] = True
            item["delete_reason"] = "Stopped managed nest can be deleted."
        else:
            if item.get("state_label") == "Ant Legion Active" and not item.get("runtime_verified"):
                item["state_label"] = ("Android Ready — game not verified"
                                       if item.get("boot_verified")
                                       else "Running — boot not verified")
            item["can_delete"] = False
            item["delete_reason"] = "Stop this nest before deleting it."
        item["can_launch"] = True
        item["launch_reason"] = (
            "Already running — Open brings Ant Legion forward."
            if item.get("running") else "Ready to start this managed nest."
        )
        item.setdefault("thumbnail_url", f"/api/monkey-emulator/instances/{item.get('id')}/thumbnail")
    rows = result.get("instances") or []
    result["counts"] = {
        "total": len(rows),
        "running": sum(1 for row in rows if row.get("running")),
        "stopped": sum(1 for row in rows if not row.get("running")),
        "boot_verified": sum(1 for row in rows if row.get("running") and row.get("boot_verified")),
        "active": sum(1 for row in rows if row.get("running") and row.get("runtime_verified")
                      and row.get("game_foreground_verified")),
    }
    return result


@app.get('/api/monkey-emulator/instances/{instance_id}/thumbnail')
def monkey_emulator_instance_thumbnail(instance_id: str):
    """Return a real QMP framebuffer PNG, or 204 when the instance is stopped/unavailable."""
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    status = _monkey_emulator_cli("instance-manager-status", timeout=90)
    item = next((entry for entry in status.get("instances", []) if str(entry.get("id")) == instance_id), None)
    if item is None:
        raise HTTPException(404, "Monkey Emulator instance was not found.")
    if not item.get("running"):
        return Response(status_code=204)
    frame = _monkey_emulator_cli("capture-frame", instance_id, "--format", "ppm", timeout=30)
    with _FRAME_CAPTURE_LOCK:
        _FRAME_CAPTURE_TIMES[instance_id] = time.monotonic()
    path = Path(str(frame.get("path") or ""))
    try:
        from PIL import Image
        import io
        with Image.open(path) as image:
            output = io.BytesIO()
            image.save(output, format="PNG")
        return Response(output.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})
    except (OSError, ImportError, ValueError):
        return Response(status_code=204)
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


@app.post('/api/monkey-emulator/groups')
def monkey_emulator_create_group(payload: dict[str, Any]):
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 32 or any(ord(char) < 32 for char in name):
        raise HTTPException(400, "Group names must contain 1–32 printable characters.")
    return _monkey_emulator_action("create-group", name, timeout=30)


@app.post('/api/monkey-emulator/instance/{instance_id}/group')
def monkey_emulator_set_group(instance_id: str, payload: dict[str, Any]):
    group = str(payload.get("group") or "").strip()
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    if not group or len(group) > 32:
        raise HTTPException(400, "A valid group is required.")
    return _monkey_emulator_action("set-group", instance_id, group, timeout=30)


@app.post('/api/monkey-emulator/instance/{instance_id}/snapshot')
def monkey_emulator_snapshot(instance_id: str):
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    snapshot = _monkey_emulator_cli("status", timeout=60)
    item = next((entry for entry in snapshot.get("instances", [])
                 if str(entry.get("id")) == instance_id), None)
    if not item:
        raise HTTPException(404, "Monkey Emulator instance was not found.")
    was_running = bool(item.get("running"))
    was_foreground = bool(item.get("game_foreground_verified"))
    if was_running:
        _monkey_emulator_action("stop", instance_id, timeout=60)
    backup = None
    restart_error = None
    try:
        backup = _monkey_emulator_action("snapshot", instance_id, "--label", "manual", timeout=3600)
    finally:
        if was_running:
            try:
                _monkey_emulator_action("start", instance_id, "--boot-timeout", "300",
                                        "--no-launch", timeout=480)
                if was_foreground:
                    _monkey_emulator_action("verify", instance_id, timeout=180)
            except Exception as exc:
                restart_error = str(exc)[:240]
    if backup is not None:
        backup["restored_running_state"] = was_running
        backup["restart_error"] = restart_error
    return backup

@app.get('/api/monkey-emulator/instance/{instance_id}/snapshots')
def monkey_emulator_snapshots(instance_id: str):
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    return _monkey_emulator_cli("snapshots", instance_id, timeout=45)


@app.post('/api/monkey-emulator/instance/{instance_id}/restore')
def monkey_emulator_restore_snapshot(instance_id: str, payload: dict[str, Any]):
    snapshot_id = str(payload.get("snapshot_id") or "").strip()
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    if not snapshot_id or len(snapshot_id) > 100 or "/" in snapshot_id or "\\" in snapshot_id:
        raise HTTPException(400, "A valid snapshot_id is required.")
    return _monkey_emulator_action("restore-snapshot", instance_id, snapshot_id, timeout=3600)


@app.post('/api/monkey-emulator/instance/{instance_id}/settings')
def monkey_emulator_instance_settings(instance_id: str, payload: dict[str, Any]):
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    args: list[str] = [instance_id]
    boolean_flags = {
        "eco_mode": "--eco-mode",
        "mute_android_system": "--mute-android-system",
        "remember_window": "--remember-window",
    }
    for field, flag in boolean_flags.items():
        value = payload.get(field)
        if value is not None:
            if type(value) is not bool:
                raise HTTPException(400, field + " must be a boolean.")
            args.extend([flag, "true" if value else "false"])
    if payload.get("eco_fps") is not None:
        try:
            fps = int(payload["eco_fps"])
        except (TypeError, ValueError):
            raise HTTPException(400, "eco_fps must be an integer.")
        if not 10 <= fps <= 60:
            raise HTTPException(400, "eco_fps must be between 10 and 60.")
        args.extend(["--eco-fps", str(fps)])
    geometry = payload.get("window_geometry")
    if geometry is not None:
        value = str(geometry).strip()
        if len(value) > 64 or not re.fullmatch(r"\d{3,4}x\d{3,4}(?:[+-]\d{1,5}){0,2}", value):
            raise HTTPException(400, "window_geometry is invalid.")
        args.extend(["--window-geometry", value])
    display = payload.get("display_mode")
    if display is not None:
        if display not in {"auto", "gtk", "sdl", "vnc", "none"}:
            raise HTTPException(400, "Unsupported display mode.")
        args.extend(["--display", display])
    return _monkey_emulator_action("configure", *args, timeout=45)


@app.post('/api/monkey-emulator/open-player')
def monkey_emulator_open_player(payload: dict[str, Any]):
    """Launch the native portrait player, optionally positioned by the fleet arranger."""
    instance_id = str(payload.get("instance_id") or "").strip()
    if not instance_id or len(instance_id) > 100 or "/" in instance_id or "\\" in instance_id:
        raise HTTPException(400, "A valid instance_id is required.")
    window_geometry = payload.get("window_geometry")
    if window_geometry is not None:
        window_geometry = str(window_geometry).strip()
        if len(window_geometry) > 64 or not re.fullmatch(r"\d{3,4}x\d{3,4}(?:[+-]\d{1,5}){0,2}", window_geometry):
            raise HTTPException(400, "window_geometry is invalid.")
    launcher = Path(__file__).resolve().parent / "multiplayer_launcher.py"
    if not launcher.is_file():
        raise HTTPException(503, "Monkey MultiPlayer launcher is not installed in this MonkeyBot build.")
    command = [sys.executable, "-m", "app.multiplayer_launcher", "--instance-id", instance_id]
    if window_geometry:
        command.extend(["--window-geometry", window_geometry])
    try:
        subprocess.Popen(
            command,
            cwd=str(launcher.parents[1]),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=(os.name != "nt"),
            **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
        )
    except OSError as exc:
        raise HTTPException(503, f"Could not open the portrait player: {str(exc)[:180]}") from exc
    return {"success": True, "instance_id": instance_id, "message": "Portrait player launched."}


@app.post('/api/monkey-emulator/open-multiplayer')
def monkey_emulator_open_multiplayer():
    """Open the standalone manager window on the local host."""
    launcher = Path(__file__).resolve().parent / "multiplayer_launcher.py"
    if not launcher.is_file():
        raise HTTPException(503, "Monkey MultiPlayer launcher is not installed in this MonkeyBot build.")
    try:
        subprocess.Popen(
            [sys.executable, "-m", "app.multiplayer_launcher", "--url", "http://localhost:8000/?view=multiplayer"],
            cwd=str(launcher.parents[1]),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=(os.name != "nt"),
            **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
        )
    except OSError as exc:
        raise HTTPException(503, f"Could not open Monkey MultiPlayer: {str(exc)[:180]}") from exc
    return {"success": True, "message": "Monkey MultiPlayer window launched."}


@app.post('/api/monkey-emulator/arrange-windows')
def monkey_emulator_arrange_windows():
    """Arrange only visible native windows belonging to Monkey Emulator guests."""
    try:
        from .window_arranger import arrange_windows
        return arrange_windows()
    except Exception as exc:
        logging.getLogger(__name__).exception("Native Monkey Emulator window arrangement failed")
        raise HTTPException(502, "Could not arrange Monkey Emulator windows on this host.") from exc


@app.post('/api/monkey-emulator/deploy-android-agent')
def monkey_emulator_deploy_android_agent(payload: dict[str, Any], request: Request):
    """Deploy the supported Android runtime monitor over a verified ADB connection."""
    authorization = request.headers.get("authorization", "")
    desktop_token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    serial = str(payload.get('serial') or '').strip()
    instance_id = str(payload.get('instance_id') or '').strip()
    watchdog = payload.get('watchdog', True)
    if type(watchdog) is not bool:
        raise HTTPException(400, 'watchdog must be a boolean.')
    try:
        return monkey_emulator_manager.deploy_android_agent(
            instance_id=instance_id, serial=serial or None, watchdog=watchdog,
            api_token=desktop_token
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)[:700]) from exc


@app.post('/api/monkey-emulator/auto-provision-all', status_code=202)
def monkey_emulator_auto_provision_all(payload: dict[str, Any], background_tasks: BackgroundTasks,
                                      request: Request):
    """Queue the guided local provisioning flow and return a pollable live progress ID."""
    authorization = request.headers.get("authorization", "")
    desktop_token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    if not desktop_token:
        raise HTTPException(401, "An authenticated local desktop session is required.")
    finalize = payload.get("finalize", False)
    if type(finalize) is not bool:
        raise HTTPException(400, "finalize must be a boolean.")
    job_id = uuid4().hex
    with _AUTO_SETUP_LOCK:
        _AUTO_SETUP_JOBS[job_id] = {
            "job_id": job_id, "state": "queued", "stage": "queued",
            "progress": 0, "message": "Auto-Setup queued on the local MonkeyBot host.",
            "logs": [], "error": None, "created_at": now(), "updated_at": now(),
        }
        # Bound in-memory job history; current requests are never evicted.
        for stale_id in list(_AUTO_SETUP_JOBS)[:-24]:
            _AUTO_SETUP_JOBS.pop(stale_id, None)
    # Start a dedicated host worker now. Starlette background tasks are
    # response-scoped and can appear stuck in queued state behind slow response
    # work; provisioning is a long-running host job with its own status record.
    worker = threading.Thread(
        target=_run_auto_setup_job,
        args=(job_id, finalize, desktop_token),
        name=f"monkey-auto-setup-{job_id[:8]}", daemon=True,
    )
    try:
        worker.start()
    except Exception as exc:
        _set_auto_setup_job(job_id, state="failed", stage="error", progress=0,
                             message=f"Could not start Auto-Setup worker: {type(exc).__name__}.",
                             error=str(exc)[:700], error_type=type(exc).__name__)
    return {"job_id": job_id, "state": "queued", "stage": "queued", "progress": 0}


@app.get('/api/monkey-emulator/auto-provision-all/{job_id}')
def monkey_emulator_auto_provision_progress(job_id: str):
    """Read current setup stage/progress. The endpoint stays on the authenticated local API."""
    with _AUTO_SETUP_LOCK:
        result = _AUTO_SETUP_JOBS.get(job_id)
        snapshot = dict(result) if result else None
    if not snapshot:
        raise HTTPException(404, "Auto-Setup job was not found or has expired.")
    return snapshot


@app.get('/api/monkey-emulator/jobs/{job_id}')
def monkey_emulator_job_progress(job_id: str):
    """Compatibility job resource for clients that poll the generic jobs URL."""
    return monkey_emulator_auto_provision_progress(job_id)


@app.post('/api/monkey-emulator/install-qemu')
def monkey_emulator_install_qemu():
    """Install or detect QEMU/qemu-img using the supported host package manager."""
    try:
        return monkey_emulator_manager.install_qemu()
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)[:600]) from exc
    except OSError as exc:
        raise HTTPException(503, str(exc)[:400]) from exc


@app.post('/api/monkey-emulator/provision-base')
async def monkey_emulator_provision_base(request: Request):
    """Import a local disk with computed SHA-256 or fetch via a verified HTTPS manifest."""
    staged = None
    try:
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            payload = await request.json()
            result = monkey_emulator_manager.provision_base(
                source_path=payload.get("source_path"),
                url=payload.get("url"),
                sha256=payload.get("sha256") or None,
                manifest_url=payload.get("manifest_url") or None,
            )
            return result
        staged, actual, filename = await monkey_emulator_manager.stage_upload(
            request, {".qcow2", ".img", ".raw", ".vmdk", ".iso"}, monkey_emulator_manager.MAX_DISK_UPLOAD
        )
        # stage_upload always computes SHA-256 and verifies X-Content-SHA256
        # automatically when the caller supplies one. The header is optional.
        result = monkey_emulator_manager.provision_base(source_path=str(staged), sha256=actual)
        result["filename"] = filename
        result["uploaded_sha256"] = actual
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)[:700]) from exc
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


@app.post('/api/monkey-emulator/install-apk')
async def monkey_emulator_install_apk(request: Request):
    """Sideload a user-selected Ant Legion APK and verify com.global.antgame exists."""
    staged = None
    try:
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            payload = await request.json()
            apk = Path(str(payload.get("apk_path") or "")).expanduser().resolve(strict=True)
            instance_id = str(payload.get("instance_id") or "").strip() or None
            if apk.suffix.lower() not in {".apk", ".xapk"} or not apk.is_file():
                raise HTTPException(400, "Provide an existing .apk or .xapk file on the MonkeyBot host.")
            result = monkey_emulator_manager.install_apk(str(apk), instance_id)
            return result
        staged, _digest, filename = await monkey_emulator_manager.stage_upload(
            request, {".apk", ".xapk"}, monkey_emulator_manager.MAX_APK_UPLOAD
        )
        instance_id = str(request.query_params.get("instance_id") or "").strip() or None
        result = monkey_emulator_manager.install_apk(str(staged), instance_id)
        result["filename"] = filename
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)[:700]) from exc
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


@app.post('/api/monkey-emulator/launch')
def monkey_emulator_launch(payload: dict[str, Any] | None = None):
    """Create MonkeyEmu-01 when needed, boot and verify Android, launch Ant Legion, and link ADB."""
    payload = payload or {}
    try:
        launched = monkey_emulator_manager.launch(
            name=str(payload.get("name") or "MonkeyEmu-01"),
            adb_port=max(MANAGED_ADB_PORT_START, int(payload.get("adb_port", MANAGED_ADB_PORT_START))),
            vnc_port=int(payload.get("vnc_port", 5901)),
            display=str(payload.get("display") or "auto"),
            boot_timeout=int(payload.get("boot_timeout", 300)),
        )
        result = launched.get("result") or {}
        serial = str(result.get("serial") or
                     f"127.0.0.1:{int(result.get('adb_port') or max(MANAGED_ADB_PORT_START, int(payload.get('adb_port', MANAGED_ADB_PORT_START))))}")
        adb_link = None
        discovery = None
        if result.get("boot_verified"):
            try:
                adb_output = connect_adb_device(serial)
                adb_link = {"connected": True, "serial": serial, "output": adb_output}
                discovery = discover_and_register_instances()
            except Exception as exc:
                logging.getLogger(__name__).warning("Monkey Emulator boot verified but ADB fleet linking failed: %s", exc)
                adb_link = {"connected": False, "serial": serial, "error": str(exc)[:240]}
        return {**launched, "adb_link": adb_link, "fleet_discovery": discovery}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)[:700]) from exc


@app.post('/api/adb/connect')
def connect_adb(payload: dict[str, Any]):
    """Connect a user-supplied Android TCP/IP transport using the local ADB binary."""
    endpoint = str(payload.get('endpoint') or payload.get('address') or '').strip()
    try:
        output = connect_adb_device(endpoint)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    try:
        # A user-supplied ADB endpoint is an explicit link: that one
        # transport joins the fleet, other generic ADB stays excluded.
        discovery = discover_and_register_instances(
            linked_discovery_keys={f"adb:{endpoint.casefold()}"})
    except Exception:
        logging.getLogger(__name__).exception("ADB connected but fleet refresh failed")
        discovery = {'supported': True, 'discovered': 0, 'instances': []}
    return {'connected': True, 'endpoint': endpoint, 'output': output, 'discovery': discovery}


class FarmPresetCreate(BaseModel):
    preset_id: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=100)
    preset: dict[str, Any] = Field(default_factory=dict)
    routines: list[str] = Field(default_factory=list)
    routine_order: list[str] = Field(default_factory=list)
    execution_rules: dict[str, Any] = Field(default_factory=dict)


@app.get('/api/presets')
def list_farm_presets():
    """Return persisted user-created farm presets for MultiPlayer assignment."""
    with connect() as db:
        rows = db.execute('SELECT preset_id,label,preset_json,created_at,updated_at FROM farm_presets ORDER BY label').fetchall()
    custom = []
    for row in rows:
        try:
            config = json.loads(row['preset_json'])
        except (TypeError, ValueError):
            continue
        custom.append({'preset_id': row['preset_id'], 'label': row['label'], 'preset': config,
                       'created_at': row['created_at'], 'updated_at': row['updated_at']})
    built_in = [
        {'preset_id': key, 'label': value[0], 'category': value[1], 'preset': value[2]}
        for key, value in CATALOG.items()
    ]
    # Keep the stable daily-login preset available even if an older automation
    # module is loaded by a packaged runtime.
    if not any(item['preset_id'] == 'daily_login_rewards' for item in built_in):
        built_in.insert(0, {
            'preset_id': 'daily_login_rewards',
            'label': 'Daily Login Rewards',
            'category': 'Daily & Base',
            'preset': {'claim_available_only': True},
        })
    return {'built_in': built_in, 'custom': custom}


@app.post('/api/presets', status_code=status.HTTP_201_CREATED)
def create_farm_preset(payload: FarmPresetCreate):
    """Persist a named farm preset; assignment never starts or executes a routine."""
    preset_id = payload.preset_id.strip()
    label = payload.label.strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', preset_id) or not label:
        raise HTTPException(422, 'preset_id must use letters, numbers, dot, underscore or hyphen; label must not be blank')
    preset_config = dict(payload.preset)
    preset_config.setdefault('routines', payload.routines)
    preset_config.setdefault('routine_order', payload.routine_order)
    preset_config.setdefault('execution_rules', payload.execution_rules)
    serialized = json.dumps(preset_config, separators=(',', ':'), sort_keys=True)
    if len(serialized) > 20000:
        raise HTTPException(413, 'Preset configuration exceeds 20 KB')
    timestamp = now()
    with connect() as db:
        if db.execute('SELECT 1 FROM farm_presets WHERE preset_id=?', (preset_id,)).fetchone():
            raise HTTPException(409, 'A preset with this ID already exists')
        db.execute('INSERT INTO farm_presets(preset_id,label,preset_json,created_at,updated_at) VALUES(?,?,?,?,?)',
                   (preset_id, label, serialized, timestamp, timestamp))
    return {'preset_id': preset_id, 'label': label, 'preset': preset_config,
            'created_at': timestamp, 'updated_at': timestamp}


@app.post('/api/instances/{instance_id}/farm-preset')
def assign_instance_farm_preset(instance_id: str, payload: dict[str, Any]):
    """Persist a preset assignment for an existing Android/Monkey Emulator instance."""
    preset_id = str(payload.get('preset_id') or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', preset_id):
        raise HTTPException(422, 'A valid preset_id is required')
    timestamp = now()
    with connect() as db:
        if not db.execute('SELECT 1 FROM android_instances WHERE id=?', (instance_id,)).fetchone():
            raise HTTPException(404, 'Android instance not found')
        custom_preset = db.execute('SELECT label,preset_json FROM farm_presets WHERE preset_id=?', (preset_id,)).fetchone()
        builtin_preset = CATALOG.get(preset_id)
        if custom_preset is None and builtin_preset is None:
            raise HTTPException(404, 'Farm preset not found')
        db.execute('''INSERT INTO instance_farm_presets(instance_id,preset_id,assigned_at,updated_at)
            VALUES(?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET
            preset_id=excluded.preset_id,updated_at=excluded.updated_at''',
            (instance_id, preset_id, timestamp, timestamp))
        row = db.execute('SELECT instance_id,preset_id,assigned_at,updated_at FROM instance_farm_presets WHERE instance_id=?',
                         (instance_id,)).fetchone()
    if custom_preset is not None:
        label, config = custom_preset['label'], json.loads(custom_preset['preset_json'])
    else:
        label, _category, config = builtin_preset[:3]
    return {'instance_id': row['instance_id'], 'preset_id': row['preset_id'],
            'label': label, 'preset': config,
            'assigned_at': row['assigned_at'], 'updated_at': row['updated_at']}

def _enforce_protected_bot_off(db, rows) -> list[str]:
    """Clear stale BOT ON / queued work for the protected Frosty slot.

    Enforcement only: never launches, selects, taps, or closes the
    emulator Beard is playing.  Returns the protected instance ids.
    """
    protected = [dict(row) for row in rows if is_protected_instance(row)]
    for row in protected:
        active = db.execute("""SELECT COUNT(*) FROM automation_tasks
            WHERE instance_id=? AND status IN ('queued','claimed','running')""",
            (row['id'],)).fetchone()[0]
        included = db.execute("""SELECT COUNT(*) FROM instance_characters
            WHERE instance_id=? AND include_in_rotation=1""", (row['id'],)).fetchone()[0]
        if not row.get('bot_enabled') and not active and not included:
            continue
        db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                   (now(), row['id']))
        db.execute("""UPDATE automation_tasks SET status='cancelled',updated_at=?,
            last_error=? WHERE instance_id=? AND status='queued'""",
                   (now(), PROTECTED_MESSAGE, row['id']))
        db.execute("""UPDATE automation_tasks SET status='blocked',updated_at=?,
            claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,last_error=?
            WHERE instance_id=? AND status IN ('claimed','running')""",
                   (now(), PROTECTED_MESSAGE, row['id']))
        db.execute("""UPDATE instance_characters SET include_in_rotation=0,updated_at=?
            WHERE instance_id=?""", (now(), row['id']))
    return [str(row['id']) for row in protected]


@app.get('/api/instances')
def list_instances(include_external: bool = False):
    """Canonical fleet by default; include_external is the explicit opt-in."""
    _maybe_rediscover_instances()
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at,discovery_key,emulator_engine,emulator_index,adb_port,
            emulator_state,console_path,bot_enabled,adb_status,adb_message,explicitly_linked
            FROM android_instances
            WHERE provider IS NULL OR provider NOT LIKE '%(retired)'
            ORDER BY provider,emulator_index IS NULL,emulator_index,name,created_at''').fetchall()
        _enforce_protected_bot_off(db, rows)
        linked_ids = _linked_instance_ids(db)
    return _canonical_responses(rows, linked_ids, include_external)

def _character_response(row):
    return {
        "id": row["id"],
        "instance_id": row["instance_id"],
        "sort_order": int(row["sort_order"]),
        "game_state": row["game_state"],
        "character_name": row["character_name"],
        "nest_name": row["character_name"],
        "queen_level": row["queen_level"],
        "server_number": row["server_number"],
        "scanned_at": row["scanned_at"] or row["discovered_at"],
        "alliance_tag": row["alliance_tag"],
        "is_active": bool(row["is_active"]),
        "include_in_rotation": bool(row["include_in_rotation"]) and not is_protected_character(row),
        "protected_manual": is_protected_character(row),
        "discovered_at": row["discovered_at"],
    }


@app.get('/api/state')
def get_api_state(include_external: bool = False):
    """Return the live fleet snapshot with the latest persisted character scan records."""
    with connect() as db:
        instance_rows = db.execute("""SELECT * FROM android_instances
            WHERE provider IS NULL OR provider NOT LIKE '%(retired)'
            ORDER BY provider,emulator_index IS NULL,emulator_index,name,created_at""").fetchall()
        character_rows = db.execute("""SELECT * FROM instance_characters
            ORDER BY instance_id,sort_order,id""").fetchall()
        _enforce_protected_bot_off(db, instance_rows)
        linked_ids = _linked_instance_ids(db)
    characters = [_character_response(row) for row in character_rows]
    latest_by_instance = {}
    for character in characters:
        current = latest_by_instance.get(character["instance_id"])
        if not current or str(character.get("scanned_at") or "") > str(current):
            latest_by_instance[character["instance_id"]] = character.get("scanned_at")
    instances = _canonical_responses(instance_rows, linked_ids, include_external)
    fleet_ids = {item["id"] for item in instances}
    characters = [c for c in characters if c["instance_id"] in fleet_ids]
    latest_by_instance = {k: v for k, v in latest_by_instance.items()
                          if k in fleet_ids}
    return {
        "instances": instances,
        "counts": _fleet_counts(instances),
        "characters": characters,
        "latest_character_scan_by_instance": latest_by_instance,
        "routine_catalog": {
            key: {"label": entry[0], "group": entry[1],
                  "verified_by_dev": bool(entry[3]) if len(entry) > 3 else False}
            for key, entry in CATALOG.items()
        },
    }


@app.get('/api/instances/{instance_id}/characters')
def list_instance_characters(instance_id: str):
    with connect() as db:
        instance = db.execute("SELECT id FROM android_instances WHERE id=?", (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, "Android emulator instance not found.")
        rows = db.execute("""SELECT * FROM instance_characters
            WHERE instance_id=? ORDER BY sort_order,id""", (instance_id,)).fetchall()
    characters = [_character_response(row) for row in rows]
    latest_scan_at = max((str(item.get("scanned_at") or "") for item in characters), default=None) or None
    return {"instance_id": instance_id, "characters": characters, "latest_scan_at": latest_scan_at}


@app.get('/api/characters')
def list_all_instance_characters():
    with connect() as db:
        rows = db.execute("""SELECT * FROM instance_characters
            ORDER BY instance_id,sort_order,id""").fetchall()
    return {"characters": [_character_response(row) for row in rows]}


@app.post('/api/instances/{instance_id}/characters/scan')
@app.post('/api/instances/{instance_id}/characters/rescan')
def rescan_instance_characters(instance_id: str):
    if not WINDOWS_ONLY:
        raise HTTPException(501, "Live Manage Char. discovery is available only in MonkeyBot Desktop on Windows.")
    with connect() as db:
        instance = db.execute("""SELECT id,emulator_engine,emulator_state,status,console_path,
            emulator_index,endpoint FROM android_instances WHERE id=?""", (instance_id,)).fetchone()
    if not instance:
        raise HTTPException(404, "Android emulator instance not found.")
    if (instance["emulator_engine"] != "LDPlayer" or
            str(instance["emulator_state"] or "").lower() != "running" or
            str(instance["status"] or "").lower() != "online"):
        raise HTTPException(409, "Launch this LDPlayer slot and open the Ant Legion Nest HUD before scanning characters.")
    try:
        adb_path = find_adb_for_console(str(instance["console_path"] or ""))
        adb_serial = resolve_ldplayer_adb_serial(
            str(instance["console_path"]), int(instance["emulator_index"]),
            adb_path=adb_path, known_serial=instance["endpoint"], timeout=20,
        )
        # Scan only logs the roster + active main account; it never
        # switches characters.  Exactly one active exact identity must
        # be proven or the previous roster stays untouched.
        discovered = CharacterSwitcher().scan_all(instance_id, adb_path, adb_serial)
        summary = summarize_scan_roster(discovered)
    except Exception as exc:
        logging.getLogger(__name__).exception("Manage Char. scan failed for %s", instance_id)
        raise HTTPException(409, f"Character discovery stopped safely: {str(exc)[:300]}") from exc

    checked_at = now()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("""SELECT id,game_state,character_name,include_in_rotation
            FROM instance_characters WHERE instance_id=?""", (instance_id,)).fetchall()
        includes = {
            (row["game_state"], row["character_name"]): bool(row["include_in_rotation"])
            for row in previous
        }
        # A deliberate Re-Scan replaces this roster, while preserving the user's
        # Include in Rotation choice for identities that still exist.
        db.execute("DELETE FROM instance_characters WHERE instance_id=?", (instance_id,))
        saved_ids = []
        for card in discovered:
            character_id = character_key(instance_id, card["game_state"], card["character_name"])
            include = includes.get(
                (card["game_state"], card["character_name"]), True
            )
            db.execute("""INSERT INTO instance_characters
                (id,instance_id,sort_order,game_state,character_name,queen_level,server_number,alliance_tag,is_active,
                 include_in_rotation,discovered_at,scanned_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                character_id, instance_id, int(card["sort_order"]), card["game_state"],
                card["character_name"], card.get("queen_level"),
                int(str(card["game_state"])[1:].split(" ", 1)[0]) if str(card["game_state"]).startswith("S") and str(card["game_state"])[1:].split(" ",1)[0].isdigit() else None,
                card.get("alliance_tag"), int(bool(card["is_active"])),
                int(include), checked_at, checked_at, checked_at,
            ))
            saved_ids.append(character_id)
        db.execute("UPDATE android_instances SET characters_scanned_at=?,updated_at=? WHERE id=?",
                   (checked_at, checked_at, instance_id))
        rows = db.execute("""SELECT * FROM instance_characters
            WHERE instance_id=? ORDER BY sort_order,id""", (instance_id,)).fetchall()
    record_execution_log(
        instance_id, "Scan Characters", "SUCCESS",
        "[scan_characters_main_account] Main emulator account is "
        f"{summary['main_account'][1]} ({summary['main_account'][0]}); "
        "roster: " + "; ".join(
            f"{name} ({state})" for state, name in summary["roster"])
        + ". Scan saved the roster without switching characters or "
        "closing the emulator.")
    return {
        "instance_id": instance_id,
        "discovered": len(saved_ids),
        "characters": [_character_response(row) for row in rows],
        "main_account": summary["main_account"],
        "roster": summary["roster"],
        "switched": False,
        "emulator_closed": False,
        "reached_new_character_sentinel": True,
    }


@app.put('/api/instances/{instance_id}/characters/rotation')
def update_character_rotation(instance_id: str, payload: CharacterRotationUpdate):
    selected = list(dict.fromkeys(str(value).strip() for value in payload.included_character_ids if str(value).strip()))
    with connect() as db:
        instance = db.execute("SELECT id FROM android_instances WHERE id=?", (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, "Android emulator instance not found.")
        existing = db.execute("SELECT id,character_name FROM instance_characters WHERE instance_id=?", (instance_id,)).fetchall()
        valid = {row["id"] for row in existing}
        if not payload.explicit_protected_override:
            protected_ids = {row["id"] for row in existing if is_protected_character(row)}
            selected = [value for value in selected if value not in protected_ids]
        unknown = [value for value in selected if value not in valid]
        if unknown:
            raise HTTPException(422, "One or more selected characters do not belong to this LDPlayer slot.")
        db.execute("UPDATE instance_characters SET include_in_rotation=0,updated_at=? WHERE instance_id=?",
                   (now(), instance_id))
        if selected:
            placeholders = ",".join("?" for _ in selected)
            db.execute(f"""UPDATE instance_characters SET include_in_rotation=1,updated_at=?
                WHERE instance_id=? AND id IN ({placeholders})""",
                (now(), instance_id, *selected))
        rows = db.execute("""SELECT * FROM instance_characters
            WHERE instance_id=? ORDER BY sort_order,id""", (instance_id,)).fetchall()
    return {"instance_id": instance_id, "included_count": len(selected),
            "characters": [_character_response(row) for row in rows]}


@app.patch('/api/instances/{instance_id}/characters/{character_id}/include')
def update_character_include(instance_id: str, character_id: str, payload: CharacterIncludeUpdate):
    with connect() as db:
        existing = db.execute(
            "SELECT character_name FROM instance_characters WHERE id=? AND instance_id=?",
            (character_id, instance_id)).fetchone()
        if not existing:
            raise HTTPException(404, "Character roster entry was not found for this LDPlayer slot.")
        if (payload.include_in_rotation and is_protected_character(existing)
                and not payload.explicit_protected_override):
            raise HTTPException(409, PROTECTED_MESSAGE)
        cursor = db.execute("""UPDATE instance_characters SET include_in_rotation=?,updated_at=?
            WHERE id=? AND instance_id=?""",
            (int(payload.include_in_rotation), now(), character_id, instance_id))
        if cursor.rowcount != 1:
            raise HTTPException(404, "Character roster entry was not found for this LDPlayer slot.")
        row = db.execute("SELECT * FROM instance_characters WHERE id=?", (character_id,)).fetchone()
    return _character_response(row)


def _finish_emulator_launch(
    instance_id: str,
    provider: str,
    launcher_path: str,
    emulator_index: int | None,
    discovery_key: str,
    known_serial: str | None,
    adb_port: int | None,
    adb_status: str | None,
):
    """Run the provider-native Ant Legion launch after its emulator starts."""
    record_execution_log(
        instance_id, "Ant Legion Launch", "INFO",
        f"Waiting for {provider} to stabilize before opening Ant Legion.",
    )
    try:
        def log_event(level, message):
            record_execution_log(instance_id, "Ant Legion Launch", level, message)

        game = launch_ant_legion_for_emulator(
            provider=provider,
            launcher_path=launcher_path,
            emulator_index=emulator_index,
            discovery_key=discovery_key,
            adb_status=adb_status,
            adb_port=adb_port,
            known_serial=known_serial,
            log_event=log_event,
        )
        adb_status = game.get("adb_status")
        adb_message = None
        if adb_status == "connected":
            adb_message = "The emulator's ADB device is attached and verified."
        elif adb_status == "not_attached":
            adb_message = (
                "ADB is not attached. Ant Legion opened through the native emulator launcher; "
                "enable local ADB in emulator settings for direct automation."
            )
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='online',
                emulator_state='running',endpoint=COALESCE(?,endpoint),
                adb_status=COALESCE(?,adb_status),adb_message=COALESCE(?,adb_message),
                updated_at=? WHERE id=?""",
                (game.get("serial"), adb_status, adb_message, now(), instance_id))
        record_execution_log(
            instance_id, "Ant Legion Launch", "SUCCESS",
            f"Ant Legion opened through {game.get('launcher', provider)} ({game.get('package', 'package detected')}).",
        )
    except Exception as exc:
        record_execution_log(
            instance_id, "Ant Legion Launch", "ERROR",
            f"{provider} / Ant Legion startup failed: {exc}",
        )
        logging.getLogger(__name__).exception("%s / Ant Legion background launch failed", provider)
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='error',
                emulator_state='error',adb_message=?,updated_at=? WHERE id=?""",
                (str(exc)[:400], now(), instance_id))


@app.post('/api/instances/{instance_id}/launch')
def launch_instance(instance_id: str, background_tasks: BackgroundTasks):
    with connect() as db:
        row = db.execute('''SELECT id,name,provider,emulator_engine,emulator_index,
            adb_port,endpoint,console_path,discovery_key,emulator_state,adb_status,adb_message
            FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'Android emulator instance not found')

    provider = str(row['emulator_engine'] or row['provider'] or '')
    discovery_key = str(row['discovery_key'] or '')
    if provider == 'MonkeyEmu' or discovery_key.startswith('monkeyemu:'):
        # One Launch/Open contract for every can_launch row: managed guests
        # delegate to the idempotent MultiPlayer start path.
        managed_id = discovery_key.split(':', 1)[1] if ':' in discovery_key else instance_id
        started = monkey_emulator_start({'instance_id': managed_id})
        result = started.get('result') or {}
        return {
            'id': instance_id, 'managed_instance_id': managed_id,
            'name': row['name'], 'provider': 'MonkeyEmu',
            'launch_requested': not bool(result.get('already_running')),
            'already_running': bool(result.get('already_running')),
            'game_launch_requested': True,
            'emulator_state': 'running' if result.get('running', True) else 'starting',
            'status': 'online' if result.get('boot_verified') else 'provisioning',
            'boot_verified': bool(result.get('boot_verified')),
            'message': result.get('message') or 'Managed nest start requested; Ant Legion will open after boot.',
            'result': result,
        }
    supported = {'LDPlayer', 'BlueStacks', 'MEmu', 'Nox'}
    if provider not in supported or not row['console_path']:
        raise HTTPException(
            409,
            'This device has no supported emulator manager. Only LDPlayer, BlueStacks 5, MEmu, and Nox can be powered on.',
        )

    # BlueStacks relies on ADB for the Ant Legion launch path. Do not start a
    # half-configured instance and then silently fail to open the app.
    if provider == 'BlueStacks' and row['adb_status'] == 'disabled':
        note = row['adb_message'] or (
            'Enable ADB access in BlueStacks settings. MonkeyBot will not modify bluestacks.conf.'
        )
        record_execution_log(instance_id, "Emulator Launch", "WARN", note)
        raise HTTPException(409, note)

    launch_requested = row['emulator_state'] != 'running'
    record_execution_log(
        instance_id, "Emulator Launch", "INFO",
        f"Operator requested Launch & Open Ant Legion for {provider}.",
    )
    if launch_requested:
        try:
            launch_emulator_instance(
                provider=provider,
                launcher_path=row['console_path'],
                emulator_index=row['emulator_index'],
                discovery_key=row['discovery_key'] or '',
            )
            record_execution_log(
                instance_id, "Emulator Launch", "SUCCESS",
                f"{provider} launch command accepted for {row['name']}.",
            )
        except (FileNotFoundError, ValueError, RuntimeError, OSError, TimeoutError) as exc:
            record_execution_log(
                instance_id, "Emulator Launch", "ERROR",
                f"{provider} launch rejected: {exc}",
            )
            raise HTTPException(409, str(exc)) from exc

    if launch_requested:
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='provisioning',
                emulator_state='starting',updated_at=? WHERE id=?""", (now(), instance_id))

    background_tasks.add_task(
        _finish_emulator_launch,
        instance_id,
        provider,
        row['console_path'],
        row['emulator_index'],
        row['discovery_key'] or '',
        row['endpoint'],
        row['adb_port'],
        row['adb_status'],
    )
    record_execution_log(
        instance_id, "Ant Legion Launch", "INFO",
        "Background launch monitor started. The emulator will stabilize for five seconds before Ant Legion opens.",
    )
    return {
        'id': instance_id,
        'name': row['name'],
        'provider': provider,
        'launch_requested': launch_requested,
        'already_running': not launch_requested,
        'game_launch_requested': True,
        'emulator_state': 'starting' if launch_requested else 'running',
        'status': 'provisioning' if launch_requested else 'online',
        'stabilization_seconds': 5,
        'message': (f'{provider} launch requested. Ant Legion will open after the emulator stabilizes.'
                    if launch_requested else
                    f'Already running in {provider} — Ant Legion is being brought forward.'),
    }

def _character_rotation_response(instance_id: str, character_count: int,
                                 rotation_state: dict, *, already: bool = False) -> dict:
    """Honest rotation start response: queued is not running.

    A rotation thread can be alive while host admission is budget 0, in
    which case no slot runs and BOT stays OFF. Say so, with the named
    code, instead of claiming execution started (2026-12-24 live stall:
    "rotation started for 6 characters", Daily Quest queued, BOT OFF).
    """
    slots = rotation_state.get("slots") or []
    slot = next((item for item in slots
                 if str(item.get("instance_id")) == str(instance_id)), None)
    admission = rotation_state.get("admission") or {}
    capacity = rotation_state.get("capacity") or {}
    effective = admission.get("effective_concurrency")
    if effective is None:
        effective = capacity.get("effective_concurrency")
    slot_state = str((slot or {}).get("state") or "")
    running = slot_state == "running" or (
        slot is None and effective is None)  # legacy/mocked state: unknown
    if running:
        return {
            "instance_id": instance_id,
            "character_rotation": True,
            "character_count": character_count,
            "queued_count": 0,
            "execution_started": True,
            "status": "running",
            "failure_code": None,
            "bot_enabled": True,
            "message": (
                "This LDPlayer slot is already participating in the ordered "
                "character rotation." if already else
                f"Character rotation started (main account first; switch only after all selected routines succeed) for "
                f"{character_count} selected character(s)."),
        }
    code = str(admission.get("failure_code")
               or (slot or {}).get("failure_code")
               or capacity.get("failure_code")
               or "rotation_queued")
    detail = str(admission.get("message") or (slot or {}).get("message")
                 or capacity.get("message") or "Waiting for a free rotation slot.")
    return {
        "instance_id": instance_id,
        "character_rotation": True,
        "character_count": character_count,
        "queued_count": character_count,
        "execution_started": False,
        "status": "queued_waiting_host" if code != "rotation_queued" else "queued",
        "failure_code": code,
        "bot_enabled": False,
        "message": (
            f"Character rotation QUEUED (main account first) for {character_count} "
            f"selected character(s) but NOT running yet. {detail}"),
    }


@app.post('/api/instances/{instance_id}/start-bot')
def start_instance_bot(instance_id: str, explicit_protected_override: bool = False):
    """Start character rotation (main account first) when a saved roster exists; otherwise use the legacy profile."""
    record_execution_log(instance_id, "Bot Control", "INFO", "Start Bot requested; validating profile, network guard, and due routines.")
    # Launch & Run must use the same ordered character-cycle engine as the
    # explicit rotation queue. Never let a saved roster fall through to the
    # older one-account profile path.
    with connect() as db:
        roster_instance = db.execute("""SELECT id,name,status,emulator_engine,emulator_index,bot_enabled
            FROM android_instances WHERE id=?""", (instance_id,)).fetchone()
        if not roster_instance:
            raise HTTPException(404, 'Android emulator instance not found')
        if is_protected_instance(roster_instance) and not explicit_protected_override:
            _enforce_protected_bot_off(db, [roster_instance])
            raise HTTPException(409, PROTECTED_MESSAGE)
        roster = db.execute("""SELECT id,character_name,include_in_rotation FROM instance_characters
            WHERE instance_id=? ORDER BY sort_order,id""", (instance_id,)).fetchall()
    if roster:
        if roster_instance["emulator_engine"] != "LDPlayer":
            raise HTTPException(409, "Saved character rosters are supported for LDPlayer slots only.")
        selected_characters = [item for item in roster if item["include_in_rotation"]
                               and (explicit_protected_override
                                    or not is_protected_character(item))]
        if not selected_characters:
            raise HTTPException(409, "No characters are included in rotation. Select at least one character in the Fleet roster.")
        if roster_instance["status"] != "online":
            raise HTTPException(409, "Launch the emulator and Ant Legion before starting character rotation.")
        current = datetime.now(timezone.utc)
        with connect() as db:
            refresh_direct_pc_states(db)
            guard = db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
                               (instance_id,)).fetchone()
            checked = datetime.fromisoformat(guard["checked_at"].replace("Z", "+00:00")) if guard else None
            age = (current-checked).total_seconds() if checked else None
            if not guard or not guard["connected"] or age is None or age < 0 or age > 90:
                raise HTTPException(409, "Network Guard is not freshly verified. Character rotation remains paused.")
        rotation_state = rotation_scheduler.status()
        if rotation_state.get("active"):
            existing_ids = {
                str(item.get("instance_id"))
                for item in rotation_state.get("slots", [])
                if item.get("instance_id")
            }
            if instance_id in existing_ids:
                return _character_rotation_response(
                    instance_id, len(selected_characters), rotation_state,
                    already=True)
            raise HTTPException(409, "A rotation queue is already active. Stop or reuse that queue before starting another.")
        try:
            rotation_state = rotation_scheduler.start(
                [instance_id], max_concurrent_slots=1,
                **({"explicit_protected_override": True}
                   if explicit_protected_override else {}))
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(409, f"Character rotation could not start: {str(exc)[:240]}") from exc
        response = _character_rotation_response(
            instance_id, len(selected_characters), rotation_state)
        record_execution_log(
            instance_id, "Character Rotation",
            "SUCCESS" if response["execution_started"] else "WARN",
            response["message"])
        return response

    current = datetime.now(timezone.utc)
    ts = current.isoformat()
    with connect() as db:
        instance = db.execute("""SELECT id,name,status,bot_enabled,emulator_engine,emulator_index,
            adb_port,console_path,endpoint FROM android_instances WHERE id=?""", (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android emulator instance not found')
        engine = str(instance['emulator_engine'] or '')
        if engine not in {'LDPlayer', 'MonkeyEmu'}:
            raise HTTPException(
                409,
                'Direct routine automation is available only for verified LDPlayer and Monkey Emulator guests.',
            )
        if engine == 'MonkeyEmu':
            try:
                qemu_adb_port = int(instance['adb_port'])
            except (TypeError, ValueError):
                raise HTTPException(409, 'Monkey Emulator guest has no validated local ADB port.')
            if not 1024 <= qemu_adb_port <= 65535:
                raise HTTPException(409, 'Monkey Emulator guest has an invalid local ADB port.')
            expected_serial = '127.0.0.1:' + str(qemu_adb_port)
            if str(instance['endpoint'] or '') not in {expected_serial, 'localhost:' + str(qemu_adb_port)}:
                raise HTTPException(409, 'Monkey Emulator ADB must be connected through its verified localhost port.')
        refresh_direct_pc_states(db)
        if instance['status'] != 'online':
            raise HTTPException(409, 'Launch the emulator and Ant Legion before starting its bot queue.')
        assignment = db.execute("""SELECT a.id AS assignment_id,ac.id AS account_id,
            COALESCE(NULLIF(ac.account_reference,''),ac.id) AS nest_id,ac.label AS nest_label
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            WHERE a.instance_id=? AND a.released_at IS NULL""", (instance_id,)).fetchone()
        if assignment:
            profile_nest_id = assignment['nest_id']
            nest_label = assignment['nest_label']
        else:
            if (
                (engine == 'LDPlayer' and instance['emulator_index'] is None)
                or (engine == 'MonkeyEmu' and not instance['adb_port'])
            ):
                raise HTTPException(409, 'Standalone Matrix profiles require a discovered local ADB guest.')
            profile_nest_id = 'instance:' + instance_id
            nest_label = instance['name']
        guard = db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?", (instance_id,)).fetchone()
        checked = datetime.fromisoformat(guard['checked_at'].replace('Z', '+00:00')) if guard else None
        age = (current-checked).total_seconds() if checked else None
        if not guard or not guard['connected'] or age is None or age < 0 or age > 90:
            raise HTTPException(409, 'Network Guard is not freshly verified. Bot queue remains paused.')
        db.execute("UPDATE android_instances SET bot_enabled=1,updated_at=? WHERE id=?", (ts, instance_id))
        profiles = db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=? AND enabled=1", (profile_nest_id,)).fetchall()
        routine_order = routine_order_for_profile(db, profile_nest_id)
        intent_row = db.execute(
            "SELECT intent_id FROM commander_intent_settings WHERE scope_id=?", (instance_id,)
        ).fetchone()
        if intent_row:
            from .commander_intent import intent_priority_order
            routine_order = intent_priority_order(intent_row["intent_id"], routine_order)
        order_index = {key:index for index,key in enumerate(routine_order)}
        profiles = sorted(profiles, key=lambda row: order_index.get(row['routine_key'], len(order_index)))
        queued = []
        for profile in profiles:
            key = profile['routine_key']
            if key not in CATALOG or key == 'in_game_quiz':
                continue
            last = profile['last_run_at']
            if last:
                try:
                    last_dt = datetime.fromisoformat(last.replace('Z', '+00:00'))
                    if current < last_dt + timedelta(hours=int(profile['cooldown_hours'])):
                        continue
                except (TypeError, ValueError):
                    pass
            active = db.execute("""SELECT id FROM automation_tasks WHERE nest_id=? AND routine_key=?
                AND status IN ('queued','claimed','running') LIMIT 1""", (profile_nest_id, key)).fetchone()
            if active:
                continue
            task_id = str(uuid4())
            db.execute("""INSERT INTO automation_tasks
                (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at)
                VALUES(?,?,?,?,'queued',?,0,5,?,?,?)""",
                (task_id, profile_nest_id, key, instance_id,
                 '{"source":"start_bot_button","dispatch":"desktop_or_agent"}', ts, ts, ts))
            queued.append(key)
    from .runtime_worker import start_direct_runtime
    runtime = start_direct_runtime(instance_id)
    execution_started = bool(runtime.get("active"))
    if execution_started and engine == 'LDPlayer':
        try:
            harvester.start(instance_id, instance["console_path"], int(instance["emulator_index"]),
                            instance["adb_port"], interval_seconds=2.0)
        except Exception as exc:
            record_execution_log(instance_id, "Auto-Capture & Learn", "WARN",
                                 f"Automatic template harvesting could not start: {exc}")
    record_execution_log(instance_id, "Bot Control", "SUCCESS",
        f"Start Bot enabled this slot and queued {len(queued)} due routine(s); "
        + ("direct local ADB runtime started." if execution_started else "tasks remain available for a compatible runtime agent."))
    return {'instance_id': instance_id, 'instance_name': instance['name'],
            'nest_id': profile_nest_id, 'nest_label': nest_label,
            'profile_scope': 'nest' if assignment else 'instance',
            'queued_count': len(queued), 'queued_routines': queued,
            'status': 'running' if execution_started else ('queued_waiting_runtime' if queued else 'idle'),
            'failure_code': None if execution_started or not queued else 'direct_runtime_unavailable',
            'bot_enabled': True, 'execution_started': execution_started,
            'execution_mode': runtime.get("mode"),
            'message': ('Direct local ADB execution is active for this ' + engine + ' guest.' if execution_started else
                        '[direct_runtime_unavailable] Routines are queued but NOT running: '
                        'the direct desktop runtime did not start, so they wait for a '
                        'compatible runtime agent.')}

@app.post('/api/monkey-emulator/instance/{instance_id}/start-bot')
def monkey_emulator_start_instance_bot(instance_id: str):
    """Start the authenticated MonkeyBot routine worker for one QEMU nest."""
    safe_id = str(instance_id or '').strip()
    if not safe_id or len(safe_id) > 100 or '/' in safe_id or '\\' in safe_id:
        raise HTTPException(400, 'A valid Monkey Emulator instance_id is required.')
    with connect() as db:
        row = db.execute(
            """SELECT id,emulator_engine,status,adb_port,endpoint
               FROM android_instances WHERE discovery_key=?""",
            ("monkeyemu:" + safe_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, 'Monkey Emulator guest has not been discovered by MonkeyBot yet.')
    if row["emulator_engine"] != "MonkeyEmu" or not row["adb_port"]:
        raise HTTPException(409, 'This Monkey Emulator guest has no supported local ADB route.')
    if row["status"] != "online":
        raise HTTPException(409, 'Android boot must be verified before MonkeyBot routines can start.')
    return start_instance_bot(str(row["id"]))


@app.post('/api/instances/{instance_id}/stop-bot')
def stop_instance_bot(instance_id: str):
    """Stop routines only for one slot. Never closes the emulator.

    Idempotent: duplicate/concurrent calls after the first transition are
    a verified no-op -- no second log event, no emulator stop, no
    rotation reboot. A rotation-managed slot is paused in place (its
    character cycle stops at the next verified boundary, emulator left
    running); other rotation slots keep running.
    """
    with _stop_lock(instance_id):
        return _stop_instance_bot_locked(instance_id)


def _stop_instance_bot_locked(instance_id: str):
    with connect() as db:
        row = db.execute(
            "SELECT id,name,bot_enabled,emulator_state FROM android_instances WHERE id=?",
            (instance_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Android emulator instance not found')
        counts = db.execute(
            """SELECT
                 SUM(CASE WHEN status='queued' THEN 1 ELSE 0 END) AS queued,
                 SUM(CASE WHEN status IN ('claimed','running') THEN 1 ELSE 0 END) AS active
               FROM automation_tasks WHERE instance_id=?""",
            (instance_id,)).fetchone()
    queued = int(counts["queued"] or 0)
    active = int(counts["active"] or 0)
    from .runtime_worker import direct_runtime_manager, stop_direct_runtime
    runtime_active = instance_id in direct_runtime_manager.active_instances()
    rotation_managed = rotation_scheduler.manages_instance(instance_id)
    rotation_needs_pause = rotation_managed and not rotation_scheduler.slot_paused(instance_id)
    if not row["bot_enabled"] and not queued and not active \
            and not runtime_active and not rotation_needs_pause:
        return {'instance_id': instance_id, 'cancelled_queued': 0,
                'revoked_active_leases': 0, 'rotation_queue_stopped': False,
                'rotation_slot_paused': bool(rotation_managed),
                'status': 'stopped', 'bot_enabled': False,
                'already_stopped': True, 'emulator_closed': False,
                'message': 'Bot already stopped; routines are off and the emulator was left running.'}
    rotation_slot_paused = False
    if rotation_needs_pause:
        # Pause only this slot in place. Stopping the shared queue (the
        # old path) closed legacy slots and, for character slots, then
        # demanded a stopped emulator that must never be closed.
        rotation_scheduler.pause_instance(instance_id, log_event=False)
        rotation_slot_paused = True
    if not stop_direct_runtime(instance_id, timeout=25.0):
        raise HTTPException(409, "The direct ADB worker did not finish its current action; routines are stopping and the emulator was not closed.")
    ts = now()
    with connect() as db:
        db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?", (ts, instance_id))
        pending = db.execute("""UPDATE automation_tasks SET status='cancelled',updated_at=?,
            last_error='Stopped by operator from Monkey Bot console.'
            WHERE instance_id=? AND status='queued'""", (ts, instance_id)).rowcount
        revoked = db.execute("""UPDATE automation_tasks SET status='blocked',updated_at=?,
            claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,
            last_error='Operator stop requested; task lease revoked.'
            WHERE instance_id=? AND status IN ('claimed','running')""", (ts, instance_id)).rowcount
    record_execution_log(instance_id, "Bot Control", "WARN",
        f"Stop Bot stopped routines only; cancelled {pending} queued task(s), revoked {revoked} active lease(s)"
        + (", paused this rotation slot in place" if rotation_slot_paused else "")
        + "; emulator left running, not closed.")
    return {'instance_id': instance_id, 'cancelled_queued': pending,
            'revoked_active_leases': revoked, 'rotation_queue_stopped': False,
            'rotation_slot_paused': rotation_slot_paused,
            'status': 'stopped', 'bot_enabled': False,
            'already_stopped': False, 'emulator_closed': False,
            'message': 'Routines stopped for this slot. The emulator was left running.'}

@app.post('/api/instances/{instance_id}/stop')
def stop_emulator(instance_id: str):
    """Close a plain LDPlayer farm slot. Character slots never close.

    An instance with a character roster (e.g. the main account slot) is
    routines-only here too: Stop stops the bot and leaves the emulator
    running. Duplicate calls are a no-op with no repeat log event.
    """
    with _stop_lock(instance_id):
        return _stop_emulator_locked(instance_id)


def _stop_emulator_locked(instance_id: str):
    with connect() as db:
        row = db.execute("""SELECT id,name,emulator_engine,emulator_index,console_path,
            emulator_state,bot_enabled FROM android_instances WHERE id=?""",
            (instance_id,)).fetchone()
        character_slot = bool(row) and _has_character_roster(db, instance_id)
    if not row:
        raise HTTPException(404, 'Android emulator instance not found')
    if character_slot:
        stop_result = stop_instance_bot(instance_id)
        harvester.stop(instance_id)
        return {
            'instance_id': instance_id,
            'instance_name': row['name'],
            'status': 'online' if str(row['emulator_state'] or '').lower() == 'running' else row['emulator_state'],
            'emulator_state': row['emulator_state'],
            'bot_enabled': False,
            'rotation_queue_stopped': False,
            'already_stopped': bool(stop_result.get('already_stopped')),
            'emulator_closed': False,
            'never_close_character_slot': True,
            'message': 'Character slot: routines stopped and the emulator was left running. Character slots are never closed by Stop.',
        }
    if not WINDOWS_ONLY:
        raise HTTPException(501, 'Native LDPlayer stop is available only on Windows.')
    if row['emulator_engine'] != 'LDPlayer' or row['emulator_index'] is None or not row['console_path']:
        raise HTTPException(409, 'This instance is not a discovered LDPlayer VM.')
    console = Path(row['console_path'])
    if not console.is_file():
        raise HTTPException(409, 'The owning LDPlayer console executable is missing.')
    if str(row['emulator_state'] or '').lower() == 'stopped':
        # Already closed: idempotent no-op, no repeat "Stopped ..." log.
        stop_instance_bot(instance_id)
        harvester.stop(instance_id)
        return {
            'instance_id': instance_id,
            'instance_name': row['name'],
            'status': 'offline',
            'emulator_state': 'stopped',
            'bot_enabled': False,
            'rotation_queue_stopped': False,
            'already_stopped': True,
            'emulator_closed': False,
            'message': 'Emulator already stopped; nothing was closed again.',
        }
    stop_result = stop_instance_bot(instance_id)
    harvester.stop(instance_id)
    try:
        result = run_hidden(
            [str(console), 'quit', '--index', str(int(row['emulator_index']))],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=25, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        record_execution_log(instance_id, 'Emulator Stop', 'ERROR', 'LDPlayer quit command timed out.')
        raise HTTPException(504, 'LDPlayer did not respond to its quit command.') from exc
    except OSError as exc:
        raise HTTPException(500, 'Could not run the owning LDPlayer console executable.') from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()[:300]
        raise HTTPException(502, detail or 'LDPlayer refused the quit command.')
    checked_at = now()
    with connect() as db:
        db.execute("""UPDATE android_instances SET status='offline',emulator_state='stopped',
            bot_enabled=0,updated_at=? WHERE id=?""", (checked_at, instance_id))
    record_execution_log(instance_id, 'Emulator Stop', 'SUCCESS',
        f"Stopped {row['name']} using its owning LDPlayer installation.")
    return {
        'instance_id': instance_id,
        'instance_name': row['name'],
        'status': 'offline',
        'emulator_state': 'stopped',
        'bot_enabled': False,
        'rotation_queue_stopped': bool(stop_result.get('rotation_queue_stopped')),
        'already_stopped': False,
        'emulator_closed': True,
        'message': 'The automation queue is stopped and the native LDPlayer instance was asked to close.',
    }


@app.post('/api/rotation/start')
def start_rotation(payload: RotationStart):
    # De-duplicate once, then validate in bounded SQLite batches. There is no
    # arbitrary queue-count ceiling; actual active workers remain resource-admitted.
    instance_ids = list(dict.fromkeys(
        str(value).strip() for value in payload.instance_ids if str(value).strip()
    ))
    if not instance_ids:
        raise HTTPException(422, "Select at least one LDPlayer instance for the rotation queue.")

    found = {}
    with connect() as db:
        for offset in range(0, len(instance_ids), 500):
            chunk = instance_ids[offset:offset + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = db.execute(
                f"SELECT id,name,emulator_engine,emulator_index,bot_enabled FROM android_instances WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            found.update({row["id"]: row for row in rows})

    missing = [item for item in instance_ids if item not in found]
    if missing:
        raise HTTPException(404, f"Android emulator instance {missing[0]} was not found.")
    invalid = [item for item in instance_ids if found[item]["emulator_engine"] != "LDPlayer"]
    if invalid:
        raise HTTPException(409, "Unattended rotation currently supports LDPlayer slots only.")
    excluded_protected = []
    if not payload.explicit_protected_override:
        excluded_protected = [display_name(found[item]) for item in instance_ids
                              if is_protected_instance(found[item])]
        if excluded_protected:
            with connect() as db:
                _enforce_protected_bot_off(
                    db, [found[item] for item in instance_ids
                         if is_protected_instance(found[item])])
            instance_ids = [item for item in instance_ids
                            if not is_protected_instance(found[item])]
        if not instance_ids:
            raise HTTPException(409, PROTECTED_MESSAGE)

    try:
        result = rotation_scheduler.start(
            instance_ids, payload.max_concurrent_slots,
            **({"explicit_protected_override": True}
               if payload.explicit_protected_override else {}))
        result["excluded_protected"] = excluded_protected
        if excluded_protected:
            result["message"] = (
                "Excluded protected manual-play slot(s): "
                + ", ".join(excluded_protected) + ". BOT OFF there.")
        return result
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post('/api/rotation/pause')
def pause_rotation(payload: RotationPause):
    try:
        return rotation_scheduler.pause(payload.paused)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post('/api/rotation/stop')
def stop_rotation():
    return rotation_scheduler.stop()


@app.get('/api/rotation/status')
def get_rotation_status():
    return rotation_scheduler.status()

@app.post('/api/self-healing/adb')
def self_heal_adb_target(payload: AdbRepairRequest):
    """Run the narrowly allowlisted ADB reconnect playbook for one target."""
    try:
        return repair_adb_target(payload.serial)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get('/api/self-healing/audit')
def get_self_healing_audit(limit: int = 50):
    try:
        return {"records": read_self_heal_audit(limit)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/self-healing/status')
def get_self_healing_status():
    records = read_self_heal_audit(1)
    status_payload = auto_healer.status()
    status_payload["enabled"] = auto_heal_enabled()
    return {"auto": status_payload, "last_heal": records[0] if records else None}


@app.get('/api/harvester/status')
def get_harvester_status(instance_id: str | None = None):
    return harvester.status(instance_id)


@app.post('/api/harvester/start')
def start_harvester(payload: HarvesterStart):
    with connect() as db:
        row = db.execute('''SELECT id,name,emulator_engine,emulator_index,adb_port,
            console_path,emulator_state FROM android_instances WHERE id=?''',
            (payload.instance_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'Android emulator instance not found')
    if row['emulator_engine'] != 'LDPlayer' or row['emulator_index'] is None or not row['console_path']:
        raise HTTPException(409, 'Automatic ADB harvesting is supported for discovered LDPlayer instances only.')
    if row['emulator_state'] != 'running':
        raise HTTPException(409, 'Launch this emulator and wait until it is running before starting Auto-Capture & Learn.')
    try:
        return harvester.start(
            row['id'], row['console_path'], int(row['emulator_index']),
            row['adb_port'], payload.interval_seconds,
        )
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post('/api/instances/{instance_id}/explore')
def explore_instance(instance_id: str):
    """Start OCR-guided, allowlist-only menu and colony-building exploration."""
    with connect() as db:
        row = db.execute('''SELECT id,name,emulator_engine,emulator_index,adb_port,
            console_path,emulator_state FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'Android emulator instance not found')
    if row['emulator_engine'] != 'LDPlayer' or row['emulator_index'] is None or not row['console_path']:
        raise HTTPException(409, 'Auto-Explore is currently supported for discovered LDPlayer slots only.')
    if row['emulator_state'] != 'running':
        raise HTTPException(409, 'Launch the emulator and Ant Legion before starting Auto-Explore.')
    try:
        return harvester.start_exploration(
            row['id'], row['console_path'], int(row['emulator_index']), row['adb_port'],
        )
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(502, 'ADB could not start menu exploration.') from exc


@app.get('/api/harvester/explore-status')
def get_explore_status(instance_id: str):
    return harvester.explore_status(instance_id)


@app.post('/api/harvester/{instance_id}/stop')
def stop_harvester(instance_id: str):
    return harvester.stop(instance_id)


@app.post('/api/harvester/{instance_id}/stop-explore')
def stop_harvester_exploration(instance_id: str):
    return harvester.stop_exploration(instance_id)


@app.get('/api/harvester/gallery')
def get_harvester_gallery(limit: int = 30):
    if limit < 1 or limit > 100:
        raise HTTPException(422, 'limit must be between 1 and 100')
    return harvester.gallery(limit)


@app.get('/api/harvest/image')
def get_harvest_image(path: str):
    """Serve one verified Harvest Library PNG from the screens/buttons folders."""
    image_path = harvester.image_path(path)
    if image_path is None:
        raise HTTPException(404, 'Harvested image was not found.')
    return FileResponse(
        image_path, media_type='image/png',
        headers={'Content-Disposition': 'inline', 'Cache-Control': 'private, no-store',
                 'X-Content-Type-Options': 'nosniff'},
    )


@app.post('/api/harvester/cleanup')
def cleanup_harvester_library():
    """Remove duplicate/orphaned harvest assets and enforce library size limits."""
    return harvester.cleanup_library()


@app.get('/api/harvester/media/{kind}/{filename}')
def get_harvester_media(kind: str, filename: str):
    path = harvester.media_path(kind, filename)
    if path is None:
        raise HTTPException(404, 'Harvested image was not found.')
    return FileResponse(
        path, media_type='image/png',
        headers={'Content-Disposition': 'inline', 'Cache-Control': 'private, no-store',
                 'X-Content-Type-Options': 'nosniff'},
    )


class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat/auto-register')
def auto_register_instance_heartbeat(instance_id: str, payload: dict[str, Any] | None = None):
    """Issue a one-time host-agent credential; protected by the desktop API session."""
    token = secrets.token_urlsafe(36)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        instance = db.execute(
            'SELECT id FROM android_instances WHERE id=? OR discovery_key=?',
            (instance_id, f'monkeyemu:{instance_id}'),
        ).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found; discover the verified local guest first.')
        database_instance_id = str(instance['id'])
        cursor = db.execute(
            'UPDATE android_instances SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
            (token_hash, now(), database_instance_id),
        )
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {
        'instance_id': database_instance_id,
        'runtime_instance_id': instance_id,
        'heartbeat_token': token,
        'credential_storage': 'os-vault-required',
        'agent': str((payload or {}).get('agent') or 'host')[:24],
        'registered_at': now(),
    }


@app.post('/api/instances/{instance_id}/heartbeat/install-service')
def install_instance_heartbeat_service(instance_id: str, request: Request):
    """Enroll the host heartbeat agent for a discovered local Monkey Emulator instance."""
    if not _is_local_guest_request(request):
        raise HTTPException(403, 'Host heartbeat service installation is available only from the local MonkeyBot desktop.')
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'A desktop session is required to install the host heartbeat service.')
    try:
        result = monkey_emulator_manager.register_host_heartbeat_agent(
            instance_id, base_url='http://127.0.0.1:8000', api_token=supplied[7:],
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        logging.getLogger(__name__).exception("Host heartbeat service installation failed")
        raise HTTPException(503, 'The host heartbeat service could not be installed securely.') from exc
    if not result.get('registered') or not result.get('service_registered'):
        raise HTTPException(503, str(result.get('reason') or 'The host heartbeat service could not be installed securely.'))
    return {'success': True, **result}


@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


def _bounded_heartbeat_payload(request_payload: Any) -> dict[str, Any]:
    """Keep agent telemetry small, typed and non-sensitive."""
    if not isinstance(request_payload, dict):
        return {}
    allowed = {
        'platform', 'architecture', 'cpu_percent', 'ram_total_mb', 'ram_used_mb',
        'uptime_seconds', 'qemu_processes', 'ldplayer_processes',
        'process_inventory_available', 'adb_available', 'adb_online_devices',
        'adb_port_5555_healthy', 'agent_version', 'boot_completed',
        'package_installed', 'package_version_name', 'package_version_code',
        'game_foreground', 'game_process_running', 'doze_exempt',
        'watchdog_enabled', 'watchdog_restart_count', 'recorded_at',
    }
    clean = {key: value for key, value in request_payload.items() if key in allowed}
    for key in ('cpu_percent',):
        if key in clean:
            try: clean[key] = max(0.0, min(100.0, float(clean[key])))
            except (TypeError, ValueError): clean.pop(key, None)
    for key in ('ram_total_mb', 'ram_used_mb', 'uptime_seconds', 'qemu_processes',
                'ldplayer_processes', 'adb_online_devices', 'package_version_code',
                'watchdog_restart_count'):
        if key in clean:
            try: clean[key] = max(0, min(2**53 - 1, int(clean[key])))
            except (TypeError, ValueError): clean.pop(key, None)
    for key in ('process_inventory_available', 'adb_available', 'adb_port_5555_healthy',
                'boot_completed', 'package_installed', 'game_foreground',
                'game_process_running', 'doze_exempt', 'watchdog_enabled'):
        if key in clean:
            clean[key] = bool(clean[key])
    return clean


@app.post('/api/instances/{instance_id}/heartbeat')
async def instance_heartbeat(instance_id: str, request: Request):
    """Record authenticated host telemetry using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    try:
        raw_payload = await request.json()
    except Exception:
        raw_payload = {}
    telemetry = _bounded_heartbeat_payload(raw_payload)
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute("UPDATE android_instances SET status='online',last_seen_at=?,updated_at=? WHERE id=?",
                   (checked_in_at, checked_in_at, instance_id))
        db.execute('''INSERT INTO instance_host_telemetry(instance_id,payload_json,recorded_at)
            VALUES(?,?,?) ON CONFLICT(instance_id) DO UPDATE SET
            payload_json=excluded.payload_json,recorded_at=excluded.recorded_at''',
            (instance_id, json.dumps(telemetry, separators=(',', ':')), checked_in_at))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return {**dict(updated), 'telemetry_recorded': bool(telemetry)}


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
async def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Persist the Android guest boot, package and foreground health report."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    try:
        raw_payload = await request.json()
    except Exception:
        raw_payload = {}
    telemetry = _bounded_heartbeat_payload(raw_payload)
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        db.execute('''INSERT INTO android_runtime_reports(instance_id,payload_json,recorded_at)
            VALUES(?,?,?) ON CONFLICT(instance_id) DO UPDATE SET
            payload_json=excluded.payload_json,recorded_at=excluded.recorded_at''',
            (instance_id, json.dumps(telemetry, separators=(',', ':')), checked_in_at))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
                             (instance_id,)).fetchone()
    return {**dict(updated), 'runtime_report_recorded': bool(telemetry)}


@app.get('/api/instances/{instance_id}/telemetry')
def get_instance_telemetry(instance_id: str):
    """Return the latest host/guest report after the admin API token middleware."""
    with connect() as db:
        host = db.execute('SELECT payload_json,recorded_at FROM instance_host_telemetry WHERE instance_id=?',
                          (instance_id,)).fetchone()
        guest = db.execute('SELECT payload_json,recorded_at FROM android_runtime_reports WHERE instance_id=?',
                           (instance_id,)).fetchone()
    if not host and not guest:
        raise HTTPException(404, 'No agent telemetry has been recorded for this instance.')
    return {
        'instance_id': instance_id,
        'host': json.loads(host['payload_json']) if host else None,
        'host_recorded_at': host['recorded_at'] if host else None,
        'android': json.loads(guest['payload_json']) if guest else None,
        'android_recorded_at': guest['recorded_at'] if guest else None,
    }


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            emulator_engine,emulator_index,adb_port,endpoint,discovery_key,
            console_path,emulator_state,explicitly_linked,updated_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances
            WHERE provider IS NULL OR provider NOT LIKE '%(retired)'
            ORDER BY created_at,name''').fetchall()
        # Canonical fleet total, same as counts/cards everywhere else.
        rows = canonical_fleet(
            [dict(row) for row in rows],
            linked_ids=_linked_instance_ids(db), disk_truth=True)
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.post('/api/hosts', status_code=status.HTTP_201_CREATED)
def create_host(payload: HostCreate):
    """Register a compute host separately from the Android guests it may run."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, 'name must not be blank')
    record = {
        'id': str(uuid4()), 'name': name, 'platform': payload.platform,
        'architecture': payload.architecture, 'provider': payload.provider,
        'region': payload.region, 'status': 'planned',
        'capacity_slots': payload.capacity_slots, 'active_guests': 0,
        'created_at': now(), 'updated_at': now(), 'last_seen_at': None,
    }
    with connect() as db:
        db.execute('''INSERT INTO compute_hosts
            (id,name,platform,architecture,provider,region,status,capacity_slots,
             active_guests,created_at,updated_at,last_seen_at)
            VALUES(:id,:name,:platform,:architecture,:provider,:region,:status,
             :capacity_slots,:active_guests,:created_at,:updated_at,:last_seen_at)''', record)
    return record


@app.get('/api/hosts')
def list_hosts():
    with connect() as db:
        rows = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts ORDER BY created_at,name''').fetchall()
    return [dict(row) for row in rows]


@app.patch('/api/hosts/{host_id}/status')
def update_host_status(host_id: str, payload: HostStatusUpdate):
    with connect() as db:
        host = db.execute('SELECT id,capacity_slots,active_guests FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        capacity = payload.capacity_slots if payload.capacity_slots is not None else host['capacity_slots']
        active = payload.active_guests if payload.active_guests is not None else host['active_guests']
        if active > capacity:
            raise HTTPException(422, 'active_guests cannot exceed capacity_slots')
        db.execute('''UPDATE compute_hosts SET status=?,capacity_slots=?,active_guests=?,updated_at=?
            WHERE id=?''', (payload.status, capacity, active, now(), host_id))
        updated = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/heartbeat-token')
def issue_host_heartbeat_token(host_id: str):
    """Issue or rotate a host-specific credential; only its hash is persisted."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('UPDATE compute_hosts SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
                            (token_hash, now(), host_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Compute host not found')
    return {'host_id': host_id, 'heartbeat_token': token}


@app.post('/api/hosts/{host_id}/heartbeat')
def host_heartbeat(host_id: str, request: Request):
    """Accept a host-agent heartbeat using its dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid host bearer token')
    supplied_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        host = db.execute('SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        stored_hash = host['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(supplied_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid host bearer token')
        db.execute('''UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, host_id))
        updated = db.execute('''SELECT id,name,status,capacity_slots,active_guests,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/attach')
def attach_instance_to_host(host_id: str, instance_id: str):
    """Reserve one capacity slot and associate an Android guest with a ready host."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        host = db.execute('SELECT * FROM compute_hosts WHERE id=?', (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        if host['status'] != 'ready':
            raise HTTPException(409, 'Only ready compute hosts can accept guests')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id']:
            raise HTTPException(409, 'Android instance is already attached to a host')
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        if active >= host['capacity_slots']:
            raise HTTPException(409, 'Compute host has no available capacity')
        db.execute("UPDATE android_instances SET host_id=?,status='provisioning',updated_at=? WHERE id=?",
                   (host_id, now(), instance_id))
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active + 1, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/detach')
def detach_instance_from_host(host_id: str, instance_id: str):
    """Release a guest's host slot without deleting its instance record."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id'] != host_id:
            raise HTTPException(409, 'Android instance is not attached to this host')
        db.execute('UPDATE android_instances SET host_id=NULL,status="offline",updated_at=? WHERE id=?',
                   (now(), instance_id))
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.get('/api/hosts/{host_id}/instances')
def list_host_instances(host_id: str):
    with connect() as db:
        if not db.execute('SELECT id FROM compute_hosts WHERE id=?', (host_id,)).fetchone():
            raise HTTPException(404, 'Compute host not found')
        rows = db.execute('''SELECT id,name,provider,region,status,host_id,last_seen_at,runtime_seen_at
            FROM android_instances WHERE host_id=?
              AND (provider IS NULL OR provider!='LDPlayer (retired)')
            ORDER BY created_at,name''', (host_id,)).fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
            # Linking an account is the explicit link that keeps an
            # external Nox/ADB row in the canonical fleet.
            db.execute('UPDATE android_instances SET explicitly_linked=1 WHERE id=?',
                       (payload.instance_id,))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }

@app.get("/", include_in_schema=False)
def dashboard_entry(request: Request):
    """Serve the correct first-party dashboard for the local desktop entry URL."""
    static_root = Path(__file__).parent / "static"
    if request.query_params.get("view", "").strip().casefold() == "multiplayer":
        return FileResponse(
            static_root / "multiplayer.html",
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    return FileResponse(
        static_root / "index.html",
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


# Make packaged assets available through an explicit /static URL without removing legacy root paths.
app.mount('/static', UTF8StaticFiles(directory=Path(__file__).parent / 'static'), name='static-assets')
# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', UTF8StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')
