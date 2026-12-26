"""Bounded Observe–Plan–Act–Verify loop for safe, goal-driven game navigation.

The loop is deliberately policy-agnostic: callers provide fresh observations and
verified action adapters. It never issues raw device commands and never retries a
coordinate after a failed/no-progress action.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable

MAX_STEPS = 12
PAID_RE = re.compile(
    r"(?:\$|\b(?:buy|purchase|top\s?up|recharge|diamond(?:s)?|gem(?:s)?|"
    r"premium|paid|vip\s+offer|pack|bundle|cash)\b)", re.I,
)
CLAIM_RE = re.compile(r"\b(?:claim|collect|free|help|receive|take|redeem)\b", re.I)
BACK_RE = re.compile(r"^(?:back|close|exit|x|←|‹|<)$", re.I)


@dataclass(frozen=True)
class GoalSpec:
    goal_description: str
    target_signals: tuple[str, ...]
    success_criteria: tuple[str, ...]
    max_steps: int = MAX_STEPS
    # Text that proves THIS goal's surface was actually checked.  Any
    # sub-menu (e.g. Commander Info) must not count as already-done.
    surface_signals: tuple[str, ...] = ()
    # Destination-proof contract key (app.destination_proof.CONTRACTS).
    # Contracted routines may report SUCCESS only through evaluate_routine.
    routine_key: str = ""


@dataclass
class OODAResult:
    success: bool
    reason: str
    steps: int
    actions: list[dict[str, Any]] = field(default_factory=list)
    final_observation: dict[str, Any] | None = None
    destination_proof: dict[str, Any] | None = None
    teach_advisory: dict[str, Any] | None = None
    macro_gate: dict[str, Any] | None = None


GOALS: dict[str, GoalSpec] = {
    "daily_login_rewards": GoalSpec(
        "Collect only free daily login rewards and return to the nest.",
        ("login gift", "login box", "daily", "gift center", "ladybug", "claim", "free"),
        ("login box", "claim", "nest_hud"),
        surface_signals=("gift center", "login gift", "login box"),
        routine_key="daily_login_rewards",
    ),
    "base_rewards": GoalSpec(
        "Collect safe free mailbox rewards and return to the nest.",
        ("mail", "inbox", "claim", "collect", "free", "receive"),
        ("mail", "claim", "nest_hud"),
        surface_signals=("mail", "inbox"),
        routine_key="base_rewards",
    ),
    "quest_rewards": GoalSpec(
        "Collect safe free quest rewards and return to the nest.",
        ("quests", "quest", "claim", "collect", "free", "milestone"),
        ("quest", "claim", "nest_hud"),
        surface_signals=("quest", "milestone"),
        routine_key="quest_rewards",
    ),
    "rank_rewards": GoalSpec(
        "Collect safe free ranking/event rewards and return to the nest.",
        ("events", "rank", "ranking", "reward", "claim", "collect", "free"),
        ("rank", "claim", "nest_hud"),
        surface_signals=("rank", "ranking"),
        routine_key="rank_rewards",
    ),
    "alliance_tasks": GoalSpec(
        "Collect safe free alliance help/rewards and return to the nest.",
        # Exact help/gift phrases rank above the bare Alliance tile, but
        # the bare tile/surface must stay: dropping it meant the Alliance
        # hub was never entered or checked, so destination proof could
        # not fail closed with its named code (CI, 2026-12-24). Alliance
        # Tech / territory stay as donate-path signals (#221), ranked
        # below exact help/gift so help is never shadowed by the tile.
        ("alliance help", "help all", "alliance gift", "alliance tech",
         "help", "claim", "collect", "free", "gift", "alliance"),
        ("alliance", "help", "nest_hud"),
        surface_signals=("alliance help", "help all", "gift level",
                         "alliance gift", "territory", "alliance"),
        routine_key="alliance_tasks",
    ),
}


def goal_for(routine_key: str) -> GoalSpec:
    """Return a declarative goal; unknown routines receive a conservative generic goal."""
    return GOALS.get(
        str(routine_key),
        GoalSpec(
            f"Complete the safe, free objective for {routine_key}.",
            ("claim", "collect", "free", "help", "receive"),
            ("success", "complete", "nest_hud"),
            routine_key=str(routine_key),
        ),
    )


def classify_screen(observation: dict[str, Any]) -> str:
    """Normalize the existing verifier's screen classification."""
    # Honor explicit scene fields first: nest HUD bottom-nav text contains
    # Mail/Quest/Alliance, so text fallback misclassifies HUD as sub_menu.
    for key in ("scene", "screen_state"):
        value = str(observation.get(key) or "").casefold()
        if "nest" in value:
            return "nest_hud"
    try:
        from .vision_verifier import classify_screen_state
        value = classify_screen_state(observation)
        if isinstance(value, dict):
            value = value.get("screen_state") or value.get("scene") or value.get("state")
        state = str(value or "").casefold()
        if "nest" in state:
            return "nest_hud"
        if "world" in state or "map" in state:
            return "world_map"
        if any(word in state for word in ("popup", "modal", "dialog")):
            return "popup_modal"
        if state and state != "unknown":
            return "sub_menu"
    except Exception:
        pass
    text = str(observation.get("text") or "").casefold()
    if any(x in text for x in ("exit the game", "quit the game",
                               "would you like to exit",
                               "do you want to exit", "leave the game")):
        # Exit-game prompt: a modal to Cancel, never a screen to Back
        # out of (Back at HUD is what raised it).
        return "popup_modal"
    if any(x in text for x in ("world map", "march", "coordinates")):
        return "world_map"
    if any(x in text for x in ("confirm", "cancel", "purchase", "are you sure")):
        return "popup_modal"
    if any(x in text for x in ("mail", "quest", "alliance", "gift", "ranking", "login",
                               # Proven sub-menu title: stranded there,
                               # Android Back recovery is safe (not HUD).
                               "commander info")):
        return "sub_menu"
    # Never default an unrecognized screen to nest_hud: a stranded
    # Commander Info / promo menu then looked like home, so the loop
    # neither recovered nor entered the goal surface.
    return "unknown"


