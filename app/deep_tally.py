"""Verified Bag → Resource and Speed ↑ Tally navigation and OCR parsing."""
from __future__ import annotations

import re
import time
from typing import Any, Callable

RESOURCE_ITEMS = ("Food", "Leaf", "Water", "Fungus", "Stamina", "AP")
# Bottom-navigation labels on the nest HUD. Their simultaneous presence is
# what distinguishes the nest (where "Entrance" is merely a top-right
# launcher badge, clipped by OCR to "Entra...") from the Entrance screen
# itself, and a missed Bag tap (still on the nest) from the Bag screen
# (whose "Bag" is a top header and which has no bottom nav).
BOTTOM_NAV_LABELS = ("queen", "quests", "quest", "bag", "mail", "alliance")
# Overlays that must never be mistaken for the nest HUD. Entrance,
# Commander, Power and Profile are deliberately absent: they are nest-HUD
# elements themselves (launcher badge, avatar, power readout), handled by
# the bottom-anchor rule instead of a blanket text veto.
_NEST_BLOCKERS = r"modal|popup|dialog|gift center|resource and speed"
_ENTRANCE_RE = re.compile(r"\bentra\w*", re.I)
SPEED_ITEMS = (
    "Generic Speed ↑", "Building Speed ↑", "Research Speed ↑",
    "Training Speed ↑", "Heal Speed ↑",
)


