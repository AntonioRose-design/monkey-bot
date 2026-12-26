"""Fast, non-text visual cues for the MonkeyBot screen brain.

OpenCV is used when available; Pillow is the dependency-free fallback. All
coordinates returned by this module are in source-image pixels.
"""
from __future__ import annotations

from collections import deque
from statistics import median
from typing import Any

try:
    from PIL import Image, ImageFilter
except ImportError:  # Optional visual detector dependency.
    Image = ImageFilter = None


def region_is_in_centered_modal_zone(
    image_width: int,
    image_height: int,
    region: dict[str, Any],
    *,
    horizontal_margin: float = 0.16,
    vertical_margin: float = 0.12,
) -> bool:
    """Return whether an OCR box lies in the central content area used by modal dialogs.

    This is only a geometry filter. Callers must still establish monetization evidence
    from the OCR labels inside this region before treating it as a purchase modal.
    """
    if image_width <= 0 or image_height <= 0:
        return False
    width = int(region.get("width", 0))
    height = int(region.get("height", 0))
    if width <= 0 or height <= 0:
        return False
    center_x = int(region.get("left", 0)) + width / 2
    center_y = int(region.get("top", 0)) + height / 2
    return (
        image_width * horizontal_margin <= center_x <= image_width * (1 - horizontal_margin)
        and image_height * vertical_margin <= center_y <= image_height * (1 - vertical_margin)
    )


def _rgb_image(image: Image.Image) -> Image.Image:
    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL Image")
    return image.convert("RGB")


def _components(
    image: Image.Image,
    predicate,
    *,
    min_area: int,
    max_area: int,
    min_width: int = 2,
    min_height: int = 2,
    max_width: int | None = None,
    max_height: int | None = None,
) -> list[dict[str, Any]]:
    """Find connected color regions on a bounded 360px-wide working copy."""
    source = _rgb_image(image)
    original_width, original_height = source.size
    scale = min(1.0, 360.0 / max(1, original_width))
    width = max(1, int(original_width * scale))
    height = max(1, int(original_height * scale))
    work = source.resize((width, height), Image.Resampling.NEAREST)
    regions: list[dict[str, Any]] = []
    # OpenCV's connected-components pass is substantially faster on large frames.
    # It remains optional so stock installations need only Pillow.
    try:
        import cv2
        import numpy as np

        # Bundle 2026-12-24: a broken/partial cv2 (GUI build shadowing
        # headless) raised AttributeError mid-routine. Verify the API
        # surface first; anything missing degrades to Pillow below.
        from .opencv_health import opencv_usable
        if not opencv_usable(cv2):
            raise ImportError("cv2 present but required APIs missing")

        rgb = np.asarray(work, dtype=np.uint8)
        if predicate is _red:
            selected = (rgb[:, :, 0] >= 150) & (rgb[:, :, 1] <= 112) & (rgb[:, :, 2] <= 125) & (rgb[:, :, 0] >= rgb[:, :, 1] * 1.35) & (rgb[:, :, 0] >= rgb[:, :, 2] * 1.15)
        elif predicate is _green:
            selected = (rgb[:, :, 1] >= 105) & (rgb[:, :, 1] >= rgb[:, :, 0] * 1.22) & (rgb[:, :, 1] >= rgb[:, :, 2] * 1.15) & ((rgb[:, :, 1].astype(np.int16) - rgb[:, :, 0]) >= 28)
        elif predicate is _blue:
            selected = (rgb[:, :, 2] > 115) & (rgb[:, :, 2] > rgb[:, :, 0] * 1.22) & (rgb[:, :, 2] >= rgb[:, :, 1] * .92)
        elif predicate is _pheromone_blue:
            selected = (
                (rgb[:, :, 2] > 115) & (rgb[:, :, 2] > rgb[:, :, 0] * 1.22)
                & (rgb[:, :, 2] >= rgb[:, :, 1] * .92)
                & (rgb[:, :, 1] >= rgb[:, :, 0] * .65)
            )
        elif predicate is _pet_food_blue:
            selected = (
                (rgb[:, :, 2] >= 135)
                & (rgb[:, :, 2] > rgb[:, :, 0] * 1.55)
                & (rgb[:, :, 2] > rgb[:, :, 1] * 1.08)
            )
        elif predicate is _purple:
            selected = (
                (rgb[:, :, 0] >= 100) & (rgb[:, :, 2] >= 120)
                & (rgb[:, :, 0] >= rgb[:, :, 1] * 1.15)
                & (rgb[:, :, 2] >= rgb[:, :, 1] * 1.25)
                & (rgb[:, :, 2] >= rgb[:, :, 0] * .72)
                & (rgb[:, :, 0] >= rgb[:, :, 2] * .48)
            )
        else:
            selected = np.zeros((height, width), dtype=bool)
        count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
            selected.astype(np.uint8), connectivity=8,
        )
        for index in range(1, count):
            left, top, box_width, box_height, area = (int(v) for v in stats[index])
            if not (min_area <= area <= max_area):
                continue
            if box_width < min_width or box_height < min_height:
                continue
            if max_width is not None and box_width > max_width:
                continue
            if max_height is not None and box_height > max_height:
                continue
            regions.append({
                "left": round(left / scale), "top": round(top / scale),
                "width": max(1, round(box_width / scale)),
                "height": max(1, round(box_height / scale)), "area": area,
            })
        regions.sort(key=lambda item: item["area"], reverse=True)
        return regions
    except (ImportError, AttributeError, TypeError, ValueError):
        pass  # Pillow fallback below; broken cv2 never crashes a routine

    pixels = list(work.getdata())
    mask = bytearray(1 if predicate(*pixel) else 0 for pixel in pixels)
    seen = bytearray(width * height)
    for seed, value in enumerate(mask):
        if not value or seen[seed]:
            continue
        seen[seed] = 1
        queue = deque([seed])
        left = right = seed % width
        top = bottom = seed // width
        area = 0
        while queue:
            current = queue.popleft()
            x, y = current % width, current // width
            area += 1
            left, right = min(left, x), max(right, x)
            top, bottom = min(top, y), max(bottom, y)
            for ny in range(max(0, y - 1), min(height, y + 2)):
                row = ny * width
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    index = row + nx
                    if mask[index] and not seen[index]:
                        seen[index] = 1
                        queue.append(index)
        box_width, box_height = right - left + 1, bottom - top + 1
        if not (min_area <= area <= max_area):
            continue
        if box_width < min_width or box_height < min_height:
            continue
        if max_width is not None and box_width > max_width:
            continue
        if max_height is not None and box_height > max_height:
            continue
        regions.append({
            "left": round(left / scale),
            "top": round(top / scale),
            "width": max(1, round(box_width / scale)),
            "height": max(1, round(box_height / scale)),
            "area": area,
        })
    regions.sort(key=lambda item: item["area"], reverse=True)
    return regions


