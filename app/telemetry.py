"""Structured routine telemetry: runs, step events, and success stats.

This is the measurement layer for the ceiling criteria and the measured
Dev Verified badge.  It dual-writes alongside the free-text
``execution_logs`` ring (which the live UI keeps using); structured rows
are retained far longer so per-routine success rates, durations, failure
codes, and popup survival can be computed from evidence.

Telemetry must never break a routine: the ``safe_*`` wrappers swallow and
log write failures.  The plain functions raise, so tests and aggregation
callers see real errors.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from .database import connect
from .dev_verified import (
    DEV_VERIFIED_MIN_RUNS_7D,
    DEV_VERIFIED_MIN_SUCCESS_RATE,
    safe_sync_badges,
)

log = logging.getLogger("monkey_bot.telemetry")

# Retention: structured evidence outlives the 2,000-row execution-log ring
# by design.  Finished runs older than this are pruned (events cascade);
# a row cap bounds growth on very active fleets.  Running runs are never
# pruned -- a hung run is evidence, not garbage.
ROUTINE_RUN_RETENTION_DAYS = 90
ROUTINE_RUN_MAX_ROWS = 100_000

# Measured Dev Verified thresholds live in app/dev_verified.py and are
# re-exported here for existing callers/tests.

OUTCOMES = (
    "running", "success", "transient_failure", "safety_block",
    "permanent_failure", "stopped", "timeout",
)
COMPLETED_OUTCOMES = tuple(o for o in OUTCOMES if o != "running")

_TELEMETRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS routine_runs (
 run_id TEXT PRIMARY KEY,
 task_id TEXT,
 routine_key TEXT NOT NULL,
 instance_id TEXT,
 nest_id TEXT,
 account_id TEXT,
 character_id TEXT,
 character_name TEXT,
 source TEXT,
 attempt INTEGER NOT NULL DEFAULT 1 CHECK(attempt >= 0),
 started_at TEXT NOT NULL,
 finished_at TEXT,
 duration_ms INTEGER CHECK(duration_ms IS NULL OR duration_ms >= 0),
 outcome TEXT NOT NULL DEFAULT 'running'
 CHECK(outcome IN ('running','success','transient_failure','safety_block',
                    'permanent_failure','stopped','timeout')),
 failure_class TEXT CHECK(failure_class IS NULL OR failure_class IN ('transient','safety','permanent')),
 failure_code TEXT,
 failure_message TEXT,
 popup_count INTEGER NOT NULL DEFAULT 0 CHECK(popup_count >= 0),
 dismissal_count INTEGER NOT NULL DEFAULT 0 CHECK(dismissal_count >= 0),
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS routine_runs_routine_started
 ON routine_runs(routine_key,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_instance_started
 ON routine_runs(instance_id,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_task_started
 ON routine_runs(task_id,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_finished
 ON routine_runs(finished_at);
CREATE TABLE IF NOT EXISTS routine_run_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 run_id TEXT NOT NULL REFERENCES routine_runs(run_id) ON DELETE CASCADE,
 seq INTEGER NOT NULL CHECK(seq >= 1),
 ts TEXT NOT NULL,
 event_type TEXT NOT NULL,
 step_name TEXT,
 scene_before TEXT,
 scene_after TEXT,
 duration_ms INTEGER CHECK(duration_ms IS NULL OR duration_ms >= 0),
 detail_json TEXT NOT NULL DEFAULT '{}',
 UNIQUE(run_id,seq)
);
CREATE INDEX IF NOT EXISTS routine_run_events_run_seq
 ON routine_run_events(run_id,seq);
CREATE INDEX IF NOT EXISTS routine_run_events_type_ts
 ON routine_run_events(event_type,ts DESC);
"""

_SECRET_KEY = re.compile(
    r"(?i)(password|passwd|secret|token|authorization|api[_-]?key|license[_-]?key|bearer)"
)
_BEARER_VALUE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*")


def ensure_telemetry_schema(connection) -> None:
    """Create telemetry tables on an existing connection (idempotent).

    ``initialize_database`` creates them via the main schema; this covers
    databases opened before that migration ran.
    """
    connection.executescript(_TELEMETRY_SCHEMA)


