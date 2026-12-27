"""Bounded eight-direction map panning and safe menu scrolling."""
from __future__ import annotations

import random
import subprocess
import time
from typing import Any, Callable

from .calibrated_drag import plan_calibrated_drag
from .process_utils import run_hidden

DIRECTIONS = {
    "N": (0, -1), "NE": (1, -1), "E": (1, 0), "SE": (1, 1),
    "S": (0, 1), "SW": (-1, 1), "W": (-1, 0), "NW": (-1, -1),
}
SPIRAL_ORDER = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _quiet_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if __import__("os").name == "nt" else 0


def pan_world_map(
    adb_path: str,
    serial: str,
    direction: str,
    width: int,
    height: int,
    *,
    rng: random.Random | Any = random,
    runner: Callable[..., Any] = run_hidden,
    magnitude: float = 1.0,
) -> dict[str, Any]:
    """Perform one jittered ADB drag within the captured display bounds."""
    direction = str(direction or "").upper()
    if direction not in DIRECTIONS:
        raise ValueError("direction must be one of N, NE, E, SE, S, SW, W, NW")
    width, height = int(width), int(height)
    if width < 320 or height < 240:
        raise ValueError("screen dimensions are too small for safe map panning")
    magnitude = max(0.5, min(float(magnitude), 1.8))
    dx, dy = DIRECTIONS[direction]
    distance = int(min(width, height) * 0.27 * magnitude)
    center_x, center_y = width // 2, height // 2
    start_x = center_x - int(dx * distance * 0.48)
    start_y = center_y - int(dy * distance * 0.48)
    end_x = center_x + int(dx * distance * 0.48) + rng.randint(-12, 12)
    end_y = center_y + int(dy * distance * 0.48) + rng.randint(-12, 12)
    # Calibrated drag: the planner clamps inside the margin and derives
    # duration from distance at a resolution-independent velocity, so a
    # bigger nest does not fling the map faster than a smaller one.
    plan = plan_calibrated_drag(
        width, height,
        (start_x / width, start_y / height), (end_x / width, end_y / height),
        min_duration_ms=380, max_duration_ms=620,
    )
    start_x, start_y = plan.start
    end_x, end_y = plan.end
    duration = plan.duration_ms
    # Identity before input: canonical serial only, wrong/unproven
    # emulator refused with a named code and zero swipes sent.
    from .adb_stability import verify_input_identity
    serial = verify_input_identity(adb_path, serial)
    command = [
        adb_path, "-s", serial, "shell", "input", "swipe",
        str(start_x), str(start_y), str(end_x), str(end_y), str(duration),
    ]
    result = runner(
        command, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=5, check=False, creationflags=_quiet_flags(),
    )
    if getattr(result, "returncode", 0) != 0:
        detail = str(getattr(result, "stderr", "") or "ADB swipe failed").strip()
        raise RuntimeError(detail[:240])
    return {
        "direction": direction,
        "start": [start_x, start_y],
        "end": [end_x, end_y],
        "duration_ms": duration,
        "distance_px": plan.distance_px,
        "calibrated_drag": True,
        "jitter_px": 12,
        "magnitude": magnitude,
    }


def spiral_search_world_map(
    adb_path: str,
    serial: str,
    width: int,
    height: int,
    *,
    capture: Callable[[], Any] | None = None,
    inspect: Callable[[Any], list[dict[str, Any]]] | None = None,
    max_rings: int = 3,
    rng: random.Random | Any = random,
    runner: Callable[..., Any] = run_hidden,
    pause_seconds: float = 0.35,
) -> dict[str, Any]:
    """Sweep eight directions in expanding rings, stopping at the first safe match.

    The inspect callback must return candidate dictionaries. Candidates marked
    occupied, unknown, or lacking explicit unoccupied=True are never returned
    as gather-ready targets.
    """
    rings = max(1, min(int(max_rings), 6))
    visited: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for ring in range(1, rings + 1):
        for direction in SPIRAL_ORDER:
            pan = pan_world_map(
                adb_path, serial, direction, width, height, rng=rng, runner=runner,
                magnitude=min(1.8, 1.0 + (ring - 1) * 0.25),
            )
            pan["ring"] = ring
            visited.append(pan)
            if pause_seconds:
                time.sleep(max(0.0, min(float(pause_seconds), 1.5)))
            if capture is None or inspect is None:
                continue
            frame = capture()
            for candidate in inspect(frame) or []:
                if candidate.get("unoccupied") is True and not candidate.get("occupied"):
                    candidates.append(candidate)
            if candidates:
                return {"visited": visited, "candidates": candidates, "complete": False}
    return {"visited": visited, "candidates": candidates, "complete": True}


def scroll_menu_until_target(
    adb_path: str,
    serial: str,
    width: int,
    height: int,
    target_labels: list[str],
    *,
    capture: Callable[[], Any],
    read_labels: Callable[[Any], list[str]],
    direction: str = "down",
    max_swipes: int = 6,
    runner: Callable[..., Any] = run_hidden,
) -> dict[str, Any]:
    """Scroll only within a conservative central list viewport; never free-scroll."""
    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    width, height = int(width), int(height)
    max_swipes = max(1, min(int(max_swipes), 10))
    target_set = {str(item).strip().casefold() for item in target_labels if str(item).strip()}
    if not target_set:
        raise ValueError("at least one exact target label is required")
    # Same lane as before (x 70%, y 72%<->48%); the planner calibrates
    # duration to the drag distance instead of a fixed 420ms fling.
    start_fraction, end_fraction = (0.72, 0.48) if direction == "down" else (0.48, 0.72)
    plan = plan_calibrated_drag(
        width, height, (0.70, start_fraction), (0.70, end_fraction),
    )
    from .adb_stability import verify_input_identity
    serial = verify_input_identity(adb_path, serial)
    swipes = 0
    for _ in range(max_swipes + 1):
        labels = [str(item).strip().casefold() for item in read_labels(capture())]
        matches = sorted(target_set.intersection(labels))
        if matches:
            return {"found": True, "matches": matches, "swipes": swipes}
        if swipes >= max_swipes:
            break
        result = runner(
            [adb_path, "-s", serial, "shell", "input", "swipe",
             *plan.swipe_args()],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5, check=False, creationflags=_quiet_flags(),
        )
        if getattr(result, "returncode", 0) != 0:
            raise RuntimeError(str(getattr(result, "stderr", "") or "ADB scroll failed")[:240])
        swipes += 1
        time.sleep(0.18)
    return {"found": False, "matches": [], "swipes": swipes}


def reverse_pan_path(
    adb_path: str, serial: str, width: int, height: int,
    visited: list[dict[str, Any]], *, rng: random.Random | Any = random,
    runner: Callable[..., Any] = run_hidden,
) -> list[dict[str, Any]]:
    """Best-effort recentering by reversing the recorded gesture sequence."""
    opposite = {"N": "S", "NE": "SW", "E": "W", "SE": "NW",
                "S": "N", "SW": "NE", "W": "E", "NW": "SE"}
    result = []
    for item in reversed(visited):
        result.append(pan_world_map(
            adb_path, serial, opposite[item["direction"]], width, height,
            rng=rng, runner=runner, magnitude=float(item.get("magnitude", 1.0)),
        ))
    return result
