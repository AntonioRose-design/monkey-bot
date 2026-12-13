"""OCR-first Colony Action phase matching for the local direct runtime."""
from __future__ import annotations

import re
from typing import Any

COLONY_ACTION_PHASES = (
    "Building Power",
    "Evolution / Research",
    "Troop Training",
    "Hatch Specialized Ants",
    "Gather Resources",
)

ROUTINE_PHASES = {
    "building_upgrading": "Building Power",
    "research": "Evolution / Research",
    "train_ants": "Troop Training",
    "hatch_special_ants": "Hatch Specialized Ants",
    "specialized_ant": "Hatch Specialized Ants",
    "insect_farm": "Hatch Specialized Ants",
    "gather_resources": "Gather Resources",
    "collect_resources": "Gather Resources",
    "resource_output_boost": "Gather Resources",
}

def _normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())

def phase_for_routine(routine_key: str) -> str | None:
    return ROUTINE_PHASES.get(str(routine_key or "").strip())

def _phase_matches(text: str) -> list[str]:
    value = _normalized(text)
    matches = []
    if "buildingpower" in value:
        matches.append("Building Power")
    if "evolution" in value and "research" in value:
        matches.append("Evolution / Research")
    if "trooptraining" in value:
        matches.append("Troop Training")
    if "hatchspecializedant" in value:
        matches.append("Hatch Specialized Ants")
    if "gatherresources" in value:
        matches.append("Gather Resources")
    return matches

def _countdown_seconds(text: str) -> int | None:
    matches = re.findall(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)", str(text or ""))
    if not matches:
        return None
    first, second, third = matches[-1]
    if third:
        hours, minutes, seconds = int(first), int(second), int(third)
    else:
        hours, minutes, seconds = 0, int(first), int(second)
    if minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds

def parse_colony_action_banner(inspection: dict[str, Any] | str | None) -> dict[str, Any] | None:
    """Require the Colony Action label and exactly one phase in the top-right area."""
    if isinstance(inspection, str):
        full_text, regions, image_size = inspection, None, None
    elif isinstance(inspection, dict):
        full_text = str(inspection.get("text") or "")
        raw_regions = inspection.get("raw_regions")
        regions = raw_regions if isinstance(raw_regions, list) and raw_regions else inspection.get("regions")
        image_size = getattr(inspection.get("image"), "size", None)
        if not image_size:
            width, height = inspection.get("screen_width"), inspection.get("screen_height")
            image_size = (int(width), int(height)) if width and height else None
    else:
        return None

    if isinstance(regions, list) and regions:
        if not image_size or len(image_size) != 2:
            return None
        screen_width, screen_height = int(image_size[0]), int(image_size[1])
        if screen_width < 1 or screen_height < 1:
            return None
        top_right_labels = []
        for region in regions:
            if not isinstance(region, dict):
                continue
            label = str(region.get("label") or region.get("text") or "").strip()
            if not label:
                continue
            try:
                left, top = float(region.get("left", -1)), float(region.get("top", -1))
                width, height = float(region.get("width", 0)), float(region.get("height", 0))
                confidence = float(region.get("confidence", 0))
            except (TypeError, ValueError):
                continue
            center_x, center_y = left + width / 2, top + height / 2
            if confidence >= 40 and center_x >= screen_width * 0.5 and center_y <= screen_height * 0.34:
                top_right_labels.append(label)
        banner_text = " ".join(top_right_labels)
        if "colonyaction" not in _normalized(banner_text):
            return None
    else:
        banner_text = full_text
        if "colonyaction" not in _normalized(banner_text):
            return None

    matches = _phase_matches(banner_text)
    if len(matches) != 1:
        return None
    countdown = _countdown_seconds(banner_text)
    return {
        "phase": matches[0],
        "banner_text": banner_text[:240],
        "countdown_seconds": countdown,
        "poll_seconds": min(15, max(2, countdown if countdown is not None else 8)),
    }

def phase_sync_decision(routine_key: str, banner: dict[str, Any] | None) -> dict[str, Any]:
    expected = phase_for_routine(routine_key)
    active = (banner or {}).get("phase")
    if expected is None:
        return {"allowed": True, "expected_phase": None, "active_phase": active,
                "reason": "routine_not_phase_gated", "poll_seconds": (banner or {}).get("poll_seconds", 8)}
    if not active:
        return {"allowed": False, "expected_phase": expected, "active_phase": None,
                "reason": "colony_action_banner_unavailable", "poll_seconds": (banner or {}).get("poll_seconds", 8)}
    allowed = active == expected
    return {"allowed": allowed, "expected_phase": expected, "active_phase": active,
            "reason": "matching_phase" if allowed else "waiting_for_matching_phase",
            "poll_seconds": (banner or {}).get("poll_seconds", 8)}

def select_phase_eligible_tasks(tasks: list[dict[str, Any]], banner: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Ordinary routines proceed; mismatched phase work remains queued."""
    active = (banner or {}).get("phase")
    return [
        task for task in tasks
        if phase_for_routine(str(task.get("routine_key") or "")) is None
        or phase_for_routine(str(task.get("routine_key") or "")) == active
    ]
