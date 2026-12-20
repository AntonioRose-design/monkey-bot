"""Verified Resource and Speed ↑ Tally navigation and OCR parsing."""
from __future__ import annotations

import re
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
    """Read per-item Quantity, Total Resources and Total Resource Box columns."""
    source = str(text or "").replace("\\n", "\n")
    result: dict[str, dict[str, int | None]] = {}
    for item in RESOURCE_ITEMS:
        match = re.search(rf"(?im)^\s*{re.escape(item)}\s+([^\n]+)", source)
        if not match:
            # OCR often emits the item label and its row on adjacent lines.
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
        parts = {
            "days": re.search(r"(\d+)\s*d", duration),
            "hours": re.search(r"(\d+)\s*h", duration),
            "minutes": re.search(r"(\d+)\s*m", duration),
        }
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
    return {"resources": resources, "speed_seconds": speeds}


class DeepTallyStateMachine:
    """OCR-gated two-tab scan. Coordinates are anchors, never proof of a transition."""

    def __init__(self, capture: Callable[[], dict], tap: Callable[[float, float], None],
                 stop_requested: Callable[[], bool] = lambda: False):
        self.capture, self.tap, self.stop_requested = capture, tap, stop_requested

    @staticmethod
    def _text(frame: dict) -> str:
        return str(frame.get("text") or "")

    @staticmethod
    def _is_tally(frame: dict) -> bool:
        text = DeepTallyStateMachine._text(frame).casefold()
        return ("total resources" in text or "resource box" in text or "generic speed" in text or "building speed" in text or "research speed" in text or "training speed" in text or "heal speed" in text)

    def _observe(self) -> dict:
        if self.stop_requested():
            raise RuntimeError("Deep Tally Scan stopped by operator.")
        return self.capture()

    def run(self) -> dict:
        initial = self._observe()
        if not re.search(r"nest|food|leaf|water|fungus", self._text(initial), re.I):
            raise RuntimeError("Deep Tally Scan requires a verified nest HUD before opening the resource strip.")
        image = initial.get("image")
        if image is None:
            raise RuntimeError("Deep Tally Scan could not inspect the live nest frame.")
        self.tap(0.55, 0.025)
        resource = self._observe()
        if not self._is_tally(resource):
            raise RuntimeError("Resource strip tap did not open a verified Resource and Speed ↑ Tally screen.")
        resource_text = self._text(resource)
        self.tap(0.72, 0.15)
        speed = self._observe()
        speed_text = self._text(speed)
        if not self._is_tally(speed) or not re.search(r"speed", speed_text, re.I):
            raise RuntimeError("Speed ↑ tab transition was not verified; scan stopped without guessing.")
        self.tap(0.90, 0.06)
        returned = self._observe()
        scene = str(returned.get("screen_state") or returned.get("scene") or "").casefold()
        if not (scene in {"nest_hud", "nest_overview"} or re.search(r"nest\s+hud|queen|food.*leaf", self._text(returned), re.I)):
            raise RuntimeError("Deep Tally Scan could not verify return to nest_hud.")
        return {"verified": True, "returned_to_nest": True,
                **parse_deep_tally(resource_text, speed_text)}