def _now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def sanitize_detail(value: Any, *, _depth: int = 0) -> Any:
    """JSON-safe, bounded, secret-redacted detail payload."""
    if _depth > 4:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _BEARER_VALUE.sub(r"\1[REDACTED]", value.replace("\x00", ""))[:1000]
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in list(value.items())[:50]:
            key_text = str(key)[:80]
            if _SECRET_KEY.search(key_text):
                clean[key_text] = "[REDACTED]"
            elif isinstance(item, (bytes, bytearray)):
                clean[key_text] = f"[binary {len(item)} bytes]"
            else:
                clean[key_text] = sanitize_detail(item, _depth=_depth + 1)
        return clean
    if isinstance(value, (list, tuple, set)):
        return [sanitize_detail(item, _depth=_depth + 1) for item in list(value)[:50]]
    return sanitize_detail(str(value), _depth=_depth + 1)


# ---------------------------------------------------------------------------
# Failure-code taxonomy
# ---------------------------------------------------------------------------

# Ordered: most specific first.  Codes are stable strings -- dashboards and
# the badge logic key off them, so rename with care.
_FAILURE_CODE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Queue-health degradation codes (Tranche A #3).
    ("commander_plan_unavailable", (r"commander intent (?:plan|preflight) unavailable",
                                    r"commander_plan_unavailable")),
    ("phase_deferral_expired", (r"phase deferral expired",
                                r"phase_deferral_expired")),
    ("character_switch_failed", (r"character switch (?:did not verify|failed)",
                                 r"character_switch_failed")),
    ("poison_task", (r"poison task", r"poison_task")),
    ("slot_paused", (r"slot paused", r"slot_paused")),
    ("slot_resumed", (r"slot auto-resumed", r"slot_resumed")),
    ("scheduler_item_isolated", (r"scheduler item (?:failed and was )?isolated",
                                 r"scheduler_item_isolated")),
    # Daily Quest overlay/destination codes (Beard of Oz run 2026-12-25:
    # monetization overlay / left drawer, no destination, no action, yet
    # a clean pass).  Bracketed codes win over generic safety/ocr codes.
    # Routine isolation codes: HUD not proven/recovered around a routine
    # (alliance member-login cascade, 2026-12-25).  Transient: retrying
    # after backoff re-runs isolation first, zero unsafe taps were made.
    ("routine_isolation", (r"routine_isolation_[a-z_]+",)),
    ("capture_truncated", (r"capture_truncated",)),
    ("zero_action_not_proven", (r"zero_action_not_proven",)),
    ("daily_quest_stranded_quest_screen",
     (r"daily_quest_stranded_quest_screen",)),
    ("daily_quest_hud_unverified", (r"daily_quest_hud_unverified",)),
    ("daily_quest_overlay_blocked", (r"daily_quest_overlay_blocked",)),
    ("daily_quest_destination_unverified",
     (r"daily_quest_destination_unverified",)),
    ("daily_quest_go_destination_unverified",
     (r"daily_quest_go_destination_unverified",)),
    ("daily_quest_entry_not_found", (r"daily_quest_entry_not_found",)),
    ("daily_quest_outcome_unverified",
     (r"daily_quest_outcome_unverified",)),
    # Shield codes: bracketed named failures win over generic
    # ocr_miss/safety_monetization (shielding is never gated).
    ("shield_use_unverified", (r"shield_use_unverified",)),
    ("shield_outcome_unverified", (r"shield_outcome_unverified",)),
    ("shield_hud_unverified", (r"shield_hud_unverified",)),
    ("shield_timer_unreadable", (r"shield_timer_unreadable",)),
    ("shield_entry_not_found", (r"shield_entry_not_found",)),
    ("shield_return_to_hud_unverified",
     (r"shield_return_to_hud_unverified",)),
    # Switch Characters routine codes: identity proof or named failure,
    # never a same-character no-op success.
    ("switch_characters_no_different_character",
     (r"switch_characters_no_different_character",)),
    ("switch_characters_target_already_active",
     (r"switch_characters_target_already_active",)),
    ("switch_characters_identity_unproven",
     (r"switch_characters_identity_unproven",)),
    ("switch_characters_target_incomplete",
     (r"switch_characters_target_incomplete",)),
    ("popup_blocked", (r"popup interrupter parked", r"popup.*parked",
                       r"no exact safe dismissal control")),
    # Alliance Tech donation codes (Daily Quest Go landed on the Alliance
    # hub and counted "visited" without donating, 2026-12-24 13:14).
    # Bracketed codes in the error win over generic ocr_miss/safety.
    ("alliance_tech_destination_unverified",
     (r"alliance_tech_destination_unverified",)),
    ("alliance_tech_entry_not_found", (r"alliance_tech_entry_not_found",)),
    ("alliance_tech_donate_not_found", (r"alliance_tech_donate_not_found",)),
    ("alliance_tech_donation_unverified",
     (r"alliance_tech_donation_unverified",)),
    ("alliance_tech_diamond_blocked", (r"alliance_tech_diamond_blocked",)),
    ("alliance_tech_insufficient_resources",
     (r"alliance_tech_insufficient_resources",)),
    # Daily Login / Gift Center navigation codes (were "unknown").
    ("gift_center_not_reached", (r"gift_center_not_reached",
                                 r"did not reach.*gift center")),
    ("ladybug_not_found", (r"ladybug_not_found",
                           r"ladybug was not.*verified")),
    ("login_gift_not_found", (r"login_gift_banner_not_found",
                              r"login_gift_not_opened",
                              r"login gift banner was not",
                              r"did not open.*login gift")),
    ("gift_center_return_failed", (r"gift_center_return_failed",
                                   r"did not return to.*gift center")),
    ("daily_login_blocked", (r"daily login rewards (?:blocked|paused|refused|could not)",)),
    # Diagnostic 2027-01-02: these reached the verdict as "unknown".
    ("routine_timeout_no_heartbeat",
     (r"routine_timeout_no_heartbeat",)),
    ("character_switch_dialog_unproven",
     (r"character_switch_dialog_unproven",)),
    ("character_switch_hud_unproven",
     (r"character_switch_hud_unproven",)),
    ("character_identity_unproven", (r"character_identity_unproven",)),
    ("character_target_not_found", (r"character_target_not_found",)),
    ("character_roster_not_recognized",
     (r"character_roster_not_recognized",)),
    ("scan_characters_identity_incomplete",
     (r"scan_characters_identity_incomplete",)),
    ("scan_characters_identity_ambiguous",
     (r"scan_characters_identity_ambiguous",)),
    ("scan_characters_active_identity_unproven",
     (r"scan_characters_active_identity_unproven",)),
    ("routine_deadline", (r"routine deadline exceeded",)),
    ("routine_cancelled", (r"routine cancelled",)),
    ("wait_timeout", (r"wait-for-condition timed out",)),
    ("stopped", (r"stopped by operator", r"execution stopped",
                 r"wait.*stopped")),
    ("lease_expired", (r"lease expired", r"lease heartbeat lost",
                       r"lost ownership of task")),
    ("unknown_routine", (r"unknown routine",)),
    ("routine_disabled", (r"routine is disabled", r"not enabled for this nest",
                          r"profile is missing")),
    ("unsupported_routine", (r"unsupported routine", r"no safe direct action plan",
                             r"human confirmation or unsupported")),
    ("entitlement_blocked", (r"entitlement", r"membership.*required",
                             r"license.*required", r"tier.*required")),
    ("guardian_block", (r"resource guardian blocked",
                        r"resource guardian withheld")),
    ("safety_monetization", (
        r"monetization", r"diamond.*(spend|purchase|prompt)",
        r"(spend|purchase).*(prompt|surface|hazard|blocked|detected)",
        r"paid[- ](control|marker|price)", r"svip privilege",
        r"never (actionable|taps inside)", r"top-up safety",
        r"hard-locked to zero diamond", r"premium spend",
    )),
    ("threat_detected", (r"incoming attack", r"emergency override",
                         r"shield timer is below")),
    ("gather_tile_not_clear_skip", (r"gather_tile_not_clear_skip",)),
    ("march_target_not_clear_skip", (r"march_target_not_clear_skip",)),
    ("reserve_floor", (r"reserve floor", r"march queue.*full",
                       r"no unlocked march slot", r"no gathering march")),
    ("adb_timeout", (r"adb.*(timed out|timeout)", r"command timed out")),
    ("adb_error", (r"adb (tap|command|shell).*failed", r"device offline",
                   r"no devices/emulators", r"android debug bridge was not found",
                   r"confirmed.*adb.*required", r"no validated localhost adb")),
    ("network_guard", (r"network guard",)),
    ("ocr_miss", (
        r"button not found", r"could not verify step", r"not visible",
        r"ocr.*(miss|not|could not|unreadable|confidence)",
        r"could not ocr-confirm", r"region was not", r"label.*not found",
        r"no exact high-confidence", r"below.*confidence threshold",
        r"target.*not.*verified", r"expected.*not verified",
    )),
    ("unverified_transition", (
        r"unexpected destination scene", r"unexpected scene",
        r"no verified state transition", r"transition.*not verified",
        r"remained unchanged", r"return to .*hud was not verified",
        r"interrupted screen", r"screen.*mismatch",
    )),
    ("safety_block", (r"hard block", r"is prohibited", r"claim withheld",
                      r"never actionable")),
)