def _red(r: int, g: int, b: int) -> bool:
    return r >= 150 and g <= 112 and b <= 125 and r >= g * 1.35 and r >= b * 1.15


def _green(r: int, g: int, b: int) -> bool:
    return g >= 105 and g >= r * 1.22 and g >= b * 1.15 and (g - r) >= 28


def _blue(r: int, g: int, b: int) -> bool:
    return b > 115 and b > r * 1.22 and b >= g * .92


def _pet_food_blue(r: int, g: int, b: int) -> bool:
    """Require a saturated blue bag badge, not a generic pale/cyan HUD panel."""
    return b >= 135 and b > r * 1.55 and b > g * 1.08


def _purple(r: int, g: int, b: int) -> bool:
    return (
        r >= 100 and b >= 120
        and r >= g * 1.15 and b >= g * 1.25
        and b >= r * .72 and r >= b * .48
    )


def _pheromone_blue(r: int, g: int, b: int) -> bool:
    return _blue(r, g, b) and g >= r * .65


def detect_pet_food_bag_badges(image: Image.Image) -> list[dict[str, Any]]:
    """Find saturated blue Pet Food bag badges on the owned-pet portrait strip only.

    The detector deliberately excludes the rightmost slot and never infers a
    tap target from a question mark, Diamond price, or unbadged pet portrait.
    """
    source = _rgb_image(image)
    width, height = source.size
    candidates = _components(
        source, _pet_food_blue, min_area=8, max_area=1100,
        min_width=4, min_height=4, max_width=46, max_height=40,
    )
    badges: list[dict[str, Any]] = []
    for region in candidates:
        box_width = int(region["width"])
        box_height = int(region["height"])
        if not box_width or not box_height:
            continue
        center_x = float(region["left"]) + box_width / 2
        center_y = float(region["top"]) + box_height / 2
        aspect = box_width / box_height
        if not 0.52 <= aspect <= 1.95:
            continue
        if not width * 0.035 <= center_x <= width * 0.88:
            continue
        if not height * 0.70 <= center_y <= height * 0.985:
            continue
        badges.append({
            **region,
            "kind": "pet_food_bag_badge",
            "label": "Pet Food Bag Badge",
            "confidence": 100,
            "center_x": round(center_x, 2),
            "center_y": round(center_y, 2),
        })
    badges.sort(key=lambda item: item["center_x"])
    unique: list[dict[str, Any]] = []
    for badge in badges:
        duplicate = next((
            prior for prior in unique
            if abs(prior["center_x"] - badge["center_x"]) <= 12
            and abs(prior["center_y"] - badge["center_y"]) <= 12
        ), None)
        if duplicate is None:
            unique.append(badge)
    return unique[:12]


