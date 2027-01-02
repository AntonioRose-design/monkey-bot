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
from urllib.error import HTTPError, URLError
from urllib.request import Request as URLRequest, urlopen

HEARTBEAT_STALL_SECONDS = 45.0
PROVEN_STREAK = 3
EXACT_OZ_NAME = "Beard of Oz"
_REPLAY_EXECUTORS = frozenset({
    "saved_visual_recording", "visual_recording_replay",
    "macro_replay", "replay", "recording_replay",
})
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
ZERO_ACTION_LABEL = "zero_action_not_proven"
# Missing evidence uses the same honest label as zero-action
# (PR #282 reference implementation); evidence_missing distinguishes it.
MISSING_EVIDENCE_LABEL = ZERO_ACTION_LABEL
CAPTURE_TRUNCATED_LABEL = "capture_truncated"
VERIFIED_NOOP_LABEL = "verified_noop"
_NON_PROOF_LABELS = {ZERO_ACTION_LABEL, MISSING_EVIDENCE_LABEL,
                     CAPTURE_TRUNCATED_LABEL, VERIFIED_NOOP_LABEL}
# Result fields that prove real work happened even when tap_count is 0
# (read-only routines like Scan Characters navigate/read internally).
_ACTION_EVIDENCE_KEYS = (
    "tap_count", "action_count", "actions_taken", "claims", "gold_claims",
    "characters_scanned", "donations", "help_count", "completed_count",
    "collected_count", "claimed_count", "completed_actions",
    "alliance_tech_donations", "tech_donations", "free_tech_donations",
    "milestone_claims", "gift_level_claims", "gift_claims", "personal_claims",
    "phase_claims", "red_dot_claims", "settlement_claims", "free_claims",
    "completed_tasks", "completed_steps", "completed_pins",
    "pins_completed", "exchanges_completed", "free_hatches_completed",
    "upgrades_completed", "barracks_completed", "buttons_harvested",
    "screens_harvested", "shop_items_claimed", "milestones_claimed_count",
    "visited_count",
)
# Productive evidence: work product, not mere navigation taps.  A verified
# no-op may have navigation taps but, without any of these, it is an honest
# terminal that must not build a clean-run proof streak.
_PRODUCTIVE_EVIDENCE_KEYS = tuple(
    k for k in _ACTION_EVIDENCE_KEYS
    if k not in ("tap_count", "action_count", "actions_taken"))
_ACTION_LIST_KEYS = ("taps", "actions", "completed_actions",
                     "outcome_evidence", "visited_tasks", "go_destinations",
                     "characters", "roster", "milestones_claimed")
# Every result key runtime_worker must copy into verdict metadata, so the
# verdict (and later streak_for over stored metadata) sees all evidence.
EVIDENCE_KEYS = _ACTION_EVIDENCE_KEYS + _ACTION_LIST_KEYS + (
    "skipped", "already_done", "verified_noop", "already_claimed",
    "login_gift_already_claimed", "alliance_tech_already_done", "reason",
    "destination_proof", "capture_truncated", "ocr_truncated", "truncated",
    "claim_scan_completed", "milestone_chests_scanned", "status",
    "verified_skip", "gift_outcome_evidence", "gift_claim_attempted",
    "gift_checked", "help_all_sent", "help_proven", "help_nothing_pending",
    "help_evidences", "donation_already_done", "shield_activations",
    "shield_applied", "shield_item_used", "shield_seconds_remaining",
    "returned_to_nest", "claim_attempts_unverified",
    "shield_seconds_before", "shield_seconds_after",
    "owned_shield_count_before", "owned_shield_count_after",
    "timing", "blocked_then_recovered", "routine_isolation",
)

# Timing budgets for every catalog routine live in routine_timing:
# near-instant, not too fast; over typical reads slow, over hard or a
# hard step reads slow_step, never clean-fast, no clean proof credit.
SLOW_LABEL = "slow"
SLOW_STEP_LABEL = "slow_step"
BLOCKED_RECOVERED_LABEL = "blocked_then_recovered"
_NON_PROOF_LABELS = _NON_PROOF_LABELS | {
    SLOW_LABEL, SLOW_STEP_LABEL, BLOCKED_RECOVERED_LABEL}


def timing_assessment(routine_key, duration_ms, result):
    from .routine_timing import assess_timing
    key = ROUTINE_ALIASES.get(str(routine_key), str(routine_key))
    return assess_timing(key, duration_ms, result)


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
    if any(result.get(k) is True for k in
           ("already_done", "verified_noop", "already_claimed")):
        return True
    if str(result.get("reason") or "") == "already_done_no_claimable":
        return True
    proof = result.get("destination_proof")
    if isinstance(proof, dict) and proof.get("code") == "verified_noop":
        return True
    return str(result.get("label") or "") == "verified_noop"


