"""Verified Bag → Resource and Speed ↑ Tally navigation and OCR parsing."""
from __future__ import annotations

import re
import time
from typing import Any, Callable

RESOURCE_ITEMS = ("Food", "Leaf", "Water", "Fungus", "Stamina", "AP")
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

    def _nest_hud(self, frame: dict) -> bool:
        scene = self._scene(frame)
        text = self._text(frame).casefold()
        for region in frame.get("regions", []):
            if str(region.get("label") or "").strip().casefold() == "bag":
                try:
                    if float(region.get("top", 0)) / max(1, int(frame.get("image").height)) < 0.20:
                        return False
                except (TypeError, ValueError, AttributeError):
                    pass
        return (scene in {"nest_hud", "nest_overview"} and
                not re.search(r"entrance|modal|popup|dialog|commander|power|gift center|resource and speed", text)) or bool(
            re.search(r"main nest|nest hud|queen", text) and
            re.search(r"food|leaf|water|fungus", text) and
            not re.search(r"entrance|modal|popup|dialog|commander|power|gift center|resource and speed", text)
        )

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
            verified_overlay = bool(re.search(r"entrance|commander|power|profile|modal|popup|dialog|gift center|resource and speed", text))
            if not verified_overlay:
                raise RuntimeError("Deep Tally Scan refused a back tap because the current non-Nest screen was not verified as an overlay.")
            self.tap(0.92, 0.045) if re.search(r"commander|power|profile", text) else self.tap(0.075, 0.042)
            self.sleep(0.35)
            frame = self._observe()
        if not self._nest_hud(frame):
            raise RuntimeError("Deep Tally Scan could not verify nest_hud after clearing overlays.")

        # Bag bottom HUD control, then OCR-confirm its header before proceeding.
        self.tap(0.545, 0.945)
        self.sleep(0.45)
        bag = self._observe()
        if not re.search(r"\bbag\b", self._text(bag), re.I):
            raise RuntimeError("Deep Tally Scan tapped Bag but the Bag header was not OCR-verified.")

        # Gold circular bar-chart icon immediately left of Bag's close button.
        self.tap(0.835, 0.045)
        self.sleep(0.45)
        resource = self._observe()
        if not self._tally(resource):
            raise RuntimeError("Bag's gold bar-chart icon did not open a verified Resource and Speed ↑ Tally screen.")
        resource_text = self._text(resource)

        self.tap(0.72, 0.15)
        self.sleep(0.35)
        speed = self._observe()
        speed_text = self._text(speed)
        if not self._tally(speed) or not re.search(r"speed|generic|building|research|training|heal", speed_text, re.I):
            raise RuntimeError("Speed ↑ tab transition was not verified; scan stopped without guessing.")

        # Close tally, then Bag; keep the close targets explicit and verify nest.
        self.tap(0.92, 0.045)
        self.sleep(0.35)
        self.tap(0.92, 0.045)
        returned = self._observe()
        if not self._nest_hud(returned):
            raise RuntimeError("Deep Tally Scan could not verify return to nest_hud after closing Tally and Bag.")
        return {"verified": True, "returned_to_nest": True,
                **parse_deep_tally(resource_text, speed_text)}