def detect_pheromone_map_pins(image: Image.Image) -> list[dict[str, Any]]:
    """Detect purple/blue circular Pheromone event pins, excluding fixed HUD overlays."""
    source = _rgb_image(image)
    width, height = source.size
    scale = min(1.0, 360.0 / max(1, width))
    candidates: list[dict[str, Any]] = []
    for color_name, predicate in (("blue", _pheromone_blue), ("purple", _purple)):
        regions = _components(
            source, predicate, min_area=16, max_area=1400,
            min_width=6, min_height=6, max_width=55, max_height=55,
        )
        for region in regions:
            box_width = int(region["width"])
            box_height = int(region["height"])
            if not box_width or not box_height:
                continue
            aspect = box_width / box_height
            center_x = float(region["left"]) + box_width / 2
            center_y = float(region["top"]) + box_height / 2
            work_area = float(region.get("area") or 0)
            fill_ratio = work_area / max(1.0, (box_width * scale) * (box_height * scale))
            if not .62 <= aspect <= 1.62 or not .14 <= fill_ratio <= 1.05:
                continue
            if not 14 <= min(box_width, box_height) <= 110:
                continue
            if center_x >= width * .82 and center_y <= height * .20:
                continue
            if center_x <= width * .34 and center_y >= height * .82:
                continue
            if center_y <= height * .055:
                continue
            candidates.append({
                **region,
                "kind": "pheromone_map_pin",
                "label": "Pheromone Event Pin",
                "color": color_name,
                "center_x": round(center_x, 2),
                "center_y": round(center_y, 2),
                "radius": round(min(box_width, box_height) / 2, 2),
                "fill_ratio": round(fill_ratio, 3),
            })
    candidates.sort(key=lambda item: (item["area"], item["fill_ratio"]), reverse=True)
    unique: list[dict[str, Any]] = []
    for candidate in candidates:
        duplicate = next((
            item for item in unique
            if ((item["center_x"] - candidate["center_x"]) ** 2
                + (item["center_y"] - candidate["center_y"]) ** 2) ** .5
            <= max(8.0, min(item["radius"], candidate["radius"]) * .70)
        ), None)
        if duplicate is None:
            unique.append(candidate)
    unique.sort(key=lambda item: (item["center_y"], item["center_x"]))
    return unique[:80]