def _action_evidence(result: dict) -> tuple[int | None, bool, int | None]:
    """(best explicit action count or None if unknown, skipped flag,
    best productive-evidence count or None if unknown)."""
    counts = [c for c in (_as_count(result.get(k)) for k in _ACTION_EVIDENCE_KEYS)
              if c is not None]
    for k in _ACTION_LIST_KEYS:
        value = result.get(k)
        if isinstance(value, (list, tuple, set)):
            # A list of skipped/no-op entries is not action evidence.
            counts.append(sum(
                1 for item in value
                if not (isinstance(item, dict) and str(
                    item.get("status") or "").casefold() in {
                        "skipped", "no_op", "unverified"})
                and str(item).casefold() not in {
                    "skipped", "no_op", "unverified"}))
    productive = [c for c in (_as_count(result.get(k))
                              for k in _PRODUCTIVE_EVIDENCE_KEYS)
                  if c is not None]
    for k in ("outcome_evidence", "characters", "roster",
              "milestones_claimed"):
        value = result.get(k)
        if isinstance(value, (list, tuple, set)):
            productive.append(len(value))
    # Skipped / verified-skip takes precedence over any tap count.
    skipped = bool(result.get("skipped") or result.get("verified_skip")
                   or str(result.get("status") or "").casefold() in {
                       "skipped", "verified_skip", "verified-skip",
                       "zero_action"})
    return ((max(counts) if counts else None), skipped,
            (max(productive) if productive else None))


def _counts_toward_proof(result: dict, label=None, routine_key='') -> bool:
    """Fail-closed: only a success with explicit, non-zero action evidence
    (not skipped, not truncated, not a verified no-op without productive
    evidence) counts as a clean proof run.  Missing evidence never counts."""
    if _capture_truncated(result, label):
        return False
    if str(label or "") in (SLOW_LABEL, SLOW_STEP_LABEL,
                             BLOCKED_RECOVERED_LABEL):
        return False
    if result.get("blocked_then_recovered") is True:
        return False
    count, skipped, productive = _action_evidence(result)
    if skipped:
        return False
    _, met, _ = productive_requirement(routine_key, result)
    return met


def _capture_truncated(result: dict, label) -> bool:
    if any(result.get(k) is True for k in
           ("capture_truncated", "ocr_truncated", "truncated")):
        return True
    text = " ".join(str(result.get(k) or "") for k in ("label", "reason"))
    text = f"{text} {label or ''}".casefold()
    return CAPTURE_TRUNCATED_LABEL in text or "[truncated]" in text

# --- Productive-requirement table (Beard rulings 2026-12-26) -------------
# Proof credit needs the routine's own productive outcome. Navigation
# tap_count / action_count / taps alone NEVER earn credit, for the five
# target routines or any generic routine. Verified noop/skip with no
# productive attempt is streak-neutral (no credit, no reset); an
# attempted-but-unverified/zero outcome resets.
ROUTINE_ALIASES = {"daily_quests": "daily_quest",
                   "auto_shield_defense": "shield"}
PRODUCTIVE_REQUIREMENTS = {
    "scan_characters": "characters_scanned>=1",
    "daily_quest": "gold_claims>=1 or milestone_claims>=1",
    "alliance_hub": "gift outcome evidence or proven help sent",
    "alliance_tasks": "tech_donations>=1 (per-tap outcome)",
    "gift_center": "gift_claims>=1 with post-tap outcome evidence",
    "shield": "shield_activations>=1 with outcome evidence",
}


def _count(result, *keys):
    vals = [c for c in (_as_count(result.get(k)) for k in keys)
            if c is not None]
    return max(vals) if vals else None


def _evidence_list(result, key):
    value = result.get(key)
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v).strip()]
    return [str(value)] if value else []


def productive_requirement(routine_key, result):
    """(requirement, met, attempted) for one result dict."""
    key = ROUTINE_ALIASES.get(str(routine_key), str(routine_key))
    req = PRODUCTIVE_REQUIREMENTS.get(key)
    if key == "scan_characters":
        n = _count(result, "characters_scanned", "characters", "roster")
        return req, bool(n and n >= 1), bool(n)
    if key == "daily_quest":
        gold = _count(result, "gold_claims")
        miles = _count(result, "milestone_claims", "milestones_claimed")
        claims = _count(result, "claims")
        met = bool((gold and gold >= 1) or (miles and miles >= 1)
                   or (claims and claims >= 1
                       and gold is None and miles is None))
        attempted = bool(_count(result, "claim_attempts_unverified"))
        return req, met, attempted
    if key == "alliance_hub":
        gift = bool(_count(result, "gift_level_claims")
                    and _evidence_list(result, "gift_outcome_evidence"))
        help_evid = [e.casefold() for e in
                     _evidence_list(result, "help_evidences")]
        helped = bool(result.get("help_all_sent") is True and (
            result.get("help_proven") is True
            or any("successfully provided help" in e for e in help_evid)))
        attempted = bool(result.get("gift_claim_attempted") is True
                         or result.get("help_all_sent") is True)
        return req, gift or helped, attempted
    if key == "alliance_tasks":
        n = _count(result, "tech_donations", "alliance_tech_donations")
        return req, bool(n and n >= 1), bool(n)
    if key == "gift_center":
        n = _count(result, "gift_claims")
        met = bool(n and n >= 1
                   and _evidence_list(result, "outcome_evidence"))
        attempted = bool(result.get("gift_claim_attempted") is True or n)
        return req, met, attempted
    if key == "shield":
        n = _count(result, "shield_activations")
        if n is None and result.get("shield_applied") is True:
            n = 1
        met = bool(n and n >= 1
                   and _evidence_list(result, "outcome_evidence"))
        return req, met, bool(n)
    # Generic fallback: productive work product only, never taps alone.
    _, _, productive = _action_evidence(result)
    return "productive outcome evidence (taps alone never count)", \
        bool(productive and productive > 0), bool(productive)


