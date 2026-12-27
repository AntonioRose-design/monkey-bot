"""Calibrated drag planning for ADB swipe gestures (Beard, 2026-12-27).

One planner replaces per-call-site drag math: coordinates come from
resolution-independent fractions, duration comes from a target velocity
expressed as a fraction of the smaller screen dimension per second (so the
same gesture moves at the same relative speed on every nest resolution),
and a measured-movement correction lets a caller that can observe how far
content actually moved converge on the intended distance instead of
guessing.  Invalid input fails closed with ValueError and zero gestures
sent; nothing here talks to ADB.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

MIN_SCALE = 0.5
MAX_SCALE = 1.8
# One observation may correct the scale by at most this factor either way,
# so a single bad measurement cannot swing the next drag wildly.
MAX_CORRECTION_STEP = 1.5


@dataclass(frozen=True)
class DragPlan:
    start_x: int
    start_y: int
    end_x: int
    end_y: int
    duration_ms: int
    distance_px: float
    scale: float

    @property
    def start(self) -> tuple[int, int]:
        return (self.start_x, self.start_y)

    @property
    def end(self) -> tuple[int, int]:
        return (self.end_x, self.end_y)

    def swipe_args(self) -> list[str]:
        """ADB ``input swipe`` arguments for this plan."""
        return [str(self.start_x), str(self.start_y),
                str(self.end_x), str(self.end_y), str(self.duration_ms)]


def _finite(value: float, name: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def plan_calibrated_drag(
    width: int,
    height: int,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    scale: float = 1.0,
    target_velocity_fraction: float = 0.65,
    min_duration_ms: int = 350,
    max_duration_ms: int = 900,
    margin_px: int = 24,
) -> DragPlan:
    """Plan one drag from screen fractions at a calibrated velocity.

    ``start``/``end`` are (x, y) fractions of the captured display.
    ``scale`` multiplies the drag vector (see :func:`calibrate_drag_scale`)
    before the end point is clamped inside ``margin_px`` of every edge.
    A drag that ends up too short to be a deliberate gesture raises
    ValueError instead of degenerating into a tap.
    """
    width, height = int(width), int(height)
    if width < 160 or height < 160:
        raise ValueError("screen dimensions are too small for a calibrated drag")
    scale = _finite(scale, "scale")
    if not MIN_SCALE <= scale <= MAX_SCALE:
        raise ValueError(f"scale must be within {MIN_SCALE}..{MAX_SCALE}")
    velocity_fraction = _finite(target_velocity_fraction, "target_velocity_fraction")
    if not 0.1 <= velocity_fraction <= 2.0:
        raise ValueError("target_velocity_fraction must be within 0.1..2.0")
    if not 50 <= int(min_duration_ms) <= int(max_duration_ms) <= 5000:
        raise ValueError("duration bounds must satisfy 50 <= min <= max <= 5000")
    margin = max(0, min(int(margin_px), min(width, height) // 4))
    points = []
    for name, point in (("start", start), ("end", end)):
        fx, fy = (_finite(point[0], f"{name} x"), _finite(point[1], f"{name} y"))
        if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
            raise ValueError(f"{name} fractions must be within 0..1")
        points.append((fx * width, fy * height))
    (start_x, start_y), (raw_end_x, raw_end_y) = points
    end_x = start_x + (raw_end_x - start_x) * scale
    end_y = start_y + (raw_end_y - start_y) * scale

    def clamp(value: float, limit: int) -> int:
        return int(round(max(margin, min(limit - margin, value))))

    plan_start = (clamp(start_x, width), clamp(start_y, height))
    plan_end = (clamp(end_x, width), clamp(end_y, height))
    distance = math.hypot(plan_end[0] - plan_start[0], plan_end[1] - plan_start[1])
    if distance < max(12.0, min(width, height) * 0.02):
        raise ValueError("calibrated drag distance is too short; refusing a tap-like gesture")
    velocity_px_s = velocity_fraction * min(width, height)
    duration = int(round(distance / velocity_px_s * 1000.0))
    duration = max(int(min_duration_ms), min(int(max_duration_ms), duration))
    return DragPlan(
        start_x=plan_start[0], start_y=plan_start[1],
        end_x=plan_end[0], end_y=plan_end[1],
        duration_ms=duration, distance_px=round(distance, 1), scale=scale,
    )


def calibrate_drag_scale(
    *,
    intended_px: float,
    observed_px: float,
    current_scale: float = 1.0,
) -> float:
    """Correct the drag scale from one measured movement.

    If content moved less than intended the next drag is lengthened, and
    vice versa, by at most ``MAX_CORRECTION_STEP`` per observation and
    never outside ``MIN_SCALE..MAX_SCALE``.  Zero observed movement is a
    named failure for the caller to park on, not a reason to drag harder
    blind, so it raises ValueError.
    """
    intended = _finite(intended_px, "intended_px")
    observed = _finite(observed_px, "observed_px")
    current = _finite(current_scale, "current_scale")
    if intended <= 0:
        raise ValueError("intended_px must be positive")
    if observed <= 0:
        raise ValueError("observed_px must be positive; no movement is a failure, not a calibration")
    if not MIN_SCALE <= current <= MAX_SCALE:
        raise ValueError(f"current_scale must be within {MIN_SCALE}..{MAX_SCALE}")
    correction = max(1.0 / MAX_CORRECTION_STEP,
                     min(MAX_CORRECTION_STEP, intended / observed))
    return round(max(MIN_SCALE, min(MAX_SCALE, current * correction)), 4)
