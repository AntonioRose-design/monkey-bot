"""Vision Intelligence 3.0: spatial memory, temporal tracking and tactical telemetry.

The module is deliberately advisory for screen interaction: it may identify and
heal learned geometry, but it never taps a control. Any automatic layout update
requires corroborating visual evidence and an explicit Resource Guardian approval.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter
try:
    from PIL import Image, ImageChops, ImageStat
except ImportError:  # Keep the API importable when Pillow is unavailable.
    Image = ImageChops = ImageStat = None

from .database import database_path
from .perception import hash_similarity, perceptual_dhash as _perceptual_dhash

router = APIRouter(prefix="/api/vision-intelligence-v3", tags=["vision-intelligence-v3"])

FRAME_BUFFER_SIZE = 3
FRAME_SAMPLE_INTERVAL_SECONDS = 0.45
MAX_LAYOUT_SHIFT = 0.12
RESOLUTION_ASPECT_TOLERANCE = 0.02
FREEZE_WATCHDOG_SECONDS = 12.0
MOTION_DELTA_THRESHOLD = 0.003
_FREEZE_DELTA_THRESHOLD = 0.00045
_SAFE_RETRY_LABELS = {
    "back", "close", "close x", "more", "world map", "building",
    "research lab", "event center", "alliance", "gift center", "mail", "open menu",
    "bag", "quests", "daily quest", "settings",
}
_ATTACK_TEXT = re.compile(
    r"\b(?:incoming attack|under attack|wall burning|burning wall|enemy march|"
    r"attack incoming|being attacked|city is burning)\b", re.IGNORECASE,
)
_HELP_TEXT = re.compile(r"\b(?:alliance help|help all|help|assist alliance)\b", re.I)
_HARVEST_TEXT = re.compile(r"\b(?:harvest|collect|free collect|gather bubble|claim resource)\b", re.I)
_BADGE_TEXT = re.compile(r"\b(ready|locked|red[\s-]?dot|occupied\s*\d{1,3}\s*%)\b", re.I)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _rect(region: dict[str, Any], width: int, height: int) -> tuple[int, int, int, int]:
    left = max(0, min(width - 1, int(region.get("left", 0) or 0)))
    top = max(0, min(height - 1, int(region.get("top", 0) or 0)))
    right = max(left + 1, min(width, left + max(1, int(region.get("width", 1) or 1))))
    bottom = max(top + 1, min(height, top + max(1, int(region.get("height", 1) or 1))))
    return left, top, right, bottom


def perceptual_dhash(image: Image.Image) -> str:
    """Delegate to the canonical Perception dHash (identical values)."""
    return _perceptual_dhash(image)


def _hash_similarity(left: str, right: str) -> float:
    return hash_similarity(left, right)


def _pixel_delta(left: Image.Image, right: Image.Image) -> float:
    a = left.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    b = right.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0] / 255.0


def _color_histogram(image: Image.Image, bins: int = 8) -> list[float]:
    rgb = image.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    values: list[float] = []
    for channel in rgb.split():
        histogram = channel.histogram()
        for index in range(bins):
            start = round(index * 256 / bins)
            end = round((index + 1) * 256 / bins)
            values.append(sum(histogram[start:end]))
    total = max(1.0, float(sum(values)))
    return [round(value / total, 6) for value in values]


def _histogram_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    distance = sum(abs(float(a) - float(b)) for a, b in zip(left, right)) / 2.0
    return _clamp(1.0 - distance)


def _multiscale_template_score(
    image: Image.Image, center_x: float, center_y: float, landmark: dict[str, Any],
) -> float:
    """Compare the taught template against several anchor-centered crop scales."""
    try:
        base_width_pct = float(landmark.get("template_width_pct") or landmark.get("width_pct", 0))
        base_height_pct = float(landmark.get("template_height_pct") or landmark.get("height_pct", 0))
        base_width = max(24, int(base_width_pct * image.width))
        base_height = max(24, int(base_height_pct * image.height))
    except (TypeError, ValueError):
        return 0.0
    expected_hash = str(landmark.get("template_dhash") or "")
    expected_histogram = list(landmark.get("color_histogram") or [])
    if not expected_histogram:
        return 0.0
    best = 0.0
    for scale in (0.72, 0.86, 1.0, 1.14, 1.28):
        width = max(24, int(base_width * scale))
        height = max(24, int(base_height * scale))
        left = max(0, min(image.width - 1, round(center_x - width / 2)))
        top = max(0, min(image.height - 1, round(center_y - height / 2)))
        right = min(image.width, left + width)
        bottom = min(image.height, top + height)
        if right - left < 8 or bottom - top < 8:
            continue
        crop = image.crop((left, top, right, bottom))
        hash_score = _hash_similarity(expected_hash, perceptual_dhash(crop))
        histogram_score = _histogram_similarity(expected_histogram, _color_histogram(crop))
        best = max(best, 0.65 * hash_score + 0.35 * histogram_score)
    return round(_clamp(best), 4)


def _center(region: dict[str, Any]) -> tuple[float, float]:
    return (
        float(region.get("left", 0)) + float(region.get("width", 0)) / 2,
        float(region.get("top", 0)) + float(region.get("height", 0)) / 2,
    )


def merge_ocr_regions(regions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Retain OCR words and add short, same-line phrases for known UI anchors."""
    words = [dict(item) for item in (regions or []) if isinstance(item, dict)
             and str(item.get("label") or "").strip()]
    if not words:
        return []
    lines: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda item: (
        float(item.get("top", 0)) + float(item.get("height", 0)) / 2,
        float(item.get("left", 0)),
    )):
        _, top, _, bottom = _rect(word, 10**7, 10**7)
        center_y = (top + bottom) / 2
        height = max(1, bottom - top)
        match = next((line for line in lines if abs(
            center_y - sum((float(item.get("top", 0)) + float(item.get("height", 0)) / 2)
                           for item in line) / len(line)
        ) <= max(8.0, 0.65 * max(height, max(float(item.get("height", 1)) for item in line)))), None)
        if match is None:
            lines.append([word])
        else:
            match.append(word)
    phrases: list[dict[str, Any]] = list(words)
    for line in lines:
        ordered = sorted(line, key=lambda item: float(item.get("left", 0)))
        for start in range(len(ordered)):
            group = [ordered[start]]
            for end in range(start + 1, min(len(ordered), start + 4)):
                previous = group[-1]
                current = ordered[end]
                prev_right = float(previous.get("left", 0)) + float(previous.get("width", 0))
                gap = float(current.get("left", 0)) - prev_right
                line_height = max(float(previous.get("height", 1)), float(current.get("height", 1)))
                if gap > max(14.0, 1.6 * line_height):
                    break
                group.append(current)
                left = min(float(item.get("left", 0)) for item in group)
                top = min(float(item.get("top", 0)) for item in group)
                right = max(float(item.get("left", 0)) + float(item.get("width", 0)) for item in group)
                bottom = max(float(item.get("top", 0)) + float(item.get("height", 0)) for item in group)
                phrases.append({
                    "label": " ".join(str(item.get("label") or "").strip() for item in group),
                    "left": int(left), "top": int(top),
                    "width": max(1, int(right-left)), "height": max(1, int(bottom-top)),
                    "confidence": round(sum(float(item.get("confidence") or 0) for item in group) / len(group), 2),
                    "merged_ocr_phrase": True,
                })
    # Stable ordering: phrase matches are preferred where text is equivalent,
    # without dropping the original word boxes needed by existing OCR tap flows.
    return [item for item in phrases if item.get("merged_ocr_phrase")] + words