def _neutral_noop(result, attempted):
    """Verified noop/skip, nothing attempted: neutral, no credit."""
    if attempted:
        return False
    if _count(result, "claim_attempts_unverified"):
        return False
    if _verified_noop(result):
        return True
    if result.get("skipped") or result.get("verified_skip"):
        return True
    if str(result.get("status") or "").casefold() in {
            "skipped", "verified_skip", "verified-skip"}:
        return True
    if result.get("donation_already_done") is True:
        return True
    if result.get("alliance_tech_already_done") is True:
        return True
    if result.get("help_nothing_pending") is True:
        return True
    return False


_lock = threading.Lock()
_heartbeats: dict[str, dict] = {}
_terminal_timeouts: dict[str, dict] = {}


def beat(run_key: str, step: str, detail: str = "") -> None:
    """Progress heartbeat: every real capture/tap/wait/step resets age.

    Live 2027-01-02: Scan Characters made progress for 80s through
    CharacterSwitcher captures that never beat, so the watchdog read a
    45s-old "capture" step and terminally timed out a working run.
    Beats are tied to work, never a dumb timer, so a truly hung thread
    still stalls. beat_count/first_wall carry the Black Box auto
    capture heartbeat summary (Beard 2027-01-02).
    """
    now_wall = datetime.now(timezone.utc).isoformat()
    with _lock:
        previous = _heartbeats.get(str(run_key)) or {}
        _heartbeats[str(run_key)] = {
            "step": str(step)[:120], "detail": str(detail)[:240],
            "at": time.monotonic(), "wall": now_wall,
            "progress": int(previous.get("progress") or 0) + 1,
            "beat_count": int(previous.get("beat_count") or 0) + 1,
            "first_wall": previous.get("first_wall") or now_wall,
        }


def mark_terminal_timeout(run_key: str, reason: str) -> None:
    """Fence a run the watchdog already terminally failed.

    The child thread cannot be killed; if it later finishes, its late
    success must never emit PASS or earn streak/proof credit.
    """
    with _lock:
        _terminal_timeouts[str(run_key)] = {
            "reason": str(reason)[:240], "at": time.monotonic(),
            "wall": datetime.now(timezone.utc).isoformat(),
        }


def consume_terminal_timeout(run_key: str, started_monotonic=None):
    """Return and clear the fence for the run that started before it."""
    with _lock:
        entry = _terminal_timeouts.get(str(run_key))
        if not entry:
            return None
        if started_monotonic is not None:
            try:
                if float(started_monotonic) > float(entry["at"]):
                    return None
            except (TypeError, ValueError):
                pass
        return _terminal_timeouts.pop(str(run_key), None)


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


def is_replay_executor(result: dict) -> bool:
    executor = str(result.get("executor") or "").strip().casefold()
    return bool(result.get("replay") is True
                or executor in _REPLAY_EXECUTORS
                or "replay" in executor)


def heartbeat_summary(run_key=None, supplied=None) -> dict:
    """Payload summary. No heartbeat evidence -> explicit unknown."""
    entry = supplied if isinstance(supplied, dict) and supplied else None
    if entry is None and run_key is not None:
        entry = heartbeat(str(run_key))
    if not entry:
        return {"present": False, "status": "unknown",
                "last_step": None, "detail": None, "beat_count": None,
                "age_seconds": None, "stalled": None,
                "first_beat_at": None, "last_beat_at": None}
    age = entry.get("age_seconds")
    return {
        "present": True, "status": "recorded",
        "last_step": (str(entry.get("step") or entry.get("last_step"))[:120]
                      if (entry.get("step") or entry.get("last_step"))
                      else None),
        "detail": (str(entry["detail"])[:240]
                   if entry.get("detail") else None),
        "beat_count": entry.get("beat_count"),
        "age_seconds": (round(float(age), 3)
                        if isinstance(age, (int, float)) else None),
        "stalled": entry.get("stalled")
                   if isinstance(entry.get("stalled"), bool) else None,
        "first_beat_at": entry.get("first_wall")
                         or entry.get("first_beat_at"),
        "last_beat_at": entry.get("wall") or entry.get("last_beat_at"),
    }


def screenshot_info(screenshot_path=None, result=None) -> dict:
    result = result if isinstance(result, dict) else {}
    raw = str(screenshot_path or result.get("screenshot_path")
              or result.get("screenshot") or "") or None
    if not raw:
        return {"filename": None, "sha256": None,
                "hash_status": "unknown_not_provided"}
    filename = re.split(r"[\\/]", raw)[-1] or None
    digest = None
    status = "unknown_missing_file"
    try:
        path = Path(raw)
        if path.is_file():
            hasher = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    hasher.update(chunk)
            digest = hasher.hexdigest()
            status = "computed"
    except OSError:
        digest, status = None, "unknown_unreadable_file"
    # A result-supplied hash is never carried when the file itself is
    # missing or unreadable: unknown stays unknown (Beard 2027-01-02).
    return {"filename": filename, "sha256": digest, "hash_status": status}


