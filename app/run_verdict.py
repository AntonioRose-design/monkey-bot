"""Terminal verdicts, heartbeat watchdog state, streaks (Beard).

Every routine run ends exactly once with an intelligent, detailed verdict:
pass/fail + named label + duration + diamonds before/after + screenshot
reference + streak. Verdicts are written to the execution log (streaming
UI), a JSON file under logs/verdicts/, and an outbox file for scoreboard
delivery. Delivery is honest: no configured endpoint means
``not_configured``, never a fake "sent".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HEARTBEAT_STALL_SECONDS = 45.0
PROVEN_STREAK = 3
ZERO_ACTION_LABEL = "zero_action_not_proven"
CAPTURE_TRUNCATED_LABEL = "capture_truncated"

# Result fields that prove the bot actually did work.  A routine may
# legitimately finish with zero *taps* (Scan Characters reads a roster,
# Daily Quest claims gold), but a proven success needs some positive
# action/outcome evidence -- never a bare outcome="success".
_ACTION_COUNT_FIELDS = (
    "action_count", "tap_count", "completed_actions", "completed_steps",
    "gold_claims", "characters_scanned", "help_count", "donations",
    "alliance_tech_donations", "shop_items_claimed",
    "milestones_claimed_count", "claims", "visited_count",
)
_ACTION_LIST_FIELDS = (
    "taps", "completed_actions", "outcome_evidence",
    "visited_tasks", "go_destinations", "characters", "roster",
    "milestones_claimed",
)
_SKIP_MARKERS = (
    "skipped", "verified_skip", "verified-skip", "zero_action",
    "already_done_no_claimable", "no_inventory", "inventory_only",
    "manual_activation_required", "not_enabled", "disabled",
)


def action_evidence_count(result: dict | None) -> int | None:
    """Positive action/outcome evidence in a routine result.

    Returns the strongest explicit count found, 0 when the result
    explicitly reports zero/skipped work, or None when it carries no
    action evidence at all (which is also not proof).
    """
    if not isinstance(result, dict) or not result:
        return None
    # A skipped run is not proof even if it tapped around first.
    if result.get("skipped") or str(
            result.get("status") or "").casefold() in {
                "skipped", "verified_skip", "zero_action"}:
        return 0
    counts: list[int] = []
    for field in _ACTION_COUNT_FIELDS:
        value = result.get(field)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            counts.append(int(value))
    for field in _ACTION_LIST_FIELDS:
        value = result.get(field)
        if isinstance(value, (list, tuple, set)):
            # A list of skipped/no-op entries is not action evidence.
            counts.append(sum(
                1 for item in value
                if not (isinstance(item, dict) and str(
                    item.get("status") or "").casefold() in {
                        "skipped", "no_op", "unverified"})
                and str(item).casefold() not in {
                    "skipped", "no_op", "unverified"}))
    if counts:
        return max(counts)
    marker_text = " ".join(
        str(result.get(field) or "")
        for field in ("skipped", "reason", "status", "label", "outcome")
    ).casefold()
    if result.get("skipped") or result.get("already_done") or any(
            marker in marker_text for marker in _SKIP_MARKERS):
        return 0
    return None


def is_zero_action_result(result: dict | None) -> bool:
    """True when a result cannot prove work: zero or missing evidence."""
    count = action_evidence_count(result)
    return count is None or count <= 0

_lock = threading.Lock()
_heartbeats: dict[str, dict] = {}


def beat(run_key: str, step: str, detail: str = "") -> None:
    with _lock:
        _heartbeats[str(run_key)] = {
            "step": str(step)[:120], "detail": str(detail)[:240],
            "at": time.monotonic(),
            "wall": datetime.now(timezone.utc).isoformat(),
        }


def heartbeat(run_key: str) -> dict | None:
    with _lock:
        entry = dict(_heartbeats.get(str(run_key)) or {})
    if not entry:
        return None
    entry["age_seconds"] = max(0.0, time.monotonic() - entry.pop("at"))
    entry["stalled"] = entry["age_seconds"] > HEARTBEAT_STALL_SECONDS
    return entry


def clear_heartbeat(run_key: str) -> None:
    with _lock:
        _heartbeats.pop(str(run_key), None)


def parse_diamonds(text: object) -> int | None:
    """'61.4K' -> 61400, '1,234' -> 1234, unreadable -> None (never fake 0)."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text)
    match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([KMB])?", str(text), re.I)
    if not match:
        return None
    value = float(match.group(1).replace(",", ""))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(
        (match.group(2) or "").upper(), 1)
    return int(round(value * mult))


