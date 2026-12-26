"""Global popup interrupter: classification and dismissal policy.

Pure decision logic only -- no ADB, no emulator, no I/O.  The runtime
executor owns tapping/recapture/verification; this module decides *whether*
a frame is a popup, *what class* it is, and *which single control* (if any)
may be used to dismiss it.

Safety contract:
- Purchase/buy/confirm/spend controls are never selected, for any class.
- Offer/monetization popups may only be dismissed via a visual top-right
  close X (glyph detection or an exact Close X/X label in the top-right
  quadrant) or the Android Back key -- never a labeled button.
- Confirm dialogs are never auto-confirmed; exact Cancel/Back only.
- Anything uncertain parks as a transient block (retry later under the
  failure-policy backoff), never a routine abort with full cooldown.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from .perception import (
    SAFE_CONTROL_MIN_CONFIDENCE_PERCENT,
    normal_label,
    normalize_confidence,
)

# Popup classes
ANNOUNCEMENT = "announcement"
REWARD = "reward"
OFFER = "offer_monetization"
CONFIRM = "confirm_action"
RECONNECT = "reconnect"
SYSTEM = "system"
UNKNOWN_MODAL = "unknown_modal"
NONE = "none"

POPUP_CLASSES = (ANNOUNCEMENT, REWARD, OFFER, CONFIRM, RECONNECT, SYSTEM, UNKNOWN_MODAL)

# Decision actions
DISMISS = "dismiss"      # tap decision.control
BACK_KEY = "back_key"    # Android Back keyevent, then verify
WAIT = "wait"            # reconnect: wait and recapture within deadline
PARK = "park"            # transient-block; do not tap anything
NO_POPUP = "none"

# Single calibrated floor from app.perception (0.80), in legacy percent.
MIN_CONTROL_CONFIDENCE = SAFE_CONTROL_MIN_CONFIDENCE_PERCENT
MAX_DISMISSALS_PER_RUN = 3

_FORBIDDEN_LABEL = re.compile(
    r"\b(?:buy|purchase|confirm|spend|pay|top[ -]?up|recharge|accept|upgrade|"
    r"claim|use|yes|ok)\b|[$€£¥₩₹₽₺₫₴₦¢]",
    re.IGNORECASE,
)

_SYSTEM_MARKERS = (
    "isn't responding", "is not responding", "app not responding",
    "usb debugging", "system dialog", "forced update", "update required",
    "new version available", "please update the game",
)
_RECONNECT_MARKERS = (
    "reconnect", "connection lost", "network error", "server maintenance",
    "maintenance notice", "disconnected", "connection failed",
    "checking for updates", "loading",
)
_OFFER_MARKERS = (
    "svip privilege", "exclusive pack", "limited time offer", "special offer",
    "top-up", "top up", "recharge", "buy now", "purchase", "monthly pass",
    "weekly pass", "subscription", "diamond pack", "gem pack",
)
_PRICE_RE = re.compile(r"[$€£¥₩₹₽₺₫₴₦¢]\s*\d")
_REWARD_MARKERS = (
    "congratulations", "claimed successfully", "reward received",
    "rewards received", "you received", "tap to continue",
)
_ANNOUNCEMENT_MARKERS = (
    "announcement", "event notice", "daily reminder", "notice",
    "new event", "event started",
)
_CONFIRM_MARKERS = (
    "are you sure", "confirm", "do you want to", "proceed?",
    # Exit-game prompt (Beard of Oz 2026-12-25): Android Back at the nest
    # HUD raises "Would you like to exit the game?" Cancel/OK.  It is a
    # confirm dialog: exact Cancel only, OK is forbidden, never Back again.
    "exit the game", "quit the game", "would you like to exit",
    "do you want to exit", "leave the game",
)
_EXIT_MARKERS = ("exit the game", "quit the game", "would you like to exit",
                 "do you want to exit", "leave the game")
# Nest HUD bottom-bar anchors.  Their presence proves a non-modal HUD even
# when offer copy (First Top-up / 1st Top-up Rebate launcher badges) is on
# screen; such a frame is never a popup and must never receive Android
# Back, which raises the exit-game prompt.
_HUD_ANCHORS = ("quests", "bag", "mail", "alliance", "more")
_MODAL_SCENES = {"modal_dialog", "monetization_overlay", "reconnect_or_loading",
                 "reward_popup", "popup", "popup_dialog", "modal_open",
                 "system_dialog"}


class PopupBlockedError(RuntimeError):
    """A popup could not be safely dismissed; park as transient.

    The message deliberately avoids safety-classification vocabulary
    (monetization/diamond/spend) so classify_failure() treats a parked
    popup as transient and the routine retries with backoff instead of
    being suppressed for its full cooldown.  No purchase control was
    tapped to get here.
    """

    def __init__(self, popup_class: str, reason: str):
        self.popup_class = popup_class
        self.reason = reason
        friendly = {
            OFFER: "offer popup",
            UNKNOWN_MODAL: "unknown popup",
        }.get(popup_class, f"{popup_class} popup")
        super().__init__(
            f"Popup interrupter parked a {friendly}: {reason}. "
            "No dismissal control was tapped; retry later."
        )


@dataclass
class PopupDecision:
    popup_class: str
    action: str
    control: dict[str, Any] | None = None
    control_label: str = ""
    reason: str = ""
    failure_class: str = "transient"

    @property
    def is_popup(self) -> bool:
        return self.popup_class != NONE


@dataclass
class PopupBudget:
    """Per-run dismissal budget with stacked-popup fingerprint tracking."""

    max_dismissals: int = MAX_DISMISSALS_PER_RUN
    dismissals: int = 0
    fingerprints: list[str] = field(default_factory=list)

    def can_dismiss(self, fingerprint: str) -> bool:
        if self.dismissals >= self.max_dismissals:
            return False
        # Same frame again after a dismissal attempt = no progress; stop.
        if fingerprint and self.fingerprints and fingerprint == self.fingerprints[-1]:
            return False
        return True

    def record(self, fingerprint: str) -> None:
        self.dismissals += 1
        if fingerprint:
            self.fingerprints.append(fingerprint)

    @property
    def remaining(self) -> int:
        return max(0, self.max_dismissals - self.dismissals)


def _normal(label: Any) -> str:
    return normal_label(label)


def _text(inspection: dict) -> str:
    labels = " ".join(
        str(item.get("label") or "")
        for item in inspection.get("regions") or []
        if isinstance(item, dict)
    )
    return f"{inspection.get('text') or ''} {labels}".casefold()


def _scene(inspection: dict) -> str:
    v4 = inspection.get("vision_intelligence_v4") or {}
    return str(v4.get("scene") or inspection.get("scene") or "unknown").casefold()


def inspection_fingerprint(inspection: dict) -> str:
    """Stable frame identity for stacked-popup progress checks."""
    existing = str(inspection.get("fingerprint") or "")
    if existing:
        return existing
    payload = {
        "scene": _scene(inspection),
        "text": _text(inspection)[:500],
        "labels": sorted(
            _normal(item.get("label"))
            for item in inspection.get("regions") or []
            if isinstance(item, dict)
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


def is_exit_game_prompt(inspection: dict) -> bool:
    """True for "Would you like to exit the game?" style prompts.

    Hard rule (Beard, 2026-12-25): such a prompt is ALWAYS dismissed
    with exact Cancel -- never OK, never Android Back, never a labeled
    Back/Exit control.  If Cancel is not OCR-located, park fail-closed.
    """
    if not isinstance(inspection, dict):
        return False
    return any(m in _text(inspection) for m in _EXIT_MARKERS)


def classify_popup(inspection: dict) -> str:
    """Classify a frame into a popup class, or NONE.

    Conservative: text markers alone only classify when they are strong
    popup signals; a modal scene with no recognizable copy is
    unknown_modal.  Ordinary game screens (nest HUD, menus) return NONE
    even if their copy contains words like "notice" in passing -- modal
    scene or a strong marker is required for the weaker classes.
    """
    if not isinstance(inspection, dict):
        return NONE
    scene = _scene(inspection)
    text = _text(inspection)
    modal = scene in _MODAL_SCENES
    if any(m in text for m in _EXIT_MARKERS):
        return CONFIRM
    hud_anchors = sum(1 for a in _HUD_ANCHORS
                      if re.search(rf"\b{a}\b", text))
    if hud_anchors >= 3 and scene in {"unknown", "nest_overview",
                                      "nest_hud", "left_drawer_open"}:
        return NONE

    if scene == "system_dialog" or any(m in text for m in _SYSTEM_MARKERS):
        return SYSTEM if (modal or scene == "system_dialog"
                          or "responding" in text or "usb debugging" in text) else NONE
    if scene == "reconnect_or_loading" or (
        modal and any(m in text for m in _RECONNECT_MARKERS)
    ) or "connection lost" in text or "reconnect" in text:
        # Plain "loading" copy on a non-modal screen is not a popup.
        if modal or "reconnect" in text or "connection lost" in text:
            return RECONNECT
    if scene == "monetization_overlay" or (
        modal and (any(m in text for m in _OFFER_MARKERS) or _PRICE_RE.search(text))
    ):
        return OFFER
    if scene == "left_drawer_open" and (
        any(m in text for m in _OFFER_MARKERS) or _PRICE_RE.search(text)
    ) and "gift center" not in text and "login gift" not in text:
        # Beard of Oz Daily Quest run (2026-12-25): the offer surface was
        # classified left_drawer_open, so the interrupter never fired and
        # the routine treated drawer OCR as its destination.  A drawer
        # carrying offer copy/prices is a monetization overlay for
        # dismissal purposes (visual X / Android Back only, never a
        # labeled purchase button).  A plain navigation drawer (Manage
        # Char. / Settings) and the Gift Center drawer are not offers.
        return OFFER
    if any(m in text for m in _REWARD_MARKERS) and (
        modal or "congratulations" in text or "claimed successfully" in text
        or "tap to continue" in text
    ):
        return REWARD
    if modal and any(m in text for m in _ANNOUNCEMENT_MARKERS):
        return ANNOUNCEMENT
    if modal and any(m in text for m in _CONFIRM_MARKERS):
        return CONFIRM
    if modal:
        return UNKNOWN_MODAL
    return NONE


def _exact_controls(
    inspection: dict, allowed: set[str], *, min_confidence: float = MIN_CONTROL_CONFIDENCE,
) -> list[dict]:
    """Exact-label, high-confidence, non-forbidden dismissal controls."""
    found = []
    for region in inspection.get("regions") or []:
        if not isinstance(region, dict):
            continue
        label = _normal(region.get("label"))
        if label not in allowed:
            continue
        if _FORBIDDEN_LABEL.search(label):
            continue
        # Calibrated 0-1 scale (app.perception); legacy percent form kept
        # in _popup_confidence for existing consumers/logs.
        confidence = normalize_confidence(region.get("confidence")) * 100.0
        if confidence < min_confidence:
            continue
        try:
            width = float(region.get("width") or 0)
            height = float(region.get("height") or 0)
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0:
            continue
        found.append({**region, "_popup_label": label, "_popup_confidence": confidence})
    # Prefer explicit Close X, then Close, then Tap to Continue, then Back.
    priority = {"close x": 0, "x": 1, "close": 2, "tap to continue": 3,
                "cancel": 4, "back": 5, "reconnect": 6, "retry": 7}
    found.sort(key=lambda r: (priority.get(r["_popup_label"], 9),
                              -r["_popup_confidence"]))
    return found


def _visual_close_x(inspection: dict) -> dict | None:
    """Visual top-right close X: glyph detection or exact label in quadrant.

    This is the ONLY labeled-control dismissal allowed on offer popups,
    and only in the top-right quadrant where game close glyphs live.
    """
    nav = inspection.get("universal_navigation") or {}
    for target in nav.get("close") or []:
        try:
            cx, cy = float(target["center_x"]), float(target["center_y"])
        except (KeyError, TypeError, ValueError):
            continue
        return {"label": "Close X", "left": cx - 20, "top": cy - 20,
                "width": 40, "height": 40, "confidence": 90,
                "_popup_label": "close x", "_popup_confidence": 90.0,
                "source": "universal_close_detector"}
    image = inspection.get("image")
    width = float(getattr(image, "width", 0) or inspection.get("image_width") or 0)
    height = float(getattr(image, "height", 0) or inspection.get("image_height") or 0)
    yolo_controls = [
        {**region, "label": "Close X"}
        for region in inspection.get("regions") or []
        if isinstance(region, dict)
        and _normal(region.get("label")) == "popup_close_x"
    ]
    if yolo_controls:
        probe = {**inspection, "regions": yolo_controls}
        for control in _exact_controls(probe, {"close x"}):
            if width <= 0 or height <= 0:
                continue
            cx = float(control.get("left") or 0) + float(control.get("width") or 0) / 2
            cy = float(control.get("top") or 0) + float(control.get("height") or 0) / 2
            if cx >= width * 0.72 and cy <= height * 0.28:
                return {**control, "source": str(control.get("source") or "yolo11n_onnx")}
    for control in _exact_controls(inspection, {"close x", "x"}):
        if width <= 0 or height <= 0:
            continue
        cx = float(control.get("left") or 0) + float(control.get("width") or 0) / 2
        cy = float(control.get("top") or 0) + float(control.get("height") or 0) / 2
        if cx >= width * 0.72 and cy <= height * 0.28:
            return control
    return None


# Policy table: class -> allowed exact dismissal labels (empty = no labeled
# button may ever be tapped for that class).
POLICY: dict[str, dict[str, Any]] = {
    ANNOUNCEMENT: {"labels": {"close x", "x", "close", "tap to continue", "back"},
                   "back_key_fallback": False},
    REWARD: {"labels": {"close x", "x", "close", "tap to continue"},
             "back_key_fallback": False},
    OFFER: {"labels": set(), "visual_close_x_only": True,
            "back_key_fallback": True},
    CONFIRM: {"labels": {"cancel", "back"}, "back_key_fallback": False},
    RECONNECT: {"labels": {"reconnect", "retry"}, "wait_first": True,
                "back_key_fallback": False},
    SYSTEM: {"labels": set(), "back_key_fallback": False},
    UNKNOWN_MODAL: {"labels": set(), "back_key_fallback": True},
}


def decide_popup(
    inspection: dict,
    *,
    budget: PopupBudget | None = None,
    allow_back_key: bool = True,
) -> PopupDecision:
    """Decide what (if anything) may be done about this frame's popup."""
    popup_class = classify_popup(inspection)
    if popup_class == NONE:
        return PopupDecision(NONE, NO_POPUP, reason="no popup detected")
    if budget is not None and not budget.can_dismiss(
        inspection_fingerprint(inspection)
    ):
        return PopupDecision(
            popup_class, PARK,
            reason="popup dismissal budget exhausted or no fingerprint progress",
        )
    policy = POLICY[popup_class]

    if policy.get("visual_close_x_only"):
        control = _visual_close_x(inspection)
        if control is not None:
            return PopupDecision(popup_class, DISMISS, control,
                                 str(control.get("_popup_label") or "close x"),
                                 "visual top-right close X on offer popup")
        # Android Back only on a proven modal scene.  At HUD/unknown it
        # raises the exit-game prompt (2026-12-25), so park fail-closed.
        if (allow_back_key and policy.get("back_key_fallback")
                and _scene(inspection) in _MODAL_SCENES):
            return PopupDecision(popup_class, BACK_KEY, None, "android_back",
                                 "no visual close X; Android Back only")
        return PopupDecision(popup_class, PARK,
                             reason="offer popup has no visual close X")

    if popup_class == RECONNECT:
        controls = _exact_controls(inspection, set(policy["labels"]))
        if controls:
            return PopupDecision(popup_class, DISMISS, controls[0],
                                 controls[0]["_popup_label"],
                                 "exact reconnect control")
        return PopupDecision(popup_class, WAIT,
                             reason="reconnect/loading; wait and recapture")

    if popup_class == SYSTEM:
        return PopupDecision(popup_class, PARK,
                             reason="system dialog is never auto-tapped")

    if popup_class == UNKNOWN_MODAL:
        if allow_back_key and _scene(inspection) in _MODAL_SCENES:
            return PopupDecision(popup_class, BACK_KEY, None, "android_back",
                                 "unknown modal; one Android Back attempt")
        return PopupDecision(popup_class, PARK, reason="unknown modal parked")

    if is_exit_game_prompt(inspection):
        # Exit-game prompt: exact Cancel ONLY.  The generic CONFIRM
        # policy also allows a labeled "back", which is forbidden here;
        # OK is never an option.  No located Cancel -> park, tap nothing.
        controls = _exact_controls(inspection, {"cancel"})
        if controls:
            return PopupDecision(
                CONFIRM, DISMISS, controls[0], "cancel",
                "exit-game prompt: exact Cancel only, never OK/Back")
        return PopupDecision(
            CONFIRM, PARK,
            reason="exit-game prompt parked: exact Cancel not located; "
                   "OK and Android Back are forbidden")

    # announcement / reward / confirm: exact labeled controls only.
    # Note: spend words elsewhere in the copy (including "confirm") do
    # not blanket-withhold an announcement that has an exact Close --
    # the control itself is what is evaluated, never the headline.
    controls = _exact_controls(inspection, set(policy["labels"]))
    if controls:
        return PopupDecision(popup_class, DISMISS, controls[0],
                             controls[0]["_popup_label"],
                             f"exact dismissal control for {popup_class} popup")
    return PopupDecision(
        popup_class, PARK,
        reason=f"no exact safe dismissal control for {popup_class} popup",
    )


def popup_event_message(
    *, popup_class: str, action: str, control_label: str = "",
    success: bool | None = None, routine_key: str = "",
    scene_before: str = "", scene_after: str = "",
) -> str:
    """Structured, countable telemetry line for execution_logs."""
    parts = [
        "popup_event",
        f"class={popup_class}",
        f"action={action}",
        f"control={control_label or '-'}",
        f"success={'-' if success is None else str(bool(success)).lower()}",
        f"routine={routine_key or '-'}",
        f"scene_before={scene_before or '-'}",
        f"scene_after={scene_after or '-'}",
    ]
    return " ".join(parts)