def failure_code_for(error: Any, failure_class: str | None = None) -> str:
    """Map an error message to a stable failure code (pure function)."""
    text = str(error or "").casefold()
    # Reassurances like "no premium spend was attempted" are not blocks.
    text = re.sub(r"\bno\b[^.;]*(spend|purchase|tap)[^.;]*", "", text)
    for code, patterns in _FAILURE_CODE_PATTERNS:
        if any(re.search(pattern, text) for pattern in patterns):
            return code
    if failure_class == "safety":
        return "safety_block"
    if failure_class == "permanent":
        return "permanent_failure"
    # Never "unknown": an unmapped failure still gets a deterministic
    # named code the verdict and auto label can be fixed from.
    return "unclassified_routine_failure"


def outcome_for_failure(error: Any, failure_class: str | None) -> str:
    """Run outcome for a failed execution, given its failure class."""
    code = failure_code_for(error, failure_class)
    if code == "stopped":
        return "stopped"
    if code in ("wait_timeout", "routine_deadline",
                "routine_timeout_no_heartbeat"):
        return "timeout"
    if failure_class == "safety":
        return "safety_block"
    if failure_class == "permanent":
        return "permanent_failure"
    return "transient_failure"


# ---------------------------------------------------------------------------
# Run / event writes
# ---------------------------------------------------------------------------