def streak_for(routine_key: str) -> int:
    """Universal clean streak: consecutive success verdicts, any fail resets."""
    try:
        from .database import connect
        from .telemetry import ensure_telemetry_schema
        with connect() as db:
            ensure_telemetry_schema(db)
            rows = db.execute(
                "SELECT outcome, metadata_json FROM routine_runs "
                "WHERE routine_key=? AND outcome!='running' "
                "ORDER BY finished_at DESC, started_at DESC LIMIT 50",
                (str(routine_key),)).fetchall()
    except Exception:
        return 0
    streak = 0
    for row in rows:
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except Exception:
            meta = {}
        verdict = meta.get("verdict") if isinstance(meta, dict) else None
        if (row["outcome"] == "success" and isinstance(verdict, dict)
                and verdict.get("verdict") == "pass"
                and verdict.get("label") != ZERO_ACTION_LABEL):
            streak += 1
        else:
            # Any fail / zero-action / pre-verdict history resets: a
            # streak is consecutive *proven* passes only.
            break
    return streak


def build_verdict(*, run_id, routine_key, instance_id, outcome,
                  label, duration_ms, result=None, diamonds_before=None,
                  diamonds_after=None, screenshot_path=None,
                  last_step=None) -> dict:
    result = result if isinstance(result, dict) else {}
    if diamonds_before is None:
        diamonds_before = parse_diamonds(result.get("diamonds_before"))
    if diamonds_after is None:
        diamonds_after = parse_diamonds(
            result.get("diamonds_after", result.get("diamonds")))
    delta = (diamonds_after - diamonds_before
             if diamonds_before is not None and diamonds_after is not None else None)
    verdict = "pass" if outcome == "success" else "fail"
    action_count = action_evidence_count(result)
    if verdict == "pass" and (
            label == CAPTURE_TRUNCATED_LABEL
            or result.get("capture_truncated")):
        # A truncated capture is never a clean run, however much
        # partial evidence it carried.
        verdict, label = "fail", CAPTURE_TRUNCATED_LABEL
    if verdict == "pass" and (action_count is None or action_count <= 0):
        # Proof integrity: skipped / verified-skip / zero-action (or a
        # result with no action evidence at all) is an honest
        # not-proven outcome, never a clean run toward the streak.
        verdict, label = "fail", ZERO_ACTION_LABEL
    if verdict == "pass" and delta is not None and delta < 0:
        verdict, label = "fail", "diamond_delta_negative"
    streak = streak_for(routine_key)
    streak_after = streak + 1 if verdict == "pass" else 0
    shot = str(screenshot_path or result.get("screenshot") or "") or None
    return {
        "run_id": str(run_id or ""), "routine_key": str(routine_key),
        "instance_id": str(instance_id or ""), "verdict": verdict,
        "label": str(label or ("ok" if verdict == "pass" else "routine_failed")),
        "duration_ms": int(duration_ms or 0),
        "duration_s": round((duration_ms or 0) / 1000, 1),
        "diamonds_before": diamonds_before, "diamonds_after": diamonds_after,
        "diamonds_delta": delta, "screenshot": shot,
        "last_step": last_step, "streak_after": streak_after,
        "action_count": action_count,
        "proof_credit": verdict == "pass",
        "proven": streak_after >= PROVEN_STREAK,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "delivery": {"state": "not_configured" if not os.environ.get(
            "MONKEYBOT_VERDICT_ENDPOINT") else "pending"},
    }


def verdict_line(v: dict) -> str:
    diamonds = ("diamonds ?" if v["diamonds_before"] is None else
                f"diamonds {v['diamonds_before']}->{v['diamonds_after']} "
                f"(delta {v['diamonds_delta']})")
    return (f"VERDICT {v['verdict'].upper()} [{v['label']}] "
            f"{v['routine_key']} {v['duration_s']}s {diamonds} "
            f"streak {v['streak_after']}/{PROVEN_STREAK}"
            f"{' PROVEN' if v['proven'] else ''} "
            f"screenshot={v['screenshot'] or 'none'} "
            f"delivery={v['delivery']['state']}")


def emit_verdict(v: dict, *, root: Path | None = None) -> dict:
    """Log line + verdict JSON + outbox. Best-effort, never raises."""
    try:
        from .execution_logs import record_execution_log
        record_execution_log(
            v["instance_id"] or None, "Run Verdict",
            "SUCCESS" if v["verdict"] == "pass" else "ERROR",
            verdict_line(v))
    except Exception:
        pass
    try:
        base = (root or Path(__file__).resolve().parents[1]) / "logs" / "verdicts"
        base.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", v["run_id"] or "run")
        payload = json.dumps(v, indent=2)
        v["sha256"] = hashlib.sha256(payload.encode()).hexdigest()
        (base / f"{name}.json").write_text(payload, encoding="utf-8")
        with (base / "outbox.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(v) + "\n")
    except Exception:
        pass
    return v
