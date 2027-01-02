"""Persistent routine queue producer. No emulator UI driver is included."""
import asyncio
import json
import logging
import math
import os
import re
import sys
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from typing import Any
from .database import connect, row_to_dict, rows_to_dicts
from .network_guard import refresh_direct_pc_states
from .execution_logs import record_execution_log
from .telemetry import (
    failure_code_for, latest_run_for_task, outcome_for_failure,
    safe_finish_routine_run, safe_prune_routine_telemetry,
    safe_record_run_event, safe_start_routine_run,
)
from .event_center_suite import event_paid_surface_reason
from .vision_intelligence_v7 import is_enabled as vision7_enabled
from .event_phase_sync import (
    phase_for_routine, parse_colony_action_banner, select_phase_eligible_tasks,
)
from .queue_health import (
    DegradationBackoff, PoisonTracker, format_queue_event,
    is_fatal_slot_signal, phase_deferral_expired, plan_fallback_candidates,
    slot_pause_seconds, task_priority_key, SLOT_ERROR_STRIKE_LIMIT,
    SLOT_REBOOT_COOLDOWN_SECONDS,
)
from .emulator_scanner import (
    find_adb_for_console, find_monkeybot_adb,
    resolve_ldplayer_adb_serial, resolve_tcp_adb_serial,
)
from .automation import CATALOG, canonical_routine_key, safe_execution_rules, routine_order_for_profile, lookup_verified_quiz_entry, normalize_quiz_text, train_ants_barracks
from .auto_explorer import (
    ALLIANCE_COIN_ITEM_CATALOG,
    ALLIANCE_HUB_TARGETS,
    ALLIANCE_SHOP_TABS,
    BUILDING_NAME_ALIASES,
    ARENA_CHALLENGE_MULTIPLIERS,
    ARENA_EXCHANGE_SHOP,
    ARENA_FREE_ATTEMPTS_PER_MODE,
    ARENA_MODES,
    ARENA_RANK_TABS,
    DAILY_QUEST_MAX_SCROLLS,
    DAILY_QUEST_MILESTONES,
    DAILY_QUEST_SWIPE_DURATION_MS,
    EVENT_CENTER_NAMES,
    EVENT_CENTER_TABS,
    ROUTINE_BUILDING_ROUTES,
    anchor_to_pixel,
    alliance_coin_purchase_region,
    arena_daily_claim_regions,
    arena_free_action_region,
    arena_modes_to_run,
    building_drawer_visible,
    building_go_region,
    daily_quest_go_region,
    daily_quest_row_seen,
    daily_quest_swipe,
    daily_quest_tasks_to_run,
    alliance_help_outcome,
    alliance_hub_proof,
    alliance_tech_already_done,
    alliance_tech_donate_region,
    alliance_tech_donation_outcome,
    alliance_tech_screen_proof,
    free_token_claim_region,
    has_red_notification_badge,
    has_spend_hazard,
    has_local_spend_hazard,
    is_monetization_blocked,
    is_hard_blocked_game_action,
    is_svip_privilege_card_visible,
    milestone_claim_region,
    normalized_anchor,
    parse_alliance_coin_balance,
    quiz_option_checkbox_region,
    safe_content_swipe,
    safe_ocr_region,
    _same_row_candidates,
)
from .auto_explorer import daily_quest_gold_claim_regions
log=logging.getLogger("monkey_bot.runtime_worker")
def parse(value):
    if not value:return None
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo and dt.utcoffset() is not None else None
    except (TypeError,ValueError):return None
def quiz_question_confidence_ok(regions, question, minimum_confidence):
    """Require every token in the matched verified question to meet the OCR floor."""
    tokens=set(re.findall(r"[a-z0-9]+",normalize_quiz_text(question)))
    if not tokens:
        return False
    observed={}
    for region in regions or []:
        label_tokens=set(re.findall(
            r"[a-z0-9]+",normalize_quiz_text(str(region.get("label") or ""))
        ))
        try:
            confidence=float(region.get("confidence") or 0)
        except (TypeError,ValueError):
            confidence=0
        for token in tokens.intersection(label_tokens):
            observed[token]=max(observed.get(token,0.0),confidence)
    return all(observed.get(token,0.0)>=float(minimum_confidence) for token in tokens)


def _instance_value(instance, key, default=None):
    try:
        return instance[key]
    except (KeyError, IndexError, TypeError):
        return getattr(instance, key, default)


def _supports_direct_adb_instance(instance) -> bool:
    """Only allow known local emulator providers with an explicit ADB route."""
    if instance is None:
        return False
    engine = str(_instance_value(instance, "emulator_engine", "") or "").strip().casefold()
    if engine == "ldplayer":
        return (
            _instance_value(instance, "emulator_index") is not None
            and bool(str(_instance_value(instance, "console_path", "") or "").strip())
        )
    if engine == "monkeyemu":
        try:
            port = int(_instance_value(instance, "adb_port"))
        except (TypeError, ValueError):
            return False
        if not 1024 <= port <= 65535:
            return False
        if str(_instance_value(instance, "status", "") or "").casefold() != "online":
            return False
        endpoint = str(_instance_value(instance, "endpoint", "") or "").strip()
        if not endpoint:
            return False
        try:
            host, endpoint_port = endpoint.rsplit(":", 1)
            if host.strip("[]").casefold() not in {"127.0.0.1", "localhost"}:
                return False
            if not endpoint_port.isdigit() or int(endpoint_port) != port:
                return False
        except (TypeError, ValueError):
            return False
        return True
    return False


def _resolve_direct_adb_target(instance) -> tuple[str, str]:
    """Resolve a local ADB binary/serial without assuming every guest is LDPlayer."""
    engine = str(_instance_value(instance, "emulator_engine", "") or "").strip().casefold()
    if engine == "monkeyemu":
        if not _supports_direct_adb_instance(instance):
            raise ValueError("Monkey Emulator guest has no validated localhost ADB port.")
        adb_path = find_monkeybot_adb()
        if not adb_path:
            raise FileNotFoundError("Android Debug Bridge was not found for Monkey Emulator.")
        port = int(_instance_value(instance, "adb_port"))
        endpoint = str(_instance_value(instance, "endpoint", "") or "").strip()
        if endpoint and endpoint not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            raise ValueError("Monkey Emulator ADB endpoint must match its localhost-forwarded port.")
        serial = resolve_tcp_adb_serial(str(adb_path), port, timeout=30)
        return str(adb_path), serial
    if engine == "ldplayer":
        if not _supports_direct_adb_instance(instance):
            raise ValueError("A confirmed LDPlayer console and emulator index are required.")
        console = str(_instance_value(instance, "console_path"))
        adb_path = find_adb_for_console(console)
        serial = resolve_ldplayer_adb_serial(
            console, int(_instance_value(instance, "emulator_index")),
            adb_path=adb_path, known_serial=_instance_value(instance, "endpoint"),
        )
        return adb_path, serial
    raise ValueError("Direct ADB automation supports only verified LDPlayer and Monkey Emulator guests.")


def _direct_runtime_mode(instance) -> str:
    return "monkeyemu_adb" if str(_instance_value(instance, "emulator_engine", "")).casefold() == "monkeyemu" else "windows_adb"


def _execution_rules_for_nest(db,nest_id):
    row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",(nest_id,)).fetchone()
    if not row:row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
    if not row:return safe_execution_rules({})
    try:return safe_execution_rules(json.loads(row["execution_rules_json"] or "{}"))
    except (ValueError,TypeError):return safe_execution_rules({})

def _sleep_window_active(rules,now_local=None):
    sleep=rules.get("daily_sleep_window",{})
    if not sleep.get("enabled"):return False
    now_local=now_local or datetime.now().astimezone()
    current=now_local.hour*60+now_local.minute
    start_h,start_m=map(int,sleep["start_time"].split(":"));end_h,end_m=map(int,sleep["end_time"].split(":"))
    start=start_h*60+start_m;end=end_h*60+end_m
    return start<=current<end if start<end else current>=start or current<end

def next_sleep_start(now_local, start_time):
    """Return the next local start boundary, including windows starting after midnight."""
    start_hour,start_minute=map(int,start_time.split(":"))
    candidate=now_local.replace(
        hour=start_hour,minute=start_minute,second=0,microsecond=0,
    )
    if candidate<=now_local:
        candidate+=timedelta(days=1)
    return candidate

def _enqueue_one_profile(db,profile,current,ts,fresh_after):
    """Queue one due profile; return (instance_id, routine_key) or None.

    Raises on corrupt profile data -- the caller isolates the failure
    with a savepoint so one poison profile cannot stall the fleet.
    """
    # Switch Characters is orchestrator/manual only: the scheduler must
    # never queue it inside a character's routine set, where it would
    # change identity before the remaining selected routines finish.
    # Rotation switches between characters after all routines succeed;
    # Matrix Run Now creates its task directly, not through here.
    if profile["routine_key"]=="switch_characters":return None
    last=parse(profile["last_run_at"])
    if last and current<last+timedelta(hours=int(profile["cooldown_hours"])):return None
    # A pre-migration legacy Daily Quest selection queues as the single
    # consolidated routine, never as a second duplicate task.
    routine_key=canonical_routine_key(profile["routine_key"])
    active=db.execute("SELECT id FROM automation_tasks WHERE nest_id=? AND routine_key IN (?,?) AND status IN ('queued','claimed','running') LIMIT 1",
        (profile["nest_id"],routine_key,profile["routine_key"])).fetchone()
    if active:return None
    if str(profile["nest_id"]).startswith("character:"):
        character_id=str(profile["nest_id"])[len("character:"):]
        instance=db.execute("""SELECT i.id FROM instance_characters c
            JOIN android_instances i ON i.id=c.instance_id
            JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
            WHERE c.id=? AND c.include_in_rotation=1 AND c.is_active=1
              AND i.emulator_engine='LDPlayer' AND i.status='online' AND i.bot_enabled=1
            LIMIT 1""",(fresh_after,character_id)).fetchone()
    elif str(profile["nest_id"]).startswith("instance:"):
        instance_id=str(profile["nest_id"])[len("instance:"):]
        instance=db.execute("""SELECT i.id FROM android_instances i
            JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
            WHERE i.id=? AND i.emulator_engine='LDPlayer' AND i.status='online'
              AND i.bot_enabled=1
              AND NOT EXISTS (SELECT 1 FROM instance_characters c
                WHERE c.instance_id=i.id AND c.include_in_rotation=1)
            LIMIT 1""",(fresh_after,instance_id)).fetchone()
    else:
        account=db.execute("SELECT id FROM accounts WHERE account_reference=? OR id=? LIMIT 1",(profile["nest_id"],profile["nest_id"])).fetchone()
        if not account:return None
        instance=db.execute("""SELECT i.id FROM assignments a JOIN android_instances i ON i.id=a.instance_id
            JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
            WHERE a.account_id=? AND a.released_at IS NULL AND i.status='online' AND i.bot_enabled=1
              AND NOT EXISTS (SELECT 1 FROM instance_characters c
                WHERE c.instance_id=i.id AND c.include_in_rotation=1)
            ORDER BY a.assigned_at DESC LIMIT 1""",(fresh_after,account["id"])).fetchone()
    if not instance:return None
    db.execute("""INSERT INTO automation_tasks(id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at)
        VALUES(?,?,?,?, 'queued',?,0,5,?,?,?)""",
        (str(uuid4()),profile["nest_id"],routine_key,instance["id"],json.dumps({"source":"routine_scheduler"}),ts,ts,ts))
    return (instance["id"],routine_key)

def enqueue_due_tasks(current=None):
    current=(current or datetime.now(timezone.utc)).astimezone(timezone.utc); ts=current.isoformat(); count=0
    queued_events=[]
    expired_events=[]
    profile_error_events=[]
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            refresh_direct_pc_states(db)
        except Exception as refresh_error:
            # A network-guard refresh failure degrades freshness checks;
            # it must not kill the whole scheduler cycle.
            log.warning("Network guard refresh failed; continuing enqueue: %s",
                        refresh_error)
            profile_error_events.append((None, "network_guard_refresh", str(refresh_error)[:300]))
        expired=db.execute("SELECT id,instance_id,routine_key,attempt_count,max_attempts FROM automation_tasks WHERE status IN ('claimed','running') AND lease_expires_at<=?",(ts,)).fetchall()
        for task in expired:
            try:
                terminal=int(task["attempt_count"])>=int(task["max_attempts"])
                db.execute("UPDATE automation_tasks SET status=?,claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,available_at=?,last_error=?,updated_at=? WHERE id=?",
                    ("failed" if terminal else "queued",(current+timedelta(seconds=30)).isoformat(),"Agent lease expired before completion.",ts,task["id"]))
                expired_events.append((task["instance_id"],task["routine_key"],terminal,task["id"]))
            except Exception as expired_error:
                log.warning("Lease-expiry handling failed for task %s: %s",
                            task["id"], expired_error)
                profile_error_events.append((task["instance_id"], task["routine_key"], str(expired_error)[:300]))
        fresh_after=(current-timedelta(seconds=90)).isoformat()
        profiles=db.execute("SELECT * FROM nest_routine_profiles WHERE enabled=1 ORDER BY updated_at").fetchall()
        order_cache={}
        def _profile_order_key(profile):
            nest=profile["nest_id"]
            try:
                if nest not in order_cache:
                    order_cache[nest]=routine_order_for_profile(db,nest)
                order=order_cache[nest]
                return (nest,order.index(profile["routine_key"]) if profile["routine_key"] in order else len(order))
            except Exception:
                return (nest, 10**6)
        profiles=sorted(profiles,key=_profile_order_key)
        for profile in profiles:
            # Per-profile isolation: one poison profile (bad cooldown,
            # corrupt row) rolls back only itself via savepoint and
            # never stalls enqueue for the rest of the fleet.
            db.execute("SAVEPOINT enqueue_profile")
            try:
                queued=_enqueue_one_profile(db,profile,current,ts,fresh_after)
            except Exception as profile_error:
                db.execute("ROLLBACK TO SAVEPOINT enqueue_profile")
                db.execute("RELEASE SAVEPOINT enqueue_profile")
                log.warning("Scheduler profile %s/%s failed; isolated: %s",
                            profile["nest_id"], profile["routine_key"], profile_error)
                profile_error_events.append((None, profile["routine_key"], str(profile_error)[:300]))
                continue
            db.execute("RELEASE SAVEPOINT enqueue_profile")
            if queued:
                queued_events.append(queued)
                count+=1
    for instance_id,routine_key,terminal,expired_task_id in expired_events:
        label=CATALOG.get(routine_key,(routine_key,))[0]
        record_execution_log(instance_id,label,"ERROR" if terminal else "WARN",
            "Agent lease expired; task reached its attempt limit." if terminal else
            "Agent lease expired before completion; task was returned to the retry queue.")
        # Close any still-running structured run for the expired lease;
        # a stale executor finishing later is fenced by outcome!='running'.
        try:
            stale_run = latest_run_for_task(expired_task_id, only_running=True)
            if stale_run:
                safe_record_run_event(
                    stale_run["run_id"], "lease_expired", step_name=routine_key,
                    detail={"terminal": bool(terminal),
                            "failure_code": "lease_expired"},
                )
                safe_finish_routine_run(
                    stale_run["run_id"], "transient_failure",
                    failure_class="transient", failure_code="lease_expired",
                    error="Agent lease expired before completion.",
                )
        except Exception:
            log.debug("Lease-expiry telemetry skipped", exc_info=True)
    for instance_id,routine_key in queued_events:
        label=CATALOG.get(routine_key,(routine_key,))[0]
        record_execution_log(instance_id,label,"INFO","Routine queued by the scheduler; awaiting an execution agent.")
    for instance_id,routine_key,error in profile_error_events:
        record_execution_log(instance_id,"Routine Scheduler","WARN",
            format_queue_event("scheduler_item_isolated", routine=routine_key)
            + f" Scheduler item failed and was isolated; fleet enqueue continued: {error}")
    return count
async def scheduler_loop():
    try:interval=max(5,min(300,int(os.getenv("MONKEY_BOT_SCHEDULER_INTERVAL_SECONDS","15"))))
    except ValueError:interval=15
    while True:
        # Shield the worker thread: cancelling this task (app shutdown) must
        # not abandon an in-flight cycle still holding the SQLite file open.
        # On Windows that orphaned handle blocks temp-directory cleanup and
        # file rotation with WinError 32. Wait for the cycle to finish --
        # closing its DB connection -- before propagating cancellation.
        cycle=asyncio.ensure_future(asyncio.to_thread(enqueue_due_tasks))
        try:await asyncio.shield(cycle)
        except asyncio.CancelledError:
            try:await cycle
            except Exception:log.exception("Routine scheduler cycle failed during shutdown")
            raise
        except Exception as exc:
            log.exception("Routine scheduler cycle failed")
            try:
                record_execution_log(None,"Routine Scheduler","ERROR",f"Scheduler cycle failed: {exc}")
            except Exception:
                log.exception("Could not persist routine scheduler failure event")
        await asyncio.sleep(interval)

# Direct Windows host executor -------------------------------------------------

import random
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .emulator_scanner import resolve_ldplayer_adb_serial
from .process_utils import run_hidden

DIRECT_EXECUTOR_AGENT = "monkeybot-desktop-adb"

# Reliability policy (Phase 2 fixes 1+2): a transient verification/OCR miss
# must not suppress a routine for its full cooldown, and a long routine must
# not lose its task lease mid-execution.
LEASE_MINUTES = 5
LEASE_HEARTBEAT_SECONDS = 60
TRANSIENT_RETRY_BACKOFF_MINUTES = (2, 5, 15)

_SAFETY_FAILURE_PATTERNS = (
    r"hard block", r"monetization", r"resource guardian blocked",
    r"(diamond|gem|premium)[^.]*(spend|purchase|prompt|surface)",
    r"(spend|purchase)[^.]*(prompt|surface|hazard|blocked|detected)",
    r"paid[- ](control|marker|price)", r"svip privilege",
    r"never (actionable|taps inside)", r"is prohibited",
    r"claim withheld", r"top-up safety", r"emergency override",
    r"hard-locked to zero diamond", r"alliance_tech_diamond_blocked",
)
_PERMANENT_FAILURE_PATTERNS = (
    r"unknown routine", r"profile is missing", r"routine is disabled",
    r"not enabled for this nest", r"unsupported routine",
)

def classify_failure(error: str) -> str:
    """Classify a routine failure as 'safety', 'permanent', or 'transient'.

    Safety failures (spend/purchase surfaces and fail-closed guards) keep
    full-cooldown suppression: retrying automatically could re-approach a
    paid surface. Unknown errors default to transient so a slow screen or
    OCR miss retries with backoff instead of silencing the routine for a
    day; max_attempts still caps total retries.
    """
    text = str(error or "").casefold()
    # A parked popup tapped nothing; retrying after backoff is safe even
    # when the popup was an offer surface.  Never 24h-suppress for it.
    if "popup interrupter parked" in text:
        return "transient"
    # Daily Quest overlay that could not be safely dismissed: no purchase
    # control was tapped, so retrying after backoff is safe (not a 24h
    # safety suppression for naming the monetization surface).
    if "daily_quest_overlay_blocked" in text:
        return "transient"
    # A wait timeout tapped nothing extra; even if the last scene named
    # in the message is a monetization overlay, retrying is safe.
    if "wait-for-condition timed out" in text:
        return "transient"
    # A routine deadline / cancellation tapped nothing extra; retrying
    # with backoff on a fresh session is the designed recovery.
    if "routine deadline exceeded" in text or "routine cancelled" in text \
            or "routine_timeout_no_heartbeat" in text:
        return "transient"
    # Reassurances like "no premium spend was attempted" are not safety blocks.
    text = re.sub(r"\bno\b[^.;]*(spend|purchase|tap)[^.;]*", "", text)
    if any(re.search(pattern, text) for pattern in _SAFETY_FAILURE_PATTERNS):
        return "safety"
    if any(re.search(pattern, text) for pattern in _PERMANENT_FAILURE_PATTERNS):
        return "permanent"
    return "transient"

def _renew_task_lease(task_id: str, owner: str) -> bool:
    """Extend a task lease; False when this execution no longer owns it."""
    current = datetime.now(timezone.utc)
    with connect() as db:
        cursor = db.execute(
            """UPDATE automation_tasks SET lease_expires_at=?,updated_at=?
               WHERE id=? AND claimed_by=? AND status IN ('claimed','running')""",
            ((current + timedelta(minutes=LEASE_MINUTES)).isoformat(),
             current.isoformat(), task_id, owner),
        )
        return cursor.rowcount > 0

class _LeaseHeartbeat:
    """Renew a direct-task lease while its routine executes."""

    def __init__(self, task_id: str, owner: str,
                 interval_seconds: float = LEASE_HEARTBEAT_SECONDS):
        self.task_id = task_id
        self.owner = owner
        self.interval_seconds = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self):
        def _beat():
            while not self._stop.wait(self.interval_seconds):
                try:
                    if not _renew_task_lease(self.task_id, self.owner):
                        log.warning(
                            "Lease heartbeat lost ownership of task %s; "
                            "another execution owns it now.", self.task_id)
                        return
                except Exception:
                    log.exception("Lease heartbeat failed for task %s", self.task_id)
        self._thread = threading.Thread(
            target=_beat, name=f"lease-heartbeat-{self.task_id[:8]}", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        return False
LABEL_CONFIDENCE_MINIMUM = 78.0
TEMPLATE_CONFIDENCE_MINIMUM = 0.52

# Live LDPlayer nest-HUD OCR labels (including clipped top-right icon text).
DAILY_LOGIN_ENTRY_LABELS = ("Gift Center", "Ladybug")
DAILY_LOGIN_DESTINATION_LABELS = ("Login Gift",)
DAILY_LOGIN_CLAIM_LABELS = ("Claim All", "Claim")

# Only routines with a deterministic visible-control path are enabled here.
# The remaining catalog routines stay queued-but-blocked with an explicit reason
# rather than guessing screen coordinates or spending premium currency.
def parse_reserve_readings(screen_text: str) -> dict[str,int | None]:
    """Read current values from explicit live Stamina/AP bars; never infer."""
    from .gameplay_suite import parse_reserve_bars
    parsed = parse_reserve_bars(screen_text)
    return {
        "stamina": parsed["stamina"]["current"] if parsed["stamina"] else None,
        "ap": parsed["ap"]["current"] if parsed["ap"] else None,
    }


def shield_timer_seconds(screen_text: str) -> int | None:
    text = str(screen_text or "").casefold()
    hour_match = re.search(r"\b(\d+)\s*h(?:ours?)?\b", text)
    minute_match = re.search(r"\b(\d+)\s*m(?:in(?:ute)?s?)?\b", text)
    if hour_match or minute_match:
        hours = int(hour_match.group(1)) if hour_match else 0
        minutes = int(minute_match.group(1)) if minute_match else 0
        return hours * 3600 + minutes * 60
    clock_match = re.search(r"\b(\d{1,3}):(\d{2})\b", text)
    if clock_match:
        return int(clock_match.group(1)) * 60 + int(clock_match.group(2))
    return None


def proof_evidence_metadata(result: dict) -> dict:
    """Copy ALL proof-evidence keys from a routine result into verdict
    metadata (Beard review PR #281): any key run_verdict reads that is
    dropped here makes missing/zero-action/no-op runs look clean and
    breaks historical streak checks over stored metadata."""
    from .run_verdict import EVIDENCE_KEYS
    return {key: result.get(key) for key in EVIDENCE_KEYS}


def already_done_noop_result(routine_key: str, scene: str, options: dict) -> dict | None:
    """Verified no-op for claim-available-only routines with nothing to claim.

    Collect Resources is catalogued claim_available_only: on a verified
    nest HUD with no Free/Claim control, the work is already done (or
    nothing has accumulated), so succeed with zero taps instead of
    failing, retrying, and cooling down as if the routine broke.  Any
    other scene/routine/option keeps the fail-closed path.
    """
    if routine_key != "collect_resources":
        return None
    if (options or {}).get("claim_available_only") is not True:
        return None
    if str(scene or "") not in {"nest_overview", "left_drawer_open"}:
        return None
    return {
        "executor": "windows_adb",
        "verified": True,
        "success": True,
        "already_done": True,
        "reason": "already_done_no_claimable",
        "tap_count": 0,
        "taps": [],
    }


def routine_action_plan(routine_key: str, options: dict, screen_text: str = "") -> list[tuple[str, ...]] | None:
    # Stateful navigation routines use their dedicated OCR-first executors below.
    if routine_key in {"arena", "daily_quest", "beast_den", "switch_characters"}:
        return None
    if routine_key == "daily_login_rewards":
        # Daily Login must use the dedicated Ladybug → Gift Center state machine.
        # A generic free/claim selector is deliberately unavailable.
        return None
    if routine_key in {"base_rewards", "quest_rewards", "collect_resources", "rank_rewards"}:
        return [("Free", "Claim")]
    if routine_key == "alliance_tasks":
        # Dedicated Alliance Help executor opens the Alliance HUD entry first.
        return None
    if routine_key == "building_upgrading" or routine_key == "research":
        # Collection only: no upgrade/research start buttons are tapped.
        return [("Free", "Claim")]
    if routine_key == "hatch_special_ants":
        if options.get("free_hatchery_only") is not True or options.get("block_diamond_spend") is not True:
            return None
        return [("Free Hatch", "Free")]
    if routine_key == "train_ants":
        # Train Ants has a dedicated OCR-first multi-barracks executor below.
        return None
    if routine_key == "shield":
        if options.get("auto_shield") is not True:
            return None
        threshold = int(options.get("auto_shield_below_minutes", 30)) * 60
        timer_seconds = shield_timer_seconds(screen_text)
        return [("Shield",)] if timer_seconds is not None and timer_seconds <= threshold else None
    if routine_key == "heal_wounded":
        if not options.get("healing_pool_only") or not options.get("block_diamond_spend"):
            return None
        if not re.search(r"healing\s+pool|\bfree\b", screen_text, re.IGNORECASE):
            return None
        return [("Heal",)]
    if routine_key == "daisy":
        resource = str(options.get("daisy_resource", "Food"))
        if resource not in {"Food", "Leaf", "Water", "Fungi"}:
            return None
        return [("Daisy",), (resource,), ("Free", "Claim")]
    if routine_key in {"snail", "peanut", "pheromone"}:
        return [(routine_key.title(),), ("Free", "Claim")]
    if routine_key == "gather_resources":
        level = int(options.get("preferred_tile_level", 1))
        if not 1 <= level <= 7 or options.get("collection_tile_guard") is not True:
            return None
        return [(f"Level {level}",), ("Gather", "March")]
    if routine_key == "showdown_sweep":
        return [("Sweep",)] if re.search(r"quest", screen_text, re.IGNORECASE) else None
    # Dark Cavern, quiz, rallies, arena and exploratory combat remain explicit
    # human-confirmation workflows. No autonomous confirmation or guessed taps.
    return None


def routine_talent_tree(routine_key: str) -> str | None:
    """Map work categories to the requested Talent preset without changing manual profiles."""
    if routine_key in {"building_upgrading", "research", "gather_resources", "mantis_gathering"}:
        return "Economy"
    if routine_key in {"train_ants", "heal_wounded"}:
        return "Balance"
    if routine_key in {"hunt_predator", "host_rally", "join_rally", "arena", "dark_cavern"}:
        return "Combat"
    return None


def routine_commander_gear_set(routine_key: str) -> str | None:
    """Map routine activity to the requested Commander Info gear preset."""
    return {
        "building_upgrading": "Builder",
        "research": "Researcher",
        "train_ants": "Trainer",
        "hunt_predator": "Combat",
        "host_rally": "Combat",
        "join_rally": "Combat",
        "arena": "Combat",
        "dark_cavern": "Combat",
    }.get(routine_key)


def parse_compact_amount(value: str) -> int | None:
    """Parse OCR amounts such as 125, 1.2K, 3.4M, and 2B."""
    match = re.fullmatch(r"\s*([0-9][0-9,]*(?:\.\d+)?)\s*([KMB]?)\s*", str(value or ""), re.IGNORECASE)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[match.group(2).upper()]
    return int(number * multiplier)


def parse_bazaar_transport_terms(screen_text: str) -> dict | None:
    """Parse the Bazaar's explicit transport cap and fee percentage."""
    text = str(screen_text or "")
    cap_match = re.search(
        r"\bTransport\s+Cap\s*[:：]?\s*([0-9][0-9,]*(?:\.\d+)?\s*[KMB]?)\b",
        text, re.IGNORECASE,
    )
    fee_match = re.search(
        r"\bTransport\s+Fee\s*[:：]?\s*([0-9]+(?:\.\d+)?)\s*%",
        text, re.IGNORECASE,
    )
    if fee_match is None:
        fee_match = re.search(
            r"\bTransport\s+Fee\s*%\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\b",
            text, re.IGNORECASE,
        )
    if not cap_match or not fee_match:
        return None
    cap = parse_compact_amount(cap_match.group(1))
    try:
        fee = float(fee_match.group(1))
    except ValueError:
        return None
    if cap is None or cap <= 0 or not 0 <= fee <= 100:
        return None
    return {"transport_cap": cap, "transport_fee_percent": fee}


def allocate_bazaar_transport(
    balances: dict[str, int | None], reserve_floors: dict[str, int],
    transport_cap: int, fee_percent: float,
) -> dict[str, int]:
    """Allocate deterministic surplus only, respecting both cap and fee-adjusted floors."""
    if transport_cap <= 0 or not 0 <= float(fee_percent) <= 100:
        raise ValueError("Bazaar transport cap or fee percentage is invalid.")
    resources = ("food", "leaf", "water", "fungus")
    # Validate the complete four-resource snapshot before allocating. Do not let
    # an early resource consuming the total cap hide a missing later balance or
    # invalid reserve floor.
    validated: dict[str, tuple[int, int]] = {}
    for resource in resources:
        balance = balances.get(resource)
        floor = reserve_floors.get(resource)
        if isinstance(balance, bool) or not isinstance(balance, int) or balance < 0:
            raise ValueError(f"Bazaar needs a verified non-negative integer {resource} balance.")
        if isinstance(floor, bool) or not isinstance(floor, int) or floor < 0:
            raise ValueError(f"Bazaar {resource} reserve floor is invalid.")
        validated[resource] = (balance, floor)

    allocations = {resource: 0 for resource in resources}
    remaining_cap = int(transport_cap)
    for resource in resources:
        balance, floor = validated[resource]
        available = max(0, balance - floor)
        # Conservatively reserve the fee in the same resource, so no resource can
        # end below its floor even if the game deducts that fee from this row.
        fee_rate = float(fee_percent)
        low, high, max_payload = 0, available, 0
        while low <= high:
            candidate = (low + high) // 2
            fee_cost = math.ceil(candidate * fee_rate / 100.0)
            if candidate + fee_cost <= available:
                max_payload = candidate
                low = candidate + 1
            else:
                high = candidate - 1
        amount = min(max_payload, remaining_cap)
        allocations[resource] = max(0, amount)
        remaining_cap -= allocations[resource]
        if remaining_cap <= 0:
            break
    return allocations


def honor_level_requirements_met(inspection: dict) -> bool:
    """Require explicit met Building Level and Mark of Honor ratios, both green."""
    text = str(inspection.get("text") or "")
    if re.search(
        r"\(not\s+reached\)|not\s+reached|insufficient|shortage|not\s+enough|need\s+more|locked",
        text, re.IGNORECASE,
    ):
        return False
    building = re.search(
        r"(?:Building\s+(?:Level|Lv\.?)|Required\s+Building\s+(?:Level|Lv\.?)|Level\s+Requirement)\s*[:：]?\s*"
        r"([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)",
        text, re.IGNORECASE,
    )
    honor = re.search(
        r"Mark\s+of\s+Honor\s*[:：]?\s*([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)",
        text, re.IGNORECASE,
    )
    if not building or not honor:
        return False
    pairs = []
    for match in (building, honor):
        have, need = (int(match.group(i).replace(",", "")) for i in (1, 2))
        if need <= 0 or have < need:
            return False
        pairs.append((have, need))
    image = inspection.get("image")
    regions = inspection.get("regions", [])
    if image is None:
        return False
    for pair in pairs:
        candidates = []
        for region in regions:
            value = re.fullmatch(r"\s*([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)\s*", str(region.get("label") or ""))
            if value and (int(value.group(1).replace(",", "")), int(value.group(2).replace(",", ""))) == pair:
                candidates.append(region)
        if len(candidates) != 1:
            return False
        region = candidates[0]
        x = max(0, min(image.width - 1, int(region.get("left", 0)) + int(region.get("width", 0)) // 2))
        y = max(0, min(image.height - 1, int(region.get("top", 0)) + int(region.get("height", 0)) // 2))
        try:
            red, green, blue = image.convert("RGB").getpixel((x, y))[:3]
        except Exception:
            return False
        if not (green >= 80 and green > red * 1.15 and green > blue * 1.08):
            return False
    return True


def parse_upgrade_resource_requirements(screen_text: str) -> dict:
    """Require an explicit current/required OCR pair for each base resource."""
    text = str(screen_text or "")
    aliases = {
        "Food": ("Food",),
        "Leaf": ("Leaf",),
        "Water": ("Water",),
        "Fungus": ("Fungus", "Fungi"),
        "Queen Blueprint": ("Queen Blueprint",),
        "Battle Badge": ("Battle Badge",),
        "Mutant Spore": ("Mutant Spore",),
    }
    # Do not consume the first letter of the next OCR row as a spaced suffix (e.g. '2 Battle Badge').
    number = r"([0-9][0-9,]*(?:\.\d+)?[KMB]?)"
    found = {}
    missing = []
    shortages = []
    for resource, names in aliases.items():
        match = None
        for name in names:
            match = re.search(
                rf"(?<![A-Za-z]){re.escape(name)}\s*[:：]?\s*{number}\s*(?:/|of)\s*{number}",
                text, re.IGNORECASE,
            )
            if match:
                break
        is_required = resource in {"Food", "Leaf", "Water", "Fungus"} or any(
            re.search(rf"(?<![A-Za-z]){re.escape(name)}", text, re.IGNORECASE)
            for name in names
        )
        if not is_required:
            continue
        if not match:
            missing.append(resource)
            continue
        have = parse_compact_amount(match.group(1))
        need = parse_compact_amount(match.group(2))
        if have is None or need is None:
            missing.append(resource)
            continue
        found[resource] = {"have": have, "need": need}
        if have < need:
            shortages.append(resource)
    return {"requirements": found, "missing": missing, "shortages": shortages,
            "complete": not missing and not shortages}


def _red_resource_row(image, regions: list[dict], resource: str) -> bool | None:
    """Return True for red OCR row text, False for clean, None when color cannot be verified."""
    aliases = {
        "Fungus": {"fungus", "fungi"},
    }.get(resource, {re.sub(r"[^a-z0-9]", "", resource.casefold())})
    candidates = [
        item for item in regions or []
        if re.sub(r"[^a-z0-9]", "", str(item.get("label") or "").casefold()) in aliases
        and float(item.get("confidence") or 0) >= 78
    ]
    if not candidates or image is None or not hasattr(image, "crop"):
        return None
    region = candidates[0]
    try:
        left = max(0, int(region.get("left", 0)))
        top = max(0, int(region.get("top", 0)) - 6)
        bottom = min(image.height, int(region.get("top", 0)) + int(region.get("height", 0)) + 8)
        if bottom <= top or left >= image.width:
            return None
        crop = image.crop((left, top, image.width, bottom)).convert("RGB")
        pixels = list(crop.getdata())
        if not pixels:
            return None
        red = sum(1 for r, g, b in pixels if r >= 150 and r > g * 1.30 and r > b * 1.25)
        return red >= 2 and red / len(pixels) >= 0.001
    except Exception:
        return None


def building_upgrade_precheck(screen_text: str, image, regions: list[dict]) -> dict:
    """Fail closed unless every base resource, visible special material, and red-color check is verified."""
    parsed = parse_upgrade_resource_requirements(screen_text)
    red = []
    unverified_color = []
    # Check every OCR-visible required line, including special upgrade materials.
    for resource in parsed["requirements"]:
        state = _red_resource_row(image, regions, resource)
        if state is True:
            red.append(resource)
        elif state is None:
            unverified_color.append(resource)
    return {
        **parsed,
        "red_shortages": red,
        "unverified_color": unverified_color,
        "ok": parsed["complete"] and not red and not unverified_color,
    }


def has_diamond_purchase_prompt(screen_text: str) -> bool:
    """Recognize explicit spend/checkout language, never a passive HUD balance."""
    text = str(screen_text or "").casefold()
    text = re.sub(r"buy\s+box\s+x?1", "", text)
    explicit_surfaces = (
        r"\b(?:top[\s-]?up|recharge|buy\s+now|diamond\s+(?:pack|shop|store)|"
        r"svip\s+privilege\s+card|vip\s+pack|monthly\s+pass|subscription|"
        r"purchase\s+confirmation|confirm\s+(?:purchase|payment|spend))\b"
    )
    if re.search(explicit_surfaces, text):
        return True
    # A visible currency amount is explicit checkout evidence (e.g. "$4.99"),
    # even when the surrounding offer title does not say "buy" or "purchase".
    if re.search(r"[$€£¥₩₹₽₺₫₴₦¢]\s*\d", text):
        return True
    # "Use" is deliberately excluded: it frequently appears beside the
    # permanent HUD balance and is not proof of a purchase/confirmation dialog.
    return bool(re.search(
        r"(?:\b(?:buy|purchase|spend|cost|pay|confirm)\b.{0,44}\b(?:diamonds?|gems?)\b)"
        r"|(?:\b(?:diamonds?|gems?)\b.{0,44}\b(?:buy|purchase|spend|cost|pay|confirm)\b)|💎.{0,28}(?:buy|purchase|spend|confirm)|(?:buy|purchase|spend|cost|pay|confirm).{0,28}💎",
        text,
    ))


def _inspection_scene(inspection: dict) -> str:
    """Return a semantic scene, normalizing a Gift Center drawer alias."""
    scene = str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "unknown")
    legacy = inspection.get("vision_intelligence") or {}
    legacy_state = str(legacy.get("screen_state") or "")
    selected = (legacy.get("recognition_breakdown") or {}).get("selected_candidate") or {}
    anchors = selected.get("matched_anchors") or []
    anchor_text = " ".join(str(value) for value in anchors)
    region_text = " ".join(
        str(item.get("label") or "") for item in inspection.get("regions", [])
        if isinstance(item, dict)
    )
    evidence = " ".join((str(inspection.get("text") or ""), anchor_text, region_text)).casefold()
    if scene == "left_drawer_open" and re.search(r"\bgift\s+center\b", evidence):
        return "gift_center"
    if scene == "unknown" and legacy_state == "nest_hud":
        return "nest_overview"
    return scene


def _is_nest_hud_scene(screen_scene: str) -> bool:
    """Nest HUD navigation includes the semantic side drawer opened from the Nest."""
    return str(screen_scene or "unknown") in {"nest_overview", "left_drawer_open"}


def _explicit_paid_control_label(label: str) -> bool:
    """Match spend evidence on the control itself, never on a modal heading."""
    value = str(label or "").strip()
    if not value:
        return False
    if re.search(r"[$€£¥₩₹₽₺₫₴₦¢]|\b(?:buy|top[\s-]?up|recharge)\b", value, re.IGNORECASE):
        return True
    if re.search(r"(?<!\d)(?:50|100|500)(?!\d)", value):
        return True
    return bool(re.search(
        r"\b(?:50|100|500)\s*(?:💎|diamonds?|gems?)\b|"
        r"(?:💎|diamonds?|gems?)\s*(?:50|100|500)\b",
        value, re.IGNORECASE,
    ))


def _regions_touch(first: dict, second: dict, padding: int = 12) -> bool:
    try:
        a = (int(first["left"]), int(first["top"]),
             int(first["left"]) + int(first["width"]),
             int(first["top"]) + int(first["height"]))
        b = (int(second["left"]), int(second["top"]),
             int(second["left"]) + int(second["width"]),
             int(second["top"]) + int(second["height"]))
    except (KeyError, TypeError, ValueError):
        return False
    return not (
        a[2] + padding < b[0] or b[2] + padding < a[0]
        or a[3] + padding < b[1] or b[3] + padding < a[1]
    )


def target_has_monetization_hazard(
    screen_scene: str,
    screen_text: str,
    image: Any,
    regions: list[dict],
    target_region: dict,
) -> bool:
    """Block only paid controls or price tags attached to the selected button.

    Modal titles and unrelated body copy are deliberately excluded: a free gold
    OK/Claim/Collect/Confirm button remains eligible even when the popup heading
    contains words such as "Purchase".
    """
    if image is None or not getattr(image, "width", 0) or not getattr(image, "height", 0):
        return True
    if _explicit_paid_control_label(target_region.get("label", "")):
        return True
    for region in regions or []:
        if region is target_region or not _regions_touch(target_region, region):
            continue
        if _explicit_paid_control_label(region.get("label", "")):
            return True
    return False


def alliance_coin_spent_today(instance_id: str, now: datetime | None = None) -> int:
    """Sum successful Alliance Coin shop purchase logs for this instance and UTC day."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    with connect() as db:
        rows = db.execute(
            """SELECT message FROM execution_logs
               WHERE instance_id=? AND routine='Alliance Shop' AND level='SUCCESS'
                 AND timestamp>=? AND timestamp<?
                 AND message LIKE 'Alliance Coin purchase settled: % coins for %'""",
            (instance_id, start.isoformat(), end.isoformat()),
        ).fetchall()
    total = 0
    for row in rows:
        match = re.search(r"purchased for\s+([0-9][0-9,]*)\s+coins", str(row["message"] or ""), re.IGNORECASE)
        if match:
            total += int(match.group(1).replace(",", ""))
    return total


def tile_is_verified_empty(screen_text: str) -> bool:
    text = str(screen_text or "").casefold()
    if re.search(r"(?<!un)\boccupied\b", text):
        return False
    return bool(re.search(r"\bunoccupied\b|\bempty\b|\bempty tile\b", text))


class DailyLoginStateMachine:
    """Deterministic five-step controller for the verified Gift Center claim flow."""

    STATES = ("nest_hud", "login_gift", "ant_growth_supply", "login_box", "complete")
    STEPS = (
        "open_gift_center",
        "claim_login_gift",
        "claim_growth_weekly_pass_and_ant_growth_supply",
        "claim_login_box",
        "return_to_nest_hud",
    )

    def __init__(self, executor):
        self.executor = executor

    def run(self, task, instance, options, stop_event, adb_path, adb_serial):
        # Keep ADB, resource-guardian, and transition verification centralized
        # in DirectADBExecutor; this controller owns the routine-specific state flow.
        return self.executor._execute_daily_login_rewards(
            task, instance, options, stop_event, adb_path, adb_serial,
        )


class DirectADBExecutor:
    """Fail-closed ADB tap executor using live OCR and harvested visual templates."""

    def __init__(
        self,
        harvester=None,
        sleeper: Callable[[float], None] = time.sleep,
        random_source=None,
        clock: Callable[[], float] = time.monotonic,
    ):
        from .auto_harvester import AutoHarvester
        from .vision_intelligence import VisionIntelligence
        from .resource_guardian import ResourceGuardian
        from .vision_intelligence_v3 import vision_v3
        from .vision_intelligence_v4 import vision_intelligence_v4
        self.harvester = harvester or AutoHarvester()
        self.vision_intelligence = VisionIntelligence()
        self.vision_intelligence_v3 = vision_v3
        self.vision_intelligence_v4 = vision_intelligence_v4
        self.resource_guardian = ResourceGuardian()
        self._resource_guardian_context = {}
        self._opportunistic_last: dict[tuple[str, str], float] = {}
        self._active_devices: dict[str, tuple[str, str | int]] = {}
        self._vision7_recall_active: set[str] = set()
        self._sleep = sleeper
        self._clock = clock
        self._random = random_source or random.Random()
        self._routine_machines: dict[str, Any] = {}
        self._popup_budgets: dict[str, Any] = {}
        self._popup_capture_guard: set[str] = set()
        # PR 2 vision wiring: one Perception facade per slot (cache and
        # low-confidence telemetry are per-instance, never shared across
        # accounts), plus a lazily-built YOLO detector (only if a model
        # file is present; False = present but unusable, do not retry).
        self._perceptions: dict[str, Any] = {}
        self._perceptions_lock = threading.Lock()
        self._perception_low_confidence_last: dict[str, tuple] = {}
        self._yolo_detector: Any = None
        self._telemetry_runs: dict[str, list[dict]] = {}
        self._telemetry_lock = threading.Lock()
        self._deadline_contexts: dict[str, list] = {}
        self._deadline_lock = threading.Lock()
        self._last_telemetry_prune = 0.0
        # Speed track: spatial seed/heal throttle + universal-signal cache.
        self._spatial_maintenance_last: dict[tuple, float] = {}
        self._universal_signal_cache: dict[str, tuple[bytes, dict]] = {}
        # Speed track: verified startup frame reused by the routine body's
        # first capture instead of paying a second screencap+OCR.
        self._startup_frames: dict[str, tuple[float, dict]] = {}
        self._timing_recorders: dict[str, Any] = {}
        self._isolation_frames: dict[str, tuple[float, dict, str]] = {}
        # Last captured frame per slot, for AUTOMATIC failure labeling:
        # every routine failure is labeled with this frame's scene/OCR.
        self._last_inspections: dict[str, dict] = {}
        try:
            from .screen_inspector import warm_rapidocr
            warm_rapidocr()
        except Exception:
            pass

    # -- Structured telemetry ------------------------------------------
    # Best-effort only: safe_* wrappers swallow write failures so a
    # telemetry problem can never break a routine.  Dual-writes alongside
    # execution_logs; the live UI keeps reading the ring.

    def _telemetry_identity(self, task: dict, instance: dict) -> dict:
        instance_id = str(instance.get("id") or "")
        nest_id = str(task.get("nest_id") or "") or None
        identity: dict[str, Any] = {
            "task_id": str(task.get("id") or "") or None,
            "routine_key": str(task.get("routine_key") or "unknown"),
            "instance_id": instance_id or None,
            "nest_id": nest_id,
            "account_id": None, "character_id": None, "character_name": None,
            "source": None, "attempt": 1,
        }
        try:
            payload = json.loads(task.get("payload_json") or "{}")
            if isinstance(payload, dict):
                identity["source"] = payload.get("source")
        except (TypeError, ValueError):
            pass
        try:
            identity["attempt"] = max(1, int(task.get("attempt_count") or 1))
        except (TypeError, ValueError):
            identity["attempt"] = 1
        try:
            with connect() as db:
                if identity["task_id"]:
                    row = db.execute(
                        "SELECT attempt_count FROM automation_tasks WHERE id=?",
                        (identity["task_id"],),
                    ).fetchone()
                    if row is not None:
                        identity["attempt"] = max(1, int(row["attempt_count"] or 1))
                character = None
                if nest_id and nest_id.startswith("character:"):
                    character = db.execute(
                        "SELECT id,character_name FROM instance_characters WHERE id=?",
                        (nest_id[len("character:"):],),
                    ).fetchone()
                if character is None and instance_id:
                    character = db.execute(
                        """SELECT id,character_name FROM instance_characters
                           WHERE instance_id=? AND is_active=1
                           ORDER BY sort_order LIMIT 1""",
                        (instance_id,),
                    ).fetchone()
                if character is not None:
                    identity["character_id"] = character["id"]
                    identity["character_name"] = character["character_name"]
                account = None
                if nest_id and not nest_id.startswith(("character:", "instance:")):
                    account = db.execute(
                        "SELECT id FROM accounts WHERE id=? OR account_reference=? LIMIT 1",
                        (nest_id, nest_id),
                    ).fetchone()
                if account is None and instance_id:
                    account = db.execute(
                        """SELECT account_id AS id FROM assignments
                           WHERE instance_id=? AND released_at IS NULL LIMIT 1""",
                        (instance_id,),
                    ).fetchone()
                if account is not None:
                    identity["account_id"] = account["id"]
        except Exception:
            log.debug("Telemetry identity lookup skipped", exc_info=True)
        return identity

    def _begin_telemetry_run(self, task: dict, instance: dict) -> dict:
        # Tolerate executors constructed without __init__ (tests/fakes).
        if not hasattr(self, "_telemetry_runs"):
            self._telemetry_runs = {}
            self._telemetry_lock = threading.Lock()
            self._last_telemetry_prune = 0.0
        if not hasattr(self, "_clock"):
            self._clock = time.monotonic
        instance_id = str(instance.get("id") or "")
        identity = self._telemetry_identity(task, instance)
        # Opportunistic retention prune, throttled; never blocks a routine.
        try:
            now_mono = self._clock()
            if now_mono - self._last_telemetry_prune > 6 * 3600:
                self._last_telemetry_prune = now_mono
                safe_prune_routine_telemetry()
        except Exception:
            pass
        if hasattr(self, "_perception_low_confidence_last"):
            self._perception_low_confidence_last.pop(instance_id, None)
        run_id = safe_start_routine_run(**identity)
        context = {
            "run_id": run_id, "instance_id": instance_id,
            "routine_key": identity["routine_key"],
            "identity": identity,
            "started_monotonic": self._clock(),
            "popup_count": 0, "dismissal_count": 0,
            "parked_popup_keys": set(),
        }
        with self._telemetry_lock:
            self._telemetry_runs.setdefault(instance_id, []).append(context)
        # A fence left by a quarantined run whose child never returned
        # must not poison this run on the same instance.
        try:
            from .run_verdict import clear_stale_terminal_fence
            clear_stale_terminal_fence(
                instance_id, run_id=run_id,
                started_monotonic=context["started_monotonic"])
        except Exception:
            pass
        safe_record_run_event(
            run_id, "run_started", step_name=identity["routine_key"],
            detail={"source": identity.get("source"),
                    "attempt": identity.get("attempt"),
                    "task_id": identity.get("task_id")},
        )
        return context

    def _active_telemetry_context(self, instance_id: str) -> dict | None:
        runs = getattr(self, "_telemetry_runs", None)
        lock = getattr(self, "_telemetry_lock", None)
        if runs is None or lock is None:
            return None
        with lock:
            stack = runs.get(str(instance_id)) or []
            return stack[-1] if stack else None

    def _record_telemetry_event(self, instance_id: str, event_type: str, **kwargs):
        context = self._active_telemetry_context(instance_id)
        if context is None:
            return None
        return safe_record_run_event(context.get("run_id"), event_type, **kwargs)

    def _record_popup_telemetry(
        self, instance_id: str, *, popup_class: str, action: str,
        success: bool, control_label: str = "", scene_before: str = "",
        scene_after: str = "", reason: str = "", dedupe_key: str = "",
    ) -> None:
        context = self._active_telemetry_context(instance_id)
        if context is None:
            return
        if dedupe_key:
            if dedupe_key in context["parked_popup_keys"]:
                return
            context["parked_popup_keys"].add(dedupe_key)
        context["popup_count"] += 1
        if success:
            context["dismissal_count"] += 1
        safe_record_run_event(
            context.get("run_id"), "popup", step_name=popup_class,
            scene_before=scene_before or None, scene_after=scene_after or None,
            detail={"action": action, "success": bool(success),
                    "control": control_label or None,
                    "reason": reason or None},
        )

    def _machine_telemetry_event(self, instance_id: str, event_type: str, **kwargs):
        """Route flyer state-machine events into the active run."""
        if event_type == "popup":
            detail = kwargs.get("detail") or {}
            self._record_popup_telemetry(
                instance_id, popup_class=str(kwargs.get("step_name") or "unknown_modal"),
                action=str(detail.get("action") or "park"),
                success=bool(detail.get("success")),
                control_label=str(detail.get("control") or ""),
                reason=str(detail.get("reason") or ""),
            )
            return None
        return self._record_telemetry_event(instance_id, event_type, **kwargs)

    def _finish_telemetry_run(self, context: dict, outcome: str, **kwargs) -> None:
        instance_id = str(context.get("instance_id") or "")
        clock = getattr(self, "_clock", time.monotonic)
        lock = getattr(self, "_telemetry_lock", None)
        runs = getattr(self, "_telemetry_runs", {})
        if lock is None:
            stack = runs.get(instance_id) or []
            if context in stack:
                stack.remove(context)
        else:
            with lock:
                stack = runs.get(instance_id) or []
                if context in stack:
                    stack.remove(context)
                if not stack:
                    runs.pop(instance_id, None)
        _finished_monotonic = clock()
        _started_monotonic = context.get("started_monotonic")
        _monotonic_ordered = (
            _started_monotonic is not None
            and _finished_monotonic >= _started_monotonic)
        duration_ms = (
            max(0, int((_finished_monotonic - _started_monotonic) * 1000))
            if _started_monotonic is not None else 0)
        _captures = (getattr(self, "_capture_counters", {}) or {}).pop(
            instance_id, {"count": 0, "total_ms": 0, "fast": 0, "full": 0})
        safe_record_run_event(
            context.get("run_id"), "run_finished",
            step_name=context.get("routine_key"), duration_ms=duration_ms,
            detail={"outcome": outcome,
                    "failure_code": kwargs.get("failure_code"),
                    "popup_count": context.get("popup_count", 0),
                    "dismissal_count": context.get("dismissal_count", 0),
                    "capture_count": _captures.get("count", 0),
                    "capture_total_ms": _captures.get("total_ms", 0),
                    "capture_avg_ms": int(_captures["total_ms"] / _captures["count"])
                    if _captures.get("count") else 0,
                    "capture_fast": _captures.get("fast", 0),
                    "capture_full": _captures.get("full", 0)},
        )
        metadata = dict(kwargs.pop("metadata", None) or {})
        # Evidence chain (Beard 2026-12-27): every verdict must name the
        # execution path, objective, exact character/account, device and
        # fresh-capture count it rests on. Identity was resolved at run
        # start but dropped before the verdict, so stored runs could not
        # prove which nest/account/device produced the evidence (and
        # streaks pooled across nests). Missing links stay explicit
        # None / complete=False -- never invented.
        _identity = context.get("identity") or {}
        _device = (getattr(self, "_active_devices", {}) or {}).get(instance_id)
        # Vision state is measured, never assumed/defaulted: if the
        # probe fails, measured=False and enabled=None.
        try:
            _vision_enabled = bool(vision7_enabled())
            _vision_measured = True
        except Exception:
            _vision_enabled = None
            _vision_measured = False
        _chain = {
            "execution": {
                "run_id": context.get("run_id"),
                "routine_key": context.get("routine_key"),
                "executor": metadata.get("executor"),
                "attempt": _identity.get("attempt"),
            },
            "objective": {"routine_key": context.get("routine_key"),
                          "productive_requirement": None,
                          "productive_met": None},
            "character": {
                "account_id": _identity.get("account_id"),
                "character_id": _identity.get("character_id"),
                "character_name": _identity.get("character_name"),
                "nest_id": _identity.get("nest_id"),
            },
            "device": {
                "instance_id": instance_id or None,
                "adb_serial": str(_device[1]) if _device else None,
            },
            "fresh_captures": {
                "count": _captures.get("count", 0),
                "fast": _captures.get("fast", 0),
                "full": _captures.get("full", 0),
                "vision_measured": _vision_measured,
                "vision_enabled": _vision_enabled,
                "captured": bool(_captures.get("count", 0)),
            },
            "timestamps": {
                "started_monotonic": _started_monotonic,
                "finished_monotonic": _finished_monotonic,
                "duration_ms": duration_ms,
                "monotonic_ordered": bool(_monotonic_ordered),
            },
            "complete": False,
        }

        def _finalize_chain() -> None:
            # complete never overstates (Monkey review 2026-12-27):
            # productive objective met AND account AND character AND
            # device AND measured+enabled vision with fresh captures
            # AND monotonic timestamps. Any missing link -> False.
            _chain["complete"] = bool(
                _chain["execution"]["executor"]
                and _chain["objective"]["productive_met"] is True
                and _chain["character"]["account_id"]
                and _chain["character"]["character_id"]
                and _chain["character"]["character_name"]
                and _chain["device"]["instance_id"]
                and _chain["device"]["adb_serial"]
                and _chain["fresh_captures"]["captured"]
                and _chain["fresh_captures"]["vision_measured"]
                and _chain["fresh_captures"]["vision_enabled"] is True
                and _chain["timestamps"]["monotonic_ordered"])

        metadata["evidence_chain"] = _chain
        # Terminal watchdog fence: a late child success after terminal
        # timeout/quarantine must never PASS or earn streak credit.
        try:
            from .run_verdict import consume_terminal_timeout
            _terminal = consume_terminal_timeout(
                instance_id, started_monotonic=_started_monotonic,
                run_id=context.get("run_id"))
        except Exception:
            _terminal = None
        if _terminal:
            metadata["terminal_timeout"] = True
            metadata["terminal_timeout_reason"] = _terminal.get("reason")
            if outcome == "success":
                outcome = "failure"
            kwargs["failure_code"] = (
                _terminal.get("reason")
                if _terminal.get("reason") in (
                    "routine_timeout_no_heartbeat", "routine_deadline")
                else "routine_timeout_no_heartbeat")
        # Verdict screenshot from the freshest frame this run captured.
        # Scan/switch frames live on the switcher and are remembered
        # into _last_inspections by their executors; alliance and all
        # other routines remember every inspection. Missing frame
        # stays honest None, never a stale previous run frame because
        # execute() pops _last_inspections at run start.
        if not metadata.get("screenshot"):
            try:
                from .run_verdict import save_terminal_screenshot
                _frame = (getattr(self, "_last_inspections", {}) or {}).get(instance_id) or {}
                _image = _frame.get("image") if isinstance(_frame, dict) else None
                _name, _digest = save_terminal_screenshot(
                    context.get("run_id"), _image)
                if _name:
                    metadata["screenshot"] = _name
                    metadata["screenshot_sha256"] = _digest
            except Exception:
                pass
        elif metadata.get("screenshot"):
            # A preexisting screenshot name is hashed from its saved
            # bytes; a missing file or digest downgrades to unknown
            # instead of captured with a None or stale sha256.
            try:
                from .run_verdict import hash_screenshot_file
                metadata["screenshot_sha256"] = hash_screenshot_file(
                    metadata.get("screenshot"))
            except Exception:
                metadata["screenshot_sha256"] = None
        metadata["screenshot_state"] = (
            "captured" if metadata.get("screenshot")
            and metadata.get("screenshot_sha256")
            else "unknown_unhashed" if metadata.get("screenshot")
            else "unknown_no_frame")
        try:
            from .run_verdict import build_verdict, clear_heartbeat, emit_verdict, heartbeat
            hb = heartbeat(instance_id) or {}
            verdict = build_verdict(
                run_id=context.get("run_id"), routine_key=context.get("routine_key") or "unknown",
                instance_id=instance_id, outcome=outcome,
                label=kwargs.get("failure_code") or metadata.get("label") or "ok",
                duration_ms=duration_ms, result=metadata,
                last_step=hb.get("step"))
            _chain["objective"]["productive_requirement"] = verdict.get(
                "productive_requirement")
            _chain["objective"]["productive_met"] = verdict.get(
                "productive_met")
            _finalize_chain()
            verdict["evidence_chain"] = _chain
            metadata["verdict"] = verdict
            metadata["screenshot"] = verdict.get("screenshot")
            metadata["screenshot_state"] = verdict.get("screenshot_state")
            metadata["screenshot_sha256"] = verdict.get(
                "screenshot_sha256")
            # Exactly one terminal verdict, atomically: suppression
            # keys on the durable emitted marker, never on a bare
            # claim, so a watchdog emit that raised cannot leave this
            # run with zero verdicts. If the watchdog already emitted
            # at quarantine time, this late finish suppresses its
            # duplicate and cannot overwrite the timeout row (finish
            # only closes a still-running row).
            from .run_verdict import emit_verdict_once
            emit_verdict_once(instance_id, context.get("run_id"),
                              verdict, emit_fn=emit_verdict)
            clear_heartbeat(instance_id)
        except Exception:
            _finalize_chain()
        safe_finish_routine_run(
            context.get("run_id"), outcome, duration_ms=duration_ms,
            popup_count=context.get("popup_count", 0),
            dismissal_count=context.get("dismissal_count", 0),
            metadata=metadata, **kwargs,
        )

    def _emit_terminal_timeout_verdict(self, instance_id: str,
                                       routine_key: str, label: str,
                                       duration_ms: int) -> bool:
        """Watchdog terminal verdict, emitted once at quarantine time.

        Fence first, auto label from the freshest frame, persist the
        terminal screenshot, build the verdict, and only then claim
        inside the atomic emit: an exception before or during the
        emit releases the claim, so the late child can still emit
        exactly once instead of the run ending with zero verdicts.
        The run row finishes as timeout so the streak resets even if
        the child thread never returns, and the auto label screenshot
        and label id are linked into the same metadata before emit,
        so the label exists even when the child never comes back.
        The child's late finish is then fenced: it cannot PASS,
        re-emit, or overwrite the timeout row. Delivery follows the
        verdict outbox (enrolled only; otherwise honest
        not_configured). No active context: no claim, the child emits.
        """
        try:
            from .run_verdict import (
                build_verdict, emit_verdict, emit_verdict_once,
                heartbeat, mark_terminal_timeout,
                save_terminal_screenshot, terminal_verdict_emitted)
            context = self._active_telemetry_context(instance_id)
            mark_terminal_timeout(
                instance_id, label,
                run_id=context.get("run_id") if context else None)
            if not context:
                return False
            if terminal_verdict_emitted(instance_id,
                                         context.get("run_id")):
                return False
            identity = context.get("identity") or {}
            error = f"[{label}] terminal timeout; slot quarantined."
            auto_label = self._auto_label_failure(
                {"routine_key": routine_key,
                 "id": identity.get("task_id")},
                {"id": instance_id}, error, label, "transient")
            frame = (getattr(self, "_last_inspections", {}) or {}).get(
                str(instance_id)) or {}
            shot, digest = save_terminal_screenshot(
                context.get("run_id"),
                frame.get("image") if isinstance(frame, dict) else None)
            metadata = {"screenshot": shot, "screenshot_sha256": digest,
                        "screenshot_state": ("captured" if shot and digest
                                             else "unknown_no_frame"),
                        "label": label, "quarantined": True,
                        "terminal_timeout": True,
                        "terminal_timeout_reason": label,
                        "auto_failure_screenshot":
                            (auto_label or {}).get("screenshot"),
                        "auto_failure_label":
                            (auto_label or {}).get("id")}
            verdict = build_verdict(
                run_id=context.get("run_id"), routine_key=routine_key,
                instance_id=instance_id, outcome="timeout", label=label,
                duration_ms=duration_ms, result=metadata,
                screenshot_path=shot,
                last_step=(heartbeat(instance_id) or {}).get("step"))
            verdict["auto_failure_screenshot"] = metadata[
                "auto_failure_screenshot"]
            verdict["auto_failure_label"] = metadata[
                "auto_failure_label"]
            metadata["verdict"] = verdict
            if not emit_verdict_once(instance_id, context.get("run_id"),
                                     verdict, emit_fn=emit_verdict):
                return False
            safe_finish_routine_run(
                context.get("run_id"), "timeout",
                duration_ms=duration_ms, metadata=metadata,
                failure_code=label, failure_class="transient",
                error=error)
            return True
        except Exception:
            log.debug("Terminal timeout verdict skipped", exc_info=True)
            return False

    # -- Routine deadlines / cancellation ------------------------------
    # One DeadlineContext per active run, checked at capture / tap /
    # sleep / wait boundaries.  Cooperative by necessity (threads cannot
    # be force-killed); the scheduler adds deadline+grace enforcement
    # with slot quarantine for executions that ignore every boundary.

    def _deadline_registry(self):
        if not hasattr(self, "_deadline_contexts"):
            self._deadline_contexts = {}
            self._deadline_lock = threading.Lock()
        return self._deadline_contexts, self._deadline_lock

    def _active_deadline(self, instance_id: str):
        contexts, lock = self._deadline_registry()
        with lock:
            stack = contexts.get(str(instance_id)) or []
            return stack[-1] if stack else None

    def _check_deadline(self, instance_id: str, where: str = "") -> None:
        try:
            from .run_verdict import beat as _beat
            _beat(instance_id, where or "boundary")
        except Exception:
            pass
        context = self._active_deadline(instance_id)
        if context is not None:
            context.check(where)

    def cancel_routine(self, instance_id: str, reason: str) -> bool:
        """Cancel the active routine on one slot at its next boundary."""
        context = self._active_deadline(instance_id)
        if context is None:
            return False
        context.cancel(reason)
        return True

    def _now(self) -> float:
        # Tolerate executors constructed without __init__ (tests/fakes).
        clock = getattr(self, "_clock", None)
        return clock() if callable(clock) else time.monotonic()

    def _timing_recorder(self, instance_id: str):
        recorders = getattr(self, "_timing_recorders", None)
        if recorders is None:
            recorders = self._timing_recorders = {}
        return recorders.get(str(instance_id))

    def _begin_timing(self, instance_id: str):
        from .routine_timing import StepRecorder
        recorder = StepRecorder(clock=self._now)
        recorders = getattr(self, "_timing_recorders", None)
        if recorders is None:
            recorders = self._timing_recorders = {}
        recorders[str(instance_id)] = recorder
        return recorder

    def _record_timing_step(self, instance_id, name, started, kind="tap"):
        try:
            from .run_verdict import beat as _beat
            _beat(str(instance_id), str(name))
        except Exception:
            pass
        recorder = self._timing_recorder(instance_id)
        if recorder is not None:
            recorder.record(name, started, kind)

    def _sleep_for(self, instance_id: str, seconds: float) -> None:
        started = self._now()
        context = self._active_deadline(instance_id)
        if context is None:
            self._sleep(seconds)
        else:
            context.sleep(seconds, sleeper=self._sleep)
        self._record_timing_step(instance_id, "sleep", started, "sleep")

    @staticmethod
    def _quiet_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    def _tap(self, adb_path: str, adb_serial: str | int, x: int, y: int) -> None:
        _tap_started = self._now()
        getattr(self, "_startup_frames", {}).clear()
        serial = (
            str(adb_serial).strip() if isinstance(adb_serial, str)
            else f"127.0.0.1:{int(adb_serial)}"
        )
        from .adb_transport import run_adb_command
        try:
            result = run_adb_command(
                adb_path, serial, ["shell", "input", "tap", str(int(x)), str(int(y))], timeout=8,
            )
        except OSError:
            result = run_hidden(
                [adb_path, "-s", serial, "shell", "input", "tap", str(int(x)), str(int(y))],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, check=False,
            )
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", "replace") if isinstance(result.stderr, bytes) else str(result.stderr or "")
            stdout = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else str(result.stdout or "")
            raise RuntimeError((stderr or stdout or "ADB tap command failed.").strip()[:250])
        for _iid, _device in list(getattr(self, "_active_devices", {}).items()):
            if str(_device[1]) == serial:
                _rec = self._timing_recorder(_iid)
                try:
                    from .run_verdict import beat as _beat
                    _beat(str(_iid), "tap:adb")
                except Exception:
                    pass
                if _rec is not None:
                    _rec.mark_first_action()
                    _rec.record("tap:adb", _tap_started, "tap")
                break

    def _best_region(self, inspection: dict, labels: tuple[str, ...]) -> dict | None:
        choices = []
        matching = []
        for region in inspection.get("regions", []):
            if region.get("label") not in labels:
                continue
            matching.append(region)
            confidence = float(region.get("confidence") or 0)
            template_score = region.get("template_score")
            if confidence < LABEL_CONFIDENCE_MINIMUM and (
                template_score is None or float(template_score) < TEMPLATE_CONFIDENCE_MINIMUM
            ):
                continue
            choices.append(region)
        if not choices:
            # Language-independent fallback: OCR has identified no matching text,
            # so prefer a visually verified gold/green action box whose own crop
            # contains no price/purchase evidence. Popup headlines are irrelevant.
            action_intent = any(str(label).casefold() in {
                "claim", "free", "collect", "ok", "help", "go", "gather"
            } for label in labels)
            if action_intent:
                for button in inspection.get("universal_action_buttons", []):
                    if button.get("tap_approved") and button.get("cost_safe"):
                        choices.append({
                            "label": labels[0], "left": button["left"], "top": button["top"],
                            "width": button["width"], "height": button["height"],
                            "confidence": 95, "template_score": 1.0,
                            "match_method": "universal_hsv_action_button",
                            "button_ocr_text": button.get("ocr_text", ""),
                            "button_cost_safe": True,
                        })
                        break
            # If there is no action rectangle, a badge can be used only as a
            # navigation entry for a routine already seeking a free/claim action.
            if action_intent and not choices:
                badges = inspection.get("universal_badges", [])
                if badges:
                    badge = badges[0]
                    choices.append({
                        "label": labels[0], "left": badge["left"], "top": badge["top"],
                        "width": badge["width"], "height": badge["height"],
                        "confidence": 92, "template_score": 1.0,
                        "match_method": "universal_notification_badge",
                    })
        if not choices:
            # Preserve the exact weak candidate and recognition breakdown when
            # the legacy OCR/template floor prevents it from reaching the tap gate.
            instance_id = inspection.get("_instance_id")
            analysis = inspection.get("vision_intelligence")
            if matching and instance_id and isinstance(analysis, dict):
                weak = max(
                    matching,
                    key=lambda item: (
                        float(item.get("template_score") or 0),
                        float(item.get("confidence") or 0),
                    ),
                )
                reason = "target_candidate_below_verified_control_threshold"
                self.vision_intelligence.audit_decision(
                    str(instance_id), analysis, weak, "DENY", reason,
                    {
                        "requested_labels": list(labels),
                        "minimum_ocr_confidence": LABEL_CONFIDENCE_MINIMUM,
                        "minimum_template_score": TEMPLATE_CONFIDENCE_MINIMUM,
                    },
                )
                record_execution_log(
                    str(instance_id), "Vision Intelligence", "WARN",
                    f"Skipped {weak.get('label')!r}: OCR {weak.get('confidence', 0)}%, "
                    f"template {weak.get('template_score')}; requested labels {labels}. "
                    f"Screen={analysis.get('screen_state')} ({analysis.get('screen_confidence')}); "
                    "no tap was issued.",
                )
            # Vision 7.0 asks the configured VLM only after two distinct live
            # inspections for this active goal produced no actionable OCR/template target.
            if vision7_enabled() and labels and not inspection.get("_vision7_fallback_checked"):
                inspection["_vision7_fallback_checked"] = True
                image = inspection.get("image")
                if image is not None:
                    try:
                        from io import BytesIO
                        from .vlm_fallback import maybe_solve
                        from .vision_verifier import classify_screen_state
                        frame = BytesIO()
                        image.convert("RGB").resize((540, 960)).save(frame, format="PNG")
                        png = frame.getvalue()
                        nearby = [str(inspection.get("text") or "")] + [str(item.get("label") or "") for item in inspection.get("regions", [])]
                        fallback = maybe_solve(
                            str(instance_id or ""), png, classify_screen_state(inspection),
                            " / ".join(str(x) for x in labels), nearby,
                            actionable_control_found=False,
                        )
                        if fallback.get("status") == "candidate":
                            selector = fallback["selector"]
                            sx, sy = image.width / 540.0, image.height / 960.0
                            width, height = max(12, int(40 * sx)), max(12, int(30 * sy))
                            x, y = int(selector["x"] * sx), int(selector["y"] * sy)
                            return {
                                "label": selector["target_label"],
                                "left": max(0, x - width // 2),
                                "top": max(0, y - height // 2),
                                "width": width, "height": height,
                                "confidence": 100, "template_score": 0.85,
                                "_vision7": True, "_vision7_screen_hash": fallback["screen_hash"],
                                "_vision7_goal": " / ".join(str(x) for x in labels),
                                "_vision7_selector": selector,
                            }
                        if fallback.get("status") in {"skipped", "rejected", "error"}:
                            record_execution_log(
                                str(instance_id or ""), "Vision Intelligence 7.0", "WARN",
                                "VLM fallback " + str(fallback.get("status")) + ": " + str(fallback.get("reason") or "no safe candidate"),
                            )
                    except Exception as exc:
                        log.warning("Vision 7.0 VLM fallback skipped: %s", str(exc)[:240])
            return None
        for item in choices:
            item["_vision_v4_match"] = self.vision_intelligence_v4.choose_match_method(
                item,
                str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "unknown"),
            )
        best = max(
            choices,
            key=lambda item: (
                float((item.get("_vision_v4_match") or {}).get("reliability") or 0.5),
                float((item.get("_vision_v4_match") or {}).get("score") or 0),
                float(item.get("template_score") or 0),
                float(item.get("confidence") or 0),
            ),
        )
        # Verified-coordinate cache (per slot/session): a control whose
        # tap previously verified, re-corroborated by current-frame OCR
        # at the same normalized position (+-2%), skips template tier
        # routing. Mismatch invalidates; cached coords are never tapped
        # without current-frame OCR corroboration.
        try:
            cache = getattr(self, "_verified_anchor_cache", None)
            if cache is None:
                cache = self._verified_anchor_cache = {}
            image = inspection.get("image")
            scene = _inspection_scene(inspection)
            key = (str(inspection.get("_instance_id") or ""), scene,
                   str(best.get("label") or ""))
            if image is not None and getattr(image, "width", 0):
                cx = (float(best.get("left") or 0)
                      + float(best.get("width") or 0) / 2) / image.width
                cy = (float(best.get("top") or 0)
                      + float(best.get("height") or 0) / 2) / image.height
                hit = cache.get(key)
                if hit and abs(hit[0] - cx) <= 0.02 and abs(hit[1] - cy) <= 0.02 \
                        and hit[2] == (image.width, image.height):
                    best["_anchor_cache_verified"] = True
                elif hit:
                    cache.pop(key, None)
        except Exception:
            pass
        return best

    @staticmethod
    def _tier_is_locked(inspection: dict, region: dict) -> bool:
        """Reject a tier when a nearby OCR box explicitly marks it locked."""
        center_x=int(region.get("left",0))+int(region.get("width",0))/2
        center_y=int(region.get("top",0))+int(region.get("height",0))/2
        for marker in inspection.get("regions",[]):
            label=str(marker.get("label") or "").strip().casefold()
            if not any(marker in label for marker in ("locked", "lock", "unlock", "not available", "coming soon")):
                continue
            marker_x=int(marker.get("left",0))+int(marker.get("width",0))/2
            marker_y=int(marker.get("top",0))+int(marker.get("height",0))/2
            near_x=max(90,int(region.get("width",0))*2)
            # Keep adjacent 60px-spaced tier rows from inheriting a lock badge.
            near_y=max(40,int(region.get("height",0))*1.5)
            if abs(marker_x-center_x)<=near_x and abs(marker_y-center_y)<=near_y:
                return True
        return False

    @staticmethod
    def _tier_icon_greyed(inspection: dict, region: dict) -> bool:
        """Locked carousel tiers render grey/desaturated (T5/T6 in Antonio's
        Mover Habitat screenshots); unlocked tiers are coloured. Sample the
        icon box above the T-label; only call it locked when clearly grey."""
        image=inspection.get("image")
        if image is None or not hasattr(image,"convert"):
            return False
        try:
            rgb=image.convert("RGB")
            cx=int(region.get("left",0))+int(region.get("width",0))//2
            label_top=int(region.get("top",0))
            half=max(12,int(image.width*0.045))
            y_bottom=max(0,label_top-int(image.height*0.012))
            y_top=max(0,y_bottom-int(image.height*0.055))
            sats=[]; brights=[]
            for y in range(y_top,y_bottom,4):
                for x in range(max(0,cx-half),min(image.width,cx+half),4):
                    r,g,b=rgb.getpixel((x,y))[:3]
                    if (r+g+b)/3>=55:  # icon pixels only, not dark panel bg
                        sats.append(max(r,g,b)-min(r,g,b)); brights.append((r+g+b)/3)
            if len(sats)<20:
                return False
            return (sum(sats)/len(sats))<16 and (sum(brights)/len(brights))<165
        except Exception:
            return False

    def _training_tier_region(self, inspection: dict, requested_tier: str) -> tuple[str, dict] | None:
        """Configured tier (Antonio: T1) from the habitat tier carousel.

        Tiers run T1-T14; the carousel shows a window (e.g. T2-T6, T5/T6
        greyed-locked) and scrolls. Prefer labels in the carousel band
        (lower panel); fall back to any exact label for legacy layouts."""
        if requested_tier == "Highest Unlocked (Auto)":
            tiers=[f"T{level}" for level in range(14,0,-1)]
        else:
            tiers=[requested_tier]
        image=inspection.get("image")
        height=getattr(image,"height",0) or 0
        for tier in tiers:
            candidates=[]
            for region in inspection.get("regions",[]):
                if str(region.get("label") or "").strip()!=tier:
                    continue
                confidence=float(region.get("confidence") or 0)
                template=region.get("template_score")
                if confidence<LABEL_CONFIDENCE_MINIMUM and (
                    template is None or float(template)<TEMPLATE_CONFIDENCE_MINIMUM):
                    continue
                cy=int(region.get("top",0))+int(region.get("height",0))/2
                in_band=bool(height) and height*0.60<=cy<=height*0.84
                candidates.append((0 if in_band else 1,-confidence,region))
            for _band,_conf,region in sorted(candidates,key=lambda item:(item[0],item[1])):
                if not self._tier_is_locked(inspection,region) and not self._tier_icon_greyed(inspection,region):
                    return tier,region
        return None

    @staticmethod
    def _visible_training_tiers(inspection: dict) -> list[int]:
        tiers=set()
        for region in inspection.get("regions",[]):
            match=re.fullmatch(r"T(\d{1,2})",str(region.get("label") or "").strip())
            if match and 1<=int(match.group(1))<=14:
                tiers.add(int(match.group(1)))
        return sorted(tiers)

    @staticmethod
    def _parse_amount(value: str) -> float:
        text=str(value or "").strip().replace(",","")
        match=re.fullmatch(r"(\d+(?:\.\d+)?)([KMB]?)",text,re.IGNORECASE)
        if not match:
            return 0.0
        scale={"":1,"K":1_000,"M":1_000_000,"B":1_000_000_000}[match.group(2).upper()]
        return float(match.group(1))*scale

    @classmethod
    def _training_quantity(cls, inspection: dict) -> tuple[int,int] | None:
        """Slider quantity '22 /415' from the quantity row, not habitat
        level (11/45) or resource costs (have/need) elsewhere."""
        image=inspection.get("image"); height=getattr(image,"height",0) or 0
        best=None
        for region in inspection.get("regions",[]):
            label=str(region.get("label") or "")
            cy=int(region.get("top",0))+int(region.get("height",0))/2
            if height and not (height*0.68<=cy<=height*0.85):
                continue
            for match in re.finditer(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)",label):
                qty,max_qty=int(match.group(1).replace(",","")),int(match.group(2).replace(",",""))
                if 0<=qty<=max_qty and max_qty>=10:
                    if best is None or max_qty>best[1]:
                        best=(qty,max_qty)
        if best:
            return best
        for match in re.finditer(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)",str(inspection.get("text") or "")):
            qty,max_qty=int(match.group(1).replace(",","")),int(match.group(2).replace(",",""))
            if 10<=max_qty and qty<=max_qty and (best is None or max_qty>best[1]):
                best=(qty,max_qty)
        return best

    @classmethod
    def _training_affordable_qty(cls, inspection: dict, qty: int, max_qty: int) -> int:
        """Affordable batch from cost row have/need pairs (red = need>have).
        Costs scale with quantity, so affordable = qty * min(have/need)."""
        if qty<=0:
            return max_qty
        image=inspection.get("image"); height=getattr(image,"height",0) or 0
        ratio=1.0; seen=False
        for region in inspection.get("regions",[]):
            cy=int(region.get("top",0))+int(region.get("height",0))/2
            if height and not (height*0.82<=cy<=height*0.93):
                continue
            for match in re.finditer(r"([\d,.]+[KMB]?)\s*/\s*([\d,.]+[KMB]?)",
                                     str(region.get("label") or ""),re.IGNORECASE):
                have,need=cls._parse_amount(match.group(1)),cls._parse_amount(match.group(2))
                if need>0:
                    seen=True; ratio=min(ratio,have/need)
        if not seen or ratio>=1:
            return max_qty
        return max(0,min(max_qty,int(qty*ratio)))

    @staticmethod
    def _region_green_fraction(inspection: dict, region: dict) -> float:
        image=inspection.get("image")
        if image is None or not hasattr(image,"convert"):
            return 0.0
        try:
            rgb=image.convert("RGB")
            cx=int(region.get("left",0))+int(region.get("width",0))//2
            cy=int(region.get("top",0))+int(region.get("height",0))//2
            half_w=max(30,int(image.width*0.15)); half_h=max(10,int(image.height*0.022))
            hits=total=0
            for y in range(max(0,cy-half_h),min(image.height,cy+half_h),4):
                for x in range(max(0,cx-half_w),min(image.width,cx+half_w),6):
                    r,g,b=rgb.getpixel((x,y))[:3]; total+=1
                    if g>=80 and g>r*1.18 and g>b*1.08:
                        hits+=1
            return hits/total if total else 0.0
        except Exception:
            return 0.0

    @classmethod
    def _green_train_region(cls, inspection: dict) -> dict | None:
        """The green timer Train button (bottom-right). The gold diamond
        'Train Now' button (bottom-left) is FORBIDDEN and never matches:
        exact label 'Train', right half, visibly green."""
        image=inspection.get("image")
        if image is None:
            return None
        candidates=[]
        for region in inspection.get("regions",[]):
            if str(region.get("label") or "").strip()!="Train":
                continue
            cx=int(region.get("left",0))+int(region.get("width",0))/2
            cy=int(region.get("top",0))+int(region.get("height",0))/2
            if cx<image.width*0.52 or cy<image.height*0.84:
                continue
            if float(region.get("confidence") or 0)<LABEL_CONFIDENCE_MINIMUM and region.get("template_score") is None:
                continue
            green=cls._region_green_fraction(inspection,region)
            if green>=0.25:
                candidates.append((green,region))
        if not candidates:
            return None
        return max(candidates,key=lambda item:item[0])[1]

    @staticmethod
    def _is_auto_use_modal(inspection: dict) -> bool:
        text=str(inspection.get("text") or "")
        labels=" ".join(str(r.get("label") or "") for r in inspection.get("regions",[]))
        return bool(re.search(r"auto\s*use|resource\s+boxes\s+are\s+automatically\s+used",
                              text+" "+labels,re.IGNORECASE))

    @staticmethod
    def _training_started(before: dict, after: dict) -> bool:
        """Queue/timer evidence after green Train (+Auto Use OK): training
        queue text, alliance Help/speedup surface, or panel closed to nest."""
        text=str(after.get("text") or "")
        labels=" ".join(str(r.get("label") or "") for r in after.get("regions",[]))
        haystack=text+" "+labels
        if re.search(r"\btraining\b|in\s+queue|queue\s*\d|help\s+all|alliance\s+help",
                     haystack,re.IGNORECASE):
            return True
        # Habitat panel gone (no Train/Train Now pair) + timer or nest chrome.
        panel_gone=not re.search(r"train\s+now",haystack,re.IGNORECASE)
        timer=bool(re.search(r"\b\d{1,2}:\d{2}:\d{2}\b",haystack))
        nest=bool(re.search(r"\b(?:quests|bag|mail|alliance|more)\b",haystack,re.IGNORECASE))
        return panel_gone and (timer or nest) and after.get("fingerprint")!=before.get("fingerprint")

    def _dismiss_svip_privilege_card(
        self, instance_id: str, adb_path: str, adb_serial: str | int, inspection: dict,
    ) -> dict:
        """Mark a privilege card as an interruption; never tap through it."""
        record_execution_log(
            instance_id, "Monetization Guard", "WARN",
            "SVIP Privilege Card detected; automatic dismissal is disabled pending safe traceback.",
        )
        return inspection

    def _dismiss_safety_popup(self, adb_path: str, adb_serial: str | int, instance_id: str, inspection: dict) -> bool:
        text = str(inspection.get("text") or "")
        labels = [str(item.get("label") or "") for item in inspection.get("regions", [])]
        scene = _inspection_scene(inspection)
        nest_hud = _is_nest_hud_scene(scene)
        overlay = (inspection.get("vision_intelligence") or {}).get("overlay") or {}
        if is_svip_privilege_card_visible(" ".join([text, *labels])) and not nest_hud:
            reason = "SVIP Privilege Card detected; no automatic dismissal tap was attempted."
        elif overlay.get("blocked") and not nest_hud:
            reason = "Vision Intelligence detected a full-screen overlay; traceback recovery is required."
        else:
            return False
        record_execution_log(instance_id, "Popup Safety", "WARN", reason)
        return False

    def _trigger_inventory_shield_on_threat(
        self, instance_id: str, adb_path: str, adb_serial: str,
    ) -> dict:
        """Use only a profile-enabled, owned inventory shield before emergency lockdown."""
        context = self._resource_guardian_context.get(instance_id) or {}
        rules = context.get("rules") or {}
        override = dict(rules.get("under_attack_override") or {})
        if not (
            override.get("enabled") is True
            and override.get("auto_bubble") is True
            and override.get("pause_outbound_marches") is True
        ):
            return {"attempted": False, "reason": "inventory shield override is disabled"}
        scope_id = str(context.get("scope_id") or f"instance:{instance_id}")
        try:
            with connect() as db:
                row = db.execute(
                    """SELECT enabled,sub_options_json FROM nest_routine_profiles
                       WHERE nest_id=? AND routine_key='shield'""", (scope_id,)
                ).fetchone()
            if not row or not row["enabled"]:
                return {"attempted": False, "reason": "Shield routine is not enabled for this nest"}
            from .automation import safe_options
            try:
                saved_options = json.loads(row["sub_options_json"] or "{}")
            except (ValueError, TypeError):
                saved_options = {}
            shield_options = safe_options("shield", saved_options)
            if (
                shield_options.get("auto_shield") is not True
                or shield_options.get("inventory_shields_only") is not True
            ):
                return {"attempted": False, "reason": "inventory-only Auto-Bubble is not enabled"}
            previous = self._resource_guardian_context.get(instance_id)
            self._resource_guardian_context[instance_id] = {
                "scope_id": scope_id, "routine_key": "shield",
                "rules": rules, "options": shield_options,
            }
            try:
                from .gameplay_suite import execute_shield_inventory
                result = execute_shield_inventory(
                    self, {"id": instance_id}, shield_options,
                    adb_path, adb_serial, None, has_diamond_purchase_prompt,
                )
                record_execution_log(
                    instance_id, "Vision 3.0 Inventory Shield",
                    "SUCCESS" if result.get("verified") and result.get("diamond_spend", 0) == 0 else "WARN",
                    f"Threat response: {result.get('shield_item_used') or result.get('skipped') or 'attempt completed'}; "
                    "premium currency spend=0.",
                )
                return {"attempted": True, **result}
            finally:
                if previous is None:
                    self._resource_guardian_context.pop(instance_id, None)
                else:
                    self._resource_guardian_context[instance_id] = previous
        except Exception as exc:
            record_execution_log(
                instance_id, "Vision 3.0 Inventory Shield", "WARN",
                f"Inventory-only shield response was not verified: {str(exc)[:300]}. No premium spend was attempted.",
            )
            return {"attempted": True, "verified": False, "reason": str(exc)[:300]}

    def _run_opportunistic_actions(
        self, instance_id: str, adb_path: str, adb_serial: str,
        stop_event: threading.Event | None = None,
    ) -> dict:
        """Tap one verified free help/harvest candidate only after a routine is complete."""
        if stop_event is not None and stop_event.is_set():
            return {"tapped": False, "reason": "runtime is stopping"}
        try:
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            analysis = inspection.get("vision_intelligence") or {}
            temporal = inspection.get("vision_intelligence_v3") or {}
            screen_text = str(inspection.get("text") or "")
            scene = _inspection_scene(inspection)
            if (
                analysis.get("screen_state") != "nest_hud"
                or analysis.get("blocked")
                or (analysis.get("overlay") or {}).get("blocked")
                or temporal.get("temporal_state") != "Stable"
                or (
                    not _is_nest_hud_scene(scene)
                    and has_diamond_purchase_prompt(screen_text)
                )
            ):
                return {"tapped": False, "reason": "Nest HUD is not stable and unobstructed"}
            tactical = temporal.get("tactical") or {}
            for candidate in tactical.get("opportunistic_candidates", []):
                label = str(candidate.get("label") or "").strip()
                kind = str(candidate.get("kind") or "")
                if kind not in {"alliance_help", "nest_harvest"}:
                    continue
                allowed_labels = (
                    {"help", "alliance help", "assist alliance", "help all"}
                    if kind == "alliance_help"
                    else {"collect", "harvest", "free collect", "gather bubble", "claim resource"}
                )
                if label.casefold() not in allowed_labels:
                    continue
                cooldown_key = (str(instance_id), label.casefold())
                now_mono = time.monotonic()
                if now_mono - self._opportunistic_last.get(cooldown_key, 0.0) < 60.0:
                    continue
                region = self._best_region(inspection, (label,))
                if region is None:
                    # OCR may split the visual phrase into one-word boxes; tap
                    # only the exact visible action word, never an inferred box.
                    word_labels = (
                        ("Help", "Assist") if kind == "alliance_help"
                        else ("Collect", "Harvest", "Claim", "Gather")
                    )
                    region = self._best_region(inspection, word_labels)
                if region is None:
                    continue
                if target_has_monetization_hazard(
                    scene, screen_text, inspection.get("image"),
                    inspection.get("regions") or [], region,
                ):
                    continue
                after = self._tap_verified_region(
                    instance_id, "Opportunistic Free Collect",
                    adb_path, adb_serial, inspection, region, [], stop_event,
                    require_transition=True,
                )
                self._opportunistic_last[cooldown_key] = now_mono
                record_execution_log(
                    instance_id, "Vision 3.0 Opportunistic Collect", "SUCCESS",
                    f"Verified free {kind.replace('_', ' ')} action: {label}. "
                    "Executed after the routine's planned path completed.",
                )
                return {"tapped": True, "kind": kind, "label": label,
                        "screen_state_after": (after.get("vision_intelligence") or {}).get("screen_state")}
            return {"tapped": False, "reason": "no verified free Nest HUD candidate"}
        except Exception as exc:
            record_execution_log(
                instance_id, "Vision 3.0 Opportunistic Collect", "INFO",
                f"Skipped optional free collect; current routine result was preserved: {str(exc)[:240]}",
            )
            return {"tapped": False, "reason": str(exc)[:240]}

    # -- Perception facade wiring (vision PR 2) ------------------------
    # Every live capture is annotated by the per-slot Perception facade:
    # calibrated region confidence, scene decision, facade cache, and
    # deduped low-confidence telemetry into the active routine run.
    # YOLO popup_close_x (only when a model file is present) is gated
    # at the safe-control floor in the top-right quadrant before it may
    # enter the dismissal path as an exact "Close X" region.

    def _perception_for(self, instance_id: str):
        from .perception import Perception

        key = str(instance_id)
        perceptions = getattr(self, "_perceptions", None)
        if perceptions is None:
            perceptions = self._perceptions = {}
            self._perceptions_lock = threading.Lock()
            self._perception_low_confidence_last = {}
        with self._perceptions_lock:
            facade = perceptions.get(key)
            if facade is None:
                def _sink(event, _key=key):
                    scene = str(event.get("scene") or "unknown")
                    decision = str(event.get("decision") or "park")
                    last = self._perception_low_confidence_last.get(_key)
                    if last == (scene, decision):
                        return  # one event per scene/decision stretch
                    self._perception_low_confidence_last[_key] = (scene, decision)
                    self._record_telemetry_event(
                        _key, "perception_low_confidence",
                        step_name=scene, scene_before=scene,
                        detail={
                            "confidence": event.get("confidence"),
                            "decision": decision,
                            "fingerprint": event.get("fingerprint"),
                        },
                    )

                facade = Perception(event_sink=_sink)
                perceptions[key] = facade
            return facade

    def _invalidate_perception(self, instance_id: str | None = None) -> None:
        """Tap/back boundary: cached perception must not outlive the tap.

        Fingerprint keying already prevents stale regions on a changed
        frame; this is the belt-and-braces drop the facade contract
        asks executors for.  Tolerant of partially-built executors.
        """
        try:
            perceptions = getattr(self, "_perceptions", {}) or {}
            if instance_id is None:
                for facade in list(perceptions.values()):
                    facade.invalidate()
            elif str(instance_id) in perceptions:
                perceptions[str(instance_id)].invalidate()
            harvester = getattr(self, "harvester", None)
            invalidate = getattr(harvester, "invalidate_perception_cache", None)
            if callable(invalidate):
                invalidate(instance_id)
        except Exception:
            log.debug("Perception invalidation skipped", exc_info=True)

    def _yolo_close_regions(self, inspection: dict) -> list[dict]:
        """Gated YOLO popup_close_x region, or [] when absent/unsafe."""
        from .perception import SAFE_CONTROL_MIN_CONFIDENCE, normalize_confidence

        image = inspection.get("image")
        if image is None:
            return []
        # Only spend inference where a popup is plausible; normal HUD
        # polls stay on the OCR/cache speed path.
        try:
            from .popup_interrupter import NONE, classify_popup

            popup_class = classify_popup(inspection)
        except Exception:
            popup_class = "unknown_modal"
        text = str(inspection.get("text") or "").casefold()
        overlay = (inspection.get("vision_intelligence") or {}).get("overlay") or {}
        plausible = (
            popup_class != NONE
            or bool(overlay.get("blocked"))
            or any(marker in text for marker in (
                "offer", "pack", "purchase", "announcement",
                "congratulations", "privilege", "popup", "reward",
            ))
        )
        if not plausible:
            return []
        detector = getattr(self, "_yolo_detector", None)
        if detector is False:
            return []
        if detector is None:
            model = Path(__file__).resolve().parents[1] / "assets" / "models" / "hud_yolo11n.onnx"
            if not model.is_file():
                return []  # no model installed; retry if one appears
            try:
                from .yolo_detector import YoloHudDetector

                detector = YoloHudDetector(model)
            except Exception:
                self._yolo_detector = False
                return []
            if not detector.available:
                self._yolo_detector = False
                log.debug("YOLO HUD model present but runtime unavailable; skipping")
                return []
            self._yolo_detector = detector
        if not getattr(detector, "available", True):
            return []
        try:
            candidates = detector.candidates(image) or []
        except Exception:
            log.debug("YOLO HUD detection skipped", exc_info=True)
            return []
        closes = [
            item for item in candidates
            if isinstance(item, dict)
            and str(item.get("label") or "").casefold() == "popup_close_x"
        ]
        if not closes:
            return []
        best = max(closes, key=lambda item: normalize_confidence(item.get("confidence")))
        confidence = normalize_confidence(best.get("confidence"))
        width = float(getattr(image, "width", 0) or 0)
        height = float(getattr(image, "height", 0) or 0)
        try:
            cx = float(best.get("left") or 0) + float(best.get("width") or 0) / 2
            cy = float(best.get("top") or 0) + float(best.get("height") or 0) / 2
            box_w = float(best.get("width") or 0)
            box_h = float(best.get("height") or 0)
        except (TypeError, ValueError):
            return []
        accepted = (
            confidence >= SAFE_CONTROL_MIN_CONFIDENCE
            and width > 0 and height > 0 and box_w > 0 and box_h > 0
            and cx >= width * 0.72 and cy <= height * 0.28
        )
        inspection["_yolo_close_x"] = {
            "confidence": confidence, "accepted": bool(accepted),
            "reason": "gated_close_x" if accepted else "below_safe_floor_or_quadrant",
        }
        if not accepted:
            return []
        return [{
            **best,
            "label": "Close X",
            "yolo_label": "popup_close_x",
            "source": str(best.get("source") or "yolo11n_onnx"),
            "calibrated_confidence": confidence,
        }]

    def _annotate_perception(self, instance_id: str, inspection: dict) -> dict:
        """Annotate one live capture; never break capture on failure."""
        try:
            self._perception_for(instance_id).annotate_inspection(
                inspection, detector_regions=self._yolo_close_regions(inspection)
            )
        except Exception:
            log.debug("Perception annotation skipped for %s", instance_id, exc_info=True)
        return inspection

    def _note_capture_timing(self, instance_id: str, inspection: dict,
                             *, path: str, started: float) -> dict:
        """Per-step ms evidence: capture path timing on every frame.

        Antonio 2026-12-24: routines must feel almost instant and speed
        claims must be measured, not vibes. Every inspection now carries
        timing_ms {capture_total, path, ...harvester inspect/template},
        and the active run accumulates capture count/total/avg into its
        run_finished telemetry detail.
        """
        try:
            from .run_verdict import beat as _beat
            _beat(str(instance_id), f"capture:{path}")
            total_ms = max(0, int((self._now() - started) * 1000))
            timing = {"capture_total": total_ms, "path": path}
            perception = inspection.get("perception") or {}
            if isinstance(perception.get("timing_ms"), dict):
                timing.update(perception["timing_ms"])
            inspection["timing_ms"] = timing
            counters = getattr(self, "_capture_counters", None)
            if counters is None:
                counters = self._capture_counters = {}
            entry = counters.setdefault(str(instance_id),
                                        {"count": 0, "total_ms": 0,
                                         "fast": 0, "full": 0})
            entry["count"] += 1
            entry["total_ms"] += total_ms
            entry[path] = entry.get(path, 0) + 1
            recorder = self._timing_recorder(instance_id)
            if recorder is not None:
                recorder.record(f"capture:{path}", started, "capture")
                recorder.captures["full_ocr"] += 1
                if inspection.get("cache_hit") or inspection.get("ocr_cache_hit"):
                    recorder.captures["cache_hits"] += 1
            if inspection.get("image") is not None and not inspection.get("cheap_fingerprint"):
                from .character_switcher import cropped_fingerprint
                inspection["cheap_fingerprint"] = cropped_fingerprint(
                    inspection["image"])
        except Exception:
            pass
        return inspection

    def _capture_fast_inspection_raw(self, instance_id: str, adb_path: str, adb_serial: str,
                                     png: bytes | None = None) -> dict:
        """One ADB frame + singleton RapidOCR; avoid Brain/V3/V4 multi-pass preflight."""
        _started = self._now()
        if png is None:
            png = self.harvester._capture_png(adb_path, adb_serial)
        inspection = self.harvester.inspect_live_frame(instance_id, png)
        inspection["_instance_id"] = str(instance_id)
        self._active_devices[str(instance_id)] = (str(adb_path), adb_serial)
        try:
            from .screen_inspector import classify_nest_hud_fast
            fast_nest = classify_nest_hud_fast(inspection["image"], inspection.get("regions") or [])
            if fast_nest:
                inspection.update({"scene": "nest_overview", "screen_state": "nest_hud",
                                   "screen_confidence": 0.95, "fast_nest_hud": fast_nest})
        except Exception as exc:
            log.debug("Fast Nest HUD recognition skipped: %s", str(exc)[:120])
        return self._note_capture_timing(
            instance_id, self._annotate_perception(instance_id, inspection),
            path="fast", started=_started)

    def _capture_inspection_raw(self, instance_id: str, adb_path: str, adb_serial: str,
                                png: bytes | None = None) -> dict:
        _started = self._now()
        if png is None:
            png = self.harvester._capture_png(adb_path, adb_serial)
        inspection = self.harvester.inspect_live_frame(instance_id, png)
        inspection["_instance_id"] = str(instance_id)
        self._active_devices[str(instance_id)] = (str(adb_path), adb_serial)
        try:
            from .vision_verifier import classify_screen_state
            with connect() as db:
                db.execute(
                    """INSERT INTO vision7_frame_telemetry(instance_id,captured_at,raw_ocr,screen_state)
                       VALUES(?,?,?,?)
                       ON CONFLICT(instance_id) DO UPDATE SET
                         captured_at=excluded.captured_at,
                         raw_ocr=excluded.raw_ocr,
                         screen_state=excluded.screen_state""",
                    (str(instance_id), datetime.now(timezone.utc).isoformat(),
                     str(inspection.get("text") or ""), str(classify_screen_state(inspection))),
                )
        except Exception as exc:
            log.debug("Vision 7 frame telemetry snapshot skipped for %s: %s", instance_id, str(exc)[:160])
        # The Nest HUD is a stable, non-modal surface. Promote it before the
        # expensive graph / Vision 3 / Vision 4 gate, keeping OCR at one pass.
        try:
            from .screen_inspector import classify_nest_hud_fast
            fast_nest = classify_nest_hud_fast(inspection.get("image"), inspection.get("regions") or [])
        except Exception:
            fast_nest = None
        if fast_nest:
            inspection.update({"screen_state": "nest_hud", "screen_confidence": 0.95,
                               "scene": "nest_overview", "fast_nest_hud": fast_nest})
            inspection["vision_intelligence"] = {
                "screen_state": "nest_hud", "screen_confidence": 0.95,
                "blocked": False, "ambiguous": False, "reason": fast_nest["reason"],
                "overlay": {"blocked": False},
                "recognition_breakdown": {"fast_nest_hud": fast_nest},
            }
            inspection["vision_intelligence_v4"] = {"scene": "nest_overview", "confidence": 0.95,
                                                    "reason": fast_nest["reason"]}
            try:
                from .farm_ledger import record_nest_ledger
                record_nest_ledger(instance_id, str(inspection.get("text") or ""))
            except Exception as exc:
                log.debug("Fast Nest HUD ledger update skipped: %s", str(exc)[:120])
            return self._note_capture_timing(
                instance_id, self._annotate_perception(instance_id, inspection),
                path="full", started=_started)
        analysis = inspection.get("vision_intelligence", {})
        try:
            from .ui_brain import brain
            # Brain classify and V4 classify are independent read-only
            # passes over the same regions; run them concurrently instead
            # of serially on every full capture. Analyze still waits for
            # Brain (it consumes brained=), V4 scene is joined below.
            from concurrent.futures import ThreadPoolExecutor as _Pool
            with _Pool(max_workers=2) as _pool:
                _brain_f = _pool.submit(
                    brain.classify, inspection["image"],
                    inspection.get("regions", []))
                _v4_f = _pool.submit(
                    self.vision_intelligence_v4.classify, instance_id,
                    inspection.get("image"), inspection.get("regions", []),
                    str(inspection.get("text") or ""))
                identified = _brain_f.result()
                analysis = self.vision_intelligence.analyze(
                    inspection.get("image"), inspection.get("regions", []),
                    str(inspection.get("text") or ""), graph=brain.graph(),
                    brained=identified,
                )
                _v4_scene_parallel = _v4_f.result()
            inspection["screen_identification"] = identified
            inspection["vision_intelligence"] = analysis
            # Fast high-confidence Nest HUD recognition overrides legacy Brain unknowns.
            try:
                from .screen_inspector import classify_nest_hud_fast
                fast_nest = classify_nest_hud_fast(inspection["image"], inspection.get("regions") or [])
                if fast_nest:
                    analysis.update({
                        "screen_state": "nest_hud", "screen_confidence": 0.95,
                        "blocked": False, "ambiguous": False, "reason": fast_nest["reason"],
                        "recognition_breakdown": {"fast_nest_hud": fast_nest},
                    })
                    overlay = analysis.setdefault("overlay", {})
                    overlay["blocked"] = False
                    overlay.pop("recognition_error", None)
                    inspection["screen_state"] = "nest_hud"
                    inspection["screen_confidence"] = 0.95
            except Exception as fast_exc:
                log.debug("Fast Nest HUD recognition skipped: %s", str(fast_exc)[:120])
            v4_scene = _v4_scene_parallel
            self.vision_intelligence_v4.annotate_landmark_scores(
                inspection.get("image"), inspection.get("regions", []),
                brain.graph(), str(v4_scene.get("scene") or "unknown"),
            )
            inspection["vision_intelligence_v4"] = v4_scene
            legacy_nest_verified = (
                str(analysis.get("screen_state") or "").casefold() == "nest_hud"
                and float(analysis.get("screen_confidence") or 0) >= 0.55
            )
            if (
                not legacy_nest_verified
                and v4_scene.get("scene") in {"modal_dialog", "reconnect_or_loading", "monetization_overlay"}
                and float(v4_scene.get("confidence") or 0) >= 0.68
            ):
                overlay = analysis.setdefault("overlay", {})
                overlay.update({
                    "v4_interruption": str(v4_scene.get("scene")),
                    "unexpected_popup": True,
                    "blocked": True,
                })
                analysis["blocked"] = True
                analysis["reason"] = "vision_v4_interruption:" + str(v4_scene.get("scene"))
        except Exception as exc:
            inspection["vision_intelligence"] = {
                "screen_state": "unknown", "screen_confidence": 0.0,
                "screen_candidates": [], "candidate_controls": [],
                "overlay": {"blocked": True, "recognition_error": type(exc).__name__},
                "ambiguous": True, "blocked": True,
                "reason": "vision_intelligence_unavailable",
                "recognition_breakdown": {"error": str(exc)[:300]},
            }
        if vision7_enabled():
            try:
                from .event_mapper import discover_safe_actions
                inspection["vision7_event_actions"] = discover_safe_actions(inspection.get("regions") or [])
            except Exception as exc:
                log.debug("Vision 7.0 event scan skipped for %s: %s", instance_id, str(exc)[:140])
        # Vision 7.0 Threat Guard evaluates every live frame before a routine can
        # continue. Peace Shields remain inventory-only and require manual use.
        try:
            if vision7_enabled() and str(instance_id) not in self._vision7_recall_active:
                from .threat_guard import handle_threat, _load_profiles
                from .vision_detectors import detect_incoming_attack_border, detect_red_dots
                threat_profile = (_load_profiles().get(str(instance_id)) or {})
                frame_image = inspection.get("image")
                edge_alert = detect_incoming_attack_border(frame_image).get("alert") if frame_image is not None else False
                top_left_alert = False
                if frame_image is not None:
                    top_left_alert = any(
                        float(dot.get("left", 0)) + float(dot.get("width", 0)) / 2 <= frame_image.width * 0.28
                        and float(dot.get("top", 0)) + float(dot.get("height", 0)) / 2 <= frame_image.height * 0.28
                        for dot in detect_red_dots(frame_image)
                    )
                frame_text = str(inspection.get("text") or "")
                alert_words = ("incoming scout", "scouted", "rally incoming", "rally against you", "under attack", "incoming attack", "attack warning")
                threat_result = handle_threat(
                    str(instance_id), frame_text, threat_profile,
                    edge_flash=bool(edge_alert),
                    alert_indicator=top_left_alert or any(word in frame_text.casefold() for word in alert_words),
                    pause_routines=lambda target: _pause_outbound_for_emergency(
                        target, "Vision Intelligence 7.0 Threat Guard confirmed an incoming threat."
                    ),
                    recall_marches=self._recall_exposed_gathering_marches,
                )
                inspection["vision7_threat"] = threat_result
                if threat_result.get("threat_confirmed"):
                    record_execution_log(
                        instance_id, "Vision Intelligence 7.0 Threat Guard", "CRITICAL",
                        "Incoming threat confirmed; non-critical outbound routines paused. "
                        "Peace Shield activation remains manual/inventory-only.",
                    )
                    raise RuntimeError("Vision Intelligence 7.0 Threat Guard: incoming threat confirmed; routines paused.")
        except RuntimeError:
            raise
        except Exception as exc:
            log.warning("Vision 7.0 Threat Guard frame check skipped: %s", str(exc)[:200])
        try:
            freeze_text = (str(inspection.get("text") or "") + " " +
                " ".join(str(item.get("label") or "") for item in inspection.get("regions", []))).casefold()
            freeze_scene = str((inspection.get("vision_intelligence_v4") or {}).get("scene") or
                analysis.get("screen_state") or "").casefold()
            static_menu_tokens = ("gift center", "login gift", "growth weekly pass",
                                  "ant growth supply", "character switcher")
            static_menu_exempt = (any(token in freeze_text for token in static_menu_tokens)
                or freeze_scene in {"gift_center", "login_gift", "growth_weekly_pass",
                                    "ant_growth_supply", "character_switcher"})
            temporal = self.vision_intelligence_v3.observe_frame(
                instance_id, inspection.get("image"), inspection.get("regions", []),
                str(inspection.get("text") or ""),
                screen_state=str(analysis.get("screen_state") or "unknown"),
                confidence=float(analysis.get("screen_confidence") or 0),
                active=not static_menu_exempt,
            )
            if static_menu_exempt:
                temporal["freeze_exempt"] = True
                temporal["freeze_exempt_reason"] = "recognized_static_menu"
            inspection["vision_intelligence_v3"] = temporal
            if temporal.get("freeze_detected") and not static_menu_exempt:
                message = (
                    "Vision Intelligence 3.0 freeze/deadlock: three-frame pixel delta stayed "
                    f"below threshold for {self.vision_intelligence_v3.freeze_timeout_seconds:.1f}s."
                )
                record_execution_log(instance_id, "Vision Intelligence 3.0", "ERROR", message)
                raise RuntimeError(message)
            tactical = temporal.get("tactical") or {}
            if tactical.get("newly_detected") and str(instance_id) not in self._vision7_recall_active:
                reason = str(tactical.get("reason") or "incoming attack visual detected")
                details = {
                    "priority": tactical.get("priority"), "border": tactical.get("border"),
                    "screen_state": analysis.get("screen_state"),
                    "screen_confidence": analysis.get("screen_confidence"),
                }
                threat_scope_id = str(
                    (self._resource_guardian_context.get(instance_id) or {}).get("scope_id")
                    or f"instance:{instance_id}"
                )
                self.resource_guardian.record_threat_alert(
                    instance_id, reason, details, scope_id=threat_scope_id,
                )
                # Peace Shields are inventory-only in Vision 7.0; never activate one automatically.
                shield_result = {
                    "attempted": False, "verified": False,
                    "skipped": "inventory_only_manual_activation_required",
                }
                details["inventory_shield"] = {
                    "attempted": bool(shield_result.get("attempted")),
                    "verified": bool(shield_result.get("verified")),
                    "reason": shield_result.get("reason") or shield_result.get("skipped"),
                    "item": shield_result.get("shield_item_used"),
                }
                _pause_outbound_for_emergency(
                    instance_id, f"Vision Intelligence 3.0 Tactical Radar: {reason}.",
                )
                record_execution_log(
                    instance_id, "Vision Intelligence 3.0 Tactical Radar", "WARN",
                    f"High-priority incoming threat detected; inventory-only shield response "
                    f"{'verified' if shield_result.get('verified') else 'not verified/skipped'}; "
                    f"outbound work paused. Details={json.dumps(details, ensure_ascii=False, default=str)[:500]}",
                )
                raise RuntimeError(
                    "Vision Intelligence 3.0 Tactical Radar: incoming attack detected; "
                    "outbound actions were paused for safety."
                )
        except RuntimeError:
            raise
        except Exception as exc:
            log.debug("Vision Intelligence 3.0 frame observation skipped for %s: %s", instance_id, exc)
        # Seed missing graph anchors once from high-confidence OCR on a known screen.
        # This stores descriptive geometry only; it does not authorize any tap.
        # Throttled per (instance, scene, resolution): seeding/healing is
        # descriptive maintenance, not a tap gate, so re-running it on
        # every poll of the same scene only burned capture-path time
        # (graph writes, Guardian evals, multiscale heal checks).
        def _spatial_due(purpose: str) -> bool:
            if analysis.get("blocked"):
                return False
            try:
                _img = inspection.get("image")
                _key = (purpose, str(instance_id),
                        str(analysis.get("screen_state") or ""),
                        int(getattr(_img, "width", 0) or 0),
                        int(getattr(_img, "height", 0) or 0))
                _last_map = getattr(self, "_spatial_maintenance_last", None)
                if _last_map is None:
                    _last_map = self._spatial_maintenance_last = {}
                _now = self._now()
                if _now - _last_map.get(_key, -1e9) >= 20.0:
                    _last_map[_key] = _now
                    return True
                return False
            except Exception:
                return True
        if (float(analysis.get("screen_confidence") or 0) >= 0.76
                and _spatial_due("seed")):
            try:
                from .ui_brain import brain
                learned = self.vision_intelligence_v3.learn_known_screen_anchors(
                    str(analysis.get("screen_state") or ""), inspection.get("image"),
                    inspection.get("regions", []), brain=brain,
                )
                if learned.get("learned"):
                    record_execution_log(
                        instance_id, "Vision Intelligence 3.0", "INFO",
                        f"Spatial memory seeded {learned['learned']} known anchors on "
                        f"{analysis.get('screen_state')}: {', '.join(learned['labels'][:12])}.",
                    )
            except Exception as exc:
                log.debug("Vision Intelligence 3.0 anchor bootstrap skipped for %s: %s", instance_id, exc)
        # Try to heal only landmarks belonging to the currently recognized UI node.
        # Guardian evaluates the calibration action first; no coordinate is changed on DENY.
        if _spatial_due("heal"):
            try:
                from .ui_brain import brain
                _graph = brain.graph()
                nodes = _graph.get("nodes", {})
                active_node = nodes.get(str(analysis.get("screen_state") or ""), {})
                landmarks = active_node.get("spatial_landmarks", []) if isinstance(active_node, dict) else []
                context = self._resource_guardian_context.get(instance_id, {})
                # Pre-filter: heal_landmark can only succeed when an OCR
                # region label matches the landmark (text_score >= 0.84).
                # Evaluating Guardian + multiscale template checks for
                # every stored landmark (up to 500) on every capture was
                # pure waste; Guardian still gates every actual heal.
                _region_labels = [
                    str(item.get("label") or "").casefold()
                    for item in inspection.get("regions", [])
                    if isinstance(item, dict) and str(item.get("label") or "").strip()
                ]
                _heal_attempts = 0
                for landmark in landmarks:
                    if _heal_attempts >= 3:
                        break
                    if not isinstance(landmark, dict) or not str(landmark.get("label") or "").strip():
                        continue
                    label = str(landmark["label"])
                    _fold = label.casefold()
                    if not any(_fold == seen or _fold in seen or seen in _fold
                               for seen in _region_labels):
                        continue
                    _heal_attempts += 1
                    guardian = self.resource_guardian.evaluate_action(
                        instance_id=instance_id,
                        scope_id=str(context.get("scope_id") or f"instance:{instance_id}"),
                        routine_key="vision_layout_calibration",
                        routine_label="Vision 3.0 Layout Calibration",
                        action_label=f"Calibrate UI landmark {label}",
                        screen_text=str(inspection.get("text") or ""),
                        inspection=inspection,
                        rules=context.get("rules") or safe_execution_rules({}),
                        options=context.get("options") or {},
                    )
                    if not guardian.get("allowed"):
                        continue
                    try:
                        healed = self.vision_intelligence_v3.heal_landmark(
                            str(analysis.get("screen_state")), label, inspection.get("image"),
                            inspection.get("regions", []), guardian_approved=True, brain=brain,
                            graph=_graph,
                        )
                    except TypeError:
                        healed = self.vision_intelligence_v3.heal_landmark(
                            str(analysis.get("screen_state")), label, inspection.get("image"),
                            inspection.get("regions", []), guardian_approved=True, brain=brain,
                        )
                    if healed.get("healed"):
                        record_execution_log(
                            instance_id, "Vision Intelligence 3.0", "INFO",
                            f"Vision 3.0 Self-Healed Layout Shift: {label} "
                            f"({healed['old']['x_pct']:.4f},{healed['old']['y_pct']:.4f}) → "
                            f"({healed['new']['x_pct']:.4f},{healed['new']['y_pct']:.4f}); "
                            f"confidence={healed['confidence']:.3f}.",
                        )
                        break
            except Exception as exc:
                log.debug("Vision Intelligence 3.0 layout healing skipped for %s: %s", instance_id, exc)
        if analysis.get("blocked"):
            skipped = {"label": "(screen-state gate)", "left": None, "top": None, "width": None, "height": None}
            reason = str(analysis.get("reason") or "screen_state_not_confident")
            self.vision_intelligence.audit_decision(
                str(instance_id), analysis, skipped, "DENY", reason,
                {"tap_skipped": True, "reason": reason},
            )
            record_execution_log(
                str(instance_id), "Vision Intelligence", "WARN",
                f"Screen action gate paused: state={analysis.get('screen_state')} "
                f"confidence={analysis.get('screen_confidence')}; reason={reason}; "
                f"breakdown={json.dumps(analysis.get('recognition_breakdown', {}), ensure_ascii=False)}",
            )
        if inspection.get("vision_intelligence", {}).get("overlay", {}).get("blocked"):
            # Traceback preflight owns overlay recovery; never auto-dismiss through it here.
            return self._note_capture_timing(
                instance_id, self._annotate_perception(instance_id, inspection),
                path="full", started=_started)
        labels = [str(item.get("label") or "") for item in inspection.get("regions", [])]
        if is_svip_privilege_card_visible(" ".join([str(inspection.get("text") or ""), *labels])):
            analysis = inspection.setdefault("vision_intelligence", {})
            overlay = analysis.setdefault("overlay", {})
            overlay.update({"unexpected_popup": True, "blocked": True})
            analysis.update({"blocked": True, "reason": "svip_privilege_card_overlay"})
            self._dismiss_svip_privilege_card(instance_id, adb_path, adb_serial, inspection)
            return self._note_capture_timing(
                instance_id, self._annotate_perception(instance_id, inspection),
                path="full", started=_started)
        # The same Tesseract pass powers the farm scorecard; never recapture
        # or block a safe routine if ledger parsing/storage has a transient error.
        try:
            from .farm_ledger import record_nest_ledger
            record_nest_ledger(instance_id, str(inspection.get("text") or ""))
        except Exception as exc:
            log.debug("Farm ledger OCR update skipped for %s: %s", instance_id, exc)
        try:
            from .universal_game_signals import detect_notification_badges, detect_action_buttons, detect_corner_navigation
            frame_image = inspection.get("image")
            if frame_image is not None:
                # Exact-pixel cache: polling a static screen re-ran two
                # full-frame HSV scans, a Hough transform and an OCR
                # pass per button crop on every capture.  Identical
                # pixels => identical signals; any pixel change misses.
                import copy as _copy
                import hashlib as _hashlib
                _digest = _hashlib.blake2b(
                    f"{frame_image.width}x{frame_image.height}:{frame_image.mode}:".encode()
                    + frame_image.tobytes(), digest_size=16).digest()
                _cache = getattr(self, "_universal_signal_cache", None)
                if _cache is None:
                    _cache = self._universal_signal_cache = {}
                _hit = _cache.get(str(instance_id))
                if _hit is not None and _hit[0] == _digest:
                    inspection.update(_copy.deepcopy(_hit[1]))
                else:
                    def _button_ocr(crop):
                        from .ui_brain import _ocr_scan
                        _regions, text, _status = _ocr_scan(crop)
                        return text
                    # Badges/navigation are independent read-only scans;
                    # button OCR stays serial (shared OCR singleton).
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=2) as _pool:
                        _badges_f = _pool.submit(detect_notification_badges, frame_image)
                        _nav_f = _pool.submit(detect_corner_navigation, frame_image)
                        _buttons = detect_action_buttons(frame_image, ocr=_button_ocr)
                        def _safe(future, fallback):
                            try:
                                return future.result()
                            except Exception:
                                return fallback
                        _signals = {
                            "universal_badges": _safe(_badges_f, []),
                            "universal_action_buttons": _buttons,
                            "universal_navigation": _safe(
                                _nav_f, {"close": [], "back": []}),
                        }
                    inspection.update(_signals)
                    _cache[str(instance_id)] = (_digest, _copy.deepcopy(_signals))
        except Exception as exc:
            log.debug("Universal signal scan skipped for %s: %s", instance_id, str(exc)[:160])
        return self._note_capture_timing(
            instance_id, self._annotate_perception(instance_id, inspection),
            path="full", started=_started)

    # -- Global popup interrupter -------------------------------------
    # Every capture (full and fast/flyer) passes through the interrupter
    # unless opted out or already inside it (recursion guard).  Parked
    # popups are annotated on the inspection; explicit interception
    # raises PopupBlockedError, which classify_failure treats as
    # transient (retry with backoff, never 24h suppression).

    def _popup_enabled(self, instance_id: str) -> bool:
        context = self._resource_guardian_context.get(instance_id) or {}
        rules = context.get("rules") or {}
        # Master flag: auto_dismiss_popups_and_reconnect (UI setting,
        # default True).  An explicit saved False is respected.
        return rules.get("auto_dismiss_popups_and_reconnect", True) is not False

    def _popup_budget(self, instance_id: str):
        from .popup_interrupter import PopupBudget
        budget = self._popup_budgets.get(str(instance_id))
        if budget is None:
            budget = PopupBudget()
            self._popup_budgets[str(instance_id)] = budget
        return budget

    def _reset_popup_budget(self, instance_id: str) -> None:
        self._popup_budgets.pop(str(instance_id), None)

    def _remember_inspection(self, instance_id: str, inspection: dict) -> dict:
        """Keep the newest frame per slot for automatic failure labeling."""
        try:
            if isinstance(inspection, dict):
                if not hasattr(self, "_last_inspections"):
                    self._last_inspections = {}
                self._last_inspections[str(instance_id)] = inspection
        except Exception:
            pass
        return inspection

    def _capture_inspection(
        self, instance_id: str, adb_path: str, adb_serial: str,
        *, popup_intercept: bool = True,
    ) -> dict:
        self._check_deadline(instance_id, "capture")
        startup = getattr(self, "_startup_frames", {}).pop(str(instance_id), None)
        if startup is not None and self._clock() - startup[0] <= 4.0:
            # Frame was popup-intercepted and nest-verified at routine
            # start; no tap has happened since (taps clear it).
            return self._remember_inspection(instance_id, startup[1])
        inspection = self._capture_inspection_raw(instance_id, adb_path, adb_serial)
        if not popup_intercept or str(instance_id) in self._popup_capture_guard:
            return self._remember_inspection(instance_id, inspection)
        return self._remember_inspection(instance_id, self._apply_popup_interrupter(
            instance_id, adb_path, adb_serial, inspection,
            capture_raw=self._capture_inspection_raw,
        ))

    def _capture_fast_inspection(
        self, instance_id: str, adb_path: str, adb_serial: str,
        *, popup_intercept: bool = True,
    ) -> dict:
        self._check_deadline(instance_id, "capture")
        inspection = self._capture_fast_inspection_raw(instance_id, adb_path, adb_serial)
        if not popup_intercept or str(instance_id) in self._popup_capture_guard:
            return self._remember_inspection(instance_id, inspection)
        return self._remember_inspection(instance_id, self._apply_popup_interrupter(
            instance_id, adb_path, adb_serial, inspection,
            capture_raw=self._capture_fast_inspection_raw,
        ))

    # -- Wait-for-condition -------------------------------------------
    # Polling uses the popup-interrupter capture hook, so a popup that
    # appears mid-wait is dismissed or parked transient by that layer.
    # Full inspection is the default because post-tap predicates need
    # the v4 scene / v3 temporal state the fast path does not compute;
    # the first poll is immediate, so the capture itself (not a fixed
    # sleep) is the transition time on the success path.  Callers whose
    # predicate only needs OCR text/fingerprint should pass fast=True.

    def _cheap_poll_capture(self, instance_id, adb_path, adb_serial,
                            *, fast, state):
        """Wait poll: cheap cropped fingerprint first, OCR only on change.

        First poll is a normal full/fast inspection. Later polls take
        one ADB frame and hash cropped bands; unchanged returns the
        last inspection (predicate result is already known, no OCR
        spent), changed builds the inspection from that same PNG
        (no duplicate ADB capture). Falls back to normal captures
        when the harvester cannot capture or tests patch the seams.
        """
        normal = (self._capture_fast_inspection if fast
                  else self._capture_inspection)
        if state.get("last") is None or not hasattr(getattr(self, "harvester", None), "_capture_png") \
                or "_capture_inspection" in self.__dict__ \
                or "_capture_fast_inspection" in self.__dict__:
            inspection = normal(instance_id, adb_path, adb_serial)
            state["last"] = inspection
            return inspection
        started = self._now()
        png = self.harvester._capture_png(adb_path, adb_serial)
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(png)) as opened:
            opened.load()
            image = opened.convert("RGB")
        from .character_switcher import cropped_fingerprint
        cheap_fp = cropped_fingerprint(image)
        recorder = self._timing_recorder(instance_id)
        if recorder is not None:
            recorder.captures["cheap_poll"] += 1
            self._record_timing_step(instance_id, "capture:cheap_poll", self._now(), "capture")
            recorder.record("capture:cheap_poll", started, "capture")
        last = state["last"]
        if cheap_fp and cheap_fp == last.get("cheap_fingerprint"):
            return last
        raw = (self._capture_fast_inspection_raw if fast
               else self._capture_inspection_raw)
        inspection = raw(instance_id, adb_path, adb_serial, png=png)
        inspection["cheap_fingerprint"] = cheap_fp
        if str(instance_id) not in self._popup_capture_guard:
            inspection = self._apply_popup_interrupter(
                instance_id, adb_path, adb_serial, inspection,
                capture_raw=self._capture_inspection_raw)
        inspection = self._remember_inspection(instance_id, inspection)
        state["last"] = inspection
        return inspection

    def _capture_when_stable(self, instance_id, adb_path, adb_serial,
                             before, cap_seconds, *, fast=False):
        """Post-action capture with no fixed sleep floor.

        Cheap cropped-fingerprint polls start immediately; full OCR
        runs once, on the first stable frame (fingerprint repeats) or
        at the cap, from that same PNG. Replaces sleep(settle)+capture
        floors in arena/train/daily-login paths: evidence ready means
        the scene stopped moving, not that a timer expired.
        """
        if not hasattr(getattr(self, "harvester", None), "_capture_png") \
                or "_capture_inspection" in self.__dict__:
            return (self._capture_fast_inspection if fast
                    else self._capture_inspection)(
                        instance_id, adb_path, adb_serial)
        from io import BytesIO
        from PIL import Image
        from .character_switcher import cropped_fingerprint
        waited = 0.0
        last_fp = None
        png = None
        while True:
            png = self.harvester._capture_png(adb_path, adb_serial)
            with Image.open(BytesIO(png)) as opened:
                opened.load()
                image = opened.convert("RGB")
            fp = cropped_fingerprint(image)
            recorder = self._timing_recorder(instance_id)
            if recorder is not None:
                recorder.captures["cheap_poll"] += 1
                self._record_timing_step(instance_id, "capture:cheap_poll", self._now(), "capture")
            if fp and fp == last_fp:
                break
            last_fp = fp
            if waited >= cap_seconds:
                break
            step = min(0.1, cap_seconds - waited)
            self._sleep(step)
            waited += step
        raw = (self._capture_fast_inspection_raw if fast
               else self._capture_inspection_raw)
        inspection = raw(instance_id, adb_path, adb_serial, png=png)
        inspection["cheap_fingerprint"] = last_fp
        if str(instance_id) not in self._popup_capture_guard:
            inspection = self._apply_popup_interrupter(
                instance_id, adb_path, adb_serial, inspection,
                capture_raw=self._capture_inspection_raw)
        return self._remember_inspection(instance_id, inspection)

    def _capture_after_change(self, instance_id, adb_path, adb_serial,
                              before, cap_seconds, *, fast=False):
        """Wait for a frame change on cheap polls; OCR once on change.

        Sleep only while the cropped fingerprint is unchanged (0.1s
        steps); at the cap, OCR the last frame so callers keep their
        unchanged-frame failure semantics with fresh evidence.
        """
        if not hasattr(getattr(self, "harvester", None), "_capture_png") \
                or "_capture_inspection" in self.__dict__:
            return (self._capture_fast_inspection if fast
                    else self._capture_inspection)(
                        instance_id, adb_path, adb_serial)
        from io import BytesIO
        from PIL import Image
        from .character_switcher import cropped_fingerprint
        before_fp = (before or {}).get("cheap_fingerprint")
        if not before_fp and (before or {}).get("image") is not None:
            before_fp = cropped_fingerprint(before["image"])
        waited = 0.0
        png = None
        fp = None
        while True:
            png = self.harvester._capture_png(adb_path, adb_serial)
            with Image.open(BytesIO(png)) as opened:
                opened.load()
                fp = cropped_fingerprint(opened.convert("RGB"))
            recorder = self._timing_recorder(instance_id)
            if recorder is not None:
                recorder.captures["cheap_poll"] += 1
                self._record_timing_step(instance_id, "capture:cheap_poll", self._now(), "capture")
            if fp and before_fp and fp != before_fp:
                break
            if waited >= cap_seconds:
                break
            step = min(0.1, cap_seconds - waited)
            self._sleep(step)
            waited += step
        raw = (self._capture_fast_inspection_raw if fast
               else self._capture_inspection_raw)
        inspection = raw(instance_id, adb_path, adb_serial, png=png)
        inspection["cheap_fingerprint"] = fp
        if str(instance_id) not in self._popup_capture_guard:
            inspection = self._apply_popup_interrupter(
                instance_id, adb_path, adb_serial, inspection,
                capture_raw=self._capture_inspection_raw)
        return self._remember_inspection(instance_id, inspection)

    def _wait_destination(self, instance_id, adb_path, adb_serial,
                            current, predicate, *, timeout=4.0,
                            description="destination", stop_event=None, fresh_first=False):
        """Cheap poll destination proof; return last frame on timeout.

        Alliance live 2027-01-02: destination unverified after one
        fresh frame and a 2 poll wait, donation not attempted. A
        loading destination now gets bounded cheap polls with full
        OCR only on changed frames. Timeout returns the freshest
        frame so callers fail closed with named evidence and zero
        spend taps on an unproven destination.
        """
        try:
            if not fresh_first and current is not None and predicate(current):
                return current
        except Exception:
            pass
        from .wait_for_condition import WaitTimeoutError
        last = {"frame": current}
        def _pred(frame):
            last["frame"] = frame
            return bool(predicate(frame))
        try:
            result = self._wait_for_condition(
                instance_id, adb_path, adb_serial, _pred,
                timeout=timeout, stop_event=stop_event,
                description=description)
            return getattr(result, "inspection", result)
        except WaitTimeoutError:
            return last["frame"] if last["frame"] is not None else current

    def _wait_for_condition(
        self, instance_id: str, adb_path: str, adb_serial: str,
        predicate, *, timeout: float = 8.0, stop_event=None,
        fast: bool = False, description: str = "condition",
        record_timeout: bool = True,
    ):
        from .wait_for_condition import WaitTimeoutError, wait_for_condition
        _poll_state: dict = {}
        capture = lambda: self._cheap_poll_capture(
            instance_id, adb_path, adb_serial, fast=fast, state=_poll_state)
        _wait_started = self._now()
        try:
            result = wait_for_condition(
                capture, predicate, timeout=timeout, stop_event=stop_event,
                deadline=self._active_deadline(instance_id),
                clock=getattr(self, "_clock", time.monotonic), sleep=getattr(self, "_sleep", time.sleep), description=description,
            )
            self._record_timing_step(
                instance_id, f"wait:{description}", _wait_started, "wait")
            return result
        except WaitTimeoutError as exc:
            if not record_timeout:
                raise
            self._record_telemetry_event(
                instance_id, "wait_timeout", step_name=description,
                scene_after=exc.last_scene or None,
                duration_ms=int(float(timeout) * 1000),
                detail={"polls": exc.polls, "timeout_seconds": float(timeout),
                        "failure_code": "wait_timeout"},
            )
            raise

    def _wait_post_tap(
        self, instance_id: str, adb_path: str, adb_serial: str, *,
        before: dict, expected_scene: str, source_scene: str,
        require_transition: bool, timeout: float, stop_event=None,
        region_label: str = "",
    ) -> dict:
        """Wait until the post-tap frame settles; return that inspection.

        Settled means: not mid-transition, and (expected scene matched,
        or an interruption scene the caller must intercept, or -- for
        same-scene actions -- the frame changed when a transition is
        required).  On timeout the freshest frame is returned instead
        of raising, so the caller's existing unexpected-scene / guarded
        retry logic decides on current evidence, never a stale frame.
        """
        from .wait_for_condition import WaitTimeoutError

        # A predicted destination different from the source earns the
        # full deadline.  Same-scene actions only wait for a frame
        # change, capped shorter so a dead tap reaches the guarded
        # retry promptly instead of burning the whole deadline.
        destination_wait = expected_scene not in {
            "same_scene", "unknown", source_scene,
        }
        effective_timeout = timeout if destination_wait else min(timeout, 2.5)

        def settled(after: dict) -> bool:
            after_v4 = after.get("vision_intelligence_v4") or {}
            transition = self.vision_intelligence_v4.verify_transition(
                expected_scene, _inspection_scene(after), source_scene,
                float(after_v4.get("confidence") or 0),
            )
            if transition.get("interruption"):
                return True
            temporal = after.get("vision_intelligence_v3") or {}
            if temporal.get("temporal_state") == "Transitioning":
                # Animation check reduction: a high-confidence matched
                # destination is settled evidence even if pixels are
                # still moving (badges/particles animate forever on
                # some screens and previously burned the full wait).
                # Blocked/ambiguous frames never take this path.
                analysis = after.get("vision_intelligence") or {}
                if not (destination_wait and transition.get("matched")
                        and float(after_v4.get("confidence") or 0) >= 0.85
                        and not analysis.get("blocked")
                        and not analysis.get("ambiguous")):
                    return False
            changed = after.get("fingerprint") != before.get("fingerprint")
            if destination_wait:
                return bool(transition.get("matched"))
            if require_transition:
                return changed
            return True

        # Fast-first settle (Antonio 2026-12-24 speed): poll the fast
        # OCR path first; a settled fast frame must carry the same proof
        # the full path demands -- expected destination scene matched by
        # OCR scene evidence, or (same-scene) a changed fingerprint --
        # with no popup/spend/blocked markers. Anything ambiguous
        # escalates to full-capture polls for the remaining deadline, so
        # destination proof and fail-closed behavior are unchanged; only
        # the Brain/V3/V4/universal stack is skipped on proven frames.
        def settled_fast(after: dict) -> bool:
            if (after.get("popup_interrupter") or {}).get("parked"):
                return False
            # Blocked/ambiguous frames never take the fast shortcut, and
            # a known low scene confidence is not destination proof --
            # same guards the full settled() path demands.
            analysis = after.get("vision_intelligence") or {}
            if analysis.get("blocked") or analysis.get("ambiguous"):
                return False
            after_v4 = after.get("vision_intelligence_v4") or {}
            known_confidence = after_v4.get("confidence")
            # Interruption scenes settle immediately so the caller can
            # intercept, instead of burning the fast window polling --
            # checked before the confidence gate.
            known_scene = _inspection_scene(after)
            if known_scene not in {"unknown", ""}:
                interruption = self.vision_intelligence_v4.verify_transition(
                    expected_scene, known_scene, source_scene,
                    float(known_confidence or 0.9))
                if interruption.get("interruption"):
                    return True
            if destination_wait and known_confidence is not None:
                try:
                    if float(known_confidence) < 0.85:
                        return False
                except (TypeError, ValueError):
                    return False
            text = str(after.get("text") or "").casefold()
            if any(marker in text for marker in (
                    "top-up", "top up", "purchase", "buy now", "$")):
                return False
            changed = after.get("fingerprint") != before.get("fingerprint")
            if not destination_wait and not require_transition:
                return True
            if not changed and not destination_wait:
                return False
            if destination_wait:
                scene = _inspection_scene(after)
                if scene in {"unknown", ""}:
                    try:
                        from .scene_arbiter import arbitrate_scene
                        verdict = arbitrate_scene(after)
                        if verdict.get("scene") not in {None, "unknown"} \
                                and float(verdict.get("confidence") or 0) >= 0.7:
                            scene = str(verdict["scene"])
                            after["scene_arbiter"] = verdict
                    except Exception:
                        pass
                transition = self.vision_intelligence_v4.verify_transition(
                    expected_scene, scene, source_scene, 0.9)
                if not transition.get("matched"):
                    return False
                # Assign (not setdefault): an unknown-scene fast frame
                # must carry the proven scene downstream.
                after["vision_intelligence"] = {
                    **(after.get("vision_intelligence") or {}),
                    "screen_state": scene, "screen_confidence": 0.9,
                    "blocked": False, "ambiguous": False,
                    "overlay": {"blocked": False},
                    "reason": "fast_post_tap_destination_proof"}
                after["vision_intelligence_v4"] = {
                    **(after.get("vision_intelligence_v4") or {}),
                    "scene": scene, "confidence": 0.9,
                    "reason": "fast_post_tap_destination_proof"}
                after.setdefault("vision_intelligence_v3", {
                    "temporal_state": "Settled"})
                return True
            if require_transition:
                after.setdefault("vision_intelligence", {
                    "screen_state": _inspection_scene(after),
                    "screen_confidence": 0.9, "blocked": False,
                    "ambiguous": False, "overlay": {"blocked": False},
                    "reason": "fast_post_tap_change_proof"})
                after.setdefault("vision_intelligence_v4", {
                    "scene": _inspection_scene(after), "confidence": 0.9,
                    "reason": "fast_post_tap_change_proof"})
                after.setdefault("vision_intelligence_v3", {
                    "temporal_state": "Settled"})
                return True
            return True

        _wait_started = self._now()
        try:
            result = self._wait_for_condition(
                instance_id, adb_path, adb_serial, settled_fast,
                timeout=min(effective_timeout, 1.6), stop_event=stop_event,
                fast=True, record_timeout=False,
                description=f"post-tap fast settle after {region_label or 'tap'} "
                            f"(expected {expected_scene})",
            )
            result.inspection["post_tap_wait"] = {
                "path": "fast", "polls": result.polls,
                "elapsed_ms": int(result.elapsed_seconds * 1000)}
            return result.inspection
        except WaitTimeoutError as fast_exc:
            # Escalate to full proof below; nothing was tapped. If the
            # fast window consumed the whole deadline, evaluate the
            # full predicate once on the freshest frame instead of
            # waiting past the requested timeout.
            _remaining = effective_timeout - (self._now() - _wait_started)
            if _remaining <= 0:
                last = fast_exc.last_inspection
                if last is not None and settled(last):
                    last["post_tap_wait"] = {
                        "path": "full", "polls": fast_exc.polls,
                        "elapsed_ms": int(
                            (self._now() - _wait_started) * 1000)}
                    return last
                if last is not None:
                    last["post_tap_wait"] = {
                        "path": "timeout", "polls": fast_exc.polls,
                        "elapsed_ms": int(
                            (self._now() - _wait_started) * 1000)}
                    return last
                raise
        except Exception as fast_error:
            # Fast capture unavailable/failed: escalate to full proof.
            # If full capture fails the same way, that error surfaces.
            log.info(
                "Fast post-tap settle unavailable after %s (%s); "
                "escalating to full capture.",
                region_label or "tap", fast_error,
            )
        _remaining = effective_timeout - (self._now() - _wait_started)
        try:
            result = self._wait_for_condition(
                instance_id, adb_path, adb_serial, settled,
                timeout=_remaining, stop_event=stop_event,
                description=f"post-tap scene after {region_label or 'tap'} "
                            f"(expected {expected_scene})",
            )
            result.inspection["post_tap_wait"] = {
                "path": "full", "polls": result.polls,
                "elapsed_ms": int((self._now() - _wait_started) * 1000)}
            return result.inspection
        except WaitTimeoutError as exc:
            log.info(
                "Post-tap wait timed out after %s (expected %s, last %s); "
                "proceeding to verification on the freshest frame.",
                region_label or "tap", expected_scene, exc.last_scene or "?",
            )
            if exc.last_inspection is None:
                raise
            return exc.last_inspection

    def _apply_popup_interrupter(
        self, instance_id: str, adb_path: str, adb_serial: str,
        inspection: dict, *, routine_label: str = "",
        expected_scene: str | None = None, taps: list[dict] | None = None,
        raise_on_park: bool = False, capture_raw=None,
    ) -> dict:
        from .popup_interrupter import (
            BACK_KEY, DISMISS, NONE, PARK, WAIT, PopupBlockedError,
            classify_popup, decide_popup, inspection_fingerprint,
            popup_event_message,
        )
        instance_id = str(instance_id)
        if instance_id in self._popup_capture_guard:
            return inspection
        if classify_popup(inspection) == NONE:
            return inspection
        context = self._resource_guardian_context.get(instance_id) or {}
        routine_key = str(context.get("routine_key") or "")
        if not self._popup_enabled(instance_id) and \
                classify_popup(inspection) != "offer_monetization":
            # Offer popups always get safe dismissal (visual top-right X
            # only, never a purchase control): parking them when saved
            # rules had auto-dismiss off blocked every routine
            # (2026-12-25). Everything else parks when disabled.
            inspection["popup_interrupter"] = {
                "parked": True, "disabled": True,
                "popup_class": classify_popup(inspection),
                "reason": "auto_dismiss_popups_and_reconnect is disabled",
            }
            self._record_popup_telemetry(
                instance_id, popup_class=classify_popup(inspection),
                action="park", success=False,
                scene_before=_inspection_scene(inspection),
                scene_after=_inspection_scene(inspection),
                reason="auto-dismiss is disabled in execution rules",
                dedupe_key=f"disabled:{classify_popup(inspection)}:{inspection_fingerprint(inspection)}",
            )
            if raise_on_park:
                raise PopupBlockedError(
                    classify_popup(inspection),
                    "auto-dismiss is disabled in execution rules",
                )
            return inspection
        capture_raw = capture_raw or self._capture_inspection_raw
        budget = self._popup_budget(instance_id)
        events: list[dict] = list(inspection.get("popup_events") or [])
        self._popup_capture_guard.add(instance_id)
        try:
            current = inspection
            while True:
                popup_class = classify_popup(current)
                if popup_class == NONE:
                    if events:
                        current["popup_events"] = events
                        current["_popup_intercepted"] = True
                    return current
                decision = decide_popup(current, budget=budget)
                scene_before = _inspection_scene(current)
                if not raise_on_park and decision.popup_class in {
                    "confirm_action", "unknown_modal", "system",
                }:
                    # Capture-hook conservatism: a routine may have opened
                    # this dialog intentionally.  Annotate and park here;
                    # only explicit interception may Cancel/Back it.
                    current["popup_interrupter"] = {
                        "parked": True, "popup_class": decision.popup_class,
                        "reason": "parked at capture hook; explicit interception required",
                        "failure_class": "transient",
                    }
                    current["popup_events"] = events
                    self._record_popup_telemetry(
                        instance_id, popup_class=decision.popup_class,
                        action="park", success=False,
                        scene_before=scene_before, scene_after=scene_before,
                        reason="parked at capture hook; explicit interception required",
                        dedupe_key=f"capture-park:{decision.popup_class}:{inspection_fingerprint(current)}",
                    )
                    return current
                if decision.action == WAIT:
                    # Reconnect/loading: wait and recapture within a
                    # bounded deadline; tap only an exact reconnect
                    # control if one appears (decide handles that).
                    waited = 0.0
                    wait_deadline = 10.0 if raise_on_park else 2.0
                    while decision.action == WAIT and waited < wait_deadline:
                        # Poll for the reconnect to clear instead of
                        # sleeping a fixed 2s past its actual end.
                        step = min(0.5, wait_deadline - waited)
                        self._sleep_for(instance_id, step)
                        waited += step
                        current = capture_raw(instance_id, adb_path, adb_serial)
                        if classify_popup(current) == NONE:
                            break
                        decision = decide_popup(current, budget=budget)
                    if classify_popup(current) == NONE:
                        events.append({"popup_class": popup_class,
                                       "action": "wait", "success": True})
                        record_execution_log(
                            instance_id, "Popup Interrupter", "SUCCESS",
                            popup_event_message(
                                popup_class=popup_class, action="wait",
                                success=True, routine_key=routine_key,
                                scene_before=scene_before,
                                scene_after=_inspection_scene(current)))
                        self._record_popup_telemetry(
                            instance_id, popup_class=popup_class,
                            action="wait", success=True,
                            scene_before=scene_before,
                            scene_after=_inspection_scene(current),
                        )
                        continue
                    if decision.action == WAIT:
                        decision.action = PARK
                        decision.reason = "reconnect did not clear within deadline"
                if decision.action == PARK:
                    current["popup_interrupter"] = {
                        "parked": True, "popup_class": decision.popup_class,
                        "reason": decision.reason, "failure_class": "transient",
                    }
                    current["popup_events"] = events
                    record_execution_log(
                        instance_id, "Popup Interrupter", "WARN",
                        popup_event_message(
                            popup_class=decision.popup_class, action="park",
                            control_label=decision.control_label,
                            success=False, routine_key=routine_key,
                            scene_before=scene_before,
                            scene_after=scene_before)
                        + f" reason={decision.reason}")
                    self._record_popup_telemetry(
                        instance_id, popup_class=decision.popup_class,
                        action="park", success=False,
                        control_label=decision.control_label,
                        scene_before=scene_before, scene_after=scene_before,
                        reason=decision.reason,
                    )
                    if raise_on_park:
                        raise PopupBlockedError(decision.popup_class,
                                                decision.reason)
                    return current
                # DISMISS or BACK_KEY: Guardian-gate every action.
                label = ("Android Back" if decision.action == BACK_KEY
                         else str(decision.control_label or "Close"))
                guardian = self.resource_guardian.evaluate_action(
                    instance_id=instance_id,
                    scope_id=str(context.get("scope_id") or f"instance:{instance_id}"),
                    routine_key="popup_interrupter",
                    routine_label=routine_label or "Popup Interrupter",
                    action_label=label, screen_text="",
                    inspection={"image": current.get("image"), "text": "",
                                "regions": [dict(decision.control)] if decision.control else []},
                    rules=context.get("rules") or safe_execution_rules({}),
                    options=context.get("options") or {},
                )
                if not guardian.get("allowed"):
                    current["popup_interrupter"] = {
                        "parked": True, "popup_class": decision.popup_class,
                        "reason": f"Resource Guardian withheld dismissal: {guardian.get('reason')}",
                        "failure_class": "transient",
                    }
                    current["popup_events"] = events
                    self._record_popup_telemetry(
                        instance_id, popup_class=decision.popup_class,
                        action="park", success=False, control_label=label,
                        scene_before=scene_before, scene_after=scene_before,
                        reason=f"Resource Guardian withheld dismissal: {guardian.get('reason')}",
                    )
                    if raise_on_park:
                        raise PopupBlockedError(
                            decision.popup_class,
                            "Resource Guardian withheld the dismissal control")
                    return current
                fingerprint_before = inspection_fingerprint(current)
                budget.record(fingerprint_before)
                if decision.action == BACK_KEY:
                    from .adb_transport import run_adb_command
                    serial = (str(adb_serial).strip() if isinstance(adb_serial, str)
                              else f"127.0.0.1:{int(adb_serial)}")
                    result = run_adb_command(
                        adb_path, serial,
                        ["shell", "input", "keyevent", "4"], timeout=8)
                    if getattr(result, "returncode", 1):
                        current["popup_interrupter"] = {
                            "parked": True, "popup_class": decision.popup_class,
                            "reason": "Android Back keyevent failed",
                            "failure_class": "transient",
                        }
                        self._record_popup_telemetry(
                            instance_id, popup_class=decision.popup_class,
                            action="park", success=False,
                            control_label="Android Back",
                            scene_before=scene_before, scene_after=scene_before,
                            reason="Android Back keyevent failed",
                        )
                        if raise_on_park:
                            raise PopupBlockedError(decision.popup_class,
                                                    "Android Back keyevent failed")
                        return current
                    if taps is not None:
                        taps.append({"label": "Android Back",
                                     "popup_interception": True,
                                     "popup_class": decision.popup_class})
                else:
                    control = decision.control or {}
                    image = current.get("image")
                    x = int(float(control.get("left") or 0)
                            + float(control.get("width") or 0) / 2)
                    y = int(float(control.get("top") or 0)
                            + float(control.get("height") or 0) / 2)
                    if image is not None and control.get("source") != "universal_close_detector":
                        safe = self.vision_intelligence_v4.safe_tap_point(
                            control, image.width, image.height,
                            current.get("regions") or [],
                            edge_inset=0.20, safety_buffer=30.0)
                        if not safe.get("safe"):
                            current["popup_interrupter"] = {
                                "parked": True,
                                "popup_class": decision.popup_class,
                                "reason": "dismissal tap point failed safety geometry",
                                "failure_class": "transient",
                            }
                            self._record_popup_telemetry(
                                instance_id, popup_class=decision.popup_class,
                                action="park", success=False, control_label=label,
                                scene_before=scene_before, scene_after=scene_before,
                                reason="dismissal tap point failed safety geometry",
                            )
                            if raise_on_park:
                                raise PopupBlockedError(
                                    decision.popup_class,
                                    "dismissal tap point failed safety geometry")
                            return current
                        x, y = int(safe["x"]), int(safe["y"])
                    self._tap(adb_path, adb_serial, x, y)
                    if taps is not None:
                        taps.append({"label": label, "x": x, "y": y,
                                     "popup_interception": True,
                                     "popup_class": decision.popup_class})
                self._invalidate_perception(instance_id)
                # No fixed settle sleep: capture now (capture+OCR is
                # itself transition time) and poll briefly only while
                # the frame shows no progress, so a mid-animation frame
                # is not mistaken for a failed dismissal.
                after = capture_raw(instance_id, adb_path, adb_serial)
                _poll_deadline = self._now() + 0.9
                while (classify_popup(after) != NONE
                       and inspection_fingerprint(after) == fingerprint_before
                       and self._now() < _poll_deadline):
                    self._sleep(0.15)
                    after = capture_raw(instance_id, adb_path, adb_serial)
                after_class = classify_popup(after)
                fingerprint_after = inspection_fingerprint(after)
                progressed = fingerprint_after != fingerprint_before
                success = after_class == NONE or progressed
                events.append({
                    "popup_class": decision.popup_class,
                    "action": decision.action, "control": label,
                    "success": bool(success and after_class == NONE),
                    "scene_before": scene_before,
                    "scene_after": _inspection_scene(after),
                })
                record_execution_log(
                    instance_id, "Popup Interrupter",
                    "SUCCESS" if after_class == NONE else "WARN",
                    popup_event_message(
                        popup_class=decision.popup_class,
                        action=decision.action, control_label=label,
                        success=after_class == NONE,
                        routine_key=routine_key,
                        scene_before=scene_before,
                        scene_after=_inspection_scene(after)))
                self._record_popup_telemetry(
                    instance_id, popup_class=decision.popup_class,
                    action=decision.action, success=after_class == NONE,
                    control_label=label, scene_before=scene_before,
                    scene_after=_inspection_scene(after),
                    reason="" if after_class == NONE else (
                        "dismissal produced no fingerprint progress"
                        if not progressed else "stacked popup remains"),
                )
                after["popup_events"] = events
                if after_class == NONE:
                    after["_popup_intercepted"] = True
                    return after
                if not progressed:
                    after["popup_interrupter"] = {
                        "parked": True, "popup_class": after_class,
                        "reason": "dismissal produced no fingerprint progress",
                        "failure_class": "transient",
                    }
                    if raise_on_park:
                        raise PopupBlockedError(
                            after_class,
                            "dismissal produced no screen progress")
                    return after
                # Stacked popup: loop while budget remains; decide_popup
                # parks when budget/fingerprint progress is exhausted.
                current = after
        finally:
            self._popup_capture_guard.discard(instance_id)

    @staticmethod
    def _has_label(inspection: dict, labels: tuple[str, ...]) -> bool:
        wanted = {str(label).casefold() for label in labels}
        return any(
            str(region.get("label") or "").casefold() in wanted
            for region in inspection.get("regions", [])
        )

    def _recall_exposed_gathering_marches(self, instance_id: str) -> bool:
        """Recall only when a live gathering screen exposes an exact verified Recall control."""
        key = str(instance_id)
        device = self._active_devices.get(key)
        if not device or key in self._vision7_recall_active:
            return False
        adb_path, adb_serial = device
        self._vision7_recall_active.add(key)
        try:
            inspection = self._capture_inspection(key, adb_path, adb_serial)
            text = str(inspection.get("text") or "")
            if not re.search(r"\b(gather|gathering|resource march)\b", text, re.I):
                return False
            region = next((
                item for item in inspection.get("regions", [])
                if str(item.get("label") or "").strip().casefold() in {"recall", "recall all"}
                and float(item.get("confidence") or 0) >= LABEL_CONFIDENCE_MINIMUM
            ), None)
            if not region:
                record_execution_log(key, "Vision Intelligence 7.0 Threat Guard", "WARN",
                    "Auto-recall was enabled, but no exact high-confidence Recall control was visible; no tap was issued.")
                return False
            self._tap_verified_region(
                key, "Recall Exposed Gathering Marches", adb_path, adb_serial,
                inspection, region, [], require_transition=True, expected_scene="same_scene",
            )
            record_execution_log(key, "Vision Intelligence 7.0 Threat Guard", "SUCCESS",
                "Verified Recall control used on a visible gathering screen.")
            return True
        finally:
            self._vision7_recall_active.discard(key)

    @staticmethod
    def _guard_incoming_attack(instance_id: str, image, stop_event=None) -> None:
        from .vision_detectors import detect_incoming_attack_border
        alert = detect_incoming_attack_border(image)
        if alert.get("alert"):
            _pause_outbound_for_emergency(instance_id,
                f"Incoming red attack border detected (ratio {alert.get('red_ratio', 0):.3f}).",stop_event)
            raise RuntimeError("World Map Color Guard: incoming attack alert detected; outbound tasks were paused.")

    @staticmethod
    def _guard_gather_tile(instance_id: str, image) -> None:
        from .vision_detectors import detect_occupied_tiles
        occupied = detect_occupied_tiles(image)
        if occupied:
            record_execution_log(
                instance_id, "Gather Tile Color Guard", "WARN",
                f"Detected {len(occupied)} colored player/alliance nameplate(s); Gather was blocked.",
            )
            raise RuntimeError("Gather Tile Color Guard: occupied player/alliance nameplate detected; Gather was blocked.")

    def _pre_dispatch_march_guard(
        self, instance_id, routine_key, options, adb_path, adb_serial,
        inspection, region, step_candidates, taps, stop_event=None,
    ):
        """Fail-closed recheck immediately before the final dispatch tap.

        Captures two frames ~700 ms apart and proves the target is not
        occupied/contested and no march line is converging on it
        (app/march_clash_guard.py).  Gather retargets via world-map
        search up to two fresh tiles, each fully re-guarded; hunt/host/
        join share the same recheck without retargeting (their action
        plans are currently human-confirmation only, so this arms the
        shared dispatch path without inventing taps for them).

        Returns (inspection, region) proven clear for the caller's tap,
        or (None, blocked_result) -- a verified no-op with zero
        dispatch taps and failure code gather_tile_not_clear_skip.
        """
        from .march_clash_guard import (
            FAILURE_CODE, GuardVerdict, evaluate_tile_clear,
            run_guarded_dispatch,
        )
        from .vision_detectors import detect_occupied_tiles

        routine_label = CATALOG[routine_key][0]
        resource = next(
            (name for name, key in (
                ("Food", "resource_food_enabled"),
                ("Leaf", "resource_leaf_enabled"),
                ("Water", "resource_water_enabled"),
                ("Fungus", "resource_fungus_enabled"),
            ) if (options or {}).get(key) is True),
            "Predator" if routine_key == "hunt_predator" else "",
        )
        level = int((options or {}).get(
            "predator_level" if routine_key == "hunt_predator"
            else "preferred_tile_level", 1) or 1)
        state = {"inspection": inspection, "region": region}

        def capture_pair(attempt):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Direct execution stopped by operator.")
            frame_a = self._capture_inspection(
                instance_id, adb_path, adb_serial)
            # Intentional evidence interval, not a settle floor: tile
            # movement proof needs two frames separated in time.
            self._sleep(0.7)
            frame_b = self._capture_inspection(
                instance_id, adb_path, adb_serial)
            verdict = evaluate_tile_clear(
                frame_a.get("image"), frame_b.get("image"),
                text_a=str(frame_a.get("text") or ""),
                text_b=str(frame_b.get("text") or ""),
                occupied_a=detect_occupied_tiles(frame_a["image"]),
                occupied_b=detect_occupied_tiles(frame_b["image"]),
                resource=resource, level=level,
                require_empty_proof=routine_key == "gather_resources",
            )
            fresh_region = self._best_region(frame_b, step_candidates)
            if verdict.clear and fresh_region is None:
                verdict = GuardVerdict(
                    False, "ambiguous",
                    "dispatch control disappeared between guard frames",
                    dict(verdict.evidence))
            state["inspection"] = frame_b
            state["region"] = fresh_region
            return verdict, (frame_b, fresh_region)

        def log_evidence(attempt, verdict):
            motion = (verdict.evidence or {}).get("motion") or {}
            record_execution_log(
                instance_id, routine_label,
                "INFO" if verdict.clear else "WARN",
                f"March-clash guard attempt {attempt + 1}: {verdict.kind} "
                f"({verdict.detail}); resource={resource or 'unknown'} "
                f"level={level} frames="
                f"{verdict.evidence.get('frame_a_fingerprint')}/"
                f"{verdict.evidence.get('frame_b_fingerprint')} "
                f"motion_ratio={motion.get('changed_ratio')} "
                f"line_shaped={motion.get('line_shaped')}."
                + ("" if verdict.clear else
                   f" [{FAILURE_CODE}] no dispatch tap issued."))

        def close_tile_view(attempt, verdict):
            # Safe exit only via a verified Close/Back control; never a
            # guessed tap, never the dispatch control itself.
            current = state.get("inspection") or {}
            close = self._best_region(current, ("Close X", "Back"))
            if close is None:
                return
            try:
                state["inspection"] = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    current, close, taps, stop_event)
            except Exception as exc:
                record_execution_log(
                    instance_id, routine_label, "WARN",
                    f"March-clash close-tile-view could not verify Close/Back "
                    f"({exc}); retarget search will re-read the screen.")

        def retarget(attempt, verdict):
            if routine_key != "gather_resources":
                return False
            searched = self._search_world_map_target(
                instance_id, routine_key, options, adb_path, adb_serial,
                taps, stop_event)
            if searched is None:
                return False
            state["inspection"] = searched
            record_execution_log(
                instance_id, routine_label, "INFO",
                f"March-clash retarget {attempt + 1}: world-map search "
                f"found a fresh {resource or 'resource'} Level {level} "
                "tile; it will be fully re-guarded before any dispatch.")
            return True

        outcome = run_guarded_dispatch(
            capture_pair=capture_pair,
            # The caller's verified tap happens immediately on return;
            # this callback only hands back the proven-clear frame.
            dispatch=lambda attempt, context: context,
            retarget=retarget, close_tile_view=close_tile_view,
            log_evidence=log_evidence,
        )
        if outcome["dispatched"]:
            return outcome["result"]
        failure_code = (FAILURE_CODE if routine_key == "gather_resources"
                        else "march_target_not_clear_skip")
        return None, {
            "executor": "windows_adb", "verified": True, "success": False,
            "blocked": True, "verified_noop": True,
            "reason": failure_code, "failure_code": failure_code,
            "dispatched": False, "dispatch_taps": 0,
            "tap_count": len(taps), "taps": taps,
            "attempts": outcome["attempts"],
            "verdicts": outcome["verdicts"],
            "evidence": outcome["evidence"],
        }

    @staticmethod
    def _record_brain_transition(
        instance_id: str, before: dict, after: dict, label: str,
        normalized_x: float | None = None, normalized_y: float | None = None,
    ) -> None:
        """Record only observed screen changes; graph errors never authorize a tap."""
        try:
            from .ui_brain import brain, NODE_NAMES
            before_image, after_image = before.get("image"), after.get("image")
            if before_image is None or after_image is None:
                return
            source = brain.classify(before_image, before.get("regions", []))["node_id"]
            target = brain.classify(after_image, after.get("regions", []))["node_id"]
            if source in NODE_NAMES and target in NODE_NAMES and source != target:
                brain.record_transition(source, target, label, normalized_x, normalized_y, success=True)
        except Exception as exc:
            log.debug("UI Brain transition capture skipped for %s: %s", instance_id, exc)

    def _intercept_v4_popup(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        *,
        expected_scene: str | None = None,
        taps: list[dict] | None = None,
    ) -> dict:
        """Explicit popup interception; parked popups raise transient.

        Delegates to the global popup interrupter (app/popup_interrupter.py):
        class-based policy, Guardian-gated exact/visual controls only,
        per-run budget, verified dismissal.  A popup that cannot be
        safely dismissed raises PopupBlockedError, which the failure
        policy treats as transient (backoff retry), not a routine abort
        with full cooldown.  No traceback-to-nest: navigating away from
        the routine's expected scene is not recovery.
        """
        return self._apply_popup_interrupter(
            instance_id, adb_path, adb_serial, inspection,
            routine_label=routine_label, expected_scene=expected_scene,
            taps=taps, raise_on_park=True,
            capture_raw=self._capture_inspection_raw,
        )

    def _brain_preflight(self, instance_id: str, adb_path: str, adb_serial: str, routine_key: str) -> None:
        """Recover unexpected/unknown menus before handing control to a routine."""
        # These routines use purpose-built OCR state machines for their
        # building menus, card states, balances and paid-action exclusions.
        special_state_machine = routine_key in {
            "snail", "heal_wounded", "dark_cavern", "honey_jar",
            "merchant", "resource_output_boost", "evolution_cave_legacy",
            "evolution_cave_odyssey", "commander_info", "specialized_ant",
            "gift_center", "vip_points", "beast_den",
        }
        from .ui_brain import NODE_NAMES, brain, traceback_to_nest, navigate_to
        target_nodes = {
            "daily_quest": "daily_quest",
            "arena": "arena_hub",
            "in_game_quiz": "katydid_quiz",
            "alliance_shop": "alliance_shop",
            "event_center_sweep": "event_center",
            "hatch_special_ants": "hatchery",
            "gather_resources": "world_map",
            "building_upgrading": "building_hub",
            "research": "research_lab",
            "pheromone": "scout_post",
        }
        target_node = target_nodes.get(routine_key)
        expected = {
            "daily_quest": {"nest_hud", "daily_quest"},
            "arena": {"nest_hud", "arena_hub", "arena_legion_war", "arena_specialized_duel"},
            "in_game_quiz": {"nest_hud", "katydid_quiz"},
            "alliance_hub": {"nest_hud", "alliance_hub"},
            "alliance_tasks": {"nest_hud", "alliance_hub"},
            "alliance_shop": {"nest_hud", "alliance_hub", "alliance_shop"},
            "event_center_sweep": {"nest_hud", "event_center"},
            "hatch_special_ants": {"nest_hud", "hatchery"},
            "gather_resources": {"nest_hud", "world_map"},
            "building_upgrading": {"nest_hud", "building_hub"},
            "research": {"nest_hud", "research_lab"},
            "pheromone": {"nest_hud", "scout_post", "world_map"},
        }.get(routine_key, {"nest_hud"})
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        inspection = self._intercept_v4_popup(
            instance_id, CATALOG[routine_key][0], adb_path, adb_serial, inspection,
            expected_scene="nest_overview",
        )
        identified = brain.classify(inspection["image"], inspection["regions"])
        fast_analysis = inspection.get("vision_intelligence") or {}
        if (str(fast_analysis.get("screen_state") or "").casefold() == "nest_hud"
                and float(fast_analysis.get("screen_confidence") or 0) >= 0.92
                and not (fast_analysis.get("overlay") or {}).get("blocked")):
            identified = {"node_id": "nest_hud", "confidence": 95.0,
                          "reason": "fast_bottom_bar_or_ladybug_template"}
        node = identified["node_id"]
        if special_state_machine:
            vision = inspection.get("vision_intelligence", {})
            overlay = vision.get("overlay", {}) if isinstance(vision, dict) else {}
            if not vision.get("blocked") and not overlay.get("blocked"):
                return
        vision = inspection.get("vision_intelligence", {})
        overlay = vision.get("overlay", {}) if isinstance(vision, dict) else {}
        unexpected = (
            node not in NODE_NAMES or identified["confidence"] < 55
            or node in {"unknown_popup", "loading_screen", "system_dialog"}
            or bool(overlay.get("blocked")) or bool(vision.get("blocked")) or node not in expected
        )
        if not unexpected:
            if target_node and node == "nest_hud" and brain.shortest_path("nest_hud", target_node):
                route = navigate_to(instance_id, target_node)
                if not route.get("success"):
                    from .vision_intelligence_v5 import recover_route, create_incident_report

                    def _drawer_go_retry():
                        # Building / Research use the verified left drawer + same-row Go
                        # selector. Other catalogued targets retry the graph path after
                        # the mandatory animation settle performed by recover_route().
                        if target_node in {"building_hub", "research_lab"}:
                            label = "Research Lab" if target_node == "research_lab" else "Building Management"
                            result = self._navigate_to_building(
                                instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                                label, [], None,
                            )
                            return {
                                "source_screen": "nest_hud", "target_screen": target_node,
                                "anchor": {"label": "Go"},
                                "verified": bool(result),
                            }
                        retry = navigate_to(instance_id, target_node)
                        if retry.get("success"):
                            return {
                                "source_screen": str(retry.get("from_node") or "nest_hud"),
                                "target_screen": target_node,
                                "anchor": {"label": target_node.replace("_", " ").title()},
                            }
                        return None

                    def _traceback_retry():
                        result = traceback_to_nest(instance_id, max_hops=5)
                        return result if result.get("recovered") else None

                    def _secondary_entry_retry():
                        retry = navigate_to(instance_id, target_node)
                        if retry.get("success"):
                            return {
                                "source_screen": str(retry.get("from_node") or "nest_hud"),
                                "target_screen": target_node,
                                "anchor": {"label": target_node.replace("_", " ").title()},
                            }
                        return None

                    recovery = recover_route(
                        instance_id=instance_id,
                        routine=CATALOG[routine_key][0],
                        expected_target=target_node,
                        direct_attempt=lambda: False,  # Tier 1 was just attempted above.
                        drawer_attempt=_drawer_go_retry,
                        traceback_attempt=_traceback_retry,
                        secondary_attempt=_secondary_entry_retry,
                        settle_seconds=1.0,
                    )
                    if not recovery.get("success"):
                        report = create_incident_report(
                            instance_id=instance_id,
                            routine=CATALOG[routine_key][0],
                            expected_target=target_node,
                            attempts=recovery.get("attempts", []),
                            source_file="app/runtime_worker.py",
                            source_function="_brain_preflight",
                        )
                        record_execution_log(
                            instance_id, CATALOG[routine_key][0], "WARN",
                            "Vision 7.0 paused routine after self-correction. "
                            f"Expected={target_node}; detected={report.get('detected_screen_state')}; "
                            f"incident={report.get('screenshot_filename')}.",
                        )
                        raise RuntimeError(
                            f"Vision 7.0 could not safely reach {target_node}; routine paused. "
                            f"Incident: {report.get('screenshot_filename')}."
                        )
                    record_execution_log(
                        instance_id, CATALOG[routine_key][0], "SUCCESS",
                        f"Vision 7.0 recovered {target_node} via tier {recovery.get('tier')} "
                        "and saved the verified route where an anchor was available.",
                    )
                else:
                    record_execution_log(
                        instance_id, CATALOG[routine_key][0], "SUCCESS",
                        f"Smart UI Brain followed {len(route.get('steps', []))} learned edge(s) to {target_node}.",
                    )
            return
        record_execution_log(
            instance_id, CATALOG[routine_key][0], "WARN",
            f"Smart UI Brain found unexpected screen '{node}' ({identified['confidence']:.0f}%); attempting safe traceback to nest before the routine.",
        )
        recovery = traceback_to_nest(instance_id, max_hops=5)
        if not recovery.get("recovered"):
            raise RuntimeError(
                f"Smart UI Brain could not safely return to nest; routine stopped. Last screen: {recovery.get('node_id', 'unknown')}."
            )
        restored = self._capture_inspection(instance_id, adb_path, adb_serial)
        verified = brain.classify(restored["image"], restored["regions"])
        restored_vision = restored.get("vision_intelligence", {})
        if (
            verified["node_id"] != "nest_hud" or verified["confidence"] < 55
            or restored_vision.get("blocked")
        ):
            raise RuntimeError("Smart UI Brain / Vision Intelligence traceback did not verify a clean nest HUD; routine stopped.")
        record_execution_log(
            instance_id, CATALOG[routine_key][0], "SUCCESS",
            "Smart UI Brain recovered to a verified nest HUD before routine execution.",
        )

    def _tap_verified_region(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        region: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
        require_transition: bool = True,
        expected_scene: str | None = None,
        expected_screen_state: str | None = None,
    ) -> dict:
        # expected_scene is the Vision 4.0 *destination* scene;
        # expected_screen_state declares the *source* screen the caller has
        # independently verified, used only to resolve an ambiguous frame
        # (see VisionIntelligence.EXPECTED_SCREEN_RESOLUTION).
        from .vision_intelligence_v4 import SCENE_NODE
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Direct execution stopped by operator.")
        region_label = str(region.get("label") or "")
        # destination_proof tap filter: badges and Train Now / diamond-
        # instant buttons are never tap targets; the commander-avatar
        # corner is refused when normalized coordinates are known,
        # except for routines that deliberately open Commander Info.
        # Shield targets always pass -- shielding is never gated.
        from .destination_proof import filter_tap_targets as _filter_taps
        _allow_commander = any(
            token in routine_label.casefold()
            for token in ("commander", "talent", "profile", "gear"))
        if not _filter_taps([region], allow_commander=_allow_commander):
            raise RuntimeError(
                f"destination_proof refused tap target {region_label!r} "
                f"for {routine_label}: badge / Train Now / commander "
                "corner is never a tap target; no action was tapped.")
        verified_owned_shield_use = (
            routine_label == "Shield"
            and region_label.strip().casefold() == "use"
            and bool(inspection.get("_verified_owned_shield_use"))
        )
        screen_context = str(inspection.get("text") or "")
        context = self._resource_guardian_context.get(instance_id) or {
            "scope_id": f"instance:{instance_id}",
            "routine_key": "shield" if routine_label.casefold() == "shield" else re.sub(r"[^a-z0-9]+", "_", routine_label.casefold()).strip("_"),
            "rules": safe_execution_rules({}), "options": {},
        }
        image = inspection.get("image")
        source_v4 = inspection.get("vision_intelligence_v4") or {}
        # Keep transition prediction bound to Vision 4.0's actual scene state.
        # The legacy Nest fallback is for spend-scope decisions only.
        source_scene = _inspection_scene(inspection)
        screen_scene = source_scene
        analysis = inspection.get("vision_intelligence")
        if not isinstance(analysis, dict):
            try:
                from .ui_brain import brain
                identified = brain.classify(image, inspection.get("regions", []))
                analysis = self.vision_intelligence.analyze(
                    image, inspection.get("regions", []), screen_context,
                    graph=brain.graph(), brained=identified,
                )
            except Exception as exc:
                analysis = {
                    "screen_state": "unknown", "screen_confidence": 0.0,
                    "overlay": {"blocked": True}, "ambiguous": True, "blocked": True,
                    "reason": "vision_intelligence_unavailable",
                    "recognition_breakdown": {"error": str(exc)[:300]},
                    "screen_candidates": [], "candidate_controls": [],
                }
        visual_free_button = region.get("match_method") == "universal_hsv_action_button"
        if visual_free_button:
            if not region.get("button_cost_safe"):
                raise RuntimeError("Universal action button did not pass its button-box currency check.")
            if source_scene == "monetization_overlay":
                raise RuntimeError("Universal action solver never taps inside a monetization overlay.")
            if source_scene == "modal_dialog":
                # Modal headline/body text is intentionally not a gate. The
                # detected button's own OCR crop and cost guard are authoritative.
                analysis = dict(analysis)
                overlay = dict(analysis.get("overlay") or {})
                overlay.update({"blocked": False, "unexpected_popup": False})
                analysis["overlay"] = overlay
        vision_decision = self.vision_intelligence.assess_tap(
            analysis, region, expected_screen_state=expected_screen_state,
        )
        guardian_decision = self.resource_guardian.evaluate_action(
            instance_id=instance_id, scope_id=context["scope_id"],
            routine_key=context["routine_key"], routine_label=routine_label,
            action_label=region_label, screen_text=screen_context,
            inspection=inspection, rules=context["rules"], options=context["options"],
        )
        self.vision_intelligence.audit_decision(
            instance_id, analysis, region,
            vision_decision["decision"], vision_decision["reason"],
            {"resource_guardian": guardian_decision},
        )
        record_execution_log(
            instance_id, "Resource Guardian", guardian_decision["decision"],
            f"{routine_label} • {region_label}: {guardian_decision['reason']} "
            f"Before={json.dumps(guardian_decision.get('before', {}), ensure_ascii=False)} "
            f"After={json.dumps(guardian_decision.get('after', {}), ensure_ascii=False)}",
        )
        if not vision_decision["allowed"]:
            raise RuntimeError(
                f"Vision Intelligence blocked {region_label!r}: {vision_decision['reason']}; "
                f"screen={analysis.get('screen_state')} ({analysis.get('screen_confidence', 0)})."
            )
        if not guardian_decision["allowed"]:
            raise RuntimeError(f"Resource Guardian blocked {region_label!r}: {guardian_decision['reason']}")
        if is_hard_blocked_game_action(region_label, "" if visual_free_button else screen_context):
            raise RuntimeError(f"HARD BLOCK: alliance/state/equipment action {region_label!r} is prohibited.")
        template_ladybug_target = (
            str(region.get("source") or "").startswith("opencv_template:nest_hud_ladybug")
            and region.get("bypass_currency_buffer") is True
        )
        if (
            target_has_monetization_hazard(
                screen_scene, screen_context, image,
                inspection.get("regions") or [], region,
            )
            and not verified_owned_shield_use and not template_ladybug_target
        ):
            raise RuntimeError(
                "HARD BLOCK: monetization marker overlaps the target or a centered purchase modal "
                "is present; no action was tapped."
            )
        if is_monetization_blocked(region_label):
            raise RuntimeError(f"HARD BLOCK: monetization control '{region_label}' is never actionable.")
        if image is None:
            raise RuntimeError("Vision Intelligence has no screenshot image for tap verification.")
        action_context = (region_label + " " + screen_context).casefold()
        consumes_stored_item = (
            any(token in action_context for token in ("stamina", "speedup", "speed up", "stored energy"))
            and any(token in region_label.casefold() for token in ("use", "consume", "activate", "apply"))
        )
        if consumes_stored_item:
            try:
                from .tactical_brain import parse_event_phase_context, event_phase_decision
                active_event, phase = parse_event_phase_context(screen_context)
                if active_event and not phase and not (context.get("options") or {}).get("override_event_phase"):
                    raise RuntimeError("Tactical Brain could not read the active event phase; stored-item action was withheld.")
                phase_gate = event_phase_decision(
                    active_event, phase,
                    override=bool(context.get("options", {}).get("override_event_phase")),
                )
                if phase_gate.get("hold_items"):
                    record_execution_log(
                        instance_id, "Vision Intelligence 7.0 Tactical Brain", "WARN",
                        "Held stored stamina/speedup item for upcoming " + str(phase) + " points phase.",
                    )
                    raise RuntimeError("Tactical Brain held the stored item for an upcoming matching event points phase.")
            except RuntimeError:
                raise
            except Exception as exc:
                log.warning("Vision 7.0 event phase gate unavailable; item action withheld: %s", str(exc)[:160])
                raise RuntimeError("Tactical Brain could not verify the event phase; stored-item action was withheld.")
        defensive_shield_path = bool(
            routine_label.strip().casefold() == "shield"
            and context.get("routine_key") == "shield"
            and context.get("options", {}).get("auto_shield") is True
            and context.get("options", {}).get("inventory_shields_only") is True
        )
        if not defensive_shield_path and routine_label != "Recall Exposed Gathering Marches":
            self._guard_incoming_attack(instance_id, image)
        expected_v4_scene = self.vision_intelligence_v4.expected_scene_for_action(
            region_label, source_scene, explicit=expected_scene,
        )
        self.vision_intelligence_v4.record_planned_transition(
            instance_id, region_label, source_scene, expected_v4_scene,
        )
        anchor = normalized_anchor(region, image.width, image.height)
        if anchor is None:
            raise RuntimeError("OCR target had no valid normalized tap anchor.")
        # Generic anchor routing: Tier 1 harvested template, Tier 2 learned
        # coordinate corroborated by current-frame OCR, Tier 3 live OCR/HSV.
        try:
            from .template_matcher import select_anchor_tier
            tier_candidate = None if region.get("_anchor_cache_verified") else select_anchor_tier(
                image, source_scene, region_label, inspection.get("regions") or [],
            )
            if tier_candidate is not None and int(tier_candidate.get("anchor_tier", 3)) in (1, 2, 3):
                region = tier_candidate
                region_label = str(region.get("label") or region_label)
                anchor = normalized_anchor(region, image.width, image.height)
        except Exception as exc:
            log.debug("Anchor tier routing fell back to live region: %s", str(exc)[:160])
        method_choice = self.vision_intelligence_v4.choose_match_method(region, source_scene)
        method_choice["anchor_tier"] = int(region.get("anchor_tier", 3))
        from .vision_verifier import apply_verified_offset
        tap_source = apply_verified_offset(SCENE_NODE.get(source_scene, "unknown"), region_label, region)
        tap_region = self.vision_intelligence_v4.target_region_for_method(
            tap_source, str(method_choice.get("method") or "OCR"), image.width, image.height,
        )
        if (str(region.get("source") or "").startswith("opencv_template:nest_hud_ladybug")
                and region.get("bypass_currency_buffer") is True):
            tap_region = region
        safe_point = self.vision_intelligence_v4.safe_tap_point(
            tap_region, image.width, image.height, inspection.get("regions", []),
            edge_inset=0.20, safety_buffer=30.0,
        )
        if not safe_point.get("safe"):
            raise RuntimeError(
                "Vision Intelligence 4.0 withheld the tap: "
                + str(safe_point.get("reason") or "safe interior target unavailable")
            )
        x, y = int(safe_point["x"]), int(safe_point["y"])
        # The point is already inside Vision 4's inset, hazard-checked target.
        # Vision 6 adds only a tiny bounded jitter that remains inside that box.
        from .vision_verifier import disperse_verified_point
        try:
            left = int(float(tap_region.get("left", tap_region.get("x", 0))) + float(tap_region.get("width", 0)) * 0.20)
            top = int(float(tap_region.get("top", tap_region.get("y", 0))) + float(tap_region.get("height", 0)) * 0.20)
            right = int(float(tap_region.get("left", tap_region.get("x", 0))) + float(tap_region.get("width", 0)) * 0.80)
            bottom = int(float(tap_region.get("top", tap_region.get("y", 0))) + float(tap_region.get("height", 0)) * 0.80)
            x, y = disperse_verified_point(x, y, (left, top, right, bottom), rng=self._random)
        except (TypeError, ValueError):
            pass
        region["_vision_v4_match"] = method_choice
        tap_started = self._clock()
        self.vision_intelligence_v3.arm_watchdog(instance_id)
        self._tap(adb_path, adb_serial, x, y)
        self._invalidate_perception(instance_id)
        safe_x_pct = x / max(1, image.width)
        safe_y_pct = y / max(1, image.height)
        taps.append({
            "label": str(region.get("label") or ""),
            "x": x,
            "y": y,
            "x_pct": safe_x_pct,
            "y_pct": safe_y_pct,
            "confidence": float(region.get("confidence") or 0),
            "match_method": method_choice.get("method"),
            "expected_scene": expected_v4_scene,
            "safe_inset": 0.20,
            "safety_buffer_px": 30,
        })
        record_execution_log(
            instance_id, routine_label, "INFO",
            f"Vision 4.0 verified tap candidate: {region.get('label')} at safe interior "
            f"({safe_point.get('x_float'):.2f}, {safe_point.get('y_float'):.2f}); "
            f"method={method_choice.get('method')}, expected scene={expected_v4_scene}.",
        )
        daily_login_fast_path = routine_label.strip().casefold() == "daily login rewards"
        # Wait-for-condition instead of the old 0.35s sleep + <=2 polls
        # (~0.85s window): first poll immediate, slow transitions get
        # the deadline, fast ones return with no sleep floor.  Daily
        # Login keeps a shorter deadline to preserve its fast path.
        after = self._wait_post_tap(
            instance_id, adb_path, adb_serial, before=inspection,
            expected_scene=expected_v4_scene, source_scene=source_scene,
            require_transition=require_transition,
            timeout=4.0 if daily_login_fast_path else 8.0,
            stop_event=stop_event, region_label=region_label,
        )
        verification = self.vision_intelligence_v3.verify_post_tap(
            image, after.get("image"),
            overlay_blocked=bool((after.get("vision_intelligence") or {}).get("overlay", {}).get("blocked")),
        )
        changed = bool(
            verification.get("verified")
            or after.get("fingerprint") != inspection.get("fingerprint")
        )
        after_v4 = after.get("vision_intelligence_v4") or {}
        actual_v4_scene = _inspection_scene(after)
        v4_transition = self.vision_intelligence_v4.verify_transition(
            expected_v4_scene, actual_v4_scene,
            source_scene, float(after_v4.get("confidence") or 0),
        )
        if v4_transition.get("interruption"):
            after = self._intercept_v4_popup(
                instance_id, routine_label, adb_path, adb_serial, after,
                expected_scene=expected_v4_scene, taps=taps,
            )
            after_v4 = after.get("vision_intelligence_v4") or {}
            actual_v4_scene = _inspection_scene(after)
            v4_transition = self.vision_intelligence_v4.verify_transition(
                expected_v4_scene, actual_v4_scene,
                source_scene, float(after_v4.get("confidence") or 0),
            )
        if (
            region.get("_vision7")
            and changed
            and v4_transition.get("matched")
            and not v4_transition.get("uncertain")
        ):
            try:
                from .vlm_fallback import cache_verified_selector
                with connect() as db:
                    active_rows = db.execute(
                        "SELECT id FROM android_instances WHERE status='online'"
                    ).fetchall()
                active_ids = [str(row["id"]) for row in active_rows]
                cache_verified_selector(
                    str(region.get("_vision7_screen_hash") or ""),
                    str(region.get("_vision7_goal") or routine_label),
                    dict(region.get("_vision7_selector") or {}),
                    post_tap_verified=True,
                    active_instance_ids=active_ids,
                )
            except Exception as exc:
                log.warning("Vision 7.0 verified selector cache skipped: %s", str(exc)[:200])
        if vision7_enabled() and changed and v4_transition.get("matched") and not v4_transition.get("uncertain"):
            try:
                from .event_mapper import record_verified_event_path, is_safe_event_action
                if "event" in routine_label.casefold() or "quest" in routine_label.casefold() or is_safe_event_action(region_label):
                    with connect() as db:
                        active_rows = db.execute("SELECT id FROM android_instances WHERE status='online'").fetchall()
                    record_verified_event_path(
                        routine_label, [source_scene, str(after_v4.get("scene") or "unknown")],
                        region_label, x, y, post_action_verified=True,
                        active_instance_ids=[str(row["id"]) for row in active_rows],
                    )
            except Exception as exc:
                log.warning("Vision 7.0 event map update skipped: %s", str(exc)[:180])
        if v4_transition.get("unexpected"):
            self.vision_intelligence_v4.record_tap_outcome(
                SCENE_NODE.get(source_scene, "unknown"), region,
                str(method_choice.get("method") or "OCR"), False,
            )
            try:
                from .template_matcher import record_learned_anchor_failure
                scene_key = re.sub(r"[^a-z0-9_]+", "_", source_scene.casefold()).strip("_") or "unknown"
                target_key = re.sub(r"[^a-z0-9_]+", "_", region_label.casefold()).strip("_") or "target"
                record_learned_anchor_failure(scene_key, target_key)
            except Exception as learn_exc:
                log.debug("Anchor failure demotion update skipped: %s", str(learn_exc)[:120])
            try:
                from .ui_brain import traceback_to_nest
                recovery = traceback_to_nest(instance_id, max_hops=5)
            except Exception as exc:
                recovery = {"recovered": False, "reason": str(exc)[:180]}
            if recovery.get("recovered"):
                record_execution_log(
                    instance_id, "Vision Intelligence 4.0", "WARN",
                    f"Unexpected scene after {region_label}: expected {expected_v4_scene}, "
                    f"observed {after_v4.get('scene')}; Traceback to Nest was attempted.",
                )
            self._record_telemetry_event(
                instance_id, "verified_tap", step_name=region_label,
                scene_before=source_scene, scene_after=actual_v4_scene,
                duration_ms=max(0, int((self._clock() - tap_started) * 1000)),
                detail={"success": False, "expected_scene": expected_v4_scene,
                        "failure_code": "unverified_transition",
                        "routine_label": routine_label},
            )
            self.vision_intelligence_v3.disarm_watchdog(instance_id)
            raise RuntimeError(
                f"Vision Intelligence 4.0: unexpected destination scene after {region_label}; "
                f"expected={expected_v4_scene}, actual={after_v4.get('scene')}. "
                "Routine stopped rather than continuing on an unpredicted screen."
            )
        if require_transition and not changed:
            # Retry only on a fresh, unblocked, non-popup frame where the
            # exact target is re-verified below (Guardian + vision +
            # safe-interior).  Never re-tap original coordinates onto a
            # popup or changed scene.
            retry_frame_blocked = bool(
                (after.get("vision_intelligence") or {}).get("blocked")
                or (after.get("popup_interrupter") or {}).get("parked")
                or v4_transition.get("interruption")
            )
            retry_region = self._best_region(after, (region_label,)) if not (
                retry_frame_blocked
            ) else None
            if retry_region is None and not retry_frame_blocked:
                from .vision_verifier import recover_selector
                retry_region = recover_selector(after.get("image"), after.get("regions") or [], region_label)
            guardian_retry = {"allowed": False, "reason": "no_retry_candidate"}
            vision_retry = {"allowed": False, "reason": "no_retry_candidate"}
            if retry_region is not None:
                guardian_retry = self.resource_guardian.evaluate_action(
                    instance_id=instance_id, scope_id=context["scope_id"],
                    routine_key=context["routine_key"], routine_label=routine_label,
                    action_label=str(retry_region.get("label") or ""),
                    screen_text=str(after.get("text") or ""),
                    inspection=after, rules=context["rules"], options=context["options"],
                )
                vision_retry = self.vision_intelligence.assess_tap(
                    after.get("vision_intelligence") or {}, retry_region,
                    expected_screen_state=expected_screen_state,
                )
            retry_safe = self.vision_intelligence_v3.retry_is_safe(
                region_label,
                guardian_allowed=bool(guardian_retry.get("allowed") and vision_retry.get("allowed")),
                same_control_visible=retry_region is not None,
                after_blocked=bool(
                    (after.get("vision_intelligence") or {}).get("blocked")
                    or (after.get("vision_intelligence") or {}).get("overlay", {}).get("blocked")
                    or (after.get("popup_interrupter") or {}).get("parked")
                    or v4_transition.get("interruption")
                ),
            )
            if retry_safe:
                retry_anchor = normalized_anchor(retry_region, after["image"].width, after["image"].height)
                retry_method_choice = self.vision_intelligence_v4.choose_match_method(
                    retry_region, str((after.get("vision_intelligence_v4") or {}).get("scene") or source_scene),
                )
                retry_tap_region = self.vision_intelligence_v4.target_region_for_method(
                    retry_region, str(retry_method_choice.get("method") or "OCR"),
                    after["image"].width, after["image"].height,
                )
                retry_safe_point = self.vision_intelligence_v4.safe_tap_point(
                    retry_tap_region, after["image"].width, after["image"].height,
                    after.get("regions", []), edge_inset=0.20, safety_buffer=30.0,
                )
                if retry_anchor is not None and retry_safe_point.get("safe"):
                    retry_x, retry_y = int(retry_safe_point["x"]), int(retry_safe_point["y"])
                    self.vision_intelligence_v3.arm_watchdog(instance_id)
                    self._tap(adb_path, adb_serial, retry_x, retry_y)
                    taps.append({
                        "label": region_label, "x": retry_x, "y": retry_y,
                        "x_pct": retry_x / max(1, after["image"].width),
                        "y_pct": retry_y / max(1, after["image"].height),
                        "confidence": float(retry_region.get("confidence") or 0),
                        "match_method": retry_method_choice.get("method"),
                        "safe_inset": 0.20, "safety_buffer_px": 30,
                        "retry": True,
                    })
                    method_choice = retry_method_choice
                    retry_region["_vision_v4_match"] = retry_method_choice
                    retried = self._wait_post_tap(
                        instance_id, adb_path, adb_serial, before=inspection,
                        expected_scene=expected_v4_scene,
                        source_scene=source_scene,
                        require_transition=require_transition,
                        timeout=4.0 if daily_login_fast_path else 8.0,
                        stop_event=stop_event, region_label=region_label,
                    )
                    retried_v4 = retried.get("vision_intelligence_v4") or {}
                    retry_transition = self.vision_intelligence_v4.verify_transition(
                        expected_v4_scene, str(retried_v4.get("scene") or "unknown"),
                        source_scene, float(retried_v4.get("confidence") or 0),
                    )
                    if retry_transition.get("interruption"):
                        retried = self._intercept_v4_popup(
                            instance_id, routine_label, adb_path, adb_serial, retried,
                            expected_scene=expected_v4_scene, taps=taps,
                        )
                        retried_v4 = retried.get("vision_intelligence_v4") or {}
                        retry_transition = self.vision_intelligence_v4.verify_transition(
                            expected_v4_scene, str(retried_v4.get("scene") or "unknown"),
                            source_scene, float(retried_v4.get("confidence") or 0),
                        )
                    if retry_transition.get("unexpected"):
                        self.vision_intelligence_v4.record_tap_outcome(
                            SCENE_NODE.get(source_scene, "unknown"), retry_region,
                            str(method_choice.get("method") or "OCR"), False,
                        )
                        self._record_telemetry_event(
                            instance_id, "verified_tap", step_name=region_label,
                            scene_before=source_scene,
                            scene_after=str(retried_v4.get("scene") or "unknown"),
                            duration_ms=max(0, int((self._clock() - tap_started) * 1000)),
                            detail={"success": False, "retry": True,
                                    "expected_scene": expected_v4_scene,
                                    "failure_code": "unverified_transition",
                                    "routine_label": routine_label},
                        )
                        self.vision_intelligence_v3.disarm_watchdog(instance_id)
                        raise RuntimeError(
                            f"Vision Intelligence 4.0: retry landed on unexpected scene "
                            f"{retried_v4.get('scene')} instead of {expected_v4_scene}."
                        )
                    second_verification = self.vision_intelligence_v3.verify_post_tap(
                        image, retried.get("image"),
                        overlay_blocked=bool((retried.get("vision_intelligence") or {}).get("overlay", {}).get("blocked")),
                    )
                    changed = bool(
                        second_verification.get("verified")
                        or retried.get("fingerprint") != inspection.get("fingerprint")
                    )
                    after = retried
                    if not changed:
                        self._record_telemetry_event(
                            instance_id, "verified_tap", step_name=region_label,
                            scene_before=source_scene,
                            scene_after=_inspection_scene(after),
                            duration_ms=max(0, int((self._clock() - tap_started) * 1000)),
                            detail={"success": False, "retry": True,
                                    "expected_scene": expected_v4_scene,
                                    "failure_code": "unverified_transition",
                                    "routine_label": routine_label},
                        )
                        self.vision_intelligence_v3.disarm_watchdog(instance_id)
                        raise RuntimeError(
                            f"Vision Intelligence 3.0: {region_label} remained unchanged after one guarded retry; "
                            "routine stopped without another tap."
                        )
                    from .vision_verifier import sync_verified_selector
                    old_anchor = normalized_anchor(region, image.width, image.height)
                    healed_anchor = normalized_anchor(retry_region, after["image"].width, after["image"].height)
                    if old_anchor and healed_anchor:
                        active_ids = []
                        try:
                            from .database import connect
                            with connect() as db:
                                active_ids = [str(row[0]) for row in db.execute(
                                    "SELECT id FROM android_instances WHERE status='online'"
                                ).fetchall()]
                        except Exception:
                            active_ids = [str(instance_id)]
                        sync_verified_selector(
                            SCENE_NODE.get(source_scene, "unknown"), region_label,
                            round((healed_anchor[0] - old_anchor[0]) * image.width),
                            round((healed_anchor[1] - old_anchor[1]) * image.height),
                            active_ids, verified=True,
                        )
                else:
                    self.vision_intelligence_v3.disarm_watchdog(instance_id)
                    reason = (retry_safe_point.get("reason") if retry_anchor is not None else "retry_anchor_unavailable")
                    raise RuntimeError(
                        "Vision Intelligence 4.0: refined retry target failed the safe-interior / "
                        f"30px currency buffer check ({reason})."
                    )
            else:
                self.vision_intelligence_v3.disarm_watchdog(instance_id)
                raise RuntimeError(
                    f"Vision Intelligence 3.0: no verified state transition after {region_label}; "
                    "retry was withheld because the action was not a safe idempotent navigation control."
                )
        self._record_brain_transition(
            instance_id, inspection, after, region_label,
            safe_x_pct, safe_y_pct,
        )
        self.vision_intelligence_v3.record_verified_action(
            instance_id, region_label,
            str((after.get("vision_intelligence") or {}).get("screen_state") or ""),
        )
        self.vision_intelligence_v4.record_tap_outcome(
            SCENE_NODE.get(source_scene, "unknown"), region,
            str(method_choice.get("method") or "OCR"), True,
        )
        # Learn only after the post-tap transition has been verified. Crop the
        # observed OCR/HSV target, never a guessed or monetization-blocked box.
        try:
            method_name = str(method_choice.get("method") or "OCR").casefold()
            if method_name in {"ocr", "hsv", "rapidocr", "universal_hsv"}:
                from .template_matcher import save_template_crop, reinforce_learned_anchor
                box = (
                    max(0, int(region.get("left", 0))),
                    max(0, int(region.get("top", 0))),
                    min(image.width, int(region.get("left", 0)) + int(region.get("width", 0))),
                    min(image.height, int(region.get("top", 0)) + int(region.get("height", 0))),
                )
                norm_box = (box[0] / image.width, box[1] / image.height,
                            box[2] / image.width, box[3] / image.height)
                scene_key = re.sub(r"[^a-z0-9_]+", "_", source_scene.casefold()).strip("_") or "unknown"
                target_key = re.sub(r"[^a-z0-9_]+", "_", region_label.casefold()).strip("_") or "target"
                if box[2] - box[0] >= 12 and box[3] - box[1] >= 12:
                    save_template_crop(image, f"{scene_key}_{target_key}", norm_box)
                    reinforce_learned_anchor(scene_key, target_key,
                        float(region.get("x_norm", (box[0]+box[2])/2/image.width)),
                        float(region.get("y_norm", (box[1]+box[3])/2/image.height)),
                        verified=True)
        except Exception as exc:
            log.debug("Verified anchor learning skipped for %s: %s", region_label, str(exc)[:160])
        try:
            cache = getattr(self, "_verified_anchor_cache", None)
            if cache is None:
                cache = self._verified_anchor_cache = {}
            cache[(str(instance_id), source_scene, region_label)] = (
                safe_x_pct, safe_y_pct, (image.width, image.height))
        except Exception:
            pass
        self._record_telemetry_event(
            instance_id, "verified_tap", step_name=region_label,
            scene_before=source_scene, scene_after=_inspection_scene(after),
            duration_ms=max(0, int((self._clock() - tap_started) * 1000)),
            detail={"success": True, "expected_scene": expected_v4_scene,
                    "anchor_cache_verified": bool(
                        region.get("_anchor_cache_verified")),
                    "post_tap_wait": after.get("post_tap_wait"),
                    "matched": bool(v4_transition.get("matched")),
                    "changed": bool(changed),
                    "method": method_choice.get("method"),
                    "routine_label": routine_label},
        )
        return after

    @staticmethod
    def _navigation_state(inspection: dict) -> str:
        from .vision_verifier import classify_screen_state
        return classify_screen_state(inspection)

    def _teach_advisory_query(self, label: str, ocr_labels=None) -> dict:
        """Advisory Teach Mode query for the navigation path.

        Never tap authority: candidates only hint where a control was
        taught; callers must corroborate on the current frame (OCR /
        template) before any tap and verify the transition after.
        Spend-like labels are filtered inside the consumer.
        """
        try:
            from .ui_brain import brain

            return brain.teach_anchors(
                str(label or ""), ocr_labels=list(ocr_labels or []))
        except Exception:
            return {"label": str(label or ""), "candidates": [],
                    "advisory_only": True, "tap_authority": False}

    def navigate_to_screen(
        self, instance_id: str, routine_label: str, adb_path: str, adb_serial: str,
        destination: str, taps: list[dict], stop_event: threading.Event | None = None,
        *, max_transitions: int = 8,
    ) -> dict:
        """Navigate by verified visual states, dismissing only safe blocking overlays."""
        routes = {
            ("Main Nest", "More Drawer Open"): ("More",),
            ("More Drawer Open", "Settings"): ("Settings",),
            ("Settings", "Account"): ("Account",),
            ("Account", "Character List"): ("Switch Character", "Character Management", "Character List"),
            ("Main Nest", "Daily Quests"): ("Quests", "Daily Quests"),
            ("Main Nest", "World Map"): ("World Map", "Map", "Gather"),
            ("World Map", "Daily Quests"): ("Quests", "Daily Quests"),
        }
        target = str(destination or "").strip()
        if not target:
            raise ValueError("A destination screen state is required.")
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        for transition in range(max(1, min(8, int(max_transitions)))):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Screen navigation stopped by operator.")
            state = self._navigation_state(inspection)
            if state == target:
                return inspection
            if state == "Popup Overlay":
                before = inspection.get("fingerprint")
                inspection = self._intercept_v4_popup(
                    instance_id, routine_label, adb_path, adb_serial, inspection, taps=taps,
                )
                if inspection.get("fingerprint") == before:
                    raise RuntimeError(
                        "Screen navigation is blocked by a popup without a verified harmless Close/Back control; "
                        "purchase, confirmation, and unknown overlays are never auto-accepted."
                    )
                continue
            labels = routes.get((state, target))
            if not labels:
                raise RuntimeError(
                    f"No safe visual navigation edge from {state!r} to {target!r}; "
                    f"transition {transition + 1}/{max_transitions}."
                )
            region = self._best_region(inspection, labels)
            if region is None:
                # AutoHarvester exposes individual OCR word boxes in regions and
                # raw_regions. Retry exact phrase matching without guessing a point.
                from .vision_verifier import ocr_target_candidates
                candidates = []
                for label in labels:
                    candidates.extend(ocr_target_candidates(
                        inspection.get("regions") or [], label,
                        raw_regions=inspection.get("raw_regions") or [],
                    ))
                if len(candidates) == 1:
                    region = candidates[0]
                elif len(candidates) > 1:
                    raise RuntimeError(
                        f"Ambiguous OCR navigation target for {target!r}; "
                        f"found {len(candidates)} verified candidates."
                    )
            if region is None:
                hint = ""
                ocr_labels = [str(r.get("label") or r.get("text") or "")
                              for r in inspection.get("regions") or []
                              if isinstance(r, dict)]
                for label in labels:
                    advisory = self._teach_advisory_query(label, ocr_labels)
                    candidates = advisory.get("candidates") or []
                    if candidates and not advisory.get("tap_authority"):
                        cand = candidates[0]
                        hint = (f" Teach advisory (no tap authority): "
                                f"{cand.get('label')!r} was taught at "
                                f"x_pct={cand.get('x_pct')}, "
                                f"y_pct={cand.get('y_pct')}; corroborate it "
                                "on the current frame before any tap.")
                        break
                raise RuntimeError(
                    f"Could not visually locate a safe navigation control for {state} -> {target}; "
                    "no blind coordinate tap was attempted." + hint
                )
            before = inspection.get("fingerprint")
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, region, taps, stop_event,
            )
            if inspection.get("fingerprint") == before:
                raise RuntimeError(
                    f"Navigation tap {region.get('label')!r} did not produce a verified screen transition."
                )
        final_state = self._navigation_state(inspection)
        if final_state != target:
            raise RuntimeError(
                f"Screen navigation exhausted {max_transitions} transitions: "
                f"wanted {target!r}, observed {final_state!r}."
            )
        return inspection

    def _tap_named(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        labels: tuple[str, ...],
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict | None:
        from .vision_verifier import ocr_target_candidates
        word_candidates = []
        for label in labels:
            word_candidates.extend(ocr_target_candidates(
                inspection.get("regions") or [], label,
                raw_regions=inspection.get("raw_regions") or [],
            ))
        # Prefer the actual OCR token bounds (e.g. Settings within a grouped
        # "Guide | Rank | Settings" row) over the larger line rectangle.
        if len(word_candidates) == 1:
            region = word_candidates[0]
        elif len(word_candidates) > 1:
            raise RuntimeError(
                f"Ambiguous live OCR target for {labels}: {len(word_candidates)} candidate boxes."
            )
        else:
            region = self._best_region(inspection, labels)
        if region is None:
            return None
        return self._tap_verified_region(
            instance_id, routine_label, adb_path, adb_serial,
            inspection, region, taps, stop_event,
        )

    def _safe_swipe_page(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        stop_event: threading.Event | None = None,
        *,
        points: tuple[int, int, int, int] | None = None,
        duration_ms: int = 450,
    ) -> dict | None:
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Direct execution stopped by operator.")
        image = inspection["image"]
        if points is None:
            points = safe_content_swipe(image.width, image.height, inspection.get("regions", []))
        if points is None:
            return None
        x1, y1, x2, y2 = points
        serial = str(adb_serial).strip()
        from .adb_transport import run_adb_command
        try:
            result = run_adb_command(
                adb_path, serial, ["shell", "input", "swipe", str(x1), str(y1),
                                   str(x2), str(y2), str(int(duration_ms))], timeout=8,
            )
        except OSError:
            result = run_hidden(
                [adb_path, "-s", serial, "shell", "input", "swipe",
                 str(x1), str(y1), str(x2), str(y2), str(int(duration_ms))],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, check=False,
            )
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", "replace") if isinstance(result.stderr, bytes) else str(result.stderr or "")
            stdout = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else str(result.stdout or "")
            raise RuntimeError((stderr or stdout or "ADB scroll gesture failed.").strip()[:250])
        after = self._capture_after_change(
            instance_id, adb_path, adb_serial, inspection, 2.0)
        if after["fingerprint"] == inspection["fingerprint"]:
            return None
        record_execution_log(instance_id, routine_label, "INFO",
                             "Scrolled the OCR-verified content lane to reveal more entries.")
        return after

    def _drag_verified_cells(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        source: dict,
        target: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        """Drag between two in-bounds, image-derived grid-cell centers and verify the result."""
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Direct execution stopped by operator.")
        image = inspection.get("image")
        if image is None or not hasattr(image, "width") or not hasattr(image, "height"):
            raise RuntimeError("Society Simulation drag requires a captured screen image.")
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: monetization / Diamond spend surface detected before drag.")
        self._guard_incoming_attack(instance_id, image, stop_event)

        def center(cell: dict) -> tuple[int, int]:
            try:
                x = round(float(cell["center_x"]))
                y = round(float(cell["center_y"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError("Society Simulation cell has no verified center coordinates.") from exc
            if not (0 <= x < image.width and 0 <= y < image.height):
                raise RuntimeError("Society Simulation drag target falls outside the captured screen.")
            if not cell.get("occupied") is True or not cell.get("signature"):
                raise RuntimeError("Society Simulation drag requires two verified occupied item cells.")
            return x, y

        source_x, source_y = center(source)
        target_x, target_y = center(target)
        if source_x == target_x and source_y == target_y:
            raise RuntimeError("Society Simulation drag source and target are identical.")
        serial = str(adb_serial).strip()
        if not serial:
            raise RuntimeError("Society Simulation drag requires a confirmed ADB serial.")
        result = run_hidden(
            [
                adb_path, "-s", serial, "shell", "input", "swipe",
                str(source_x), str(source_y), str(target_x), str(target_y), "450",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
            creationflags=self._quiet_flags(),
        )
        if result.returncode != 0:
            raise RuntimeError(
                (result.stderr or result.stdout or "ADB Society Simulation drag failed.").strip()[:250]
            )
        after = self._capture_after_change(
            instance_id, adb_path, adb_serial, inspection, 2.5)
        if after.get("fingerprint") == inspection.get("fingerprint"):
            raise RuntimeError(
                "Society Simulation board did not change after the verified merge gesture; stopping."
            )
        taps.append({
            "label": "Society Simulation Merge",
            "gesture": "drag",
            "source": {"x": source_x, "y": source_y},
            "target": {"x": target_x, "y": target_y},
            "source_signature": str(source.get("signature")),
            "target_signature": str(target.get("signature")),
        })
        self._record_brain_transition(
            instance_id, inspection, after, "Society Simulation Merge",
        )
        record_execution_log(
            instance_id, routine_label, "INFO",
            f"Dragged matching adjacent board items from ({source_x},{source_y}) to ({target_x},{target_y}); screen transition verified.",
        )
        return after

    def _open_building_drawer(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        if re.search(r"Commander\s+Info", str(inspection.get("text") or ""), re.IGNORECASE):
            self._exit_commander_info(instance_id, adb_path, adb_serial, stop_event)
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        image = inspection["image"]
        if building_drawer_visible(image.width, image.height, inspection.get("regions", [])):
            return inspection
        def _opener(frame):
            # Never the building/construction queue indicator (left rail
            # queue n/n): tapping it opens the queue panel, strands the
            # routine, and recovery closed the game (Beard, 2026-12-25).
            # Only the Build drawer opener itself is a valid target.
            found = self._best_region(frame, (
                "Building", "Buildings", "Build", "Construction"))
            if found is not None and self._in_commander_avatar_zone(frame, found):
                return None
            return found
        opener = _opener(inspection)
        if opener is None:
            # Drawer opener missing on the HUD (Snail/Peanut/Daisy/Building,
            # 2026-12-24): one fresh recapture, then the OCR More drawer,
            # then look again. Never a blind coordinate, never avatar zone.
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            image = inspection["image"]
            if building_drawer_visible(image.width, image.height, inspection.get("regions", [])):
                return inspection
            opener = _opener(inspection)
        if opener is None:
            more = self._best_region(inspection, ("More",))
            if more is not None and not self._in_commander_avatar_zone(inspection, more):
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, more, taps, stop_event)
                if re.search(r"Commander\s+Info", str(inspection.get("text") or ""), re.I):
                    raise RuntimeError(
                        "[building_drawer_wrong_destination_commander_info] "
                        f"{routine_label}: More landed on Commander Info; stopped.")
                image = inspection["image"]
                if building_drawer_visible(image.width, image.height, inspection.get("regions", [])):
                    return inspection
                opener = _opener(inspection)
        if opener is None:
            opener = building_go_region(image.width, image.height, inspection.get("regions", []), "Queen")
        if opener is None:
            observed = ", ".join(str(r.get("label") or "") for r in
                                 (inspection.get("regions") or [])[:10]
                                 if isinstance(r, dict) and r.get("label"))
            raise RuntimeError(
                "[building_drawer_opener_not_found] No OCR-confirmed "
                "Building / Construction drawer opener was visible "
                f"after recapture + More; observed [{observed}]. No blind tap.")
        after = self._tap_verified_region(
            instance_id, routine_label, adb_path, adb_serial,
            inspection, opener, taps, stop_event,
        )
        if re.search(r"Commander\s+Info", str(after.get("text") or ""), re.I):
            raise RuntimeError(
                "[building_drawer_wrong_destination_commander_info] "
                f"{routine_label}: drawer opener landed on Commander Info; stopped.")
        if not building_drawer_visible(after["image"].width, after["image"].height, after.get("regions", [])):
            raise RuntimeError(
                "[building_drawer_destination_unverified] Building drawer "
                "did not expose an OCR-confirmed building name and Go row.")
        return after

    def _search_world_map_target(
        self, instance_id: str, routine_key: str, options: dict,
        adb_path: str, adb_serial: str, taps: list[dict], stop_event=None,
    ) -> dict | None:
        """Use the built-in Q/Magnifying Glass map search before fallback panning."""
        routine = CATALOG[routine_key][0]
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        opener = self._best_region(inspection, ("Magnifying Glass", "Q", "Search Bar"))
        if opener is None:
            map_entry = self._best_region(inspection, ("World Map", "Map"))
            if map_entry is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection, map_entry, taps, stop_event,
                )
                opener = self._best_region(inspection, ("Magnifying Glass", "Q", "Search Bar"))
        if opener is None:
            return None
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection, opener, taps, stop_event,
        )

        def fallback_to_map() -> None:
            close = self._best_region(inspection, ("Close X", "Back"))
            if close is not None:
                self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection, close, taps, stop_event,
                )
            return None

        target_key = None
        if routine_key == "hunt_predator":
            target_region = self._best_region(inspection, ("Predator Nest", "Predator"))
            target_key = "Predator Nest"
        else:
            target_key = next(
                (name for name, key in (
                    ("Food", "resource_food_enabled"),
                    ("Leaf", "resource_leaf_enabled"),
                    ("Water", "resource_water_enabled"),
                    ("Fungus", "resource_fungus_enabled"),
                ) if options.get(key) is True),
                None,
            )
            if target_key is None:
                return fallback_to_map()
            target_region = self._best_region(inspection, (target_key,))
        if target_region is None:
            return fallback_to_map()
        target_key = str(target_region.get("label") or target_key)
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection, target_region, taps, stop_event,
        )
        desired_level = int(options.get("predator_level", 1) if routine_key == "hunt_predator"
                             else options.get("preferred_tile_level", 1))
        level_match = re.search(r"\b(?:Level|Lv\.?)\s*[:#]?\s*(1[0-9]|[1-9]|[2-4][0-9]|50)\b",
                                str(inspection.get("text") or ""), re.IGNORECASE)
        if level_match is None:
            return fallback_to_map()
        current_level = int(level_match.group(1))
        for _ in range(50):
            if current_level == desired_level:
                break
            direction = "+" if current_level < desired_level else "-"
            control = self._best_region(inspection, (direction, "Plus" if direction == "+" else "Minus"))
            if control is None:
                return fallback_to_map()
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, control, taps, stop_event,
            )
            next_match = re.search(r"\b(?:Level|Lv\.?)\s*[:#]?\s*(1[0-9]|[1-9]|[2-4][0-9]|50)\b",
                                   str(inspection.get("text") or ""), re.IGNORECASE)
            if next_match is None:
                return fallback_to_map()
            next_level = int(next_match.group(1))
            if next_level == current_level:
                return fallback_to_map()
            current_level = next_level
        if current_level != desired_level:
            return fallback_to_map()
        search_button = self._best_region(inspection, ("Search",))
        if search_button is None or not self._green_button_region(inspection, search_button):
            return fallback_to_map()
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection, search_button, taps, stop_event,
        )
        record_execution_log(instance_id, routine, "SUCCESS",
            f"Built-in World Map Search selected {target_key} at Level {desired_level}.")
        return inspection

    def _navigate_to_building(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        building: str,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        # Direct nameplate: Snail/Peanut/Daisy sit on the nest; the drawer
        # opener often is not OCR-visible, so routines did nothing at all
        # (live 2026-12-24). Tap the exact OCR building label when seen
        # outside the Commander avatar zone; transition-verified.
        aliases0 = BUILDING_NAME_ALIASES.get(building, (building,))
        direct = self._best_region(inspection, tuple(aliases0))
        if direct is not None and not self._in_commander_avatar_zone(inspection, direct):
            after_direct = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, direct, taps, stop_event,
            )
            if re.search(r"Commander\s+Info", str(after_direct.get("text") or ""), re.I):
                raise RuntimeError(
                    "[building_wrong_destination_commander_info] "
                    f"{routine_label}: {building} nameplate tap landed on "
                    "Commander Info; stopped without further taps.")
            return after_direct
        inspection = self._open_building_drawer(
            instance_id, routine_label, adb_path, adb_serial,
            inspection, taps, stop_event,
        )
        aliases=BUILDING_NAME_ALIASES.get(building,(building,))
        region=None
        matched_name=None
        for building_name in aliases:
            region=building_go_region(
                inspection["image"].width,inspection["image"].height,
                inspection.get("regions",[]),building_name,
            )
            if region is not None:
                matched_name=building_name
                break
        if region is None:
            raise RuntimeError(
                "[building_drawer_target_not_found] No exact building alias "
                f"for '{building}' plus same-row Go pair was verified."
            )
        after=self._tap_verified_region(
            instance_id,routine_label,adb_path,adb_serial,
            inspection,region,taps,stop_event,
        )
        if re.search(r"Commander\s+Info", str(after.get("text") or ""), re.I):
            raise RuntimeError(
                "[building_wrong_destination_commander_info] "
                f"{routine_label}: {building} Go tap landed on Commander Info.")
        if matched_name and matched_name!=building:
            record_execution_log(
                instance_id,routine_label,"INFO",
                f"Matched alternate in-game building label '{matched_name}' for {building}.",
            )
        return after

    def _return_via_ocr(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        after = self._tap_named(
            instance_id, routine_label, adb_path, adb_serial,
            inspection, ("Back", "Close X"), taps, stop_event,
        )
        if after is None:
            raise RuntimeError("No OCR-confirmed Back / Close X was visible; refusing an unverified return action.")
        return after

    # Scenes that can carry "Daily Quest" OCR behind/inside them but are
    # never the Daily Quest page itself (Beard of Oz run, 2026-12-25:
    # monetization overlay / left drawer exited as a clean no-op pass).
    _DAILY_QUEST_BLOCKED_SCENES = frozenset({
        "monetization_overlay", "modal_dialog", "popup_dialog",
        "popup", "modal_open", "left_drawer_open", "system_dialog",
        "reconnect_or_loading", "commander_info", "gift_center",
    })

    def _daily_quest_observed(self, inspection: dict) -> str:
        labels = [str(item.get("label") or "")
                  for item in inspection.get("regions", [])
                  if isinstance(item, dict) and item.get("label")]
        return (f"scene={_inspection_scene(inspection)}; OCR: "
                + ", ".join(labels[:12]))

    def _daily_quest_page_proof(self, inspection: dict) -> dict:
        """Destination proof for the Daily Quest page.

        "Daily Quest" text alone proves nothing: it appears on the Quest
        tab list, behind monetization overlays, and in the left drawer.
        Proof needs a non-blocked scene plus page structure -- a same-row
        task+Go pair, a milestone Claim pair, or the header together with
        a task row / activity points / completed row.
        """
        scene = _inspection_scene(inspection)
        parked = bool((inspection.get("popup_interrupter") or {}).get("parked"))
        text = str(inspection.get("text") or "")
        regions = inspection.get("regions", [])
        image = inspection.get("image")
        header = bool(
            self._has_label(inspection, ("Daily Quest",))
            or re.search(r"daily\s+quest", text, re.IGNORECASE))
        go_row = milestone = False
        if image is not None:
            go_row = any(
                daily_quest_go_region(image.width, image.height, regions, item)
                is not None
                for item in daily_quest_tasks_to_run({}))
            milestone = any(
                milestone_claim_region(image.width, image.height, regions, points)
                is not None
                for points in DAILY_QUEST_MILESTONES)
        label_text = " ".join(
            str(item.get("label") or "") for item in regions
            if isinstance(item, dict)).casefold()
        haystack = f"{text.casefold()} {label_text}"
        task_row = any(
            alias.casefold() in haystack
            for item in daily_quest_tasks_to_run({})
            for alias in (item.get("aliases") or (item["label"],)))
        points = bool(re.search(r"\b\d{1,3}\s*/\s*150\b", text)
                      or "activity points" in haystack)
        completed = "completed" in haystack
        evidences = [name for name, present in (
            ("header", header), ("go_row", go_row),
            ("milestone_claim", milestone), ("task_row", task_row),
            ("activity_points", points), ("completed_row", completed),
        ) if present]
        blocked = scene in self._DAILY_QUEST_BLOCKED_SCENES or parked
        proven = bool(not blocked and (
            go_row or milestone
            or (header and (task_row or points or completed))))
        return {"proven": proven, "scene": scene, "blocked": blocked,
                "parked": parked, "evidences": evidences,
                "completed_evidence": bool(
                    completed and (task_row or re.search(
                        r"\b150\s*/\s*150\b", text)))}

    def _daily_quest_page_visible(self, inspection: dict) -> bool:
        return bool(self._daily_quest_page_proof(inspection)["proven"])

    def _daily_quest_android_back(
        self, instance_id: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict],
    ) -> dict:
        """One Android Back keyevent -- the only drawer/offer dismissal
        besides a visual top-right X.  Never a labeled purchase button."""
        from .adb_transport import run_adb_command
        serial = (str(adb_serial).strip() if isinstance(adb_serial, str)
                  else f"127.0.0.1:{int(adb_serial)}")
        result = run_adb_command(
            adb_path, serial, ["shell", "input", "keyevent", "4"], timeout=8)
        if getattr(result, "returncode", 1):
            raise RuntimeError(
                "[daily_quest_overlay_blocked] Android Back keyevent "
                "failed while clearing a Daily Quest blocker; no purchase "
                "control was tapped.")
        taps.append({"label": "Android Back", "daily_quest_blocker": True})
        self._invalidate_perception(instance_id)
        return self._capture_inspection(instance_id, adb_path, adb_serial)

    def _clear_daily_quest_blocker(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        """Dismiss an overlay/drawer blocking Daily Quest, safely.

        Offer/monetization surfaces go through the global popup
        interrupter (visual top-right X or Android Back only, never a
        purchase/confirm control).  A plain left drawer or an unclassified
        spend surface gets Android Back only.  Anything that cannot be
        cleared is a named [daily_quest_overlay_blocked] transient
        failure -- never a no-op success.
        """
        from .popup_interrupter import NONE, PopupBlockedError, classify_popup
        routine_label = CATALOG["daily_quest"][0]
        for _attempt in range(3):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Daily Quest execution stopped by operator.")
            if self._daily_quest_page_proof(inspection)["proven"]:
                return inspection
            scene = _inspection_scene(inspection)
            parked = bool(
                (inspection.get("popup_interrupter") or {}).get("parked"))
            popup_class = classify_popup(inspection)
            if popup_class != NONE or parked:
                try:
                    inspection = self._intercept_v4_popup(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, expected_scene="daily_quest", taps=taps)
                except PopupBlockedError as exc:
                    raise RuntimeError(
                        "[daily_quest_overlay_blocked] Popup interrupter "
                        f"parked a {exc.popup_class} popup blocking Daily "
                        f"Quest (expected a visual close X or Android Back "
                        f"to clear it; observed "
                        f"{self._daily_quest_observed(inspection)}). "
                        "No purchase control was tapped; retry later."
                    ) from exc
                continue
            # NEVER Android Back at nest HUD / unknown scene: Back there
            # raises "Would you like to exit the game?" (Beard of Oz
            # 2026-12-25; HUD "First Top-up" launcher copy tripped the
            # diamond-prompt detector on an unknown-scene HUD frame).
            # Back is allowed only from a proven drawer or quest page.
            if scene == "left_drawer_open" or (
                    scene in {"quest_menu", "daily_quest"}
                    and has_diamond_purchase_prompt(
                        str(inspection.get("text") or ""))):
                # Spend surface on an entry scene.  A legitimate Go
                # destination (shop/alliance/building) may carry price
                # text; it is left to the caller's shop/destination
                # proof, never backed out of here.
                inspection = self._daily_quest_android_back(
                    instance_id, adb_path, adb_serial, inspection, taps)
                continue
            return inspection
        if (classify_popup(inspection) != NONE
                or _inspection_scene(inspection)
                in self._DAILY_QUEST_BLOCKED_SCENES):
            raise RuntimeError(
                "[daily_quest_overlay_blocked] Daily Quest blocker did "
                "not clear after safe dismissal attempts (expected the "
                "Daily Quest page or nest HUD; observed "
                f"{self._daily_quest_observed(inspection)}). "
                "No purchase control was tapped; retry later.")
        return inspection

    def _ensure_daily_quest_page(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        routine_label = CATALOG["daily_quest"][0]
        for _attempt in range(2):
            inspection = self._clear_daily_quest_blocker(
                instance_id, adb_path, adb_serial, inspection, taps, stop_event)
            if self._daily_quest_page_visible(inspection):
                return inspection
            # Already on the Quest menu (e.g. Back from a Go destination):
            # the Daily Quest tab alone is not the page, tap it directly.
            daily_region = self._best_region(inspection, ("Daily Quest",))
            if daily_region is not None and _inspection_scene(
                    inspection) != "nest_overview":
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, daily_region, taps, stop_event,
                    expected_screen_state="daily_quest",
                )
                inspection = self._clear_daily_quest_blocker(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, stop_event)
                proof = self._daily_quest_page_proof(inspection)
                if not proof["proven"]:
                    raise RuntimeError(
                        "[daily_quest_destination_unverified] Daily Quest "
                        "tab was tapped but the Daily Quest page was not "
                        "proven (expected Daily Quest header plus task/Go, "
                        "milestone, or activity-points evidence; observed "
                        f"{self._daily_quest_observed(inspection)}; "
                        f"evidences={proof['evidences']}).")
                return inspection
            quest_region = self._best_region(inspection, ("Quests", "Quest"))
            if quest_region is None and not str(
                    inspection.get("text") or "").strip():
                # Empty OCR on a live HUD frame (2026-12-25 failure
                # screenshot: Quests label plainly visible, OCR text
                # empty, scene unknown).  Invalidate the perception
                # cache and recapture fresh; never tap blind, never Back.
                for _retry in range(2):
                    self._invalidate_perception(instance_id)
                    inspection = self._capture_inspection(
                        instance_id, adb_path, adb_serial)
                    inspection = self._clear_daily_quest_blocker(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, stop_event)
                    if self._daily_quest_page_visible(inspection):
                        return inspection
                    quest_region = self._best_region(
                        inspection, ("Quests", "Quest"))
                    if quest_region is not None or str(
                            inspection.get("text") or "").strip():
                        break
            if quest_region is None:
                raise RuntimeError(
                    "[daily_quest_entry_not_found] Quests HUD control was "
                    "not OCR-confirmed after clearing blockers (expected "
                    "Quests on the nest HUD or the Daily Quest tab; "
                    f"observed {self._daily_quest_observed(inspection)}). "
                    "No tap was issued.")
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, quest_region, taps, stop_event,
                expected_screen_state="nest_hud",
            )
        inspection = self._clear_daily_quest_blocker(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event)
        if self._daily_quest_page_visible(inspection):
            return inspection
        raise RuntimeError(
            "[daily_quest_destination_unverified] Quest menu opened but "
            "the Daily Quest page was not proven (expected Daily Quest "
            f"tab/page; observed {self._daily_quest_observed(inspection)}).")

    def _daily_quest_return_to_hud(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> tuple[dict, bool]:
        """Quest page -> verified Nest HUD, or (frame, False).

        Beard of Oz 2026-12-25: Daily Quest stranded on the Quest
        page and HUD recovery was unverified -- the exit path hunted
        an OCR "Back" label, but the in-game back control is an
        unlabeled arrow, so nothing was tapped.  From a *proven*
        Daily Quest / quest-menu page one Android Back is the safe
        exit (manual capture: back arrow -> home, diamonds
        unchanged); Back is never pressed on the HUD or an unknown
        screen, where it raises the exit-game prompt.  Blocked
        surfaces go through the safe blocker dismissal first.
        """
        from .routine_isolation import classify_recovery
        routine_label = CATALOG["daily_quest"][0]
        for _attempt in range(3):
            if classify_recovery(inspection)["screen"] == "nest_hud":
                return inspection, True
            scene = _inspection_scene(inspection)
            if scene in self._DAILY_QUEST_BLOCKED_SCENES:
                try:
                    inspection = self._clear_daily_quest_blocker(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, stop_event)
                except RuntimeError:
                    break
                continue
            # An OCR-proven Back / Close X control wins when present;
            # live, the back arrow is unlabeled, so a proven quest
            # page falls back to one Android Back.  Unknown screens
            # get zero taps and report unverified.
            close_region = self._best_region(inspection, ("Back", "Close X"))
            if close_region is not None:
                try:
                    inspection = self._tap_verified_region(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, close_region, taps, stop_event)
                except RuntimeError:
                    break
                continue
            if self._daily_quest_page_visible(inspection) or (
                    scene in {"quest_menu", "daily_quest"}
                    and self._has_label(
                        inspection, ("Daily Quest", "Main Quest"))):
                try:
                    inspection = self._daily_quest_android_back(
                        instance_id, adb_path, adb_serial, inspection, taps)
                except RuntimeError:
                    break
                continue
            break
        return inspection, (
            classify_recovery(inspection)["screen"] == "nest_hud")

    def _claim_daily_milestones(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        claimed: list[int],
        stop_event: threading.Event | None = None,
    ) -> dict:
        routine_label = CATALOG["daily_quest"][0]
        for points in DAILY_QUEST_MILESTONES:
            if points in claimed:
                continue
            region = milestone_claim_region(
                inspection["image"].width, inspection["image"].height,
                inspection.get("regions", []), points,
            )
            if region is None:
                continue
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, region, taps, stop_event,
                expected_screen_state="daily_quest",
            )
            claimed.append(points)
            record_execution_log(
                instance_id, routine_label, "SUCCESS",
                f"Claimed the unlocked {points}-point Daily Quest milestone chest.",
            )
            # A reward toast can temporarily hide the Daily Quest header. Keep
            # going only when either the active page or its objective rows are visible.
            page_visible = self._daily_quest_page_visible(inspection)
            if not page_visible:
                close_region = self._best_region(inspection, ("Back", "Close X"))
                if close_region is not None:
                    inspection = self._tap_verified_region(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, close_region, taps, stop_event,
                    )
                if not self._daily_quest_page_visible(inspection):
                    # Reward modal without an OCR Back/Close X: safe
                    # popup dismissal only (exact close / Android Back).
                    inspection = self._clear_daily_quest_blocker(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, stop_event)
                if not self._daily_quest_page_visible(inspection):
                    raise RuntimeError(
                        "[daily_quest_destination_unverified] Claimed "
                        f"{points}-point chest, but the Daily Quest page "
                        "could not be re-proven after closing the milestone "
                        f"reward (observed "
                        f"{self._daily_quest_observed(inspection)}).")
        return inspection

    def _claim_daily_quest_gold_claims(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        claimed_points: set,
        stop_event: threading.Event | None = None,
        max_claims: int = 12,
    ) -> tuple[dict, int]:
        """Claim gold/active "Claim" buttons on the Daily Quest page.

        This is the former duplicate card's whole job, now part of the
        single Daily Quest routine.  Only an exact Claim control that
        reads gold/active is tapped (grey/locked claims and the point
        milestone chests are excluded here; chests are claimed by
        _claim_daily_milestones only when unlocked).  Each point is
        tapped at most once per run.
        """
        from .template_matcher import button_is_gold_active
        routine_label = CATALOG["daily_quest"][0]
        claimed = 0
        for _ in range(max_claims):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Daily Quest execution stopped by operator.")
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                break
            image = inspection["image"]
            region = None
            for candidate in daily_quest_gold_claim_regions(
                    image.width, image.height,
                    inspection.get("regions", [])):
                point = (round((int(candidate.get("left", 0))
                                + int(candidate.get("width", 0)) / 2) / 12),
                         round((int(candidate.get("top", 0))
                                + int(candidate.get("height", 0)) / 2) / 12))
                if point in claimed_points:
                    continue
                box = (int(candidate.get("left", 0)),
                       int(candidate.get("top", 0)),
                       int(candidate.get("left", 0))
                       + int(candidate.get("width", 0)),
                       int(candidate.get("top", 0))
                       + int(candidate.get("height", 0)))
                if button_is_gold_active(image, box):
                    region = candidate
                    claimed_points.add(point)
                    break
            if region is None:
                break
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, region, taps, stop_event,
                expected_screen_state="daily_quest",
                require_transition=False,
            )
            claimed += 1
            record_execution_log(
                instance_id, routine_label, "SUCCESS",
                "Claimed a gold Daily Quest Claim button.")
            if not self._daily_quest_page_visible(inspection):
                inspection = self._ensure_daily_quest_page(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, stop_event)
        return inspection, claimed

    def _claim_free_token_shop_items(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
        max_items: int = 8,
    ) -> tuple[dict, int]:
        claimed = 0
        for _ in range(max_items):
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: Diamond spend prompt detected in a shop; no shop item was purchased.")
            region = free_token_claim_region(
                inspection["image"].width, inspection["image"].height,
                inspection.get("regions", []),
            )
            if region is None:
                break
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, region, taps, stop_event,
            )
            claimed += 1
        return inspection, claimed

    def _complete_alliance_tech_donation(
        self,
        instance_id: str,
        routine_label: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
        *,
        max_donations: int = 10,
    ) -> tuple[dict, dict]:
        """Donate on the Alliance Tech screen after a Daily Quest Go jump.

        Live failure 2026-12-24 13:14: Go clicked Alliance (hub) and the
        task counted as visited -- Alliance Tech was never opened and no
        donation happened. Contract now, fail closed at every step:
        Alliance hub proof -> exact Alliance Tech tile tap -> Alliance
        Tech destination proof (>=2 evidences, hub tile alone never
        counts) -> exact safe Donate tap (resource contribution only;
        diamond/gem/cash markers reject) -> per-tap outcome evidence
        (donated/contribution/counter/limit), up to the quest's 10x.
        Already-done (limit/already donated) is a verified no-op.
        Every failure raises a named [alliance_tech_*] code, which the
        execute() funnel auto-labels with scene/expected/observed/OCR.
        Level-agnostic: no queen/tech level or node cost is assumed.
        """
        def _observed(frame: dict) -> str:
            labels = [str(item.get("label") or "")
                      for item in frame.get("regions", [])
                      if isinstance(item, dict) and item.get("label")]
            return (f"scene={_inspection_scene(frame)}; OCR: "
                    + ", ".join(labels[:12]))

        def _proof(frame: dict) -> dict:
            return alliance_tech_screen_proof(
                str(frame.get("text") or ""), frame.get("regions", []))

        proof = _proof(inspection)
        if not proof["proven"]:
            hub = alliance_hub_proof(
                str(inspection.get("text") or ""),
                inspection.get("regions", []))
            if not hub["proven"] and _is_nest_hud_scene(
                    _inspection_scene(inspection)):
                # Bundle 2026-12-24: Alliance tap (726,1577) expected
                # alliance, actual nest_overview -- Go tap missed and
                # the routine stayed home. Recover once via the exact
                # OCR Alliance bottom-nav control, then re-prove hub.
                nav = self._best_region(inspection, ("Alliance",))
                if nav is not None:
                    inspection = self._tap_verified_region(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, nav, taps, stop_event,
                        require_transition=False)
                    proof = _proof(inspection)
                    hub = alliance_hub_proof(
                        str(inspection.get("text") or ""),
                        inspection.get("regions", []))
            if not proof["proven"] and not hub["proven"]:
                raise RuntimeError(
                    "[alliance_tech_destination_unverified] Daily Quest Go "
                    "for Donate for alliance tech did not land on the "
                    "Alliance hub or Alliance Tech screen (expected "
                    "Alliance Tech screen with Recommended/Donate; "
                    f"observed {_observed(inspection)}). No tap was issued.")
            if proof["proven"]:
                region = None
            else:
                region = self._best_region(inspection, ("Alliance Tech",))
            if region is None and not proof["proven"]:
                raise RuntimeError(
                    "[alliance_tech_entry_not_found] Alliance hub is open "
                    "but the Alliance Tech tile was not OCR-confirmed "
                    "(expected Alliance Tech tile; observed "
                    f"{_observed(inspection)}). No blind tap was issued.")
            if region is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, region, taps, stop_event,
                )
            proof = _proof(inspection)
            if not proof["proven"]:
                inspection = self._wait_destination(
                    instance_id, adb_path, adb_serial, inspection,
                    lambda frame: _proof(frame)["proven"],
                    timeout=4.0, description="alliance_tech_destination",
                    stop_event=stop_event)
                proof = _proof(inspection)
            if not proof["proven"]:
                raise RuntimeError(
                    "[alliance_tech_destination_unverified] Alliance Tech "
                    "tile was tapped but the Alliance Tech screen was not "
                    "proven (expected Alliance Tech title plus "
                    "Recommended/Donate/contribution evidence, or "
                    "War+Construction tabs with Food+Water resource pair; "
                    f"observed {_observed(inspection)}). "
                    "Donation was not attempted.")
        # Recommended tab / HOT node only when no donate control is
        # visible yet and the daily limit is not already reached
        # (verified no-op: tapping on a limit-reached screen is
        # wasted motion). Manual capture: the tech tree's HOT node
        # opens the detail modal with the paired Donate buttons;
        # there is no Recommended tab on that screen.
        if alliance_tech_donate_region(inspection.get("regions", [])) is None \
                and not alliance_tech_already_done(
                    str(inspection.get("text") or ""),
                    inspection.get("regions", [])):
            recommended = self._best_region(
                inspection, ("Recommended", "HOT"))
            if recommended is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, recommended, taps, stop_event,
                )
                if not _proof(inspection)["proven"]:
                    inspection = self._wait_destination(
                        instance_id, adb_path, adb_serial, inspection,
                        lambda frame: _proof(frame)["proven"],
                        timeout=4.0,
                        description="alliance_tech_recommended_destination",
                        stop_event=stop_event)
                proof = _proof(inspection)
                if not proof["proven"]:
                    raise RuntimeError(
                        "[alliance_tech_destination_unverified] Recommended/HOT "
                        "tap left the proven Alliance Tech screen (expected "
                        "Alliance Tech screen; observed "
                        f"{_observed(inspection)}). "
                        "Donation was not attempted.")
        donations = 0
        outcome_evidences: list[str] = []
        already_done = alliance_tech_already_done(
            str(inspection.get("text") or ""), inspection.get("regions", []))
        while donations < max(1, int(max_donations)):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Daily Quest execution stopped by operator.")
            text = str(inspection.get("text") or "")
            if has_diamond_purchase_prompt(text):
                raise RuntimeError(
                    "[alliance_tech_diamond_blocked] HARD BLOCK: Diamond "
                    "spend prompt on the Alliance Tech screen; no donation "
                    "tap was issued beyond the intended resource donation.")
            region = alliance_tech_donate_region(
                inspection.get("regions", []))
            if region is None:
                if donations:
                    break
                if already_done:
                    break
                raise RuntimeError(
                    "[alliance_tech_donate_not_found] Alliance Tech screen "
                    "is proven but no exact safe Donate/Contribute control "
                    "was OCR-confirmed (expected Donate control; observed "
                    f"{_observed(inspection)}). No blind tap was issued.")
            before_text = text
            # Same-scene tap: counter/toast change is the proof, checked
            # as outcome evidence below -- not a scene transition.
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, region, taps, stop_event,
                require_transition=False,
            )
            after_text = str(inspection.get("text") or "")
            if re.search(r"not enough|insufficient|lack of|no resources",
                         after_text, re.IGNORECASE):
                raise RuntimeError(
                    "[alliance_tech_insufficient_resources] Alliance Tech "
                    "donation was refused for insufficient resources "
                    f"(observed {_observed(inspection)}).")
            outcome = alliance_tech_donation_outcome(
                before_text, after_text, inspection.get("regions", []))
            if not outcome["proven"]:
                inspection = self._wait_destination(
                    instance_id, adb_path, adb_serial, inspection,
                    lambda frame: alliance_tech_donation_outcome(
                        before_text, str(frame.get("text") or ""),
                        frame.get("regions", []))["proven"],
                    timeout=3.0, description="alliance_tech_outcome",
                    stop_event=stop_event)
                outcome = alliance_tech_donation_outcome(
                    before_text, str(inspection.get("text") or ""),
                    inspection.get("regions", []))
            if not outcome["proven"]:
                raise RuntimeError(
                    "[alliance_tech_donation_unverified] Donate was tapped "
                    "on the proven Alliance Tech screen but no donation "
                    "outcome evidence appeared (expected donated / "
                    "contribution / counter increase / limit; observed "
                    f"{_observed(inspection)}).")
            donations += 1
            outcome_evidences.extend(outcome["evidences"])
            already_done = alliance_tech_already_done(
                str(inspection.get("text") or ""),
                inspection.get("regions", []))
            if already_done:
                break
            if not _proof(inspection)["proven"]:
                # Donation proven, then the screen moved (reward page):
                # stop rather than tapping on an unproven surface.
                break
        result = {
            "donations": donations,
            "already_done": bool(already_done and donations == 0),
            "destination_proof": proof,
            "outcome_evidence": sorted(set(outcome_evidences)),
        }
        record_execution_log(
            instance_id, routine_label, "SUCCESS",
            "Alliance Tech donation verified: "
            f"{donations} donation(s)"
            + ("; already done / limit reached (verified no-op)"
               if result["already_done"] else "")
            + f"; destination={proof['evidences']}; "
            f"outcome={result['outcome_evidence']}.")
        return inspection, result

    def _execute_daily_quest(
        self,
        task: dict,
        instance: dict,
        options: dict,
        stop_event: threading.Event | None,
        adb_path: str,
        adb_serial: str,
    ) -> dict:
        """Daily Quest with destination + outcome proof (2026-12-25).

        Beard of Oz run exited in <45s from a monetization overlay / left
        drawer with no destination and no action, yet reported a clean
        pass: overlay OCR contains "Daily Quest", no Go rows were found,
        every task was skipped, and "already done" plus drawer-as-nest
        made it a false success.  Contract now: blockers are dismissed
        only via visual X / Android Back (never purchase), the Daily
        Quest page must be proven, each Go tap must land somewhere that
        is not the Daily Quest page / a blocked surface, and success
        needs outcome evidence (visited / claimed / donated / verified
        completed page) plus a strict nest-overview return.  Anything
        less is a named [daily_quest_*] failure that execute()
        auto-labels -- never a no-op success.
        """
        instance_id = str(instance["id"])
        routine_label = CATALOG["daily_quest"][0]
        taps: list[dict] = []
        visited: list[str] = []
        go_destinations: list[dict] = []
        skipped: list[str] = []
        claimed_milestones: list[int] = []
        gold_claims = 0
        gold_claim_points: set = set()
        shop_items_claimed = 0
        alliance_tech_donations = 0
        alliance_tech_already_done = False
        scroll_exhausted = False
        seen_tasks: set[str] = set()
        pending = list(daily_quest_tasks_to_run(options))
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        inspection = self._ensure_daily_quest_page(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event,
        )
        destination_proof = self._daily_quest_page_proof(inspection)
        last_page_proof = destination_proof

        for _page in range(DAILY_QUEST_MAX_SCROLLS + 1):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Daily Quest execution stopped by operator.")
            # Re-prove the page every pass: a scroll/claim/return that
            # landed on an overlay or drawer is cleared or named-fails
            # here instead of being processed as the quest list.
            inspection = self._ensure_daily_quest_page(
                instance_id, adb_path, adb_serial, inspection, taps, stop_event,
            )
            last_page_proof = self._daily_quest_page_proof(inspection)
            for quest_task in pending:
                if daily_quest_row_seen(
                        inspection["image"].width,
                        inspection["image"].height,
                        inspection.get("regions", []), quest_task):
                    seen_tasks.add(quest_task["key"])
            if options.get("claim_milestone_chests", True) is True:
                inspection = self._claim_daily_milestones(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, claimed_milestones, stop_event,
                )
                last_page_proof = self._daily_quest_page_proof(inspection)
            if options.get("claim_gold_only", True) is True:
                inspection, _gold = self._claim_daily_quest_gold_claims(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, gold_claim_points, stop_event,
                )
                gold_claims += _gold
                last_page_proof = self._daily_quest_page_proof(inspection)
            found_on_page = False
            for quest_task in list(pending):
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Daily Quest execution stopped by operator.")
                region = daily_quest_go_region(
                    inspection["image"].width, inspection["image"].height,
                    inspection.get("regions", []), quest_task,
                )
                if region is None:
                    continue
                if not self._daily_quest_page_visible(inspection):
                    inspection = self._ensure_daily_quest_page(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, stop_event)
                    region = daily_quest_go_region(
                        inspection["image"].width, inspection["image"].height,
                        inspection.get("regions", []), quest_task,
                    )
                    if region is None:
                        continue
                # Buy Box is never on the enabled task catalog.  A spend
                # surface on the proven page is cleared safely or named;
                # the Go control is never tapped through it.
                if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                    inspection = self._clear_daily_quest_blocker(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, stop_event)
                    if not self._daily_quest_page_visible(inspection):
                        raise RuntimeError(
                            "[daily_quest_overlay_blocked] Spend surface "
                            "covered the Daily Quest page and safe dismissal "
                            "did not restore it (observed "
                            f"{self._daily_quest_observed(inspection)}). "
                            "No Go or purchase control was tapped.")
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, region, taps, stop_event,
                    expected_screen_state="daily_quest",
                )
                found_on_page = True
                # Go destination proof: an overlay destination is
                # dismissed (visual X / Back only); landing back on the
                # Daily Quest page means the Go tap produced no
                # destination and no action -- not a visited task.
                inspection = self._clear_daily_quest_blocker(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, stop_event)
                go_scene = _inspection_scene(inspection)
                if go_scene in self._DAILY_QUEST_BLOCKED_SCENES:
                    raise RuntimeError(
                        "[daily_quest_go_destination_unverified] Daily "
                        f"Quest Go for {quest_task['label']} landed on a "
                        "blocked surface (expected a task destination; "
                        f"observed {self._daily_quest_observed(inspection)}). "
                        "The task was not counted as visited.")
                claimed_shop = 0
                if quest_task.get("shop"):
                    inspection, claimed_shop = self._claim_free_token_shop_items(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, taps, stop_event,
                    )
                    shop_items_claimed += claimed_shop
                if quest_task.get("key") == "donate_alliance_tech":
                    # NOT navigation-only (2026-12-24 13:14 live failure:
                    # Go clicked Alliance hub, task counted visited, no
                    # Alliance Tech, no donation). Destination proof +
                    # donate tap + outcome evidence, or a named
                    # [alliance_tech_*] failure that execute() auto-labels.
                    inspection, donation = (
                        self._complete_alliance_tech_donation(
                            instance_id, routine_label, adb_path, adb_serial,
                            inspection, taps, stop_event,
                        ))
                    alliance_tech_donations += donation["donations"]
                    alliance_tech_already_done = bool(
                        alliance_tech_already_done
                        or donation["already_done"])
                elif self._daily_quest_page_visible(inspection) and not (
                        quest_task.get("shop") and claimed_shop):
                    raise RuntimeError(
                        "[daily_quest_go_destination_unverified] Daily "
                        f"Quest Go for {quest_task['label']} produced no "
                        "destination: the proven Daily Quest page is still "
                        "showing after the tap and any safe overlay "
                        "dismissal (expected a task destination scene; "
                        f"observed {self._daily_quest_observed(inspection)}). "
                        "The task was not counted as visited.")
                go_destinations.append({
                    "task": quest_task["key"], "scene": go_scene,
                    "observed": self._daily_quest_observed(inspection),
                })
                # Other Go jumps remain navigation-only. Quiz answers,
                # combat confirmations and other task completions remain untouched.
                inspection = self._return_via_ocr(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, taps, stop_event,
                )
                inspection = self._ensure_daily_quest_page(
                    instance_id, adb_path, adb_serial, inspection, taps, stop_event,
                )
                last_page_proof = self._daily_quest_page_proof(inspection)
                pending.remove(quest_task)
                visited.append(quest_task["key"])
                record_execution_log(
                    instance_id, routine_label, "SUCCESS",
                    f"Visited Daily Quest Go target: {quest_task['label']} "
                    f"(destination scene={go_scene})."
                    + (f" Claimed {claimed_shop} free/token shop item(s)." if quest_task.get("shop") else "")
                    + (f" Alliance Tech donations verified: {alliance_tech_donations}."
                       if quest_task.get("key") == "donate_alliance_tech" else ""),
                )
            if not pending:
                if options.get("claim_milestone_chests", True) is True:
                    inspection = self._claim_daily_milestones(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, claimed_milestones, stop_event,
                    )
                    last_page_proof = self._daily_quest_page_proof(inspection)
                if options.get("claim_gold_only", True) is True:
                    inspection, _gold = self._claim_daily_quest_gold_claims(
                        instance_id, adb_path, adb_serial, inspection,
                        taps, gold_claim_points, stop_event,
                    )
                    gold_claims += _gold
                    last_page_proof = self._daily_quest_page_proof(inspection)
                break
            if found_on_page:
                # Process all visible targets before scrolling, preserving the
                # current Daily Quest list position.
                continue
            # Locked option gates every milestone pass, including this
            # pre-scroll one (the in-loop passes already check it).
            if options.get("claim_milestone_chests", True) is True:
                inspection = self._claim_daily_milestones(
                    instance_id, adb_path, adb_serial, inspection,
                    taps, claimed_milestones, stop_event,
                )
                last_page_proof = self._daily_quest_page_proof(inspection)
            # Slow <=2-row step: the generic ~4-row/450ms swipe both
            # skipped rows and, fast, did not scroll this list at all
            # (manual capture 2026-12-25).
            swipe_points = daily_quest_swipe(
                inspection["image"].width, inspection["image"].height,
                inspection.get("regions", []))
            if swipe_points is None:
                scroll_exhausted = True
                break
            scrolled = self._safe_swipe_page(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, stop_event,
                points=swipe_points,
                duration_ms=DAILY_QUEST_SWIPE_DURATION_MS,
            )
            if scrolled is None:
                scroll_exhausted = True
                break
            inspection = scrolled
        else:
            scroll_exhausted = True

        for quest_task in pending:
            skipped.append(quest_task["key"])
        outcome_evidence = (
            [f"visited:{key}" for key in visited]
            + [f"milestone:{points}" for points in claimed_milestones]
            + ([f"gold_claims:{gold_claims}"] if gold_claims else [])
            + ([f"shop_items:{shop_items_claimed}"] if shop_items_claimed else [])
            + ([f"alliance_tech_donations:{alliance_tech_donations}"]
               if alliance_tech_donations else [])
            + (["alliance_tech_already_done"]
               if alliance_tech_already_done else []))
        # Verified already-done needs completed evidence on the proven
        # page after the list was exhausted -- not merely "nothing was
        # found", which is exactly how the overlay no-op passed.
        already_done = bool(
            not outcome_evidence and scroll_exhausted
            and last_page_proof.get("completed_evidence"))
        if already_done:
            outcome_evidence = ["completed_page_verified"]
        # Exit the quest menu cleanly -- even when the outcome is
        # about to fail -- so the next routine never inherits the
        # stranded Quest page (Beard of Oz 2026-12-25).  Proven-page
        # Android Back, never Back on HUD/unknown; strict verified
        # Nest HUD, the left drawer is not the nest HUD.
        inspection, returned_to_nest = self._daily_quest_return_to_hud(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event)
        if not outcome_evidence:
            raise RuntimeError(
                "[daily_quest_outcome_unverified] Daily Quest destination "
                "was proven but no outcome was: no Go target visited, no "
                "milestone/shop claim, and no completed-page evidence "
                f"after scrolling (skipped={skipped}; "
                f"seen_rows={sorted(seen_tasks)}; "
                f"returned_to_nest={returned_to_nest}; destination "
                f"evidences={destination_proof['evidences']}; observed "
                f"{self._daily_quest_observed(inspection)}). "
                "This is not counted as already done.")
        record_execution_log(
            instance_id, routine_label, "SUCCESS",
            f"Daily Quest pass finished: {len(visited)} Go target(s), "
            f"{len(claimed_milestones)} milestone chest(s), "
            f"{gold_claims} gold Claim button(s), "
            f"{shop_items_claimed} free/token shop item(s), "
            f"{len(skipped)} enabled task(s) not visible or not safely actionable."
            + (" Already done; completed page verified."
               if already_done else "")
            + f" Returned to nest HUD: {returned_to_nest}.",
        )
        return {
            "executor": "windows_adb_daily_quest",
            # Success requires destination proof, outcome evidence, and
            # the strict nest return; a stranded quest menu or drawer is
            # reported, not counted as a clean pass.
            "verified": bool(returned_to_nest and destination_proof["proven"]),
            "success": bool(returned_to_nest and destination_proof["proven"]),
            # Stranded on the Quest screen: named label, clean stop for
            # routine isolation -- never success, never poison later
            # routines (Monkey proof-integrity fix, ported to the
            # consolidated Daily Quest after PR #251 deleted the
            # duplicate gold-claim-only routine).
            "reason": (None if returned_to_nest else
                       "daily_quest_stranded_quest_screen"),
            "label": (None if returned_to_nest else
                      "daily_quest_stranded_quest_screen"),
            "already_done": already_done,
            "returned_to_nest": returned_to_nest,
            "destination_proof": destination_proof,
            "go_destinations": go_destinations,
            "outcome_evidence": outcome_evidence,
            "visited_tasks": visited,
            "skipped_tasks": skipped,
            "seen_tasks": sorted(seen_tasks),
            "milestones_claimed": claimed_milestones,
            "gold_claims": gold_claims,
            "shop_items_claimed": shop_items_claimed,
            "alliance_tech_donations": alliance_tech_donations,
            "alliance_tech_already_done": alliance_tech_already_done,
            "tap_count": len(taps),
            "action_count": len(taps),
            "taps": taps,
            "claims": gold_claims + len(claimed_milestones)
            + shop_items_claimed,
            # Only claimed when the milestone scan actually ran.
            "milestone_chests_scanned": bool(
                options.get("claim_milestone_chests", True) is True),
            "claim_scan_completed": bool(
                options.get("claim_gold_only", True) is True),
        }

    def _ensure_arena_view(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        routine_label = CATALOG["arena"][0]
        arena_labels = (*ARENA_MODES, ARENA_EXCHANGE_SHOP)
        if self._has_label(inspection, arena_labels):
            return inspection
        return self._navigate_to_building(
            instance_id, routine_label, adb_path, adb_serial,
            ROUTINE_BUILDING_ROUTES["arena"][0], taps, stop_event,
        )

    def _complete_arena_free_attempt(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        mode: str,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        routine_label = CATALOG["arena"][0]
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: Diamond spend prompt detected inside Arena.")
        action_region = arena_free_action_region(
            inspection["image"].width, inspection["image"].height,
            inspection.get("regions", []),
        )
        if action_region is None:
            raise RuntimeError(
                f"{mode}: no same-row Free + Challenge/Fight/Start control was OCR-confirmed."
            )
        after = self._tap_verified_region(
            instance_id, routine_label, adb_path, adb_serial,
            inspection, action_region, taps, stop_event,
        )
        # Arena may show an automatic battle/result screen. Only a result page
        # with an OCR-confirmed Claim control is claimed; otherwise stop if the
        # UI cannot be identified. Never repeat a Challenge on an unknown page.
        for _ in range(20):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Arena execution stopped by operator.")
            if has_diamond_purchase_prompt(str(after.get("text") or "")):
                raise RuntimeError("HARD BLOCK: Diamond spend prompt detected after an Arena attempt.")
            result_visible = bool(re.search(
                r"victory|defeat|battle result|combat result|reward",
                str(after.get("text") or ""), re.IGNORECASE,
            ))
            if result_visible:
                claim = self._best_region(after, ("Claim",))
                if claim is not None:
                    after = self._tap_verified_region(
                        instance_id, routine_label, adb_path, adb_serial,
                        after, claim, taps, stop_event,
                    )
                return after
            # Some Arena modes return directly to the mode screen after the
            # free attempt; the same-row Free action is proof it is actionable.
            if self._has_label(after, (mode,)) and arena_free_action_region(
                after["image"].width, after["image"].height,
                after.get("regions", []),
            ) is not None:
                return after
            if self._has_label(after, ("Back", "Close X")):
                after = self._return_via_ocr(
                    instance_id, routine_label, adb_path, adb_serial,
                    after, taps, stop_event,
                )
                return after
            after = self._capture_when_stable(
                instance_id, adb_path, adb_serial, after, 1.0)
        raise RuntimeError(
            f"{mode}: no verifiable result or next free-attempt screen appeared; further Arena taps were blocked."
        )

    def _arena_mode_list_visible(self, inspection: dict) -> bool:
        labels = {
            str(region.get("label") or "").casefold()
            for region in inspection.get("regions", [])
        }
        mode_count = sum(mode.casefold() in labels for mode in ARENA_MODES)
        return mode_count >= 2 or (
            mode_count >= 1 and ARENA_EXCHANGE_SHOP.casefold() in labels
        )

    def _return_to_arena_mode_list(
        self,
        instance_id: str,
        adb_path: str,
        adb_serial: str,
        inspection: dict,
        taps: list[dict],
        stop_event: threading.Event | None = None,
    ) -> dict:
        if self._arena_mode_list_visible(inspection):
            return inspection
        back = self._best_region(inspection, ("Back", "Close X"))
        if back is None:
            raise RuntimeError(
                "Arena mode list is not visible and no OCR-confirmed Back / Close X control is available."
            )
        after = self._tap_verified_region(
            instance_id, CATALOG["arena"][0], adb_path, adb_serial,
            inspection, back, taps, stop_event,
        )
        if not self._arena_mode_list_visible(after):
            raise RuntimeError(
                "Back / Close X was tapped, but the Arena mode list could not be OCR-confirmed."
            )
        return after

    def _find_same_row_action(
        self,
        inspection: dict,
        row_labels: tuple[str, ...],
        action_labels: tuple[str, ...],
        row_tolerance: int = 32,
    ) -> dict | None:
        image = inspection["image"]
        pairs = _same_row_candidates(
            image.width, image.height, inspection.get("regions", []),
            row_labels, action_labels, row_tolerance=row_tolerance,
        )
        return min(pairs, key=lambda item: item[0])[2] if pairs else None

    def _tap_back_once(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> dict | None:
        region = self._best_region(inspection, ("Close X", "X", "Back"))
        if region is None:
            return None
        return self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, region, taps, stop_event,
        )

    def _navigate_sequence(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, labels: tuple[str, ...], taps: list[dict], stop_event=None,
        require_each: bool = True,
    ) -> dict:
        for label in labels:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError(f"{routine} navigation stopped by operator.")
            if (
                not _is_nest_hud_scene(_inspection_scene(inspection))
                and has_diamond_purchase_prompt(str(inspection.get("text") or ""))
            ):
                raise RuntimeError("HARD BLOCK: monetization screen detected during navigation.")
            region = self._best_region(inspection, (label,))
            if region is None and label in {"Alliance", "Mail", "Bag", "Quests"}:
                # Bottom-nav interpolation: OCR drops one nav label while
                # neighbours read cleanly (Alliance, bundle 2026-12-24).
                # Order Queen·Quests·Bag·Mail·Alliance·More; require two
                # bottom anchors and derive x from their spacing. The tap
                # is still transition-verified by _tap_verified_region.
                img = inspection.get("image")
                anchors = {}
                for r in inspection.get("regions", []) or []:
                    lab = str(r.get("label") or "")
                    try:
                        cx = (float(r["left"]) + float(r["width"]) / 2) / img.width
                        cy = (float(r["top"]) + float(r["height"]) / 2) / img.height
                    except (KeyError, TypeError, ValueError, AttributeError):
                        continue
                    if lab in {"Queen", "Quests", "Bag", "Mail", "Alliance", "More"} and cy >= 0.85:
                        anchors.setdefault(lab, (cx, cy))
                order = ["Queen", "Quests", "Bag", "Mail", "Alliance", "More"]
                if img is not None and len(anchors) >= 2 and label not in anchors:
                    idx = order.index(label)
                    known = [(order.index(k), v[0]) for k, v in anchors.items()]
                    known.sort()
                    # linear fit x vs nav index
                    n = len(known); mx = sum(k for k, _ in known) / n; my = sum(v for _, v in known) / n
                    denom = sum((k - mx) ** 2 for k, _ in known)
                    if denom:
                        slope = sum((k - mx) * (v - my) for k, v in known) / denom
                        cx = my + slope * (idx - mx)
                        cy = sum(v[1] for v in anchors.values()) / len(anchors)
                        if 0.05 < cx < 0.95 and 0.05 < slope < 0.30:
                            region = {"label": label, "left": cx * img.width - 40,
                                      "top": cy * img.height - 40, "width": 80, "height": 80,
                                      "confidence": 90, "template_score": 1.0,
                                      "match_method": "bottom_nav_interpolation"}
            if region is None:
                if require_each:
                    raise RuntimeError(f"{routine}: OCR did not verify navigation control '{label}'.")
                continue
            if is_monetization_blocked(str(region.get("label") or "")):
                raise RuntimeError(f"HARD BLOCK: monetization control '{label}' was not tapped.")
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, region, taps, stop_event,
            )
        return inspection

    def _navigate_first_available(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, labels: tuple[str, ...], taps: list[dict], stop_event=None,
    ) -> dict:
        """Tap the first OCR-confirmed entry control from a documented safe alias set."""
        for label in labels:
            region = self._best_region(inspection, (label,))
            if region is None:
                continue
            if is_monetization_blocked(str(region.get("label") or "")):
                continue
            return self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, region, taps, stop_event,
            )
        raise RuntimeError(
            f"{routine}: none of the safe entry controls were OCR-confirmed: {', '.join(labels)}."
        )

    def _claim_arena_reward_tab(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, tab: str, taps: list[dict], stop_event=None,
    ) -> tuple[dict, int]:
        region = self._best_region(inspection, (tab,))
        if region is None:
            return inspection, 0
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, region, taps, stop_event, require_transition=False,
        )
        claimed = 0
        for _ in range(10):
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: monetization screen detected in Arena rank rewards.")
            image = inspection["image"]
            claims = arena_daily_claim_regions(
                image.width, image.height, inspection.get("regions", []), tab,
            )
            if not claims:
                break
            claim = claims[0]
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, claim, taps, stop_event,
            )
            claimed += 1
        return inspection, claimed

    def _claim_arena_rank_rewards(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, int]:
        total = 0
        rank_region = self._best_region(inspection, ("Rank Reward",))
        if rank_region is None:
            return inspection, 0
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, rank_region, taps, stop_event,
        )
        for tab in ("Daily Challenge", "Daily Reward"):
            inspection, count = self._claim_arena_reward_tab(
                instance_id, routine, adb_path, adb_serial,
                inspection, tab, taps, stop_event,
            )
            total += count
        inspection = self._tap_back_once(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        ) or inspection
        return inspection, total

    def _execute_daily_login_rewards(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        """Claim only the three free Gift Center rewards through verified UI controls."""
        from .vision_verifier import (
            nest_hud_gift_center_ladybug_anchor,
            daily_login_region_is_safe,
            daily_login_gold_claim_button,
            daily_login_back_anchor,
            classify_daily_login_scene,
            gift_center_context_evidence,
            daily_login_already_claimed_evidence,
            _DAILY_LOGIN_BLOCKED_RE,
            PAID_PASS_BLOCKLIST,
        )
        instance_id = str(instance["id"])
        routine = CATALOG["daily_login_rewards"][0]
        taps: list[dict] = []
        started_at = time.monotonic()
        blocked_boxes: list[tuple[int, int, int, int]] = []

        def stopped():
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Daily Login Rewards stopped by operator.")

        def capture_fast(png=None):
            # Decode one screenshot and run RapidOCR once. Skip per-region
            # template scoring, temporal polling and semantic graph checks.
            from io import BytesIO
            from PIL import Image
            if png is None:
                png = self.harvester._capture_png(adb_path, adb_serial)
            try:
                with Image.open(BytesIO(png)) as opened:
                    opened.load()
                    image = opened.convert("RGB")
            except Exception as exc:
                raise RuntimeError("Daily Login Rewards screenshot could not be decoded.") from exc
            regions, full_text, ocr_status, raw_regions = self.harvester._ocr_scan(image, include_words=True)
            from .screen_inspector import frame_hash64
            frame = {"image": image, "regions": regions, "raw_regions": raw_regions[:500],
                     "text": full_text, "ocr_status": ocr_status,
                     "fingerprint": frame_hash64(image), "_instance_id": instance_id}
            self._active_devices[str(instance_id)] = (str(adb_path), adb_serial)
            # Gift Center evidence outranks the nest resource strip (the
            # drawer slides over the HUD) and OCR phrase matching is
            # spacing/fuzzy tolerant; see classify_daily_login_scene.
            label_text = " ".join(str(item.get("label") or "") for item in regions)
            scene = classify_daily_login_scene(str(frame.get("text") or "") + " " + label_text)
            frame["scene"] = scene
            frame["vision_intelligence_v4"] = {"scene": scene, "confidence": 0.75 if scene != "unknown" else 0.0}
            return frame

        def capture_stable(cap_seconds):
            """No sleep floor: cheap polls until stable, then one OCR."""
            from io import BytesIO
            from PIL import Image
            from .character_switcher import cropped_fingerprint
            waited = 0.0
            last_fp = None
            png = None
            while True:
                png = self.harvester._capture_png(adb_path, adb_serial)
                with Image.open(BytesIO(png)) as opened:
                    opened.load()
                    fp = cropped_fingerprint(opened.convert("RGB"))
                recorder = self._timing_recorder(instance_id)
                if recorder is not None:
                    recorder.captures["cheap_poll"] += 1
                    self._record_timing_step(instance_id, "capture:cheap_poll", self._now(), "capture")
                if fp and fp == last_fp:
                    break
                last_fp = fp
                if waited >= cap_seconds:
                    break
                step = min(0.1, cap_seconds - waited)
                self._sleep(step)
                waited += step
            return capture_fast(png)

        def fast_tap(frame, region, expected_scenes=None, *, settle=0.35):
            stopped()
            image = frame.get("image")
            if image is None: raise RuntimeError("Daily Login Rewards requires a live screenshot before tapping.")
            label = str(region.get("label") or "").strip()
            paid = PAID_PASS_BLOCKLIST
            navigation_banner = label.casefold() == "growth weekly pass"
            if (paid.search(label) and not navigation_banner) or "$" in surface_text(frame):
                raise RuntimeError("Daily Login Rewards paid-control guard blocked this tap.")
            left, top = float(region.get("left", 0)), float(region.get("top", 0))
            width, height = float(region.get("width", 0)), float(region.get("height", 0))
            if width <= 0 or height <= 0: raise RuntimeError("Daily Login Rewards target hitbox is invalid.")
            for other in frame.get("regions", []):
                if other is region or not paid.search(str(other.get("label") or "")): continue
                ox, oy = float(other.get("left", 0)), float(other.get("top", 0))
                ow, oh = float(other.get("width", 0)), float(other.get("height", 0))
                if ox < left+width and ox+ow > left and oy < top+height and oy+oh > top:
                    raise RuntimeError("Daily Login Rewards paid marker overlaps tap target.")
            context = self._resource_guardian_context.get(instance_id) or {}
            decision = self.resource_guardian.evaluate_action(
                instance_id=instance_id, scope_id=context.get("scope_id", f"instance:{instance_id}"),
                routine_key="daily_login_rewards", routine_label=routine, action_label=label,
                screen_text=str(frame.get("text") or ""), inspection=frame,
                rules=context.get("rules", safe_execution_rules({})), options=context.get("options", options),
            )
            if not decision.get("allowed"):
                raise RuntimeError(f"Resource Guardian blocked Daily Login tap {label!r}: {decision.get('reason')}")
            x, y = round(left+width/2), round(top+height/2)
            self._tap(adb_path, adb_serial, x, y)
            after = capture_stable(settle)
            accepted = set(expected_scenes or ())
            actual = str(after.get("scene") or "unknown")
            if accepted and actual not in accepted and not has_gift_center_context(after):
                raise RuntimeError(f"Daily Login Rewards unexpected destination scene after {label}; expected={sorted(accepted)}, actual={actual}.")
            taps.append({"label": label, "x": x, "y": y, "verified": True, "scene": actual, "verification": "rapid_ocr_single_pass"})
            return after

        def surface_text(frame):
            labels = " ".join(str(item.get("label") or "") for item in frame.get("regions", []))
            return (str(frame.get("text") or "") + " " + labels).casefold()

        def is_topup_or_rebate(frame):
            return bool(re.search(r"\b(?:1st|first)?\s*top[ -]?up\b|\brebate\b", surface_text(frame), re.I))

        def is_nest_hud_confirmed(frame):
            return _inspection_scene(frame) in {"nest_hud", "nest_overview"}

        def has_gift_center_context(frame):
            # Drawer/modal aliases plus spacing/fuzzy-tolerant OCR
            # evidence; a nest_overview frame whose OCR still shows
            # Gift Center phrases (drawer over HUD) counts as arrived.
            return gift_center_context_evidence(
                surface_text(frame), _inspection_scene(frame))

        def back_one(frame):
            stopped()
            # On an unexpected monetization surface, Android Back is the safe
            # emergency exit; never interact with any visible purchase control.
            if is_topup_or_rebate(frame):
                # Remember OCR hitboxes from the accidental paid surface, then use
                # only the verified top-left navigation control to leave it.
                for item in frame.get("regions", []):
                    if not _DAILY_LOGIN_BLOCKED_RE.search(str(item.get("label") or "")):
                        continue
                    try:
                        left, top = int(float(item.get("left", 0))), int(float(item.get("top", 0)))
                        blocked_boxes.append((left, top,
                            left + int(float(item.get("width", 0))),
                            top + int(float(item.get("height", 0)))))
                    except (TypeError, ValueError):
                        continue
                image = frame.get("image")
                if image is None:
                    raise RuntimeError("Top-up safety exit requires a captured frame.")
                back_left, back_top = round(image.width*.04), round(image.height*.015)
                back_right, back_bottom = back_left + round(image.width*.07), back_top + round(image.height*.05)
                if any(left < back_right and right > back_left and top < back_bottom and bottom > back_top
                       for left, top, right, bottom in blocked_boxes):
                    raise RuntimeError("Daily Login Rewards paid marker overlaps the emergency back-arrow target.")
                context = self._resource_guardian_context.get(instance_id) or {}
                decision = self.resource_guardian.evaluate_action(
                    instance_id=instance_id, scope_id=context.get("scope_id", f"instance:{instance_id}"),
                    routine_key="daily_login_rewards", routine_label=routine,
                    action_label="Gift Center Back", screen_text=str(frame.get("text") or ""),
                    inspection=frame, rules=context.get("rules", safe_execution_rules({})),
                    options=context.get("options", options),
                )
                if not decision.get("allowed"):
                    raise RuntimeError("Resource Guardian blocked the emergency Gift Center back navigation.")
                self._tap(adb_path, adb_serial, round(image.width*.075), round(image.height*.042))
                returned = capture_stable(0.35)
                taps.append({"label": "Gift Center Back", "x": round(image.width*.075),
                    "y": round(image.height*.042), "verified": True, "scene": returned.get("scene"),
                    "verification": "paid_surface_escape"})
                returned["_daily_login_blocked_boxes"] = list(blocked_boxes)
                return returned
            region = daily_login_back_anchor(frame)
            if region is None:
                raise RuntimeError("Daily Login Rewards: the top-left back arrow was not verified on this Gift Center page.")
            # Back may land on a Gift Center child, the drawer, or all
            # the way on the nest HUD; all are verified transitions.
            return fast_tap(frame, region, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box","nest_hud","nest_overview"})

        def dismiss_reward_popup(frame):
            stopped()
            from .popup_interrupter import PopupBlockedError, classify_popup, decide_popup
            # Route through the global popup policy: exact Close /
            # Tap-to-continue controls only.  The old fixed lower-center
            # coordinate tap is gone -- a layout shift could put a paid
            # control there.  No exact control = transient park.
            if classify_popup(frame) == "none":
                return frame
            decision = decide_popup(frame)
            if decision.action != "dismiss" or decision.control is None:
                raise PopupBlockedError(
                    decision.popup_class,
                    "Daily Login reward popup has no exact safe dismissal control")
            return fast_tap(frame, decision.control, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})

        def exact_regions(frame, label):
            expected = re.sub(r"[^a-z0-9]+", "", label.casefold())
            found = []
            for region in frame.get("regions", []):
                actual = re.sub(r"[^a-z0-9]+", "", str(region.get("label") or "").casefold())
                if actual != expected:
                    continue
                try:
                    confidence = float(region.get("confidence") or 0)
                except (TypeError, ValueError):
                    confidence = 0
                if confidence >= LABEL_CONFIDENCE_MINIMUM:
                    found.append(region)
            return sorted(found, key=lambda item: float(item.get("confidence") or 0), reverse=True)

        # A. Nest HUD: clear Entrance/overlays with the in-game back arrow before
        # the Ladybug entry. Never tap the top resource strip or a building.
        inspection = capture_fast()
        for _ in range(4):
            if is_nest_hud_confirmed(inspection):
                break
            image = inspection.get("image")
            if image is None:
                raise RuntimeError("Daily Login Rewards cannot clear the screen without a live frame.")
            current_text = str(inspection.get("text") or "").casefold()
            current_scene = str(inspection.get("scene") or inspection.get("screen_state") or "").casefold()
            verified_overlay = current_scene in {"entrance","modal","modal_dialog","popup_dialog","gift_center","left_drawer_open","commander_profile"} or bool(re.search(r"entrance|commander|power|profile|popup|dialog", current_text))
            if not verified_overlay:
                raise RuntimeError("Daily Login Rewards refused a top-left tap because the current screen was not verified as an overlay.")
            stopped()
            if re.search(r"commander|power|profile", current_text):
                self._tap(adb_path, adb_serial, round(image.width*.92), round(image.height*.045))
            else:
                self._tap(adb_path, adb_serial, round(image.width*.075), round(image.height*.042))
            inspection = capture_stable(0.35)
        if not is_nest_hud_confirmed(inspection):
            raise RuntimeError("Daily Login Rewards could not clear verified overlays to a verified nest_hud.")
        ladybug = nest_hud_gift_center_ladybug_anchor(inspection)
        nest_hud_image = inspection.get("image")
        if ladybug is None:
            raise RuntimeError(
                "Daily Login Rewards paused [ladybug_not_found]: the red/gold "
                "Gift Center Ladybug was not visually verified at the nest HUD; "
                "no tap was sent. Open the nest HUD (no popups) and Run Now again.")
        ladybug_x = round(float(ladybug["left"]) + float(ladybug["width"]) / 2)
        ladybug_y = round(float(ladybug["top"]) + float(ladybug["height"]) / 2)
        record_execution_log(instance_id, routine, "INFO",
            f"Tapping Gift Center Ladybug at ({ladybug_x}, {ladybug_y}) via "
            f"{ladybug.get('match_method') or 'anchor'}; waiting for Gift Center.")
        # Settle before the first check: capturing mid-slide classified
        # the drawer as nest_overview and the old immediate re-tap could
        # toggle it closed or tap drawer content.
        inspection = fast_tap(inspection, ladybug, set(), settle=0.9)
        ladybug_retried = False
        nest_streak = 0
        for check in range(6):
            if has_gift_center_context(inspection) and not is_topup_or_rebate(inspection):
                break
            if is_topup_or_rebate(inspection):
                inspection = back_one(inspection)
                break
            # Re-tap once only after two consecutive verified-nest frames
            # with the Ladybug still detected at the same spot: that
            # proves the drawer never opened (not a mid-animation frame).
            nest_streak = nest_streak + 1 if is_nest_hud_confirmed(inspection) else 0
            if nest_streak >= 2 and not ladybug_retried:
                retry_anchor = nest_hud_gift_center_ladybug_anchor(inspection)
                if retry_anchor is not None:
                    retry_x = float(retry_anchor["left"]) + float(retry_anchor["width"]) / 2
                    retry_y = float(retry_anchor["top"]) + float(retry_anchor["height"]) / 2
                    frame_image = inspection.get("image")
                    if frame_image is not None and abs(retry_x - ladybug_x) <= frame_image.width * .03 \
                            and abs(retry_y - ladybug_y) <= frame_image.height * .03:
                        record_execution_log(instance_id, routine, "INFO",
                            "Gift Center did not open and the Ladybug is still at the "
                            "same spot; re-tapping it once.")
                        inspection = fast_tap(inspection, retry_anchor, set(), settle=0.9)
                        ladybug_retried = True
                        nest_streak = 0
                        continue
            inspection = capture_stable(0.6)
        if not has_gift_center_context(inspection) or is_topup_or_rebate(inspection):
            last_scene = str(inspection.get("scene") or "unknown")
            ocr_snippet = " ".join(str(inspection.get("text") or "").split())[:160]
            raise RuntimeError(
                "Daily Login Rewards blocked [gift_center_not_reached]: tapped "
                f"the Ladybug at ({ladybug_x}, {ladybug_y}) but the Gift Center "
                f"did not appear after six animation checks (last scene="
                f"{last_scene}; OCR saw: {ocr_snippet or 'nothing'}). "
                "Check the emulator is on the nest HUD and the Ladybug tap "
                "lands on the red/gold icon.")
        # Save the first confirmed nest Ladybug crop for subsequent multi-scale matching.
        try:
            from .template_matcher import TEMPLATE_DIR, save_template_crop
            if not (TEMPLATE_DIR / "nest_hud_ladybug.png").exists() and nest_hud_image is not None:
                box = ladybug
                save_template_crop(nest_hud_image, "nest_hud_ladybug", (
                    float(box["left"])/nest_hud_image.width,
                    float(box["top"])/nest_hud_image.height,
                    float(box["left"]+box["width"])/nest_hud_image.width,
                    float(box["top"]+box["height"])/nest_hud_image.height,
                ))
        except (ImportError, OSError, ValueError, KeyError, TypeError):
            log.debug("Ladybug template cache could not be saved; HSV fallback remains active.")

        claim_all = None
        login_gift_already_claimed = False
        if options.get("claim_login_gift", True):
            # B. Login Gift: top banner only; Claim All must be OCR-confirmed, gold,
            # centered near the bottom, and spatially separate from paid reward buttons.
            login_gift = next((
                region for region in exact_regions(inspection, "Login Gift")
                if daily_login_region_is_safe(
                    inspection, region, expected_label="Login Gift",
                    x_bounds=(0.0, 1.0), y_bounds=(0.06, 0.24),
                )
            ), None)
            if login_gift is None and gift_center_context_evidence(surface_text(inspection)) \
                    and re.search(r"ant\s*growth\s*supply|login\s*box|growth\s*weekly\s*pass",
                                  surface_text(inspection), re.I):
                # Gift Center is open and its other free surfaces are
                # visible, but no Login Gift banner: already claimed /
                # not offered today.  Distinct no-op, not a failure.
                login_gift_already_claimed = True
                record_execution_log(instance_id, routine, "INFO",
                    "Login Gift banner not offered on the verified Gift Center "
                    "(already claimed today); skipping it as a no-op.")
            elif login_gift is None:
                raise RuntimeError(
                    "Daily Login Rewards blocked [login_gift_banner_not_found]: "
                    "the Gift Center opened but the top Login Gift banner was "
                    "not OCR-confirmed in its expected position.")
            if login_gift is not None:
                inspection = fast_tap(inspection, login_gift, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box","nest_overview"}, settle=0.40)
                if not gift_center_context_evidence(surface_text(inspection), inspection.get("scene")) or is_topup_or_rebate(inspection):
                    raise RuntimeError(
                        "Daily Login Rewards blocked [login_gift_not_opened]: "
                        "tapped the Login Gift banner but the verified Login "
                        "Gift screen did not open.")
            if login_gift is not None:
                claim_all = next((
                    region for region in exact_regions(inspection, "Claim All")
                    if daily_login_region_is_safe(
                        inspection, region, expected_label="Claim All",
                        x_bounds=(0.25, 0.75), y_bounds=(0.88, 0.99),
                    ) and daily_login_gold_claim_button(inspection.get("image"), region)
                ), None)
                if claim_all is not None:
                    inspection = fast_tap(inspection, claim_all, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
                    inspection = dismiss_reward_popup(inspection)
                else:
                    # Verified Login Gift screen, no active gold Claim
                    # All: already claimed today.  Verified no-op
                    # success, reported distinctly from a fresh claim.
                    login_gift_already_claimed = True
                    evidence = "claimed marker visible" if daily_login_already_claimed_evidence(surface_text(inspection)) else "no active gold Claim All"
                    record_execution_log(instance_id, routine, "INFO",
                        f"Login Gift already claimed today ({evidence}); "
                        "verified no-op, nothing tapped.")
                inspection = back_one(inspection)
                if not has_gift_center_context(inspection) or is_topup_or_rebate(inspection):
                    raise RuntimeError(
                        "Daily Login Rewards blocked [gift_center_return_failed]: "
                        "did not return to the Gift Center after Login Gift.")
        growth_claimed = False
        # D. Growth Weekly Pass: enter only when its own banner has a red badge.
        growth_pass = next((region for region in exact_regions(inspection, "Growth Weekly Pass")
            if daily_login_region_is_safe(inspection, region, expected_label="Growth Weekly Pass",
                x_bounds=(0.0, 1.0), y_bounds=(0.22, 0.33))), None)
        growth_pass_badge = False
        if growth_pass is not None:
            try:
                from .template_matcher import region_has_red_badge
                pass_image = inspection.get("image")
                if pass_image is not None:
                    px1=float(growth_pass["left"])/pass_image.width
                    py1=float(growth_pass["top"])/pass_image.height
                    px2=(float(growth_pass["left"])+float(growth_pass["width"]))/pass_image.width
                    py2=(float(growth_pass["top"])+float(growth_pass["height"]))/pass_image.height
                    growth_pass_badge=region_has_red_badge(pass_image,(px1,py1,px2,py2))
            except (ImportError,KeyError,TypeError,ValueError):
                growth_pass_badge=False
        growth_clam_claimed=False
        if growth_pass_badge and options.get("claim_growth_free_rewards", True):
            inspection=fast_tap(inspection, growth_pass, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
            if "growth weekly pass" not in surface_text(inspection) or is_topup_or_rebate(inspection):
                raise RuntimeError("Growth Weekly Pass did not open as a verified free-reward surface.")
            pass_image=inspection.get("image")
            if pass_image is None:
                raise RuntimeError("Growth Weekly Pass has no captured frame for its free clam chest.")
            chest_box=(round(pass_image.width*.84),round(pass_image.height*.39),
                       round(pass_image.width*.90),round(pass_image.height*.45))
            for item in inspection.get("regions",[]):
                label=str(item.get("label") or "")
                if not _DAILY_LOGIN_BLOCKED_RE.search(label):
                    continue
                try:
                    left,top=float(item.get("left",0)),float(item.get("top",0))
                    right=left+float(item.get("width",0));bottom=top+float(item.get("height",0))
                except (TypeError,ValueError):
                    continue
                if not (right<chest_box[0] or left>chest_box[2] or bottom<chest_box[1] or top>chest_box[3]):
                    raise RuntimeError("Growth Weekly Pass free chest overlaps a paid-price/purchase marker; claim withheld.")
            chest_region=(chest_box[0]/pass_image.width,chest_box[1]/pass_image.height,
                          chest_box[2]/pass_image.width,chest_box[3]/pass_image.height)
            try:
                from .template_matcher import region_has_red_badge
                chest_has_red_dot=region_has_red_badge(pass_image,chest_region)
            except (ImportError,AttributeError,KeyError,TypeError,ValueError):
                chest_has_red_dot=False
            if chest_has_red_dot:
                chest_target={"label":"Free Clam Chest","left":chest_box[0],"top":chest_box[1],
                    "width":chest_box[2]-chest_box[0],"height":chest_box[3]-chest_box[1],
                    "confidence":99,"source":"verified_growth_weekly_pass_free_chest"}
                inspection=fast_tap(inspection, chest_target, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
                inspection=dismiss_reward_popup(inspection)
                growth_clam_claimed=True
            inspection=back_one(inspection)
            if not has_gift_center_context(inspection) or is_topup_or_rebate(inspection):
                raise RuntimeError("Daily Login Rewards did not return to Gift Center after Growth Weekly Pass.")

        growth = next((
            region for region in exact_regions(inspection, "Ant Growth Supply")
            if daily_login_region_is_safe(
                inspection, region, expected_label="Ant Growth Supply",
                x_bounds=(0.0, 1.0), y_bounds=(0.32, 0.46),
            )
        ), None)
        growth_badge_present = False
        if growth is not None:
            try:
                from .template_matcher import region_has_red_badge
                image_width, image_height = inspection["image"].size
                gx1, gy1 = float(growth["left"])/image_width, float(growth["top"])/image_height
                gx2 = (float(growth["left"])+float(growth["width"]))/image_width
                gy2 = (float(growth["top"])+float(growth["height"]))/image_height
                growth_badge_present = region_has_red_badge(inspection["image"], (gx1, gy1, gx2, gy2))
            except (ImportError, KeyError, TypeError, ValueError):
                growth_badge_present = False
        if growth_badge_present and options.get("claim_growth_free_rewards", True):
            inspection = fast_tap(inspection, growth, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
            basic_claim = self._find_same_row_action(
                inspection, ("Basic Supply",), ("Claim",), row_tolerance=44,
            )
            if basic_claim is not None and daily_login_region_is_safe(
                inspection, basic_claim, expected_label="Claim",
                x_bounds=(0.15, 0.52), y_bounds=(0.10, 0.90),
            ) and daily_login_gold_claim_button(inspection.get("image"), basic_claim):
                inspection = fast_tap(inspection, basic_claim, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
                inspection = dismiss_reward_popup(inspection)
                growth_claimed = True
            else:
                record_execution_log(instance_id, routine, "INFO",
                    "Ant Growth Supply opened, but no active gold Basic Supply Claim was verified; skipped without tapping.")
            inspection = back_one(inspection)
            if not has_gift_center_context(inspection) or is_topup_or_rebate(inspection):
                raise RuntimeError("Daily Login Rewards did not return to Gift Center after Ant Growth Supply.")

        if options.get("claim_login_box", True):
            # E. Exactly one content swipe to reveal Login Box; never tap intervening
            # pass or purchase cards while scrolling.
            stopped()
            image = inspection.get("image")
            if image is None:
                raise RuntimeError("Daily Login Rewards has no verified Gift Center frame for the Login Box scroll.")
            before_scroll_fingerprint = str(inspection.get("fingerprint") or "")
            start_x, start_y = round(image.width * 0.50), round(image.height * 0.82)
            end_x, end_y = round(image.width * 0.50), round(image.height * 0.18)
            from .adb_transport import run_adb_command
            serial = str(adb_serial).strip() if isinstance(adb_serial, str) else f"127.0.0.1:{int(adb_serial)}"
            swipe_result = run_adb_command(
                adb_path, serial, ["shell", "input", "swipe",
                 str(start_x), str(start_y), str(end_x), str(end_y), "350"], timeout=10,
            )
            if swipe_result.returncode:
                raise RuntimeError((swipe_result.stderr or swipe_result.stdout or "ADB swipe failed").strip()[:240])
            inspection = capture_stable(0.35)
            if (not inspection.get("fingerprint") or str(inspection.get("fingerprint")) == before_scroll_fingerprint) and not re.search(r"login\s+box", surface_text(inspection), re.I):
                raise RuntimeError("Daily Login Rewards: the single Gift Center scroll did not reveal a verified Login Box surface.")
            if not has_gift_center_context(inspection) or is_topup_or_rebate(inspection):
                raise RuntimeError("Daily Login Rewards left the verified Gift Center while scrolling to Login Box.")
            login_box_claim = self._find_same_row_action(
                inspection, ("Login Box",), ("Claim",), row_tolerance=44,
            )
            login_box_claimed = bool(login_box_claim is not None and daily_login_region_is_safe(
                inspection, login_box_claim, expected_label="Claim",
                x_bounds=(0.68, 0.96), y_bounds=(0.78, 0.98),
            ) and daily_login_gold_claim_button(inspection.get("image"), login_box_claim))
            if login_box_claimed:
                inspection = fast_tap(inspection, login_box_claim, {"gift_center","login_gift","left_drawer_open","popup_dialog","modal_open","ant_growth_supply","growth_weekly_pass","login_box"})
                inspection = dismiss_reward_popup(inspection)
            else:
                record_execution_log(instance_id, routine, "INFO",
                    "Login Box was revealed, but no active gold Claim was verified; skipped without tapping.")
            for _ in range(3):
                if is_nest_hud_confirmed(inspection):
                    break
                inspection = back_one(inspection)
            if not is_nest_hud_confirmed(inspection):
                raise RuntimeError("Daily Login Rewards claimed Login Box but could not verify return to nest_hud after three back taps.")
        else:
            login_box_claimed = False
            for _ in range(3):
                if is_nest_hud_confirmed(inspection):
                    break
                inspection = back_one(inspection)
            if not is_nest_hud_confirmed(inspection):
                raise RuntimeError("Daily Login Rewards skipped Login Box but could not verify return to nest_hud after three back taps.")
        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"Gift Center Ladybug → Login Gift → Growth Weekly Pass → Ant Growth Supply → Login Box; free claims only, returned to nest_hud in {time.monotonic()-started_at:.2f}s.",
        )
        return {
            "executor": "windows_adb_daily_login_rewards",
            "verified": True, "elapsed_seconds": round(time.monotonic()-started_at, 2),
            "tap_count": len(taps), "taps": taps,
            "login_gift_claimed": claim_all is not None,
            "login_gift_already_claimed": login_gift_already_claimed,
            "already_done": bool(login_gift_already_claimed and not growth_claimed
                                 and not growth_clam_claimed and not login_box_claimed),
            "ant_growth_supply_claimed": growth_claimed,
            "growth_weekly_pass_clam_claimed": growth_clam_claimed,
            "login_box_claimed": login_box_claimed, "returned_to_nest": True, "diamond_spend": 0,
            "paid_controls_tapped": 0,
        }

    def _execute_katydid_quiz(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        instance_id = str(instance["id"])
        routine = CATALOG["in_game_quiz"][0]
        taps: list[dict] = []
        inspection = self._navigate_to_building(
            instance_id, routine, adb_path, adb_serial,
            "Katydid", taps, stop_event,
        )
        question_text = str(inspection.get("text") or "")
        entry = lookup_verified_quiz_entry(question_text)
        if entry is None or entry.get("verified") is not True:
            raise RuntimeError("Katydid quiz stopped: OCR question did not exactly match one unique verified quiz-bank entry.")
        minimum_confidence=float(options.get("minimum_ocr_confidence",0.80))*100.0
        if not quiz_question_confidence_ok(
            inspection.get("regions",[]),entry["question"],minimum_confidence,
        ):
            raise RuntimeError(
                f"Katydid quiz stopped: every question token must meet the configured "
                f"{minimum_confidence:.0f}% OCR confidence floor."
            )
        options_list = entry["options"]
        answer_index = int(entry["correct_index"])
        if not 0 <= answer_index < len(options_list):
            raise RuntimeError("Katydid quiz stopped: verified answer index is invalid.")
        expected_options = set(options_list)
        visible = {
            str(region.get("label") or "")
            for region in inspection.get("regions", [])
        }
        if not expected_options.issubset(visible):
            raise RuntimeError("Katydid quiz stopped: all three answer options were not OCR-confirmed.")
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: monetization screen detected in Katydid quiz.")
        answer_region = quiz_option_checkbox_region(
            inspection["image"].width, inspection["image"].height,
            inspection.get("regions", []), options_list[answer_index],
        )
        if answer_region is None:
            raise RuntimeError(
                "Katydid quiz stopped: no OCR/template checkbox was verified immediately to the left of the correct answer row."
            )
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, answer_region, taps, stop_event,
        )
        if normalize_quiz_text(str(inspection.get("text") or "")) != normalize_quiz_text(question_text):
            # OCR order can shift when a checkbox is selected; exact question
            # re-match is the durable proof, not a guessed checkbox coordinate.
            match = lookup_verified_quiz_entry(str(inspection.get("text") or ""))
            if match is None or match.get("answer") != entry.get("answer"):
                raise RuntimeError("Katydid quiz stopped: question no longer matched after selecting the answer.")
        ok_region = self._best_region(inspection, ("OK",))
        if ok_region is None:
            raise RuntimeError("Katydid quiz stopped: gold OK button was not OCR-confirmed.")
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, ok_region, taps, stop_event,
        )
        claimed: list[str] = []
        for reward in ("Participant Reward", "Winner Reward"):
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: monetization screen detected after Katydid quiz.")
            claim = self._find_same_row_action(
                inspection, (reward,), ("Claim",), row_tolerance=46,
            )
            if claim is None:
                continue
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, claim, taps, stop_event,
            )
            claimed.append(reward)
        if not claimed:
            raise RuntimeError("Katydid quiz accepted, but no OCR-paired Participant Reward or Winner Reward Claim was visible.")
        inspection = self._tap_back_once(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        ) or inspection
        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"Verified Katydid answer '{entry['answer']}' and claimed {', '.join(claimed)}.",
        )
        return {
            "executor": "windows_adb_katydid_verified_quiz",
            "verified": True,
            "question": entry["question"],
            "answer": entry["answer"],
            "rewards_claimed": claimed,
            "tap_count": len(taps),
            "taps": taps,
        }

    def _alliance_android_back(self, instance_id, routine, adb_path,
                               adb_serial, taps, stop_event=None):
        """One Android Back from a proven Alliance screen; capture fresh.

        Alliance sub-screens show a top-left arrow with no OCR Back
        label, so _tap_back_once cannot leave them. Back is issued
        only by callers that have proven the current Alliance surface
        (hub/help/gift/tech) -- never on the nest HUD (exit prompt)
        or an unknown screen.
        """
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError(f"{routine} stopped by operator.")
        from .adb_transport import run_adb_command
        serial = (str(adb_serial).strip()
                  if isinstance(adb_serial, str)
                  else f"127.0.0.1:{int(adb_serial)}")
        outcome = run_adb_command(
            adb_path, serial, ["shell", "input", "keyevent", "4"],
            timeout=8)
        if getattr(outcome, "returncode", 1):
            raise RuntimeError(
                f"[alliance_back_failed] Android Back failed leaving "
                f"the proven Alliance screen during {routine}.")
        taps.append({"label": "Android Back", "alliance_recovery": True})
        return self._capture_inspection(instance_id, adb_path, adb_serial)

    def _alliance_enter_hub(self, instance_id, routine, routine_key,
                            adb_path, adb_serial, taps, stop_event=None):
        """Enter the Alliance hub with destination proof, or raise named.

        Oz 0/4 (2026-12-25): Alliance tap expected alliance, observed
        nest_overview, isolation recovered the HUD and the routine
        failed without retry; the hub also read as Member Log because
        "Member Log" is a hub tile. Contract: hub proof (>=2 tile
        phrases) on a current frame; a missed Alliance tap still on
        the proven HUD retries once; a proven Member Log screen
        recovers to the HUD and retries once; anything else is a
        named [alliance_hub_entry_unverified] with zero spend taps.
        """
        from .routine_isolation import classify_recovery

        def _hub(frame):
            return alliance_hub_proof(
                str(frame.get("text") or ""), frame.get("regions", []))

        def _observed(frame):
            labels = [str(item.get("label") or "")
                      for item in frame.get("regions", [])
                      if isinstance(item, dict) and item.get("label")]
            return (f"scene={_inspection_scene(frame)}; OCR: "
                    + ", ".join(labels[:12]))

        alliance_taps = 0
        member_log_landings = 0
        inspection = self._capture_inspection(
            instance_id, adb_path, adb_serial)
        while True:
            if _hub(inspection)["proven"]:
                return inspection
            if classify_recovery(inspection)["screen"] == \
                    "alliance_member_login":
                member_log_landings += 1
                if member_log_landings > 1:
                    raise RuntimeError(
                        "[alliance_member_log_unrecovered] Alliance "
                        "entry landed on the Member Log screen twice; "
                        "hub work was not attempted and no spend "
                        f"control was touched (observed "
                        f"{_observed(inspection)}).")
                self._routine_isolation_recover(
                    instance_id, adb_path, adb_serial, routine_key,
                    phase="member_log_entry", stop_event=stop_event)
                inspection = self._capture_inspection(
                    instance_id, adb_path, adb_serial)
                continue
            if alliance_taps >= 2:
                raise RuntimeError(
                    "[alliance_hub_entry_unverified] Alliance entry "
                    "did not prove the Alliance hub after "
                    f"{alliance_taps} bottom-nav tap(s) (expected hub "
                    "tiles Alliance Tech / Gift Level / Alliance "
                    f"Help; observed {_observed(inspection)}). No "
                    "spend control was touched.")
            # Bottom-nav Alliance only: exact label in the bottom band
            # when OCR located it there; otherwise the shared
            # navigation sequence (bottom-nav interpolation from
            # neighbouring anchors, transition-verified).
            image = inspection.get("image")
            nav = None
            if image is not None and getattr(image, "height", 0):
                bottom = [
                    region for region in inspection.get("regions", [])
                    if isinstance(region, dict)
                    and str(region.get("label") or "") == "Alliance"
                    and (float(region.get("top") or 0)
                         + float(region.get("height") or 0) / 2)
                    >= 0.85 * image.height]
                if bottom:
                    nav = max(bottom, key=lambda region: float(
                        region.get("confidence") or 0))
            alliance_taps += 1
            try:
                if nav is not None:
                    inspection = self._tap_verified_region(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, nav, taps, stop_event,
                        require_transition=False)
                else:
                    inspection = self._navigate_sequence(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, ("Alliance",), taps, stop_event)
            except RuntimeError:
                # Expected-alliance / observed-nest_overview is a
                # missed tap or a classifier miss, not a dead end:
                # re-prove from a fresh frame and let the loop retry
                # once from the HUD or proceed on hub proof.
                inspection = self._wait_destination(
                    instance_id, adb_path, adb_serial, inspection,
                    lambda frame: _hub(frame)["proven"]
                    or classify_recovery(frame)["screen"] in {
                        "nest_hud", "alliance_member_login"},
                    timeout=3.0, description="alliance_hub_destination",
                    stop_event=stop_event, fresh_first=True)
                if _hub(inspection)["proven"]:
                    return inspection
                if classify_recovery(inspection)["screen"] not in {
                        "nest_hud", "alliance_member_login"}:
                    raise RuntimeError(
                        "[alliance_hub_entry_unverified] Alliance "
                        "tap landed on an unproven screen (expected "
                        "Alliance hub tiles; observed "
                        f"{_observed(inspection)}). No further tap "
                        "was issued.")

    def _alliance_help_once(self, instance_id, routine, adb_path,
                            adb_serial, inspection, taps,
                            stop_event=None):
        """Alliance Help -> Speed Help -> Help All, exactly once.

        Outcome proof is "successfully provided help" or "no pending
        help requests" on a current frame. Help All stays gold after
        helping; it is tapped at most once and never when nothing is
        pending. Returns (hub_inspection, outcome_dict).
        """
        help_region = self._best_region(inspection, ("Alliance Help",))
        if help_region is None:
            raise RuntimeError(
                "[alliance_help_entry_not_found] Alliance hub is "
                "proven but the Alliance Help control was not "
                "OCR-confirmed; no blind tap was issued.")
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, help_region, taps, stop_event,
            require_transition=False)
        outcome = alliance_help_outcome(
            str(inspection.get("text") or ""),
            inspection.get("regions", []))
        help_all = self._best_region(inspection, ("Help All",))
        if help_all is None and not outcome["nothing_pending"]:
            speed = self._best_region(
                inspection, ("Speed Help", "Speed ↑ Help"))
            if speed is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, speed, taps, stop_event,
                    require_transition=False)
                outcome = alliance_help_outcome(
                    str(inspection.get("text") or ""),
                    inspection.get("regions", []))
                help_all = self._best_region(inspection, ("Help All",))
        helped = False
        if help_all is not None and not outcome["nothing_pending"]:
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, help_all, taps, stop_event,
                require_transition=False)
            helped = True
            outcome = alliance_help_outcome(
                str(inspection.get("text") or ""),
                inspection.get("regions", []))
            if not outcome["proven"]:
                fresh = self._wait_destination(
                    instance_id, adb_path, adb_serial, inspection,
                    lambda frame: alliance_help_outcome(
                        str(frame.get("text") or ""),
                        frame.get("regions", []))["proven"],
                    timeout=3.0, description="alliance_help_outcome",
                    stop_event=stop_event)
                fresh_outcome = alliance_help_outcome(
                    str(fresh.get("text") or ""),
                    fresh.get("regions", []))
                if fresh_outcome["proven"]:
                    inspection, outcome = fresh, fresh_outcome
        if not outcome["proven"]:
            raise RuntimeError(
                "[alliance_help_unverified] Alliance Help was opened"
                + (" and Help All tapped once" if helped else "")
                + " but no help outcome evidence appeared (expected "
                "'successfully provided help' or 'no pending help "
                "requests'). Help All was not repeated.")
        # Back to the hub (arrow has no OCR label): proven help
        # surface only, at most two Backs, hub proof required.
        for _ in range(2):
            if alliance_hub_proof(
                    str(inspection.get("text") or ""),
                    inspection.get("regions", []))["proven"]:
                break
            inspection = self._alliance_android_back(
                instance_id, routine, adb_path, adb_serial, taps,
                stop_event)
        if not alliance_hub_proof(
                str(inspection.get("text") or ""),
                inspection.get("regions", []))["proven"]:
            raise RuntimeError(
                "[alliance_help_exit_unverified] Help outcome was "
                "proven but the return to the Alliance hub was not; "
                "routine isolation will recover the nest HUD.")
        return inspection, {
            "help_all_sent": helped,
            # Proven help: Help All tapped once (only when pending was
            # evidenced) and outcome evidence appeared after -- success
            # phrase or pending verifiably cleared. Tap alone is not.
            "help_proven": bool(helped and outcome["proven"]),
            "nothing_pending": bool(outcome["nothing_pending"]
                                    and not helped),
            "evidences": outcome["evidences"],
        }

    def _alliance_gift_claim(self, instance_id, routine, adb_path,
                             adb_serial, inspection, taps, options,
                             stop_event=None):
        """Gift Level claim: badge evidence -> Claim All, never Delete.

        The tile reads "Gift Level: N" (exact-label match missed it)
        and its badge sits at the tile's top-right, far from the
        label box the old red-dot check sampled. Badge evidence is a
        red badge or a numeric badge in the tile row; Claim All is
        the exact gold control, Delete All is never tapped.
        Returns (hub_inspection, claims, checked, outcome_evidence).
        A Claim All tap alone never counts: claims=1 only with outcome
        evidence (claimed phrase, or Claim All cleared from the gift
        panel). Tapped-but-unproven raises named, never re-taps.
        """
        gift_region = None
        for region in inspection.get("regions", []):
            if isinstance(region, dict) and str(
                    region.get("label") or "").casefold().startswith(
                        "gift level"):
                gift_region = region
                break
        if gift_region is None:
            return inspection, 0, False, []
        if options.get("claim_gift_level_red_dot_only", True):
            image = inspection.get("image")
            badge = bool(image is not None and has_red_notification_badge(
                image, gift_region))
            if not badge:
                gift_cy = (float(gift_region.get("top") or 0)
                           + float(gift_region.get("height") or 0) / 2)
                gift_right = (float(gift_region.get("left") or 0)
                              + float(gift_region.get("width") or 0))
                for region in inspection.get("regions", []):
                    if not isinstance(region, dict):
                        continue
                    label = str(region.get("label") or "").strip()
                    if not label.isdigit():
                        continue
                    cy = (float(region.get("top") or 0)
                          + float(region.get("height") or 0) / 2)
                    if (abs(cy - gift_cy) <= 90
                            and float(region.get("left") or 0)
                            >= gift_right - 40):
                        badge = True
                        break
            if not badge:
                return inspection, 0, False, []
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, gift_region, taps, stop_event,
            require_transition=False)
        # Exact "Claim All" only: adding "Claim" would arm
        # _best_region's universal gold-button fallback, which could
        # land on Delete All beside it. No OCR Claim All = no tap.
        claim = self._best_region(inspection, ("Claim All",))
        claims = 0
        outcome_evidence: list[str] = []
        if claim is not None and str(
                claim.get("label") or "").casefold() != "delete all":
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, claim, taps, stop_event,
                require_transition=False)
            for _attempt in range(2):
                text = str(inspection.get("text") or "").casefold()
                if any(phrase in text for phrase in (
                        "successfully claimed", "rewards claimed",
                        "claimed successfully", "claim successful",
                        "congratulations")):
                    outcome_evidence = ["gift_claimed_phrase"]
                    break
                labels = [str(r.get("label") or "").casefold()
                          for r in inspection.get("regions", [])
                          if isinstance(r, dict)]
                if "alliance gift" in text and \
                        "claim all" not in labels:
                    outcome_evidence = ["claim_all_cleared"]
                    break
                if _attempt == 0:
                    inspection = self._capture_inspection(
                        instance_id, adb_path, adb_serial)
            if not outcome_evidence:
                raise RuntimeError(
                    "[alliance_gift_outcome_unverified] Gift Claim All "
                    "was tapped once but no outcome evidence appeared "
                    "(expected claimed phrase or Claim All cleared); "
                    "Claim All was not repeated.")
            claims = 1
        for _ in range(2):
            if alliance_hub_proof(
                    str(inspection.get("text") or ""),
                    inspection.get("regions", []))["proven"]:
                break
            inspection = self._alliance_android_back(
                instance_id, routine, adb_path, adb_serial, taps,
                stop_event)
        if not alliance_hub_proof(
                str(inspection.get("text") or ""),
                inspection.get("regions", []))["proven"]:
            raise RuntimeError(
                "[alliance_gift_exit_unverified] Gift Level was "
                "checked but the return to the Alliance hub was not "
                "proven; routine isolation will recover the HUD.")
        return inspection, claims, True, outcome_evidence

    def _execute_alliance_hub(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        """Alliance Hub and Alliance Tasks, dedicated proof executor.

        Alliance Hub: hub entry proof -> Gift Level Claim All (badge
        only) -> Alliance Help / Help All once -> verified HUD exit.
        Alliance Tasks: hub entry proof -> Help All once -> Alliance
        Tech resource donations (HOT node, gold right Donate only,
        attempts-proven per tap) -> verified HUD exit. Tasks used to
        run the generic OODA loop, which repeated the still-gold
        Help All tap to the 12-step limit (125.7s, no proof) and
        never donated; the hub branch for it was dead code.
        """
        instance_id = str(instance["id"])
        routine_key = str(task.get("routine_key") or "alliance_hub")
        if routine_key not in {"alliance_hub", "alliance_tasks"}:
            routine_key = "alliance_hub"
        routine = CATALOG[routine_key][0]
        taps: list[dict] = []
        inspection = self._alliance_enter_hub(
            instance_id, routine, routine_key, adb_path, adb_serial,
            taps, stop_event)
        gift_claims = 0
        gift_checked = False
        gift_outcome_evidence: list[str] = []
        donations = 0
        donation_already_done = False
        if routine_key == "alliance_hub":
            inspection, gift_claims, gift_checked, \
                gift_outcome_evidence = self._alliance_gift_claim(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, taps, options, stop_event)
        help_result = {"help_all_sent": False, "help_proven": False,
                       "nothing_pending": False, "evidences": []}
        if options.get("help_all_allies", True) or \
                routine_key == "alliance_tasks":
            inspection, help_result = self._alliance_help_once(
                instance_id, routine, adb_path, adb_serial,
                inspection, taps, stop_event)
        if routine_key == "alliance_tasks":
            try:
                max_donations = int(options.get(
                    "max_donations", options.get("donation_cap", 20)))
            except (TypeError, ValueError):
                max_donations = 20
            max_donations = max(1, min(20, max_donations))
            inspection, tech = self._complete_alliance_tech_donation(
                instance_id, routine, adb_path, adb_serial,
                inspection, taps, stop_event,
                max_donations=max_donations)
            donations = int(tech.get("donations") or 0)
            donation_already_done = bool(tech.get("already_done"))
            if not donations and not donation_already_done:
                raise RuntimeError(
                    "[alliance_tasks_donation_unverified] Alliance "
                    "Tasks proved help but no Alliance Tech donation "
                    "or verified already-done state; not reporting "
                    "success without outcome evidence.")
            # Detail modal -> tech tree -> hub: Back only from the
            # proven tech surface, hub/HUD proof required after.
            for _ in range(3):
                if alliance_hub_proof(
                        str(inspection.get("text") or ""),
                        inspection.get("regions", []))["proven"] or \
                        _is_nest_hud_scene(_inspection_scene(inspection)):
                    break
                inspection = self._alliance_android_back(
                    instance_id, routine, adb_path, adb_serial, taps,
                    stop_event)
        # Exit: isolation Backs only from a proven screen and verifies
        # the HUD (hub arrow has no OCR Back label), or raises named.
        if not _is_nest_hud_scene(_inspection_scene(inspection)):
            self._routine_isolation_recover(
                instance_id, adb_path, adb_serial, routine_key,
                phase="alliance_exit", stop_event=stop_event)
            inspection = self._capture_inspection(
                instance_id, adb_path, adb_serial)
        if not _is_nest_hud_scene(_inspection_scene(inspection)):
            # OCR-only HUD proof (fast frames carry no v4 scene).
            from .routine_isolation import classify_recovery
            if classify_recovery(inspection)["screen"] != "nest_hud":
                raise RuntimeError(
                    f"[alliance_exit_unverified] {routine} work was "
                    "proven but the return to the main nest HUD was "
                    "not verified.")
        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"{routine} pass: gift claims {gift_claims} "
            f"(checked={gift_checked}); help all "
            f"{'sent' if help_result['help_all_sent'] else 'nothing pending'}; "
            f"tech donations {donations}"
            + (" (already done)" if donation_already_done else "")
            + ". Returned to the nest HUD.")
        return {
            "executor": f"windows_adb_{routine_key}",
            "verified": True,
            "success": True,
            "gift_level_claims": gift_claims,
            "gift_checked": gift_checked,
            "gift_outcome_evidence": gift_outcome_evidence,
            "gift_claim_attempted": bool(gift_claims),
            "help_all_sent": help_result["help_all_sent"],
            "help_proven": help_result["help_proven"],
            "help_nothing_pending": help_result["nothing_pending"],
            "help_evidences": help_result["evidences"],
            "tech_donations": donations,
            "donation_already_done": donation_already_done,
            "tap_count": len(taps),
            "taps": taps,
        }

    def _execute_alliance_shop(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        instance_id = str(instance["id"])
        routine = CATALOG["alliance_shop"][0]
        taps: list[dict] = []
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        if not self._has_label(inspection, ("Alliance Shop", "Weekly Discount", "Stock")):
            inspection = self._navigate_sequence(
                instance_id, routine, adb_path, adb_serial,
                inspection, ("Alliance", "Alliance Shop"), taps, stop_event,
            )

        free_claims = 0
        coin_purchase = False
        coin_spent = 0
        daily_coin_spent_before = alliance_coin_spent_today(instance_id)
        daily_coin_budget = int(options.get("max_daily_coin_spend") or 0)
        # This optional action is for the single daily Alliance Shop quest.
        # Never purchase more than once per UTC day, even with a larger cap.
        remaining_coin_budget = (
            max(0, daily_coin_budget - daily_coin_spent_before)
            if daily_coin_spent_before == 0 else 0
        )
        selected_item = str(options.get("coin_purchase_item") or "")
        allowed_item = ALLIANCE_COIN_ITEM_CATALOG.get(selected_item)
        purchase_category = allowed_item["category"] if allowed_item else None

        for tab in ALLIANCE_SHOP_TABS:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Alliance Shop routine stopped by operator.")
            tab_region = self._best_region(inspection, (tab,))
            if tab_region is None:
                continue
            # A tab may already be selected; in that case the screen may not
            # fingerprint-change, but tapping the OCR-confirmed tab is harmless.
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, tab_region, taps, stop_event,
                require_transition=False,
            )
            if options.get("free_claims_enabled", True):
                for _ in range(20):
                    if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                        raise RuntimeError("HARD BLOCK: monetization screen detected in Alliance Shop.")
                    free_region = free_token_claim_region(
                        inspection["image"].width, inspection["image"].height,
                        inspection.get("regions", []),
                    )
                    if free_region is None:
                        break
                    inspection = self._tap_verified_region(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, free_region, taps, stop_event,
                    )
                    free_claims += 1

            if (
                options.get("coin_purchase_enabled", False) is True
                and not coin_purchase
                and tab == purchase_category
                and allowed_item is not None
            ):
                purchase_region = alliance_coin_purchase_region(
                    inspection["image"].width, inspection["image"].height,
                    inspection.get("regions", []), selected_item,
                    str(inspection.get("text") or ""),
                    max_daily_coin_spend=remaining_coin_budget,
                    enabled=True,
                )
                if purchase_region is not None:
                    expected_price = int(allowed_item["price"])
                    inspection = self._tap_verified_region(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, purchase_region, taps, stop_event,
                    )
                    modal_text = str(inspection.get("text") or "")
                    if (
                        selected_item.casefold() not in modal_text.casefold()
                        or "alliance coin" not in modal_text.casefold()
                        or str(expected_price) not in modal_text.replace(",", "")
                        or is_monetization_blocked(modal_text)
                    ):
                        raise RuntimeError(
                            "Alliance Coin purchase stopped: exact item, coin currency, price and safe confirmation were not all verified."
                        )
                    confirm = self._best_region(inspection, ("Confirm",))
                    if confirm is None:
                        raise RuntimeError("Alliance Coin purchase stopped: exact confirmation button was not OCR-confirmed.")
                    inspection = self._tap_verified_region(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, confirm, taps, stop_event,
                    )
                    coin_purchase = True
                    coin_spent = expected_price
                    record_execution_log(
                        instance_id, routine, "SUCCESS",
                        f"Alliance Coin purchase settled: {expected_price} coins for {selected_item}.",
                    )

        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"Alliance Shop pass: {free_claims} free/token claim(s); "
            + (f"one allowlisted Alliance Coin item purchased for {coin_spent} coins."
               if coin_purchase else "no Alliance Coin purchase was enabled and verified.")
            + f" UTC daily Alliance Coin spend: {daily_coin_spent_before + coin_spent}/{daily_coin_budget}.",
        )
        return {
            "executor": "windows_adb_alliance_shop",
            "verified": True,
            "free_claims": free_claims,
            "coin_purchase": coin_purchase,
            "coin_purchase_item": selected_item if coin_purchase else None,
            "coin_spent": coin_spent,
            "coin_spend_limit": daily_coin_budget,
            "coin_spent_today": daily_coin_spent_before + coin_spent,
            "coin_remaining_today": max(0, daily_coin_budget - daily_coin_spent_before - coin_spent),
            "tap_count": len(taps),
            "taps": taps,
        }

    def _event_safe_tap(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, region: dict, taps: list[dict], stop_event=None,
        *, allow_wish_plus: bool = False, allow_intro_confirm: bool = False,
    ) -> dict:
        from .event_center_suite import (
            BLOCKED_EVENT_LABELS, event_paid_surface_reason, event_safe_context_text,
        )
        label = str(region.get("label") or "").strip()
        raw_text = str(inspection.get("text") or "")
        is_wish_slot_plus = allow_wish_plus and label in {"+", "＋", "Plus"} and "Wish Reward" in raw_text
        is_intro_confirm = allow_intro_confirm and label == "Confirm" and re.search(r"\bIntro\b", raw_text, re.IGNORECASE)
        if ((label in BLOCKED_EVENT_LABELS and not (is_wish_slot_plus or is_intro_confirm))
                or (label in {"+", "＋", "Plus"} and not is_wish_slot_plus)):
            raise RuntimeError(f"Event Center hard block: paid or prohibited control '{label}' was not tapped.")
        safe_inspection = dict(inspection)
        safe_text = event_safe_context_text(str(inspection.get("text") or ""))
        if not _is_nest_hud_scene(_inspection_scene(inspection)):
            reason = event_paid_surface_reason(safe_text)
            if reason:
                raise RuntimeError(f"Event Center hard block: {reason}.")
            if has_diamond_purchase_prompt(safe_text):
                raise RuntimeError("Event Center hard block: Diamond/gem purchase surface detected.")
        # On the Nest HUD, ambient balance/event copy is not a purchase prompt.
        # The verified tap gate still rejects target-local spend markers/modals.
        safe_inspection["text"] = safe_text
        return self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            safe_inspection, region, taps, stop_event,
        )

    def _claim_event_red_dot_milestones(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None, *, max_claims: int = 30,
    ) -> tuple[dict, int]:
        """Claim only red-dot-backed Claim / Claim All / Claim More buttons."""
        from .event_center_suite import event_paid_surface_reason, event_safe_context_text, normalized_event_claims
        claimed = 0
        seen_pages: set[str] = set()
        scrolls = 0
        while claimed < max_claims:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Event Center milestone collection stopped by operator.")
            safe_text = event_safe_context_text(str(inspection.get("text") or ""))
            if not _is_nest_hud_scene(_inspection_scene(inspection)):
                reason = event_paid_surface_reason(safe_text)
                if reason:
                    raise RuntimeError(f"Event Center hard block: {reason}.")
                if has_diamond_purchase_prompt(safe_text):
                    raise RuntimeError("Event Center hard block: Diamond/gem purchase surface detected.")
            eligible = normalized_event_claims(inspection)
            if eligible:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, eligible[0], taps, stop_event,
                )
                claimed += 1
                continue
            fingerprint = str(inspection.get("fingerprint") or "")
            if not fingerprint or fingerprint in seen_pages or scrolls >= 8:
                break
            seen_pages.add(fingerprint)
            scrolled = self._safe_swipe_page(
                instance_id, routine, adb_path, adb_serial, inspection, stop_event,
            )
            if scrolled is None:
                break
            inspection = scrolled
            scrolls += 1
        return inspection, claimed

    def _run_alliance_flag_capture(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        text = str(inspection.get("text") or "")
        if re.search(r"\\bSigned\\s+Up\\b", text, re.IGNORECASE):
            return self._claim_event_red_dot_milestones(
                instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
            )[0], {"status": "completed", "registered": True, "reason": "Already signed up."}
        if not re.search(r"\\bSign[ -]?up\\b", text, re.IGNORECASE):
            return inspection, {"status": "blocked", "reason": "Sign-up phase was not OCR-confirmed."}
        button = self._best_region(inspection, ("Sign Up",))
        if button is None:
            return inspection, {"status": "blocked", "reason": "Exact Sign Up button was not visible."}
        inspection = self._event_safe_tap(
            instance_id, routine, adb_path, adb_serial, inspection, button, taps, stop_event,
        )
        if not re.search(r"\\bSigned\\s+Up\\b", str(inspection.get("text") or ""), re.IGNORECASE):
            return inspection, {"status": "needs_review", "registered": False, "reason": "Signed Up confirmation was not observed."}
        inspection, claims = self._claim_event_red_dot_milestones(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
        return inspection, {"status": "completed", "registered": True, "settlement_claims": claims}

    def _run_personal_activity(self, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
        inspection, claims = self._claim_event_red_dot_milestones(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
        return inspection, {"status": "completed", "phase_claims": claims, "phases_targeted": 7}

    def _run_improve_specialized_ant(self, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
        from .event_center_suite import event_safe_context_text
        text = event_safe_context_text(str(inspection.get("text") or ""))
        inspection, claims = self._claim_event_red_dot_milestones(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
        return inspection, {"status": "completed", "phase_claims": claims, "phases_targeted": 7, "sale_opened": False}

    def _run_ant_quiz(self, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
        import json
        from pathlib import Path
        from .event_center_suite import match_quiz_answer
        bank_path = Path(__file__).resolve().parents[1] / "data" / "ant_quiz_answers.json"
        try:
            bank = json.loads(bank_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bank = {}
        if not isinstance(bank, dict) or not bank:
            return inspection, {"status": "blocked", "reason": "Verified Ant Quiz answer bank is unavailable; quiz was not started."}
        progress = re.search(r"Progress\\s*[:：]?\\s*(\\d{1,2})\\s*/\\s*15", str(inspection.get("text") or ""), re.IGNORECASE)
        if not progress:
            return inspection, {"status": "blocked", "reason": "Progress X/15 was not OCR-confirmed."}
        completed = int(progress.group(1))
        if completed == 0:
            start = self._best_region(inspection, ("Start",))
            if start is None:
                return inspection, {"status": "blocked", "reason": "Start button was not visible."}
            inspection = self._event_safe_tap(instance_id, routine, adb_path, adb_serial, inspection, start, taps, stop_event)
        answered = 0
        while answered < 15 - completed:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Ant Quiz stopped by operator.")
            question = str(inspection.get("text") or "")
            # OCR adapters may expose structured question/choice metadata; plain
            # screen text is intentionally insufficient to guess an answer.
            from .event_center_suite import normalize_quiz_text
            normalized_screen = normalize_quiz_text(question)
            matched_question = next(
                (key for key in bank if normalize_quiz_text(key) and normalize_quiz_text(key) in normalized_screen),
                None,
            )
            if matched_question is None:
                return inspection, {"status": "needs_review", "answered": answered, "reason": "No exact verified Ant Quiz question matched OCR."}
            visible_choices = [
                str(region.get("label") or "").strip()
                for region in inspection.get("regions", [])
                if normalize_quiz_text(str(region.get("label") or "")) == normalize_quiz_text(bank[matched_question])
            ]
            answer = match_quiz_answer(matched_question, visible_choices, bank)
            if answer is None:
                return inspection, {"status": "needs_review", "answered": answered, "reason": "Verified answer was not an exact visible OCR choice."}
            choice = self._best_region(inspection, (answer,))
            if choice is None:
                return inspection, {"status": "needs_review", "answered": answered, "reason": "Verified answer choice was not visible as a tap target."}
            inspection = self._event_safe_tap(instance_id, routine, adb_path, adb_serial, inspection, choice, taps, stop_event)
            answered += 1
        inspection, claims = self._claim_event_red_dot_milestones(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
        return inspection, {"status": "completed", "answered": answered, "milestone_claims": claims}

    def _run_rare_hatchery(self, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
        text = str(inspection.get("text") or "")
        free_pull = self._best_region(inspection, ("Free Pull", "Daily Free Pull"))
        if free_pull is not None:
            inspection = self._event_safe_tap(instance_id, routine, adb_path, adb_serial, inspection, free_pull, taps, stop_event)
        inspection, claims = self._claim_event_red_dot_milestones(
            instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
        return inspection, {"status": "completed", "free_pull_attempted": free_pull is not None, "milestone_claims": claims, "diamond_spend": 0, "cash_spend": 0}

    def _run_specialized_ant_operation(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import parse_free_attempts
        actions = {"challenges": 0, "personal_claims": 0}
        counters = parse_free_attempts(str(inspection.get("text") or ""))
        if counters is None:
            return inspection, {"status": "blocked", "reason": "Free X/5 counter was not OCR-confirmed.", **actions}
        previous = counters["remaining"]
        while previous > 0:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Specialized Ant Operation stopped by operator.")
            challenge = self._best_region(inspection, ("Challenge",))
            if challenge is None:
                raise RuntimeError("Specialized Ant Operation: free attempts remain, but Challenge was not visible.")
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, challenge, taps, stop_event,
            )
            # Deploy only rows explicitly marked Deployable. No unknown ant or paid
            # refresh control is selected.
            deploy_count = 0
            for _ in range(8):
                deployable = self._best_region(inspection, ("Deployable",))
                if deployable is None:
                    break
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, deployable, taps, stop_event,
                )
                deploy_count += 1
            battle = self._best_region(inspection, ("Battle", "Start Battle", "Fight"))
            if battle is None:
                raise RuntimeError(
                    "Specialized Ant Operation: no OCR-confirmed Battle control appeared after Deployable selections."
                )
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, battle, taps, stop_event,
            )
            actions["challenges"] += 1
            # Close only an explicit result/continue control; do not dismiss unknown dialogs.
            for _ in range(4):
                text = str(inspection.get("text") or "")
                if re.search(r"\b(?:victory|battle complete|result)\b", text, re.IGNORECASE):
                    proceed = self._best_region(inspection, ("Continue", "Confirm", "Back", "Close X"))
                    if proceed is not None:
                        inspection = self._event_safe_tap(
                            instance_id, routine, adb_path, adb_serial, inspection, proceed, taps, stop_event,
                        )
                break
            counters = parse_free_attempts(str(inspection.get("text") or ""))
            if counters is None:
                raise RuntimeError("Specialized Ant Operation: Free X/5 counter disappeared after battle; stopping.")
            current = counters["remaining"]
            if current >= previous:
                raise RuntimeError("Specialized Ant Operation: free-attempt counter did not decrease; stopping to avoid repeats.")
            previous = current
        personal = self._best_region(inspection, ("Personal",))
        if personal is not None:
            from .auto_explorer import has_red_notification_badge
            if has_red_notification_badge(inspection["image"], personal):
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, personal, taps, stop_event,
                )
                inspection, count = self._claim_event_red_dot_milestones(
                    instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
                )
                actions["personal_claims"] += count
        return inspection, {"status": "completed", **actions, "free_remaining": previous}

    def _run_bug_flipper(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import crop_card64, dhash64, parse_stage_number
        from .vision_detectors import detect_event_card_grid
        stage = parse_stage_number(str(inspection.get("text") or ""))
        text = str(inspection.get("text") or "")
        if stage is None:
            return inspection, {"status": "blocked", "reason": "The current Bug Flipper stage (1–4) was not OCR-confirmed."}
        start = self._best_region(inspection, ("Start",))
        if start is not None:
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, start, taps, stop_event,
            )
        board_text = str(inspection.get("text") or "")
        if not re.search(r"\b4\s*[x×]\s*5\b|\b20\s*cards?\b", board_text, re.IGNORECASE):
            return inspection, {"status": "blocked", "reason": "The 4×5/20-card board label was not visible after Start."}
        cells = detect_event_card_grid(inspection["image"], rows=5, columns=4)
        if len(cells) != 20:
            return inspection, {"status": "blocked", "reason": "A unique 4×5 card grid could not be visually verified; no card was tapped."}
        initial_hashes = [dhash64(crop_card64(inspection["image"], cell)) for cell in cells]
        background_hash = max(set(initial_hashes), key=initial_hashes.count)
        if initial_hashes.count(background_hash) < 8:
            return inspection, {"status": "blocked", "reason": "The face-down card backs were not visually consistent."}
        # Keep the exact 64x64 crop as well as its dHash so each discovered
        # card identity is represented by both the requested image and hash.
        cache: dict[str, dict[str, Any]] = {}
        matched: set[int] = set()
        revealed = 0
        pairs = 0
        for index, cell in enumerate(cells):
            if index in matched:
                continue
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Bug Flipper solver stopped by operator.")
            region = {
                "label": "Event Card", "left": cell["left"], "top": cell["top"],
                "width": cell["width"], "height": cell["height"], "confidence": 100.0,
            }
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
            )
            revealed_crop = crop_card64(inspection["image"], cell)
            fingerprint = dhash64(revealed_crop)
            if fingerprint == background_hash:
                raise RuntimeError("Bug Flipper: a flipped card still matches the face-down back; refusing to cache an unreadable reveal.")
            prior = cache.get(fingerprint)
            if prior is not None and prior["index"] != index and prior["index"] not in matched:
                # The second reveal completes the pair. Re-tapping the first
                # revealed card could turn it face-down and undo the match.
                matched.update((prior["index"], index))
                cache.pop(fingerprint, None)
                pairs += 1
            else:
                cache[fingerprint] = {
                    "index": index,
                    "crop": revealed_crop.copy(),
                }
            revealed += 1
            if len(matched) == 20:
                break
        return inspection, {
            "status": "completed" if pairs == 10 else "partial",
            "stage": stage, "pairs_cleared": pairs, "cards_revealed": revealed,
            "remaining_pairs": 10 - pairs,
        }

    def _run_food_tussle(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import parse_attempts_left, parse_cookie_coordinates
        attempts = parse_attempts_left(str(inspection.get("text") or ""))
        coordinates = parse_cookie_coordinates(str(inspection.get("text") or ""))
        if attempts is None or attempts <= 0 or coordinates is None:
            return inspection, {"status": "blocked", "reason": "Attempts left and Cookie Coordinates were not both verified."}
        steal = self._best_region(inspection, ("Steal",))
        if steal is None:
            return inspection, {"status": "blocked", "reason": "Event-page Steal control was not OCR-confirmed."}
        inspection = self._event_safe_tap(
            instance_id, routine, adb_path, adb_serial, inspection, steal, taps, stop_event,
        )
        if "Cookie" not in str(inspection.get("text") or "") or parse_attempts_left(str(inspection.get("text") or "")) is None:
            raise RuntimeError("Food Tussle: the World Map Cookie popup and attempts counter were not confirmed.")
        map_steal = self._best_region(inspection, ("Steal",))
        if map_steal is None:
            raise RuntimeError("Food Tussle: the Cookie popup has no OCR-confirmed Steal button.")
        inspection = self._event_safe_tap(
            instance_id, routine, adb_path, adb_serial, inspection, map_steal, taps, stop_event,
        )
        preset = self._best_region(inspection, ("MELEE",))
        if preset is None:
            preset = self._best_region(inspection, ("Preset 1",))
        if preset is None:
            preset = self._best_region(inspection, ("Auto-Fill",))
        if preset is None:
            raise RuntimeError("Food Tussle: neither MELEE nor a verified fallback formation preset was visible.")
        inspection = self._event_safe_tap(
            instance_id, routine, adb_path, adb_serial, inspection, preset, taps, stop_event,
        )
        dispatch = self._best_region(inspection, ("Dispatch",))
        if dispatch is None:
            raise RuntimeError("Food Tussle: Dispatch was not OCR-confirmed after troop formation selection.")
        if not re.search(r"\b1\s*min(?:ute)?\b", str(inspection.get("text") or ""), re.IGNORECASE):
            raise RuntimeError("Food Tussle: the expected fixed 1-minute dispatch time was not OCR-confirmed.")
        inspection = self._event_safe_tap(
            instance_id, routine, adb_path, adb_serial, inspection, dispatch, taps, stop_event,
        )
        return inspection, {
            "status": "dispatched", "attempts_left_before": attempts,
            "cookie_coordinates": coordinates, "formation": str(preset.get("label") or ""),
        }

    def _run_strike_first(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        claims = 0
        visited = []
        entry = self._best_region(inspection, ("Alliance Pts Reward", "Alliance Points Reward"))
        if entry is not None:
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, entry, taps, stop_event,
            )
        for phase in range(1, 11):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Strike First phase sweep stopped by operator.")
            label = f"Phase {phase}"
            region = self._best_region(inspection, (label,))
            if region is None:
                scrolled = self._safe_swipe_page(
                    instance_id, routine, adb_path, adb_serial, inspection, stop_event,
                )
                if scrolled is not None:
                    inspection = scrolled
                    region = self._best_region(inspection, (label,))
            if region is None:
                continue
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
            )
            visited.append(phase)
            inspection, count = self._claim_event_red_dot_milestones(
                instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
            )
            claims += count
            # Bounded claim loop: a Claim button that never clears (or
            # re-renders identically) must not spin forever.  Deadline /
            # operator stop are checked every iteration.
            for _claim_attempt in range(25):
                self._check_deadline(instance_id, "strike_first_claim")
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Strike First claim loop stopped by operator.")
                free_claim = self._best_region(inspection, ("Claim",))
                if free_claim is None or not self._green_button_region(inspection, free_claim):
                    break
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, free_claim, taps, stop_event,
                )
                claims += 1
            back = self._best_region(inspection, ("Back", "Close X"))
            if back is not None and self._best_region(inspection, ("Phase 1", "Phase 2", "Phase 3", "Phase 4", "Phase 5", "Phase 6", "Phase 7", "Phase 8", "Phase 9", "Phase 10")) is None:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, back, taps, stop_event,
                )
        return inspection, {"status": "completed", "phases_visited": visited, "claims": claims}

    def _run_dream_manor(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import parse_free_attempts, parse_tray_count, choose_matching_triple, crop_card64, tile_signature64
        from .vision_detectors import detect_event_tile_regions
        free = parse_free_attempts(str(inspection.get("text") or ""))
        if free is None or free["remaining"] <= 0:
            return inspection, {"status": "blocked", "reason": "Free attempt counter was missing or zero."}
        rounds = 0
        triple_count = 0
        recovered = 0
        previous_free = free["remaining"]
        while previous_free > 0 and rounds < 5:
            start = self._best_region(inspection, ("Start",))
            if start is None:
                if rounds == 0:
                    return inspection, {"status": "blocked", "reason": "Dream Manor Start control was not verified."}
                break
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, start, taps, stop_event,
            )
            round_triples = 0
            for _move in range(40):
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Dream Manor solver stopped by operator.")
                board_text = str(inspection.get("text") or "")
                if re.search(r"\b(?:victory|completed|manor complete)\b", board_text, re.IGNORECASE):
                    break
                cells = detect_event_tile_regions(inspection["image"])
                tray_count = parse_tray_count(board_text)
                if len(cells) < 3 or tray_count is None:
                    break
                hashes = [tile_signature64(crop_card64(inspection["image"], cell)) for cell in cells]
                triple = choose_matching_triple(hashes, tray_count)
                if triple is None:
                    if tray_count >= 5 and re.search(r"\bFree\b", board_text, re.IGNORECASE):
                        free_button = next((
                            self._best_region(inspection, (label,))
                            for label in ("Free Discard", "Free Withdraw", "Free Refresh")
                            if self._best_region(inspection, (label,)) is not None
                        ), None)
                        if free_button is not None:
                            inspection = self._event_safe_tap(
                                instance_id, routine, adb_path, adb_serial, inspection, free_button, taps, stop_event,
                            )
                            recovered += 1
                            continue
                    break
                selected = 0
                # A tile's selection highlight changes its fingerprint, so use
                # the three verified initial positions for this single triple.
                for candidate in (cells[index] for index in triple):
                    region = {
                        "label": "Dream Manor Matching Tile",
                        "left": candidate["left"], "top": candidate["top"],
                        "width": candidate["width"], "height": candidate["height"], "confidence": 100.0,
                    }
                    inspection = self._event_safe_tap(
                        instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
                    )
                    selected += 1
                    current_tray = parse_tray_count(str(inspection.get("text") or ""))
                    if current_tray is None or current_tray > 7:
                        raise RuntimeError("Dream Manor: tray count became unreadable or exceeded seven slots.")
                if selected != 3:
                    break
                round_triples += 1
                triple_count += 1
            # The game must return to a free-attempt page before another Start.
            current_free = parse_free_attempts(str(inspection.get("text") or ""))
            if current_free is None:
                break
            if current_free["remaining"] >= previous_free:
                break
            previous_free = current_free["remaining"]
            rounds += 1
            if previous_free <= 0:
                break
        return inspection, {
            "status": "completed" if previous_free == 0 else "partial",
            "rounds_started": rounds, "triples_cleared": triple_count,
            "free_discards_or_withdrawals": recovered, "free_remaining": previous_free,
        }

    def _run_lucky_gold_egg(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import parse_hammer_count
        dismissed = 0
        if re.search(r"\bIntro\b", str(inspection.get("text") or ""), re.IGNORECASE):
            close = self._best_region(inspection, ("Confirm", "Close X", "X"))
            if close is not None:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, close, taps, stop_event,
                    allow_intro_confirm=True,
                )
                dismissed += 1
        wish = self._best_region(inspection, ("Wish Reward",))
        if wish is not None and re.search(r"\b(?:empty|select|choose)\b", str(inspection.get("text") or ""), re.IGNORECASE):
            plus = self._find_same_row_action(
                inspection, ("Wish Reward",), ("+", "Plus"), row_tolerance=44,
            )
            if plus is not None:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, plus, taps, stop_event,
                    allow_wish_plus=True,
                )
                reward = self._best_region(inspection, ("Wish Reward", "Select", "Choose"))
                if reward is not None:
                    inspection = self._event_safe_tap(
                        instance_id, routine, adb_path, adb_serial, inspection, reward, taps, stop_event,
                    )
        skip_text = str(inspection.get("text") or "")
        if re.search(r"Skip Animation.{0,24}(?:unchecked|off|\[ \])", skip_text, re.IGNORECASE):
            skip_label = self._best_region(inspection, ("Skip Animation",))
            if skip_label is not None:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, skip_label, taps, stop_event,
                )
        hammers = parse_hammer_count(str(inspection.get("text") or ""))
        cracked = 0
        if hammers is None:
            return inspection, {"status": "partial", "reason": "Owned Hammer count was not OCR-confirmed.", "intro_dismissed": dismissed}
        for _ in range(min(10, hammers)):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Lucky Gold Egg sweep stopped by operator.")
            egg = self._best_region(inspection, ("Uncracked Egg", "Gold Egg"))
            if egg is None:
                break
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, egg, taps, stop_event,
            )
            next_count = parse_hammer_count(str(inspection.get("text") or ""))
            if next_count is None or next_count >= hammers:
                raise RuntimeError("Lucky Gold Egg: hammer count did not decrease after the egg tap; stopping.")
            cracked += 1
            hammers = next_count
            if hammers <= 0:
                break
        return inspection, {"status": "completed", "hammers_used": cracked, "intro_dismissed": dismissed}

    def _run_lucky_gold_egg_pass(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        claims = 0
        visited = []
        for tab in ("Rewards", "Daily Quests", "Objective"):
            region = self._best_region(inspection, (tab,))
            if region is None:
                continue
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
            )
            visited.append(tab)
            inspection, count = self._claim_event_red_dot_milestones(
                instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
            )
            claims += count
        return inspection, {"status": "completed", "tabs_visited": visited, "claims": claims}

    def _run_aggression(
        self, instance_id: str, routine: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        from .event_center_suite import parse_key_count
        claims = 0
        visited = []
        for tab in ("Quest", "Daily Quest", "Advanced Quest", "Reward"):
            region = self._best_region(inspection, (tab,))
            if region is None:
                continue
            if tab in {"Daily Quest", "Advanced Quest", "Reward"} and not any(
                str(item.get("label") or "") == tab for item in inspection.get("regions", [])
            ):
                continue
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
            )
            visited.append(tab)
            inspection, count = self._claim_event_red_dot_milestones(
                instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
            )
            claims += count
        keys = parse_key_count(str(inspection.get("text") or ""))
        if keys is not None and keys > 0:
            chest = self._best_region(inspection, ("Aggression Chest", "Chest"))
            if chest is not None:
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial, inspection, chest, taps, stop_event,
                )
                open_button = self._best_region(inspection, ("Open",))
                if open_button is not None:
                    inspection = self._event_safe_tap(
                        instance_id, routine, adb_path, adb_serial, inspection, open_button, taps, stop_event,
                    )
        return inspection, {"status": "completed", "tabs_visited": visited, "claims": claims, "keys_owned": keys}

    def _run_event_center_module(
        self, event_name: str, instance_id: str, routine: str, adb_path: str,
        adb_serial: str, inspection: dict, taps: list[dict], stop_event=None,
    ) -> tuple[dict, dict]:
        handlers = {
            "Specialized Ant Operation": self._run_specialized_ant_operation,
            "Bug Flipper": self._run_bug_flipper,
            "Food Tussle": self._run_food_tussle,
            "Strike First": self._run_strike_first,
            "Dream Manor": self._run_dream_manor,
            "Lucky Gold Egg": self._run_lucky_gold_egg,
            "Lucky Gold Egg Pass": self._run_lucky_gold_egg_pass,
            "Aggression": self._run_aggression,
            "Alliance Flag Capture": self._run_alliance_flag_capture,
            "Personal Activity": self._run_personal_activity,
            "Improve Specialized Ant": self._run_improve_specialized_ant,
            "Ant Quiz": self._run_ant_quiz,
            "Rare Hatchery": self._run_rare_hatchery,
        }
        handler = handlers.get(event_name)
        if handler is None:
            return inspection, {"status": "scan_only", "reason": "No event-specific action handler is registered."}
        return handler(instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)

    def _execute_event_center_sweep(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        from .event_center_suite import (
            EVENT_MODULES_BY_TAB, EVENT_OPTION_KEYS, event_handler_for,
            event_module_enabled,
        )
        instance_id = str(instance["id"])
        routine = CATALOG["event_center_sweep"][0]
        taps: list[dict] = []
        inspected_tabs: list[str] = []
        visited_events: list[str] = []
        results: dict[str, dict] = {}
        claims = 0
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        if not self._has_label(inspection, ("Event Center", *EVENT_CENTER_TABS)):
            inspection = self._navigate_sequence(
                instance_id, routine, adb_path, adb_serial, inspection,
                ("More", "Event Center"), taps, stop_event,
            )

        for tab in ("Regular Events", "Holiday Events"):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Event Center rotating suite stopped by operator.")
            option_key = "regular_events_enabled" if tab == "Regular Events" else "holiday_events_enabled"
            if options.get(option_key, True) is not True:
                continue
            tab_region = self._best_region(inspection, (tab,))
            if tab_region is None:
                record_execution_log(instance_id, routine, "INFO", f"{tab}: tab label was not visible; skipped.")
                continue
            inspection = self._event_safe_tap(
                instance_id, routine, adb_path, adb_serial, inspection,
                tab_region, taps, stop_event,
            )
            inspected_tabs.append(tab)
            names = list(EVENT_MODULES_BY_TAB.get(tab, ()))
            # Preserve the pre-existing rotating event catalog when those legacy
            # entries are visible in either tab.
            names.extend(name for name in EVENT_CENTER_NAMES if name not in names)
            for event_name in names:
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Event Center rotating suite stopped by operator.")
                if not event_module_enabled(event_name, options):
                    results[event_name] = {
                        "status": "disabled",
                        "reason": "This event's Matrix checkbox is off; its event card and handler were skipped.",
                        "option_key": EVENT_OPTION_KEYS.get(event_name),
                    }
                    try:
                        from .event_intelligence import observe_event
                        observe_event(
                            instance_id, event_name, tab, "",
                            {"status": "disabled", "reason": "Individual Matrix checkbox is disabled."},
                            enabled=False,
                        )
                    except Exception as event_error:
                        log.debug("Disabled event state skipped for %s/%s: %s",
                                  instance_id, event_name, event_error)
                    record_execution_log(
                        instance_id, routine, "INFO",
                        f"{event_name}: skipped because its individual Matrix checkbox is disabled.",
                    )
                    continue
                event_region = self._best_region(inspection, (event_name,))
                if event_region is None:
                    continue
                # An exact known event title is sufficient to identify an active
                # module. Individual rewards still require their own red-dot proof.
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, event_region, taps, stop_event,
                )
                visited_events.append(event_name)
                handler_key = event_handler_for(event_name)
                try:
                    inspection, detail = self._run_event_center_module(
                        event_name, instance_id, routine, adb_path, adb_serial,
                        inspection, taps, stop_event,
                    )
                except RuntimeError as event_error:
                    event_reason = str(event_error)
                    if "resource guardian" in event_reason.casefold() or "reserve floor" in event_reason.casefold():
                        try:
                            from .event_intelligence import observe_event
                            event_text = " ".join(
                                str(region.get("label") or "") for region in inspection.get("regions", [])
                            )
                            event_text = " ".join((str(inspection.get("text") or ""), event_text))
                            observe_event(
                                instance_id, event_name, tab, event_text,
                                {"status": "resource_blocked", "reason": event_reason},
                                enabled=event_module_enabled(event_name, options),
                            )
                        except Exception as event_record_error:
                            log.debug("Blocked event state could not be persisted for %s/%s: %s",
                                      instance_id, event_name, event_record_error)
                    raise
                detail = dict(detail or {})
                inspection, event_claims = self._claim_event_red_dot_milestones(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, taps, stop_event,
                )
                claims += event_claims
                detail["additional_red_dot_claims"] = event_claims
                detail["handler"] = handler_key
                results[event_name] = detail
                try:
                    from .event_intelligence import observe_event
                    event_text = " ".join(
                        str(region.get("label") or "") for region in inspection.get("regions", [])
                    )
                    event_text = " ".join((str(inspection.get("text") or ""), event_text))
                    observe_event(
                        instance_id, event_name, tab, event_text, detail,
                        enabled=event_module_enabled(event_name, options),
                    )
                except Exception as event_error:
                    log.debug("Event Intelligence observation skipped for %s/%s: %s",
                              instance_id, event_name, event_error)
                record_execution_log(
                    instance_id, routine, "INFO",
                    f"{event_name}: {detail.get('status', 'scanned')}; "
                    f"{detail.get('reason', 'event module checked')}."
                )
                back_region = self._best_region(inspection, ("Back", "Close X"))
                if back_region is None:
                    raise RuntimeError(
                        f"{event_name}: no OCR-confirmed Back / Close X control was visible after its event pass."
                    )
                inspection = self._event_safe_tap(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, back_region, taps, stop_event,
                )
                if not self._has_label(inspection, (tab, "Regular Events", "Holiday Events")):
                    # A tab can re-render after returning. Reopen only via visible controls.
                    event_center = self._best_region(inspection, ("Event Center",))
                    if event_center is not None:
                        inspection = self._event_safe_tap(
                            instance_id, routine, adb_path, adb_serial,
                            inspection, event_center, taps, stop_event,
                        )
                    tab_region = self._best_region(inspection, (tab,))
                    if tab_region is None:
                        raise RuntimeError(f"Event Center could not be restored to {tab} after {event_name}.")
                    inspection = self._event_safe_tap(
                        instance_id, routine, adb_path, adb_serial,
                        inspection, tab_region, taps, stop_event,
                    )
        # Exit the Event Center cleanly: ending stranded in this menu
        # makes the next Daily Farm routine's preflight traceback
        # (and possibly fail) instead of running.
        for _ in range(3):
            if _is_nest_hud_scene(_inspection_scene(inspection)):
                break
            inspection = self._tap_back_once(
                instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
            ) or inspection
        if not _is_nest_hud_scene(_inspection_scene(inspection)):
            raise RuntimeError(
                "Event Center sweep finished, but the return to the main "
                "nest HUD was not verified.")
        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"Rotating Event Center pass: {len(inspected_tabs)} tab(s), "
            f"{len(visited_events)} event module(s), {claims} red-dot claim(s). "
            "Returned to the nest HUD.",
        )
        return {
            "executor": "windows_adb_event_center_rotating_suite",
            "verified": True,
            "returned_to_nest": True,
            "tabs_inspected": inspected_tabs,
            "events_visited": visited_events,
            "event_results": results,
            "red_dot_claims": claims,
            "tap_count": len(taps),
            "taps": taps,
            "diamond_spend": 0,
            "dollar_spend": 0,
        }

    def _execute_arena(
        self,
        task: dict,
        instance: dict,
        options: dict,
        stop_event: threading.Event | None,
        adb_path: str,
        adb_serial: str,
    ) -> dict:
        instance_id = str(instance["id"])
        routine_label = CATALOG["arena"][0]
        taps: list[dict] = []
        attempts: dict[str, int] = {}
        skipped_modes: list[str] = []
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("[arena_diamond_blocked] HARD BLOCK: Diamond spend prompt detected before Arena navigation.")
        inspection = self._ensure_arena_view(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event,
        )

        inspection = self._return_to_arena_mode_list(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event,
        )
        for mode in arena_modes_to_run(options):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Arena execution stopped by operator.")
            inspection = self._return_to_arena_mode_list(
                instance_id, adb_path, adb_serial, inspection, taps, stop_event,
            )
            mode_region = self._best_region(inspection, (mode,))
            if mode_region is None:
                skipped_modes.append(mode)
                record_execution_log(
                    instance_id, routine_label, "WARN",
                    f"Skipped {mode}: exact mode label was not OCR-confirmed on the Arena mode list.",
                )
                continue
            inspection = self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, mode_region, taps, stop_event,
            )
            inspection, rank_claims = self._claim_arena_rank_rewards(
                instance_id, routine_label, adb_path, adb_serial,
                inspection, taps, stop_event,
            )
            completed = 0
            for _attempt in range(ARENA_FREE_ATTEMPTS_PER_MODE):
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Arena execution stopped by operator.")
                if self._arena_mode_list_visible(inspection):
                    raise RuntimeError(f"{mode}: Arena returned to the mode list before all free attempts were verified.")
                if not self._has_label(inspection, (mode,)):
                    # Some game variants hide the mode title in the attempt view.
                    # A row-matched Free + action control is still required.
                    if arena_free_action_region(
                        inspection["image"].width, inspection["image"].height,
                        inspection.get("regions", []),
                    ) is None:
                        raise RuntimeError(f"{mode}: mode screen no longer has an OCR-confirmed free-attempt action.")
                inspection = self._complete_arena_free_attempt(
                    instance_id, adb_path, adb_serial,
                    inspection, mode, taps, stop_event,
                )
                completed += 1
                attempts[mode] = completed
            record_execution_log(
                instance_id, routine_label, "INFO",
                f"{mode}: completed {completed}/{ARENA_FREE_ATTEMPTS_PER_MODE} OCR-verified free attempt(s).",
            )
            # A mode can end in a result screen or return directly to the mode list.
            # Exit a nested mode only through a visible, OCR-confirmed control.
            inspection = self._return_to_arena_mode_list(
                instance_id, adb_path, adb_serial, inspection, taps, stop_event,
            )

        if options.get("exchange_shop_enabled", False) is True:
            shop_region = self._best_region(inspection, (ARENA_EXCHANGE_SHOP,))
            if shop_region is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine_label, adb_path, adb_serial,
                    inspection, shop_region, taps, stop_event,
                )
                if options.get("exchange_shop_free_token_only") is True:
                    inspection, shop_claims = self._claim_free_token_shop_items(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, taps, stop_event,
                    )
                else:
                    shop_claims = 0
                return_region = self._best_region(inspection, ("Back", "Close X"))
                if return_region is not None:
                    inspection = self._tap_verified_region(
                        instance_id, routine_label, adb_path, adb_serial,
                        inspection, return_region, taps, stop_event,
                    )
            else:
                shop_claims = 0
                record_execution_log(instance_id, routine_label, "INFO",
                                     "Exchange Shop skipped: exact OCR label was not visible.")
        else:
            shop_claims = 0

        if not attempts and not shop_claims:
            raise RuntimeError(
                "[arena_no_mode_proven] Arena: no mode was OCR-proven/run "
                f"(skipped={skipped_modes}); not reported as success.")
        record_execution_log(
            instance_id, routine_label, "SUCCESS",
            "Arena pass finished: "
            + ", ".join(f"{mode} {attempts.get(mode, 0)}/3 free attempts" for mode in arena_modes_to_run(options))
            + f"; {shop_claims} free/token Exchange Shop item(s) claimed.",
        )
        return {
            "executor": "windows_adb_arena",
            "verified": True,
            "attempts": attempts,
            "skipped_modes": skipped_modes,
            "destination_proof": {"modes_run": sorted(attempts)},
            "shop_items_claimed": shop_claims,
            "tap_count": len(taps),
            "taps": taps,
        }

    def _execute_pre_sleep_shield_check(
        self, task: dict, instance: dict, options: dict,
        adb_path: str, adb_serial: str,
        routine_label: str = "Pre-Sleep Shield Check",
        rules: dict | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict:
        """OCR shield watch; bedtime remains read-only, KE permits a verified free bubble."""
        instance_id=str(instance["id"])
        inspection=self._capture_inspection(instance_id,adb_path,adb_serial)
        text=str(inspection.get("text") or "")
        if has_diamond_purchase_prompt(text):
            raise RuntimeError(routine_label+" stopped at a monetization prompt.")
        if not re.search(r"shield|peace protection",text,re.IGNORECASE):
            record_execution_log(instance_id,routine_label,"ERROR",
                "No shield status was visible on the current screen; timer state could not be verified.")
            raise RuntimeError(routine_label+" could not verify visible shield status.")
        remaining=shield_timer_seconds(text)
        if remaining is None:
            record_execution_log(instance_id,routine_label,"ERROR",
                "Shield wording was visible, but no readable expiration timer was found.")
            raise RuntimeError(routine_label+" could not read the visible shield timer.")

        override=(rules or {}).get("under_attack_override",{})
        threshold=int(override.get("shield_threshold_minutes",15))*60
        automatic=bool(override.get("enabled") and override.get("auto_bubble")
                       and override.get("pause_outbound_marches"))
        taps=[]
        bubble_verified=False
        if automatic and remaining<=threshold:
            free_shield_visible=bool(re.search(
                r"free\s+(?:peace\s+)?shield|(?:peace\s+)?shield\s+(?:item\s+)?free",
                text,re.IGNORECASE,
            ))
            free_region=self._best_region(inspection,("Free",)) if free_shield_visible else None
            if free_region is not None:
                after=self._tap_verified_region(
                    instance_id,"Kill Event Free Shield",adb_path,adb_serial,
                    inspection,free_region,taps,stop_event,
                )
                after_text=str(after.get("text") or "")
                if has_diamond_purchase_prompt(after_text):
                    _pause_outbound_for_emergency(
                        instance_id,"A monetization prompt appeared after the Free Shield tap.",stop_event,
                    )
                    raise RuntimeError("Kill Event Free Shield stopped at a monetization prompt; no purchase control was tapped.")
                renewed=shield_timer_seconds(after_text)
                bubble_verified=renewed is not None and renewed>remaining
                if not bubble_verified:
                    record_execution_log(instance_id,routine_label,"ERROR",
                        "Free Shield control was tapped, but the OCR timer did not confirm a renewed shield.")
            else:
                record_execution_log(instance_id,routine_label,"WARN",
                    "Shield fell below the lockdown threshold, but a clearly labeled Free Shield control was not visible.")
            _pause_outbound_for_emergency(
                instance_id,
                f"Kill Event shield watch reached {remaining//60} minute(s), below the {threshold//60}-minute threshold.",
                stop_event,
            )
            if not bubble_verified:
                raise RuntimeError(
                    "Kill Event lockdown paused outbound automation; a free Shield could not be confirmed. "
                    "No Diamonds were spent."
                )

        current=shield_timer_seconds(str((after if taps else inspection).get("text") or ""))
        level="WARN" if current is not None and current<=threshold else "SUCCESS"
        record_execution_log(instance_id,routine_label,level,
            f"Shield timer verified at {current//60 if current is not None else remaining//60} minute(s); "
            +("a Free Shield renewal was OCR-confirmed and outbound automation was paused."
              if bubble_verified else "read-only check completed; no control was tapped and no Diamonds were spent."))
        return {
            "executor":"windows_adb_shield_watch",
            "verified":True,
            "shield_seconds_remaining":current if current is not None else remaining,
            "free_bubble_verified":bubble_verified,
            "tap_count":len(taps),
            "taps":taps,
        }

    @staticmethod
    def _bazaar_row_center(region: dict) -> tuple[float, float]:
        return (
            float(region.get("left", 0)) + float(region.get("width", 0)) / 2,
            float(region.get("top", 0)) + float(region.get("height", 0)) / 2,
        )

    def _bazaar_amount_field(self, inspection: dict, resource: str) -> dict | None:
        """Find one unambiguous editable numeric value to the right of its resource label."""
        aliases = {
            "food": {"food"},
            "leaf": {"leaf"},
            "water": {"water"},
            "fungus": {"fungus", "fungi"},
        }
        wanted = aliases[resource]
        labels = [
            item for item in inspection.get("regions", [])
            if re.sub(r"[^a-z0-9]", "", str(item.get("label") or "").casefold()) in wanted
        ]
        if len(labels) != 1:
            return None
        label = labels[0]
        label_x, label_y = self._bazaar_row_center(label)
        tolerance = max(22.0, float(label.get("height", 1)) * 2.0)
        numeric = []
        for item in inspection.get("regions", []):
            value = str(item.get("label") or "").strip()
            if not re.fullmatch(r"[0-9][0-9,]*", value):
                continue
            center_x, center_y = self._bazaar_row_center(item)
            if center_x > label_x and abs(center_y - label_y) <= tolerance:
                numeric.append(item)
        if len(numeric) != 1:
            return None
        return numeric[0]

    def _set_bazaar_resource_amount(
        self, instance_id: str, adb_path: str, adb_serial: str,
        inspection: dict, resource: str, amount: int,
        taps: list[dict], stop_event=None,
    ) -> dict:
        """Replace a verified numeric field using digits only, then OCR-verify the exact value."""
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise RuntimeError(f"Bazaar {resource}: allocation is not a safe non-negative integer.")
        field = self._bazaar_amount_field(inspection, resource)
        if field is None:
            raise RuntimeError(f"Bazaar {resource}: unique editable amount field was not OCR-confirmed.")
        # Focus only the numeric control paired with this resource; never type a
        # name, arbitrary phrase, or action command into the game.
        self._tap_verified_region(
            instance_id, "Bazaar — Resource Transport Caravan", adb_path, adb_serial,
            inspection, field, taps, stop_event, require_transition=False,
        )
        serial = str(adb_serial).strip() if isinstance(adb_serial, str) else f"127.0.0.1:{int(adb_serial)}"
        commands = (
            [adb_path, "-s", serial, "shell", "input", "keyevent", "123"],
            [adb_path, "-s", serial, "shell", "input", "keyevent", *("67" for _ in range(20))],
            [adb_path, "-s", serial, "shell", "input", "text", str(amount)],
        )
        for command in commands:
            result = run_hidden(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=8, check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Bazaar {resource}: numeric amount input failed: "
                    + (result.stderr or result.stdout or "ADB input error").strip()[:220]
                )
        # Dismiss the on-screen numeric keyboard before OCR-verifying the row;
        # this avoids confusing keyboard digits with adjacent resource fields.
        result = run_hidden(
            [adb_path, "-s", serial, "shell", "input", "keyevent", "4"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=8, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Bazaar {resource}: keyboard dismissal failed; dispatch blocked.")
        updated = self._capture_inspection(instance_id, adb_path, adb_serial)
        verified_field = self._bazaar_amount_field(updated, resource)
        if verified_field is None or parse_compact_amount(str(verified_field.get("label") or "")) != amount:
            raise RuntimeError(f"Bazaar {resource}: value changed or the amount form closed when dismissing the keyboard.")
        return updated

    def _execute_supply_caravan(
        self, task: dict, instance: dict, options: dict,
        adb_path: str, adb_serial: str,
    ) -> dict:
        """Send only verified Bazaar surplus to an exact configured Main Nest."""
        instance_id = str(instance["id"])
        routine = "Bazaar — Resource Transport Caravan"
        if options.get("auto_read_bazaar_transport_terms") is not True:
            raise RuntimeError("Auto-Read Bazaar Transport Cap & Tax % must remain enabled; Bazaar transport is blocked.")
        if options.get("strict_zero_diamond_spend") is not True:
            raise RuntimeError("Bazaar — Resource Transport Caravan is hard-locked to zero Diamond spending.")
        if options.get("require_idle_march_queue") is not True:
            raise RuntimeError("Bazaar — Resource Transport Caravan requires a verified idle march queue.")
        target = str(options.get("target_main_nest_name") or "").strip()
        coords = str(options.get("target_main_nest_coords") or "").strip()
        if not target:
            raise RuntimeError("Configure the exact Main Nest name before enabling Bazaar — Resource Transport Caravan.")
        if coords and not re.fullmatch(r"\d{1,3}\s*,\s*\d{1,3}", coords):
            raise RuntimeError("Bazaar — Resource Transport Caravan optional coordinates must use exact X,Y format.")

        # Preflight current balances and an entirely idle march queue before
        # entering Bazaar. Missing OCR never defaults to zero.
        hud = self._capture_inspection(instance_id, adb_path, adb_serial)
        hud_text = str(hud.get("text") or "")
        if has_diamond_purchase_prompt(hud_text):
            raise RuntimeError("HARD BLOCK: Diamond/premium surface detected; Bazaar — Resource Transport Caravan stopped.")
        from .farm_ledger import parse_farm_ocr
        from .gameplay_suite import parse_march_queue
        readings = parse_farm_ocr(hud_text)
        queue = parse_march_queue(hud_text)
        if queue is None:
            raise RuntimeError("Bazaar — Resource Transport Caravan requires a live OCR March Queue counter (X/5).")
        if queue["active_marches"] != 0 or queue["available_marches"] != queue["max_marches"]:
            raise RuntimeError(
                f"Bazaar — Resource Transport Caravan paused: March Queue is {queue['active_marches']}/{queue['max_marches']}; "
                "all march slots must be idle before transport."
            )
        floors = {
            "food": int(options["keep_food"]),
            "leaf": int(options["keep_leaf"]),
            "water": int(options["keep_water"]),
            "fungus": int(options["keep_fungus"]),
        }
        missing = [resource for resource in floors if readings.get(resource) is None]
        if missing:
            raise RuntimeError("Bazaar — Resource Transport Caravan needs fresh OCR totals for: " + ", ".join(missing) + ".")
        balances = {resource: int(readings[resource]) for resource in floors}
        surplus = {resource: max(0, balances[resource] - floors[resource]) for resource in floors}
        if not any(surplus.values()):
            return {
                "executor": "windows_adb_bazaar_supply_caravan",
                "verified": True,
                "dispatched": False,
                "reason": "All resource balances are at or below their reserve floors.",
                "surplus": surplus,
                "tap_count": 0,
                "taps": [],
                "diamond_spend": 0,
            }

        taps: list[dict] = []
        inspection = self._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Bazaar", taps, None,
        )
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: Bazaar displayed a Diamond/premium purchase surface.")
        terms = parse_bazaar_transport_terms(str(inspection.get("text") or ""))
        if terms is None:
            raise RuntimeError("Bazaar must visibly show both Transport Cap and Transport Fee %; transport blocked.")
        cap = int(terms["transport_cap"])
        fee = float(terms["transport_fee_percent"])
        transport_resources = self._best_region(inspection, ("Transport Resources",))
        if (
            transport_resources is None
            or not self._green_button_region(inspection, transport_resources)
            or self._bazaar_row_center(transport_resources)[1] < inspection["image"].height * 0.55
        ):
            raise RuntimeError("Bazaar: green bottom-right Transport Resources button was not verified.")
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection,
            transport_resources, taps, None,
        )
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: transport chooser exposed a Diamond/premium surface.")

        # The target member must be an exact name match, not a partial OCR match.
        name_key = re.sub(r"\s+", " ", target).strip().casefold()
        if not any(
            re.sub(r"\s+", " ", str(item.get("label") or "")).strip().casefold() == name_key
            for item in inspection.get("regions", [])
        ):
            member_tab = self._best_region(inspection, ("Alliance Member",))
            if member_tab is not None:
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection,
                    member_tab, taps, None,
                )
        destination_transport = None
        destination_pages = 0
        while destination_pages < 20:
            exact_members = [
                item for item in inspection.get("regions", [])
                if re.sub(r"\s+", " ", str(item.get("label") or "")).strip().casefold() == name_key
            ]
            if len(exact_members) > 1:
                raise RuntimeError("Bazaar — Resource Transport Caravan: exact Main Nest name appears more than once; destination is ambiguous.")
            if exact_members:
                if coords:
                    coordinate_pattern=r"(?<!\d)"+re.escape(re.sub(r"\s+","",coords))+r"(?!\d)"
                    coordinate_regions=[
                        item for item in inspection.get("regions",[])
                        if re.search(coordinate_pattern,re.sub(r"\s+","",str(item.get("label") or "")))
                    ]
                    if len(coordinate_regions)!=1:
                        raise RuntimeError("Bazaar: optional Main Nest coordinates were not uniquely OCR-confirmed in the Alliance Member list.")
                    name_x,name_y=self._bazaar_row_center(exact_members[0])
                    coord_x,coord_y=self._bazaar_row_center(coordinate_regions[0])
                    row_tolerance=max(24.0,float(exact_members[0].get("height",1))*2.0,
                                      float(coordinate_regions[0].get("height",1))*2.0)
                    if abs(coord_y-name_y)>row_tolerance:
                        raise RuntimeError("Bazaar: supplied Main Nest X,Y coordinates do not match the exact target's Alliance Member row.")
                destination_transport = self._find_same_row_action(
                    inspection, (str(exact_members[0].get("label") or ""),), ("Transport",),
                )
                if (
                    destination_transport is None
                    or not self._green_button_region(inspection, destination_transport)
                    or self._bazaar_row_center(destination_transport)[0] < inspection["image"].width * 0.55
                ):
                    raise RuntimeError("Bazaar — Resource Transport Caravan: target ally's same-row green Transport button was not verified.")
                break
            scrolled = self._safe_swipe_page(instance_id, routine, adb_path, adb_serial, inspection, None)
            if scrolled is None:
                break
            inspection = scrolled
            destination_pages += 1
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: a Diamond/premium surface appeared while paging Alliance Members.")
        if destination_transport is None:
            raise RuntimeError(f"Bazaar — Resource Transport Caravan: exact Main Nest '{target}' was not found in the Alliance Member list.")
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection,
            destination_transport, taps, None,
        )
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: target transport screen exposed a Diamond/premium surface.")
        if not re.search(re.escape(target), str(inspection.get("text") or ""), re.IGNORECASE):
            raise RuntimeError("Bazaar — Resource Transport Caravan: selected destination name is not visible after opening transport amounts.")

        allocations = allocate_bazaar_transport(balances, floors, cap, fee)
        if not any(allocations.values()):
            return {
                "executor": "windows_adb_bazaar_supply_caravan",
                "verified": True,
                "dispatched": False,
                "reason": "No surplus remained after the Transport Cap and fee-adjusted reserve floors.",
                "surplus": surplus,
                "transport_cap": cap,
                "transport_fee_percent": fee,
                "allocations": allocations,
                "tap_count": len(taps),
                "taps": taps,
                "diamond_spend": 0,
            }

        # Populate all four rows (including zeros) so a prefilled amount cannot
        # silently transport more than the configured surplus/cap allocation.
        for resource in ("food", "leaf", "water", "fungus"):
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: a purchase prompt appeared while entering transport amounts.")
            inspection = self._set_bazaar_resource_amount(
                instance_id, adb_path, adb_serial, inspection,
                resource, allocations[resource], taps, None,
            )
        if not re.search(re.escape(target), str(inspection.get("text") or ""), re.IGNORECASE):
            raise RuntimeError("Bazaar — Resource Transport Caravan: selected Main Nest name disappeared before dispatch.")
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: transport amount screen contains a Diamond/premium prompt.")

        # Re-read every amount immediately before dispatch; all fields must match
        # the approved payload and the post-fee totals must remain above floors.
        for resource, expected in allocations.items():
            field = self._bazaar_amount_field(inspection, resource)
            if field is None or parse_compact_amount(str(field.get("label") or "")) != expected:
                raise RuntimeError(f"Bazaar — Resource Transport Caravan: final {resource} amount changed or could not be verified.")
            fee_cost = math.ceil(expected * fee / 100.0)
            if balances[resource] - expected - fee_cost < floors[resource]:
                raise RuntimeError(f"Bazaar — Resource Transport Caravan: {resource} would fall below its reserve after the fee.")

        final_buttons = [
            item for item in inspection.get("regions", [])
            if str(item.get("label") or "").strip() == "Transport"
            and self._green_button_region(inspection, item)
            and self._bazaar_row_center(item)[1] >= inspection["image"].height * 0.55
        ]
        if len(final_buttons) != 1:
            raise RuntimeError("Bazaar — Resource Transport Caravan: a unique green bottom-right final Transport button was not verified.")
        record_execution_log(
            instance_id, routine, "INFO",
            f"Dispatching verified Bazaar surplus to exact Main Nest '{target}'; cap {cap:,}, fee {fee:g}%, "
            f"allocations {allocations}.",
        )
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection,
            final_buttons[0], taps, None,
        )
        final_text = str(inspection.get("text") or "")
        if not re.search(
            r"\b(?:transport\s+successful|transported\s+successfully|successfully\s+transported|transport\s+complete)\b",
            final_text, re.IGNORECASE,
        ):
            record_execution_log(
                instance_id, routine, "WARN",
                "Final Transport was tapped once with verified amounts, but the game did not expose an explicit success confirmation. "
                "Do not retry until the current transport status is inspected.",
            )
            raise RuntimeError("Bazaar — Resource Transport Caravan: final dispatch was attempted once but no explicit transport-success confirmation was visible.")
        record_execution_log(
            instance_id, routine, "SUCCESS",
            f"Transported verified Bazaar surplus to '{target}' with no Diamond spend.",
        )
        return {
            "executor": "windows_adb_bazaar_supply_caravan",
            "verified": True,
            "dispatched": True,
            "target_main_nest_name": target,
            "target_main_nest_coords": coords or None,
            "transport_cap": cap,
            "transport_fee_percent": fee,
            "balances_before": balances,
            "reserve_floors": floors,
            "surplus": surplus,
            "allocations": allocations,
            "tap_count": len(taps),
            "taps": taps,
            "diamond_spend": 0,
        }

    def _prepare_task_talent_tree(
        self, task: dict, instance_id: str, adb_path: str, adb_serial: str,
        routine_key: str, stop_event=None,
    ) -> list[dict]:
        """Switch only through an OCR-verified unlocked preset Activate/Use control."""
        from .automation import safe_options
        target = routine_talent_tree(routine_key)
        with connect() as db:
            row = db.execute(
                "SELECT sub_options_json FROM nest_routine_profiles WHERE nest_id=? AND routine_key='talents'",
                (task.get("nest_id"),),
            ).fetchone()
        try:
            stored = json.loads(row["sub_options_json"] or "{}") if row else {}
        except (ValueError, TypeError):
            stored = {}
        talent_options = safe_options("talents", stored)
        if routine_key == "talents" or talent_options.get("manual_override_enabled") is True:
            target = str(talent_options.get("talent_path", "Economy"))
        elif talent_options.get("auto_switch_by_task") is not True:
            return []
        if not target:
            return []
        try:
            return self._activate_talent_preset(
                instance_id, adb_path, adb_serial, target, stop_event,
            )
        except Exception as exc:
            if stop_event is not None and stop_event.is_set():
                raise
            message = str(exc).strip() or exc.__class__.__name__
            record_execution_log(
                instance_id, CATALOG.get(routine_key, CATALOG["talents"])[0], "WARN",
                f"Talent auto-switch skipped; continuing {routine_key} routine without changing presets: {message[:300]}",
            )
            # Prep taps the commander portrait; a failure inside
            # Commander Info must not strand the routine there (gear
            # prep already exits; talent prep did not).
            self._exit_commander_info(instance_id, adb_path, adb_serial, stop_event)
            return []

    def _prepare_task_commander_gear(
        self, task: dict, instance_id: str, adb_path: str, adb_serial: str,
        routine_key: str, stop_event=None,
    ) -> list[dict]:
        """Switch Commander Info gear to the activity-specific unlocked set."""
        from .automation import safe_options
        target = routine_commander_gear_set(routine_key)
        if not target:
            return []
        with connect() as db:
            row = db.execute(
                "SELECT sub_options_json FROM nest_routine_profiles WHERE nest_id=? AND routine_key='commander_info'",
                (task.get("nest_id"),),
            ).fetchone()
        try:
            stored = json.loads(row["sub_options_json"] or "{}") if row else {}
        except (ValueError, TypeError):
            stored = {}
        options = safe_options("commander_info", stored)
        if options.get("auto_switch_commander_gear") is not True:
            return []
        try:
            return self._activate_commander_gear_set(instance_id, adb_path, adb_serial, target, stop_event)
        except Exception as exc:
            if stop_event is not None and stop_event.is_set():
                raise
            record_execution_log(
                instance_id, CATALOG.get(routine_key, CATALOG["commander_info"])[0], "WARN",
                f"Commander gear auto-switch skipped; continuing {routine_key} without changing gear: {str(exc)[:300]}",
            )
            self._exit_commander_info(instance_id, adb_path, adb_serial, stop_event)
            return []

    def _exit_commander_info(self, instance_id, adb_path, adb_serial, stop_event=None) -> None:
        """Back out of Commander Info so a failed prep never strands the routine."""
        try:
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            if not re.search(r"Commander\s+Info|\bGear\b.*\bGene\b", str(inspection.get("text") or ""), re.IGNORECASE):
                return
            back = self._best_region(inspection, ("Back", "Close X"))
            if back is not None:
                self._tap_verified_region(instance_id, "Commander Info", adb_path, adb_serial,
                                          inspection, back, [], stop_event)
            else:
                # No located Back control: Android Back keyevent, never
                # a blind fixed-coordinate tap.
                from .adb_transport import run_adb_command
                serial = (str(adb_serial).strip()
                          if isinstance(adb_serial, str)
                          else f"127.0.0.1:{int(adb_serial)}")
                run_adb_command(adb_path, serial,
                                ["shell", "input", "keyevent", "4"], timeout=8)
        except Exception:
            pass

    @staticmethod
    def _in_commander_avatar_zone(inspection: dict, region: dict) -> bool:
        """Top-left portrait/VIP block opens Commander Info — forbidden for building taps."""
        try:
            w = inspection["image"].width; h = inspection["image"].height
            cx = (int(region["left"]) + int(region["width"])//2) / max(w,1)
            cy = (int(region["top"]) + int(region["height"])//2) / max(h,1)
            return cx < 0.20 and cy < 0.20
        except Exception:
            return False

    def _open_commander_info_from_portrait(
        self, instance_id: str, adb_path: str, adb_serial: str,
        inspection: dict, taps: list[dict], stop_event=None,
    ) -> dict:
        """Open Commander Info from the fixed top-left portrait anchor when needed."""
        screen_text = str(inspection.get("text") or "")
        if re.search(r"\bCommander\s+Info\b", screen_text, re.IGNORECASE):
            return inspection
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Direct execution stopped by operator.")
        image = inspection.get("image")
        if image is None or not getattr(image, "width", 0) or not getattr(image, "height", 0):
            raise RuntimeError("Commander portrait navigation paused: screenshot dimensions were unavailable.")
        x = max(0, min(image.width - 1, round(image.width * 0.065)))
        y = max(0, min(image.height - 1, round(image.height * 0.065)))
        self._tap(adb_path, adb_serial, x, y)
        taps.append({"label": "Commander Portrait", "x": x, "y": y,
                     "x_pct": 0.065, "y_pct": 0.065, "method": "verified_fixed_portrait_anchor"})
        record_execution_log(
            instance_id, "Commander Info", "INFO",
            "Opened Commander Info using the fixed top-left Commander Portrait anchor (6.5%, 6.5%).",
        )
        return self._capture_inspection(instance_id, adb_path, adb_serial)

    def _activate_commander_gear_set(
        self, instance_id: str, adb_path: str, adb_serial: str,
        target: str, stop_event=None,
    ) -> list[dict]:
        """Activate only an OCR-confirmed, unlocked Commander gear set."""
        routine = "Commander Info — Gear Set"
        taps: list[dict] = []
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        inspection = self._open_commander_info_from_portrait(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event,
        )
        status = ("Active", "Equipped", "Selected", "Current")
        if self._find_same_row_action(inspection, (target,), status) is not None:
            return taps
        if not re.search(r"\bGear\b", str(inspection.get("text") or ""), re.IGNORECASE):
            menu = self._best_region(inspection, ("Commander Info", "Commander"))
            if menu is None:
                opener = self._best_region(inspection, ("More",))
                if opener is not None:
                    inspection = self._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, opener, taps, stop_event)
                    menu = self._best_region(inspection, ("Commander Info", "Commander"))
            if menu is None:
                opener = self._best_region(inspection, ("Profile", "Avatar", "Commander Profile"))
                if opener is not None:
                    inspection = self._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, opener, taps, stop_event)
                    menu = self._best_region(inspection, ("Commander Info", "Commander"))
            if menu is None:
                raise RuntimeError("Commander gear switch paused: Commander Info was not OCR-confirmed.")
            inspection = self._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, menu, taps, stop_event)
        gear = self._best_region(inspection, ("Gear",))
        if gear is not None:
            inspection = self._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, gear, taps, stop_event)
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("Commander gear switch paused at a monetization surface.")
        if self._find_same_row_action(inspection, (target,), status) is not None:
            return taps
        unavailable = self._find_same_row_action(inspection, (target,), ("Locked", "Unlock", "Buy", "Purchase"))
        if unavailable is not None:
            raise RuntimeError(f"Commander gear switch paused: {target} preset is locked or paid.")
        activate = self._find_same_row_action(inspection, (target,), ("Equip", "Use", "Switch", "Apply", "Activate"))
        if activate is None or not self._green_button_region(inspection, activate):
            raise RuntimeError(f"Commander gear switch paused: no green unlocked {target} set action was verified.")
        inspection = self._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, activate, taps, stop_event)
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("Commander gear switch reached a purchase confirmation; it was not accepted.")
        if self._find_same_row_action(inspection, (target,), status) is None:
            raise RuntimeError(f"Commander gear switch could not verify {target} as active.")
        record_execution_log(instance_id, routine, "SUCCESS", f"Verified {target} Commander gear set active.")
        return taps

    @staticmethod
    def _green_button_region(inspection: dict, region: dict) -> bool:
        try:
            x = max(0, min(inspection["image"].width - 1, int(region["left"]) + int(region["width"]) // 2))
            y = max(0, min(inspection["image"].height - 1, int(region["top"]) + int(region["height"]) // 2))
            red, green, blue = inspection["image"].convert("RGB").getpixel((x, y))[:3]
            return green >= 80 and green > red * 1.18 and green > blue * 1.08
        except Exception:
            return False

    def _activate_talent_preset(
        self, instance_id: str, adb_path: str, adb_serial: str,
        target: str, stop_event=None,
    ) -> list[dict]:
        routine = CATALOG["talents"][0]
        taps: list[dict] = []
        inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
        inspection = self._open_commander_info_from_portrait(
            instance_id, adb_path, adb_serial, inspection, taps, stop_event,
        )
        # Talents is nested inside Commander Info, not on the main Nest HUD. Treat the screen as
        # the preset page only when the requested tree row is actually present.
        target_actions = ("Activate", "Use", "Select", "Active", "Selected", "Current")
        on_target_page = self._find_same_row_action(inspection, (target,), target_actions) is not None
        if not on_target_page:
            # Live Commander Info uses "Talent" (singular); retain "Talents"
            # for older layouts and OCR variants.
            talent_labels = ("Talent", "Talents")
            talent = self._best_region(inspection, talent_labels)
            if talent is None:
                more = self._best_region(inspection, ("More",))
                if more is not None:
                    inspection = self._tap_verified_region(
                        instance_id, routine, adb_path, adb_serial, inspection, more, taps, stop_event,
                    )
                    talent = self._best_region(inspection, talent_labels)
            if talent is None:
                raise RuntimeError("Talent auto-switch unavailable: no OCR-confirmed Talent/Talents menu control was visible in Commander Info.")
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, talent, taps, stop_event,
            )
        preset_tab = self._best_region(inspection, ("Preset", "Talent Preset", "Talent Presets"))
        if preset_tab is not None:
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, preset_tab, taps, stop_event,
            )
        active = self._find_same_row_action(
            inspection, (target,), ("Active", "Selected", "Current"),
        )
        if active is not None:
            return taps
        locked = self._find_same_row_action(inspection, (target,), ("Locked", "Unlock"))
        if locked is not None:
            raise RuntimeError(f"Talent auto-switch paused: the {target} preset is locked.")
        activate = self._find_same_row_action(
            inspection, (target,), ("Activate", "Use", "Select"),
        )
        if activate is None:
            raise RuntimeError(
                f"Talent auto-switch paused: no unlocked {target} preset with an exact Activate/Use/Select control was OCR-confirmed. "
                "No reset, purchase, or Diamond action was attempted."
            )
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection, activate, taps, stop_event,
        )
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("Talent preset activation reached a monetization prompt; no confirmation was tapped.")
        active = self._find_same_row_action(
            inspection, (target,), ("Active", "Selected", "Current"),
        )
        if active is None:
            raise RuntimeError(f"Talent preset activation was not verified as active: {target}.")
        record_execution_log(instance_id, routine, "SUCCESS", f"Verified unlocked {target} Talent preset is active.")
        return taps

    def _execute_building_upgrading(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        from .automation import BUILDING_UPGRADE_TARGETS
        instance_id = str(instance["id"])
        if (options.get("auto_follow_queen_prerequisites") is not True
                or options.get("require_resource_precheck") is not True
                or options.get("block_diamond_instant_upgrade") is not True):
            raise RuntimeError("Building Upgrades requires Queen prerequisite-following, RSS/special-material pre-checks, and a hard zero-Diamond instant-upgrade block.")
        selected = list(options.get("building_priority") or [])
        if options.get("auto_follow_queen_prerequisites") is True:
            # Process the configured supporting-building sweep before attempting Queen.
            # Each item is independently checked against live OCR and resource balances.
            selected = [name for name in selected if name != "Queen"] + ["Queen"]
        if not selected or any(name not in BUILDING_UPGRADE_TARGETS for name in selected):
            raise RuntimeError("Building Upgrades requires a non-empty exact building priority list.")
        taps: list[dict] = []
        upgraded: list[str] = []
        honor_upgraded: list[str] = []
        skipped: list[dict] = []
        for building in selected:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Building Upgrades stopped by operator.")
            inspection = self._navigate_to_building(
                instance_id, CATALOG["building_upgrading"][0], adb_path, adb_serial,
                building, taps, stop_event,
            )
            text = str(inspection.get("text") or "")
            if has_diamond_purchase_prompt(text):
                raise RuntimeError("HARD BLOCK: monetization prompt detected on the building screen.")
            precheck = building_upgrade_precheck(text, inspection.get("image"), inspection.get("regions", []))
            if not precheck["ok"]:
                reason = ("missing OCR requirements: " + ", ".join(precheck["missing"])
                          if precheck["missing"] else
                          "insufficient resources: " + ", ".join(precheck["shortages"])
                          if precheck["shortages"] else
                          "red shortage values: " + ", ".join(precheck["red_shortages"])
                          if precheck["red_shortages"] else
                          "resource row color could not be verified: " + ", ".join(precheck["unverified_color"]))
                skipped.append({"building": building, "reason": reason})
                record_execution_log(instance_id, CATALOG["building_upgrading"][0], "WARN",
                    f"{building} skipped before Upgrade; {reason}. No Diamond action was tapped.")
                self._return_via_ocr(instance_id, CATALOG["building_upgrading"][0],
                    adb_path, adb_serial, inspection, taps, stop_event)
                continue
            upgrade = self._best_region(inspection, ("Upgrade",))
            if upgrade is None or float(upgrade.get("confidence") or 0) < 85:
                skipped.append({"building": building, "reason": "No high-confidence Upgrade control was visible."})
                self._return_via_ocr(instance_id, CATALOG["building_upgrading"][0],
                    adb_path, adb_serial, inspection, taps, stop_event)
                continue
            diamond_row = self._find_same_row_action(
                inspection, ("Upgrade",), ("Diamond", "Instant Upgrade", "Instant"),
            )
            if diamond_row is not None or re.search(r"instant\s+upgrade|upgrade\s+instantly", text, re.IGNORECASE):
                skipped.append({"building": building, "reason": "Diamond instant-upgrade control detected; blocked."})
                self._return_via_ocr(instance_id, CATALOG["building_upgrading"][0],
                    adb_path, adb_serial, inspection, taps, stop_event)
                continue
            after = self._tap_verified_region(
                instance_id, CATALOG["building_upgrading"][0], adb_path, adb_serial,
                inspection, upgrade, taps, stop_event,
            )
            after_text = str(after.get("text") or "")
            if has_diamond_purchase_prompt(after_text):
                raise RuntimeError("Building Upgrade stopped after the normal Upgrade tap at a monetization prompt; no Diamond confirmation was tapped.")
            upgraded.append(building)
            record_execution_log(instance_id, CATALOG["building_upgrading"][0], "SUCCESS",
                f"{building}: resource/material pre-check passed and the OCR-confirmed normal Upgrade control was tapped.")
            if options.get("upgrade_building_honor_level") is True:
                honor_tab = self._best_region(after, ("Honor Level",))
                if honor_tab is not None:
                    after = self._tap_verified_region(
                        instance_id, CATALOG["building_upgrading"][0], adb_path, adb_serial,
                        after, honor_tab, taps, stop_event,
                    )
                    honor_text = str(after.get("text") or "")
                    if has_diamond_purchase_prompt(honor_text):
                        raise RuntimeError(f"{building}: Honor Level displayed a Diamond/premium prompt; stopped.")
                    if not honor_level_requirements_met(after):
                        skipped.append({
                            "building": building,
                            "honor_level": "skipped",
                            "reason": "Building Level and Mark of Honor were not both explicitly green and met.",
                        })
                        record_execution_log(instance_id, CATALOG["building_upgrading"][0], "INFO",
                            f"{building}: Honor Level skipped; Building Level / Mark of Honor requirements were not both green and met.")
                    else:
                        honor_upgrade = self._best_region(after, ("Upgrade",))
                        if (
                            honor_upgrade is None
                            or float(honor_upgrade.get("confidence") or 0) < 85
                            or not self._green_button_region(after, honor_upgrade)
                            or is_monetization_blocked(str(honor_upgrade.get("label") or ""))
                            or self._find_same_row_action(after, ("Upgrade",), ("Diamond", "Buy", "Instant Upgrade")) is not None
                        ):
                            skipped.append({
                                "building": building,
                                "honor_level": "skipped",
                                "reason": "No independently verified green Honor Level Upgrade control.",
                            })
                        else:
                            after = self._tap_verified_region(
                                instance_id, CATALOG["building_upgrading"][0], adb_path, adb_serial,
                                after, honor_upgrade, taps, stop_event,
                            )
                            if has_diamond_purchase_prompt(str(after.get("text") or "")):
                                raise RuntimeError(f"{building}: Honor Level upgrade reached a purchase prompt; no confirmation was accepted.")
                            honor_upgraded.append(building)
                            record_execution_log(instance_id, CATALOG["building_upgrading"][0], "SUCCESS",
                                f"{building}: Honor Level Upgrade tapped after green Building Level and Mark of Honor verification.")
            back = self._best_region(after, ("Back", "Close X"))
            if back is not None:
                self._tap_verified_region(
                    instance_id, CATALOG["building_upgrading"][0], adb_path, adb_serial,
                    after, back, taps, stop_event,
                )
            else:
                raise RuntimeError(f"{building}: Upgrade screen changed but a safe OCR-confirmed return control was not visible.")
        if not upgraded and not honor_upgraded:
            raise RuntimeError(
                "[building_upgrade_none_proven] Building Upgrading: no "
                f"building upgrade was proven; skipped={skipped}. "
                "Not reported as success.")
        return {
            "executor": "windows_adb_building_upgrade",
            # All-skipped is not SUCCESS (older bundle false SUCCESS).
            "success": bool(upgraded or honor_upgraded),
            "verified": bool(upgraded or honor_upgraded),
            "upgraded_buildings": upgraded,
            "honor_level_upgraded_buildings": honor_upgraded,
            "skipped_buildings": skipped,
            "tap_count": len(taps),
            "taps": taps,
            "diamond_spend": 0,
        }

    def _execute_snail(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        instance_id = str(instance["id"])
        routine = CATALOG["snail"][0]
        taps: list[dict] = []
        inspection = self._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Snail", taps, stop_event,
        )
        actions = (
            ("feed_food", ("Feed Food",)),
            ("give_water", ("Give Water",)),
            ("sun_bask", ("Sun", "Bask", "Sun / Bask")),
        )
        completed = []
        for option, labels in actions:
            if options.get(option) is not True:
                continue
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("HARD BLOCK: monetization prompt detected in the Snail menu.")
            region = self._best_region(inspection, labels)
            if region is None:
                continue
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
            )
            completed.append(option)
        claim = self._best_region(inspection, ("Free Claim",))
        if claim is None:
            claim = self._find_same_row_action(inspection, ("Free",), ("Claim",))
        if claim is not None and not has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event,
            )
            completed.append("claim_reward")
        if not completed:
            raise RuntimeError("Snail menu exposed none of the configured exact care controls or a free reward.")
        return {"executor":"windows_adb_snail_care","verified":True,
                "completed_actions":completed,"tap_count":len(taps),"taps":taps,"diamond_spend":0}

    def _execute_peanut(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        instance_id = str(instance["id"])
        routine = CATALOG["peanut"][0]
        taps: list[dict] = []
        inspection = self._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Peanut", taps, stop_event,
        )
        watered_back = 0
        if options.get("water_back_visitors_daily") is True:
            visitor = self._best_region(inspection, ("Visitor", "Visitors", "Watering Log", "Visitor Log"))
            if visitor is None:
                record_execution_log(instance_id, routine, "WARN",
                    "Peanut visitor log was not OCR-confirmed; skipped Water Back without tapping an unverified control.")
            else:
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection, visitor, taps, stop_event,
                )
            for _ in range(25 if visitor is not None else 0):
                text = str(inspection.get("text") or "")
                if has_diamond_purchase_prompt(text):
                    raise RuntimeError("HARD BLOCK: monetization prompt detected in Peanut visitor log.")
                if not re.search(r"\btoday\b", text, re.IGNORECASE):
                    break
                region = self._find_same_row_action(
                    inspection, ("Today", "Watered You", "Watered"), ("Water Back",),
                )
                if region is None:
                    break
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
                )
                watered_back += 1
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: monetization prompt detected in Peanut menu.")
        if options.get("free_water_harvest_enabled", True) is True:
            free_action = self._best_region(inspection, ("Free Water", "Harvest", "Harvest Peanut"))
            if free_action is not None and not has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial, inspection, free_action, taps, stop_event,
                )
        claim = self._best_region(inspection, ("Free Claim",))
        if claim is None:
            claim = self._find_same_row_action(inspection, ("Free",), ("Claim",))
        if claim is not None and not has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event,
            )
        # Fail closed (#222): no proven action is a named failure
        # (auto-labeled by the execute() funnel, #221), never a
        # success=False return that could read as completed.
        if not watered_back and not taps:
            raise RuntimeError(
                "[peanut_no_action_proven] Peanut menu exposed no Water Back, "
                "Free Water/Harvest, or Free Claim outcome; not a success.")
        return {"executor":"windows_adb_peanut_care",
                "success":True,"verified":True,
                "water_back_count":watered_back,"tap_count":len(taps),"taps":taps,"diamond_spend":0}

    def _swipe_training_carousel(self, instance_id, routine, adb_path, adb_serial,
                                 inspection, direction, taps, stop_event):
        """Scroll tier carousel: direction +1 reveals higher tiers (swipe
        left), -1 reveals lower tiers (swipe right). Anchored to visible
        tier labels row; never taps Train Now / commander avatar."""
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Train Ants stopped by operator.")
        image=inspection["image"]
        tier_rows=[r for r in inspection.get("regions",[])
                   if re.fullmatch(r"T\d{1,2}",str(r.get("label") or "").strip())]
        cy=int(sum(int(r.get("top",0))+int(r.get("height",0))/2 for r in tier_rows)/len(tier_rows)) if tier_rows else int(image.height*0.72)
        cy=max(int(image.height*0.60),min(int(image.height*0.82),cy))
        x_from=int(image.width*(0.72 if direction>0 else 0.28))
        x_to=int(image.width*(0.28 if direction>0 else 0.72))
        serial=str(adb_serial).strip()
        from .adb_transport import run_adb_command
        try:
            result=run_adb_command(adb_path,serial,
                ["shell","input","swipe",str(x_from),str(cy),str(x_to),str(cy),"400"],timeout=8)
        except OSError:
            result=run_hidden([adb_path,"-s",serial,"shell","input","swipe",
                               str(x_from),str(cy),str(x_to),str(cy),"400"],
                              capture_output=True,text=True,encoding="utf-8",
                              errors="replace",timeout=8,check=False)
        if result.returncode!=0:
            raise RuntimeError("Tier carousel swipe failed; training stopped without guessing.")
        taps.append({"label":"Tier carousel swipe","left":x_from,"top":cy,"width":1,"height":1})
        return self._capture_when_stable(
            instance_id,adb_path,adb_serial,inspection,0.55)

    def _select_training_tier(self, instance_id, routine, adb_path, adb_serial,
                              inspection, tier_choice, taps, stop_event):
        """Select configured tier in carousel, swiping window as needed.
        Returns (inspection, tier_label) or (inspection, None) if locked/absent."""
        for _attempt in range(6):
            selected=self._training_tier_region(inspection,tier_choice)
            if selected is not None:
                tier_label,tier_region=selected
                # Already selected? Title reads e.g. 'T1 Mover'.
                title=re.search(r"\b(T\d{1,2})\s+(?:Mover|Melee|Ranged|Haste)\b",
                                str(inspection.get("text") or ""))
                if title and title.group(1)==tier_label:
                    return inspection,tier_label
                inspection=self._tap_verified_region(
                    instance_id,routine,adb_path,adb_serial,inspection,tier_region,taps,stop_event)
                return inspection,tier_label
            if tier_choice=="Highest Unlocked (Auto)":
                return inspection,None
            visible=self._visible_training_tiers(inspection)
            if not visible:
                return inspection,None
            wanted=int(tier_choice[1:])
            if wanted<min(visible):
                inspection=self._swipe_training_carousel(
                    instance_id,routine,adb_path,adb_serial,inspection,-1,taps,stop_event)
            elif wanted>max(visible):
                inspection=self._swipe_training_carousel(
                    instance_id,routine,adb_path,adb_serial,inspection,+1,taps,stop_event)
            else:
                return inspection,None  # visible window but locked/greyed
        return inspection,None

    def _set_training_quantity(self, instance_id, routine, adb_path, adb_serial,
                               inspection, target_qty, max_qty, taps, stop_event):
        """Tap slider track at target/max, anchored to OCR +/- row.
        No-op when quantity unreadable or already at/above target."""
        parsed=self._training_quantity(inspection)
        if parsed is None or max_qty<=0:
            return inspection
        qty,_max=parsed
        if qty>=target_qty:
            return inspection
        image=inspection["image"]
        plus=None; minus=None
        for region in inspection.get("regions",[]):
            label=str(region.get("label") or "").strip()
            cy=int(region.get("top",0))+int(region.get("height",0))/2
            if not (image.height*0.68<=cy<=image.height*0.85):
                continue
            if label=="+" and plus is None:
                plus=region
            if label in {"-","−"} and minus is None:
                minus=region
        if plus is None:
            record_execution_log(instance_id,routine,"WARN",
                "Training slider '+' anchor not OCR-confirmed; quantity left as-is.")
            return inspection
        track_right=int(plus.get("left",0))-int(image.width*0.02)
        track_left=(int(minus.get("left",0))+int(minus.get("width",0))+int(image.width*0.04)) if minus else int(image.width*0.17)
        if track_right<=track_left:
            return inspection
        fraction=max(0.0,min(1.0,target_qty/max_qty))
        tap_x=int(track_left+fraction*(track_right-track_left))
        tap_y=int(plus.get("top",0))+int(plus.get("height",0))//2
        slider={"label":"Training quantity slider","left":tap_x-12,"top":tap_y-12,
                "width":24,"height":24,"confidence":95,"template_score":1.0}
        inspection=self._tap_verified_region(
            instance_id,routine,adb_path,adb_serial,inspection,slider,taps,stop_event,
            require_transition=False)
        parsed=self._training_quantity(inspection)
        if parsed is not None:
            record_execution_log(instance_id,routine,"INFO",
                f"Training quantity set to {parsed[0]}/{parsed[1]} (target {target_qty}).")
        return inspection

    def _handle_training_auto_use(self, instance_id, routine, adb_path, adb_serial,
                                  inspection, options, taps, stop_event):
        """Auto Use modal: resource boxes cover shortfall. Per setting:
        enabled -> verify checkbox, tap OK; disabled -> Cancel.
        Never diamonds: modal contains no Train Now; OK/Cancel exact labels.
        Returns (inspection, accepted_bool)."""
        if not self._is_auto_use_modal(inspection):
            return inspection,True
        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("HARD BLOCK: diamond prompt inside Auto Use modal; nothing tapped.")
        if options.get("auto_use_bag_resource_boxes") is True:
            checked=bool(re.search(r"(?:✓|✔|☑)\s*resource\s+boxes|resource\s+boxes[^\n]{0,24}(?:checked|on)",
                                   str(inspection.get("text") or ""),re.IGNORECASE))
            checkbox=self._best_region(inspection,
                ("Resource Boxes are automatically used during Auto Use","Resource Boxes","Checkbox"))
            if checkbox is not None and not checked:
                inspection=self._tap_verified_region(
                    instance_id,routine,adb_path,adb_serial,inspection,checkbox,taps,stop_event,
                    require_transition=False)
            ok=self._best_region(inspection,("OK",))
            if ok is None:
                raise RuntimeError("Auto Use: OK was not OCR-confirmed; modal not accepted.")
            image=inspection["image"]
            cx=int(ok.get("left",0))+int(ok.get("width",0))/2
            if cx<image.width*0.5:
                raise RuntimeError("Auto Use: OK not in expected right position; modal not accepted.")
            inspection=self._tap_verified_region(
                instance_id,routine,adb_path,adb_serial,inspection,ok,taps,stop_event)
            record_execution_log(instance_id,routine,"INFO",
                "Auto Use accepted: Bag resource boxes covered the training shortfall.")
            return inspection,True
        cancel=self._best_region(inspection,("Cancel",))
        if cancel is None:
            raise RuntimeError("Auto Use disabled but Cancel was not OCR-confirmed.")
        inspection=self._tap_verified_region(
            instance_id,routine,adb_path,adb_serial,inspection,cancel,taps,stop_event)
        record_execution_log(instance_id,routine,"WARN",
            "Auto Use cancelled: auto_use_bag_resource_boxes is off in Train Ants settings.")
        return inspection,False

    def _execute_train_ants(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str,
    ) -> dict:
        """Habitat panel flow (Antonio screenshots 2026-12-21): tier
        carousel T1-T14 (locked greyed) -> quantity slider (max/affordable)
        -> green timer Train bottom-right. Gold diamond Train Now
        bottom-left is FORBIDDEN, never tapped. Auto Use modal per setting.
        Level-agnostic: every nest differs; detect by label/icon/state."""
        instance_id=str(instance["id"])
        routine=CATALOG["train_ants"][0]
        if options.get("avoid_premium_speedups") is not True:
            raise RuntimeError("Train Ants must keep premium speedups disabled.")
        selected=train_ants_barracks(options)
        if not selected:
            raise RuntimeError("Train Ants has no enabled barracks; enable at least one barracks first.")

        taps=[]; completed=[]; skipped=[]
        for barracks_label,building_name,tier_choice in selected:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Train Ants stopped by operator before the next barracks.")
            inspection=self._navigate_to_building(
                instance_id,routine,adb_path,adb_serial,building_name,taps,stop_event,
            )
            # Habitat panel itself is the training screen; strip the known
            # forbidden Train Now line from screen-wide guard text (as Heal
            # does for Heal Now) so its diamond price cannot block green Train.
            safe=dict(inspection)
            safe["text"]=re.sub(r"(?im)^.*train\s+now.*$"," ",str(inspection.get("text") or ""))
            if has_diamond_purchase_prompt(safe["text"]):
                raise RuntimeError("HARD BLOCK: monetization prompt detected before troop training.")
            inspection=safe
            self._guard_incoming_attack(instance_id,inspection["image"],stop_event)

            inspection,tier_label=self._select_training_tier(
                instance_id,routine,adb_path,adb_serial,inspection,tier_choice,taps,stop_event)
            if tier_label is None:
                reason=f"{barracks_label}: tier '{tier_choice}' locked or not visible in carousel; skipped without guessing"
                skipped.append({"barracks":barracks_label,"reason":reason})
                record_execution_log(instance_id,routine,"WARN",reason+".")
                inspection=self._return_via_ocr(
                    instance_id,routine,adb_path,adb_serial,inspection,taps,stop_event)
                continue

            parsed=self._training_quantity(inspection)
            if parsed is not None:
                qty,max_qty=parsed
                if options.get("auto_use_bag_resource_boxes") is True:
                    target=max_qty
                else:
                    target=self._training_affordable_qty(inspection,qty,max_qty)
                if target<=0:
                    reason=f"{barracks_label}: insufficient resources for any {tier_label} batch and Auto Use is off; skipped"
                    skipped.append({"barracks":barracks_label,"reason":reason})
                    record_execution_log(instance_id,routine,"WARN",reason+".")
                    inspection=self._return_via_ocr(
                        instance_id,routine,adb_path,adb_serial,inspection,taps,stop_event)
                    continue
                inspection=self._set_training_quantity(
                    instance_id,routine,adb_path,adb_serial,inspection,target,max_qty,taps,stop_event)

            train_region=self._green_train_region(inspection)
            if train_region is None:
                reason=(f"{barracks_label}: green timer Train button not verified "
                        "(gold Train Now diamond button is forbidden); skipped")
                skipped.append({"barracks":barracks_label,"reason":reason})
                record_execution_log(instance_id,routine,"WARN",reason+".")
                inspection=self._return_via_ocr(
                    instance_id,routine,adb_path,adb_serial,inspection,taps,stop_event)
                continue
            before=inspection
            inspection=self._tap_verified_region(
                instance_id,routine,adb_path,adb_serial,inspection,train_region,taps,stop_event)

            accepted=True
            for _ in range(2):
                if not self._is_auto_use_modal(inspection):
                    break
                inspection,accepted=self._handle_training_auto_use(
                    instance_id,routine,adb_path,adb_serial,inspection,options,taps,stop_event)
                if not accepted:
                    break
            if not accepted:
                reason=f"{barracks_label}: insufficient resources and Auto Use disabled; training not started"
                skipped.append({"barracks":barracks_label,"reason":reason})
                inspection=self._return_via_ocr(
                    instance_id,routine,adb_path,adb_serial,inspection,taps,stop_event)
                continue
            if not self._training_started(before,inspection):
                # One fresh capture: queue timer may lag the tap animation.
                inspection=self._capture_inspection(instance_id,adb_path,adb_serial)
            if not self._training_started(before,inspection):
                raise RuntimeError(
                    f"{barracks_label}: green Train tapped but no training queue/timer "
                    "was verified; not claiming success.")
            parsed=self._training_quantity(before)
            completed.append({"barracks":barracks_label,"building":building_name,
                              "tier":tier_label,
                              "quantity":parsed[0] if parsed else None,
                              "max_quantity":parsed[1] if parsed else None})
            record_execution_log(instance_id,routine,"INFO",
                f"{barracks_label}: verified {tier_label} training queue started"
                +(f" ({parsed[0]}/{parsed[1]})" if parsed else "")+".")
            inspection=self._return_via_ocr(
                instance_id,routine,adb_path,adb_serial,inspection,taps,stop_event)

        if not completed:
            reasons="; ".join(item["reason"] for item in skipped) or "no barracks completed"
            raise RuntimeError(f"Train Ants started no training queues: {reasons}.")
        record_execution_log(
            instance_id,routine,"SUCCESS",
            f"Training queues started in {len(completed)} barracks: "
            +", ".join(f"{item['barracks']} {item['tier']}" for item in completed)
            +(f"; skipped {len(skipped)}" if skipped else "")+".",
        )
        return {
            "executor":"windows_adb_train_ants",
            "verified":True,
            "barracks_completed":completed,
            "barracks_skipped":skipped,
            "tap_count":len(taps),
            "taps":taps,
            "diamond_spend":0,
        }


    @staticmethod
    def _research_queue_candidates(inspection: dict) -> list[tuple[dict, dict]]:
        """Return OCR-confirmed same-row research item / Research button pairs."""
        regions=inspection.get("regions",[])
        action_labels=("Research","Start Research")
        normalized_actions={value.casefold() for value in action_labels}
        left_regions=[
            item for item in regions
            if str(item.get("label") or "").strip()
            and str(item.get("label") or "").strip().casefold() not in normalized_actions
            and len(str(item.get("label") or "").strip()) >= 3
            and float(item.get("confidence") or 0) >= 80
            and not re.search(
                r"diamond|speed\s*up|quick\s*complete|purchase|research\s*lab|queue\s*[12]",
                str(item.get("label") or ""),re.IGNORECASE,
            )
        ]
        if not left_regions:
            return []
        pairs=_same_row_candidates(
            inspection["image"].width,inspection["image"].height,regions,
            tuple(dict.fromkeys(str(item.get("label") or "") for item in left_regions)),
            action_labels,row_tolerance=34,max_label_width_ratio=0.92,
        )
        selected=[]
        seen=set()
        for _score,row,action in sorted(pairs,key=lambda item:item[0]):
            identity=(int(action.get("left",0)),int(action.get("top",0)),
                      str(row.get("label") or "").strip().casefold())
            if identity in seen:
                continue
            seen.add(identity)
            selected.append((row,action))
        return selected

    def _execute_research(
        self, task: dict, instance: dict, options: dict,
        adb_path: str, adb_serial: str, stop_event=None,
    ) -> dict:
        """Fill up to the configured number of visible Research Lab queues using exact OCR rows."""
        instance_id=str(instance["id"])
        routine=CATALOG["research"][0]
        if options.get("avoid_premium_speedups") is not True:
            raise RuntimeError("Research requires the premium-speedup guard to remain enabled.")
        try:
            queue_limit=int(options.get("max_research_queues",1))
        except (TypeError,ValueError):
            raise RuntimeError("Max Research Queues must be 1 or 2.")
        if queue_limit not in {1,2}:
            raise RuntimeError("Max Research Queues must be 1 or 2.")
        taps=[]
        started=[]
        inspection=self._navigate_to_building(
            instance_id,routine,adb_path,adb_serial,"Research Lab",taps,stop_event,
        )
        for queue_index in range(queue_limit):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Research queue execution stopped by operator.")
            text=str(inspection.get("text") or "")
            if has_diamond_purchase_prompt(text):
                raise RuntimeError("Research stopped at a Diamond/premium surface; no paid action was tapped.")
            candidates=self._research_queue_candidates(inspection)
            if not candidates:
                break
            selected=None
            for row,action in candidates:
                name=str(row.get("label") or "").strip()
                if name.casefold() not in {item["research"].casefold() for item in started}:
                    selected=(row,action)
                    break
            if selected is None:
                break
            row,action=selected
            research_name=str(row.get("label") or "").strip()
            action_label=str(action.get("label") or "").strip()
            if action_label.casefold() not in {"research","start research"}:
                raise RuntimeError("Research action did not match an approved Research / Start Research control.")
            if is_monetization_blocked(action_label) or is_hard_blocked_game_action(action_label,text):
                raise RuntimeError("Research action was blocked by the premium-action guard.")
            record_execution_log(
                instance_id,routine,"INFO",
                f"Starting Research queue {queue_index+1}/{queue_limit}: {research_name}. Premium speedups remain disabled.",
            )
            before_fingerprint=inspection.get("fingerprint")
            inspection=self._tap_verified_region(
                instance_id,routine,adb_path,adb_serial,inspection,action,taps,stop_event,
            )
            after_text=str(inspection.get("text") or "")
            if has_diamond_purchase_prompt(after_text):
                raise RuntimeError("Research stopped after the normal Research tap at a Diamond/premium prompt.")
            if inspection.get("fingerprint")==before_fingerprint:
                raise RuntimeError(f"Research queue did not transition after starting {research_name}.")
            after_candidates=self._research_queue_candidates(inspection)
            same_row_still_actionable=any(
                str(candidate.get("label") or "").strip().casefold()==research_name.casefold()
                for candidate,_button in after_candidates
            )
            active_evidence=bool(re.search(
                r"research(?:ing)?[^\n]{0,70}(?:in progress|queue|remaining|\d+\s*[smhd])|"
                r"(?:queue|slot)\s*[12]\s*[:：-]?\s*(?:researching|in progress|active)",
                after_text,re.IGNORECASE,
            ))
            if same_row_still_actionable and not active_evidence:
                raise RuntimeError(
                    f"Research start for {research_name} was not verified; stopping before attempting another queue."
                )
            started.append({"research":research_name,"queue":queue_index+1})
            record_execution_log(
                instance_id,routine,"SUCCESS",
                f"Research queue {queue_index+1}/{queue_limit} started: {research_name}.",
            )
        if not started:
            record_execution_log(
                instance_id,routine,"INFO",
                f"No OCR-confirmed idle Research action was visible. Configured queue cap: {queue_limit}; no tap was guessed.",
            )
        return {
            "executor":"windows_adb_research_queues",
            "verified":True,
            "max_research_queues":queue_limit,
            "queues_started":len(started),
            "started_research":started,
            "tap_count":len(taps),
            "taps":taps,
            "diamond_spend":0,
            "premium_speedups_used":False,
        }

    def _execute_pheromone(
        self, task: dict, instance: dict, options: dict, stop_event,
        adb_path: str, adb_serial: str, rules: dict | None = None,
    ) -> dict:
        """Sweep this refresh's visible Scout Post Pheromone pins using visual and OCR proof."""
        from .vision_detectors import detect_pheromone_map_pins

        instance_id = str(instance["id"])
        routine = CATALOG["pheromone"][0]
        if options.get("block_diamond_spend") is not True:
            raise RuntimeError("Pheromone requires its locked zero-Diamond safeguard.")
        sweep_pins=options.get("sweep_purple_blue_event_pins") is True
        complete_encounters=options.get("complete_combat_tent_flag_encounters") is True
        respect_stamina=options.get("respect_stamina_reserve_floor") is True
        taps: list[dict] = []
        completed: list[dict] = []
        reserve_rules = (rules or {}).get("stamina_ap_reserve", {})
        try:
            stamina_floor = max(0, int(reserve_rules.get("min_stamina", 30)))
        except (TypeError, ValueError):
            stamina_floor = 30
        if not sweep_pins:
            record_execution_log(instance_id,routine,"INFO","Purple & Blue Pheromone pin sweep is disabled; no map pins were opened.")
            return {
                "executor":"windows_adb_pheromone_pin_sweeper","verified":True,
                "refresh_scope":"current visible 8-hour Pheromone map only",
                "pins_completed":0,"completed_pins":[],"tap_count":0,"taps":[],
                "diamond_spend":0,"stamina_reserve_floor":stamina_floor,
            }

        inspection = self._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Scout Post", taps, stop_event,
        )
        scout_button = self._best_region(inspection, ("Pheromone",))
        if scout_button is None:
            raise RuntimeError("Scout Post did not expose an OCR-confirmed Pheromone button.")
        inspection = self._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, scout_button, taps, stop_event,
        )

        map_pattern = r"\bpheromone\s+lv\.?\s*[0-9ivx]+\b"
        def is_pheromone_map(current: dict) -> bool:
            return bool(re.search(map_pattern, str(current.get("text") or ""), re.IGNORECASE))

        if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
            raise RuntimeError("Pheromone stopped at a Diamond/purchase surface; no paid control was tapped.")
        if not is_pheromone_map(inspection):
            raise RuntimeError("Pheromone map was not confirmed by its visible Pheromone Lv.X label.")

        for pin_number in range(1, 81):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Pheromone sweep stopped by operator.")
            pins = [
                item for item in detect_pheromone_map_pins(inspection["image"])
                if str(item.get("color") or "").casefold() in {"purple","blue"}
            ]
            if not pins:
                break
            pin = pins[0]
            center_x = float(pin["center_x"])
            center_y = float(pin["center_y"])
            radius = float(pin.get("radius") or 12)
            if any(
                ((center_x - item["center_x"]) ** 2 + (center_y - item["center_y"]) ** 2) ** .5
                <= max(12.0, min(radius, item["radius"]) * .70)
                for item in completed
            ):
                raise RuntimeError(
                    "A previously handled Pheromone pin is still visible; sweep paused rather than tapping it twice."
                )
            pin_region = {
                "label": "Pheromone Event Pin",
                "left": int(pin["left"]),
                "top": int(pin["top"]),
                "width": int(pin["width"]),
                "height": int(pin["height"]),
                "confidence": 100.0,
                "visual_kind": pin.get("kind"),
                "visual_color": pin.get("color"),
            }
            inspection = self._tap_verified_region(
                instance_id, routine, adb_path, adb_serial,
                inspection, pin_region, taps, stop_event,
            )
            if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                raise RuntimeError("Pheromone encounter opened a purchase prompt; the encounter was left untouched.")

            encounter_actions: list[str] = []
            resolved = False
            for _encounter_step in range(4):
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Pheromone encounter stopped by operator.")
                text = str(inspection.get("text") or "")
                if has_diamond_purchase_prompt(text):
                    raise RuntimeError("Pheromone encounter exposed a Diamond/purchase surface; no confirmation was accepted.")
                action = None
                encounter_labels=("Claim","Explore","Attack","March","Battle","Fight")
                for label in encounter_labels:
                    action = self._best_region(inspection, (label,))
                    if action is not None:
                        break
                if action is None:
                    if encounter_actions and is_pheromone_map(inspection):
                        resolved = True
                        break
                    raise RuntimeError(
                        "Pheromone pin opened without an OCR-confirmed Claim, Explore, Attack, or March action; no guessed tap was made."
                    )
                action_label = str(action.get("label") or "")
                if is_monetization_blocked(action_label) or is_hard_blocked_game_action(action_label, text):
                    raise RuntimeError(f"Pheromone action {action_label!r} is blocked by the safety guard.")
                combat_action=action_label in {"Explore","Attack","March","Battle","Fight"}
                if combat_action and not complete_encounters:
                    back=self._best_region(inspection,("Back","Close X","X"))
                    if back is None:
                        raise RuntimeError(
                            "Combat, Tent & Flag encounter completion is disabled and no OCR-confirmed Back control was available."
                        )
                    inspection=self._tap_verified_region(
                        instance_id,routine,adb_path,adb_serial,inspection,back,taps,stop_event,
                    )
                    resolved=is_pheromone_map(inspection)
                    if not resolved:
                        raise RuntimeError("Pheromone encounter could not be safely exited while encounter completion was disabled.")
                    break
                if combat_action:
                    stamina=parse_reserve_readings(text).get("stamina")
                    if stamina is None:
                        raise RuntimeError(
                            "Pheromone stamina encounter paused: the live Stamina value was not OCR-confirmed."
                        )
                    minimum=stamina_floor if respect_stamina else 0
                    if stamina<=minimum:
                        raise RuntimeError(
                            f"Pheromone stamina encounter paused: Stamina {stamina} must remain above the "
                            f"{'reserve floor '+str(stamina_floor) if respect_stamina else 'zero'}."
                        )
                inspection = self._tap_verified_region(
                    instance_id, routine, adb_path, adb_serial,
                    inspection, action, taps, stop_event,
                )
                encounter_actions.append(action_label)
                if has_diamond_purchase_prompt(str(inspection.get("text") or "")):
                    raise RuntimeError("Pheromone encounter reached a Diamond/purchase prompt; it was not accepted.")
            if not resolved:
                if encounter_actions and is_pheromone_map(inspection):
                    resolved = True
                else:
                    raise RuntimeError(
                        "Pheromone encounter did not return to the confirmed map after its visible free/stamina actions."
                    )

            completed.append({
                "center_x": center_x,
                "center_y": center_y,
                "radius": radius,
                "color": str(pin.get("color") or "unknown"),
                "actions": encounter_actions,
            })
            record_execution_log(
                instance_id, routine, "SUCCESS",
                f"Pheromone pin {pin_number} ({pin.get('color', 'unknown')}) completed using: "
                f"{', '.join(encounter_actions)}.",
            )
            refreshed_pins = detect_pheromone_map_pins(inspection["image"])
            if any(
                ((float(item["center_x"]) - center_x) ** 2
                 + (float(item["center_y"]) - center_y) ** 2) ** .5
                <= max(12.0, min(radius, float(item.get("radius") or 12)) * .70)
                for item in refreshed_pins
            ):
                raise RuntimeError(
                    "The completed Pheromone pin remains active on the map; sweep paused to prevent duplicate encounter use."
                )
        else:
            raise RuntimeError("Pheromone sweep reached its 80-pin safety cap before the map was clear.")

        return {
            "executor": "windows_adb_pheromone_pin_sweeper",
            "verified": True,
            "refresh_scope": "current visible 8-hour Pheromone map only",
            "pins_completed": len(completed),
            "completed_pins": completed,
            "tap_count": len(taps),
            "taps": taps,
            "diamond_spend": 0,
            "stamina_reserve_floor": stamina_floor,
        }

    def _execute_saved_visual_recording(self, task: dict, instance: dict, adb_path: str,
                                        adb_serial: str, stop_event=None,
                                        recording=...) -> dict | None:
        """Replay a saved visual chain before routine-specific heuristics; fail closed."""
        from .visual_routine_recorder import get_recording, match_step
        from .universal_game_signals import detect_action_buttons
        routine_key = str(task.get("routine_key") or "")
        if recording is ...:
            recording = get_recording(routine_key)
        steps = (recording or {}).get("steps") or []
        if not steps:
            return None
        if routine_key in {"shield", "rally", "hunt"}:
            return {"success": False, "executor": "saved_visual_recording",
                    "reason": "This routine is protected from unattended visual replay by its existing confirmation/inventory-only policy.",
                    "completed_steps": 0, "taps": []}
        instance_id = str(instance["id"])
        taps = []
        for index, step in enumerate(steps, 1):
            if stop_event is not None and stop_event.is_set():
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": "Stopped by operator.", "completed_steps": len(taps), "taps": taps}
            before = self._capture_inspection(instance_id, adb_path, adb_serial)
            if (before.get("vision_intelligence") or {}).get("blocked"):
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": "Vision safety blocked the current frame.", "completed_steps": len(taps), "taps": taps}
            frame = before.get("image")
            match = match_step(frame, step)
            if not match:
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": f"Step {index} template did not match near its normalized anchor.",
                        "completed_steps": len(taps), "taps": taps}
            def _crop_ocr(crop):
                from .ui_brain import _ocr_scan
                _regions, text, _status = _ocr_scan(crop)
                return text
            buttons = detect_action_buttons(frame, ocr=_crop_ocr)
            x, y = int(match["x"]), int(match["y"])
            hit_buttons = [b for b in buttons if b["left"] <= x <= b["left"] + b["width"]
                           and b["top"] <= y <= b["top"] + b["height"]]
            if any(not b.get("tap_approved") for b in hit_buttons):
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": f"Step {index} rejected by button-box currency safety.",
                        "completed_steps": len(taps), "taps": taps}
            # OCR evidence is scoped to the actual hit box; unrelated modal headlines
            # do not veto a free button, but purchase terms at the tap target do.
            target_regions = [r for r in (before.get("regions") or [])
                              if float(r.get("left", -1)) <= x <= float(r.get("left", -1)) + float(r.get("width", 0))
                              and float(r.get("top", -1)) <= y <= float(r.get("top", -1)) + float(r.get("height", 0))]
            forbidden = re.compile(r"\b(?:buy|purchase|top[ -]?up|recharge|diamond|gem|rally|march)\b|[$€£¥]", re.I)
            if any(forbidden.search(str(r.get("label") or "")) for r in target_regions):
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": f"Step {index} target OCR contains a protected action or cost token.",
                        "completed_steps": len(taps), "taps": taps}
            self._tap(adb_path, adb_serial, x, y)
            # Recorded wait_ms is a ceiling, not a floor: poll for the
            # transition and proceed as soon as it verifies.
            _wait_ceiling = max(.1, min(10.0, float(step.get("wait_ms", 900)) / 1000))
            after = self._capture_after_change(
                instance_id, adb_path, adb_serial, before, _wait_ceiling)
            changed = before.get("fingerprint") != after.get("fingerprint")
            if not changed:
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": f"Step {index} did not produce a verifiable screen transition.",
                        "completed_steps": len(taps), "taps": taps}
            after_scene = str((after.get("vision_intelligence_v4") or {}).get("scene") or "")
            if after_scene == "monetization_overlay":
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": "Unexpected monetization overlay detected; no dismissal or confirmation was attempted.",
                        "completed_steps": len(taps), "taps": taps}
            if after_scene == "modal_dialog":
                # Dismiss only a visually detected top-right X; never press modal
                # confirmation buttons or use OCR from the headline as permission.
                nav = after.get("universal_navigation") or {}
                close = (nav.get("close") or [])
                if not close:
                    return {"success": False, "executor": "saved_visual_recording",
                            "reason": "Unexpected modal has no verified visual close control.",
                            "completed_steps": len(taps), "taps": taps}
                close_target = close[0]
                self._tap(adb_path, adb_serial, int(close_target["center_x"]), int(close_target["center_y"]))
                dismissed = self._capture_after_change(
                    instance_id, adb_path, adb_serial, after, 1.5)
                if dismissed.get("fingerprint") == after.get("fingerprint"):
                    return {"success": False, "executor": "saved_visual_recording",
                            "reason": "Universal close detector tap did not dismiss the unexpected modal.",
                            "completed_steps": len(taps), "taps": taps}
                after = dismissed
            taps.append({"step": index, "x": x, "y": y,
                         "template_confidence": round(float(match["confidence"]), 3),
                         "transition_verified": True})
        # Always unwind the saved routine back to the nest HUD using only
        # visually detected close/back affordances. Never confirm a dialog.
        for _ in range(5):
            scene = str((after.get("vision_intelligence_v4") or {}).get("scene") or "unknown")
            if scene in {"nest_hud", "nest", "home"}:
                break
            if scene == "monetization_overlay":
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": "Monetization overlay blocks safe return navigation.",
                        "completed_steps": len(taps), "taps": taps}
            nav = after.get("universal_navigation") or {}
            targets = nav.get("close") if scene == "modal_dialog" else nav.get("back")
            if not targets:
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": f"No universal close/back control was detected from scene {scene}.",
                        "completed_steps": len(taps), "taps": taps}
            target = targets[0]
            previous_fingerprint = after.get("fingerprint")
            self._tap(adb_path, adb_serial, int(target["center_x"]), int(target["center_y"]))
            after = self._capture_after_change(
                instance_id, adb_path, adb_serial,
                {"fingerprint": previous_fingerprint,
                 "cheap_fingerprint": after.get("cheap_fingerprint"),
                 "image": after.get("image")}, 2.0)
            if after.get("fingerprint") == previous_fingerprint:
                return {"success": False, "executor": "saved_visual_recording",
                        "reason": "Universal back/close navigation did not verify a screen transition.",
                        "completed_steps": len(taps), "taps": taps}
        else:
            return {"success": False, "executor": "saved_visual_recording",
                    "reason": "Return-to-nest navigation exceeded its bounded five-step limit.",
                    "completed_steps": len(taps), "taps": taps}
        final_scene = str((after.get("vision_intelligence_v4") or {}).get("scene") or "unknown")
        if final_scene not in {"nest_hud", "nest", "home"}:
            return {"success": False, "executor": "saved_visual_recording",
                    "reason": f"Routine did not return to nest HUD; final scene is {final_scene}.",
                    "completed_steps": len(taps), "taps": taps}
        return {"success": True, "executor": "saved_visual_recording",
                "completed_steps": len(taps), "taps": taps,
                "diamond_spend": 0, "verified": True, "returned_to_nest": True}

    def _seeded_hud_inspection(self, instance_id, adb_serial):
        """Fresh preflight frame for CharacterSwitcher, or None.

        Reuse only when fresh under 1s, same serial, and HUD was
        proven by isolation/fast-start. Regions convert to switcher
        lines; identity proof still comes from full roster OCR.
        """
        frames = getattr(self, "_isolation_frames", {}) or {}
        entry = frames.pop(str(instance_id), None)
        if entry is None:
            startup = getattr(self, "_startup_frames", {}).pop(
                str(instance_id), None)
            if startup is not None:
                entry = (startup[0], startup[1], str(adb_serial))
        if entry is None:
            return None
        captured_at, inspection, serial = entry
        if serial != str(adb_serial) or self._now() - captured_at > 1.0:
            return None
        if not isinstance(inspection, dict) or inspection.get("image") is None:
            return None
        lines = []
        for region in inspection.get("regions") or []:
            if not isinstance(region, dict):
                continue
            label = str(region.get("label") or region.get("text") or "")
            if not label:
                continue
            confidence = float(region.get("confidence") or 0)
            if confidence <= 1.0:
                confidence *= 100.0
            lines.append({
                "text": label, "confidence": confidence,
                "left": int(region.get("left") or 0),
                "top": int(region.get("top") or 0),
                "width": int(region.get("width") or 0),
                "height": int(region.get("height") or 0)})
        seeded = dict(inspection)
        seeded["lines"] = lines or list(inspection.get("lines") or [])
        seeded.setdefault("text", inspection.get("text") or "")
        seeded["seeded_hud_verified"] = True
        return seeded

    def _execute_scan_characters(self, instance_id: str, adb_path: str, adb_serial: str,
                                 stop_event: threading.Event | None = None) -> dict:
        """Log the roster + active main account; never switch characters.

        Discover the Manage Characters roster, persist it, and return to
        the nest HUD.  No character card is tapped and no Switch dialog
        is confirmed here: switching happens only between characters,
        after all selected routines succeed on the current character.
        """
        if stop_event is not None and stop_event.is_set():
            return {"success": False, "executor": "character_switcher",
                    "reason": "Stopped by operator.", "characters": []}
        from .character_switcher import CharacterSwitcher, character_key, summarize_scan_roster
        switcher = CharacterSwitcher()
        _seed = self._seeded_hud_inspection(instance_id, adb_serial)
        try:
            discovered = switcher.scan_all(
                instance_id, adb_path, str(adb_serial),
                **({"initial_inspection": _seed} if _seed is not None else {}))
        except BaseException:
            if getattr(switcher, "_last_inspection", None):
                self._remember_inspection(instance_id, switcher._last_inspection)
            raise
        scan_timing = switcher.timing_summary()
        if getattr(switcher, "_last_inspection", None):
            self._remember_inspection(instance_id, switcher._last_inspection)
        # Queen fallback capture only when a card actually lacks a
        # queen_level; the unconditional extra capture was a duplicate
        # frame on every scan (Beard live 2027-01-02).
        try:
            if any(card.get("queen_level") is None for card in discovered):
                hud_text = str(self._capture_inspection(instance_id, adb_path, adb_serial).get("text") or "")
                queen_match = re.search(r"\bQUEEN\s*(?:LEVEL|LV\.?)?\s*[:#]?\s*(\d{1,3})\b", hud_text, re.I)
                if queen_match:
                    fallback_level = int(queen_match.group(1))
                    candidates = [card for card in discovered if card.get("is_active")]
                    if not candidates and len(discovered) == 1:
                        candidates = discovered
                    for card in candidates:
                        if card.get("queen_level") is None:
                            card["queen_level"] = fallback_level
        except Exception as exc:
            log.debug("Scan Characters nest Queen-level fallback unavailable for %s: %s", instance_id, str(exc)[:120])
        if stop_event is not None and stop_event.is_set():
            return {"success": False, "executor": "character_switcher",
                    "reason": "Stopped by operator after roster discovery; results were not persisted.",
                    "characters": []}
        # Fail closed before persisting: exactly one active main account
        # with exact identities, or the previous roster stays untouched.
        summary = summarize_scan_roster(discovered)
        scanned_at = datetime.now(timezone.utc).isoformat()
        saved = []
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT game_state,character_name,include_in_rotation FROM instance_characters WHERE instance_id=?",
                (instance_id,),
            ).fetchall()
            include_by_identity = {
                (str(row["game_state"]), str(row["character_name"])): bool(row["include_in_rotation"])
                for row in previous
            }
            db.execute("DELETE FROM instance_characters WHERE instance_id=?", (instance_id,))
            for card in discovered:
                game_state = str(card.get("game_state") or "").strip()
                character_name = str(card.get("character_name") or "").strip()
                if not game_state or not character_name:
                    continue
                match = re.search(r"\bS\s*(\d{1,5})\b", game_state, re.I)
                server_number = card.get("server_number")
                if server_number is None and match:
                    server_number = int(match.group(1))
                identity = (game_state, character_name)
                character_id = character_key(instance_id, game_state, character_name)
                db.execute(
                    """INSERT INTO instance_characters
                    (id,instance_id,sort_order,game_state,character_name,queen_level,server_number,
                     alliance_tag,is_active,include_in_rotation,discovered_at,scanned_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (character_id, instance_id, int(card.get("sort_order") or 0), game_state,
                     character_name, card.get("queen_level"), server_number,
                     card.get("alliance_tag"), int(bool(card.get("is_active"))),
                     int(include_by_identity.get(identity, True)), scanned_at, scanned_at, scanned_at),
                )
                saved.append({
                    "id": character_id, "instance_id": instance_id,
                    "nest_name": character_name, "character_name": character_name,
                    "game_state": game_state, "queen_level": card.get("queen_level"),
                    "server_number": server_number, "alliance_tag": card.get("alliance_tag"),
                    "is_active": bool(card.get("is_active")), "scanned_at": scanned_at,
                })
            db.execute("UPDATE android_instances SET characters_scanned_at=?,updated_at=? WHERE id=?",
                       (scanned_at, scanned_at, instance_id))
        roster_labels = "; ".join(
            f"{name} ({state})" for state, name in summary["roster"])
        record_execution_log(
            instance_id, "Scan Characters", "SUCCESS",
            "[scan_characters_main_account] Main emulator account is "
            f"{summary['main_account'][1]} ({summary['main_account'][0]}); "
            f"roster: {roster_labels}. Scan saved {len(saved)} "
            "character(s) and returned to nest HUD without switching "
            "characters or closing the emulator.",
        )
        return {
            "success": True, "executor": "character_switcher", "verified": True,
            "characters_scanned": len(saved), "characters": saved,
            "main_account": summary["main_account"],
            "roster": summary["roster"],
            "switched": False, "emulator_closed": False,
            "scanned_at": scanned_at, "returned_to_nest": True, "diamond_spend": 0,
            "timing": scan_timing,
        }

    def _execute_switch_characters(
        self, instance_id: str, adb_path: str, adb_serial: str,
        options: dict, stop_event: threading.Event | None = None,
    ) -> dict:
        """Switch Characters routine: identity proof or named failure.

        Uses the existing CharacterSwitcher (Manage Char. roster, exact
        (State, Character Name) card, scroll/misclick guard, dialog name
        verification, active-check double verification).  Success
        requires a proven *different* character active afterwards:
        already-active and same-identity results are named failures,
        never no-op successes.  The emulator is never closed or
        relaunched; every failure path leaves it running on the HUD.
        """
        if stop_event is not None and stop_event.is_set():
            return {"success": False, "executor": "character_switcher",
                    "reason": "Stopped by operator."}
        options = dict(options or {})
        target_state = str(options.get("target_game_state") or "").strip()
        target_name = str(options.get("target_character_name") or "").strip()
        if bool(target_state) != bool(target_name):
            raise RuntimeError(
                "[switch_characters_target_incomplete] Switch Characters "
                "target needs both State and Character Name, or neither "
                "(next different character). No tap was issued.")
        factory = getattr(self, "_switcher_factory", None)
        if factory is not None:
            switcher = factory()
        else:
            from .character_switcher import CharacterSwitcher
            switcher = CharacterSwitcher()
        identity_before = None
        if not target_state:
            # Next different character: prove the roster and the active
            # identity first, then switch one step sequentially down
            # the list (up one step when already at the bottom; never
            # wrap bottom -> top).  One character, or no proven active
            # check, is a named failure with no card tap.
            _seed = self._seeded_hud_inspection(instance_id, adb_serial)
            roster = switcher.scan_all(
                instance_id, adb_path, str(adb_serial),
                **({"initial_inspection": _seed} if _seed is not None else {}))
            cards = [
                card for card in roster
                if str(card.get("game_state") or "").strip()
                and str(card.get("character_name") or "").strip()]
            active = [card for card in cards if card.get("is_active")]
            if len(active) != 1:
                raise RuntimeError(
                    "[switch_characters_identity_unproven] Switch "
                    "Characters could not prove exactly one active "
                    f"character from the roster (found {len(active)}); "
                    "no card was tapped and the emulator was not closed.")
            identity_before = [str(active[0]["game_state"]).strip(),
                               str(active[0]["character_name"]).strip()]
            different = [
                card for card in cards
                if [str(card["game_state"]).strip(),
                    str(card["character_name"]).strip()] != identity_before]
            if not different:
                raise RuntimeError(
                    "[switch_characters_no_different_character] Switch "
                    "Characters found only the active character "
                    f"{identity_before[1]} ({identity_before[0]}) on the "
                    "roster; there is no different character to switch "
                    "to. No card was tapped and the emulator was not closed.")
            ordered = sorted(
                cards, key=lambda card: int(card.get("sort_order") or 0))
            active_index = ordered.index(active[0])
            from .character_switcher import next_sequential_character_index
            next_index = next_sequential_character_index(
                len(ordered), active_index)
            candidate = ordered[next_index]
            target_state = str(candidate["game_state"]).strip()
            target_name = str(candidate["character_name"]).strip()
            if [target_state, target_name] == identity_before:
                raise RuntimeError(
                    "[switch_characters_identity_ambiguous] The next "
                    "sequential character card has the same exact "
                    "identity as the active character; no card was "
                    "tapped and the emulator was not closed.")
        if stop_event is not None and stop_event.is_set():
            return {"success": False, "executor": "character_switcher",
                    "reason": "Stopped by operator before character switch."}
        _seed = self._seeded_hud_inspection(instance_id, adb_serial)
        try:
            result = switcher.switch_to(
                instance_id, adb_path, str(adb_serial), target_state, target_name,
                **({"initial_inspection": _seed} if _seed is not None else {}))
        except BaseException:
            if getattr(switcher, "_last_inspection", None):
                self._remember_inspection(instance_id, switcher._last_inspection)
            raise
        if getattr(switcher, "_last_inspection", None):
            self._remember_inspection(instance_id, switcher._last_inspection)
        proof = dict(result.get("proof") or {})
        identity_before = (
            [str(value) for value in proof["identity_before"]]
            if proof.get("identity_before") else identity_before)
        identity_after = (
            [str(value) for value in proof["identity_after"]]
            if proof.get("identity_after")
            else [str(result.get("game_state") or target_state),
                  str(result.get("character_name") or target_name)])
        if result.get("already_active") or not result.get("switched"):
            raise RuntimeError(
                "[switch_characters_target_already_active] Switch "
                f"Characters target {target_name} ({target_state}) is "
                "already the active character; refusing to count a "
                "same-character no-op as success. The emulator was not "
                "closed or relaunched.")
        if (not result.get("verified") or not identity_before
                or identity_before == identity_after
                or identity_after != [target_state, target_name]):
            raise RuntimeError(
                "[switch_characters_identity_unproven] Switch Characters "
                "did not prove a different active character afterwards "
                f"(before={identity_before}, after={identity_after}, "
                f"target={[target_state, target_name]}). This is not "
                "counted as success; the emulator was not closed.")
        record_execution_log(
            instance_id, "Switch Characters", "SUCCESS",
            f"Switched character {identity_before[1]} ({identity_before[0]})"
            f" -> {identity_after[1]} ({identity_after[0]}); active-check "
            "and nest HUD verified, emulator left running.")
        return {
            "success": True, "executor": "character_switcher",
            "verified": True, "switched": True, "already_active": False,
            "identity_before": identity_before,
            "identity_after": identity_after,
            "game_state": target_state, "character_name": target_name,
            "proof": proof, "returned_to_nest": True, "diamond_spend": 0,
            "emulator_closed": False,
            "timing": result.get("timing") or switcher.timing_summary(),
        }

    def _execute_ooda_goal(self, instance_id, routine_key, adb_path, adb_serial, stop_event=None):
        """Run a declarative reward/menu goal through bounded OODA cycles."""
        from .agent_loop import goal_for, run_ooda
        taps = []
        routine_label = CATALOG[routine_key][0]

        def observe():
            return self._capture_inspection(instance_id, adb_path, adb_serial)

        def act(current, candidate):
            return self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                current, candidate, taps, stop_event,
            )

        def scroll(current):
            return self._safe_swipe_page(
                instance_id, routine_label, adb_path, adb_serial, current, stop_event,
            )

        def back(current, candidate):
            if str(candidate.get("label") or "") == "Android Back":
                # Stranded sub-menu with no OCR Back/Close: keyevent
                # recovery (same as popup interrupter / traceback),
                # never a guessed coordinate tap.
                from .adb_transport import run_adb_command
                serial = (str(adb_serial).strip()
                          if isinstance(adb_serial, str)
                          else f"127.0.0.1:{int(adb_serial)}")
                outcome = run_adb_command(
                    adb_path, serial,
                    ["shell", "input", "keyevent", "4"], timeout=8)
                if getattr(outcome, "returncode", 1):
                    raise RuntimeError("Android Back keyevent failed.")
                taps.append({"label": "Android Back", "ooda_recovery": True})
                return self._capture_inspection(
                    instance_id, adb_path, adb_serial)
            return self._tap_verified_region(
                instance_id, routine_label, adb_path, adb_serial,
                current, candidate, taps, stop_event,
            )

        result = run_ooda(
            goal_for(routine_key), observe=observe, act=act, scroll=scroll, back=back,
            stop_requested=lambda: bool(stop_event is not None and stop_event.is_set()),
            teach_query=self._teach_advisory_query,
        )
        if result.success:
            record_execution_log(
                instance_id, routine_label, "SUCCESS",
                f"OODA goal completed in {result.steps} cycle(s), {len(result.actions)} action(s); returned to nest HUD.",
            )
        else:
            record_execution_log(
                instance_id, routine_label, "WARN",
                f"OODA goal stopped safely ({result.reason}) after {result.steps} cycle(s); "
                f"{len(result.actions)} action(s), no paid action permitted.",
            )
        return {
            "executor": "ooda_agent_loop",
            "verified": bool(result.success),
            "success": bool(result.success),
            "reason": result.reason,
            "destination_proof": result.destination_proof,
            "teach_advisory": result.teach_advisory,
            "steps": result.steps,
            "tap_count": len(taps),
            "taps": taps,
            "actions": result.actions,
            "final_fingerprint": (result.final_observation or {}).get("fingerprint"),
        }

    def _execute_deep_tally_scan(self, instance_id: str, adb_path: str, adb_serial: str, stop_event=None) -> dict:
        from .deep_tally import DeepTallyStateMachine
        from .farm_ledger import record_deep_tally

        def capture():
            frame = self._capture_fast_inspection(instance_id, adb_path, adb_serial)
            if frame.get("scene") != "nest_overview":
                frame["scene"] = _inspection_scene(frame)
            return frame

        def tap_normalized(x_norm, y_norm):
            frame = capture()
            image = frame.get("image")
            if image is None:
                raise RuntimeError("Deep Tally Scan could not determine the live screen dimensions.")
            self._tap(adb_path, adb_serial,
                      round(float(x_norm) * (image.width - 1)),
                      round(float(y_norm) * (image.height - 1)))

        machine = DeepTallyStateMachine(
            capture=capture, tap=tap_normalized,
            stop_requested=lambda: bool(stop_event is not None and stop_event.is_set()),
        )
        result = machine.run()
        record_deep_tally(instance_id, result)
        record_execution_log(instance_id, "Deep Tally Scan", "SUCCESS",
            "Resource and Speed ↑ Tally parsed and persisted; nest HUD return verified.")
        return {"executor": "deep_tally_state_machine", **result}

    def _auto_label_failure(self, task: dict, instance: dict, error: str,
                            failure_code: str, failure_class: str):
        """AUTOMATIC Jungle Vision failure labeling; no manual step.

        Every routine failure that reaches execute() is labeled into the
        failure dataset with the last captured frame's scene, expected
        (routine goal) vs observed (scene + OCR), the named failure code
        and OCR evidence. Best-effort only: a labeling problem is logged
        and never masks, replaces or retries the routine failure.
        """
        try:
            from .failure_dataset import auto_label_failure_frame
            instance_id = str(instance.get("id") or "")
            routine_key = str(task.get("routine_key") or "unknown")
            inspection = getattr(self, "_last_inspections", {}).get(instance_id) or {}
            scene = _inspection_scene(inspection) if inspection else "unknown_no_frame"
            regions = []
            image = inspection.get("image") if isinstance(inspection, dict) else None
            width = float(getattr(image, "width", 0) or 0)
            height = float(getattr(image, "height", 0) or 0)
            for region in list(inspection.get("regions") or [])[:40]:
                if not isinstance(region, dict):
                    continue
                entry = {"label": region.get("label"),
                         "confidence": region.get("confidence")}
                if width and height:
                    try:
                        entry["x_pct"] = (float(region.get("left") or 0)
                                          + float(region.get("width") or 0) / 2) / width
                        entry["y_pct"] = (float(region.get("top") or 0)
                                          + float(region.get("height") or 0) / 2) / height
                    except (TypeError, ValueError):
                        pass
                regions.append(entry)
            screenshot = None
            if image is not None:
                try:
                    import io as _io
                    frame = image
                    if width > 960:
                        frame = image.resize(
                            (960, max(1, int(height * 960 / width))))
                    buffer = _io.BytesIO()
                    frame.save(buffer, format="PNG")
                    screenshot = buffer.getvalue()
                except Exception:
                    screenshot = None
            try:
                from .agent_loop import goal_for
                goal = goal_for(routine_key)
                expected = goal.goal_description
                if goal.success_criteria:
                    expected += " Success evidence: " + ", ".join(
                        goal.success_criteria) + "."
            except Exception:
                expected = f"{routine_key} completes with verified outcome evidence."
            record = auto_label_failure_frame(
                routine=routine_key, scene=scene, expected=expected,
                failure_code=failure_code or "unclassified_routine_failure",
                failure_class=failure_class, error=str(error or ""),
                instance_id=instance_id,
                task_id=str(task.get("id") or ""),
                ocr_text=str(inspection.get("text") or ""),
                ocr_regions=regions, screenshot_bytes=screenshot)
            if record:
                record_execution_log(instance_id, "Auto-Label", "ERROR",
                    f"AUTO-LABEL [{failure_code}] expected={record.get('expected')} "
                    f"observed={record.get('observed')} scene={scene} "
                    f"confidence={record.get('confidence')} ocr={str(inspection.get('text') or '')[:240]!r} "
                    f"screenshot={record.get('screenshot')} recovery={record.get('recovery')} "
                    f"next_fix={record.get('next_fix')}")
                log.info(
                    "Auto-labeled %s failure [%s] scene=%s label=%s%s",
                    routine_key, failure_code, scene, record.get("id"),
                    " (duplicate)" if record.get("duplicate") else "")
            return record
        except Exception:
            log.debug("Automatic failure labeling skipped", exc_info=True)
        return None

    def execute(self, task: dict, instance: dict, options: dict, stop_event: threading.Event | None = None, rules: dict | None = None) -> dict:
        """Execute one routine with structured run telemetry around it.

        Covers every entry path -- main loop, Run-Now, and the unwrapped
        Deep Tally / Daily Login flows -- because they all funnel here.
        Telemetry is best-effort and never alters routine behavior.
        Failure labeling is automatic here: exception and success=False
        results are labeled into the Jungle Vision failure dataset with
        no manual step (see _auto_label_failure).
        """
        # Never label a failure with a previous routine/character's frame.
        getattr(self, "_last_inspections", {}).pop(
            str(instance.get("id") or ""), None)
        context = self._begin_telemetry_run(task, instance)
        from .routine_deadlines import DeadlineContext, resolve_deadline_seconds
        instance_id = str(instance.get("id") or "")
        routine_key = str(task.get("routine_key") or "unknown")
        deadline = DeadlineContext(
            routine_key,
            resolve_deadline_seconds(routine_key, options, rules),
            instance_id=instance_id, stop_event=stop_event,
            clock=getattr(self, "_clock", time.monotonic),
        )
        contexts, deadline_lock = self._deadline_registry()
        with deadline_lock:
            contexts.setdefault(instance_id, []).append(deadline)
        try:
            from .run_verdict import beat as _beat
            _beat(instance_id, routine_key, "started")
        except Exception:
            pass
        self._record_telemetry_event(
            instance_id, "deadline_started", step_name=routine_key,
            detail={"deadline_seconds": deadline.deadline_seconds,
                    "generation": deadline.generation},
        )

        def _unregister_deadline():
            with deadline_lock:
                stack = contexts.get(instance_id) or []
                if deadline in stack:
                    stack.remove(deadline)
                if not stack:
                    contexts.pop(instance_id, None)

        try:
            result = self._execute_inner(task, instance, options, stop_event, rules)
        except Exception as exc:
            failure_class = classify_failure(str(exc))
            if failure_code_for(str(exc), failure_class) in (
                    "routine_deadline", "routine_cancelled"):
                self._record_telemetry_event(
                    instance_id, "deadline_exceeded", step_name=routine_key,
                    duration_ms=int(deadline.elapsed() * 1000),
                    detail={"deadline_seconds": deadline.deadline_seconds,
                            "failure_code": failure_code_for(
                                str(exc), failure_class)},
                )
            _code = failure_code_for(str(exc), failure_class)
            if _code == "unknown":
                _code = "unclassified_routine_failure"
            _label = self._auto_label_failure(
                task, instance, str(exc), _code, failure_class)
            self._finish_telemetry_run(
                context, outcome_for_failure(str(exc), failure_class),
                failure_class=failure_class,
                failure_code=_code,
                error=str(exc),
                metadata={
                    "auto_failure_screenshot":
                        (_label or {}).get("screenshot"),
                    "auto_failure_label": (_label or {}).get("id")},
            )
            _unregister_deadline()
            raise
        if isinstance(result, dict) and result.get("success") is False:
            error = str(result.get("reason") or "Routine reported failure without a reason.")
            failure_class = classify_failure(error)
            code = failure_code_for(error, failure_class)
            _label = self._auto_label_failure(
                task, instance, error,
                code if code != "unknown" else "routine_reported_failure",
                failure_class)
            self._finish_telemetry_run(
                context, outcome_for_failure(error, failure_class),
                failure_class=failure_class,
                failure_code=code if code != "unknown" else "routine_reported_failure",
                error=error,
                metadata={"executor": result.get("executor"),
                          "label": result.get("label"),
                          "auto_failure_screenshot":
                              (_label or {}).get("screenshot"),
                          "auto_failure_label": (_label or {}).get("id"),
                          **proof_evidence_metadata(result)},
            )
        else:
            metadata = {}
            if isinstance(result, dict):
                metadata = {
                    "executor": result.get("executor"),
                    "verified": result.get("verified"),
                    "tap_count": result.get("tap_count"),
                    "diamonds_before": result.get("diamonds_before"),
                    "diamonds_after": result.get("diamonds_after", result.get("diamonds")),
                    "diamond_spend": result.get("diamond_spend"),
                    "screenshot": result.get("screenshot"),
                    "label": result.get("label"),
                    # Proof-integrity evidence for run_verdict: copy
                    # every evidence key, or skipped/zero-action/
                    # missing-evidence successes look clean.
                    **proof_evidence_metadata(result),
                }
            self._finish_telemetry_run(context, "success", metadata=metadata)
        _unregister_deadline()
        return result

    def _routine_isolation_recover(self, instance_id: str, adb_path: str,
                                   adb_serial: str, routine_key: str,
                                   phase: str, stop_event=None) -> dict:
        """Recover to the verified Nest HUD around a routine (Beard).

        Alliance member-login cascade 2026-12-25: one routine stranded
        on the member-login screen and every following routine started
        there and failed.  Isolation runs before the routine body (HUD
        proven or named failure, zero routine taps) and after it --
        success, reported failure, or exception -- so the next routine
        never inherits a stranded screen.  Raw fast captures only: the
        popup interrupter must not Back an unknown screen on our behalf;
        app.routine_isolation decides the one safe action per frame
        (exact Cancel on exit/confirm prompts, Back only from a proven
        modal/drawer/known screen, never Back on HUD/unknown).
        """
        from .routine_isolation import (
            RoutineIsolationError, recover_to_nest_hud,
        )

        def capture():
            inspection = self._remember_inspection(
                instance_id,
                self._capture_fast_inspection_raw(
                    instance_id, adb_path, adb_serial))
            frames = getattr(self, "_isolation_frames", None)
            if frames is None:
                frames = self._isolation_frames = {}
            frames[str(instance_id)] = (
                self._now(), inspection, str(adb_serial))
            return inspection

        def tap_control(region, label):
            x = int(float(region.get("left") or 0)
                    + float(region.get("width") or 0) / 2)
            y = int(float(region.get("top") or 0)
                    + float(region.get("height") or 0) / 2)
            self._tap(adb_path, adb_serial, x, y)
            self._invalidate_perception(instance_id)

        def press_back():
            from .adb_transport import run_adb_command
            serial = (str(adb_serial).strip()
                      if isinstance(adb_serial, str)
                      else f"127.0.0.1:{int(adb_serial)}")
            result = run_adb_command(
                adb_path, serial,
                ["shell", "input", "keyevent", "4"], timeout=8)
            if getattr(result, "returncode", 1):
                raise RuntimeError(
                    "Android Back keyevent failed during routine "
                    "isolation recovery.")
            self._invalidate_perception(instance_id)

        try:
            verdict = recover_to_nest_hud(
                capture, tap_control, press_back,
                sleep=getattr(self, "_sleep", time.sleep),
                should_stop=lambda: bool(
                    stop_event is not None and stop_event.is_set()),
            )
        except RoutineIsolationError:
            raise
        except Exception as exc:
            raise RoutineIsolationError(
                "routine_isolation_capture_failed", "unknown",
                f"isolation capture/action failed: {exc}") from exc
        if verdict.get("actions"):
            record_execution_log(
                instance_id, CATALOG.get(routine_key, (routine_key,))[0],
                "INFO",
                f"Routine isolation ({phase}) recovered to verified "
                f"Nest HUD via {verdict['actions']}.")
        return verdict

    def _execute_inner(self, task: dict, instance: dict, options: dict, stop_event: threading.Event | None = None, rules: dict | None = None) -> dict:
        """Run every live routine through the shared guarded state-machine lifecycle.

        Routine isolation wraps the body: verified Nest HUD before the
        routine starts, recovered verified Nest HUD after it ends --
        however it ends -- so a stranded screen (alliance member-login,
        2026-12-25) can never throw off the next routine.
        """
        instance_id = str(instance["id"])
        routine_key = str(task["routine_key"])
        self._reset_popup_budget(instance_id)
        from .licensing import require_routine_entitlement
        try:
            require_routine_entitlement(routine_key)
        except PermissionError as entitlement_error:
            raise RuntimeError(str(entitlement_error)) from entitlement_error
        adb_path, adb_serial = _resolve_direct_adb_target(instance)
        recorder = self._begin_timing(instance_id)
        # Isolation preflight: every routine -- flyer routines included,
        # they previously had no HUD check at all -- starts only from a
        # verified Nest HUD.  A stranded member-login/modal/drawer
        # screen is recovered first; an unknown screen parks named with
        # zero routine taps instead of throwing the routine off.
        before_isolation = self._routine_isolation_recover(
            instance_id, adb_path, adb_serial, routine_key,
            phase="before_routine", stop_event=stop_event)
        blocked_then_recovered = bool(
            isinstance(before_isolation, dict)
            and before_isolation.get("actions"))
        try:
            result = self._execute_inner_body(
                task, instance, options, stop_event, rules,
                adb_path, adb_serial)
        except Exception:
            # Never leave a stranded screen for the next routine, and
            # never mask the routine's own failure with recovery's.
            try:
                self._routine_isolation_recover(
                    instance_id, adb_path, adb_serial, routine_key,
                    phase="after_failure", stop_event=stop_event)
            except Exception as isolation_error:
                record_execution_log(
                    instance_id,
                    CATALOG.get(routine_key, (routine_key,))[0], "WARN",
                    "Routine isolation after failure could not verify "
                    f"the Nest HUD: {isolation_error} The next routine "
                    "will re-run isolation before any tap.")
            raise
        try:
            verdict = self._routine_isolation_recover(
                instance_id, adb_path, adb_serial, routine_key,
                phase="after_routine", stop_event=stop_event)
        except Exception as isolation_error:
            code = getattr(isolation_error, "code",
                           "routine_isolation_capture_failed")
            isolation = {"recovered": False, "code": code,
                         "screen": getattr(isolation_error, "screen",
                                           "unknown")}
            if isinstance(result, dict) and result.get("success") is False:
                recorder.merge(result.get("timing"))
                return {**result, "routine_isolation": isolation,
                        "blocked_then_recovered": blocked_then_recovered,
                        "timing": recorder.summary()}
            # A routine that strands the screen has not cleanly
            # succeeded, however its own outcome read.
            return {
                **(result if isinstance(result, dict) else {}),
                "success": False,
                "reason": (
                    f"[{code}] Routine finished but the Nest HUD could "
                    "not be verified afterwards, so the next routine "
                    f"would inherit a stranded screen: {isolation_error}"),
                "routine_isolation": isolation,
                "blocked_then_recovered": blocked_then_recovered,
                "timing": recorder.summary(),
            }
        if isinstance(result, dict):
            recorder.merge(result.get("timing"))
            return {**result, "routine_isolation": verdict,
                    "blocked_then_recovered": blocked_then_recovered,
                    "timing": recorder.summary()}
        return result

    def _execute_inner_body(self, task: dict, instance: dict, options: dict,
                            stop_event, rules, adb_path, adb_serial) -> dict:
        instance_id = str(instance["id"])
        routine_key = str(task["routine_key"])
        if routine_key == "deep_tally_scan":
            # On-demand ledger action: bypass profile-only orchestration and generic preflight.
            return self._execute_deep_tally_scan(instance_id, adb_path, adb_serial, stop_event)
        if routine_key == "daily_login_rewards":
            # This routine has its own fail-closed scene and paid-control checks.
            # Avoid the generic BaseRoutineStateMachine frame/graph loop, which
            # otherwise repeats multi-frame verification around every sub-step.
            return self._execute_unwrapped(task, instance, options, stop_event, rules, adb_target=(adb_path, adb_serial))
        latest = {}

        def capture_frame():
            inspection = self._capture_fast_inspection(instance_id, adb_path, adb_serial)
            latest["inspection"] = inspection
            return inspection["image"]

        def tap_pixels(x, y, _label):
            return self._tap(adb_path, adb_serial, x, y)

        def swipe_pixels(x1, y1, x2, y2, duration_ms=350):
            from .adb_transport import run_adb_command
            serial = str(adb_serial).strip() if isinstance(adb_serial, str) else f"127.0.0.1:{int(adb_serial)}"
            result = run_adb_command(adb_path, serial, [
                "shell", "input", "swipe", str(int(x1)), str(int(y1)),
                str(int(x2)), str(int(y2)), str(int(duration_ms)),
            ], timeout=10)
            if result.returncode:
                raise RuntimeError((result.stderr or result.stdout or "ADB swipe failed").strip()[:240])
            return result

        def inspect_regions():
            inspection = latest.get("inspection") or {}
            return list(inspection.get("regions") or [])

        def in_game_back(x_norm, y_norm):
            frame = (latest.get("inspection") or {}).get("image") or capture_frame()
            return tap_pixels(round(x_norm * (frame.width - 1)), round(y_norm * (frame.height - 1)), "in-game back")

        machine = None
        try:
            from .routines.base import BaseRoutineStateMachine
            machine = BaseRoutineStateMachine(
                routine_key, capture=capture_frame, tap=tap_pixels,
                swipe=swipe_pixels, inspect=inspect_regions,
                press_back=in_game_back, scene_key="nest_hud",
                stop_event=stop_event,
                deadline_context=self._active_deadline(instance_id),
                failure_dir=Path(__file__).resolve().parents[1] / "logs" / "failures",
            )
            machine.event_callback = (
                lambda event_type, **kwargs: self._machine_telemetry_event(
                    instance_id, event_type, **kwargs)
            )
            machine.log(f"Runtime state machine attached to instance {instance_id}.")
            self._routine_machines[instance_id] = machine
            return machine.run_guarded(
                lambda: self._execute_unwrapped(task, instance, options, stop_event, rules, adb_target=(adb_path, adb_serial))
            )
        finally:
            self._routine_machines.pop(instance_id, None)

    def _execute_unwrapped(self, task: dict, instance: dict, options: dict,
                           stop_event: threading.Event | None = None,
                           rules: dict | None = None,
                           adb_target: tuple[str, str] | None = None) -> dict:
        instance_id = str(instance["id"])
        # A task queued under the retired duplicate Daily Quest key runs
        # as the single consolidated Daily Quest routine.
        routine_key = canonical_routine_key(task["routine_key"])
        if routine_key != task["routine_key"]:
            task = {**task, "routine_key": routine_key}
        policy_rules = safe_execution_rules(rules or {})
        self._reset_popup_budget(instance_id)
        scope_id = str(task.get("nest_id") or f"instance:{instance_id}")
        self._resource_guardian_context[instance_id] = {
            "scope_id": scope_id, "routine_key": routine_key,
            "rules": policy_rules, "options": dict(options or {}),
        }
        self.resource_guardian.begin_run(instance_id)
        _startup_t0 = self._clock()
        adb_path, adb_serial = adb_target or _resolve_direct_adb_target(instance)
        record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
            f"Direct local ADB execution started on confirmed serial {adb_serial}.")
        if routine_key in {"mail", "alliance_support", "auto_shield_defense"}:
            machine = self._routine_machines.get(instance_id)
            if machine is None:
                raise RuntimeError("Flyer routine requires its deterministic BaseRoutineStateMachine.")
            from .routines import mail, alliance, auto_shield
            module = {"mail": mail, "alliance_support": alliance,
                      "auto_shield_defense": auto_shield}[routine_key]
            result = module.run(machine, options)
            record_execution_log(instance_id, CATALOG[routine_key][0], "SUCCESS",
                f"Completed verified flyer routine; returned_to_nest={result.get('returned_to_nest', False)}.")
            return {"executor": "base_routine_state_machine", **result}
        if routine_key == "daily_login_rewards":
            # Bypass Brain preflight, saved-recording replay and talent/gear setup.
            # The dedicated machine starts on the resolved ADB serial immediately.
            return DailyLoginStateMachine(self).run(
                task, instance, options, stop_event, adb_path, adb_serial,
            )
        # Parallel safe read: saved-recording metadata loads while the
        # preflight capture runs. Read-only file/DB work only; taps and
        # captures on the serial stay strictly serial.
        _recording_future = None
        _dedicated_no_replay = routine_key in {
            "scan_characters", "switch_characters",
            "alliance_hub", "alliance_tasks"}
        if not _dedicated_no_replay:
            from concurrent.futures import ThreadPoolExecutor as _ReadPool
            from .visual_routine_recorder import get_recording as _get_recording
            _read_pool = _ReadPool(max_workers=1)
            _recording_future = _read_pool.submit(_get_recording, routine_key)
            _read_pool.shutdown(wait=False)
        # Scan/switch reuse the isolation preflight frame: no duplicate
        # fast-start capture when it is fresh on the same serial.
        _isolation_entry = (getattr(self, "_isolation_frames", {}) or {}).get(
            str(instance_id))
        _reuse_preflight = bool(
            routine_key in {"scan_characters", "switch_characters"}
            and _isolation_entry is not None
            and _isolation_entry[2] == str(adb_serial)
            and self._now() - _isolation_entry[0] <= 1.0)
        # Fast path: Nest HUD starts need one ADB screenshot and RapidOCR,
        # not multi-second Brain/V3/V4 recovery loops.
        if _reuse_preflight:
            pass
        elif instance_id in self._routine_machines and hasattr(getattr(self, "harvester", None), "_capture_png"):
            fast_start = self._capture_fast_inspection(instance_id, adb_path, adb_serial)
            if fast_start.get("screen_state") != "nest_hud" or float(fast_start.get("screen_confidence") or 0) < 0.92:
                self._brain_preflight(instance_id, adb_path, adb_serial, routine_key)
            else:
                fast_start.setdefault("scene", "nest_overview")
                fast_start.setdefault("vision_intelligence", {
                    "screen_state": "nest_hud", "screen_confidence": 0.95,
                    "blocked": False, "ambiguous": False,
                    "reason": "fast_startup_frame", "overlay": {"blocked": False},
                })
                fast_start.setdefault("vision_intelligence_v4",
                                      {"scene": "nest_overview", "confidence": 0.95})
                self._startup_frames[str(instance_id)] = (self._clock(), fast_start)
        else:
            self._brain_preflight(instance_id, adb_path, adb_serial, routine_key)
        record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
            f"Routine startup ready in {int((self._clock() - _startup_t0) * 1000)} ms "
            "(ADB resolve + screen check) before routine body.")
        # Replay zero for dedicated-executor routines: a stored
        # recording must never execute taps before the guarded body
        # (2027-01-02 blocked-then-continued shape). Other routines
        # replay only through the guarded recording path.
        recorded_result = None
        if not _dedicated_no_replay:
            _recording = None
            if _recording_future is not None:
                try:
                    _recording = _recording_future.result(timeout=5)
                except Exception:
                    _recording = None
            recorded_result = self._execute_saved_visual_recording(
                task, instance, adb_path, adb_serial, stop_event,
                recording=_recording,
            )
        if recorded_result is not None:
            record_execution_log(instance_id, CATALOG[routine_key][0],
                "SUCCESS" if recorded_result.get("success") else "WARN",
                "Saved visual recording: " + str(recorded_result.get("reason") or
                f"{recorded_result.get('completed_steps', 0)} verified steps completed.")[:260])
            return recorded_result
        if routine_key == "scan_characters":
            return self._execute_scan_characters(instance_id, adb_path, adb_serial, stop_event)
        if routine_key == "switch_characters":
            # Dedicated CharacterSwitcher path: no saved-recording replay,
            # no talent/gear prep, never close/relaunch the emulator.
            return self._execute_switch_characters(
                instance_id, adb_path, adb_serial, options, stop_event)
        if routine_key == "deep_tally_scan":
            return self._execute_deep_tally_scan(instance_id, adb_path, adb_serial, stop_event)
        if routine_key in {"base_rewards", "quest_rewards", "rank_rewards"}:
            return self._execute_ooda_goal(instance_id, routine_key, adb_path, adb_serial, stop_event)
        if routine_key in {"alliance_hub", "alliance_tasks"}:
            # Dedicated proof executor directly: no OODA repeat taps,
            # no talent/gear prep portrait taps, no recording replay.
            return self._execute_alliance_hub(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key in {"train_ants", "building_upgrading", "snail", "peanut", "daisy"}:
            # These go straight to their building; Commander talent/gear
            # prep taps the top-left portrait and loops Commander Info
            # (Building Upgrade live loop 2026-12-24). to the Soldier Habitats. Talent/gear
            # auto-switch prep taps the top-left commander portrait and strands
            # the routine in Commander Info (Gear/Gene/Cell) — never do that here.
            talent_taps=[]; gear_taps=[]
        else:
            talent_taps=self._prepare_task_talent_tree(
                task, instance_id, adb_path, adb_serial, routine_key, stop_event,
            )
            gear_taps=self._prepare_task_commander_gear(
                task, instance_id, adb_path, adb_serial, routine_key, stop_event,
            )
        try:
            task_payload=json.loads(task.get("payload_json") or "{}")
        except (ValueError,TypeError):
            task_payload={}
        if routine_key=="pheromone":
            return self._execute_pheromone(
                task, instance, options, stop_event, adb_path, adb_serial, rules,
            )
        if routine_key=="shield":
            pre_sleep=task_payload.get("source")=="pre_sleep_sweep"
            if pre_sleep:
                return self._execute_pre_sleep_shield_check(
                    task,instance,options,adb_path,adb_serial,
                    routine_label="Pre-Sleep Shield Check",rules=None,stop_event=None,
                )
            from .gameplay_suite import execute_gameplay_routine
            return execute_gameplay_routine(
                self,"shield",instance,options,adb_path,adb_serial,stop_event,has_diamond_purchase_prompt,
                rules=rules,
            )
        if routine_key in {"adventure","hatch_special_ants","mechanical_workshop",
                           "insect_farm","mantis_gathering","snail",
                           "heal_wounded","dark_cavern","honey_jar","merchant",
                           "resource_output_boost","evolution_cave_legacy",
                           "evolution_cave_odyssey","commander_info","specialized_ant",
                           "gift_center","vip_points","beast_den"}:
            from .gameplay_suite import execute_gameplay_routine
            return execute_gameplay_routine(
                self,routine_key,instance,options,adb_path,adb_serial,stop_event,has_diamond_purchase_prompt,
                rules=rules,
            )
        if routine_key == "daily_quest":
            return self._execute_daily_quest(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "train_ants":
            return self._execute_train_ants(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "building_upgrading":
            return self._execute_building_upgrading(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "research":
            return self._execute_research(task,instance,options,adb_path,adb_serial,stop_event)
        if routine_key == "peanut":
            return self._execute_peanut(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "talents":
            # Zero taps = prep failed/already-set with no proven change:
            # honest neutral skip, never verified=True on zero actions
            # (no streak credit; run_verdict already fails it closed).
            if not talent_taps:
                return {"executor":"windows_adb_talent_preset","verified":False,
                        "taps":[],"skipped":True,"verified_skip":True,
                        "reason":"talent_preset_no_verified_change",
                        "talent_path":options.get("talent_path","Economy")}
            return {"executor":"windows_adb_talent_preset","verified":True,"taps":talent_taps,
                    "talent_path":options.get("talent_path","Economy")}
        if routine_key == "supply_caravan":
            return self._execute_supply_caravan(task, instance, options, adb_path, adb_serial)
        if routine_key == "arena":
            return self._execute_arena(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "in_game_quiz":
            return self._execute_katydid_quiz(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "alliance_shop":
            return self._execute_alliance_shop(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "event_center_sweep":
            return self._execute_event_center_sweep(task, instance, options, stop_event, adb_path, adb_serial)
        if routine_key == "daily_login_rewards":
            return DailyLoginStateMachine(self).run(
                task, instance, options, stop_event, adb_path, adb_serial,
            )
        plan = None
        taps = []
        previous_fingerprint = None
        routed_inspection = None
        world_search_used = False
        if routine_key in {"base_rewards", "quest_rewards", "rank_rewards"}:
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            if not _is_nest_hud_scene(_inspection_scene(inspection)):
                raise RuntimeError("Routine entry navigation requires a verified main nest HUD.")
            if routine_key == "base_rewards":
                inspection = self._navigate_sequence(
                    instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                    inspection, ("Mail",), taps, stop_event,
                )
            elif routine_key == "quest_rewards":
                inspection = self._navigate_sequence(
                    instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                    inspection, ("Quests",), taps, stop_event,
                )
            elif routine_key == "rank_rewards":
                inspection = self._navigate_sequence(
                    instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                    inspection, ("Events",), taps, stop_event,
                )
                inspection = self._navigate_first_available(
                    instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                    inspection, ("Rank", "Rank Rewards", "Ranking"), taps, stop_event,
                )
            routed_inspection = inspection
        if routine_key in {"gather_resources", "hunt_predator"}:
            searched = self._search_world_map_target(
                instance_id, routine_key, options, adb_path, adb_serial, taps, stop_event,
            )
            if searched is not None:
                routed_inspection = searched
                world_search_used = True
        building_route = ROUTINE_BUILDING_ROUTES.get(routine_key, ())
        if building_route and not world_search_used:
            if len(building_route) != 1:
                raise RuntimeError(f"{routine_key} building route requires a dedicated multi-building executor.")
            routed_inspection = self._navigate_to_building(
                instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                building_route[0], taps, stop_event,
            )

        for step_index in range(5):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Direct execution stopped by operator.")
            if step_index == 0 and routed_inspection is not None:
                inspection = routed_inspection
            else:
                inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            vision = inspection.get("vision_intelligence", {})
            if vision.get("blocked"):
                self._brain_preflight(instance_id, adb_path, adb_serial, routine_key)
                raise RuntimeError(
                    "Vision Intelligence detected an interrupted screen; traceback was attempted and this routine was stopped."
                )
            text = str(inspection.get("text") or "")
            if routine_key in {"gather_resources","hunt_predator","host_rally","join_rally"}:
                from .gameplay_suite import parse_march_queue
                queue = parse_march_queue(text)
                if queue is None:
                    raise RuntimeError("Live March Queue: could not OCR-confirm active/max march counter (X/5); dispatch blocked.")
                configured_cap = int(options.get("max_marches", 1))
                if configured_cap < 1 or configured_cap > 5 or queue["available_marches"] < 1:
                    raise RuntimeError(
                        f"Live March Queue: {queue['active_marches']}/{queue['max_marches']}; "
                        "no unlocked march slot is available or configured cap is invalid."
                    )
                record_execution_log(
                    instance_id,CATALOG[routine_key][0],"INFO",
                    f"Live March Queue OCR verified {queue['active_marches']}/{queue['max_marches']}; "
                    f"{queue['available_marches']} slot(s) free; configured maximum {configured_cap}.",
                )
            reserve=(rules or {}).get("stamina_ap_reserve",{})
            if reserve.get("enabled",True) and routine_key in {"gather_resources","hunt_predator","host_rally","join_rally"}:
                readings=parse_reserve_readings(text)
                minimum_stamina=int(reserve.get("min_stamina",30))
                if routine_key=="hunt_predator":
                    minimum_stamina=max(minimum_stamina,int(options.get("stamina_reserve_floor",0)))
                for field,minimum in (("stamina",minimum_stamina),
                                      ("ap",int(reserve.get("min_ap",20)))):
                    value=readings[field]
                    if value is None:
                        raise RuntimeError(f"Reserve Floor: visible {field.upper()} value was not verified; this hunting/rally action is paused.")
                    if value<minimum:
                        raise RuntimeError(f"Reserve Floor: {field.upper()} is {value}, below the configured minimum of {minimum}; this action is paused.")
            self._guard_incoming_attack(instance_id, inspection["image"], stop_event)
            override=(rules or {}).get("under_attack_override",{})
            shield_seconds=shield_timer_seconds(text)
            threshold=int(override.get("shield_threshold_minutes",15))*60
            if override.get("enabled",True) and re.search(r"shield|peace protection",text,re.IGNORECASE) and shield_seconds is not None and shield_seconds<=threshold:
                if override.get("auto_bubble") and re.search(r"free\s+(?:peace\s+)?shield|(?:peace\s+)?shield\s+(?:item\s+)?free",text,re.IGNORECASE) and not has_diamond_purchase_prompt(text):
                    free_region=self._best_region(inspection,("Free",))
                    if free_region:
                        inspection=self._tap_verified_region(instance_id,"Emergency Free Inventory Shield",adb_path,adb_serial,inspection,free_region,taps,stop_event)
                        text=str(inspection.get("text") or "")
                        if has_diamond_purchase_prompt(text):
                            raise RuntimeError("Emergency Auto-Bubble stopped at a monetization prompt; no purchase control was tapped.")
                _pause_outbound_for_emergency(instance_id,
                    f"Peace Shield timer reached {shield_seconds//60} minute(s), below the {threshold//60}-minute safety floor.",stop_event)
                raise RuntimeError("Emergency override: shield timer is below the configured floor; outbound marches paused.")
            if routine_key == "gather_resources" and not (
                    world_search_used or step_index > 0):
                # On the dispatch step the march-clash guard below owns
                # this decision, with close-tile-view + retarget on contested.
                self._guard_gather_tile(instance_id, inspection["image"])
                if world_search_used or (step_index > 0 and any(label in {"Gather", "March"} for label in (plan[step_index] if plan and step_index < len(plan) else ()))):
                    from .gameplay_suite import parse_march_queue
                    queue = parse_march_queue(text)
                    if queue is None:
                        raise RuntimeError("Live March Queue: could not OCR-confirm active/max march counter (X/5); dispatch blocked.")
                    configured_cap = max(1, min(5, int(options.get("max_marches", 1))))
                    if queue["available_marches"] < 1 or configured_cap < 1:
                        raise RuntimeError("Live March Queue is full; no gathering march was dispatched.")
                    record_execution_log(
                        instance_id,CATALOG[routine_key][0],"INFO",
                        f"Live March Queue verified at {queue['active_marches']}/{queue['max_marches']}; "
                        f"configured cap {configured_cap}; current run will use one available slot.",
                    )

            if (
                not _is_nest_hud_scene(_inspection_scene(inspection))
                and has_diamond_purchase_prompt(text)
            ):
                record_execution_log(instance_id, "Popup Safety", "WARN",
                    "Diamond/purchase prompt detected mid-routine; no automatic close or purchase tap was attempted.")
                raise RuntimeError("HARD BLOCK: Diamond/purchase prompt detected; routine stopped without interacting with the prompt.")
            if self._dismiss_safety_popup(adb_path, adb_serial, instance_id, inspection):
                raise RuntimeError("Popup Safety: unexpected screen detected; routine stopped for safe manual recovery.")

            # Gather is the only tile-moving routine. It requires a visible,
            # explicit Empty / Unoccupied marker and rejects Occupied.
            if routine_key == "gather_resources" and not (
                    world_search_used or step_index > 0) \
                    and not tile_is_verified_empty(text):
                raise RuntimeError("Collection Tile Guard: no explicit empty/unoccupied tile proof; gather was skipped.")

            if plan is None:
                plan = [("Gather", "March")] if routine_key == "gather_resources" and world_search_used else routine_action_plan(routine_key, options, text)
                if routed_inspection is not None and routine_key == "daisy":
                    resource = str(options.get("daisy_resource", "Food"))
                    if resource not in {"Food", "Leaf", "Water", "Fungi"}:
                        raise RuntimeError("Daisy route has an unsupported resource choice.")
                    plan = [(resource,), ("Free", "Claim")]
                elif routed_inspection is not None and routine_key in {"snail", "peanut"}:
                    plan = [("Free", "Claim")]
            if not plan:
                raise RuntimeError(
                    f"{routine_key} has no safe direct action plan (human confirmation or unsupported screen flow)."
                )
            if step_index >= len(plan):
                break

            step_candidates = plan[step_index]
            # Once the path has started, a missing next control means the UI
            # differs from the known path. Stop instead of tapping a guessed UI.
            region = self._best_region(inspection, step_candidates)
            if region is None:
                if step_index == 0 and not taps:
                    noop = already_done_noop_result(
                        routine_key, _inspection_scene(inspection), options)
                    if noop is not None:
                        record_execution_log(
                            instance_id, CATALOG[routine_key][0], "SUCCESS",
                            "Nothing claimable on the verified nest HUD; "
                            "already done / verified no-op, zero taps.")
                        return noop
                raise RuntimeError(
                    f"Could not verify step {step_index + 1}/{len(plan)} ({' / '.join(step_candidates)}) "
                    "with live OCR/template confidence."
                )
            if routine_key == "showdown_sweep":
                minimum = max(85.0, float(options.get("minimum_ocr_confidence", 0.85)) * 100.0)
                if float(region.get("confidence") or 0) < minimum:
                    raise RuntimeError("Showdown OCR preflight confidence is below the configured threshold.")

            if routine_key == "heal_wounded" and region["label"] == "Heal":
                if not re.search(r"healing\s+pool|\bfree\b", text, re.IGNORECASE):
                    raise RuntimeError("Healing Pool guard: no visible Healing Pool / Free evidence; heal blocked.")

            if is_hard_blocked_game_action(str(region.get("label") or ""), text):
                raise RuntimeError(f"HARD BLOCK: alliance/state/equipment action {region.get('label')!r} is prohibited.")

            if routine_key in {"gather_resources", "hunt_predator",
                               "host_rally", "join_rally"} \
                    and step_index == len(plan) - 1 \
                    and str(region.get("label") or "").strip().casefold() in {
                        "gather", "march", "attack", "hunt", "dispatch",
                        "join", "join rally", "host rally", "rally"}:
                guarded_inspection, guarded_region = \
                    self._pre_dispatch_march_guard(
                        instance_id, routine_key, options, adb_path,
                        adb_serial, inspection, region, step_candidates,
                        taps, stop_event)
                if guarded_inspection is None:
                    # Contested on every candidate: verified blocked
                    # no-op (gather_tile_not_clear_skip), zero dispatch taps.
                    return guarded_region
                inspection, region = guarded_inspection, guarded_region
                text = str(inspection.get("text") or "")

            inspection = self._tap_verified_region(
                instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                inspection, region, taps, stop_event,
            )
            after = inspection
            previous_fingerprint = after["fingerprint"]
            record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
                f"Screen transition verified after {region['label']}: {previous_fingerprint[:12]}.")

            if routine_key == "gather_resources" and step_index == 0 and not world_search_used:
                # The legacy level selector is navigation, not a gather.
                continue

        if not taps or (plan and len(taps) < len(plan)):
            raise RuntimeError("Routine did not complete its verified action path.")
        if routine_key in {"daily_login_rewards", "base_rewards", "quest_rewards",
                           "rank_rewards"} and not _is_nest_hud_scene(_inspection_scene(inspection)):
            self._brain_preflight(instance_id, adb_path, adb_serial, routine_key)
            inspection = self._capture_inspection(instance_id, adb_path, adb_serial)
            if not _is_nest_hud_scene(_inspection_scene(inspection)):
                raise RuntimeError("Routine action completed, but return to the main nest HUD was not verified.")
        record_execution_log(instance_id, CATALOG[routine_key][0], "SUCCESS",
            f"Direct ADB routine completed with {len(taps)} verified tap(s); final screen {previous_fingerprint or 'changed'}.")
        return {"executor": "windows_adb", "verified": True, "tap_count": len(taps),
                "taps": taps, "final_fingerprint": previous_fingerprint}


def _claim_direct_task(task_id: str, agent_id: str) -> dict | None:
    from .automation import safe_options
    current = datetime.now(timezone.utc)
    ts = current.isoformat()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        task = row_to_dict(db.execute("SELECT * FROM automation_tasks WHERE id=?", (task_id,)).fetchone())
        if not task or task["status"] != "queued":
            return None
        try:
            task_payload=json.loads(task["payload_json"] or "{}")
        except (ValueError,TypeError):
            task_payload={}
        manual_test=task_payload.get("source")=="matrix_run_now"
        pre_sleep_task=task_payload.get("source")=="pre_sleep_sweep"
        instance = row_to_dict(db.execute("""SELECT * FROM android_instances WHERE id=?""", (task["instance_id"],)).fetchone())
        if (
            not instance or instance["status"] != "online"
            or not _supports_direct_adb_instance(instance)
            or (not instance["bot_enabled"] and not manual_test)
        ):
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Desktop executor requires an online supported local ADB guest; ordinary automation also requires Bot enabled.", ts, task_id))
            return None
        network = db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
                             (task["instance_id"],)).fetchone()
        checked = parse(network["checked_at"]) if network else None
        age = (current - checked).total_seconds() if checked else None
        if not network or not network["connected"] or age is None or age < 0 or age > 90:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Network Guard is not freshly verified; direct ADB input blocked.", ts, task_id))
            return None
        pre_sleep_shield_check=pre_sleep_task and task["routine_key"]=="shield"
        on_demand = manual_test and task["routine_key"] == "deep_tally_scan"
        profile = db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=? AND routine_key=?",
                             (task["nest_id"], task["routine_key"])).fetchone()
        if not profile and not on_demand:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Routine is disabled or its profile is missing.", ts, task_id))
            return None
        if profile and not profile["enabled"] and not pre_sleep_shield_check and not manual_test:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Routine is disabled or its profile is missing.", ts, task_id))
            return None
        last = parse(profile["last_run_at"]) if profile else None
        if (not pre_sleep_task and not manual_test and last
                and current < last + timedelta(hours=int(profile["cooldown_hours"]))):
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Routine cooldown has not elapsed.", ts, task_id))
            return None
        defaults = CATALOG.get(task["routine_key"])
        if on_demand:
            defaults = ("Deep Tally Scan", "Account & Fleet", {"deep_tally_scan": True})
        if not defaults:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Unknown routine key blocked by direct executor.", ts, task_id))
            return None
        try:
            supplied = json.loads(profile["sub_options_json"] or "{}") if profile else {}
        except (ValueError, TypeError):
            supplied = {}
        options = safe_options(task["routine_key"], supplied) if task["routine_key"] in CATALOG else dict(defaults[2])
        try:
            rules = _execution_rules_for_nest(db,task["nest_id"])
        except (ValueError, TypeError):
            rules = safe_execution_rules({})
        lease = (current + timedelta(minutes=LEASE_MINUTES)).isoformat()
        db.execute("""UPDATE automation_tasks SET status='running',claimed_by=?,claimed_at=?,
            lease_expires_at=?,attempt_count=attempt_count+1,updated_at=? WHERE id=?""",
            (agent_id, ts, lease, ts, task_id))
        if manual_test:
            db.execute("""INSERT INTO instance_routine_status
                (instance_id,routine_key,nest_id,status,message,started_at,finished_at,cooldown_until,updated_at)
                VALUES(?,?,?,'running','Manual Matrix test is running.',?,NULL,NULL,?)
                ON CONFLICT(instance_id,routine_key) DO UPDATE SET
                  nest_id=excluded.nest_id,status='running',message=excluded.message,
                  started_at=excluded.started_at,finished_at=NULL,cooldown_until=NULL,
                  updated_at=excluded.updated_at""",
                (task["instance_id"],task["routine_key"],task["nest_id"],ts,ts))
        return {"task": dict(task), "instance": dict(instance), "options": options, "rules": rules, "agent_id": agent_id}


def _finish_direct_task(task_id: str, context: dict, result: dict, owner: str | None = None) -> bool:
    """Persist completion; with an owner, only if that execution still owns the lease."""
    ts = datetime.now(timezone.utc).isoformat()
    task = context["task"]
    owner = owner or context.get("agent_id")
    with connect() as db:
        if owner:
            row = db.execute(
                "SELECT claimed_by,status FROM automation_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if not row or row["claimed_by"] != owner or row["status"] not in ("claimed", "running"):
                log.warning(
                    "Fencing: refusing to finish task %s; lease owner is %r, not %r.",
                    task_id, row["claimed_by"] if row else None, owner)
                return False
        try:
            original_payload=json.loads(task.get("payload_json") or "{}")
        except (ValueError,TypeError):
            original_payload={}
        completed_payload={"source":"windows_adb_executor","result":result}
        # Keep the daily idempotency marker after the task finishes.
        if original_payload.get("pre_sleep_sweep_date"):
            completed_payload["pre_sleep_sweep_date"]=original_payload["pre_sleep_sweep_date"]
            completed_payload["origin"]="pre_sleep_sweep"
        db.execute("""UPDATE automation_tasks SET status='completed',completed_at=?,updated_at=?,
            claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,payload_json=? WHERE id=?""",
            (ts, ts, json.dumps(completed_payload), task_id))
        db.execute("""UPDATE nest_routine_profiles SET last_run_at=?,last_status='completed',updated_at=?
            WHERE nest_id=? AND routine_key=?""",
            (ts, ts, task["nest_id"], task["routine_key"]))
        profile=db.execute("""SELECT cooldown_hours FROM nest_routine_profiles
            WHERE nest_id=? AND routine_key=?""",(task["nest_id"],task["routine_key"])).fetchone()
        cooldown_until=(datetime.now(timezone.utc)+timedelta(hours=int(profile["cooldown_hours"]))).isoformat() if profile else None
        status_message=str((result or {}).get("reason") or "Routine completed and verified.")[:900]
        prior=db.execute("""SELECT started_at FROM instance_routine_status
            WHERE instance_id=? AND routine_key=?""",(context["instance"]["id"],task["routine_key"])).fetchone()
        db.execute("""INSERT INTO instance_routine_status
            (instance_id,routine_key,nest_id,status,message,started_at,finished_at,cooldown_until,updated_at)
            VALUES(?,?,?,'completed',?,?,?,?,?)
            ON CONFLICT(instance_id,routine_key) DO UPDATE SET
              nest_id=excluded.nest_id,status='completed',message=excluded.message,
              started_at=COALESCE(instance_routine_status.started_at,excluded.started_at),
              finished_at=excluded.finished_at,cooldown_until=excluded.cooldown_until,
              updated_at=excluded.updated_at""",
            (context["instance"]["id"],task["routine_key"],task["nest_id"],status_message,
             prior["started_at"] if prior and prior["started_at"] else ts,ts,cooldown_until,ts))
    return True


def _block_direct_task(task_id: str, error: str, apply_cooldown: bool = True,
                       owner: str | None = None, failure_class: str | None = None) -> bool:
    """Record a routine failure under the failure policy.

    Transient failures with attempts remaining are requeued with backoff
    (available_at) and do NOT touch the profile cooldown. Safety/permanent
    failures, exhausted retries, and manual/stop blocks keep the previous
    blocked + cooldown behavior. With an owner, fencing applies: a stale
    execution cannot overwrite the current owner's task state.
    """
    now = datetime.now(timezone.utc)
    ts = now.isoformat()
    failure_class = failure_class or classify_failure(error)
    retry_scheduled = None
    with connect() as db:
        task = db.execute(
            """SELECT nest_id,routine_key,instance_id,attempt_count,max_attempts,
                      claimed_by,status FROM automation_tasks WHERE id=?""", (task_id,)
        ).fetchone()
        if owner and (not task or task["claimed_by"] != owner
                      or task["status"] not in ("claimed", "running")):
            log.warning(
                "Fencing: refusing to block task %s; lease owner is %r, not %r.",
                task_id, task["claimed_by"] if task else None, owner)
            return False
        attempt = int(task["attempt_count"]) if task else 0
        max_attempts = int(task["max_attempts"]) if task else 0
        retry = (failure_class == "transient" and apply_cooldown
                 and task is not None and attempt < max_attempts)
        if retry:
            backoff = TRANSIENT_RETRY_BACKOFF_MINUTES[
                min(max(attempt - 1, 0), len(TRANSIENT_RETRY_BACKOFF_MINUTES) - 1)]
            available_at = (now + timedelta(minutes=backoff)).isoformat()
            db.execute("""UPDATE automation_tasks SET status='queued',last_error=?,
                claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,
                available_at=?,updated_at=? WHERE id=?""",
                (f"[transient attempt {attempt}/{max_attempts}] {str(error)[:900]}",
                 available_at, ts, task_id))
            db.execute("""UPDATE nest_routine_profiles SET last_status='retry_scheduled',
                updated_at=? WHERE nest_id=? AND routine_key=?""",
                (ts, task["nest_id"], task["routine_key"]))
            log.info(
                "Transient failure task=%s routine=%s attempt=%s/%s retry_in=%sm: %s",
                task_id, task["routine_key"], attempt, max_attempts, backoff,
                str(error)[:300])
            status, cooldown_until = "queued", available_at
            retry_scheduled = {
                "attempt": attempt, "max_attempts": max_attempts,
                "backoff_minutes": backoff, "available_at": available_at,
                "routine_key": task["routine_key"],
            }
            message = (f"Transient failure (attempt {attempt}/{max_attempts}); "
                       f"retry scheduled in {backoff} min: {str(error)[:700]}")
        else:
            exhausted = failure_class == "transient" and apply_cooldown and task is not None
            db.execute("""UPDATE automation_tasks SET status='blocked',last_error=?,claimed_by=NULL,
                claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",
                (f"[{failure_class}] {str(error)[:900]}", ts, task_id))
            if task and apply_cooldown:
                db.execute("""UPDATE nest_routine_profiles SET last_run_at=?,last_status='blocked',updated_at=?
                    WHERE nest_id=? AND routine_key=?""",
                    (ts, ts, task["nest_id"], task["routine_key"]))
            log.info(
                "%s failure task=%s routine=%s attempt=%s/%s%s: %s",
                failure_class, task_id,
                task["routine_key"] if task else "?", attempt, max_attempts,
                " (retries exhausted; cooldown applies)" if exhausted else "",
                str(error)[:300])
            status = "blocked"
            profile = db.execute("""SELECT cooldown_hours FROM nest_routine_profiles
                WHERE nest_id=? AND routine_key=?""",
                (task["nest_id"], task["routine_key"])).fetchone() if task else None
            cooldown_until = (now + timedelta(hours=int(profile["cooldown_hours"]))).isoformat() \
                if profile and apply_cooldown else None
            message = str(error)[:900]
        if task and task["instance_id"]:
            prior=db.execute("""SELECT started_at FROM instance_routine_status
                WHERE instance_id=? AND routine_key=?""",(task["instance_id"],task["routine_key"])).fetchone()
            db.execute("""INSERT INTO instance_routine_status
                (instance_id,routine_key,nest_id,status,message,started_at,finished_at,cooldown_until,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(instance_id,routine_key) DO UPDATE SET
                  nest_id=excluded.nest_id,status=excluded.status,message=excluded.message,
                  started_at=COALESCE(instance_routine_status.started_at,excluded.started_at),
                  finished_at=excluded.finished_at,cooldown_until=excluded.cooldown_until,
                  updated_at=excluded.updated_at""",
                (task["instance_id"],task["routine_key"],task["nest_id"],status,message,
                 prior["started_at"] if prior and prior["started_at"] else ts,ts,cooldown_until,ts))
    if retry_scheduled:
        try:
            run = latest_run_for_task(task_id)
            if run:
                safe_record_run_event(
                    run["run_id"], "retry_scheduled",
                    step_name=retry_scheduled["routine_key"],
                    detail={**retry_scheduled,
                            "failure_code": failure_code_for(error, failure_class)},
                )
        except Exception:
            log.debug("Retry-scheduled telemetry skipped", exc_info=True)
    return True


def _pause_outbound_for_emergency(instance_id: str, reason: str, stop_event=None) -> None:
    ts=datetime.now(timezone.utc).isoformat()
    with connect() as db:
        db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",(ts,instance_id))
        db.execute("""UPDATE automation_tasks SET status='blocked',updated_at=?,last_error=?
            WHERE instance_id=? AND status='queued'""",(ts,"Emergency stop: "+reason[:700],instance_id))
    record_execution_log(instance_id,"CRITICAL EMERGENCY OVERRIDE","ERROR",
        reason+" Outbound task queue paused; no Diamond spend was attempted.")
    if stop_event is not None:stop_event.set()


def _queued_candidates(db, instance_id: str, nest_id: str,
                       now_iso: str) -> list[dict]:
    """Dispatchable queued tasks for one slot.

    Ordinary work is scoped to the active nest/character. An explicit
    single-routine Matrix test (``matrix_run_now``) is operator intent for
    THIS slot and must be a candidate whatever character is currently
    active -- otherwise it sits "queued" forever while BOT is OFF and the
    worker thread exits without ever seeing it (2026-12-24 live stall:
    Daily Quest queued, not running, BOT OFF).
    """
    rows = db.execute(
        """SELECT id,routine_key,nest_id,created_at,payload_json
           FROM automation_tasks
           WHERE instance_id=? AND status='queued' AND available_at<=?
             AND (nest_id=? OR payload_json LIKE '%matrix_run_now%')""",
        (instance_id, now_iso, nest_id)).fetchall()
    return rows_to_dicts(rows)


class DirectRuntimeManager:
    """One local ADB task consumer per explicitly started LDPlayer slot."""

    def __init__(self, executor: DirectADBExecutor | None = None):
        self.executor = executor or DirectADBExecutor()
        self._workers: dict[str, tuple[threading.Event, threading.Thread]] = {}
        self._consecutive_errors: dict[str, int] = {}
        self._slot_pause_until: dict[str, float] = {}
        self._slot_pause_counts: dict[str, int] = {}
        self._slot_last_reboot_at: dict[str, float] = {}
        self._plan_backoff: dict[str, DegradationBackoff] = {}
        self._poison = PoisonTracker()
        self._ldplayer_recovery_slots: dict[str, dict] = {}
        # Grace after the routine deadline for cooperative cancellation
        # to land at a boundary before the slot is quarantined.
        self.deadline_grace_seconds = 30.0
        self._quarantine: dict[str, tuple[threading.Thread, float, str]] = {}
        self._wake_events: dict[str, threading.Event] = {}
        self._lock = threading.RLock()

    def _attempt_ldplayer_recovery(self, instance_id: str) -> bool:
        """Reboot one confirmed LDPlayer slot after repeated worker faults; never alter emulator config."""
        try:
            row = self._ldplayer_recovery_slots.get(str(instance_id))
            if not row or str(row.get("emulator_engine") or "").casefold() != "ldplayer":
                return False
            from .ldconsole_supervisor import LDConsoleSupervisor
            from .emulator_scanner import find_adb_for_console, resolve_ldplayer_adb_serial
            console_path = str(row["console_path"] or LDConsoleSupervisor.discover_console() or "")
            if not console_path:
                return False
            from .adb_transport import run_adb_command

            def adb_shell(current, command):
                adb = find_adb_for_console(console_path)
                serial = resolve_ldplayer_adb_serial(
                    console_path, current.index, adb_path=adb,
                )
                result = run_adb_command(adb, serial, ["shell", *str(command).split()], timeout=10)
                if result.returncode:
                    raise RuntimeError((result.stderr or result.stdout or "ADB readiness probe failed").strip())
                return str(result.stdout or "")

            def hud_ready(_current):
                try:
                    adb = find_adb_for_console(console_path)
                    serial = resolve_ldplayer_adb_serial(
                        console_path, int(row["emulator_index"]), adb_path=adb,
                    )
                    inspection = self.executor._capture_inspection(instance_id, adb, serial)
                    return _is_nest_hud_scene(_inspection_scene(inspection))
                except Exception:
                    return False

            supervisor = LDConsoleSupervisor(
                console_path, adb_shell=adb_shell, hud_ready=hud_ready,
            )
            supervisor.recover_after_failures(
                int(row["emulator_index"]), consecutive_failures=3,
                threshold=3, boot_timeout_s=90,
            )
            return True
        except Exception as exc:
            log.warning("LDPlayer recovery did not complete for %s: %s", instance_id, str(exc)[:240])
            return False

    def _record_slot_error(self, instance_id: str, error: Exception, stop_event,
                           failure_class: str | None = None) -> bool:
        """Record a slot error; return True when the slot is paused.

        Policy (queue-stall fixes): transient failures never strike
        (they retry with backoff under the failure policy).  Three
        consecutive non-transient errors pause the slot for a bounded,
        escalating period with auto-resume -- the bot is never
        permanently disabled by an exception.  An emulator reboot is
        attempted only on defined fatal signals and at most once per
        reboot cooldown, so a sick slot cannot reboot-loop.
        """
        failure_class = failure_class or classify_failure(str(error))
        if failure_class == "transient":
            record_execution_log(
                instance_id, "Direct ADB Runtime", "WARN",
                format_queue_event("slot_transient_error")
                + f" Transient slot error (no strike): {str(error)[:400]}",
            )
            return False
        with self._lock:
            count = self._consecutive_errors.get(instance_id, 0) + 1
            self._consecutive_errors[instance_id] = count
        if count < SLOT_ERROR_STRIKE_LIMIT:
            record_execution_log(
                instance_id, "Direct ADB Runtime", "WARN",
                f"Slot worker exception {count}/{SLOT_ERROR_STRIKE_LIMIT} "
                f"[{failure_class}]: {str(error)[:500]}. "
                "The worker will retry after its normal backoff.",
            )
            return False
        now_mono = time.monotonic()
        if is_fatal_slot_signal(error):
            with self._lock:
                last_reboot = self._slot_last_reboot_at.get(instance_id)
            if (last_reboot is None
                    or now_mono - last_reboot >= SLOT_REBOOT_COOLDOWN_SECONDS):
                with self._lock:
                    self._slot_last_reboot_at[instance_id] = now_mono
                if self._attempt_ldplayer_recovery(instance_id):
                    with self._lock:
                        self._consecutive_errors.pop(instance_id, None)
                    record_execution_log(
                        instance_id, "LDPlayer Fleet Recovery", "SUCCESS",
                        format_queue_event("slot_reboot_recovered")
                        + " Fatal slot signal triggered a supervised LDPlayer reboot; "
                        "Android boot and nest HUD readiness were verified. "
                        "The routine queue may retry safely.",
                    )
                    return False
            else:
                log.warning("Fatal slot signal for %s inside reboot cooldown; "
                            "pausing instead of reboot-looping", instance_id)
        with self._lock:
            pause_count = self._slot_pause_counts.get(instance_id, 0) + 1
            self._slot_pause_counts[instance_id] = pause_count
            self._consecutive_errors.pop(instance_id, None)
        pause_seconds = slot_pause_seconds(pause_count, failure_class)
        with self._lock:
            self._slot_pause_until[instance_id] = now_mono + pause_seconds
        record_execution_log(
            instance_id, "Direct ADB Runtime", "ERROR",
            format_queue_event("slot_paused", failure_class=failure_class,
                               pause_seconds=pause_seconds,
                               pause_count=pause_count)
            + f" SLOT PAUSED for {pause_seconds // 60} min after "
            f"{SLOT_ERROR_STRIKE_LIMIT} consecutive {failure_class} errors; "
            "it will auto-resume. "
            f"Last error: {str(error)[:500]}",
        )
        return True

    def _slot_pause_remaining(self, instance_id: str) -> float:
        """Seconds left in a bounded slot pause; logs auto-resume once."""
        with self._lock:
            until = self._slot_pause_until.get(instance_id)
            if until is None:
                return 0.0
            remaining = until - time.monotonic()
            if remaining > 0:
                return remaining
            self._slot_pause_until.pop(instance_id, None)
        record_execution_log(
            instance_id, "Direct ADB Runtime", "INFO",
            format_queue_event("slot_resumed")
            + " Slot auto-resumed after bounded pause; routine dispatch resumes.",
        )
        return 0.0

    def _clear_slot_errors(self, instance_id: str) -> None:
        with self._lock:
            self._consecutive_errors.pop(instance_id, None)
            self._slot_pause_counts.pop(instance_id, None)

    def slot_state(self, instance_id: str) -> dict:
        """Honest dispatch state for UI: paused/quarantined/worker."""
        try:
            paused = self._slot_pause_remaining(instance_id)
        except Exception:
            paused = 0.0
        try:
            quarantined = self._slot_quarantined(instance_id)
        except Exception:
            quarantined = False
        worker_alive = False
        try:
            with self._lock:
                worker = (getattr(self, "_workers", {}) or {}).get(
                    str(instance_id))
            worker_alive = bool(worker and worker[1].is_alive())
        except Exception:
            pass
        if quarantined:
            code = "slot_quarantined"
        elif paused > 0:
            code = "slot_paused"
        elif not worker_alive:
            code = "direct_runtime_unavailable"
        else:
            code = None
        return {"paused_seconds": int(paused), "quarantined": quarantined,
                "worker_alive": worker_alive, "waiting_code": code}

    def _slot_quarantined(self, instance_id: str) -> bool:
        """True while a deadline-expired execution thread is still alive.

        Python threads cannot be force-killed, so the honest contract
        is: the task is marked transient-timeout and fenced immediately
        (its late finish cannot overwrite the retry), the routine is
        cancelled at its next boundary, and no new routine is
        dispatched to this slot until the zombie thread actually exits.
        That prevents double execution on one screen at the cost of the
        slot waiting for a thread that ignores every boundary.
        """
        with self._lock:
            entry = self._quarantine.get(str(instance_id))
            if entry is None:
                return False
            thread, since, task_id = entry
            if thread.is_alive():
                return True
            self._quarantine.pop(str(instance_id), None)
        record_execution_log(
            instance_id, "Direct ADB Runtime", "INFO",
            f"Slot quarantine lifted: deadline-expired execution of task "
            f"{task_id} exited after {time.monotonic() - since:.0f}s; "
            "routine dispatch resumes.")
        return False

    def _execute_task_with_deadline(self, instance_id: str, task_id: str,
                                    context: dict, stop_event,
                                    agent_id: str) -> dict:
        """Run one claimed task in a child thread bounded by its deadline.

        The routine's own DeadlineContext aborts it cooperatively at
        capture/tap/sleep/wait boundaries; this join is the backstop
        for code paths that check nothing.  On expiry + grace the task
        raises RoutineDeadlineError here (transient; caller blocks /
        requeues with fencing) and the slot is quarantined until the
        child thread exits.
        """
        from .routine_deadlines import (
            RoutineDeadlineError, RoutineStallError,
            resolve_deadline_seconds,
        )
        routine_key = str(context["task"]["routine_key"])
        deadline_seconds = resolve_deadline_seconds(
            routine_key, context.get("options"), context.get("rules"))
        outcome: dict[str, Any] = {}

        def _child():
            try:
                from .fleet_command import instance_screen_lock
                with instance_screen_lock(instance_id), _LeaseHeartbeat(task_id, agent_id):
                    outcome["result"] = self.executor.execute(
                        context["task"], context["instance"],
                        context["options"], stop_event, context.get("rules"),
                    )
            except BaseException as exc:  # surfaced in the parent thread
                outcome["error"] = exc

        thread = threading.Thread(
            target=_child, name=f"monkey-routine-{instance_id[:8]}",
            daemon=True)
        thread.start()
        # Heartbeat watchdog: 1s poll, log only on progress change,
        # stall (no completed substep in 45s) = named terminal. The
        # stall budget is not the routine deadline: a progressing
        # routine runs to its deadline, however long that is.
        _watch_started = time.monotonic()
        _watch_deadline = _watch_started + deadline_seconds + self.deadline_grace_seconds
        _stalled = False
        _last_progress = -1
        while thread.is_alive() and time.monotonic() < _watch_deadline:
            thread.join(timeout=max(0.05, min(1.0, _watch_deadline - time.monotonic())))
            try:
                from .run_verdict import heartbeat as _hb
                _entry = _hb(instance_id)
                if _entry:
                    _progress = int(_entry.get("progress") or 0)
                    if _progress != _last_progress:
                        _last_progress = _progress
                        record_execution_log(instance_id, routine_key, "INFO",
                            f"HEARTBEAT {routine_key} step={_entry.get('step')} "
                            f"age={_entry.get('age_seconds',0):.0f}s "
                            f"elapsed={_entry.get('elapsed_seconds',0):.0f}s "
                            f"progress={_progress} detail={_entry.get('detail') or ''}")
                    elif _entry.get("stalled"):
                        _stalled = True
                        break
            except Exception:
                pass
        if _stalled and thread.is_alive():
            try:
                from .run_verdict import mark_terminal_timeout
                mark_terminal_timeout(instance_id, "routine_timeout_no_heartbeat")
            except Exception:
                pass
            cancel = getattr(self.executor, "cancel_routine", None)
            if callable(cancel):
                cancel(instance_id, "routine_timeout_no_heartbeat")
            with self._lock:
                self._quarantine[str(instance_id)] = (thread, time.monotonic(), task_id)
            # Fence + single terminal verdict now: late success is
            # quarantined, streak resets, screenshot is captured from
            # the freshest frame, delivery follows the verdict outbox.
            _emit = getattr(self.executor,
                            "_emit_terminal_timeout_verdict", None)
            if callable(_emit):
                _emit(instance_id, routine_key,
                      "routine_timeout_no_heartbeat",
                      int((time.monotonic() - _watch_started) * 1000))
            record_execution_log(instance_id, routine_key, "ERROR",
                "[routine_timeout_no_heartbeat] No progress heartbeat "
                "for 45s; run terminally failed, slot quarantined, "
                "emulator not closed.")
            raise RoutineStallError(routine_key, 45.0, deadline_seconds)
        if thread.is_alive():
            try:
                from .run_verdict import mark_terminal_timeout
                mark_terminal_timeout(instance_id, "routine_deadline")
            except Exception:
                pass
            cancel = getattr(self.executor, "cancel_routine", None)
            if callable(cancel):
                cancel(instance_id,
                       "scheduler deadline enforcement: execution did not "
                       "stop at a boundary within the grace period")
            with self._lock:
                self._quarantine[str(instance_id)] = (
                    thread, time.monotonic(), task_id)
            _emit = getattr(self.executor,
                            "_emit_terminal_timeout_verdict", None)
            if callable(_emit):
                _emit(instance_id, routine_key, "routine_deadline",
                      int((time.monotonic() - _watch_started) * 1000))
            record_execution_log(
                instance_id, "Direct ADB Runtime", "WARN",
                f"Routine {routine_key} exceeded its "
                f"{deadline_seconds:.0f}s deadline plus "
                f"{self.deadline_grace_seconds:.0f}s grace; task marked "
                "transient timeout and slot quarantined until the "
                "execution thread exits.")
            raise RoutineDeadlineError(
                routine_key, deadline_seconds,
                deadline_seconds + self.deadline_grace_seconds)
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("result") or {}

    @staticmethod
    def enabled() -> bool:
        supported_host = os.name == "nt" or sys.platform.startswith("linux")
        return (supported_host and os.getenv("MONKEY_BOT_DESKTOP", "").strip() == "1"
                and os.getenv("MONKEY_BOT_DIRECT_RUNTIME", "1").strip().lower() not in {"0", "false", "off", "no"})

    def start(self, instance_id: str) -> dict:
        if not self.enabled():
            return {"instance_id": instance_id, "active": False, "mode": "agent_queue"}
        with connect() as db:
            slot = db.execute("""SELECT emulator_engine,emulator_index,console_path,adb_port,endpoint,status
                FROM android_instances WHERE id=?""", (instance_id,)).fetchone()
        if not _supports_direct_adb_instance(slot):
            return {"instance_id": instance_id, "active": False, "mode": "agent_queue"}
        mode = _direct_runtime_mode(slot)
        with self._lock:
            current = self._workers.get(instance_id)
            if current and current[1].is_alive():
                return {"instance_id": instance_id, "active": True, "mode": mode}
            stop_event = threading.Event()
            thread = threading.Thread(target=self._run, args=(instance_id, stop_event),
                                      name=f"monkey-adb-{instance_id[:8]}", daemon=True)
            self._workers[instance_id] = (stop_event, thread)
            thread.start()
        return {"instance_id": instance_id, "active": True, "mode": mode}

    def run_once(self, instance_id: str, task_id: str) -> dict:
        """Execute exactly one queued Matrix test, or prioritize it in an active slot worker."""
        if not self.enabled():
            return {"instance_id":instance_id,"active":False,"mode":"agent_queue","queued":True}
        with connect() as db:
            slot=db.execute("""SELECT emulator_engine,emulator_index,console_path,adb_port,endpoint,status
                FROM android_instances WHERE id=?""",(instance_id,)).fetchone()
        if not _supports_direct_adb_instance(slot):
            return {"instance_id":instance_id,"active":False,"mode":"agent_queue","queued":True}
        mode = _direct_runtime_mode(slot)
        with self._lock:
            current=self._workers.get(instance_id)
            if current and current[1].is_alive():
                # Wake the idle poll immediately instead of waiting out
                # its 2s tick after a Run Now click.
                self._wake_events.setdefault(instance_id, threading.Event()).set()
                return {"instance_id":instance_id,"active":True,"mode":mode,"queued":True,"task_id":task_id}
            stop_event=threading.Event()
            thread=threading.Thread(
                target=self._run_once,args=(instance_id,task_id,stop_event),
                name=f"monkey-run-once-{instance_id[:8]}",daemon=True,
            )
            self._workers[instance_id]=(stop_event,thread)
            thread.start()
        return {"instance_id":instance_id,"active":True,"mode":mode,"queued":False,"task_id":task_id}

    def _run_once(self, instance_id: str, task_id: str, stop_event: threading.Event) -> None:
        agent_id=f"{DIRECT_EXECUTOR_AGENT}:{socket.gethostname()}:matrix-run-now"
        task_name="Matrix Run Now"
        context=None
        try:
            if self._slot_quarantined(instance_id):
                reason="Slot quarantined: a deadline-expired execution is still exiting; Run Now was not dispatched."
                _block_direct_task(task_id,reason,apply_cooldown=False)
                record_execution_log(instance_id,task_name,"WARN",reason)
                return
            context=_claim_direct_task(task_id,agent_id)
            if not context:
                with connect() as db:
                    row=db.execute("SELECT routine_key,last_error FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
                reason=(row["last_error"] if row else None) or "Run Now could not claim the selected routine."
                _block_direct_task(task_id,reason,apply_cooldown=False)
                record_execution_log(instance_id,task_name,"WARN",reason)
                return
            task_name=CATALOG.get(context["task"]["routine_key"],("Deep Tally Scan",))[0]
            record_execution_log(instance_id,task_name,"INFO",
                "Run Now executing this routine only on the selected LDPlayer slot.")
            result=self._execute_task_with_deadline(
                instance_id,task_id,context,stop_event,agent_id)
            _finish_direct_task(task_id,context,result,owner=agent_id)
            record_execution_log(instance_id,task_name,"SUCCESS",
                "Run Now completed this single-routine test; "+str((result or {}).get("reason") or "execution result persisted.")[:500])
        except Exception as exc:
            _block_direct_task(task_id,str(exc),apply_cooldown=False,
                               owner=agent_id if context else None)
            record_execution_log(instance_id,task_name,"WARN",f"Run Now blocked: {exc}"[:900])
            try:
                from .fleet_command import recover_slot_after_navigation_failure
                recover_slot_after_navigation_failure(instance_id, str(exc))
            except Exception as recovery_error:
                log.debug("Run Now slot recovery failed for %s: %s", instance_id, recovery_error)
        finally:
            with self._lock:
                current=self._workers.get(instance_id)
                if current and current[1] is threading.current_thread():
                    self._workers.pop(instance_id,None)
            # Chain queued manual tests: Arena Run Now queued behind an
            # Alliance test stranded when this run-once worker exited
            # (2026-12-24 13:26, logs still Alliance). Dispatch the next
            # queued Matrix test FIFO instead of leaving it workerless.
            try:
                with connect() as db:
                    nxt=db.execute(
                        """SELECT id,routine_key FROM automation_tasks
                           WHERE instance_id=? AND status='queued'
                             AND payload_json LIKE '%matrix_run_now%'
                           ORDER BY created_at LIMIT 1""",
                        (instance_id,)).fetchone()
                if nxt:
                    record_execution_log(
                        instance_id, "Matrix Run Now", "INFO",
                        f"[queued_behind_running_routine] Dispatching "
                        f"queued manual test {nxt['routine_key']} next "
                        "on this slot.")
                    self.run_once(instance_id, nxt["id"])
            except Exception as chain_error:
                log.debug("Run Now chain dispatch skipped for %s: %s",
                          instance_id, chain_error)

    def stop(self, instance_id: str, timeout: float = 25.0) -> bool:
        with self._lock:
            worker = self._workers.get(instance_id)
            if not worker:
                return True
            worker[0].set()
        if worker[1] is not threading.current_thread():
            worker[1].join(timeout=timeout)
        return not worker[1].is_alive()

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            for stop_event, _thread in workers:
                stop_event.set()
        for _stop_event, thread in workers:
            if thread is not threading.current_thread():
                thread.join(timeout=25.0)

    def active_instances(self) -> list[str]:
        with self._lock:
            return [key for key, (_event, thread) in self._workers.items() if thread.is_alive()]

    def _run(self, instance_id: str, stop_event: threading.Event) -> None:
        agent_id = f"{DIRECT_EXECUTOR_AGENT}:{socket.gethostname()}"
        active_runtime = 0.0
        next_break_after = None
        last_phase_notice_key = None
        last_phase_notice_at = 0.0
        record_execution_log(instance_id, "Direct ADB Runtime", "INFO",
                             "Local host-side ADB runtime worker started; no external Android agent is required.")
        while not stop_event.is_set():
            pause_remaining = self._slot_pause_remaining(instance_id)
            if pause_remaining > 0:
                stop_event.wait(min(pause_remaining, 5.0))
                continue
            try:
                bedtime_events = []
                ordered_candidates = []
                plan_degradation_event = None
                with connect() as db:
                    instance = db.execute(
                        "SELECT bot_enabled,status,emulator_engine,emulator_index,console_path,endpoint,adb_port "
                        "FROM android_instances WHERE id=?",
                                          (instance_id,)).fetchone()
                    if instance and str(instance["emulator_engine"] or "").casefold() == "ldplayer":
                        self._ldplayer_recovery_slots[instance_id] = dict(instance)
                    else:
                        self._ldplayer_recovery_slots.pop(instance_id, None)
                    active_character = db.execute("""SELECT id FROM instance_characters
                        WHERE instance_id=? AND is_active=1 AND include_in_rotation=1
                        ORDER BY sort_order LIMIT 1""", (instance_id,)).fetchone()
                    selected_roster = db.execute("""SELECT 1 FROM instance_characters
                        WHERE instance_id=? LIMIT 1""", (instance_id,)).fetchone()
                    assignment = db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
                        FROM assignments x JOIN accounts a ON a.id=x.account_id
                        WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""", (instance_id,)).fetchone()
                    nest_id = ("character:"+active_character["id"]) if active_character else (
                        "__no_active_character__" if selected_roster else
                        (assignment["nest_id"] if assignment else "instance:" + instance_id)
                    )
                    rules = _execution_rules_for_nest(db, nest_id)
                    local_now = datetime.now().astimezone()
                    sleep_active = _sleep_window_active(rules, local_now)
                    sleep = rules.get("daily_sleep_window", {})
                    bedtime = rules.get("pre_sleep_sweep", {})
                    if bedtime.get("enabled") and sleep.get("enabled"):
                        sleep_start = next_sleep_start(local_now, sleep["start_time"])
                        lead = int(bedtime.get("lead_minutes", 5))
                        sweep_start = sleep_start - timedelta(minutes=lead)
                        if sweep_start <= local_now < sleep_start:
                            marker = sleep_start.date().isoformat()
                            seen = db.execute("""SELECT id FROM automation_tasks WHERE instance_id=?
                                AND payload_json LIKE ? LIMIT 1""",
                                (instance_id, "%pre_sleep_sweep_date%" + marker + "%")).fetchone()
                            if not seen:
                                for sweep_key in ("gather_resources", "shield"):
                                    rule = db.execute("""SELECT enabled,last_run_at,cooldown_hours
                                        FROM nest_routine_profiles WHERE nest_id=? AND routine_key=?""",
                                        (nest_id, sweep_key)).fetchone()
                                    if not rule:
                                        continue
                                    # Gather is a real outbound action and remains opt-in.
                                    # The bedtime shield check is read-only and is part of
                                    # the explicit Pre-Sleep Sweep setting even when Auto-Shield
                                    # is disabled in the ordinary routine matrix.
                                    if sweep_key=="gather_resources" and not rule["enabled"]:
                                        continue
                                    active = db.execute("""SELECT id FROM automation_tasks
                                        WHERE instance_id=? AND routine_key=?
                                        AND status IN ('queued','claimed','running') LIMIT 1""",
                                        (instance_id, sweep_key)).fetchone()
                                    if active:
                                        continue
                                    ts = datetime.now(timezone.utc).isoformat()
                                    db.execute("""INSERT INTO automation_tasks
                                        (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at)
                                        VALUES(?,?,?,?,'queued',?,0,5,?,?,?)""",
                                        (str(uuid4()), nest_id, sweep_key, instance_id,
                                         json.dumps({"source":"pre_sleep_sweep","pre_sleep_sweep_date":marker}),
                                         ts, ts, ts))
                                    bedtime_events.append(sweep_key)
                    if sleep_active:
                        candidates = []
                    else:
                        # Includes explicit Matrix run-now tests for this
                        # slot even when another character is active, so a
                        # queued manual routine runs or fails named instead
                        # of stranding behind BOT OFF.
                        candidates = _queued_candidates(
                            db, instance_id, nest_id,
                            datetime.now(timezone.utc).isoformat())
                    if candidates:
                        order = routine_order_for_profile(db, nest_id)
                        rank = {key: index for index, key in enumerate(order)}
                        plan_backoff = self._plan_backoff.setdefault(
                            instance_id, DegradationBackoff())
                        try:
                            if not plan_backoff.should_attempt(time.monotonic()):
                                raise RuntimeError(
                                    "Commander Intent plan retry is in backoff")
                            intent_row = db.execute(
                                "SELECT intent_id FROM commander_intent_settings WHERE scope_id=?",
                                (instance_id,),
                            ).fetchone()
                            intent_id = intent_row["intent_id"] if intent_row else "manual"
                            from .commander_intent import build_execution_plan
                            intent_plan = build_execution_plan(db, instance_id, nest_id, intent_id)
                            plan_backoff.record_success()
                            planned_rank = {
                                item["routine_key"]: index
                                for index, item in enumerate(intent_plan["runnable"])
                            }
                            skipped_keys = {
                                item["routine_key"] for item in intent_plan["skipped"]
                            }
                            kept = []
                            for candidate in candidates:
                                try:
                                    candidate_payload = json.loads(candidate["payload_json"] or "{}")
                                except (ValueError, TypeError):
                                    candidate_payload = {}
                                source = candidate_payload.get("source")
                                # Explicit single-routine tests and the configured
                                # pre-sleep sweep keep their existing operator intent.
                                if source in {"matrix_run_now", "pre_sleep_sweep"}:
                                    kept.append(candidate)
                                elif candidate["routine_key"] not in skipped_keys:
                                    kept.append(candidate)
                            candidates = kept
                            if intent_id == "manual" and not intent_plan.get("event_reset_urgent"):
                                planned_rank = rank
                            else:
                                for key, value in rank.items():
                                    planned_rank.setdefault(key, len(planned_rank) + value)
                            rank = planned_rank
                        except Exception as plan_error:
                            # Degrade, never block: guard-gated routines
                            # (reserve/Diamond prerequisites) stay held
                            # fail-closed, unaffected work dispatches on
                            # the standard queue, and plan generation
                            # retries with backoff instead of every tick.
                            if "retry is in backoff" in str(plan_error):
                                # Already backing off: do not re-record,
                                # or every tick would push the retry out
                                # forever and the plan would never recover.
                                delay = max(0.0, plan_backoff.next_attempt_at
                                            - time.monotonic())
                            else:
                                delay = plan_backoff.record_failure(time.monotonic())
                            dispatchable, held = plan_fallback_candidates(candidates)
                            log.error(
                                "Commander Intent preflight unavailable for %s; "
                                "dispatching %d unaffected task(s), holding %d "
                                "guard-gated, plan retry in %ss: %s",
                                instance_id, len(dispatchable), len(held),
                                int(delay), plan_error)
                            # Deferred: execution-log writes use their own
                            # connection and must not nest inside this
                            # transaction.
                            plan_degradation_event = (
                                format_queue_event(
                                    "commander_plan_unavailable",
                                    dispatching=len(dispatchable),
                                    held=len(held), retry_seconds=int(delay))
                                + " Commander Intent plan unavailable; unaffected "
                                "work continues on the standard queue, "
                                f"guard-gated work held. Error: {str(plan_error)[:300]}")
                            candidates = dispatchable
                        _now_utc = datetime.now(timezone.utc)
                        def _task_priority(item):
                            return task_priority_key(item, rank, _now_utc)
                        ordered_candidates = sorted(candidates, key=_task_priority)
                        task = ordered_candidates[0] if ordered_candidates else None
                    else:
                        task = None
                # Bounded phase deferral: a phase-gated task waiting
                # past the maximum parks with a code instead of
                # starving silently behind an unreadable banner.
                if ordered_candidates and rules.get("sync_colony_action_phase") is True:
                    _now_utc = datetime.now(timezone.utc)
                    expired_phase = [
                        item for item in ordered_candidates
                        if phase_for_routine(item["routine_key"])
                        and phase_deferral_expired(item, _now_utc)
                    ]
                    if expired_phase:
                        with connect() as db:
                            for item in expired_phase:
                                db.execute(
                                    "UPDATE automation_tasks SET status='blocked',"
                                    "last_error=?,updated_at=? WHERE id=? AND status='queued'",
                                    ("[phase_deferral_expired] Colony Action phase "
                                     "deferral exceeded the maximum wait; task parked "
                                     "for operator review.",
                                     _now_utc.isoformat(), item["id"]))
                        expired_ids = {item["id"] for item in expired_phase}
                        ordered_candidates = [
                            item for item in ordered_candidates
                            if item["id"] not in expired_ids]
                        task = ordered_candidates[0] if ordered_candidates else None
                        for item in expired_phase:
                            record_execution_log(
                                instance_id, "Colony Action Phase Sync", "WARN",
                                format_queue_event(
                                    "phase_deferral_expired",
                                    routine=item["routine_key"],
                                    task=item["id"])
                                + " Phase deferral expired; task parked "
                                "instead of waiting indefinitely.")
                if plan_degradation_event:
                    record_execution_log(instance_id, "Commander Intent", "WARN",
                                         plan_degradation_event)
                for sweep_key in bedtime_events:
                    record_execution_log(instance_id, "Pre-Sleep Bedtime Sweep", "INFO",
                        f"Queued the final {sweep_key} check before the configured sleep window.")
                if not instance or instance["status"] != "online":
                    break
                manual_task=False
                if task:
                    try:
                        task_payload=json.loads(task.get("payload_json") or "{}")
                    except (ValueError,TypeError):
                        task_payload={}
                    manual_task=task_payload.get("source")=="matrix_run_now"
                if not instance["bot_enabled"] and not manual_task:
                    break
                if sleep_active:
                    stop_event.wait(5.0)
                    continue
                if (
                    task and rules.get("sync_colony_action_phase") is True
                    and any(phase_for_routine(item["routine_key"]) for item in ordered_candidates)
                ):
                    banner = None
                    capture_error = None
                    try:
                        if not _supports_direct_adb_instance(instance):
                            raise RuntimeError("A confirmed local ADB guest is required for Colony Action OCR.")
                        adb_path, adb_serial = _resolve_direct_adb_target(dict(instance))
                        phase_inspection = self.executor._capture_inspection(
                            instance_id, adb_path, adb_serial,
                        )
                        banner = parse_colony_action_banner(phase_inspection)
                    except Exception as exc:
                        capture_error = str(exc)[:180]

                    eligible = select_phase_eligible_tasks(ordered_candidates, banner)
                    if eligible:
                        task = eligible[0]
                        last_phase_notice_key = None
                    else:
                        gated = next(
                            (item for item in ordered_candidates if phase_for_routine(item["routine_key"])),
                            None,
                        )
                        expected = phase_for_routine(gated["routine_key"]) if gated else "known Colony Action"
                        active = banner.get("phase") if banner else None
                        if capture_error:
                            reason = f"screen/OCR unavailable ({capture_error})"
                        elif not banner:
                            reason = "top-right Colony Action banner was missing, ambiguous, or unreadable"
                        else:
                            reason = f"active phase is {active}, not {expected}"
                        notice_key = (expected, active, bool(capture_error), reason)
                        now_mono = time.monotonic()
                        if notice_key != last_phase_notice_key or now_mono - last_phase_notice_at >= 60:
                            record_execution_log(
                                instance_id, "Colony Action Phase Sync", "INFO",
                                f"Holding phase-dependent routine(s): waiting for {expected}. {reason}. "
                                "Tasks remain queued; non-phase routines may continue.",
                            )
                            last_phase_notice_key = notice_key
                            last_phase_notice_at = now_mono
                        task = None
                        wait_seconds = banner.get("poll_seconds", 8) if banner else 8
                        stop_event.wait(max(2, min(30, int(wait_seconds))))
                        continue
                if task and self._slot_quarantined(instance_id):
                    stop_event.wait(2.0)
                    continue
                if task:
                    try:
                        context = _claim_direct_task(task["id"], agent_id)
                    except Exception as claim_error:
                        # Poison-task isolation: a task whose claim keeps
                        # raising parks itself; it never takes the slot
                        # (or the fleet queue behind it) down with it.
                        if self._poison.record_failure(task["id"]):
                            with connect() as db:
                                db.execute(
                                    "UPDATE automation_tasks SET status='blocked',"
                                    "last_error=?,updated_at=? WHERE id=? AND status='queued'",
                                    ("[poison_task] Repeated claim failures; task "
                                     f"parked. Last error: {str(claim_error)[:400]}",
                                     datetime.now(timezone.utc).isoformat(),
                                     task["id"]))
                            self._poison.clear(task["id"])
                            record_execution_log(
                                instance_id, "Direct ADB Runtime", "ERROR",
                                format_queue_event(
                                    "poison_task", routine=task["routine_key"],
                                    task=task["id"])
                                + " Poison task parked after repeated claim "
                                f"failures: {str(claim_error)[:300]}")
                        else:
                            log.warning("Claim failed for task %s (%d/%d): %s",
                                        task["id"], self._poison.count(task["id"]),
                                        self._poison.limit, claim_error)
                            stop_event.wait(2.0)
                        continue
                    self._poison.clear(task["id"])
                    if not context:
                        stop_event.wait(0.4)
                        continue
                    try:
                        task_started = time.monotonic()
                        result = self._execute_task_with_deadline(
                            instance_id, task["id"], context, stop_event,
                            agent_id)
                        if isinstance(result, dict) and result.get("verified"):
                            try:
                                from .fleet_command import instance_screen_lock
                                opportunistic_adb, opportunistic_serial = _resolve_direct_adb_target(
                                    context["instance"]
                                )
                                with instance_screen_lock(instance_id):
                                    self.executor._run_opportunistic_actions(
                                        instance_id, opportunistic_adb, opportunistic_serial, stop_event,
                                    )
                            except Exception as opportunistic_error:
                                log.debug("Optional Vision 3.0 collect pass skipped for %s: %s",
                                          instance_id, opportunistic_error)
                        _finish_direct_task(task["id"], context, result, owner=agent_id)
                        self._clear_slot_errors(instance_id)
                        active_runtime += max(0.0, time.monotonic() - task_started)
                        fatigue = context.get("rules", {}).get("fatigue_micro_breaks", {})
                        if fatigue.get("enabled") and not stop_event.is_set():
                            if next_break_after is None:
                                next_break_after = self.executor._random.uniform(
                                    float(fatigue.get("min_active_minutes", 45)),
                                    float(fatigue.get("max_active_minutes", 75)),
                                ) * 60
                            if active_runtime >= next_break_after:
                                rest_minutes = self.executor._random.uniform(
                                    float(fatigue.get("min_rest_minutes", 3)),
                                    float(fatigue.get("max_rest_minutes", 8)),
                                )
                                record_execution_log(instance_id, "Workload Rest", "INFO",
                                    f"Routine work paused for a {rest_minutes:.1f}-minute scheduled rest break.")
                                stop_event.wait(rest_minutes * 60)
                                active_runtime = 0.0
                                next_break_after = None
                    except Exception as exc:
                        failure_class = classify_failure(str(exc))
                        _block_direct_task(task["id"], str(exc),
                                           apply_cooldown=not stop_event.is_set(),
                                           owner=agent_id, failure_class=failure_class)
                        record_execution_log(instance_id, CATALOG[context["task"]["routine_key"]][0],
                                             "WARN", f"Direct ADB routine blocked [{failure_class}]: {exc}")
                        # Transient failures retry with backoff; they must not
                        # trip the 3-strike slot pause on their own.
                        if failure_class != "transient":
                            self._record_slot_error(instance_id, exc, stop_event,
                                                    failure_class=failure_class)
                        if "Vision Intelligence 3.0 Tactical Radar" not in str(exc):
                            try:
                                from .fleet_command import recover_slot_after_navigation_failure
                                recover_slot_after_navigation_failure(instance_id, str(exc))
                            except Exception as recovery_error:
                                log.debug("Slot recovery failed for %s: %s", instance_id, recovery_error)
                        else:
                            log.info("Skipping navigation recovery for %s: incoming threat already paused outbound work.", instance_id)
                else:
                    wake = self._wake_events.setdefault(instance_id, threading.Event())
                    wake.wait(2.0)
                    wake.clear()
            except Exception as exc:
                # Per-tick isolation: one candidate/tick exception is
                # recorded and degraded; the scheduler loop itself
                # never dies on a single item.
                log.exception("Direct ADB runtime worker tick failed for %s", instance_id)
                failure_class = classify_failure(str(exc))
                paused = self._record_slot_error(
                    instance_id, exc, stop_event, failure_class=failure_class)
                if not paused and not stop_event.is_set():
                    stop_event.wait(10.0 if failure_class == "transient" else 3.0)
        record_execution_log(instance_id, "Direct ADB Runtime", "INFO", "Windows host-side runtime worker stopped.")


direct_runtime_manager = DirectRuntimeManager()


def start_direct_runtime(instance_id: str) -> dict:
    return direct_runtime_manager.start(instance_id)


def run_direct_routine_once(instance_id: str, task_id: str) -> dict:
    return direct_runtime_manager.run_once(instance_id, task_id)


def stop_direct_runtime(instance_id: str, timeout: float = 25.0) -> bool:
    return direct_runtime_manager.stop(instance_id, timeout=timeout)