def _center(item: dict[str, Any]) -> tuple[int, int] | None:
    try:
        left, top = float(item["left"]), float(item["top"])
        width, height = float(item["width"]), float(item["height"])
        if width <= 0 or height <= 0:
            return None
        return round(left + width / 2), round(top + height / 2)
    except (KeyError, TypeError, ValueError):
        try:
            return round(float(item["x"])), round(float(item["y"]))
        except (KeyError, TypeError, ValueError):
            return None


def _candidate_pool(observation: dict[str, Any]) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    sources = [
        ("regions", "ocr"),
        ("raw_ocr_regions", "ocr_word"),
        ("universal_action_buttons", "action_button"),
        ("universal_badges", "notification_badge"),
        ("landmark_candidates", "spatial_landmark"),
        ("vlm_candidates", "vlm"),
    ]
    vision = observation.get("vision_intelligence") or {}
    vision_v4 = observation.get("vision_intelligence_v4") or {}
    sources.extend((
        (None, "vlm", vision.get("candidate_controls", [])),
        (None, "vlm", vision_v4.get("candidate_controls", [])),
    ))
    for entry in sources:
        key, source = entry[0], entry[1]
        rows = entry[2] if len(entry) > 2 else observation.get(key, []) or []
        for raw in rows or []:
            if not isinstance(raw, dict) or _center(raw) is None:
                continue
            item = dict(raw)
            item.setdefault("source", source)
            item.setdefault("label", item.get("ocr_text") or item.get("text") or source)
            pool.append(item)
    return pool


