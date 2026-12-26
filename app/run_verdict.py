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
_NON_PROOF_LABELS = {ZERO_ACTION_LABEL, CAPTURE_TRUNCATED_LABEL}
# Result fields that prove real work happened even when tap_count is 0
# (read-only routines like Scan Characters navigate/read internally).
_ACTION_EVIDENCE_KEYS = (
    "tap_count", "action_count", "actions_taken", "claims", "gold_claims",
    "characters_scanned", "donations", "help_count", "completed_count",
    "collected_count", "claimed_count",
)
_ACTION_LIST_KEYS = ("taps", "actions", "completed_actions")


def _as_count(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, (list, tuple, set)):
        return len(value)
    return None


def _verified_noop(result: dict) -> bool:
    """Already-done with evidence: a legitimate pass with zero taps."""
    if result.get("already_done") is True or result.get("verified_noop") is True:
        return True
    if str(result.get("reason") or "") == "already_done_no_claimable":
        return True
    proof = result.get("destination_proof")
    if isinstance(proof, dict) and proof.get("code") == "verified_noop":
        return True
    return str(result.get("label") or "") == "verified_noop"


def _action_evidence(result: dict) -> tuple[int | None, bool]:
    """(best explicit action count or None if unknown, skipped flag)."""
    counts = [c for c in (_as_count(result.get(k)) for k in _ACTION_EVIDENCE_KEYS)
              if c is not None]
    counts += [len(result[k]) for k in _ACTION_LIST_KEYS
               if isinstance(result.get(k), (list, tuple))]
    skipped = bool(result.get("skipped"))
    return (max(counts) if counts else None), skipped


def _capture_truncated(result: dict, label) -> bool:
    if any(result.get(k) is True for k in
           ("capture_truncated", "ocr_truncated", "truncated")):
        return True
    text = " ".join(str(result.get(k) or "") for k in ("label", "reason"))
    text = f"{text} {label or ''}".casefold()
    return CAPTURE_TRUNCATED_LABEL in text or "[truncated]" in text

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
        verdict = meta.get("verdict") if isinstance(meta.get("verdict"), dict) else {}
        # Historical zero-action / truncated rows never seed or extend a
        # streak, even if stored outcome=success with a pass verdict.
        if verdict.get("label") in _NON_PROOF_LABELS:
            break
        if row["outcome"] == "success" and meta.get("verdict"):
            count, skipped = _action_evidence(meta)
            if (skipped or count == 0) and not _verified_noop(meta):
                break
            streak += 1
        elif meta.get("verdict"):
            break
        else:
            break  # pre-verdict history never seeds a streak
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
    action_count, skipped = _action_evidence(result)
    if verdict == "pass" and _capture_truncated(result, label):
        verdict, label = "fail", CAPTURE_TRUNCATED_LABEL
    elif verdict == "pass" and (skipped or action_count == 0) \
            and not _verified_noop(result):
        # A skipped / zero-action run did no proven work; it must not
        # build a clean-run streak.  Verified no-ops (already-done with
        # evidence) and read-only work with evidence counts still pass.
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
        "action_count": action_count, "skipped": skipped,
        "verified_noop": _verified_noop(result),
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