def _pillow_event_rectangles(
    image: Image.Image, *, max_bottom: float = 1.0,
) -> list[dict[str, Any]]:
    """Detect card-like rectangle edges with Pillow; no optional CV dependency."""
    source = _rgb_image(image)
    scale = min(1.0, 360.0 / max(1, source.width))
    width = max(1, int(source.width * scale))
    height = max(1, int(source.height * scale))
    work = source.convert("L").resize((width, height), Image.Resampling.BILINEAR)
    edges = work.filter(ImageFilter.FIND_EDGES).point(lambda value: 255 if value >= 52 else 0)
    mask = bytearray(1 if value else 0 for value in edges.getdata())
    visited = bytearray(width * height)
    candidates: list[dict[str, Any]] = []
    for seed, active in enumerate(mask):
        if not active or visited[seed]:
            continue
        visited[seed] = 1
        queue = deque([seed])
        left = right = seed % width
        top = bottom = seed // width
        count = 0
        while queue:
            current = queue.popleft()
            x, y = current % width, current // width
            count += 1
            left = min(left, x)
            right = max(right, x)
            top = min(top, y)
            bottom = max(bottom, y)
            for ny in range(max(0, y - 1), min(height, y + 2)):
                row = ny * width
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    index = row + nx
                    if mask[index] and not visited[index]:
                        visited[index] = 1
                        queue.append(index)
        box_width, box_height = right - left + 1, bottom - top + 1
        density = count / max(1, box_width * box_height)
        ratio = box_width / max(1, box_height)
        if (count < 35 or box_width < 14 or box_height < 14
                or box_width > 145 or box_height > 145
                or not .48 <= ratio <= 1.55
                or not .025 <= density <= .62
                or bottom >= height * max_bottom):
            continue
        x, y = int(round(left / scale)), int(round(top / scale))
        bw, bh = int(round(box_width / scale)), int(round(box_height / scale))
        candidates.append({
            "left": x, "top": y, "width": bw, "height": bh,
            "center_x": x + bw / 2, "center_y": y + bh / 2,
            "area": bw * bh,
        })
    candidates.sort(key=lambda item: item["area"], reverse=True)
    unique: list[dict[str, Any]] = []
    for item in candidates:
        if any(
            abs(item["center_x"] - prior["center_x"]) <= max(8, min(item["width"], prior["width"]) * .22)
            and abs(item["center_y"] - prior["center_y"]) <= max(8, min(item["height"], prior["height"]) * .22)
            for prior in unique
        ):
            continue
        unique.append(item)
    return unique


def detect_event_tile_regions(image: Image.Image) -> list[dict[str, Any]]:
    """Detect plausible Dream Manor board tiles above the bottom tray.

    No fixed grid is assumed. A candidate set is returned only for compact,
    near-square cards with a consistent size; controls and the lower tray are
    excluded by the geometry bounds.
    """
    source = _rgb_image(image)
    try:
        import cv2
        import numpy as np
        gray = np.asarray(source.convert("L"), dtype=np.uint8)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 42, 126)
        contours, _hierarchy = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    except ImportError:
        contours = None
        cv2 = None
        np = None
    area_total = source.width * source.height
    found = []
    if contours is None:
        found = [
            item for item in _pillow_event_rectangles(source, max_bottom=.78)
            if item["left"] >= source.width * .025
            and item["left"] + item["width"] <= source.width * .975
        ]
    else:
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            area = width * height
            ratio = width / max(1, height)
            if (width < 24 or height < 24 or area < area_total * .001
                    or area > area_total * .055 or not .62 <= ratio <= 1.42):
                continue
            if y + height > source.height * .78:
                continue
            if x < source.width * .025 or x + width > source.width * .975:
                continue
            found.append({
                "left": int(x), "top": int(y), "width": int(width), "height": int(height),
                "center_x": x + width / 2, "center_y": y + height / 2,
                "area": area,
            })
    found.sort(key=lambda item: item["area"], reverse=True)
    unique = []
    for item in found:
        if any(
            abs(item["center_x"] - prior["center_x"]) <= max(6, min(item["width"], prior["width"]) * .22)
            and abs(item["center_y"] - prior["center_y"]) <= max(6, min(item["height"], prior["height"]) * .22)
            for prior in unique
        ):
            continue
        unique.append(item)
    if len(unique) < 3:
        return []
    # Reject a noisy contour set rather than turning arbitrary UI boxes into tiles.
    median_area = float(median([item["area"] for item in unique]))
    consistent = [
        item for item in unique
        if median_area * .48 <= item["area"] <= median_area * 1.85
    ]
    if len(consistent) < 3 or len(consistent) > 50:
        return []
    heights = [item["height"] for item in consistent]
    if max(heights) > min(heights) * 1.65:
        return []
    return [
        {key: item[key] for key in ("left", "top", "width", "height")}
        for item in sorted(consistent, key=lambda item: (item["top"], item["left"]))
    ]


