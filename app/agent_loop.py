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


@dataclass
class OODAResult:
    success: bool
    reason: str
    steps: int
    actions: list[dict[str, Any]] = field(default_factory=list)
    final_observation: dict[str, Any] | None = None


GOALS: dict[str, GoalSpec] = {
    "daily_login_rewards": GoalSpec(
        "Collect only free daily login rewards and return to the nest.",
        ("login gift", "login box", "daily", "gift center", "ladybug", "claim", "free"),
        ("login box", "claim", "nest_hud"),
        surface_signals=("gift center", "login gift", "login box"),
    ),
    "base_rewards": GoalSpec(
        "Collect safe free mailbox rewards and return to the nest.",
        ("mail", "inbox", "claim", "collect", "free", "receive"),
        ("mail", "claim", "nest_hud"),
        surface_signals=("mail", "inbox"),
    ),
    "quest_rewards": GoalSpec(
        "Collect safe free quest rewards and return to the nest.",
        ("quests", "quest", "claim", "collect", "free", "milestone"),
        ("quest", "claim", "nest_hud"),
        surface_signals=("quest", "milestone"),
    ),
    "rank_rewards": GoalSpec(
        "Collect safe free ranking/event rewards and return to the nest.",
        ("events", "rank", "ranking", "reward", "claim", "collect", "free"),
        ("rank", "claim", "nest_hud"),
        surface_signals=("rank", "ranking"),
    ),
    "alliance_tasks": GoalSpec(
        "Collect safe free alliance help/rewards and return to the nest.",
        ("alliance", "help", "claim", "collect", "free", "gift"),
        ("alliance", "help", "nest_hud"),
        surface_signals=("alliance", "gift level"),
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
    if any(x in text for x in ("world map", "march", "coordinates")):
        return "world_map"
    if any(x in text for x in ("confirm", "cancel", "purchase", "are you sure")):
        return "popup_modal"
    if any(x in text for x in ("mail", "quest", "alliance", "gift", "ranking", "login")):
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


def rank_candidates(
    observation: dict[str, Any],
    goal: GoalSpec,
    tried_coords: set[tuple[int, int]],
    *,
    allow_back: bool = False,
) -> list[dict[str, Any]]:
    """Rank all visible safe candidates, highest score first."""
    text = str(observation.get("text") or "")
    scored = []
    targets = tuple(x.casefold() for x in goal.target_signals)
    for item in _candidate_pool(observation):
        label = str(item.get("label") or "")
        evidence = " ".join((label, str(item.get("ocr_text") or "")))
        point = _center(item)
        if point is None or point in tried_coords:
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
        badge = item.get("source") == "spatial_landmark"
        matches = [signal for signal in targets if signal in evidence.casefold()]
        if back:
            continue
        if not back and not (claim or badge or matches):
            continue
        score = 20 * len(matches) + (45 if claim else 0) + (24 if badge else 0)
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
) -> OODAResult:
    """Run bounded OODA cycles; each action is followed by a fresh observation."""
    limit = max(1, min(MAX_STEPS, int(max_steps or goal.max_steps)))
    tried: set[tuple[int, int]] = set()
    actions: list[dict[str, Any]] = []
    observation = observe()
    scroll_used = False
    progress = False
    checked_goal_surface = False
    nonclaim_submenu_taps = 0
    tried_nonclaim_labels: set[str] = set()
    android_backs = 0
    evidence = str(observation.get("text") or "").casefold()

    def is_claimable(candidate: dict[str, Any]) -> bool:
        return bool(CLAIM_RE.search(str(candidate.get("label") or "")))

    def goal_complete(current: dict[str, Any]) -> bool:
        state_now = classify_screen(current)
        combined = evidence + " " + str(current.get("text") or "").casefold()
        for criterion in goal.success_criteria:
            token = str(criterion).casefold()
            if token == "nest_hud":
                if state_now != "nest_hud":
                    return False
            elif token not in combined:
                return False
        return state_now == "nest_hud" and progress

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
        candidates = rank_candidates(
            observation, goal, tried,
            allow_back=(state == "sub_menu"),
        )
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
                return OODAResult(True, "already_done_no_claimable",
                                  step, actions, observation)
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
            if state in {"sub_menu", "unknown"}:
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
            success = goal_complete(observation)
            return OODAResult(success, "goal_progress_verified" if success else "no_safe_untried_action", step, actions, observation)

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
        actions.append({
            "action": "tap", "label": str(chosen.get("label") or ""),
            "point": point, "source": chosen.get("source"), "verified": bool(changed),
        })
        evidence += " " + str(chosen.get("label") or "").casefold() + " " + str(after.get("text") or "").casefold()
        if changed:
            progress = True
            observation = after
        else:
            observation = after  # refresh even when the frame did not change

    # Exhausting the step budget is a failure even if we happen to be
    # back on the nest: Base Rewards looped 12 badge taps and reported
    # SUCCESS step_limit_reached in the 2026-12-24 bundle.
    return OODAResult(False, "step_limit_reached", limit, actions, observation)