def detection_info(result, verdict, label) -> dict:
    result = result if isinstance(result, dict) else {}
    found = None
    for key in ("detection_failure_label", "failure_label",
                "jungle_vision_label", "detection_label"):
        if result.get(key):
            found = str(result[key])[:160]
            break
    if found is None and isinstance(result.get("detection"), dict):
        inner = result["detection"].get("failure_label") \
            or result["detection"].get("label")
        if inner:
            found = str(inner)[:160]
    if found:
        return {"failure_label": found, "status": "labeled"}
    if verdict == "fail":
        # A failure with no detection evidence is unknown, never invented
        # from the routine label.
        return {"failure_label": None, "status": "unknown"}
    return {"failure_label": None, "status": "not_applicable"}


def _identity_source(result, supplied):
    if isinstance(supplied, dict) and supplied:
        return supplied
    if isinstance(result.get("identity_evidence"), dict):
        return result["identity_evidence"]
    if isinstance(result.get("evidence_chain"), dict):
        return result["evidence_chain"]
    return result


def instance_identity(instance_id, result=None, supplied=None) -> dict:
    """Exact Beard-of-Oz eligibility, fail-closed.

    One evidence source only: supplied identity evidence (or the
    result's nested identity_evidence/evidence_chain) is never mixed
    with loose routine-result fields. Eligible only when every
    present character/account/nest name is exactly "Beard of Oz"
    (at least one present, none conflicting), together with
    account_id, character_id, supplied instance_id evidence exactly
    matching this verdict, and an adb_serial. A name alone, an
    instance nickname alone, a missing instance_id, or any
    missing/conflicting/mismatched link earns no proof.
    """
    result = result if isinstance(result, dict) else {}
    src = _identity_source(result, supplied)
    character = src.get("character") if isinstance(src.get("character"), dict) else {}
    device = src.get("device") if isinstance(src.get("device"), dict) else {}
    holders = (src, character, device)

    def values(key):
        found = []
        for holder in holders:
            value = holder.get(key)
            if value not in (None, ""):
                text = str(value).strip()
                if text and text not in found:
                    found.append(text)
        return found

    def pick(key):
        found = values(key)
        return found[0] if len(found) == 1 else None

    names = {key: pick(key) for key in
             ("character_name", "account_name", "nest_name")}
    identity = {
        "instance_id": pick("instance_id"),
        "instance_name": pick("instance_name"),
        **names,
        "account_id": pick("account_id"),
        "character_id": pick("character_id"),
        "nest_id": pick("nest_id"),
        "adb_serial": pick("adb_serial"),
    }
    present_names = [v for key in names for v in values(key)]
    exact_name = bool(present_names) and all(
        v == EXACT_OZ_NAME for v in present_names)
    conflicting_name = any(v != EXACT_OZ_NAME for v in present_names)
    missing = [k for k in ("account_id", "character_id", "adb_serial")
               if not identity[k]]
    for key in ("instance_id", "instance_name", "character_name",
                "account_name", "nest_name", "account_id",
                "character_id", "nest_id", "adb_serial"):
        if len(values(key)) > 1:
            missing.append(f"conflicting_{key}")
    if conflicting_name:
        missing.append("conflicting_identity_name")
    elif not exact_name:
        missing.append("exact_beard_of_oz_name")
    if not values("instance_id"):
        # Missing instance evidence never defaults to this verdict's
        # instance: the link must be supplied, not assumed.
        missing.append("instance_id_evidence")
    elif identity["instance_id"] != (str(instance_id) or None):
        missing.append("instance_id_match")
    eligible = exact_name and not missing
    if eligible:
        status = "exact_beard_of_oz"
    elif conflicting_name:
        status = "known_non_oz"
    else:
        status = "unknown"
    return {**identity, "status": status,
            "proof_eligible": eligible,
            "missing_evidence": [] if eligible else missing}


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
        # Historical zero-action / missing-evidence / truncated / verified
        # no-op rows never seed or extend a streak, even if stored
        # outcome=success with a pass verdict.  Evidence may live at the
        # metadata top level and/or inside the stored verdict dict.
        if verdict.get("streak_neutral") is True \
                and verdict.get("proof_credit") is False:
            continue  # verified noop/skip: neither extends nor resets
        if verdict.get("label") in _NON_PROOF_LABELS \
                or verdict.get("proof_credit") is False \
                or verdict.get("counts_toward_proof") is False:
            break
        if row["outcome"] == "success" and verdict.get("verdict") == "pass" \
                and _counts_toward_proof({**meta, **verdict},
                                         verdict.get("label"),
                                         routine_key):
            streak += 1
        else:
            break  # fail, no-op, missing evidence, or pre-verdict history
    return streak


