"""Destination-proof contracts per routine (tech audit P0, 2026-12-24).

A routine may report SUCCESS only when, on frames from the current run:
  * entry to its destination is proven by >=2 distinct evidences
    (scene arbiter), not one title/tab/badge;
  * an outcome (claimed/helped/collected/started/already-done) is seen on a
    current frame -- historical evidence never counts;
  * exit is proven by nest anchors AND not-drawer / not-commander / not-modal.
``step_limit_reached`` is always FAILURE, even back on the nest (Base Rewards
looped 12 badge taps and reported SUCCESS in the 2026-12-24 bundle).
Notification badges are never tap targets.  "Train Now" / diamond instant
buttons are forbidden targets.  Shielding is never gated: a shield target is
never filtered out by these contracts.

WIRING STATUS: wired after #204 merged -- agent_loop.run_ooda gates
contracted-routine SUCCESS on evaluate_routine() and ranks candidates
through filter_tap_targets(); runtime_worker._tap_verified_region and
gameplay_suite taps refuse badge / Train Now / commander-corner targets
(shield always passes); deep_tally gates its Speed tab on
prove_deep_scan_speed().  vision_intelligence_v4 routes scene
classification through app.scene_arbiter.  Not live-proven until Antonio
runs it on his PC.
"""
from __future__ import annotations

import re
from typing import Any

from .scene_arbiter import arbitrate_scene, extract_evidences

WIRING_TODO = (
    "Done after #204 merged: agent_loop run_ooda replaces goal_complete/"
    "step-limit success with destination_proof.evaluate_routine(routine, "
    "entry=..., outcome=..., exit_frame=..., step_limit_reached=...) for "
    "contracted routines and ranks tap candidates through "
    "filter_tap_targets(); runtime_worker._execute_ooda_goal records the "
    "verdict and _tap_verified_region refuses filtered targets; "
    "gameplay_suite taps are filtered the same way; deep_tally DeepScan "
    "gates the Speed tab on prove_deep_scan_speed(). Remaining: live "
    "proof on Antonio's PC (merged != proven)."
)

# routine -> destination scene + outcome/already-done label phrases.
CONTRACTS: dict[str, dict[str, Any]] = {
    "alliance": {"scene": "alliance",
                 "outcome": ["helped", "donated", "claimed", "task complete",
                             "gift claimed", "already helped", "already donated",
                             "nothing to claim", "all claimed", "all helped",
                             "help complete", "help all", "no help requests",
                             "successfully provided help",
                             "no pending help requests",
                             "alliance gift claimed"],
                 "already_done": ["already helped", "already donated",
                                  "nothing to claim", "all claimed", "all helped",
                                  "no pending help requests",
                                  "help complete"]},
    "alliance_tasks": {"scene": "alliance"},
    "alliance_hub": {"scene": "alliance"},
    "mail": {"scene": "mail",
             "outcome": ["claimed", "gold claimed", "no unread", "already claimed",
                         "nothing to claim", "all claimed", "no mail",
                         "inbox empty"],
             "already_done": ["no unread", "already claimed", "nothing to claim",
                              "all claimed", "no mail", "inbox empty"]},
    "base_rewards": {"scene": "mail",
                     "outcome": ["claimed", "gold claimed", "no unread",
                                 "already claimed", "nothing to claim", "all claimed",
                                 "no mail", "inbox empty"],
                     "already_done": ["no unread", "already claimed",
                                      "nothing to claim", "all claimed", "no mail",
                                      "inbox empty"]},
    "bag": {"scene": "bag", "outcome": ["used", "opened", "already"],
            "already_done": []},
    "deep_scan": {"scene": "bag", "outcome": [], "already_done": []},
    "snail": {"scene": "snail",
              "outcome": ["interacted", "fed", "collected", "already interacted",
                          "already done", "come back"],
              "already_done": ["already interacted", "already done", "come back"]},
    "peanut": {"scene": "peanut",
               "outcome": ["watered", "already watered", "already done", "come back"],
               "already_done": ["already watered", "already done", "come back"]},
    "daisy": {"scene": "daisy",
              "outcome": ["collected", "already collected", "already done", "come back"],
              "already_done": ["already collected", "already done", "come back"]},
    "building_upgrade": {"scene": "building_detail",
                         "outcome": ["upgrade started", "upgrading", "in progress",
                                     "already upgrading", "max level", "queued"],
                         "already_done": ["already upgrading", "max level"]},
    "building_upgrading": {"scene": "building_detail"},
    "commander_info": {"scene": "commander_info", "outcome": [], "already_done": []},
}
for _alias in ("alliance_tasks", "alliance_hub"):
    CONTRACTS[_alias].update({k: CONTRACTS["alliance"][k]
                              for k in ("outcome", "already_done")})
CONTRACTS["building_upgrading"].update(
    {k: CONTRACTS["building_upgrade"][k] for k in ("outcome", "already_done")})