def detect_event_card_grid(
    image: Image.Image, *, rows: int = 5, columns: int = 4,
) -> list[dict[str, Any]]:
    """Return a regular card grid only when image contours prove every cell.

    This intentionally returns an empty list without OpenCV or when spacing,
    dimensions, row counts, or column counts are ambiguous.
    """
    source = _rgb_image(image)
    try:
        import cv2
        import numpy as np
        gray = np.asarray(source.convert("L"), dtype=np.uint8)
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)
        edges = cv2.Canny(blurred, 48, 144)
        contours, _hierarchy = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    except ImportError:
        contours = None
        cv2 = None
        np = None
    image_area = source.width * source.height
    candidates = []
    if contours is None:
        candidates = [
            item for item in _pillow_event_rectangles(source)
            if item["left"] > 2 and item["top"] > 2
            and item["left"] + item["width"] < source.width - 2
            and item["top"] + item["height"] < source.height - 2
        ]
    else:
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            area = width * height
            ratio = width / max(1, height)
            if (width < 24 or height < 24 or area < image_area * .0015
                    or area > image_area * .065 or not .48 <= ratio <= 1.48):
                continue
            if x <= 2 or y <= 2 or x + width >= source.width - 2 or y + height >= source.height - 2:
                continue
            candidates.append({
                "left": int(x), "top": int(y), "width": int(width), "height": int(height),
                "center_x": x + width / 2, "center_y": y + height / 2,
                "area": area,
            })
    # Prefer the largest outer rectangle and suppress nested edge contours.
    candidates.sort(key=lambda item: item["area"], reverse=True)
    unique = []
    for item in candidates:
        if any(
            abs(item["center_x"] - prior["center_x"]) <= max(6, min(item["width"], prior["width"]) * .22)
            and abs(item["center_y"] - prior["center_y"]) <= max(6, min(item["height"], prior["height"]) * .22)
            for prior in unique
        ):
            continue
        unique.append(item)
    if len(unique) < rows * columns:
        return []
    median_height = float(median([item["height"] for item in unique]))
    row_tolerance = max(6.0, median_height * .42)
    ordered = sorted(unique, key=lambda item: (item["center_y"], item["center_x"]))
    row_groups: list[list[dict[str, Any]]] = []
    for item in ordered:
        target = next((group for group in row_groups
                       if abs(float(median([cell["center_y"] for cell in group])) - item["center_y"]) <= row_tolerance), None)
        if target is None:
            row_groups.append([item])
        else:
            target.append(item)
    valid_rows = [group for group in row_groups if len(group) == columns]
    if len(valid_rows) != rows:
        return []
    valid_rows.sort(key=lambda group: float(median([item["center_y"] for item in group])))
    flattened = []
    for group in valid_rows:
        group.sort(key=lambda item: item["center_x"])
        widths = [item["width"] for item in group]
        heights = [item["height"] for item in group]
        if max(widths) > min(widths) * 1.35 or max(heights) > min(heights) * 1.35:
            return []
        centers = [item["center_x"] for item in group]
        gaps = [centers[index + 1] - centers[index] for index in range(columns - 1)]
        if gaps and min(gaps) <= 0:
            return []
        if gaps and max(gaps) > min(gaps) * 1.55:
            return []
        flattened.extend(group)
    return [
        {key: item[key] for key in ("left", "top", "width", "height")}
        for item in flattened
    ]


def detect_red_dots(image: Image.Image) -> list[dict[str, Any]]:
    """Detect small crimson notification dots even when no text is present."""
    regions = _components(
        image, _red, min_area=5, max_area=500,
        min_width=3, min_height=3, max_width=48, max_height=48,
    )
    return [{**item, "kind": "red_notification_dot", "label": "!"} for item in regions[:80]]


def detect_green_actions(image: Image.Image) -> list[dict[str, Any]]:
    """Locate green Go/Claim/Free-style action surfaces without OCR text."""
    regions = _components(
        image, _green, min_area=22, max_area=24000,
        min_width=10, min_height=6,
    )
    return [{**item, "kind": "green_action_button", "label": "green action"} for item in regions[:60]]