def build_verdict(*, run_id, routine_key, instance_id, outcome,
                  label, duration_ms, result=None, diamonds_before=None,
                  diamonds_after=None, screenshot_path=None,
                  last_step=None, heartbeat_supplied=None,
                  identity_evidence=None) -> dict:
    result = result if isinstance(result, dict) else {}
    if diamonds_before is None:
        diamonds_before = parse_diamonds(result.get("diamonds_before"))
    if diamonds_after is None:
        diamonds_after = parse_diamonds(
            result.get("diamonds_after", result.get("diamonds")))
    delta = (diamonds_after - diamonds_before
             if diamonds_before is not None and diamonds_after is not None else None)
    verdict = "pass" if outcome == "success" else "fail"
    terminal_timeout = bool(
        result.get("terminal_timeout") is True
        or str(label or "") == "routine_timeout_no_heartbeat")
    if terminal_timeout:
        # Late completion after a terminal watchdog timeout/quarantine
        # is a failure forever: no PASS, no streak, no proof credit.
        verdict, label = "fail", "routine_timeout_no_heartbeat"
    action_count, skipped, productive = _action_evidence(result)
    requirement, productive_met, attempted = productive_requirement(
        routine_key, result)
    verified_noop = _verified_noop(result) and not productive_met
    streak_neutral = False
    counts_toward_proof = False
    _blocked_timeout = bool(
        result.get("timed_out") is True or result.get("timeout") is True
        or result.get("blocked") is True
        or str(result.get("status") or "").casefold() in {
            "timed_out", "timeout", "blocked", "blocked_timeout"}
        or "timed_out" in str(label or "").casefold()
        or "timeout" in str(label or "").casefold())
    if verdict == "pass" and _blocked_timeout:
        # A blocked/timed-out run that later reads pass earns no
        # proof and does not keep a streak (Beard 2027-01-02).
        verdict, label = "fail", "blocked_timeout_not_proven"
    elif verdict == "pass" and _capture_truncated(result, label):
        verdict, label = "fail", CAPTURE_TRUNCATED_LABEL
    elif verdict == "pass" and delta is not None and delta < 0:
        verdict, label = "fail", "diamond_delta_negative"
    elif verdict == "pass" and skipped:
        # Skipped/verified-skip never earns credit, even with counts.
        verdict, label = "fail", ZERO_ACTION_LABEL
        streak_neutral = _neutral_noop(result, attempted)
    elif verdict == "pass" and not productive_met:
        # No productive outcome (noop, tap-only, missing evidence):
        # fail zero_action_not_proven, no credit. Verified noop/skip
        # with no attempt is streak-neutral; attempted/zero resets.
        verdict, label = "fail", ZERO_ACTION_LABEL
        streak_neutral = _neutral_noop(result, attempted)
    elif verdict == "pass":
        counts_toward_proof = True
    timing_info = timing_assessment(routine_key, duration_ms, result)
    blocked_recovered = bool(
        result.get("blocked_then_recovered") is True
        or (isinstance(result.get("routine_isolation"), dict)
            and result["routine_isolation"].get("actions")))
    if verdict == "pass" and blocked_recovered:
        # Guard/isolation blocked, then the executor acted: recovered,
        # never clean, zero proof credit (2027-01-02 live shape).
        label = BLOCKED_RECOVERED_LABEL
        counts_toward_proof = False
    elif verdict == "pass" and timing_info["speed_class"] in (
            SLOW_LABEL, SLOW_STEP_LABEL):
        label = timing_info["speed_class"]
        counts_toward_proof = False
    # Auto capture proof gate (Beard 2027-01-02): a productive pass is
    # a pass on any nest, but proof credit is exact Beard of Oz only
    # and replay executors earn zero. Blocked proof is streak-neutral
    # for the Oz streak: it neither extends nor resets it. Applied
    # after the timing/blocked-recovered gate so a slow or recovered
    # run keeps that gate's streak reset, never neutralized here.
    identity = instance_identity(instance_id, result, identity_evidence)
    replay = is_replay_executor(result)
    proof_block_reason = None
    if counts_toward_proof and (replay or not identity["proof_eligible"]):
        counts_toward_proof = False
        streak_neutral = True
        proof_block_reason = ("replay_executor_zero_credit" if replay
                              else f"identity_{identity['status']}")
    streak = streak_for(routine_key)
    streak_after = (streak + 1 if counts_toward_proof
                    else streak if streak_neutral else 0)
    shot_info = screenshot_info(screenshot_path, result)
    shot = shot_info["filename"]
    hb_summary = heartbeat_summary(
        instance_id, heartbeat_supplied or result.get("heartbeat"))
    if last_step and not hb_summary["last_step"]:
        hb_summary = {**hb_summary, "last_step": str(last_step)[:120]}
    detection = detection_info(result, verdict, label)
    built = {
        "run_id": str(run_id or ""), "routine_key": str(routine_key),
        "instance_id": str(instance_id or ""), "verdict": verdict,
        "label": str(label or ("ok" if verdict == "pass" else "routine_failed")),
        "duration_ms": int(duration_ms or 0),
        "duration_s": round((duration_ms or 0) / 1000, 1),
        "diamonds_before": diamonds_before, "diamonds_after": diamonds_after,
        "diamonds_delta": delta, "screenshot": shot,
        "screenshot_filename": shot_info["filename"],
        "screenshot_sha256": shot_info["sha256"],
        "screenshot_hash_status": shot_info["hash_status"],
        "heartbeat": hb_summary,
        "detection": detection,
        "detection_failure_label": detection["failure_label"],
        "instance_identity": identity,
        "proof_eligible": identity["proof_eligible"],
        "executor": (str(result["executor"])
                     if result.get("executor") else None),
        "replay_executor": replay,
        "proof_block_reason": proof_block_reason,
        "last_step": hb_summary["last_step"] or last_step,
        "streak_after": streak_after,
        "action_count": action_count, "skipped": skipped,
        "verified_noop": verified_noop,
        "counts_toward_proof": counts_toward_proof,
        "proof_credit": counts_toward_proof,
        "evidence_missing": not productive_met and not streak_neutral,
        "productive_requirement": requirement,
        "productive_met": productive_met,
        "streak_neutral": streak_neutral,
        "speed_class": timing_info["speed_class"],
        "clean_fast": timing_info["clean_fast"],
        "slow_steps": timing_info["slow_steps"],
        "timing_budgets_ms": timing_info["budgets_ms"],
        "timing": timing_info.get("timing") or {},
        "blocked_then_recovered": blocked_recovered,
        "terminal_timeout": terminal_timeout,
        "proven": counts_toward_proof and streak_after >= PROVEN_STREAK,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "delivery": ({"state": "pending"}
                     if _delivery_config()[0] is not None
                     else {"state": "not_configured",
                           "reason": _delivery_config()[2]}),
    }
    # Blocking auto-capture gate in the production path: a proven
    # claim cannot issue while heartbeat or screenshot hash is
    # unknown or delivery is not_configured, however clean the run.
    return _apply_auto_capture_gate(built)