def _relation(dx: float, dy: float) -> str:
    if abs(dx) >= abs(dy):
        return "right" if dx > 0 else "left"
    return "below" if dy > 0 else "above"


def capture_relative_geometry(
    label: str,
    target_box: dict[str, int],
    regions: list[dict[str, Any]],
    screen_width: int,
    screen_height: int,
) -> list[dict[str, Any]]:
    """Describe the target relative to nearby headers and sibling controls."""
    target = {"left": target_box["left"], "top": target_box["top"],
              "width": target_box["width"], "height": target_box["height"]}
    tx, ty = _center(target)
    candidates: list[tuple[float, dict[str, Any]]] = []
    for region in merge_ocr_regions(regions):
        other_label = str(region.get("label") or "").strip()
        if not other_label or other_label.casefold() == label.casefold():
            continue
        ox, oy = _center(region)
        # Store the target's position relative to the anchor, not the inverse.
        dx, dy = tx - ox, ty - oy
        distance = math.sqrt((dx / max(1, screen_width)) ** 2 + (dy / max(1, screen_height)) ** 2)
        if distance <= 0.48:
            candidates.append((distance, {
                "relative_to": other_label[:80],
                "relation": _relation(dx, dy),
                "dx_pct": round(dx / max(1, screen_width), 6),
                "dy_pct": round(dy / max(1, screen_height), 6),
                "anchor_kind": "header" if re.search(r"healing pool|modal|event center|research lab|"
                                                      r"building|alliance|cave|dream manor", other_label, re.I)
                               else "sibling",
            }))
    candidates.sort(key=lambda item: item[0])
    return [item[1] for item in candidates[:4]]


def resolution_matches(
    source_width: int, source_height: int, target_width: int, target_height: int,
    tolerance: float = RESOLUTION_ASPECT_TOLERANCE,
) -> bool:
    if min(source_width, source_height, target_width, target_height) <= 0:
        return False
    source_ratio = source_width / source_height
    target_ratio = target_width / target_height
    return abs(source_ratio - target_ratio) <= max(0.0, float(tolerance))