def detect_close_x(image: Image.Image) -> list[dict[str, Any]]:
    """Find cross-shaped close glyphs in common modal close zones."""
    gray = _rgb_image(image).convert("L")
    original_width, original_height = gray.size
    scale = min(1.0, 320.0 / max(1, original_width))
    if scale < 1.0:
        gray = gray.resize(
            (max(1, int(original_width * scale)), max(1, int(original_height * scale))),
            Image.Resampling.NEAREST,
        )
    width, height = gray.size
    pixels = gray.load()
    zones = [
        (int(width * .72), 0, width, int(height * .43)),
        (int(width * .25), int(height * .72), int(width * .75), height),
    ]
    found: list[dict[str, Any]] = []
    # Largest probe radius is 8; centers must stay 9px from every edge or
    # pixels[cx +/- radius, cy +/- radius] indexes outside the image
    # (IndexError crashed brain preflight on bright edge pixels).
    margin = 9
    if width <= 2 * margin or height <= 2 * margin:
        return []
    for zone_left, zone_top, zone_right, zone_bottom in zones:
        # Coarse center sampling bounds CPU cost even on high-resolution frames.
        for cy in range(max(zone_top + margin, margin),
                        min(zone_bottom - margin, height - margin), 2):
            for cx in range(max(zone_left + margin, margin),
                            min(zone_right - margin, width - margin), 2):
                if pixels[cx, cy] < 190:
                    continue
                match_radius = None
                for radius in (4, 6, 8):
                    offsets = (-radius, -radius // 2, 0, radius // 2, radius)
                    diag_a = sum(pixels[cx + off, cy + off] >= 185 for off in offsets)
                    diag_b = sum(pixels[cx + off, cy - off] >= 185 for off in offsets)
                    if diag_a < 4 or diag_b < 4:
                        continue
                    # Contrast: a real bright X sits on a darker/coloured
                    # button, so the cardinal points between the strokes
                    # are materially darker than the glyph.  Without this,
                    # any bright panel/sky matched everywhere (12 false
                    # cues on a white frame) and traceback tapped cues[0],
                    # an arbitrary panel point.
                    cardinal = (
                        pixels[cx - radius, cy], pixels[cx + radius, cy],
                        pixels[cx, cy - radius], pixels[cx, cy + radius],
                    )
                    if sum(value <= 205 for value in cardinal) >= 3:
                        match_radius = radius
                        break
                if match_radius is None:
                    continue
                radius = match_radius
                box = {
                    "left": round((cx - radius) / scale), "top": round((cy - radius) / scale),
                    "width": max(1, round((radius * 2 + 1) / scale)),
                    "height": max(1, round((radius * 2 + 1) / scale)),
                    "kind": "close_x", "label": "Close X", "confidence": 0.78,
                }
                if not any(
                    abs(item["left"] - box["left"]) < 20
                    and abs(item["top"] - box["top"]) < 20
                    for item in found
                ):
                    found.append(box)
                if len(found) >= 12:
                    return found
    return found

def detect_occupied_tiles(image: Image.Image) -> list[dict[str, Any]]:
    """Detect colored player/alliance nameplate banners on the world map."""
    color_tests = (
        ("blue", _blue),
        ("red", _red),
        ("green", _green),
    )
    found: list[dict[str, Any]] = []
    for color_name, predicate in color_tests:
        for item in _components(
            image, predicate, min_area=18, max_area=20000,
            min_width=14, min_height=5,
        )[:100]:
            if item["width"] < item["height"] * 1.35:
                continue
            found.append({
                **item, "kind": "occupied_tile_banner",
                "owner_color": color_name, "label": f"{color_name} player banner",
            })
    return found


def detect_incoming_attack_border(image: Image.Image) -> dict[str, Any]:
    """Detect a red alert border using only the outer image bands."""
    source = _rgb_image(image)
    original_width, original_height = source.size
    scale = min(1.0, 480.0 / max(1, original_width))
    if scale < 1.0:
        source = source.resize(
            (max(1, int(original_width * scale)), max(1, int(original_height * scale))),
            Image.Resampling.NEAREST,
        )
    width, height = source.size
    pixels = source.load()
    band_x = max(2, int(width * 0.025))
    band_y = max(2, int(height * 0.025))
    red_count = total = 0
    for y in range(height):
        for x in range(width):
            if x < band_x or x >= width - band_x or y < band_y or y >= height - band_y:
                total += 1
                red_count += int(_red(*pixels[x, y]))
    ratio = red_count / max(1, total)
    return {
        "kind": "incoming_attack_border",
        "alert": ratio >= 0.16,
        "red_ratio": round(ratio, 4),
        "confidence": min(1.0, ratio / 0.28),
    }


def detect_visual_cues(image: Image.Image) -> dict[str, Any]:
    """Return all non-text visual detections in one pass-friendly structure."""
    return {
        "red_dots": detect_red_dots(image),
        "pheromone_pins": detect_pheromone_map_pins(image),
        "green_actions": detect_green_actions(image),
        "close_x": detect_close_x(image),
        "occupied_tiles": detect_occupied_tiles(image),
        "incoming_attack": detect_incoming_attack_border(image),
    }


def tile_is_unoccupied(image: Image.Image, tile_box: dict[str, int] | None = None) -> bool:
    """Fail closed: only a region with no detected nameplate is considered clear."""
    detections = detect_occupied_tiles(image)
    if tile_box:
        left, top = int(tile_box.get("left", 0)), int(tile_box.get("top", 0))
        right = left + int(tile_box.get("width", 0))
        bottom = top + int(tile_box.get("height", 0))
        detections = [
            item for item in detections
            if item["left"] < right and item["left"] + item["width"] > left
            and item["top"] < bottom and item["top"] + item["height"] > top
        ]
    return not detections

def detect_society_simulation_cells(
    image: Image.Image,
    board_bounds: dict[str, int],
    *,
    rows: int = 7,
    columns: int = 9,
) -> list[dict[str, Any]]:
    """Read a 7x9 Society Simulation board into stable, image-derived tile signatures.

    Bounds must be supplied by the caller from a screen already identified as
    Society Simulation. Empty/background cells receive no signature, so the
    merge planner cannot treat blank squares as matching items.
    """
    if rows != 7 or columns != 9:
        raise ValueError("Society Simulation board must be exactly 7 rows by 9 columns.")
    source = _rgb_image(image)
    left = max(0, int(board_bounds.get("left", 0)))
    top = max(0, int(board_bounds.get("top", 0)))
    width = min(source.width - left, int(board_bounds.get("width", 0)))
    height = min(source.height - top, int(board_bounds.get("height", 0)))
    if width <= 0 or height <= 0 or width / columns < 16 or height / rows < 16:
        return []
    cell_width = width / columns
    cell_height = height / rows
    cells: list[dict[str, Any]] = []
    for row in range(rows):
        for column in range(columns):
            cell_left = left + round(column * cell_width)
            cell_top = top + round(row * cell_height)
            cell_right = left + round((column + 1) * cell_width)
            cell_bottom = top + round((row + 1) * cell_height)
            inset_x = max(2, round((cell_right - cell_left) * 0.16))
            inset_y = max(2, round((cell_bottom - cell_top) * 0.16))
            crop = source.crop((
                cell_left + inset_x,
                cell_top + inset_y,
                max(cell_left + inset_x + 1, cell_right - inset_x),
                max(cell_top + inset_y + 1, cell_bottom - inset_y),
            ))
            sample = crop.resize((12, 12), Image.Resampling.BILINEAR)
            rgb_pixels = list(sample.getdata())
            gray = sample.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            gray_values = list(gray.getdata())
            mean_luma = sum(gray_values) / len(gray_values)
            variance = sum((value - mean_luma) ** 2 for value in gray_values) / len(gray_values)
            deviation = variance ** 0.5
            mean_rgb = tuple(
                sum(pixel[index] for pixel in rgb_pixels) / len(rgb_pixels)
                for index in range(3)
            )
            saturated = sum(
                1 for red, green, blue in rgb_pixels
                if max(red, green, blue) - min(red, green, blue) >= 34
            )
            occupied = deviation >= 8.5 and saturated / len(rgb_pixels) >= 0.12
            signature = None
            if occupied:
                bits = 0
                for y in range(8):
                    for x in range(8):
                        current = gray_values[y * 9 + x]
                        following = gray_values[y * 9 + x + 1]
                        bits = (bits << 1) | int(current > following)
                color = "".join(f"{int(channel // 24):02x}" for channel in mean_rgb)
                signature = f"{bits:016x}:{color}"
            cells.append({
                "row": row,
                "column": column,
                "left": cell_left,
                "top": cell_top,
                "width": max(1, cell_right - cell_left),
                "height": max(1, cell_bottom - cell_top),
                "center_x": round((cell_left + cell_right) / 2, 2),
                "center_y": round((cell_top + cell_bottom) / 2, 2),
                "occupied": occupied,
                "signature": signature,
            })
    return cells