def verdict_line(v: dict) -> str:
    diamonds = ("diamonds ?" if v["diamonds_before"] is None else
                f"diamonds {v['diamonds_before']}->{v['diamonds_after']} "
                f"(delta {v['diamonds_delta']})")
    speed = v.get("speed_class")
    speed_text = f" speed={speed}" if speed and speed != "not_measured" else ""
    return (f"VERDICT {v['verdict'].upper()} [{v['label']}] "
            f"{v['routine_key']} {v['duration_s']}s{speed_text} {diamonds} "
            f"streak {v['streak_after']}/{PROVEN_STREAK}"
            f"{' PROVEN' if v['proven'] else ''} "
            f"screenshot={v['screenshot'] or 'none'} "
            f"delivery={v['delivery']['state']}")


# --- Verdict delivery drain (Beard 2026-12-27) ---------------------------
# Root cause fixed: the endpoint env only flipped state to "pending" and
# nothing was ever sent. The enrolled Remote Fleet relay host
# credential is the switch: with no endpoint env it auto-selects the
# single allowlisted Multiverse receiver (Beard 2027-01-02), and an
# explicit MONKEYBOT_VERDICT_ENDPOINT must name that same receiver.
# Explicit off, a non-allowlisted endpoint, or no enrollment is
# not_configured and
# the drain is skipped entirely (no network, no delivery record, outbox
# retained for a later enrolled drain). emit_verdict writes the local
# JSON + outbox first, then drains oldest-first on a background thread
# (cap 3 attempts, 2s per post, 429 stops) so a routine never blocks on
# delivery. delivery=sent ONLY on a dict ack with ok=true, a non-empty
# delivered list, and run_id exactly matching the verdict sent. One
# lock (thread + lockfile) covers outbox append, drain, and compaction,
# so concurrent drains/emits cannot double-send or lose an appended
# verdict to compaction; acked run_ids are compacted out of the outbox
# and recorded in delivery.jsonl, never resent.
DEFAULT_VERDICT_ENDPOINT = (
    "https://ant-legion-multiverse.pages.dev/api/verdict-report")
VERDICT_ENDPOINT_ALLOWLIST = frozenset({DEFAULT_VERDICT_ENDPOINT})
_HOST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DRAIN_CAP = 3
_POST_TIMEOUT_SECONDS = 2.0
_DRAIN_LOCK = threading.Lock()
_drain_threads: list[threading.Thread] = []
_drain_threads_lock = threading.Lock()


def _endpoint_state() -> tuple[str | None, str | None]:
    """(allowlisted endpoint, None) or (None, not_configured reason).

    No env: the enrolled relay credential is the switch and selects
    the allowlisted default endpoint automatically (Beard
    2027-01-02) -- no manual env, no button. Explicit off/none/
    disabled opts out; a non-allowlisted or non-https endpoint
    never sends.
    """
    raw = os.environ.get("MONKEYBOT_VERDICT_ENDPOINT", "").strip()
    if raw == "https://accountmaster" + ".pages.dev/api/verdict-report":
        # Enrolled machines pre-rename: migrate the exact legacy endpoint.
        raw = DEFAULT_VERDICT_ENDPOINT
    if not raw:
        if _relay_credential() is None:
            return None, "relay_credential_not_enrolled"
        return DEFAULT_VERDICT_ENDPOINT, None
    if raw.casefold() in ("off", "none", "disabled"):
        return None, "endpoint_disabled"
    if not raw.startswith("https://"):
        return None, "endpoint_not_https"
    if raw not in VERDICT_ENDPOINT_ALLOWLIST:
        return None, "endpoint_not_allowlisted"
    return raw, None


def _verdict_endpoint() -> str | None:
    return _endpoint_state()[0]


def _relay_credential() -> tuple[str, str] | None:
    config = {}
    path = Path(os.environ.get(
        "MONKEY_BOT_REMOTE_CONFIG_PATH",
        str(Path.home() / ".monkeybot" / "remote_relay.json")))
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        config = value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        config = {}
    host_id = str(os.environ.get("MONKEY_BOT_REMOTE_HOST_ID")
                  or config.get("host_id") or "").strip()
    host_token = str(os.environ.get("MONKEY_BOT_REMOTE_HOST_TOKEN")
                     or config.get("host_token") or "").strip()
    if not _HOST_ID_RE.match(host_id) or len(host_token) < 32:
        return None
    return host_id, host_token