def _teach_boost(teach_advisory: dict[str, Any] | None, label: str) -> int:
    """Ranking hint from a Teach advisory query.  Advisory only: it can
    reorder candidates already corroborated on the current frame, never
    create a candidate or grant tap authority."""
    if not teach_advisory or teach_advisory.get("tap_authority"):
        return 0
    wanted = re.sub(r"[^a-z0-9]+", "", str(label or "").casefold())
    for cand in teach_advisory.get("candidates") or []:
        taught = re.sub(r"[^a-z0-9]+", "",
                        str(cand.get("label") or "").casefold())
        if taught and taught == wanted and cand.get("advisory_only"):
            return 15
    return 0


def rank_candidates(
    observation: dict[str, Any],
    goal: GoalSpec,
    tried_coords: set[tuple[int, int]],
    *,
    allow_back: bool = False,
    teach_advisory: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Rank all visible safe candidates, highest score first.

    Candidates first pass destination_proof.filter_tap_targets: badges,
    Train Now / diamond-instant buttons and the commander-avatar corner
    are never tap targets; shield targets always pass (never gated).
    """
    from .destination_proof import filter_tap_targets

    text = str(observation.get("text") or "")
    scored = []
    targets = tuple(x.casefold() for x in goal.target_signals)
    pool = _candidate_pool(observation)
    width = float(observation.get("width") or observation.get("screen_width") or 0)
    height = float(observation.get("height") or observation.get("screen_height") or 0)
    image = observation.get("image")
    if not width and image is not None:
        width = float(getattr(image, "width", 0) or 0)
        height = float(getattr(image, "height", 0) or 0)
    for item in pool:
        point = _center(item)
        if point is not None and width > 0 and height > 0 \
                and item.get("x_pct") is None:
            item["x_pct"] = point[0] / width
            item["y_pct"] = point[1] / height
    allow_commander = any("commander" in signal for signal in targets)
    pool = filter_tap_targets(pool, allow_commander=allow_commander)
    for item in pool:
        label = str(item.get("label") or "")
        evidence = " ".join((label, str(item.get("ocr_text") or "")))
        point = _center(item)
        # OCR jitter: same control re-read a few px away is still tried.
        if point is None or any(abs(point[0]-x) <= 24 and abs(point[1]-y) <= 24
                                for x, y in tried_coords):
            continue
        if PAID_RE.search(evidence) or PAID_RE.search(text):
            # A global purchase prompt blocks actions only when it is the active
            # modal; otherwise reject this candidate based on its own evidence.
            if PAID_RE.search(evidence):
                continue
        if item.get("cost_safe") is False or item.get("tap_approved") is False:
            continue
        if item.get("enabled") is False or item.get("disabled") is True:
            continue
        back = bool(BACK_RE.fullmatch(label.strip()))
        claim = bool(CLAIM_RE.search(evidence))
        # Red dots mark *something* nearby, not a claim button: tapping the
        # badge corner looped Base Rewards through battle reports (bundle
        # 2026-12-24). Badges are evidence, never tap targets.
        if item.get("source") == "notification_badge":
            continue
        # Spatial landmarks are badge-adjacent evidence, never a reason to
        # tap by themselves (Base Rewards badge loop, 2026-12-24).
        matches = [signal for signal in targets if signal in evidence.casefold()]
        if back:
            continue
        if not (claim or matches):
            continue
        score = 20 * len(matches) + (45 if claim else 0)
        score += _teach_boost(teach_advisory, label)
        score += min(20, float(item.get("confidence") or item.get("score") or 0) / 5)
        if item.get("tap_approved") and item.get("cost_safe"):
            score += 12
        if back:
            score = 1
        item["_point"] = point
        item["_score"] = score
        scored.append(item)
    return sorted(scored, key=lambda item: (-item["_score"], item["_point"][1], item["_point"][0]))


def run_ooda(
    goal: GoalSpec,
    *,
    observe: Callable[[], dict[str, Any]],
    act: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    scroll: Callable[[dict[str, Any]], dict[str, Any] | None],
    back: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    stop_requested: Callable[[], bool] = lambda: False,
    max_steps: int | None = None,
    teach_query: Callable[[str, list[str]], dict[str, Any] | None] | None = None,
) -> OODAResult:
    """Run bounded OODA cycles; each action is followed by a fresh observation.

    Contracted routines (destination_proof.CONTRACTS) report SUCCESS only
    when evaluate_routine proves entry + outcome/already-done + exit on
    current-run frames; step_limit_reached is always failure.  Teach
    anchors are queried advisory-only in the navigation path: they may
    reorder OCR-corroborated candidates, never create a tap target.
    """
    limit = max(1, min(MAX_STEPS, int(max_steps or goal.max_steps)))
    tried: set[tuple[int, int]] = set()
    actions: list[dict[str, Any]] = []
    observation = observe()
    scroll_used = False
    progress = False
    checked_goal_surface = False
    nonclaim_submenu_taps = 0
    tried_nonclaim_labels: set[str] = set()
    no_progress_labels: set[str] = set()
    android_backs = 0
    entry_frame: dict[str, Any] | None = None
    outcome_frame: dict[str, Any] | None = None
    teach_advisory: dict[str, Any] | None = None

    def is_claimable(candidate: dict[str, Any]) -> bool:
        return bool(CLAIM_RE.search(str(candidate.get("label") or "")))

    def goal_complete(current: dict[str, Any]) -> bool:
        # Current-frame evidence only (destination_proof.ooda_success):
        # history from earlier frames never counts toward success.
        from .destination_proof import CONTRACTS, ooda_success

        if classify_screen(current) != "nest_hud" or not progress:
            return False

        if goal.routine_key in CONTRACTS:
            return True  # evaluate_routine gate in gated_success decides
        phrases = [str(c) for c in goal.success_criteria
                   if str(c).casefold() != "nest_hud"]
        if not phrases:
            return True
        # Outcome phrases may live on the destination frame checked this
        # run; the exit frame alone (nest chrome) proves no outcome.
        frame = outcome_frame or current
        return ooda_success(frame, phrases)["success"] or \
            ooda_success(current, phrases)["success"]

    def destination_gate(exit_frame: dict[str, Any]) -> dict[str, Any] | None:
        """evaluate_routine verdict for contracted routines, else None."""
        from .destination_proof import CONTRACTS, evaluate_routine

        if goal.routine_key not in CONTRACTS:
            return None
        return evaluate_routine(
            goal.routine_key, entry=entry_frame,
            outcome=outcome_frame or entry_frame, exit_frame=exit_frame)

    def gated_success(reason: str, step: int,
                      exit_frame: dict[str, Any]) -> OODAResult:
        verdict = destination_gate(exit_frame)
        if verdict is not None and not verdict["success"]:
            return OODAResult(
                False, f"destination_proof:{verdict['code']}", step, actions,
                exit_frame, destination_proof=verdict,
                teach_advisory=teach_advisory)
        # Deterministic macro + 3-clean-replay gate: record this run's
        # tap sequence; promotion needs 3 consecutive clean replays of
        # the same hash, zero spend. Gate never changes success itself.
        macro_gate = None
        try:
            from .macro_replay_gate import ReplayGate, validate_macro
            width = float(exit_frame.get("width") or exit_frame.get("screen_width") or 0)
            height = float(exit_frame.get("height") or exit_frame.get("screen_height") or 0)
            steps = [{"label": a.get("label"), "x_pct": a["point"][0] / width,
                      "y_pct": a["point"][1] / height, "expected": reason}
                     for a in actions if a.get("action") == "tap" and a.get("point")
                     and width > 0 and height > 0]
            macro = validate_macro(goal.routine_key or "routine", steps)
            if macro["valid"]:
                gate = getattr(run_ooda, "_replay_gate", None)
                if gate is None:
                    gate = run_ooda._replay_gate = ReplayGate()
                macro_gate = gate.record_run(
                    goal.routine_key or "routine", macro["macro_hash"],
                    success=True,
                    destination_proven=verdict is None or bool(verdict.get("success")),
                    spend=0)
            else:
                macro_gate = macro
        except Exception:
            macro_gate = None
        return OODAResult(True, reason, step, actions, exit_frame,
                          destination_proof=verdict,
                          teach_advisory=teach_advisory, macro_gate=macro_gate)

    for step in range(limit):
        if stop_requested():
            return OODAResult(False, "stopped_by_operator", step, actions, observation)
        state = classify_screen(observation)
        text = str(observation.get("text") or "").casefold()
        if state == "popup_modal" and PAID_RE.search(text):
            return OODAResult(False, "paid_or_purchase_modal_blocked", step, actions, observation)

        if state == "sub_menu":
            # Only this goal's own surface counts as checked.  A stranded
            # neighbouring menu (Commander Info, a promo, ...) previously
            # set this flag, so backing out claimed already-done without
            # ever looking at the goal surface.
            surface = goal.surface_signals or tuple(
                signal for signal in goal.target_signals
                if signal.casefold() not in {
                    "claim", "collect", "free", "help", "receive", "daily"})
            normalized_text = re.sub(r"\s+", " ", text)
            if any(signal.casefold() in normalized_text for signal in surface):
                checked_goal_surface = True
                if entry_frame is None:
                    entry_frame = observation
                outcome_frame = observation
        if teach_query is not None and state != "unknown":
            # Advisory Teach query in the navigation path: hint only,
            # corroborated candidates keep their OCR coordinates.
            try:
                ocr_labels = [str(r.get("label") or r.get("text") or "")
                              for r in observation.get("regions") or []
                              if isinstance(r, dict)]
                teach_advisory = teach_query(
                    goal.target_signals[0] if goal.target_signals else "",
                    ocr_labels)
            except Exception:
                teach_advisory = None
        candidates = [c for c in rank_candidates(
            observation, goal, tried,
            allow_back=(state == "sub_menu"),
            teach_advisory=teach_advisory,
        ) if re.sub(r"\s+", " ", str(c.get("label") or "").casefold()).strip()
            not in no_progress_labels]
        # Help All is once per run: after helping it stays gold under
        # "There are no pending help requests.", and toast/timer
        # fingerprint changes re-armed the same tap for a 12-step
        # repeat loop (Alliance Tasks, Beard of Oz 2026-12-25).
        if any(str(a.get("label") or "").casefold() == "help all"
               for a in actions) or "no pending help requests" in text:
            candidates = [
                c for c in candidates
                if str(c.get("label") or "").casefold() != "help all"]
        if state == "unknown":
            candidates = []  # fail closed: recover, never tap unknown UI
        if state == "sub_menu":
            # Signal-only labels (tab/header names) are navigation, not
            # progress: never tap the same one twice, and cap them.  Each
            # tap is a full verified-tap vision cycle and can strand the
            # routine in a neighbouring menu.
            candidates = [
                c for c in candidates
                if is_claimable(c)
                or (nonclaim_submenu_taps < 2
                    and re.sub(r"\s+", " ", str(c.get("label") or "")
                               .casefold()).strip()
                    not in tried_nonclaim_labels)
            ]
        # Already-done is success, not a transient failure: dailies claimed
        # manually leave nothing claimable. Once the goal surface has been
        # checked and we are back on the nest HUD with no claim candidate,
        # finish as a verified no-op instead of re-entering the menu or
        # retrying for hours. Claim candidates still take priority above.
        if state == "nest_hud" and checked_goal_surface:
            if not any(is_claimable(c) for c in candidates):
                return gated_success("already_done_no_claimable",
                                     step, observation)
        # In a sub-menu with nothing claimable visible, scroll once to
        # look below the fold BEFORE tapping signal-only labels.
        if (state == "sub_menu" and not scroll_used
                and not any(is_claimable(c) for c in candidates)):
            moved = scroll(observation)
            scroll_used = True
            if moved is not None and moved.get("fingerprint") != observation.get("fingerprint"):
                observation = moved
                progress = True
                continue
        if not candidates:
            # Back recovery only from a proven sub-menu.  At nest HUD or
            # an unknown scene Android Back raises "Would you like to
            # exit the game?" (Beard of Oz 2026-12-25), and a labeled
            # Back/Exit tap on an unclassified frame is equally unsafe:
            # fail closed with a named code instead.
            if state == "sub_menu":
                backs = [
                    item for item in _candidate_pool(observation)
                    if BACK_RE.fullmatch(str(item.get("label") or "").strip())
                    and _center(item) not in tried
                    and not PAID_RE.search(str(item.get("ocr_text") or ""))
                ]
                if backs:
                    chosen = sorted(backs, key=lambda x: (_center(x)[1], _center(x)[0]))[0]
                    point = _center(chosen)
                    tried.add(point)
                    after = back(observation, chosen)
                    actions.append({"action": "back", "point": point, "verified": after is not None})
                    if after is not None:
                        observation = after
                        continue
                elif android_backs < 2:
                    # Stranded with no OCR Back/Close: Android Back is the
                    # established recovery (popup interrupter, traceback);
                    # it taps no guessed coordinate.  The caller maps the
                    # synthetic label to the keyevent and re-captures, so
                    # the next cycle decides from fresh evidence (enter
                    # the goal from nest, or already-done if checked).
                    android_backs += 1
                    after = back(observation, {"label": "Android Back",
                                                "source": "android_back"})
                    actions.append({"action": "back", "label": "Android Back",
                                    "verified": after is not None})
                    if isinstance(after, dict):
                        observation = after
                        continue
            if goal_complete(observation):
                return gated_success("goal_progress_verified", step, observation)
            observed = ", ".join(
                str(r.get("label") or r.get("text") or "")
                for r in (observation.get("regions") or [])[:10]
                if isinstance(r, dict) and (r.get("label") or r.get("text")))
            code = (f"{goal.routine_key}_no_safe_untried_action"
                    if goal.routine_key else "no_safe_untried_action")
            return OODAResult(
                False,
                f"[{code}] expected a safe {goal.goal_description} control; "
                f"observed scene={state} labels=[{observed}]; no blind tap issued",
                step, actions, observation, teach_advisory=teach_advisory)

        chosen = candidates[0]
        if state == "sub_menu" and not is_claimable(chosen):
            nonclaim_submenu_taps += 1
            tried_nonclaim_labels.add(
                re.sub(r"\s+", " ", str(chosen.get("label") or "")
                       .casefold()).strip())
        point = chosen["_point"]
        tried.add(point)
        before_fingerprint = observation.get("fingerprint")
        try:
            after = act(observation, chosen)
        except Exception as exc:
            actions.append({"action": "tap", "point": point, "verified": False, "error": str(exc)[:180]})
            # A failed coordinate is permanently excluded for this run.
            continue
        if not isinstance(after, dict):
            actions.append({"action": "tap", "point": point, "verified": False})
            continue
        changed = after.get("fingerprint") != before_fingerprint
        if changed:
            # Progress was made: the same control may legitimately claim
            # again at (nearly) the same spot, e.g. the next mail reward.
            # The OCR-jitter tried exclusion guards no-progress retries,
            # not proven-progress repeats; keeping it here stopped the
            # loop after one claim and broke step-limit failure semantics.
            tried.discard(point)
        else:
            no_progress_labels.add(re.sub(
                r"\s+", " ", str(chosen.get("label") or "").casefold()).strip())
        actions.append({
            "action": "tap", "label": str(chosen.get("label") or ""),
            "point": point, "source": chosen.get("source"), "verified": bool(changed),
        })
        if classify_screen(after) == "sub_menu":
            outcome_frame = after
        if changed:
            progress = True
            observation = after
        else:
            observation = after  # refresh even when the frame did not change

    # Exhausting the step budget is a failure even if we happen to be
    # back on the nest: Base Rewards looped 12 badge taps and reported
    # SUCCESS step_limit_reached in the 2026-12-24 bundle.
    return OODAResult(False, "step_limit_reached", limit, actions, observation)