def _amount(text: str) -> int | None:
    value = re.sub(r"\s+", "", str(text or "")).replace(",", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMB]?)", value, re.I)
    if not match:
        return None
    return int(float(match.group(1)) * {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[match.group(2).upper()])


def parse_tally_amount_rows(text: str) -> dict[str, dict[str, int | None]]:
    """Read Item Quantity, Total Resources and Total Resource Box for each resource."""
    source = str(text or "").replace("\\n", "\n")
    result: dict[str, dict[str, int | None]] = {}
    for item in RESOURCE_ITEMS:
        match = re.search(rf"(?im)^\s*{re.escape(item)}\s+([^\n]+)", source)
        if not match:
            match = re.search(rf"(?is)\b{re.escape(item)}\b\s*[:：]?\s*([^\n]+)", source)
        if not match:
            continue
        values = re.findall(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?\s*[KMB]?", match.group(1), re.I)
        parsed = [_amount(value) for value in values[:3]]
        result[item.casefold()] = {
            "item_quantity": parsed[0] if len(parsed) > 0 else None,
            "total_resources": parsed[1] if len(parsed) > 1 else None,
            "total_resource_box": parsed[2] if len(parsed) > 2 else None,
        }
    return result


def parse_speed_durations(text: str) -> dict[str, int | None]:
    """Convert Xd Xhr(s) Xmin(s) OCR durations into total seconds."""
    source = str(text or "")
    result: dict[str, int | None] = {}
    for item in SPEED_ITEMS:
        escaped = re.escape(item).replace(r"\ ↑", r"\s*↑?")
        match = re.search(rf"(?is){escaped}[^\n\d]{{0,36}}((?:\d+\s*d(?:ays?)?\s*)?(?:\d+\s*h(?:rs?|ours?)?\s*)?(?:\d+\s*m(?:ins?|inutes?)?\s*)?)", source)
        if not match or not re.search(r"\d", match.group(1)):
            result[item.casefold()] = None
            continue
        duration = match.group(1).casefold()
        parts = {"days": re.search(r"(\d+)\s*d", duration),
                 "hours": re.search(r"(\d+)\s*h", duration),
                 "minutes": re.search(r"(\d+)\s*m", duration)}
        result[item.casefold()] = sum(
            int(parts[key].group(1)) * multiplier
            for key, multiplier in (("days", 86400), ("hours", 3600), ("minutes", 60))
            if parts[key]
        )
    return result


def parse_deep_tally(resource_text: str, speed_text: str) -> dict[str, Any]:
    resources = parse_tally_amount_rows(resource_text)
    speeds = parse_speed_durations(speed_text)
    for item in RESOURCE_ITEMS:
        resources.setdefault(item.casefold(), {
            "item_quantity": None, "total_resources": None, "total_resource_box": None,
        })
    for item in SPEED_ITEMS:
        speeds.setdefault(item.casefold(), None)
    return {"resources": resources, "speed_seconds": speeds}


class DeepTallyStateMachine:
    """OCR-gated Bag → gold chart icon → two-tab tally navigation."""

    def __init__(self, capture: Callable[[], dict], tap: Callable[[float, float], None],
                 stop_requested: Callable[[], bool] = lambda: False,
                 sleep: Callable[[float], None] = time.sleep):
        self.capture, self.tap, self.stop_requested, self.sleep = capture, tap, stop_requested, sleep

    @staticmethod
    def _text(frame: dict) -> str:
        regions = " ".join(str(item.get("label") or "") for item in frame.get("regions", []))
        return str(frame.get("text") or "") + " " + regions

    @staticmethod
    def _scene(frame: dict) -> str:
        return str(frame.get("scene") or frame.get("screen_state") or "").casefold()

    def _observe(self) -> dict:
        if self.stop_requested():
            raise RuntimeError("Deep Tally Scan stopped by operator.")
        return self.capture()

    @staticmethod
    def _dims(frame: dict) -> tuple[float, float] | None:
        image = frame.get("image")
        try:
            width, height = float(image.width), float(image.height)
        except (AttributeError, TypeError, ValueError):
            return None
        return (width, height) if width > 0 and height > 0 else None

    @classmethod
    def _region_centers(cls, frame: dict) -> list[tuple[str, float, float]]:
        """(normalized label, center_x, center_y) for usable OCR regions."""
        dims = cls._dims(frame)
        if dims is None:
            return []
        width, height = dims
        centers = []
        for region in frame.get("regions", []) or []:
            if not isinstance(region, dict):
                continue
            label = re.sub(r"[^a-z]", "", str(region.get("label") or region.get("text") or "").casefold())
            if not label:
                continue
            try:
                confidence = float(region.get("confidence") or 0)
                left, top = float(region["left"]), float(region["top"])
                box_w, box_h = float(region["width"]), float(region["height"])
            except (KeyError, TypeError, ValueError):
                continue
            if confidence <= 1:
                confidence *= 100
            if confidence < 35 or box_w <= 0 or box_h <= 0:
                continue
            centers.append((label, (left + box_w / 2) / width, (top + box_h / 2) / height))
        return centers

    @classmethod
    def _bottom_anchors(cls, frame: dict) -> dict[str, tuple[float, float]]:
        """Seeded spatial anchors (queen/quests/bag/mail/...) in the bottom nav."""
        anchors: dict[str, tuple[float, float]] = {}
        for label, cx, cy in cls._region_centers(frame):
            if label in BOTTOM_NAV_LABELS and cy >= 0.85 and 0.0 <= cx <= 1.0:
                anchors.setdefault(label, (cx, cy))
        return anchors

    @classmethod
    def _entrance_present(cls, frame: dict) -> bool:
        if _ENTRANCE_RE.search(cls._text(frame)):
            return True
        return any(label.startswith("entra") for label, _, _ in cls._region_centers(frame))

    def _nest_hud(self, frame: dict) -> bool:
        scene = self._scene(frame)
        text = self._text(frame).casefold()
        if re.search(_NEST_BLOCKERS, text):
            return False
        # A "Bag" header near the top means the Bag screen, not the nest.
        if any(label == "bag" and cy < 0.20 for label, _, cy in self._region_centers(frame)):
            return False
        # Bottom-nav anchors are decisive: the Entrance screen, Commander
        # profile and modals do not carry queen/quests/bag/mail, while the
        # nest HUD carries them alongside its Entrance launcher, Commander
        # avatar and Power readout. A scene label is also trusted here
        # because the Bag tap that follows is OCR-gated and fails closed
        # if the anchors are not actually on screen.
        if len(self._bottom_anchors(frame)) >= 2:
            return True
        if scene in {"nest_hud", "nest_overview"}:
            return True
        if self._entrance_present(frame) or re.search(r"commander|power|profile", text):
            return False
        return bool(re.search(r"main nest|nest hud|queen", text) and
                    re.search(r"food|leaf|water|fungus", text))

    def _locate_bag_nav(self, frame: dict) -> tuple[float, float]:
        """OCR-locate the Bag bottom-nav control; fail closed, never blind-tap.

        The tap x comes from the OCR'd Bag label, cross-checked against the
        seeded spatial anchors: at least one other bottom-nav anchor must be
        present, and Bag must sit between Quests and Mail when both are seen.
        """
        anchors = self._bottom_anchors(frame)
        bag = anchors.get("bag")
        others = [label for label in anchors if label != "bag"]
        if bag is None or not others:
            raise RuntimeError(
                "Deep Tally Scan refused a blind Bag tap: Bag was not OCR-located "
                f"in the bottom nav (anchors seen: {sorted(anchors) or 'none'})."
            )
        cx, cy = bag
        if not 0.30 <= cx <= 0.80:
            raise RuntimeError(
                f"Deep Tally Scan refused the Bag tap: OCR Bag anchor at x={cx:.3f} "
                "is outside the bottom-nav band."
            )
        if "quests" in anchors and cx <= anchors["quests"][0]:
            raise RuntimeError("Deep Tally Scan refused the Bag tap: Bag anchor is not right of Quests.")
        if "mail" in anchors and cx >= anchors["mail"][0]:
            raise RuntimeError("Deep Tally Scan refused the Bag tap: Bag anchor is not left of Mail.")
        # The label sits under its icon; aim slightly above the label center,
        # staying inside the bottom-nav band.
        return round(cx, 4), round(min(0.955, max(0.90, cy - 0.025)), 4)

    def _bag_screen(self, frame: dict) -> bool:
        """Bag screen = top Bag header, no nest bottom nav, no Entrance."""
        if self._scene(frame) in {"nest_hud", "nest_overview"}:
            return False
        if self._entrance_present(frame):
            return False
        if len(self._bottom_anchors(frame)) >= 2:
            return False
        return any(label == "bag" and cy < 0.20
                   for label, _, cy in self._region_centers(frame))

    def _guard_no_entrance(self, frame: dict, action: str) -> None:
        """Entrance launcher sits at ~(0.73, 0.10), where the chart/Speed
        taps land on the nest. Never issue a top-right tap while it is up."""
        if self._entrance_present(frame):
            raise RuntimeError(
                f"Deep Tally Scan refused the {action} tap: Entrance is visible, "
                "so the screen is not the verified Bag/Tally surface."
            )

    @classmethod
    def _locate_speed_tab(cls, frame: dict) -> tuple[float, float] | None:
        for label, cx, cy in cls._region_centers(frame):
            if label.startswith("speed") and 0.45 <= cx <= 0.95 and 0.08 <= cy <= 0.28:
                return cx, cy
        return None

    def _tally(self, frame: dict) -> bool:
        text = self._text(frame).casefold()
        return ("resource and speed" in text or
                ("item quantity" in text and "total resources" in text) or
                any(label in text for label in ("generic speed", "building speed", "research speed", "training speed", "heal speed")))

    def run(self) -> dict:
        frame = self._observe()
        # Back out of Entrance or any modal until the nest HUD is confirmed.
        for _ in range(5):
            if self._nest_hud(frame):
                break
            if frame.get("image") is None:
                raise RuntimeError("Deep Tally Scan cannot clear the screen without a live frame.")
            text = self._text(frame).casefold()
            verified_overlay = bool(re.search(r"commander|power|profile|modal|popup|dialog|gift center|resource and speed", text)) or (
                self._entrance_present(frame) and len(self._bottom_anchors(frame)) < 2)
            if not verified_overlay:
                raise RuntimeError("Deep Tally Scan refused a back tap because the current non-Nest screen was not verified as an overlay.")
            self.tap(0.92, 0.045) if re.search(r"commander|power|profile", text) else self.tap(0.075, 0.042)
            self.sleep(0.35)
            frame = self._observe()
        if not self._nest_hud(frame):
            raise RuntimeError("Deep Tally Scan could not verify nest_hud after clearing overlays.")

        # OCR-locate Bag in the bottom nav (fail closed: no blind tap),
        # then require the Bag *header* — a bottom "Bag" label is just the
        # nest HUD and proves the tap missed.
        bag_x, bag_y = self._locate_bag_nav(frame)
        self.tap(bag_x, bag_y)
        self.sleep(0.45)
        bag = self._observe()
        if not self._bag_screen(bag):
            anchors = sorted(self._bottom_anchors(bag))
            detail = (f"still on nest HUD (bottom anchors: {anchors})" if len(anchors) >= 2
                      else "Bag header not OCR-verified")
            raise RuntimeError(
                f"Deep Tally Scan Bag tap missed: {detail}; refusing top-right taps."
            )
        self._guard_no_entrance(bag, "gold bar-chart")

        # Gold circular bar-chart icon immediately left of Bag's close button.
        self.tap(0.835, 0.045)
        self.sleep(0.45)
        resource = self._observe()
        if not self._tally(resource):
            raise RuntimeError("Bag's gold bar-chart icon did not open a verified Resource and Speed ↑ Tally screen.")
        resource_text = self._text(resource)

        self._guard_no_entrance(resource, "Speed ↑ tab")
        # Prefer the OCR-located Speed tab; the fixed point is only used on
        # this already-verified Tally screen with Entrance confirmed absent.
        speed_x, speed_y = self._locate_speed_tab(resource) or (0.72, 0.15)
        self.tap(speed_x, speed_y)
        self.sleep(0.35)
        speed = self._observe()
        speed_text = self._text(speed)
        from .destination_proof import prove_deep_scan_speed

        speed_proof = prove_deep_scan_speed(speed)
        if not self._tally(speed) or not speed_proof["proven"]:
            # One fresh capture: OCR often drops the tab row on the first
            # frame after the tap (bundle 2026-12-24). Still fail closed:
            # the word "Speed" as a title alone proves nothing -- the
            # gold/selected Speed tab or >=2 parsed speed rows must show.
            self.sleep(0.45)
            speed = self._observe()
            speed_text = self._text(speed)
            speed_proof = prove_deep_scan_speed(speed)
        if not self._tally(speed) or not speed_proof["proven"]:
            raise RuntimeError(
                "Speed ↑ tab transition was not verified "
                f"(destination_proof:{speed_proof['code']}); "
                "scan stopped without guessing.")

        # Close tally, verify we are back on Bag (or already on the nest),
        # then close Bag; Entrance guard before every top-right tap.
        self._guard_no_entrance(speed, "Tally close")
        self.tap(0.92, 0.045)
        self.sleep(0.35)
        after_close = self._observe()
        if not self._nest_hud(after_close):
            if not self._bag_screen(after_close):
                raise RuntimeError("Deep Tally Scan could not verify Bag or nest_hud after closing Tally; refusing another top-right tap.")
            self._guard_no_entrance(after_close, "Bag close")
            self.tap(0.92, 0.045)
            self.sleep(0.35)
            after_close = self._observe()
        returned = after_close
        if not self._nest_hud(returned):
            raise RuntimeError("Deep Tally Scan could not verify return to nest_hud after closing Tally and Bag.")
        return {"verified": True, "returned_to_nest": True,
                "destination_proof": {"routine": "deep_scan", "success": True,
                                      "status": "SUCCESS",
                                      "code": speed_proof["code"],
                                      "deep_scan": speed_proof},
                **parse_deep_tally(resource_text, speed_text)}