def detect_grid_cells(
    image: Image.Image,
    bounds: dict[str, int] | None = None,
    rows: int | None = None,
    columns: int | None = None,
    *,
    game: str = "generic",
    regions: list[dict[str, Any]] | None = None,
    red_dots: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Parse a known 2D board into stable cell boxes and badge/signature data.

    Grid dimensions are explicit by design; Society Simulation's already-tested
    layout is the only built-in dimension (7x9). Other mini-games can supply the
    currently visible row/column counts or OCR-derived bounds.
    """
    if not isinstance(image, Image.Image) or image.width < 16 or image.height < 16:
        return []
    key = re.sub(r"[^a-z0-9]+", "_", str(game).casefold()).strip("_")
    if rows is None and columns is None and key in {"society_simulation", "society"}:
        rows, columns = 7, 9
    if not rows or not columns or rows < 1 or columns < 1 or rows > 40 or columns > 40:
        return []
    if bounds is None:
        bounds = {"left": 0, "top": 0, "width": image.width, "height": image.height}
    left = max(0, min(image.width - 1, int(bounds.get("left", 0))))
    top = max(0, min(image.height - 1, int(bounds.get("top", 0))))
    width = max(1, min(image.width - left, int(bounds.get("width", image.width - left))))
    height = max(1, min(image.height - top, int(bounds.get("height", image.height - top))))
    output: list[dict[str, Any]] = []
    regions = merge_ocr_regions(regions)
    red_dots = red_dots or []
    for row in range(int(rows)):
        y1 = top + round(row * height / rows)
        y2 = top + round((row + 1) * height / rows)
        for column in range(int(columns)):
            x1 = left + round(column * width / columns)
            x2 = left + round((column + 1) * width / columns)
            crop = image.crop((x1, y1, max(x1 + 1, x2), max(y1 + 1, y2)))
            stats = ImageStat.Stat(crop.convert("RGB"))
            texture = sum(stats.stddev) / 3.0
            occupied_pct = round(_clamp(texture / 72.0) * 100.0, 1)
            cell_regions = []
            for region in regions:
                rx, ry = _center(region)
                if x1 <= rx <= x2 and y1 <= ry <= y2:
                    cell_regions.append(region)
            labels = " ".join(str(r.get("label") or "") for r in cell_regions)
            badge_match = _BADGE_TEXT.search(labels)
            red_dot = any(
                x1 <= float(dot.get("center_x", dot.get("left", -1))) <= x2
                and y1 <= float(dot.get("center_y", dot.get("top", -1))) <= y2
                for dot in red_dots
            )
            if red_dot:
                badge_state = "Red-Dot"
            elif badge_match:
                value = badge_match.group(1).casefold().replace("red dot", "Red-Dot").replace("red-dot", "Red-Dot")
                badge_state = value.title() if value.casefold() != "red-dot" else "Red-Dot"
            elif occupied_pct >= 8.0:
                badge_state = f"Occupied {occupied_pct:.0f}%"
            else:
                badge_state = "Unknown"
            output.append({
                "game": key or "generic", "row": row, "column": column,
                "bounds": {"left": x1, "top": y1, "width": max(1, x2 - x1), "height": max(1, y2 - y1)},
                "center": {"x": round((x1 + x2) / 2, 2), "y": round((y1 + y2) / 2, 2)},
                "x_pct": round(((x1 + x2) / 2) / image.width, 6),
                "y_pct": round(((y1 + y2) / 2) / image.height, 6),
                "dhash": perceptual_dhash(crop),
                "signature": perceptual_dhash(crop),
                "occupied_pct": occupied_pct,
                "badge_state": badge_state,
            })
    return output


def detect_map_pins(
    image: Image.Image,
    regions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return normalized pin locations and OCR badge states for pheromone/radar maps."""
    if not isinstance(image, Image.Image):
        return []
    try:
        from .vision_detectors import detect_pheromone_map_pins
        raw = detect_pheromone_map_pins(image)
    except Exception:
        raw = []
    regions = [r for r in (regions or []) if isinstance(r, dict)]
    pins: list[dict[str, Any]] = []
    for index, pin in enumerate(raw):
        cx = float(pin.get("center_x", 0))
        cy = float(pin.get("center_y", 0))
        radius = max(3, int(pin.get("radius", 12)))
        crop = image.crop((max(0, int(cx-radius)), max(0, int(cy-radius)),
                           min(image.width, int(cx+radius)), min(image.height, int(cy+radius))))
        nearby = [r for r in regions if abs(_center(r)[0]-cx) <= radius*2 and abs(_center(r)[1]-cy) <= radius*2]
        labels = " ".join(str(r.get("label") or "") for r in nearby)
        badge = _BADGE_TEXT.search(labels)
        pins.append({
            **pin, "pin_id": str(pin.get("id") or f"pin-{index+1}"),
            "x_pct": round(cx / max(1, image.width), 6),
            "y_pct": round(cy / max(1, image.height), 6),
            "dhash": perceptual_dhash(crop) if crop.width and crop.height else None,
            "badge_state": badge.group(1).title() if badge else "Unknown",
        })
    return pins


def detect_progress_bars(
    image: Image.Image,
    regions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Estimate progress fills from OCR-anchored horizontal bar regions."""
    if not isinstance(image, Image.Image):
        return []
    output: list[dict[str, Any]] = []
    for region in merge_ocr_regions(regions):
        label = str(region.get("label") or "").strip()
        percent = re.search(r"(\d{1,3})\s*%", label)
        if not percent and not re.search(r"progress|occupied|charge|energy|durability|health", label, re.I):
            continue
        left, top, right, bottom = _rect(region, image.width, image.height)
        if right - left < 8 or bottom - top < 2:
            continue
        crop = image.crop((left, top, right, bottom)).convert("RGB")
        y = crop.height // 2
        filled = 0
        total = crop.width
        for x in range(total):
            r, g, b = crop.getpixel((x, y))
            saturation = (max(r, g, b) - min(r, g, b)) / 255.0
            if saturation >= 0.20 or max(r, g, b) <= 95:
                filled += 1
            else:
                break
        measured = round(filled / max(1, total) * 100.0, 1)
        value = min(100, int(percent.group(1))) if percent else measured
        output.append({
            "label": label or "Progress",
            "bounds": {"left": left, "top": top, "width": right-left, "height": bottom-top},
            "progress_pct": value, "measured_fill_pct": measured,
            "source": "ocr_percent" if percent else "pixel_fill_estimate",
        })
    return output


def detect_tactical_signals(
    image: Image.Image | None,
    regions: list[dict[str, Any]] | None = None,
    screen_text: str = "",
) -> dict[str, Any]:
    """Passively scan edge/overlay threats and free actions without tapping."""
    regions = merge_ocr_regions(regions)
    labels = " ".join(str(r.get("label") or "") for r in regions)
    combined = f"{screen_text} {labels}"
    border = {"alert": False}
    if isinstance(image, Image.Image):
        try:
            from .vision_detectors import detect_incoming_attack_border
            border = detect_incoming_attack_border(image)
        except Exception:
            border = {"alert": False, "reason": "border_detector_unavailable"}
    text_threat = bool(_ATTACK_TEXT.search(combined))
    opportunistic: list[dict[str, Any]] = []
    for region in regions:
        label = str(region.get("label") or "").strip()
        if not label:
            continue
        if _HELP_TEXT.search(label):
            kind = "alliance_help"
        elif _HARVEST_TEXT.search(label):
            kind = "nest_harvest"
        else:
            continue
        left, top, width, height = (
            float(region.get("left", 0)), float(region.get("top", 0)),
            float(region.get("width", 0)), float(region.get("height", 0)),
        )
        covered_by_phrase = any(
            prior.get("kind") == kind
            and bool(prior.get("_merged_phrase"))
            and float(prior["bounds"].get("left", 0)) <= left
            and float(prior["bounds"].get("top", 0)) <= top
            and float(prior["bounds"].get("left", 0)) + float(prior["bounds"].get("width", 0)) >= left + width
            and float(prior["bounds"].get("top", 0)) + float(prior["bounds"].get("height", 0)) >= top + height
            for prior in opportunistic
        )
        if covered_by_phrase:
            continue
        confidence = float(region.get("confidence") or 0)
        if confidence > 1:
            confidence /= 100.0
        if confidence < 0.72:
            continue
        opportunistic.append({
            "kind": kind, "label": label,
            "bounds": {key: int(region.get(key, 0) or 0) for key in ("left", "top", "width", "height")},
            "confidence": round(_clamp(confidence), 4),
            "tap_policy": "defer_to_current_routine_state_path",
            "_merged_phrase": bool(region.get("merged_ocr_phrase")),
        })
    incoming = bool(border.get("alert") or text_threat)
    return {
        "incoming_attack": incoming,
        "priority": "high" if incoming else "none",
        "reason": (
            "red_edge_pulse" if border.get("alert") else
            "attack_overlay_ocr" if text_threat else None
        ),
        "border": border,
        "opportunistic_candidates": opportunistic[:24],
    }


class VisionIntelligenceV3:
    """Thread-safe rolling frame memory shared by all emulator slots."""

    def __init__(
        self,
        graph_path: str | Path | None = None,
        freeze_timeout_seconds: float = FREEZE_WATCHDOG_SECONDS,
    ):
        self.graph_path = Path(graph_path or (Path(__file__).resolve().parents[1] / "data" / "ui_graph.json"))
        self.freeze_timeout_seconds = max(3.0, float(freeze_timeout_seconds))
        self._lock = threading.RLock()
        self._frames: dict[str, deque[dict[str, Any]]] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._armed_at: dict[str, float] = {}
        self._threat_active: set[str] = set()

    def arm_watchdog(self, instance_id: str, now: float | None = None) -> None:
        with self._lock:
            self._armed_at[str(instance_id)] = float(now if now is not None else time.monotonic())

    def disarm_watchdog(self, instance_id: str) -> None:
        with self._lock:
            self._armed_at.pop(str(instance_id), None)

    def observe_frame(
        self,
        instance_id: str,
        image: Image.Image,
        regions: list[dict[str, Any]] | None = None,
        screen_text: str = "",
        *,
        screen_state: str = "unknown",
        confidence: float = 0.0,
        active: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(image, Image.Image):
            return self.status(instance_id)
        key = str(instance_id)
        timestamp = float(now if now is not None else time.monotonic())
        reduced = image.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
        with self._lock:
            frames = self._frames.setdefault(key, deque(maxlen=FRAME_BUFFER_SIZE))
            if frames and timestamp - float(frames[-1]["at"]) < FRAME_SAMPLE_INTERVAL_SECONDS:
                return dict(self._state.get(key) or {
                    "instance_id": key, "confidence_pct": 0.0,
                    "active_screen_state": str(screen_state or "unknown"),
                    "temporal_state": "Stable", "frame_count": len(frames),
                    "last_verified_action": "No verified action yet",
                    "tactical": {"incoming_attack": False, "opportunistic_candidates": []},
                })
            delta = _pixel_delta(frames[-1]["image"], reduced) if frames else 0.0
            if frames and delta >= MOTION_DELTA_THRESHOLD:
                motion_at = timestamp
            else:
                motion_at = float(frames[-1].get("motion_at", timestamp)) if frames else timestamp
            fingerprint = perceptual_dhash(image)
            frames.append({
                "image": reduced, "at": timestamp, "delta": delta,
                "motion_at": motion_at, "fingerprint": fingerprint,
            })
            armed_at = self._armed_at.get(key)
            latest_motion_at = float(frames[-1].get("motion_at", timestamp)) if frames else timestamp
            frozen = bool(
                active and armed_at is not None and len(frames) == FRAME_BUFFER_SIZE
                and timestamp - armed_at >= self.freeze_timeout_seconds
                and timestamp - latest_motion_at >= self.freeze_timeout_seconds
                and all(float(item.get("delta", 0)) <= _FREEZE_DELTA_THRESHOLD for item in list(frames)[1:])
            )
            temporal = "Transitioning" if delta >= MOTION_DELTA_THRESHOLD else "Stable"
            if frozen:
                temporal = "Frozen"
            wait_seconds = round(0.6 + 0.6 * _clamp(delta / 0.08), 2) if temporal == "Transitioning" else 0.0

        tactical = detect_tactical_signals(image, regions, screen_text)
        with self._lock:
            was_threat_active = key in self._threat_active
            if tactical["incoming_attack"]:
                self._threat_active.add(key)
            else:
                self._threat_active.discard(key)
            tactical["newly_detected"] = bool(tactical["incoming_attack"] and not was_threat_active)
            tactical["cleared"] = bool(not tactical["incoming_attack"] and was_threat_active)
            previous = self._state.get(key, {})
            last_verified = previous.get("last_verified_action", "No verified action yet")
            status = {
                "instance_id": key,
                "confidence": round(_clamp(float(confidence)), 4),
                "confidence_pct": round(_clamp(float(confidence)) * 100, 1),
                "active_screen_state": str(screen_state or "unknown"),
                "temporal_state": temporal,
                "wait_seconds": wait_seconds,
                "frame_count": len(frames),
                "frame_buffer": [
                    {"age_seconds": round(max(0.0, timestamp - item["at"]), 3),
                     "dhash": item["fingerprint"], "delta": round(float(item["delta"]), 6)}
                    for item in frames
                ],
                "pixel_delta": round(delta, 6),
                "freeze_detected": frozen,
                "tactical": tactical,
                "last_verified_action": last_verified,
                "last_frame_at": _utc_now(),
                "resolution": [image.width, image.height],
                "active": bool(active),
            }
            self._state[key] = status
            return dict(status)

    def record_verified_action(
        self, instance_id: str, label: str, screen_state: str | None = None,
    ) -> None:
        key = str(instance_id)
        with self._lock:
            status = self._state.setdefault(key, {"instance_id": key})
            status["last_verified_action"] = str(label or "Unknown action")[:100]
            status["last_verified_at"] = _utc_now()
            if screen_state:
                status["active_screen_state"] = str(screen_state)
            status["temporal_state"] = "Stable"
            self._armed_at.pop(key, None)

    def verify_post_tap(
        self,
        before_image: Image.Image | None,
        after_image: Image.Image | None,
        *,
        overlay_blocked: bool = False,
    ) -> dict[str, Any]:
        if overlay_blocked:
            return {"verified": False, "reason": "blocked_overlay", "retry_allowed": False}
        if before_image is None or after_image is None:
            return {"verified": False, "reason": "missing_verification_frame", "retry_allowed": False}
        before_hash, after_hash = perceptual_dhash(before_image), perceptual_dhash(after_image)
        delta = _pixel_delta(before_image, after_image)
        changed = before_hash != after_hash or delta >= MOTION_DELTA_THRESHOLD
        return {
            "verified": changed,
            "reason": "visual_transition_observed" if changed else "no_visual_transition",
            "before_dhash": before_hash, "after_dhash": after_hash,
            "pixel_delta": round(delta, 6),
            "retry_allowed": not changed,
        }

    @staticmethod
    def retry_is_safe(
        label: str,
        *,
        guardian_allowed: bool,
        same_control_visible: bool,
        after_blocked: bool = False,
    ) -> bool:
        normalized = re.sub(r"\s+", " ", str(label or "").casefold()).strip()
        return bool(
            guardian_allowed and same_control_visible and not after_blocked
            and normalized in _SAFE_RETRY_LABELS
        )

    def status(self, instance_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if instance_id is not None:
                value = self._state.get(str(instance_id))
                return dict(value) if value else {
                    "instance_id": str(instance_id), "confidence_pct": 0.0,
                    "active_screen_state": "unknown", "temporal_state": "Stable",
                    "last_verified_action": "No verified action yet", "frame_count": 0,
                    "tactical": {"incoming_attack": False, "opportunistic_candidates": []},
                }
            return {"instances": [dict(value) for value in self._state.values()]}

    def _write_landmark(
        self, node_id: str, landmark: dict[str, Any], brain: Any | None = None,
    ) -> dict[str, Any]:
        if brain is not None and callable(getattr(brain, "record_spatial_landmark", None)):
            return brain.record_spatial_landmark(node_id, landmark)
        try:
            payload = json.loads(self.graph_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("nodes"), dict):
                return {"saved": False, "reason": "invalid_ui_graph"}
            node = payload["nodes"].setdefault(str(node_id), {"node_id": str(node_id)})
            records = node.setdefault("spatial_landmarks", [])
            if not isinstance(records, list):
                records = []
                node["spatial_landmarks"] = records
            target_ratio = float(landmark.get("aspect_ratio") or (
                float(landmark.get("screen_width", 0)) / max(1, int(landmark.get("screen_height", 1)))
            ))
            records[:] = [item for item in records if not (
                isinstance(item, dict)
                and str(item.get("label", "")).casefold() == str(landmark["label"]).casefold()
                and abs(float(item.get("aspect_ratio") or 0) - target_ratio) <= RESOLUTION_ASPECT_TOLERANCE
            )]
            records.append(dict(landmark))
            node["updated_at"] = _utc_now()
            payload["updated_at"] = _utc_now()
            temporary = self.graph_path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.graph_path)
            return {"saved": True, "node_id": str(node_id), "landmark": dict(landmark)}
        except (OSError, ValueError, TypeError) as exc:
            return {"saved": False, "reason": str(exc)[:180]}

    def learn_known_screen_anchors(
        self,
        node_id: str,
        image: Image.Image,
        regions: list[dict[str, Any]] | None,
        *,
        brain: Any,
        minimum_confidence: float = 0.78,
        max_per_observation: int = 40,
    ) -> dict[str, Any]:
        """Seed missing spatial landmarks from confidently recognized known anchors.

        This is descriptive calibration only: it records what OCR observed and
        never authorizes a tap or overwrites an existing resolution-matched point.
        """
        if not node_id or not isinstance(image, Image.Image) or image.width < 64 or image.height < 64:
            return {"learned": 0, "labels": [], "reason": "invalid_screen_or_node"}
        if brain is None or not callable(getattr(brain, "graph", None)) or not callable(
            getattr(brain, "record_spatial_landmark", None)
        ):
            return {"learned": 0, "labels": [], "reason": "ui_brain_unavailable"}
        graph = brain.graph()
        node = (graph.get("nodes") or {}).get(str(node_id), {})
        anchors = [str(item).strip() for item in (node.get("anchors") or []) if str(item).strip()]
        if not anchors:
            return {"learned": 0, "labels": [], "reason": "no_known_screen_anchors"}
        existing = [
            item for item in (node.get("spatial_landmarks") or [])
            if isinstance(item, dict)
            and resolution_matches(
                int(item.get("screen_width", 0)), int(item.get("screen_height", 0)),
                image.width, image.height,
            )
        ]
        known = {str(item.get("label", "")).casefold() for item in existing}
        observed = merge_ocr_regions(regions)
        learned: list[str] = []
        pending: list[dict[str, Any]] = []
        # Exact-anchor fast path + already-known skip before any
        # difflib work: on a static screen every region is already
        # seeded, and this runs on the capture path.
        anchors_by_fold = {anchor.casefold(): anchor for anchor in anchors}
        if all(anchor.casefold() in known for anchor in anchors):
            return {"learned": 0, "labels": [], "reason": "anchors_already_seeded"}
        threshold = _clamp(minimum_confidence)
        for region in observed:
            if len(learned) >= max(1, int(max_per_observation)):
                break
            label = re.sub(r"\s+", " ", str(region.get("label") or "")).strip()
            if not label:
                continue
            try:
                confidence = float(region.get("confidence") or 0)
            except (TypeError, ValueError):
                continue
            confidence = confidence / 100.0 if confidence > 1 else confidence
            if confidence < threshold:
                continue
            exact = anchors_by_fold.get(label.casefold())
            if exact is not None:
                similarity, anchor_label = 1.0, exact
            elif label.casefold() in known:
                continue
            else:
                match = max(
                    ((difflib.SequenceMatcher(None, label.casefold(), anchor.casefold()).ratio(), anchor)
                     for anchor in anchors
                     if anchor.casefold() not in known),
                    default=(0.0, ""),
                )
                similarity, anchor_label = match
            if similarity < 0.90:
                continue
            canonical_label = str(anchor_label)
            if canonical_label.casefold() in known:
                continue
            try:
                left, top, right, bottom = _rect(region, image.width, image.height)
            except (TypeError, ValueError):
                continue
            region_width, region_height = right-left, bottom-top
            if region_width < 3 or region_height < 3:
                continue
            center_x, center_y = (left+right)/2, (top+bottom)/2
            crop_size = max(64, min(128, int(max(region_width, region_height) * 2.2)))
            crop_left = max(0, min(image.width-1, round(center_x-crop_size/2)))
            crop_top = max(0, min(image.height-1, round(center_y-crop_size/2)))
            crop_right = min(image.width, crop_left+crop_size)
            crop_bottom = min(image.height, crop_top+crop_size)
            crop = image.crop((crop_left, crop_top, crop_right, crop_bottom))
            relative = capture_relative_geometry(
                canonical_label,
                {"left": left, "top": top, "width": region_width, "height": region_height},
                regions or [], image.width, image.height,
            )
            landmark = {
                "landmark_id": f"auto:{node_id}:{canonical_label.casefold()}",
                "label": canonical_label,
                "x_pct": round(center_x/image.width, 6),
                "y_pct": round(center_y/image.height, 6),
                "width_pct": round(region_width/image.width, 6),
                "height_pct": round(region_height/image.height, 6),
                "template_width_pct": round(crop.width/image.width, 6),
                "template_height_pct": round(crop.height/image.height, 6),
                "screen_width": image.width, "screen_height": image.height,
                "aspect_ratio": round(image.width/image.height, 6),
                "template_dhash": perceptual_dhash(crop),
                "color_histogram": _color_histogram(crop),
                "relative_geometry": relative,
                "source": "auto_observed_anchor",
                "confidence": round(confidence * similarity, 4),
                "updated_at": _utc_now(),
            }
            pending.append(landmark)
            known.add(canonical_label.casefold())
            learned.append(canonical_label)
        if pending:
            # One batched graph write for the whole capture; brains
            # without the batch API (tests/fakes) keep per-item saves.
            batch = getattr(brain, "record_spatial_landmarks", None)
            if callable(batch):
                persistence = batch(str(node_id), pending)
                if not persistence.get("saved"):
                    return {"learned": 0, "labels": [],
                            "reason": "spatial_batch_not_saved"}
            else:
                saved_labels = []
                for landmark in pending:
                    persistence = brain.record_spatial_landmark(
                        str(node_id), landmark)
                    if persistence.get("saved"):
                        saved_labels.append(str(landmark["label"]))
                learned = saved_labels
        return {"learned": len(learned), "labels": learned, "reason": "observed_known_anchors"}

    def register_taught_action(
        self,
        action: dict[str, Any],
        image: Image.Image,
        regions: list[dict[str, Any]] | None = None,
        *,
        brain: Any | None = None,
    ) -> dict[str, Any]:
        """Enrich a Teach Mode point with normalized and relative spatial memory."""
        if not isinstance(action, dict) or not isinstance(image, Image.Image):
            return {"saved": False, "reason": "invalid_taught_action"}
        label = str(action.get("label") or "").strip()
        if not label or re.search(r"\b(?:buy|purchase|diamond|gem|attack player)\b", label, re.I):
            return {"saved": False, "reason": "blocked_or_missing_label"}
        try:
            x_pct, y_pct = float(action["x_pct"]), float(action["y_pct"])
        except (KeyError, TypeError, ValueError):
            return {"saved": False, "reason": "missing_normalized_coordinates"}
        center_x, center_y = round(x_pct * image.width), round(y_pct * image.height)
        left = max(0, min(image.width - 1, center_x - 32))
        top = max(0, min(image.height - 1, center_y - 32))
        right, bottom = min(image.width, left + 64), min(image.height, top + 64)
        crop = image.crop((left, top, right, bottom))
        box = {"left": left, "top": top, "width": right-left, "height": bottom-top}
        relative = capture_relative_geometry(label, box, regions or [], image.width, image.height)
        landmark = {
            "landmark_id": str(action.get("action_id") or f"{action.get('node_id')}:{label.casefold()}"),
            "label": label, "x_pct": round(x_pct, 6), "y_pct": round(y_pct, 6),
            "width_pct": round((right-left) / image.width, 6),
            "height_pct": round((bottom-top) / image.height, 6),
            "template_width_pct": round(crop.width / image.width, 6),
            "template_height_pct": round(crop.height / image.height, 6),
            "screen_width": image.width, "screen_height": image.height,
            "aspect_ratio": round(image.width / image.height, 6),
            "template_dhash": perceptual_dhash(crop),
            "color_histogram": _color_histogram(crop),
            "template_file": str(action.get("button_file") or "")[:100],
            "relative_geometry": relative,
            "source": "teach_mode", "confidence": 1.0,
            "updated_at": _utc_now(),
        }
        saved = self._write_landmark(str(action.get("node_id") or "learned_screen"), landmark, brain)
        return {"saved": bool(saved.get("saved", True)), "landmark": landmark, "persistence": saved}

    @staticmethod
    def _relative_geometry_score(
        expected: list[dict[str, Any]], candidate: dict[str, Any],
        regions: list[dict[str, Any]], width: int, height: int,
    ) -> float:
        if not expected:
            return 0.5
        cx, cy = _center(candidate)
        scores = []
        for relation in expected:
            name = str(relation.get("relative_to") or "").casefold()
            match = next((r for r in regions if name and name in str(r.get("label") or "").casefold()), None)
            if not match:
                continue
            ax, ay = _center(match)
            actual_dx, actual_dy = (cx-ax)/max(1,width), (cy-ay)/max(1,height)
            target_dx, target_dy = float(relation.get("dx_pct", 0)), float(relation.get("dy_pct", 0))
            distance = math.sqrt((actual_dx-target_dx)**2 + (actual_dy-target_dy)**2)
            scores.append(_clamp(1.0 - distance / 0.08))
        return sum(scores)/len(scores) if scores else 0.0

    def heal_landmark(
        self,
        node_id: str,
        label: str,
        image: Image.Image,
        regions: list[dict[str, Any]],
        *,
        guardian_approved: bool = False,
        brain: Any | None = None,
        max_shift: float = MAX_LAYOUT_SHIFT,
        graph: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Self-heal one known control only after two visual signals and Guardian approval."""
        if not guardian_approved:
            return {"healed": False, "reason": "resource_guardian_not_approved"}
        if not isinstance(image, Image.Image) or image.width < 64 or image.height < 64:
            return {"healed": False, "reason": "invalid_screen"}
        if graph is None:
            graph = brain.graph() if brain is not None and callable(getattr(brain, "graph", None)) else {}
        if not graph:
            try:
                graph = json.loads(self.graph_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                graph = {}
        node = (graph.get("nodes") or {}).get(str(node_id), {})
        landmarks = node.get("spatial_landmarks", []) if isinstance(node, dict) else []
        label_landmarks = [
            item for item in landmarks if isinstance(item, dict)
            and str(item.get("label", "")).casefold() == str(label).casefold()
        ]
        if not label_landmarks:
            return {"healed": False, "reason": "landmark_not_found"}
        landmark = next((
            item for item in label_landmarks
            if resolution_matches(
                int(item.get("screen_width", 0)), int(item.get("screen_height", 0)),
                image.width, image.height,
            )
        ), None)
        if not landmark:
            return {"healed": False, "reason": "resolution_not_matched"}
        old_x, old_y = float(landmark.get("x_pct", -1)), float(landmark.get("y_pct", -1))
        candidates = []
        for region in merge_ocr_regions(regions):
            candidate_label = str(region.get("label") or "").strip()
            if not candidate_label:
                continue
            text_score = difflib.SequenceMatcher(
                None, candidate_label.casefold(), str(label).casefold()
            ).ratio()
            if text_score < 0.84:
                continue
            left, top, right, bottom = _rect(region, image.width, image.height)
            x_pct = ((left+right)/2) / image.width
            y_pct = ((top+bottom)/2) / image.height
            dx, dy = x_pct-old_x, y_pct-old_y
            if abs(dx) > max_shift or abs(dy) > max_shift:
                continue
            # Avoid rewriting an already aligned landmark on every frame.
            if abs(dx) < 0.003 and abs(dy) < 0.003:
                continue
            crop = image.crop((left, top, right, bottom))
            candidate_hash = perceptual_dhash(crop)
            try:
                provided_template_score = float(region.get("template_score") or 0)
            except (TypeError, ValueError):
                provided_template_score = 0.0
            provided_template_score = provided_template_score / 100.0 if provided_template_score > 1 else provided_template_score
            center_x, center_y = _center(region)
            multiscale_score = _multiscale_template_score(
                image, center_x, center_y, landmark,
            )
            template_score = max(
                _hash_similarity(str(landmark.get("template_dhash") or ""), candidate_hash),
                multiscale_score,
                _clamp(provided_template_score),
            )
            hist_score = _histogram_similarity(
                list(landmark.get("color_histogram") or []), _color_histogram(crop)
            )
            geometry_score = self._relative_geometry_score(
                list(landmark.get("relative_geometry") or []), region, regions or [],
                image.width, image.height,
            )
            signals = sum((
                text_score >= 0.90,
                template_score >= 0.78,
                hist_score >= 0.78,
                geometry_score >= 0.78,
            ))
            score = 0.32*text_score + 0.28*template_score + 0.22*hist_score + 0.18*geometry_score
            if signals >= 2 and score >= 0.82:
                candidates.append((score, region, x_pct, y_pct, {
                    "text": round(text_score, 4), "template": round(template_score, 4),
                    "color_histogram": round(hist_score, 4), "relative_geometry": round(geometry_score, 4),
                    "corroborating_signals": signals,
                }))
        if not candidates:
            return {"healed": False, "reason": "no_candidate_passed_multi_signal_threshold"}
        candidates.sort(key=lambda item: item[0], reverse=True)
        score, region, x_pct, y_pct, breakdown = candidates[0]
        # Never accept a candidate too close in score to another possible control.
        if len(candidates) > 1 and score - candidates[1][0] < 0.08:
            return {"healed": False, "reason": "ambiguous_layout_candidates"}
        updated = dict(landmark)
        updated.update({
            "x_pct": round(x_pct, 6), "y_pct": round(y_pct, 6),
            "screen_width": image.width, "screen_height": image.height,
            "aspect_ratio": round(image.width/image.height, 6),
            "confidence": round(score, 4), "source": "vision_3_0_self_healed",
            "updated_at": _utc_now(), "last_shift": {
                "dx_pct": round(x_pct-old_x, 6), "dy_pct": round(y_pct-old_y, 6),
            },
        })
        persistence = self._write_landmark(str(node_id), updated, brain)
        healed = bool(persistence.get("saved", True))
        if healed:
            with self._lock:
                for slot_state in self._state.values():
                    resolution = slot_state.get("resolution") or []
                    if len(resolution) == 2 and resolution_matches(
                        int(landmark.get("screen_width", 0)), int(landmark.get("screen_height", 0)),
                        int(resolution[0]), int(resolution[1]),
                    ):
                        slot_state["temporal_state"] = "Healed"
                        slot_state["last_layout_heal"] = {
                            "node_id": str(node_id), "label": str(label),
                            "updated_at": _utc_now(), "confidence": round(score, 4),
                        }
        return {
            "healed": healed,
            "event": "Vision 3.0 Self-Healed Layout Shift",
            "node_id": str(node_id), "label": str(label),
            "old": {"x_pct": old_x, "y_pct": old_y},
            "new": {"x_pct": x_pct, "y_pct": y_pct},
            "confidence": round(score, 4), "evidence": breakdown,
            "resolution_matched": True, "persistence": persistence,
        }


vision_v3 = VisionIntelligenceV3()


@router.get("/status")
def api_vision_v3_status(instance_id: str | None = None):
    return vision_v3.status(instance_id)