def _delivery_config() -> tuple[str | None, tuple[str, str] | None,
                                str | None]:
    """(endpoint, credential, None) when enrolled, else a named reason."""
    endpoint, reason = _endpoint_state()
    if endpoint is None:
        return None, None, reason
    credential = _relay_credential()
    if credential is None:
        return None, None, "relay_credential_not_enrolled"
    return endpoint, credential, None


class _OutboxLock:
    """Thread + lockfile lock over append/drain/compaction (no double-send)."""

    def __init__(self, base: Path):
        self.base = base
        self.lock_path = base / ".drain.lock"
        self.acquired_file = False

    def __enter__(self):
        _DRAIN_LOCK.acquire()
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    fd = os.open(self.lock_path,
                                 os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.close(fd)
                    self.acquired_file = True
                    return self
                except FileExistsError:
                    try:
                        stale = time.time() - self.lock_path.stat().st_mtime > 30
                    except OSError:
                        stale = False
                    if stale:
                        self.lock_path.unlink(missing_ok=True)
                        continue
                    if time.monotonic() >= deadline:
                        return self  # thread lock held; file lock timed out
                    time.sleep(0.05)
        except BaseException:
            _DRAIN_LOCK.release()
            raise

    def __exit__(self, *exc):
        if self.acquired_file:
            self.lock_path.unlink(missing_ok=True)
            self.acquired_file = False
        _DRAIN_LOCK.release()
        return False


def _post_verdict(endpoint, credential, verdict, opener) -> tuple[bool, str]:
    payload = dict(verdict)
    if payload.get("screenshot"):
        payload["screenshot"] = re.split(r"[\\/]", str(payload["screenshot"]))[-1]
    request = URLRequest(
        endpoint,
        data=json.dumps({"kind": "monkeybot-run-verdict",
                         "verdict": payload}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json",
                 "X-Relay-Host-Id": credential[0],
                 "X-Relay-Host-Token": credential[1],
                 "User-Agent": "monkeybot-desktop-verdict"})
    try:
        with opener(request, timeout=_POST_TIMEOUT_SECONDS) as response:
            ack = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        return False, f"http_{exc.code}"
    except (URLError, TimeoutError, ValueError, OSError) as exc:
        return False, f"unreachable:{type(exc).__name__}"
    if not isinstance(ack, dict):
        return False, "ack_malformed"
    if ack.get("run_id") != verdict.get("run_id"):
        return False, "ack_mismatch"  # ack is bound to the run_id sent
    if ack.get("ok") is not True:
        return False, "ack_not_ok"
    delivered = ack.get("delivered")
    if not isinstance(delivered, (list, tuple)) or not delivered:
        return False, "ack_malformed"
    return True, ""


def drain_outbox(base: Path, *, opener=None) -> dict:
    """Send unacked outbox verdicts oldest-first. Returns run_id->delivery.

    Skipped entirely ({}; no network, no delivery record, outbox kept)
    unless the allowlisted endpoint and enrolled credential are present.
    """
    opener = opener or urlopen
    endpoint, credential, _reason = _delivery_config()
    if endpoint is None or credential is None:
        return {}
    with _OutboxLock(base):
        outbox = base / "outbox.jsonl"
        try:
            lines = outbox.read_text(encoding="utf-8").splitlines()
        except OSError:
            return {}
        acked = set()
        try:
            for line in (base / "delivery.jsonl").read_text(
                    encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("state") == "sent" \
                        and rec.get("run_id"):
                    acked.add(str(rec["run_id"]))
        except OSError:
            pass
        results: dict[str, dict] = {}
        retained: list[str] = []
        seen = set()
        attempts = 0
        stopped = False
        for line in lines:
            try:
                verdict = json.loads(line)
            except ValueError:
                continue  # malformed line: compacted out, never sent
            if not isinstance(verdict, dict):
                continue
            run_id = str(verdict.get("run_id") or "")
            if not run_id or run_id in acked or run_id in seen:
                continue  # acked/duplicate: compacted out, never resent
            seen.add(run_id)
            if stopped or attempts >= _DRAIN_CAP:
                retained.append(line)
                continue
            attempts += 1
            ok, reason = _post_verdict(endpoint, credential, verdict, opener)
            delivery = ({"state": "sent"} if ok
                        else {"state": "failed", "reason": reason})
            results[run_id] = delivery
            try:
                with (base / "delivery.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "run_id": run_id, **delivery,
                        "at": datetime.now(timezone.utc).isoformat()}) + "\n")
            except OSError:
                pass
            if ok:
                acked.add(run_id)  # compacted out below
            else:
                retained.append(line)  # failed: retry on a later drain
            if reason == "http_429":
                stopped = True  # rate limited: stop, retry next drain
        # Compaction under the same lock: atomic replace, acked and
        # duplicate/malformed lines gone, unacked verdicts retained.
        try:
            tmp = base / "outbox.jsonl.tmp"
            tmp.write_text("".join(line + "\n" for line in retained),
                           encoding="utf-8")
            os.replace(tmp, outbox)
        except OSError:
            pass
        return results