_DRAWER_ANCHORS = ("manage characters", "construction queue", "building list")
_FORBIDDEN_TARGET_RE = re.compile(
    r"\b(train now|heal now|instant|speed up now|buy now|top up)\b")
# Exact queue-indicator labels are never tap targets: the left-rail
# building/construction queue opens the queue panel, not a drawer, and
# Train Ants tapping it closed the game on recovery (Beard, 2026-12-25).
# Exact "Train" (green timer) and "Build" (drawer) stay allowed.
_FORBIDDEN_EXACT_TARGETS = frozenset({
    "queue", "building queue", "construction queue", "build queue",
    "exit game", "quit game",
})
_DURATION = r"\d+\s*(?:min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)"
_SPEED_ROW_RE = re.compile(
    rf"\b({_DURATION})\b.*"
    r"\b(speedup|speed up|construction|research|healing|training|general)\b|"
    rf"\b(speedup|speed up)\b.*\b({_DURATION})\b|"
    # Resource and Speed Tally rows: "Generic Speed 1d 2hrs",
    # "Building Speed 1d", ... (the DeepScan Speed tab's own rows).
    rf"\b(generic|building|research|training|heal|healing) speed\b[^0-9]*"
    rf"\b({_DURATION})\b")


def _normal(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _labels(observation: dict[str, Any] | None) -> list[str]:
    return [e["label"] for e in extract_evidences(observation)]


def _has_phrase(labels: list[str], phrases: list[str]) -> list[str]:
    found = []
    for phrase in phrases:
        if any(re.search(rf"(?:^| ){re.escape(phrase)}(?: |$)", label)
               for label in labels):
            found.append(phrase)
    return found


def _stale(observation: dict[str, Any] | None, run_id: Any) -> bool:
    if run_id is None or not observation:
        return False
    seen = observation.get("run_id")
    return seen is not None and seen != run_id


def prove_entry(routine: str, observation: dict[str, Any] | None,
                *, run_id: Any = None) -> dict[str, Any]:
    """Entry proven only by the arbiter naming the destination from >=2
    distinct current-frame evidences."""
    contract = CONTRACTS.get(_normal(routine).replace(" ", "_"))
    if contract is None:
        return {"proven": False, "code": "unknown_routine_contract", "scene": "unknown"}
    if _stale(observation, run_id):
        return {"proven": False, "code": "stale_frame_evidence", "scene": "unknown"}
    verdict = arbitrate_scene(observation)
    expected = contract["scene"]
    if verdict["scene"] == "commander_info" and expected != "commander_info":
        code = "wrong_destination_commander_info"
    elif verdict["scene"] != expected:
        code = "destination_not_proven"
    else:
        code = "entry_proven"
    return {"proven": verdict["scene"] == expected and len(verdict["evidences"]) >= 2,
            "code": code, "expected_scene": expected, **verdict}


def prove_exit(observation: dict[str, Any] | None, *, run_id: Any = None) -> dict[str, Any]:
    """Exit = nest anchors on this frame AND not drawer/commander/modal."""
    if _stale(observation, run_id):
        return {"proven": False, "code": "stale_frame_evidence", "scene": "unknown"}
    verdict = arbitrate_scene(observation)
    labels = _labels(observation)
    drawer = _has_phrase(labels, list(_DRAWER_ANCHORS))
    blocked = verdict["scene"] in {"left_drawer_open", "commander_info",
                                    "modal_dialog", "reconnect_or_loading",
                                    "alliance_member_log"} or bool(drawer)
    proven = verdict["scene"] == "nest_overview" and not blocked \
        and len(verdict["evidences"]) >= 2
    return {"proven": proven,
            "code": "exit_proven" if proven else "return_to_nest_not_proven",
            "drawer_anchors": drawer, **verdict}


def prove_deep_scan_speed(observation: dict[str, Any] | None) -> dict[str, Any]:
    """DeepScan Speed proof: gold/selected Speed tab OR >=2 parsed speed
    rows.  The word "Speed" as a title alone proves nothing (2026-12-24)."""
    obs = observation or {}
    gold_tab = False
    rows: list[str] = []
    for region in obs.get("regions") or obs.get("items") or []:
        if not isinstance(region, dict):
            continue
        label = _normal(region.get("label") or region.get("text"))
        state = _normal(region.get("state") or region.get("color") or
                        ("selected" if region.get("selected") else ""))
        if label == "speed" and state in {"gold", "selected", "active", "highlighted"}:
            gold_tab = True
        rows.extend(m.group(0) for m in _SPEED_ROW_RE.finditer(label))
    for label in _labels(obs):
        # Screen text is one label holding every row; count row matches,
        # not labels, so a full tally proves itself and a title cannot.
        for match in _SPEED_ROW_RE.finditer(label):
            if match.group(0) not in rows:
                rows.append(match.group(0))
    proven = gold_tab or len(rows) >= 2
    return {"proven": proven, "gold_tab": gold_tab, "parsed_speed_rows": rows,
            "code": "deep_scan_speed_proven" if proven
                    else "deep_scan_speed_not_proven"}


def filter_tap_targets(candidates: list[dict[str, Any]] | None,
                       *, allow_commander: bool = False) -> list[dict[str, Any]]:
    """Drop targets that must never be tapped: notification badges, Train
    Now / diamond-instant buttons, and the commander avatar corner (unless
    deliberately opening Commander Info).  Shield targets always pass --
    shielding is never gated."""
    kept = []
    for cand in candidates or []:
        if not isinstance(cand, dict):
            continue
        label = _normal(cand.get("label") or cand.get("text"))
        if "shield" in label:
            kept.append(cand)  # shielding is never gated
            continue
        source = _normal(cand.get("source")).replace(" ", "_")
        if source in {"notification_badge", "badge", "red_dot"}:
            continue
        if source == "spatial_landmark" and (
                not label or label.isdigit()
                or "badge" in label or "red dot" in label):
            continue
        if _FORBIDDEN_TARGET_RE.search(label):
            continue
        if label in _FORBIDDEN_EXACT_TARGETS:
            continue
        if not allow_commander:
            x, y = cand.get("x_pct"), cand.get("y_pct")
            try:
                if x is not None and y is not None and float(x) < 0.20 and float(y) < 0.20:
                    continue
            except (TypeError, ValueError):
                pass
        kept.append(cand)
    return kept


def ooda_success(current: dict[str, Any] | None, goal_phrases: list[str],
                 *, history: list[dict[str, Any]] | None = None,
                 step_limit_reached: bool = False) -> dict[str, Any]:
    """OODA success from current-frame evidence only.  History is accepted
    so callers can pass it, and deliberately never counted."""
    if step_limit_reached:
        return {"success": False, "code": "step_limit_reached"}
    found = _has_phrase(_labels(current), [_normal(p) for p in goal_phrases])
    return {"success": bool(found),
            "code": "goal_proven_current_frame" if found else "goal_not_proven",
            "evidences": found}


def evaluate_routine(routine: str, *, entry: dict[str, Any] | None = None,
                     outcome: dict[str, Any] | None = None,
                     exit_frame: dict[str, Any] | None = None,
                     step_limit_reached: bool = False,
                     history: list[dict[str, Any]] | None = None,
                     run_id: Any = None) -> dict[str, Any]:
    """Full contract verdict.  ``history`` never contributes evidence."""
    key = _normal(routine).replace(" ", "_")
    contract = CONTRACTS.get(key)
    base = {"routine": key, "success": False, "status": "FAILURE"}
    if step_limit_reached:
        return {**base, "code": "step_limit_reached"}
    if contract is None:
        return {**base, "code": "unknown_routine_contract"}
    if key == "deep_scan":
        proof = prove_deep_scan_speed(outcome or entry)
        exit_proof = prove_exit(exit_frame, run_id=run_id) if exit_frame else None
        ok = proof["proven"] and (exit_proof is None or exit_proof["proven"])
        return {**base, "success": ok, "status": "SUCCESS" if ok else "FAILURE",
                "code": proof["code"] if not proof["proven"] else
                        ("success_proven" if ok else exit_proof["code"]),
                "deep_scan": proof, "exit": exit_proof}
    entry_proof = prove_entry(key, entry, run_id=run_id) if entry else None
    outcome_frame = outcome or entry
    if _stale(outcome_frame, run_id):
        return {**base, "code": "stale_frame_evidence", "entry": entry_proof}
    labels = _labels(outcome_frame)
    already_done = _has_phrase(labels, contract.get("already_done") or [])
    # "already collected" must not also count as the bare outcome "collected".
    outcome_found = [p for p in _has_phrase(labels, contract.get("outcome") or [])
                     if p in already_done or
                     not any(p != done and p in done for done in already_done)]
    # Outcome seen on the destination frame, or verified already-done there.
    destination_proven = bool(entry_proof and entry_proof["proven"]) or \
        prove_entry(key, outcome_frame, run_id=run_id)["proven"]
    if not destination_proven:
        code = (entry_proof or {}).get("code", "destination_not_proven")
        return {**base, "code": code, "entry": entry_proof}
    if not outcome_found:
        return {**base, "code": "outcome_not_proven", "entry": entry_proof}
    exit_proof = prove_exit(exit_frame, run_id=run_id) if exit_frame else None
    if exit_frame is not None and not exit_proof["proven"]:
        return {**base, "code": exit_proof["code"], "entry": entry_proof,
                "exit": exit_proof}
    return {**base, "success": True, "status": "SUCCESS",
            "code": "verified_noop" if already_done and
                    set(outcome_found) <= set(already_done) else "success_proven",
            "entry": entry_proof, "exit": exit_proof,
            "outcome_evidences": outcome_found}
