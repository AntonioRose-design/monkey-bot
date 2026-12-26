"""Vision Intelligence 7.0: self-correcting route recovery and automatic triage.

The recovery engine is deliberately callback-driven: routine-specific navigation
supplies safe, Resource-Guardian-gated actions. This keeps this module platform
neutral and prevents it from inventing coordinates or issuing blind taps.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query
try:
    from PIL import Image, ImageDraw
except ImportError:  # Keep the API importable when Pillow is unavailable.
    Image = ImageDraw = None

router = APIRouter(prefix="/api/vision-intelligence-v5", tags=["vision-intelligence-v5"])
ROOT = Path(__file__).resolve().parents[1]
GRAPH_PATH = ROOT / "data" / "ui_graph.json"
INCIDENTS_PATH = ROOT / "data" / "incidents"
ROUTINES = (
    "Research", "Building Upgrading", "Train Ants", "Healing Pool",
    "Dark Cavern", "Bazaar", "Beast Den", "Snail", "Peanut",
    "Insect Farm", "Scan Characters", "Event Center",
)
DRAWER_LABELS = ("Build", "Events", "Quests")
_lock = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def detect_ant_legion_update_required(instance_id: str) -> dict[str, Any]:
    """Read a guest screen and detect explicit game-update-required prompts only."""
    instance_id = str(instance_id or "").strip()
    if not instance_id or len(instance_id) > 128 or "/" in instance_id or chr(92) in instance_id:
        raise ValueError("A valid Monkey Emulator instance id is required.")

    adb_path = None
    serial = ""
    raw = b""
    capture_error = None
    try:
        from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan
        try:
            # Reuse the established capture helper for supported LDPlayer records.
            adb_path, serial, raw = _capture_instance(instance_id)
        except Exception as ldplayer_error:
            capture_error = ldplayer_error
            # Monkey Emulator guests are QEMU instances, not rows owned by
            # the LDPlayer-only UI Brain helper. Capture their localhost ADB
            # serial directly from the verified MonkeyEmu host probe.
            import shutil
            from .emulator_scanner import probe_monkey_emulator
            status = probe_monkey_emulator()
            guest = next((row for row in (status.get("instances") or [])
                          if str(row.get("id") or "") == instance_id), None)
            if not guest or not guest.get("adb_port"):
                raise RuntimeError("The selected Monkey Emulator guest has no verified ADB port.") from ldplayer_error
            adb_path = str(status.get("adb_path") or shutil.which("adb") or "").strip()
            if not adb_path:
                raise RuntimeError("MonkeyBot could not resolve its existing ADB executable.") from ldplayer_error
            serial = str(guest.get("adb_serial") or f"127.0.0.1:{int(guest['adb_port'])}")
            from .process_utils import run_hidden
            captured = run_hidden(
                [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                capture_output=True, timeout=15, check=False,
            )
            if captured.returncode != 0 or not captured.stdout:
                raise RuntimeError("ADB could not capture the Monkey Emulator guest screen.") from ldplayer_error
            raw = captured.stdout
        image = _screen_from_bytes(raw).convert("RGB")
        regions, screen_text, ocr_status = _ocr_scan(image)
    except Exception as exc:
        return {"detected": False, "instance_id": instance_id,
                "reason": "vision_capture_unavailable", "error": str(exc)[:240]}

    labels = [str(item.get("label") or "") for item in (regions or []) if isinstance(item, dict)]
    observed_text = " ".join([str(screen_text or ""), *labels])
    patterns = (
        r"\bupdate\s+required\b",
        r"\bnew\s+version\s+available\b",
        r"\bplease\s+update\b",
        r"\bupdate\s+to\s+continue\b",
        r"\bdownload\s+the\s+latest\s+update\b",
    )
    match = next((found for pattern in patterns
                  if (found := re.search(pattern, observed_text, re.IGNORECASE))), None)
    return {"detected": bool(match), "instance_id": instance_id,
            "serial": str(serial or ""), "phrase": match.group(0) if match else None,
            "ocr_status": str(ocr_status or "unknown"), "checked_at": _utc_now()}


def fuzzy_ocr_candidates(expected: str, lines: list[str], limit: int = 5) -> list[dict[str, Any]]:
    """Rank multi-line OCR labels against the requested target without guessing taps."""
    target = _norm(expected)
    ranked = []
    for line in lines or []:
        candidate = str(line or "").strip()
        normalized = _norm(candidate)
        if not normalized:
            continue
        score = SequenceMatcher(None, target, normalized).ratio()
        if target in normalized or normalized in target:
            score = max(score, 0.88)
        ranked.append({"text": candidate[:120], "score": round(score, 4)})
    return sorted(ranked, key=lambda item: item["score"], reverse=True)[:max(1, min(limit, 10))]


def learn_route(
    routine: str,
    source_screen: str,
    target_screen: str,
    anchor: dict[str, Any],
    tier: int,
) -> dict[str, Any]:
    """Persist a successful fallback edge atomically for all local emulator slots."""
    if tier not in (2, 3):
        return {"saved": False, "reason": "only_fallback_routes_are_learned"}
    if not isinstance(anchor, dict) or not str(anchor.get("label") or "").strip():
        return {"saved": False, "reason": "verified_anchor_required"}
    edge = {
        "from": str(source_screen or "unknown")[:80],
        "to": str(target_screen or "unknown")[:80],
        "routine": str(routine or "Unknown")[:80],
        "method": "drawer" if tier == 2 else "traceback_secondary",
        "tier": tier,
        "anchor": {
            key: anchor.get(key) for key in ("label", "x_pct", "y_pct", "width_pct", "height_pct")
            if key in anchor
        },
        "learned_at": _utc_now(),
        "label": "Vision 7.0 Self-Corrected & Learned Route",
    }
    with _lock:
        try:
            if GRAPH_PATH.is_symlink():
                return {"saved": False, "reason": "ui_graph_symlink"}
            payload = json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return {"saved": False, "reason": "invalid_ui_graph"}
            routes = payload.setdefault("self_corrected_routes", [])
            key = (edge["routine"], edge["from"], edge["to"], edge["method"])
            routes[:] = [
                old for old in routes
                if (old.get("routine"), old.get("from"), old.get("to"), old.get("method")) != key
            ]
            routes.append(edge)
            payload["vision_intelligence_v5_schema"] = 1
            payload["updated_at"] = _utc_now()
            GRAPH_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary = GRAPH_PATH.with_suffix(".v5.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(GRAPH_PATH)
            return {"saved": True, "route": edge}
        except (OSError, ValueError, TypeError) as exc:
            return {"saved": False, "reason": str(exc)[:180]}


def _call(action: Callable[[], Any] | None) -> Any:
    if not callable(action):
        return None
    try:
        result = action()
        return result if result else None
    except Exception:
        return None


def recover_route(
    *,
    instance_id: str,
    routine: str,
    expected_target: str,
    direct_attempt: Callable[[], Any],
    drawer_attempt: Callable[[], Any] | None = None,
    traceback_attempt: Callable[[], Any] | None = None,
    secondary_attempt: Callable[[], Any] | None = None,
    settle_seconds: float = 1.0,
) -> dict[str, Any]:
    """Try direct, drawer/OCR, then safe traceback + secondary entry.

    A callback is successful only when it returns a truthy verification result.
    At most two corrective passes are made after the initial direct attempt.
    """
    attempts: list[dict[str, Any]] = []
    first = _call(direct_attempt)
    attempts.append({"tier": 1, "method": "direct_hud_landmark_template", "success": bool(first)})
    if first:
        return {"success": True, "tier": 1, "attempts": attempts, "learned": False}

    time.sleep(max(0.0, min(float(settle_seconds), 3.0)))
    second = _call(drawer_attempt)
    attempts.append({"tier": 2, "method": "build_events_quests_go_or_fuzzy_ocr_template_retry", "success": bool(second)})
    if second:
        learned = learn_route(
            routine, str(second.get("source_screen", "unknown")) if isinstance(second, dict) else "unknown",
            str(second.get("target_screen", expected_target)) if isinstance(second, dict) else expected_target,
            second.get("anchor", {}) if isinstance(second, dict) else {}, 2,
        )
        return {"success": True, "tier": 2, "attempts": attempts, "learned": learned}

    traceback = _call(traceback_attempt)
    attempts.append({"tier": 3, "method": "safe_traceback_to_nest", "success": bool(traceback)})
    # The secondary entry is the second and final automatic correction attempt.
    secondary = _call(secondary_attempt) if traceback else None
    attempts.append({"tier": 3, "method": "secondary_entry_point", "success": bool(secondary)})
    if secondary:
        learned = learn_route(
            routine, str(secondary.get("source_screen", "nest_hud")) if isinstance(secondary, dict) else "nest_hud",
            str(secondary.get("target_screen", expected_target)) if isinstance(secondary, dict) else expected_target,
            secondary.get("anchor", {}) if isinstance(secondary, dict) else {}, 3,
        )
        return {"success": True, "tier": 3, "attempts": attempts, "learned": learned}
    return {
        "success": False, "paused": True, "instance_id": str(instance_id),
        "routine": str(routine), "expected_target": str(expected_target),
        "attempts": attempts, "message": "Routine paused after two automatic self-correction attempts.",
    }


def create_incident_report(
    *,
    instance_id: str,
    routine: str,
    expected_target: str,
    attempts: list[dict[str, Any]],
    source_file: str = "app/vision_intelligence_v5.py",
    source_function: str = "recover_route",
) -> dict[str, Any]:
    """Capture and annotate the failed screen and return a compact root-cause report."""
    INCIDENTS_PATH.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    screenshot_name = f"{timestamp}_{re.sub(r'[^a-zA-Z0-9_-]+', '_', str(routine))[:32]}.png"
    screenshot_path = INCIDENTS_PATH / screenshot_name
    detected_state = "unknown"
    candidates: list[dict[str, Any]] = []
    ocr_status = "unavailable"
    try:
        from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan
        _adb_path, _serial, raw = _capture_instance(str(instance_id))
        image = _screen_from_bytes(raw).convert("RGB")
        regions, screen_text, ocr_status = _ocr_scan(image)
        lines = [str(item.get("label") or "") for item in regions if isinstance(item, dict)]
        candidates = fuzzy_ocr_candidates(expected_target, lines)
        try:
            from .vision_intelligence_v4 import vision_intelligence_v4
            detected_state = vision_intelligence_v4.classify(
                str(instance_id), image, regions, screen_text
            ).get("scene", "unknown")
        except Exception:
            detected_state = "unknown"
        draw = ImageDraw.Draw(image)
        for region in regions:
            if not isinstance(region, dict):
                continue
            try:
                box = (
                    int(region.get("left", 0)), int(region.get("top", 0)),
                    int(region.get("left", 0)) + int(region.get("width", 0)),
                    int(region.get("top", 0)) + int(region.get("height", 0)),
                )
                draw.rectangle(box, outline=(255, 190, 50), width=2)
                label = str(region.get("label") or "")[:48]
                if label:
                    draw.text((box[0], max(0, box[1] - 13)), label, fill=(255, 220, 120))
            except (TypeError, ValueError):
                continue
        image.save(screenshot_path, format="PNG")
    except Exception as exc:
        ocr_status = f"capture_failed: {str(exc)[:120]}"
        screenshot_name = "capture-unavailable.png"

    report = {
        "created_at": _utc_now(),
        "instance_id": str(instance_id),
        "routine": str(routine),
        "expected_target": str(expected_target),
        "detected_screen_state": str(detected_state),
        "top_ocr_template_candidates": candidates,
        "attempted_self_corrections": attempts,
        "source_file": source_file,
        "source_function": source_function,
        "screenshot_filename": screenshot_name,
        "ocr_status": ocr_status,
        "root_cause": (
            f"Expected '{expected_target}' but the screen remained '{detected_state}'. "
            "Direct navigation and both guarded recovery paths failed or could not verify the target."
        ),
    }
    report_path = INCIDENTS_PATH / f"{timestamp}_report.json"
    try:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return report


@router.get("/status")
def api_vision_v5_status(instance_id: str | None = Query(default=None)):
    try:
        payload = json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        payload = {}
    routes = payload.get("self_corrected_routes") or []
    if instance_id:
        # Learned paths are fleet-shared; instance_id is accepted for consistent UI polling.
        return {"instance_id": instance_id, "schema": payload.get("vision_intelligence_v5_schema", 0), "learned_routes": len(routes), "routes": routes[-50:]}
    return {"schema": payload.get("vision_intelligence_v5_schema", 0), "learned_routes": len(routes), "routines": list(ROUTINES)}


@router.get("/incidents")
def api_vision_v5_incidents(limit: int = Query(default=20, ge=1, le=100)):
    if not INCIDENTS_PATH.exists():
        return {"incidents": []}
    reports = sorted(INCIDENTS_PATH.glob("*_report.json"), reverse=True)[:limit]
    items = []
    for path in reports:
        try:
            items.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return {"incidents": items}
