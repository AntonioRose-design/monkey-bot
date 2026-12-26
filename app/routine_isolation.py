"""Routine isolation: verified Nest HUD in, verified Nest HUD out (Beard).

Live failure 2026-12-25: the Alliance routine opened the alliance
member-login screen, failed there, and every following routine started
on that stranded screen and failed in turn.  Flyer routines
(mail / alliance_support / daily_quests / auto_shield_defense) had no
HUD preflight at all, and no routine path recovered after a failure, so
one stranded screen cascaded through the whole queue.

Contract enforced here, around every routine:

* A routine body runs only after the Nest HUD is proven on a fresh
  frame (bottom-nav anchors / fast HUD proof, no overlay veto).
* After a routine finishes -- success, reported failure, or exception --
  the screen is recovered to the verified Nest HUD before the next
  routine can start, so no routine inherits a stranded screen.
* Recovery actions are fail-closed and spend-free:
    - exit-game prompt  -> tap the one exact ``Cancel`` control only
      (never OK / Confirm / Exit, never Back);
    - confirm dialog    -> exact ``Cancel`` only;
    - proven modal / drawer / known destination screen (including the
      alliance member-login screen, proven by alliance + member +
      login evidence) -> one Android Back, then a fresh capture;
    - announcement / reward popup -> the popup policy's exact
      Close / Tap-to-continue control only;
    - reconnect / loading -> wait and recapture, no tap;
    - unknown screen, system dialog, or an unproven Cancel -> park
      with a named ``[routine_isolation_*]`` code and zero taps.
  Back is never pressed on the Nest HUD or on an unknown screen: Back
  at the HUD raises the exit-game prompt, and Back on an unknown frame
  can do the same.  Every action is followed by a fresh capture and a
  reclassification; a repeated frame parks instead of looping.

Pure decision logic plus an injected-I/O loop: no ADB, no emulator, no
file I/O here.  The runtime executor owns capture / tap / Back.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from .perception import normal_label, normalize_confidence
from .popup_interrupter import (
    CONFIRM,
    NONE,
    RECONNECT,
    SYSTEM,
    classify_popup,
    decide_popup,
)
from .scene_arbiter import arbitrate_scene

# Actions the recovery loop may take.
ACTION_NONE = "none"            # already on the verified Nest HUD
ACTION_EXACT_CANCEL = "exact_cancel"
ACTION_TAP_CONTROL = "tap_control"   # exact popup-policy dismissal control
ACTION_BACK = "back"            # one Android Back from a proven screen
ACTION_WAIT = "wait"            # recapture only, zero taps
ACTION_PARK = "park"            # named failure, zero (further) taps

MAX_RECOVERY_ACTIONS = 6
MAX_UNKNOWN_WAITS = 3

_MODAL_SCENES = {
    "modal_dialog", "monetization_overlay", "reward_popup", "popup",
    "popup_dialog", "modal_open",
}
_DRAWER_SCENES = {"left_drawer_open", "gift_center"}
# Destination scenes a routine can legitimately be stranded on.  Back is
# allowed only when the scene is one of these *and* OCR evidence backs
# it (arbiter proof or a matching anchor phrase), never on a bare guess.
_KNOWN_SCENES = {
    "alliance", "alliance_hub", "alliance_shop", "alliance_tasks",
    "mail", "bag", "snail", "peanut", "daisy", "commander_info",
    "building_detail", "building_hub", "daily_quest", "quest_menu",
    "quest_rewards", "arena_hub", "world_map", "hatchery",
    "research_lab", "scout_post", "event_center", "gift_center",
}
_HUD_MARKERS = {"quests", "bag", "mail", "alliance", "more", "queen"}
_HUD_VETO_PHRASES = (
    "settings", "manage char", "alliance tech", "alliance help",
    "alliance gifts", "alliance shop", "gift center", "commander info",
    "resource and speed", "daily quest", "member login", "last login",
    "member log", "no logs",
)
_DRAWER_PHRASES = (
    "manage characters", "manage char", "construction queue",
    "building list",
)
_LOGIN_PHRASES = (
    "last login", "member login", "login time", "logged in",
    "login status",
)


class RoutineIsolationError(RuntimeError):
    """Named isolation failure: HUD could not be proven/recovered."""

    def __init__(self, code: str, screen: str, observed: str,
                 actions: list[dict] | None = None):
        self.code = code
        self.screen = screen
        self.actions = list(actions or [])
        super().__init__(
            f"[{code}] Nest HUD was not verified (screen={screen}; "
            f"observed {observed}). No unsafe tap was issued and no "
            "spend control was touched; the routine did not start on a "
            "stranded screen."
        )


def _labels(inspection: dict) -> list[str]:
    return [
        str(item.get("label") or item.get("text") or "")
        for item in inspection.get("regions") or []
        if isinstance(item, dict) and (item.get("label") or item.get("text"))
    ]


def _text(inspection: dict) -> str:
    parts = [str(inspection.get("text") or ""), *_labels(inspection)]
    for line in inspection.get("lines") or []:
        if isinstance(line, dict):
            parts.append(str(line.get("text") or ""))
    return " ".join(parts).casefold()


def _tokens(text: str) -> set[str]:
    tokens = {t for t in re.split(r"[^a-z0-9]+", text) if t}
    if "quest" in tokens:
        tokens.add("quests")
    return tokens


def _scene(inspection: dict) -> str:
    v4 = inspection.get("vision_intelligence_v4") or {}
    scene = str(v4.get("scene") or inspection.get("scene") or "unknown")
    scene = scene.casefold().strip()
    if scene == "unknown":
        legacy = inspection.get("vision_intelligence") or {}
        if str(legacy.get("screen_state") or "").casefold() == "nest_hud":
            return "nest_overview"
    return scene


def _observed(inspection: dict) -> str:
    labels = _labels(inspection)
    return "OCR: " + (", ".join(labels[:12]) if labels else "(empty)")


def _exact_control(inspection: dict, label: str) -> dict | None:
    """The one exact-label, high-confidence control, or None.

    Zero or multiple exact matches both return None: an unproven or
    ambiguous Cancel is never tapped.
    """
    matches = []
    for region in inspection.get("regions") or []:
        if not isinstance(region, dict):
            continue
        if normal_label(region.get("label")) != label:
            continue
        if normalize_confidence(region.get("confidence")) < 0.5:
            continue
        try:
            if float(region.get("width") or 0) <= 0 or \
                    float(region.get("height") or 0) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        matches.append(region)
    return matches[0] if len(matches) == 1 else None


def _is_member_login(text: str, tokens: set[str]) -> bool:
    """Alliance member-login screen, proven by three evidence groups.

    The alliance hub itself (Alliance Tech / Help / Gifts tiles) is not
    member-login, and the Daily Login gift flow (no alliance/member
    evidence) is not either.
    """
    # Log evidence 2026-12-25 22:40: the stranded frame read
    # "Member Log" / "No Logs" with a top-left back arrow, while
    # classifiers called it nest_overview / unknown.  The Member Log
    # title itself is a proven known screen -- UNLESS hub tiles are
    # present: "Member Log" is also a tile ON the Alliance hub
    # (manual capture step09: Territory / Gift Level / War / Tech /
    # Treasury / Event / Member / Applications / Member Log), and
    # reading the hub as member-login Backed out of every Alliance
    # Hub entry and looped the routine to failure (Oz 0/4).
    hub_tiles = sum(phrase in text for phrase in (
        "alliance territory", "gift level", "alliance war",
        "alliance tech", "alliance treasury", "alliance event",
        "alliance shop", "alliance help", "applications"))
    if hub_tiles >= 2:
        return False
    if "member log" in text or "no logs" in text and "member" in tokens:
        return True
    alliance = "alliance" in tokens
    member = bool(tokens & {"member", "members"})
    login = any(phrase in text for phrase in _LOGIN_PHRASES) or (
        "login" in tokens and bool(tokens & {"online", "offline"}))
    return alliance and member and login


def _is_nest_hud(inspection: dict, text: str, tokens: set[str],
                 scene: str) -> bool:
    if scene in _MODAL_SCENES | _DRAWER_SCENES or scene == "system_dialog":
        return False
    if any(phrase in text for phrase in _HUD_VETO_PHRASES):
        return False
    if "settings" in tokens:
        return False
    markers = tokens & _HUD_MARKERS
    if scene in {"nest_overview", "nest_hud"}:
        # Fast-HUD / v4 nest proof plus at least one bottom-nav marker,
        # so a stray scene guess on a sub-screen cannot pass.
        return len(markers) >= 1
    # OCR-only proof (fast capture has no v4 scene): two or more
    # bottom-nav markers, mirroring the character switcher's HUD proof.
    return len(markers) >= 2


def classify_recovery(inspection: dict) -> dict[str, Any]:
    """Classify one frame into screen + the single safe recovery action."""
    if not isinstance(inspection, dict):
        inspection = {}
    text = _text(inspection)
    tokens = _tokens(text)
    scene = _scene(inspection)
    observed = _observed(inspection)

    def verdict(screen: str, action: str, **extra: Any) -> dict[str, Any]:
        return {"screen": screen, "action": action, "scene": scene,
                "observed": observed, **extra}

    # 1. Exit-game prompt: exact Cancel only, never OK, never Back.
    if "exit" in tokens and (
            tokens & {"cancel", "ok", "would"} or "exit game" in text):
        control = _exact_control(inspection, "cancel")
        if control is None:
            return verdict(
                "exit_prompt", ACTION_PARK,
                code="routine_isolation_exit_prompt_cancel_unproven")
        return verdict("exit_prompt", ACTION_EXACT_CANCEL,
                       control=control, control_label="cancel")

    # 2. Alliance member-login: proven known screen, one Back.
    if _is_member_login(text, tokens):
        return verdict("alliance_member_login", ACTION_BACK)

    # 3. Verified Nest HUD: no tap, no Back, ever.
    if _is_nest_hud(inspection, text, tokens, scene):
        return verdict("nest_hud", ACTION_NONE)

    # 4. Confirm dialog (scene or strong copy): exact Cancel only.
    popup_class = classify_popup(inspection)
    if popup_class == CONFIRM or (
            "are you sure" in text and tokens & {"cancel", "confirm", "ok"}):
        control = _exact_control(inspection, "cancel")
        if control is None:
            return verdict(
                "confirm_dialog", ACTION_PARK,
                code="routine_isolation_confirm_cancel_unproven")
        return verdict("confirm_dialog", ACTION_EXACT_CANCEL,
                       control=control, control_label="cancel")

    # 5. System dialog: never auto-tapped.
    if popup_class == SYSTEM or scene == "system_dialog":
        return verdict("system_dialog", ACTION_PARK,
                       code="routine_isolation_system_dialog")

    # 6. Reconnect / loading: wait and recapture, zero taps.
    if popup_class == RECONNECT or scene == "reconnect_or_loading" or (
            tokens & {"reconnecting", "loading"} and "please wait" in text):
        return verdict("reconnect_or_loading", ACTION_WAIT)

    # 7. Proven modal / drawer: popup policy decides the one safe
    #    dismissal (exact Close, visual X, or Back); a plain drawer
    #    with no popup copy gets one Back.
    if popup_class != NONE or scene in _MODAL_SCENES:
        decision = decide_popup(inspection)
        if decision.action == "dismiss" and decision.control is not None:
            return verdict(f"modal_{popup_class}", ACTION_TAP_CONTROL,
                           control=decision.control,
                           control_label=decision.control_label)
        if decision.action == "back_key":
            return verdict(f"modal_{popup_class}", ACTION_BACK)
        if decision.action == "wait":
            return verdict(f"modal_{popup_class}", ACTION_WAIT)
        return verdict(f"modal_{popup_class}", ACTION_PARK,
                       code="routine_isolation_modal_parked")
    if scene in _DRAWER_SCENES or any(
            phrase in text for phrase in _DRAWER_PHRASES):
        return verdict("drawer", ACTION_BACK)

    # 7b. Quest page proven by OCR alone (Beard of Oz 2026-12-25:
    #     Daily Quest stranded here, scene unknown on the fast frame,
    #     recovery parked unknown and Shield then refused the same
    #     stranded screen with zero taps).  The quest tabs plus
    #     page-only evidence (Daily Quest Pts / milestones / reset /
    #     task Go rows) prove a known sub-screen; one Back returns
    #     to the HUD.  "Daily Quest" copy alone -- overlay/drawer
    #     text -- never proves it.
    quest_tabs = (
        "daily quest" in text
        and any(tab in text for tab in (
            "main quest", "alliance quest", "advanced quest")))
    quest_page_evidence = any(phrase in text for phrase in (
        "daily quest pts", "activity points", "reset in",
        "milestone", "help ally", "get supplies", "harvest peanut",
        "donate alliance tech", "donate for alliance tech"))
    if quest_tabs and quest_page_evidence:
        return verdict("known_quest_menu", ACTION_BACK,
                       code="stranded_quest_screen",
                       evidences=["quest_tabs", "quest_page_evidence"])
    # Stranded Quest screen without readable tabs: Daily Quest copy
    # plus two independent page-only evidences still proves a known
    # sub-screen.  One Back recovers to the HUD; if Back makes no
    # progress the loop parks as stranded_quest_screen (below), so
    # the next routine is never started on this screen.  A single
    # "Daily Quest" mention (overlay/drawer copy) never proves it.
    quest_evidence_count = sum(phrase in text for phrase in (
        "daily quest pts", "activity points", "reset in",
        "milestone", "help ally", "get supplies", "harvest peanut",
        "donate alliance tech", "donate for alliance tech"))
    if "daily quest" in text and quest_evidence_count >= 2:
        return verdict("known_quest_menu", ACTION_BACK,
                       code="stranded_quest_screen",
                       evidences=["daily_quest_copy",
                                  f"quest_page_evidence_x{quest_evidence_count}"])

    # 8. Proven known destination (alliance hub, mail, bag, ...):
    #    arbiter proof from >=2 evidences, or a known scene backed by
    #    its anchor phrase.  One Back, then reclassify fresh.
    arbiter = arbitrate_scene({
        "regions": inspection.get("regions") or [],
        "text": inspection.get("text") or "",
        "width": getattr(inspection.get("image"), "width", 0),
        "height": getattr(inspection.get("image"), "height", 0),
    })
    if arbiter["scene"] not in {"unknown", "nest_overview"}:
        return verdict(f"known_{arbiter['scene']}", ACTION_BACK,
                       evidences=arbiter["evidences"])
    if scene in _KNOWN_SCENES and scene.replace("_", " ") in text:
        return verdict(f"known_{scene}", ACTION_BACK)

    # 9. Unknown: wait/recapture (empty OCR, mid-animation), then park
    #    named with zero taps.  Never Back an unknown screen.
    return verdict("unknown", ACTION_WAIT,
                   code="routine_isolation_unknown_screen")


def recover_to_nest_hud(
    capture: Callable[[], dict],
    tap_control: Callable[[dict, str], Any],
    press_back: Callable[[], Any],
    *,
    sleep: Callable[[float], Any] = lambda _seconds: None,
    should_stop: Callable[[], bool] = lambda: False,
    max_actions: int = MAX_RECOVERY_ACTIONS,
    max_unknown_waits: int = MAX_UNKNOWN_WAITS,
) -> dict[str, Any]:
    """Drive the screen to the verified Nest HUD, or raise named.

    ``capture`` returns a fresh inspection dict; ``tap_control`` taps
    the exact OCR control region it is handed; ``press_back`` sends one
    Android Back.  Returns the isolation verdict on HUD proof.
    """
    actions: list[dict] = []
    acted_fingerprints: set[str] = set()
    unknown_waits = 0
    captures = 0
    while True:
        if should_stop():
            raise RoutineIsolationError(
                "routine_isolation_stopped", "unknown",
                "operator stop requested", actions)
        inspection = capture()
        captures += 1
        decision = classify_recovery(inspection)
        screen, action = decision["screen"], decision["action"]
        if action == ACTION_NONE:
            return {
                "recovered": True,
                "screen": "nest_hud",
                "code": ("nest_hud_verified" if not actions
                         else "recovered_to_nest_hud"),
                "actions": actions,
                "captures": captures,
            }
        if action == ACTION_WAIT:
            unknown_waits += 1
            if unknown_waits > max_unknown_waits:
                raise RoutineIsolationError(
                    decision.get("code")
                    or "routine_isolation_unknown_screen",
                    screen, decision["observed"], actions)
            sleep(0.5)
            continue
        if action == ACTION_PARK:
            raise RoutineIsolationError(
                decision.get("code") or "routine_isolation_parked",
                screen, decision["observed"], actions)
        # Tap/Back actions: bounded, and never repeated from the same
        # frame (a Back that lands back on the same screen, or a
        # Cancel/Back cycle, parks instead of looping).
        if len(actions) >= max_actions:
            raise RoutineIsolationError(
                decision.get("code")
                or "routine_isolation_recovery_exhausted", screen,
                decision["observed"], actions)
        fingerprint = str(inspection.get("fingerprint") or "") or (
            f"{screen}|{decision['observed']}")
        if fingerprint in acted_fingerprints:
            raise RoutineIsolationError(
                decision.get("code") or "routine_isolation_no_progress",
                screen, decision["observed"], actions)
        acted_fingerprints.add(fingerprint)
        if should_stop():
            raise RoutineIsolationError(
                "routine_isolation_stopped", screen,
                decision["observed"], actions)
        if action in {ACTION_EXACT_CANCEL, ACTION_TAP_CONTROL}:
            tap_control(decision["control"], decision["control_label"])
        elif action == ACTION_BACK:
            press_back()
        else:  # pragma: no cover - classify_recovery is exhaustive
            raise RoutineIsolationError(
                "routine_isolation_parked", screen,
                decision["observed"], actions)
        actions.append({"screen": screen, "action": action,
                        "control": decision.get("control_label") or ""})
        unknown_waits = 0
        sleep(0.4)