def join_drain_threads(timeout: float | None = None) -> bool:
    """Join background drain threads; True when none are still running."""
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        with _drain_threads_lock:
            threads = [t for t in _drain_threads if t.is_alive()]
            _drain_threads[:] = threads
        if not threads:
            return True
        for thread in threads:
            wait = None if deadline is None else max(
                0.0, deadline - time.monotonic())
            thread.join(wait)
            if deadline is not None and time.monotonic() >= deadline:
                return not any(t.is_alive() for t in threads)


def emit_verdict(v: dict, *, root: Path | None = None, opener=None,
                 async_drain: bool = True) -> dict:
    """Local JSON + outbox first, then drain delivery (background thread
    by default, cap 3 / 2s posts) and log the verdict line with its
    honest delivery state at emit time. Best-effort, never raises.
    The stored verdict JSON is updated to the final delivery state by
    the drain thread. async_drain=False drains inline (tests/callers
    that need the final state synchronously)."""
    base = (root or Path(__file__).resolve().parents[1]) / "logs" / "verdicts"
    endpoint, credential, reason = _delivery_config()
    if endpoint is None or credential is None:
        v["delivery"] = {"state": "not_configured", "reason": reason}
    else:
        v["delivery"] = {"state": "pending"}
    # Re-check the blocking gate against the delivery state at emit
    # time, before anything is stored or sent: a proven claim built
    # while enrolled cannot survive an emit that is not_configured,
    # heartbeat-unknown, or screenshot-hash-unknown.
    _apply_auto_capture_gate(v)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", v["run_id"] or "run")
    try:
        payload = json.dumps(v, indent=2)
        v["sha256"] = hashlib.sha256(payload.encode()).hexdigest()
        with _OutboxLock(base):
            (base / f"{name}.json").write_text(
                json.dumps(v, indent=2), encoding="utf-8")
            with (base / "outbox.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(v) + "\n")
    except Exception:
        pass

    def _drain_and_record() -> None:
        try:
            results = drain_outbox(base, opener=opener)
            if v["run_id"] in results:
                v["delivery"] = results[v["run_id"]]
                (base / f"{name}.json").write_text(
                    json.dumps(v, indent=2), encoding="utf-8")
        except Exception:
            pass

    if endpoint is not None and credential is not None:
        if async_drain:
            thread = threading.Thread(
                target=_drain_and_record, name="verdict-drain", daemon=True)
            with _drain_threads_lock:
                _drain_threads.append(thread)
            thread.start()
        else:
            _drain_and_record()
    try:
        from .execution_logs import record_execution_log
        record_execution_log(
            v["instance_id"] or None, "Run Verdict",
            "SUCCESS" if v["verdict"] == "pass" else "ERROR",
            verdict_line(v))
    except Exception:
        pass
    return v


# --- Auto capture gate (Beard 2027-01-02) ------------------------------
def evaluate_auto_capture_gate(v: dict) -> dict:
    """Blocking gate for auto-capture completeness/proof claims.

    A failing case is blocked with named reasons; a complete exact-Oz
    enrolled case passes. Unknown evidence blocks, never upgrades.
    """
    reasons = []
    delivery = v.get("delivery") or {}
    if delivery.get("state") not in ("pending", "sent"):
        reasons.append(
            f"delivery_not_configured:{delivery.get('reason') or 'unknown'}")
    hb = v.get("heartbeat") or {}
    if hb.get("present") is not True:
        reasons.append("heartbeat_unknown")
    detection = v.get("detection") or {}
    if v.get("verdict") == "fail" \
            and detection.get("status") != "labeled":
        reasons.append("detection_failure_label_unknown")
    if not v.get("screenshot_filename"):
        reasons.append("screenshot_filename_missing")
    if v.get("screenshot_hash_status") != "computed" \
            or not _SHA256_RE.match(str(v.get("screenshot_sha256") or "")):
        reasons.append("screenshot_hash_unknown")
    identity = v.get("instance_identity") or {}
    if v.get("proof_credit") is True:
        if v.get("proof_eligible") is not True \
                or identity.get("status") != "exact_beard_of_oz":
            reasons.append("proof_credit_without_exact_oz_identity")
        if v.get("replay_executor") is True:
            reasons.append("replay_executor_proof_credit")
    if v.get("replay_executor") is True \
            and v.get("proof_credit") is not False:
        reasons.append("replay_executor_proof_credit")
    if identity.get("status") != "exact_beard_of_oz" \
            and v.get("proof_credit") is True:
        reasons.append("non_oz_or_unknown_proof_credit")
    return {"allowed": not reasons,
            "blocked_reasons": list(dict.fromkeys(reasons))}


def _apply_auto_capture_gate(v: dict) -> dict:
    """Production enforcement of evaluate_auto_capture_gate.

    Called by build_verdict and again by emit_verdict against the
    emit-time delivery state. A blocked gate strips any proven
    claim in place and records the named reasons on the verdict;
    it never upgrades a verdict that was not already proven.
    """
    gate = evaluate_auto_capture_gate(v)
    v["auto_capture_gate"] = gate
    if not gate["allowed"] and v.get("proven") is True:
        v["proven"] = False
        v["proven_block_reasons"] = gate["blocked_reasons"]
    return v