def start_routine_run(
    *, routine_key: str, task_id: str | None = None,
    instance_id: str | None = None, nest_id: str | None = None,
    account_id: str | None = None, character_id: str | None = None,
    character_name: str | None = None, source: str | None = None,
    attempt: int = 1, metadata: dict | None = None,
    run_id: str | None = None, now: datetime | None = None,
) -> str:
    """Insert a ``running`` run row and return its run_id."""
    run_id = run_id or str(uuid4())
    started = _now(now)
    with connect() as db:
        ensure_telemetry_schema(db)
        db.execute(
            """INSERT INTO routine_runs
               (run_id,task_id,routine_key,instance_id,nest_id,account_id,
                character_id,character_name,source,attempt,started_at,
                outcome,metadata_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,'running',?)""",
            (run_id, task_id, str(routine_key), instance_id, nest_id,
             account_id, character_id,
             str(character_name)[:120] if character_name else None,
             str(source)[:80] if source else None,
             max(0, int(attempt or 0)), started.isoformat(),
             json.dumps(sanitize_detail(metadata or {}))),
        )
    return run_id


def record_run_event(
    run_id: str, event_type: str, *, step_name: str | None = None,
    scene_before: str | None = None, scene_after: str | None = None,
    duration_ms: int | None = None, detail: dict | None = None,
    now: datetime | None = None,
) -> int:
    """Append one sequenced event to a run; returns its seq."""
    ts = _now(now).isoformat()
    with connect() as db:
        ensure_telemetry_schema(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT COALESCE(MAX(seq),0)+1 AS next_seq FROM routine_run_events WHERE run_id=?",
            (run_id,),
        ).fetchone()
        seq = int(row["next_seq"])
        db.execute(
            """INSERT INTO routine_run_events
               (run_id,seq,ts,event_type,step_name,scene_before,scene_after,
                duration_ms,detail_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (run_id, seq, ts, str(event_type)[:60],
             str(step_name)[:160] if step_name else None,
             str(scene_before)[:120] if scene_before else None,
             str(scene_after)[:120] if scene_after else None,
             max(0, int(duration_ms)) if duration_ms is not None else None,
             json.dumps(sanitize_detail(detail or {}))),
        )
    return seq


def finish_routine_run(
    run_id: str, outcome: str, *, failure_class: str | None = None,
    failure_code: str | None = None, error: Any = None,
    popup_count: int | None = None, dismissal_count: int | None = None,
    duration_ms: int | None = None, metadata: dict | None = None,
    now: datetime | None = None,
) -> bool:
    """Close a run row.  False when the run is unknown/already finished."""
    if outcome not in COMPLETED_OUTCOMES:
        raise ValueError(f"invalid run outcome: {outcome!r}")
    finished = _now(now)
    with connect() as db:
        ensure_telemetry_schema(db)
        row = db.execute(
            "SELECT started_at,outcome,metadata_json FROM routine_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if row is None or row["outcome"] != "running":
            return False
        if duration_ms is None:
            started = _parse_ts(row["started_at"])
            duration_ms = (
                max(0, int((finished - started).total_seconds() * 1000))
                if started else None
            )
        if outcome != "success" and failure_code is None and error is not None:
            failure_code = failure_code_for(error, failure_class)
        merged_metadata: dict[str, Any] = {}
        try:
            merged_metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            merged_metadata = {}
        if metadata:
            merged_metadata.update(sanitize_detail(metadata))
        cursor = db.execute(
            """UPDATE routine_runs SET finished_at=?,duration_ms=?,outcome=?,
                   failure_class=?,failure_code=?,failure_message=?,
                   popup_count=COALESCE(?,popup_count),
                   dismissal_count=COALESCE(?,dismissal_count),
                   metadata_json=?
               WHERE run_id=? AND outcome='running'""",
            (finished.isoformat(), duration_ms, outcome, failure_class,
             failure_code,
             sanitize_detail(str(error)) if error is not None else None,
             max(0, int(popup_count)) if popup_count is not None else None,
             max(0, int(dismissal_count)) if dismissal_count is not None else None,
             json.dumps(merged_metadata), run_id),
        )
        return cursor.rowcount > 0


def latest_run_for_task(task_id: str, *, only_running: bool = False) -> dict | None:
    with connect() as db:
        ensure_telemetry_schema(db)
        clause = " AND outcome='running'" if only_running else ""
        row = db.execute(
            "SELECT * FROM routine_runs WHERE task_id=?" + clause
            + " ORDER BY started_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    return dict(row) if row else None


def prune_routine_telemetry(
    *, now: datetime | None = None,
    retention_days: int = ROUTINE_RUN_RETENTION_DAYS,
    max_rows: int = ROUTINE_RUN_MAX_ROWS,
) -> dict:
    """Prune finished runs past retention / row cap; events cascade."""
    cutoff = (_now(now) - timedelta(days=max(0, int(retention_days)))).isoformat()
    with connect() as db:
        ensure_telemetry_schema(db)
        expired = db.execute(
            "DELETE FROM routine_runs WHERE outcome!='running' AND finished_at IS NOT NULL AND finished_at<?",
            (cutoff,),
        ).rowcount
        excess = 0
        total = int(db.execute("SELECT COUNT(*) FROM routine_runs").fetchone()[0])
        if total > max_rows:
            # Oldest finished first; running runs are never pruned.
            excess = db.execute(
                """DELETE FROM routine_runs WHERE run_id IN (
                       SELECT run_id FROM routine_runs
                       WHERE outcome!='running'
                       ORDER BY started_at ASC LIMIT ?)""",
                (total - int(max_rows),),
            ).rowcount
        remaining = int(db.execute("SELECT COUNT(*) FROM routine_runs").fetchone()[0])
    return {"expired_deleted": int(expired or 0),
            "excess_deleted": int(excess or 0), "remaining": remaining}


# Best-effort wrappers: telemetry failures never break routines.

def safe_start_routine_run(**kwargs) -> str | None:
    try:
        return start_routine_run(**kwargs)
    except Exception:
        log.exception("Telemetry run start failed for %s", kwargs.get("routine_key"))
        return None


def safe_record_run_event(run_id: str | None, event_type: str, **kwargs) -> int | None:
    if not run_id:
        return None
    try:
        return record_run_event(run_id, event_type, **kwargs)
    except Exception:
        log.exception("Telemetry event write failed run=%s type=%s", run_id, event_type)
        return None


def safe_finish_routine_run(run_id: str | None, outcome: str, **kwargs) -> bool:
    if not run_id:
        return False
    try:
        return finish_routine_run(run_id, outcome, **kwargs)
    except Exception:
        log.exception("Telemetry run finish failed run=%s", run_id)
        return False


def safe_prune_routine_telemetry(**kwargs) -> dict | None:
    try:
        return prune_routine_telemetry(**kwargs)
    except Exception:
        log.exception("Telemetry retention prune failed")
        return None


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return int(ordered[min(rank, len(ordered)) - 1])


def _window_stats(rows: list[dict], cutoff: datetime | None) -> dict:
    selected = [
        row for row in rows
        if cutoff is None or (_parse_ts(row["started_at"]) or _now()) >= cutoff
    ]
    runs = len(selected)
    successes = sum(1 for row in selected if row["outcome"] == "success")
    durations = [int(row["duration_ms"]) for row in selected
                 if row.get("duration_ms") is not None]
    return {
        "runs": runs,
        "successes": successes,
        "failures": runs - successes,
        "success_rate": (successes / runs) if runs else None,
        "median_duration_ms": _percentile(durations, 0.50),
        "p95_duration_ms": _percentile(durations, 0.95),
    }


def routine_stats(
    *, routine_key: str | None = None, instance_id: str | None = None,
    account_id: str | None = None, character_id: str | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Per-routine success/duration/failure/popup stats + badge eligibility."""
    current = _now(now)
    clauses = ["outcome!='running'"]
    values: list[Any] = []
    for column, value in (("routine_key", routine_key),
                          ("instance_id", instance_id),
                          ("account_id", account_id),
                          ("character_id", character_id)):
        if value:
            clauses.append(f"{column}=?")
            values.append(value)
    with connect() as db:
        ensure_telemetry_schema(db)
        rows = [dict(row) for row in db.execute(
            "SELECT * FROM routine_runs WHERE " + " AND ".join(clauses)
            + " ORDER BY started_at DESC",
            values,
        ).fetchall()]

    by_routine: dict[str, list[dict]] = {}
    for row in rows:
        by_routine.setdefault(str(row["routine_key"]), []).append(row)

    stats: list[dict] = []
    for key in sorted(by_routine):
        routine_rows = by_routine[key]
        windows = {
            "7d": _window_stats(routine_rows, current - timedelta(days=7)),
            "30d": _window_stats(routine_rows, current - timedelta(days=30)),
            "all": _window_stats(routine_rows, None),
        }
        rows_30d = [
            row for row in routine_rows
            if (_parse_ts(row["started_at"]) or current) >= current - timedelta(days=30)
        ]
        failure_codes = Counter(
            str(row["failure_code"] or "unknown")
            for row in rows_30d if row["outcome"] != "success"
        )
        popup_runs = [row for row in rows_30d if int(row.get("popup_count") or 0) > 0]
        popup_total = sum(int(row.get("popup_count") or 0) for row in rows_30d)
        dismissal_total = sum(int(row.get("dismissal_count") or 0) for row in rows_30d)
        popup_survived = sum(1 for row in popup_runs if row["outcome"] == "success")
        latest = routine_rows[0] if routine_rows else None
        week = windows["7d"]
        eligible = bool(
            week["runs"] >= DEV_VERIFIED_MIN_RUNS_7D
            and week["success_rate"] is not None
            and week["success_rate"] >= DEV_VERIFIED_MIN_SUCCESS_RATE
        )
        if eligible:
            eligibility_reason = "meets measured Dev Verified thresholds"
        elif week["runs"] < DEV_VERIFIED_MIN_RUNS_7D:
            eligibility_reason = (
                f"needs {DEV_VERIFIED_MIN_RUNS_7D - week['runs']} more runs in 7d "
                f"({week['runs']}/{DEV_VERIFIED_MIN_RUNS_7D})"
            )
        else:
            eligibility_reason = (
                f"7d success rate {week['success_rate']:.1%} below "
                f"{DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} threshold"
            )
        stats.append({
            "routine_key": key,
            "windows": windows,
            "runs_7d": week["runs"],
            "success_rate_7d": week["success_rate"],
            "median_duration_ms": windows["30d"]["median_duration_ms"],
            "p95_duration_ms": windows["30d"]["p95_duration_ms"],
            "failure_code_breakdown_30d": dict(failure_codes.most_common()),
            "popup_count_30d": popup_total,
            "dismissal_count_30d": dismissal_total,
            "popup_dismissal_rate_30d": (
                dismissal_total / popup_total if popup_total else None
            ),
            "popup_survival_rate_30d": (
                popup_survived / len(popup_runs) if popup_runs else None
            ),
            "last_outcome": latest["outcome"] if latest else None,
            "last_run_at": latest["started_at"] if latest else None,
            "last_failure_code": latest.get("failure_code") if latest else None,
            "dev_verified_eligible": eligible,
            "dev_verified_reason": eligibility_reason,
            "dev_verified_thresholds": {
                "min_success_rate_7d": DEV_VERIFIED_MIN_SUCCESS_RATE,
                "min_runs_7d": DEV_VERIFIED_MIN_RUNS_7D,
            },
        })
    badges = safe_sync_badges(
        {entry["routine_key"]: entry for entry in stats},
        [entry["routine_key"] for entry in stats],
        now=current,
    )
    for entry in stats:
        entry["dev_verified"] = badges[entry["routine_key"]]
    return stats


def recent_routine_runs(
    *, limit: int = 50, routine_key: str | None = None,
    instance_id: str | None = None, include_events: bool = False,
) -> list[dict]:
    """Newest runs first, optionally with their step events attached."""
    bounded = max(1, min(int(limit), 500))
    clauses: list[str] = []
    values: list[Any] = []
    if routine_key:
        clauses.append("routine_key=?")
        values.append(routine_key)
    if instance_id:
        clauses.append("instance_id=?")
        values.append(instance_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        ensure_telemetry_schema(db)
        runs = [dict(row) for row in db.execute(
            "SELECT * FROM routine_runs" + where
            + " ORDER BY started_at DESC LIMIT ?",
            (*values, bounded),
        ).fetchall()]
        if include_events and runs:
            placeholders = ",".join("?" for _ in runs)
            events = [dict(row) for row in db.execute(
                f"SELECT * FROM routine_run_events WHERE run_id IN ({placeholders})"
                " ORDER BY run_id,seq",
                [run["run_id"] for run in runs],
            ).fetchall()]
            by_run: dict[str, list[dict]] = {}
            for event in events:
                try:
                    event["detail"] = json.loads(event.pop("detail_json") or "{}")
                except (TypeError, ValueError):
                    event["detail"] = {}
                by_run.setdefault(str(event["run_id"]), []).append(event)
            for run in runs:
                run["events"] = by_run.get(str(run["run_id"]), [])
    for run in runs:
        try:
            run["metadata"] = json.loads(run.pop("metadata_json") or "{}")
        except (TypeError, ValueError):
            run["metadata"] = {}
    return runs
