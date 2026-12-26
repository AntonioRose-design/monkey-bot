"""Vision Intelligence 4.0: semantic scenes, DPI-invariant matching and safe interception.

The classifier is deterministic and evidence-scored (OCR + layout zones + perceptual
signatures). It does not issue taps. All tap coordinates still pass through the
runtime's Vision Intelligence and Resource Guardian gates.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
try:
    from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
except ImportError:  # Keep the API importable when Pillow is unavailable.
    Image = ImageChops = ImageFilter = ImageOps = ImageStat = None

from .perception import hash_similarity, normalize_confidence, perceptual_dhash as _perceptual_dhash
from .scene_arbiter import NEW_SCENES, arbitrate_scene

router = APIRouter(prefix="/api/vision-intelligence-v4", tags=["vision-intelligence-v4"])

SCENES = (
    "nest_overview",
    "left_drawer_open",
    "gift_center",
    "popup_dialog",
    "modal_open",
    "modal_dialog",
    "world_map",
    "combat_dispatch",
    "event_minigame",
    "reconnect_or_loading",
    "monetization_overlay",
    # Tech audit P2: real destination scenes, no longer "same_scene".
    "alliance", "alliance_member_log", "mail", "bag", "snail", "peanut",
    "daisy", "commander_info",
    "building_detail",
    "unknown",
)
INTERRUPTION_SCENES = frozenset({
    "modal_dialog", "reconnect_or_loading", "monetization_overlay",
})
SAFE_DISMISS_LABELS = frozenset({"close x", "close", "x", "cancel", "back", "tap to continue"})
DANGER_LABEL_RE = re.compile(
    r"(?:\$|💎|\bdiamonds?\b|\bgems?\b|\bbuy\b|\bpurchase\b|\btop[\s-]*up\b|"
    r"\bspend\b|\bprice\b|\bcheckout\b)",
    re.IGNORECASE,
)
CURRENCY_RE = re.compile(r"(?:\$|💎|\bdiamonds?\b|\bgems?\b)", re.IGNORECASE)
RECONNECT_RE = re.compile(
    r"\b(?:reconnect(?:ing)?|connection\s+lost|network\s+error|internet\s+error|"
    r"server\s+unavailable|session\s+expired|connecting|loading|please\s+wait|"
    r"synchroni[sz]ing|tap\s+to\s+retry)\b", re.IGNORECASE,
)
MONETIZATION_RE = re.compile(
    r"\b(?:svip\s+privilege\s+card|exclusive\s+(?:vip\s+)?pack|diamond\s+purchase|"
    r"buy\s+now|top[\s-]*up|purchase\s+diamonds|monthly\s+pass|weekly\s+pass)\b",
    re.IGNORECASE,
)
WORLD_MAP_RE = re.compile(
    r"\b(?:world\s+map|coordinates?|search\s+bar|gather\s+resources|tile\s+level|"
    r"pheromone|resource\s+node|map\s+pin)\b", re.IGNORECASE,
)
COMBAT_RE = re.compile(
    r"\b(?:combat|battle|troop\s+formation|march\s+queue|attack\s+target|"
    r"dispatch\s+troops|deploy\s+troops|rally\s+troops|enemy\s+march)\b",
    re.IGNORECASE,
)
EVENT_RE = re.compile(
    r"\b(?:event\s+center|specialized\s+ant\s+operation|bug\s+flipper|food\s+tussle|"
    r"strike\s+first|dream\s+manor|lucky\s+gold\s+egg|aggression|katydid|"
    r"minigame|mini\s+game|daily\s+challenge|stage\s+\d+)\b",
    re.IGNORECASE,
)
DRAWER_RE = re.compile(
    r"\b(?:build|construct|building|settings|manage\s+char(?:acter)?s?|"
    r"research\s+lab|building\s+list|construction|queue|go)\b",
    re.IGNORECASE,
)
NEST_RE = re.compile(
    r"\b(?:nest|queen|colony|food|leaf|water|fungus|alliance|quests|bag|mail|"
    r"resource\s+production|queen\s+level)\b", re.IGNORECASE,
)
BUILDING_DETAIL_RE = re.compile(
    r"\b(?:building\s+upgrade|upgrade\s+building|building\s+details|"
    r"required\s+materials|melee\s+soldier\s+habitat|rally\s+ground|"
    r"alliance\s+hall|research\s+lab|healing\s+pool|evolution\s+cave|"
    r"queen\s+level|upgrade\s+available)\b", re.IGNORECASE,
)
MODAL_RE = re.compile(
    r"\b(?:confirm|cancel|close|close\s+x|are\s+you\s+sure|notice|announcement|"
    r"daily\s+reward|login\s+reward|tap\s+to\s+continue|ok)\b", re.IGNORECASE,
)

ACTION_DESTINATIONS = {
    "more": "left_drawer_open",
    "settings": "left_drawer_open",
    "quests": "same_scene",
    "daily quest": "same_scene",
    "alliance": "alliance",
    "bag": "bag",
    "mail": "mail",
    "snail": "snail",
    "peanut": "peanut",
    "daisy": "daisy",
    "commander info": "commander_info",
    "build": "left_drawer_open",
    "build 0 1": "left_drawer_open",
    "construct": "left_drawer_open",
    "building": "left_drawer_open",
    "manage char": "left_drawer_open",
    "manage char": "left_drawer_open",
    "manage char.": "left_drawer_open",
    "manage character": "left_drawer_open",
    "manage characters": "left_drawer_open",
    "world map": "world_map",
    "map": "world_map",
    "arena": "event_minigame",
    "event center": "event_minigame",
    "regular events": "event_minigame",
    "holiday events": "event_minigame",
    "bug flipper": "event_minigame",
    "food tussle": "event_minigame",
    "attack": "combat_dispatch",
    "march": "combat_dispatch",
    "dispatch": "combat_dispatch",
    "deploy": "combat_dispatch",
    "battle": "combat_dispatch",
}
SCENE_NODE = {
    "nest_overview": "nest_hud",
    "left_drawer_open": "nest_hud",
    "world_map": "world_map",
    "combat_dispatch": "combat",
    "event_minigame": "event_center",
    "reconnect_or_loading": "loading_screen",
    "modal_dialog": "unknown_popup",
    "monetization_overlay": "unknown_popup",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normal(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return max(lower, min(upper, float(value)))


def _confidence(region: dict[str, Any]) -> float:
    # Calibrated 0-1 scale; NaN/inf park at 0 instead of clamping to 1.
    return normalize_confidence(region.get("confidence"))


def _rect(region: dict[str, Any], width: int, height: int) -> tuple[int, int, int, int]:
    left = max(0, min(width - 1, int(region.get("left", 0) or 0)))
    top = max(0, min(height - 1, int(region.get("top", 0) or 0)))
    right = max(left + 1, min(width, left + max(1, int(region.get("width", 1) or 1))))
    bottom = max(top + 1, min(height, top + max(1, int(region.get("height", 1) or 1))))
    return left, top, right, bottom


def _center(region: dict[str, Any]) -> tuple[float, float]:
    return (
        float(region.get("left", 0)) + float(region.get("width", 0)) / 2.0,
        float(region.get("top", 0)) + float(region.get("height", 0)) / 2.0,
    )


def perceptual_dhash(image: Image.Image) -> str:
    """Delegate to the canonical Perception dHash (identical values)."""
    return _perceptual_dhash(image)


def _hash_similarity(left: str, right: str) -> float:
    return hash_similarity(left, right)


def _color_signature(image: Image.Image, bins: int = 8) -> list[float]:
    reduced = image.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    values: list[float] = []
    for channel in reduced.split():
        histogram = channel.histogram()
        for index in range(bins):
            start = round(index * 256 / bins)
            end = round((index + 1) * 256 / bins)
            values.append(float(sum(histogram[start:end])))
    total = max(1.0, sum(values))
    return [round(value / total, 6) for value in values]


def _signature_similarity(first: dict[str, Any], second: dict[str, Any]) -> float:
    hash_score = _hash_similarity(str(first.get("dhash") or ""), str(second.get("dhash") or ""))
    left = list(first.get("histogram") or [])
    right = list(second.get("histogram") or [])
    if len(left) != len(right) or not left:
        return hash_score
    distance = sum(abs(float(a) - float(b)) for a, b in zip(left, right)) / 2.0
    return 0.62 * hash_score + 0.38 * _clamp(1.0 - distance)


def classify_semantic_scene(
    image: Image.Image,
    regions: list[dict[str, Any]] | None = None,
    screen_text: str = "",
) -> dict[str, Any]:
    """Score scene semantics from OCR phrases, their screen zones and layout shape."""
    if not isinstance(image, Image.Image) or image.width < 32 or image.height < 32:
        return {
            "scene": "unknown", "confidence": 0.0, "candidates": [],
            "features": {}, "signature": {},
        }
    items = [dict(item) for item in (regions or []) if isinstance(item, dict)]
    labels = [str(item.get("label") or "").strip() for item in items]
    combined = " ".join([str(screen_text or ""), *labels])
    normalized = _normal(combined)
    width, height = image.size
    centers = [_center(item) for item in items if int(item.get("width", 0) or 0) > 0]
    zones = {
        "left": sum(1 for x, _ in centers if x < width * 0.34),
        "center": sum(1 for x, _ in centers if width * 0.30 <= x <= width * 0.70),
        "right": sum(1 for x, _ in centers if x > width * 0.66),
        "top": sum(1 for _, y in centers if y < height * 0.25),
        "bottom": sum(1 for _, y in centers if y > height * 0.75),
    }
    center_regions = [
        item for item in items
        if width * 0.18 <= _center(item)[0] <= width * 0.82
        and height * 0.12 <= _center(item)[1] <= height * 0.88
    ]
    labels_normalized = {_normal(item) for item in labels}
    currency_regions = [
        item for item in items
        if re.search(r"(?:\$|💎|\b(?:diamond|diamonds|gems?)\b)", str(item.get("label") or ""), re.I)
    ]
    purchase_regions = [
        item for item in items
        if re.search(
            r"\b(?:buy|purchase|top[\s-]*up|checkout|subscribe|confirm\s+purchase)\b",
            str(item.get("label") or ""), re.I,
        )
    ]

    def central(item: dict[str, Any]) -> bool:
        cx, cy = _center(item)
        return width * 0.18 <= cx <= width * 0.82 and height * 0.12 <= cy <= height * 0.88

    # A monetization scene requires co-located offer evidence. Remote HUD tabs
    # such as Diamond / Top-up must not become a false store overlay merely
    # because an unrelated navigation button happens to be near screen center.
    central_currency = [item for item in currency_regions if central(item)]
    central_purchase = [item for item in purchase_regions if central(item)]
    paired_offer = any(
        math.hypot(
            (_center(currency)[0] - _center(purchase)[0]) / width,
            (_center(currency)[1] - _center(purchase)[1]) / height,
        ) <= 0.40
        for currency in central_currency
        for purchase in central_purchase
    )
    central_offer_phrase = any(
        MONETIZATION_RE.search(str(item.get("label") or "")) and central(item)
        for item in items
    )
    has_currency = bool(currency_regions)
    has_purchase = bool(purchase_regions)
    is_monetization = bool(paired_offer or central_offer_phrase)
    reconnect = bool(RECONNECT_RE.search(combined))
    modal_cues = bool(MODAL_RE.search(combined))
    centered_modal = len(center_regions) >= 2 and zones["center"] >= 2
    drawer_labels = bool(DRAWER_RE.search(combined))
    list_shape = (
        zones["left"] >= 2
        or sum(1 for label in labels if _normal(label) in {"go", "upgrade", "build", "construct"}) >= 2
        or len(items) >= 7
    )

    scores = {scene: 0.0 for scene in SCENES if scene != "unknown"}
    evidence: dict[str, list[str]] = {scene: [] for scene in scores}

    def add(scene: str, value: float, reason: str) -> None:
        scores[scene] = max(scores[scene], _clamp(value))
        evidence[scene].append(reason)

    if reconnect:
        add("reconnect_or_loading", 0.97, "reconnect/loading OCR phrase")
    if is_monetization:
        add("monetization_overlay", 0.96, "currency and purchase evidence in central content")
    if centered_modal and modal_cues:
        add("modal_dialog", 0.82, "centered dialog layout with modal action text")
    if drawer_labels and (list_shape or zones["left"] >= 1):
        add("left_drawer_open", 0.72 + min(0.18, len(items) * 0.012), "drawer labels and list-like screen layout")
    if re.search(r"\bgift\s+center\b", normalized):
        add("gift_center", 0.88, "Gift Center title/anchor OCR")
    if WORLD_MAP_RE.search(combined):
        add("world_map", 0.79 + (0.08 if zones["center"] >= 2 else 0.0), "world-map/search/coordinate OCR")
    if COMBAT_RE.search(combined):
        add("combat_dispatch", 0.82, "combat/march/dispatch OCR")
    if EVENT_RE.search(combined):
        add("event_minigame", 0.80 + (0.06 if zones["center"] >= 2 else 0.0), "event/minigame/stage OCR")
    if NEST_RE.search(combined):
        add("nest_overview", 0.70 + min(0.12, zones["top"] * 0.025), "nest/queen/resource HUD OCR")
    if BUILDING_DETAIL_RE.search(combined):
        add("nest_overview", 0.82, "building detail/upgrade screen OCR")
    if len(items) >= 8 and zones["center"] >= 3 and not any(scores[s] >= 0.75 for s in INTERRUPTION_SCENES):
        add("left_drawer_open", 0.56, "dense central/left menu layout")
    if not any(value >= 0.35 for value in scores.values()):
        return {
            "scene": "unknown", "confidence": 0.0, "candidates": [],
            "features": {
                "zones": zones, "region_count": len(items), "center_region_count": len(center_regions),
                "has_currency": has_currency, "has_purchase": has_purchase,
            },
            "signature": {"dhash": perceptual_dhash(image), "histogram": _color_signature(image)},
        }

    ranked = sorted(scores.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)
    scene, confidence = ranked[0]
    # Currency-bearing dialogs outrank generic modal/drawer words. Loading/reconnect
    # similarly outranks a stale screen's remaining HUD OCR.
    priority = {
        "reconnect_or_loading": 5,
        "monetization_overlay": 4,
        "modal_dialog": 3,
        "world_map": 2,
        "combat_dispatch": 2,
        "event_minigame": 2,
        "left_drawer_open": 1,
        "nest_overview": 0,
    }
    near = [entry for entry in ranked if entry[1] >= confidence - 0.045]
    if len(near) > 1:
        scene = max(near, key=lambda pair: (priority.get(pair[0], 0), pair[1]))[0]
        confidence = scores[scene]
    # The explicit Gift Center title is more specific than a generic drawer
    # layout. Preserve modal/monetization/loading classifications, but alias
    # left_drawer_open to gift_center whenever its OCR title is present.
    if scene == "left_drawer_open" and re.search(r"\bgift\s+center\b", normalized):
        scene = "gift_center"
        confidence = scores.get("gift_center", confidence)
    return {
        "scene": scene,
        "confidence": round(_clamp(confidence), 4),
        "candidates": [
            {"scene": name, "confidence": round(value, 4), "evidence": evidence[name][:6]}
            for name, value in ranked if value > 0
        ],
        "features": {
            "zones": zones, "region_count": len(items),
            "center_region_count": len(center_regions),
            "has_currency": has_currency, "has_purchase": has_purchase,
            "modal_cues": modal_cues, "list_shape": list_shape,
            "reconnect": reconnect, "monetization": is_monetization,
        },
        "signature": {"dhash": perceptual_dhash(image), "histogram": _color_signature(image)},
    }


def _clahe_grayscale(
    image: Image.Image, *, grid_size: int = 8, clip_limit: float = 2.0,
) -> Image.Image:
    """CLAHE: clipped tile histograms with bilinear map blending.

    The pure-Python implementation cost ~90ms on one button crop, and
    template scoring runs it 7 scales x up to 20 templates x every OCR
    region -- the dominant term in 20-45s routine steps.  The numpy path
    below is byte-identical (same tile LUTs, same bankers rounding, same
    float64 blend order; pinned by tests against the Python reference),
    so no template score or threshold changes.  Without numpy it falls
    back to the reference implementation unchanged.
    """
    try:
        import numpy as np
    except ImportError:
        return _clahe_grayscale_python(
            image, grid_size=grid_size, clip_limit=clip_limit)
    gray = image.convert("L")
    width, height = gray.size
    if width < 2 or height < 2:
        return _clahe_grayscale_python(
            image, grid_size=grid_size, clip_limit=clip_limit)
    grid_x = max(2, min(int(grid_size), width))
    grid_y = max(2, min(int(grid_size), height))
    pixels = np.asarray(gray)
    maps = np.empty((grid_y, grid_x, 256), dtype=np.float64)
    for ty in range(grid_y):
        top = ty * height // grid_y
        bottom = (ty + 1) * height // grid_y
        for tx in range(grid_x):
            left = tx * width // grid_x
            right = (tx + 1) * width // grid_x
            histogram = np.bincount(
                pixels[top:bottom, left:right].ravel(), minlength=256,
            ).astype(np.int64)
            area = max(1, (right - left) * (bottom - top))
            limit = max(1, int(clip_limit * area / 256.0))
            excess = int(np.maximum(histogram - limit, 0).sum())
            histogram = np.minimum(histogram, limit)
            batch, residual = divmod(excess, 256)
            if batch:
                histogram = histogram + batch
            if residual:
                step = max(1, 256 // residual)
                index = 0
                while residual > 0 and index < 256:
                    histogram[index] += 1
                    residual -= 1
                    index += step
            maps[ty, tx] = np.clip(
                np.rint(np.cumsum(histogram) * (255.0 / area)), 0, 255)
    centers_x0 = 0.5 * width / grid_x
    centers_y0 = 0.5 * height / grid_y
    gx = np.clip(
        (np.arange(width, dtype=np.float64) - centers_x0) / (width / grid_x),
        0.0, float(grid_x - 1))
    gy = np.clip(
        (np.arange(height, dtype=np.float64) - centers_y0) / (height / grid_y),
        0.0, float(grid_y - 1))
    x0 = np.floor(gx).astype(np.int64)
    y0 = np.floor(gy).astype(np.int64)
    x1 = np.minimum(grid_x - 1, x0 + 1)
    y1 = np.minimum(grid_y - 1, y0 + 1)
    fx = np.clip(gx - x0, 0.0, 1.0)[None, :]
    fy = np.clip(gy - y0, 0.0, 1.0)[:, None]
    values = pixels.astype(np.int64)
    a = maps[y0[:, None], x0[None, :], values]
    b = maps[y0[:, None], x1[None, :], values]
    c = maps[y1[:, None], x0[None, :], values]
    d = maps[y1[:, None], x1[None, :], values]
    upper = a * (1 - fx) + b * fx
    lower = c * (1 - fx) + d * fx
    output = np.clip(np.rint(upper * (1 - fy) + lower * fy), 0, 255)
    return Image.fromarray(output.astype(np.uint8))


def _clahe_grayscale_python(
    image: Image.Image, *, grid_size: int = 8, clip_limit: float = 2.0,
) -> Image.Image:
    """Reference PIL CLAHE implementation (numpy fallback / test oracle)."""
    gray = image.convert("L")
    width, height = gray.size
    grid_x = max(2, min(int(grid_size), width))
    grid_y = max(2, min(int(grid_size), height))
    pixels = list(gray.getdata())
    maps: list[list[int]] = []
    tile_bounds: list[tuple[int, int, int, int]] = []
    for ty in range(grid_y):
        top = ty * height // grid_y
        bottom = (ty + 1) * height // grid_y
        for tx in range(grid_x):
            left = tx * width // grid_x
            right = (tx + 1) * width // grid_x
            tile_bounds.append((left, top, right, bottom))
            histogram = [0] * 256
            for y in range(top, bottom):
                offset = y * width
                for x in range(left, right):
                    histogram[pixels[offset + x]] += 1
            area = max(1, (right - left) * (bottom - top))
            limit = max(1, int(clip_limit * area / 256.0))
            excess = 0
            for index, count in enumerate(histogram):
                if count > limit:
                    excess += count - limit
                    histogram[index] = limit
            batch = excess // 256
            residual = excess - batch * 256
            if batch:
                histogram = [count + batch for count in histogram]
            if residual:
                step = max(1, 256 // residual)
                index = 0
                while residual > 0 and index < 256:
                    histogram[index] += 1
                    residual -= 1
                    index += step
            cumulative = 0
            lut = []
            scale = 255.0 / area
            for count in histogram:
                cumulative += count
                lut.append(max(0, min(255, round(cumulative * scale))))
            maps.append(lut)

    centers_x = [((tx + 0.5) * width / grid_x) for tx in range(grid_x)]
    centers_y = [((ty + 0.5) * height / grid_y) for ty in range(grid_y)]
    output = [0] * (width * height)
    for y in range(height):
        gy = _clamp(
            (y - centers_y[0]) / max(1e-9, height / grid_y),
            0.0, float(grid_y - 1),
        )
        y0 = int(math.floor(gy))
        y1 = min(grid_y - 1, y0 + 1)
        fy = _clamp(gy - y0)
        for x in range(width):
            gx = _clamp(
                (x - centers_x[0]) / max(1e-9, width / grid_x),
                0.0, float(grid_x - 1),
            )
            x0 = int(math.floor(gx))
            x1 = min(grid_x - 1, x0 + 1)
            fx = _clamp(gx - x0)
            value = pixels[y * width + x]
            a = maps[y0 * grid_x + x0][value]
            b = maps[y0 * grid_x + x1][value]
            c = maps[y1 * grid_x + x0][value]
            d = maps[y1 * grid_x + x1][value]
            upper = a * (1 - fx) + b * fx
            lower = c * (1 - fx) + d * fx
            output[y * width + x] = max(0, min(255, round(upper * (1 - fy) + lower * fy)))
    result = Image.new("L", (width, height))
    result.putdata(output)
    return result


def _edge_signature(image: Image.Image) -> Image.Image:
    enhanced = _clahe_grayscale(image)
    edges = enhanced.filter(ImageFilter.FIND_EDGES)
    return ImageOps.autocontrast(edges).resize((64, 64), Image.Resampling.LANCZOS)


# Edge-signature caches.  Template scoring re-derived both sides from
# scratch on every call: the template file was re-opened and re-CLAHE'd
# for every region of every frame, and the identical candidate crop was
# re-CLAHE'd once per template (up to 20x per region).  Signatures are
# deterministic functions of exact pixels, so caching cannot serve stale
# evidence: template entries key on (path, mtime_ns, size) -- a refreshed
# harvest crop invalidates itself -- and candidate entries key on a hash
# of the crop bytes.  Bounded LRU; 64x64 grayscale entries are ~4KB.
_EDGE_SIGNATURE_CACHE_MAX = 256
_template_signature_cache: OrderedDict[tuple, Image.Image] = OrderedDict()
_candidate_signature_cache: OrderedDict[bytes, Image.Image] = OrderedDict()
_edge_signature_cache_lock = threading.Lock()


def _lru_get(cache: OrderedDict, key: Any) -> Image.Image | None:
    with _edge_signature_cache_lock:
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
            return hit.copy()
    return None


def _lru_put(cache: OrderedDict, key: Any, signature: Image.Image) -> None:
    with _edge_signature_cache_lock:
        cache[key] = signature.copy()
        cache.move_to_end(key)
        while len(cache) > _EDGE_SIGNATURE_CACHE_MAX:
            cache.popitem(last=False)


def _template_edge_signature(template: Image.Image | str | Path) -> Image.Image:
    """Edge signature for a template, cached by file identity for paths."""
    if isinstance(template, (str, Path)):
        path = Path(template)
        try:
            stat = path.stat()
            key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        except OSError:
            key = None
        if key is not None:
            hit = _lru_get(_template_signature_cache, key)
            if hit is not None:
                return hit
        with Image.open(path) as opened:
            signature = _edge_signature(opened.convert("RGB"))
        if key is not None:
            _lru_put(_template_signature_cache, key, signature)
        return signature
    return _edge_signature(template.convert("RGB"))


def _candidate_edge_signature(crop: Image.Image) -> Image.Image:
    """Edge signature for a candidate crop, cached by exact crop pixels."""
    try:
        key = hashlib.blake2b(
            f"{crop.width}x{crop.height}:{crop.mode}:".encode()
            + crop.tobytes(), digest_size=16).digest()
    except Exception:
        return _edge_signature(crop)
    hit = _lru_get(_candidate_signature_cache, key)
    if hit is not None:
        return hit
    signature = _edge_signature(crop)
    _lru_put(_candidate_signature_cache, key, signature)
    return signature


def _edge_correlation(first: Image.Image, second: Image.Image) -> tuple[float, float]:
    def _pixels(image: Image.Image) -> list:
        # Edge signatures are already 64x64 "L"; convert+resize at the
        # same size is an identity copy, skip it (values unchanged).
        if image.mode == "L" and image.size == (64, 64):
            return list(image.getdata())
        return list(image.convert("L").resize(
            (64, 64), Image.Resampling.BILINEAR).getdata())

    try:
        import numpy as np

        def _array(image: Image.Image):
            if image.mode == "L" and image.size == (64, 64):
                return np.asarray(image, dtype=np.int64).ravel()
            return np.asarray(
                image.convert("L").resize((64, 64), Image.Resampling.BILINEAR),
                dtype=np.int64).ravel()

        # Exact integer sums/dot products (int64 cannot overflow at
        # 4096 px x 255^2); only the final divisions are float, so this
        # matches the reference math to float-accumulation epsilon.
        a = _array(first)
        b = _array(second)
        count = float(a.size)
        mean_a = float(a.sum()) / count
        mean_b = float(b.sum()) / count
        var_a = float((a * a).sum()) - count * mean_a * mean_a
        var_b = float((b * b).sum()) - count * mean_b * mean_b
        mae = float(np.abs(a - b).sum()) / (255.0 * count)
        if var_a <= 1e-18 or var_b <= 1e-18:
            return 0.0, _clamp(1.0 - mae)
        covariance = float((a * b).sum()) - count * mean_a * mean_b
        correlation = covariance / math.sqrt(var_a * var_b)
        return _clamp((correlation + 1.0) / 2.0), _clamp(1.0 - mae)
    except ImportError:
        pass
    left = _pixels(first)
    right = _pixels(second)
    mean_a = sum(left) / len(left)
    mean_b = sum(right) / len(right)
    delta_a = [value - mean_a for value in left]
    delta_b = [value - mean_b for value in right]
    denom_a = math.sqrt(sum(value * value for value in delta_a))
    denom_b = math.sqrt(sum(value * value for value in delta_b))
    if denom_a <= 1e-9 or denom_b <= 1e-9:
        mae = sum(abs(a - b) for a, b in zip(left, right)) / (255.0 * len(left))
        return 0.0, _clamp(1.0 - mae)
    correlation = sum(a * b for a, b in zip(delta_a, delta_b)) / (denom_a * denom_b)
    mae = sum(abs(a - b) for a, b in zip(left, right)) / (255.0 * len(left))
    return _clamp((correlation + 1.0) / 2.0), _clamp(1.0 - mae)


def multi_scale_pyramid_match(
    image: Image.Image,
    region: dict[str, Any],
    template: Image.Image | str | Path,
    *,
    scales: tuple[float, ...] = (0.75, 0.85, 0.95, 1.0, 1.10, 1.20, 1.35),
) -> dict[str, Any]:
    """Match edge pyramids after CLAHE normalization over a DPI/scale range."""
    if not isinstance(image, Image.Image):
        return {"score": 0.0, "scale": None, "method": "Template"}
    try:
        template_edges = _template_edge_signature(template)
        left, top, right, bottom = _rect(region, image.width, image.height)
        center_x, center_y = (left + right) / 2.0, (top + bottom) / 2.0
        base_width, base_height = right - left, bottom - top
        best = {"score": 0.0, "scale": None, "method": "Template"}
        for scale in scales:
            crop_width = max(8, round(base_width * 1.44 * float(scale)))
            crop_height = max(8, round(base_height * 1.70 * float(scale)))
            crop_left = max(0, min(image.width - 1, round(center_x - crop_width / 2)))
            crop_top = max(0, min(image.height - 1, round(center_y - crop_height / 2)))
            crop_right = min(image.width, crop_left + crop_width)
            crop_bottom = min(image.height, crop_top + crop_height)
            if crop_right - crop_left < 8 or crop_bottom - crop_top < 8:
                continue
            candidate = image.crop((crop_left, crop_top, crop_right, crop_bottom))
            candidate_edges = _candidate_edge_signature(candidate)
            correlation, mae_score = _edge_correlation(template_edges, candidate_edges)
            score = 0.74 * correlation + 0.26 * mae_score
            if score > float(best["score"]):
                best = {"score": round(score, 4), "scale": float(scale), "method": "Template"}
        return best
    except (OSError, ValueError, TypeError):
        return {"score": 0.0, "scale": None, "method": "Template"}


def _danger_regions(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        item for item in regions
        if DANGER_LABEL_RE.search(str(item.get("label") or ""))
        or item.get("xray_kind") == "blocked"
    ]


def safe_tap_point(
    region: dict[str, Any],
    image_width: int,
    image_height: int,
    danger_regions: list[dict[str, Any]] | None = None,
    *,
    edge_inset: float = 0.20,
    safety_buffer: float = 30.0,
) -> dict[str, Any]:
    """Choose the safest point inside the target's inset interior, not on its border."""
    if image_width < 1 or image_height < 1:
        return {"safe": False, "reason": "invalid_screen_dimensions"}
    # Explicitly localized OpenCV Ladybug icon hitboxes are exempt from the generic
    # currency proximity buffer; the state machine still applies OCR/payment guards.
    if region.get("bypass_currency_buffer") is True and str(region.get("source") or "").startswith("opencv_template:nest_hud_ladybug"):
        left, top, right, bottom = _rect(region, image_width, image_height)
        return {"safe": True, "x": (left + right)//2, "y": (top + bottom)//2,
                "x_float": (left + right)/2, "y_float": (top + bottom)/2,
                "inset": 0.0, "safety_buffer": float(safety_buffer),
                "nearest_danger_distance": None, "bypass_currency_buffer": True}
    try:
        left, top, right, bottom = _rect(region, image_width, image_height)
    except (TypeError, ValueError):
        return {"safe": False, "reason": "invalid_target_bounds"}
    width, height = right - left, bottom - top
    inset = _clamp(float(edge_inset), 0.10, 0.40)
    x_min, x_max = left + width * inset, right - width * inset
    y_min, y_max = top + height * inset, bottom - height * inset
    if x_max < x_min or y_max < y_min:
        return {"safe": False, "reason": "target_interior_too_small"}

    hazards = []
    for item in (danger_regions or []):
        if item is region:
            continue
        if not (
            DANGER_LABEL_RE.search(str(item.get("label") or ""))
            or item.get("xray_kind") == "blocked"
        ):
            continue
        try:
            hazards.append(_rect(item, image_width, image_height))
        except (TypeError, ValueError):
            continue

    # Keep the entire clickable target box at least one safety buffer away
    # from currency controls. A centered point may look clear while the target
    # itself physically overlaps an adjacent Diamond / purchase hitbox.
    for hazard_left, hazard_top, hazard_right, hazard_bottom in hazards:
        dx = max(hazard_left - right, left - hazard_right, 0.0)
        dy = max(hazard_top - bottom, top - hazard_bottom, 0.0)
        box_clearance = math.hypot(dx, dy)
        if box_clearance < float(safety_buffer):
            return {
                "safe": False, "reason": "currency_danger_within_safety_buffer",
                "nearest_danger_distance": round(box_clearance, 2),
            }

    center_x, center_y = (x_min + x_max) / 2.0, (y_min + y_max) / 2.0
    candidates = []
    fractions = (0.50, 0.35, 0.65, 0.20, 0.80)
    for fx in fractions:
        for fy in fractions:
            x = x_min + (x_max - x_min) * fx
            y = y_min + (y_max - y_min) * fy
            clearances = []
            for hazard_left, hazard_top, hazard_right, hazard_bottom in hazards:
                dx = max(hazard_left - x, 0.0, x - hazard_right)
                dy = max(hazard_top - y, 0.0, y - hazard_bottom)
                clearances.append(math.hypot(dx, dy))
            clearance = min(clearances, default=float("inf"))
            candidates.append((
                clearance,
                -math.hypot(x - center_x, y - center_y),
                x, y,
            ))
    candidates.sort(reverse=True)
    clearance, _center_preference, x, y = candidates[0]
    if clearance < float(safety_buffer):
        return {
            "safe": False, "reason": "currency_danger_within_safety_buffer",
            "nearest_danger_distance": round(clearance, 2),
        }
    return {
        "safe": True, "x": int(round(x)), "y": int(round(y)),
        "x_float": round(x, 3), "y_float": round(y, 3),
        "inset": inset, "safety_buffer": float(safety_buffer),
        "nearest_danger_distance": None if math.isinf(clearance) else round(clearance, 2),
    }


def _scene_compatibility(expected: str, actual: str, source: str) -> bool:
    if expected == actual:
        return True
    if expected == "same_scene":
        if actual == source:
            return True
        # Opening/closing a nest-side drawer or entering a building details page
        # may move between these two recognized nest UI layouts without leaving
        # the current navigation context.
        if source in {"nest_overview", "nest_hud", "left_drawer_open"} and actual in {"nest_overview", "nest_hud", "left_drawer_open"}:
            return True
        # Gift Center can classify as a drawer or transient modal during animation.
        return source in {"nest_overview", "nest_hud"} and actual in {
            "gift_center", "left_drawer_open", "popup_dialog", "modal_open",
            "modal_dialog", "reward_popup", "popup",
        }
    aliases = {
        "left_drawer_open": {"left_drawer_open"},
        "event_minigame": {"event_minigame"},
        "combat_dispatch": {"combat_dispatch"},
        "world_map": {"world_map"},
        "nest_overview": {"nest_overview"},
    }
    return actual in aliases.get(expected, {expected})


class VisionIntelligenceV4:
    """Thread-safe scene memory, transition predictions and tap reliability history."""

    def __init__(self, graph_path: str | Path | None = None):
        self.graph_path = Path(
            graph_path or (Path(__file__).resolve().parents[1] / "data" / "ui_graph.json")
        )
        self._lock = threading.RLock()
        self._signatures: dict[str, list[dict[str, Any]]] = {}
        self._last_scene: dict[str, dict[str, Any]] = {}
        self._plans: dict[str, dict[str, Any]] = {}

    def classify(
        self,
        instance_id: str,
        image: Image.Image,
        regions: list[dict[str, Any]] | None = None,
        screen_text: str = "",
    ) -> dict[str, Any]:
        result = classify_semantic_scene(image, regions, screen_text)
        # One scene arbiter (tech audit P2): destination scenes the semantic
        # classifier never had (alliance/mail/bag/snail/peanut/daisy/
        # commander_info) are decided by >=2 current-frame evidences with a
        # margin, else unknown. Ambiguous destination evidence fails closed
        # instead of falling back to a nest/drawer guess.
        arbiter = arbitrate_scene({
            "regions": regions or [], "text": screen_text,
            "width": image.width if image is not None else 0,
            "height": image.height if image is not None else 0,
        })
        result["arbiter"] = arbiter
        if arbiter["scene"] in NEW_SCENES + ("building_detail",):
            result["scene"] = arbiter["scene"]
            result["confidence"] = arbiter["confidence"]
        elif arbiter["fail_closed"] and arbiter["candidates"] and \
                arbiter["candidates"][0]["scene"] in NEW_SCENES and \
                arbiter["candidates"][0]["score"] >= 0.9 and \
                result["scene"] in {"nest_overview", "left_drawer_open"}:
            result["scene"] = "unknown"
            result["confidence"] = 0.0
        with self._lock:
            # Record-on-classify REMOVED (tech audit P2): classifying a frame
            # must not train signature memory on its own guess. Only the
            # last stable scene (state, not training data) is kept.
            scene = str(result.get("scene") or "unknown")
            if scene != "unknown" and float(result.get("confidence") or 0) >= 0.52:
                self._last_scene[str(instance_id)] = {
                    "scene": scene, "confidence": result["confidence"],
                    "signature": dict(result.get("signature") or {}), "updated_at": _utc_now(),
                }
            result["instance_id"] = str(instance_id)
            result["classified_at"] = _utc_now()
            return dict(result)

    def last_stable_scene(self, instance_id: str) -> str | None:
        with self._lock:
            item = self._last_scene.get(str(instance_id))
            return str(item.get("scene")) if item else None

    def annotate_landmark_scores(
        self,
        image: Image.Image,
        regions: list[dict[str, Any]],
        graph: dict[str, Any] | None,
        scene: str,
    ) -> list[dict[str, Any]]:
        """Corroborate OCR boxes against resolution-normalized V3/Teach landmarks."""
        if not isinstance(image, Image.Image):
            return regions
        nodes = (graph or {}).get("nodes") or {}
        primary = SCENE_NODE.get(str(scene or ""), "")
        node_ids = [primary] if primary else []
        if scene == "left_drawer_open":
            node_ids.extend(["nest_hud", "building_hub", "alliance_hub"])
        for region in regions:
            label = _normal(region.get("label"))
            if not label:
                continue
            matches: list[tuple[float, dict[str, Any]]] = []
            for node_id in dict.fromkeys(node_ids):
                node = nodes.get(node_id) or {}
                for landmark in node.get("spatial_landmarks") or []:
                    if _normal(landmark.get("label")) != label:
                        continue
                    try:
                        if int(landmark.get("screen_width", 0)) < 1 or int(landmark.get("screen_height", 0)) < 1:
                            continue
                        center_x, center_y = _center(region)
                        expected_x = float(landmark["x_pct"]) * image.width
                        expected_y = float(landmark["y_pct"]) * image.height
                        distance = math.hypot(
                            (center_x - expected_x) / image.width,
                            (center_y - expected_y) / image.height,
                        )
                    except (KeyError, TypeError, ValueError):
                        continue
                    score = _clamp(1.0 - distance / 0.15)
                    if score > 0:
                        matches.append((score, landmark))
            if matches:
                best_score, best_landmark = max(matches, key=lambda item: item[0])
                region["landmark_anchor_score"] = round(best_score, 4)
                region["landmark_anchor"] = True
                try:
                    landmark_width = max(
                        1, round(float(best_landmark.get("width_pct") or (
                            float(region.get("width", 1)) / image.width
                        )) * image.width),
                    )
                    landmark_height = max(
                        1, round(float(best_landmark.get("height_pct") or (
                            float(region.get("height", 1)) / image.height
                        )) * image.height),
                    )
                    anchor_x = float(best_landmark["x_pct"]) * image.width
                    anchor_y = float(best_landmark["y_pct"]) * image.height
                    anchor_region = {
                        "label": str(region.get("label") or ""),
                        "left": max(0, min(image.width - landmark_width, round(anchor_x - landmark_width / 2))),
                        "top": max(0, min(image.height - landmark_height, round(anchor_y - landmark_height / 2))),
                        "width": min(image.width, landmark_width),
                        "height": min(image.height, landmark_height),
                        "confidence": region.get("confidence", 0),
                        "landmark_anchor_score": round(best_score, 4),
                    }
                    region["_landmark_anchor_region"] = anchor_region
                except (KeyError, TypeError, ValueError):
                    pass
        return regions

    def target_region_for_method(
        self,
        region: dict[str, Any],
        method: str,
        image_width: int,
        image_height: int,
    ) -> dict[str, Any]:
        """Use learned geometry only when Landmark Anchor won the method ranking."""
        anchor = region.get("_landmark_anchor_region")
        score = float(region.get("landmark_anchor_score") or 0)
        if (
            method == "Landmark Anchor"
            and isinstance(anchor, dict)
            and score >= 0.72
            and int(anchor.get("width", 0)) >= 4
            and int(anchor.get("height", 0)) >= 4
            and image_width > 0 and image_height > 0
        ):
            return dict(anchor)
        return region

    def expected_scene_for_action(
        self, action_label: str, source_scene: str, explicit: str | None = None,
    ) -> str:
        normalized = _normal(action_label)
        # Opening Gift Center is a drawer/modal navigation from the Nest, not a
        # transition to the Nest overview. Keep it generic until OCR verifies it.
        if normalized == "gift center ladybug":
            return "same_scene"
        if explicit in SCENES or explicit == "same_scene":
            return str(explicit)
        if normalized in ACTION_DESTINATIONS:
            return ACTION_DESTINATIONS[normalized]
        if normalized in {"go", "upgrade", "enter"} and source_scene == "left_drawer_open":
            return "nest_overview"
        return str(source_scene or "unknown") if source_scene != "unknown" else "same_scene"

    def record_planned_transition(
        self, instance_id: str, action_label: str, source_scene: str,
        expected_scene: str,
    ) -> dict[str, Any]:
        item = {
            "instance_id": str(instance_id), "action": str(action_label)[:100],
            "source_scene": str(source_scene or "unknown"),
            "expected_scene": str(expected_scene or "same_scene"),
            "planned_at": _utc_now(),
        }
        with self._lock:
            self._plans[str(instance_id)] = item
        return dict(item)

    def planned_transition(self, instance_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._plans.get(str(instance_id))
            return dict(item) if item else None

    def verify_transition(
        self, expected_scene: str, actual_scene: str, source_scene: str,
        actual_confidence: float,
    ) -> dict[str, Any]:
        # A modal/drawer classification immediately after opening the nest Gift Center
        # is an expected navigation surface, not a popup interruption. Monetization
        # and reconnect overlays remain hard interruptions.
        gift_center_transition = (
            expected_scene == "same_scene"
            and source_scene in {"nest_overview", "nest_hud"}
            and actual_scene in {"modal_dialog", "popup_dialog", "modal_open", "gift_center", "left_drawer_open"}
        )
        interruption = actual_scene in INTERRUPTION_SCENES and not gift_center_transition
        matched = _scene_compatibility(expected_scene, actual_scene, source_scene)
        uncertain = actual_scene == "unknown" or float(actual_confidence) < 0.62
        # For an explicitly predicted destination, an unclassified frame is not
        # sufficient proof that the tap reached the expected screen. Generic
        # same-scene/passive observations may remain uncertain without a hard stop.
        strict_prediction = expected_scene not in {"same_scene", "unknown"}
        unexpected = bool(interruption or (not matched and (not uncertain or strict_prediction)))
        return {
            "expected_scene": str(expected_scene),
            "actual_scene": str(actual_scene),
            "matched": bool(matched and not interruption),
            "unexpected": unexpected,
            "uncertain": uncertain,
            "interruption": interruption,
            "confidence": round(_clamp(actual_confidence), 4),
            "action": "intercept_popup" if interruption else ("traceback_to_nest" if unexpected else "continue"),
        }

    @staticmethod
    def safe_tap_point(
        region: dict[str, Any],
        image_width: int,
        image_height: int,
        danger_regions: list[dict[str, Any]] | None = None,
        *,
        edge_inset: float = 0.20,
        safety_buffer: float = 30.0,
    ) -> dict[str, Any]:
        """Shared class-level facade used by runtime, Auto-Explore and X-Ray."""
        return safe_tap_point(
            region, image_width, image_height, danger_regions,
            edge_inset=edge_inset, safety_buffer=safety_buffer,
        )

    def safe_dismiss_candidates(
        self,
        regions: list[dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> list[dict[str, Any]]:
        candidates = []
        for region in regions or []:
            label = _normal(region.get("label"))
            if label not in {_normal(item) for item in SAFE_DISMISS_LABELS}:
                continue
            # General verify floor from the single calibrated scale.
            from .perception import VERIFY_CONFIDENCE
            if _confidence(region) < VERIFY_CONFIDENCE:
                continue
            safety = safe_tap_point(
                region, image_width, image_height, regions,
                edge_inset=0.20, safety_buffer=30.0,
            )
            if safety.get("safe"):
                candidates.append({**dict(region), "safe_point": safety})
        candidates.sort(
            key=lambda item: (
                float(item.get("confidence") or 0),
                1 if _normal(item.get("label")) == "close x" else 0,
            ), reverse=True,
        )
        return candidates

    def choose_match_method(
        self, region: dict[str, Any], scene: str,
    ) -> dict[str, Any]:
        choices = []
        template_score = float(region.get("template_score") or 0)
        if template_score > 0:
            choices.append(("Template", _clamp(template_score)))
        ocr_score = _confidence(region)
        if ocr_score > 0:
            choices.append(("OCR", ocr_score))
        landmark_score = float(region.get("landmark_anchor_score") or 0)
        if landmark_score > 0:
            choices.append(("Landmark Anchor", _clamp(landmark_score)))
        if not choices:
            return {"method": "OCR", "score": 0.0, "reliability": 0.5}
        node = SCENE_NODE.get(scene, "unknown")
        label_key = _normal(region.get("label"))
        template_key = str(region.get("template_file") or label_key)
        reliability = self._read_reliability(node, label_key, template_key)
        ranked = []
        for method, score in choices:
            record = reliability.get(method, {})
            rate = (
                float(record.get("successes", 0)) + 1.0
            ) / (
                float(record.get("attempts", 0)) + 2.0
            )
            ranked.append((0.70 * score + 0.30 * rate, method, score, rate))
        ranked.sort(reverse=True)
        weight, method, score, rate = ranked[0]
        return {
            "method": method, "score": round(score, 4),
            "reliability": round(rate, 4), "ranked_methods": [
                {"method": entry[1], "score": round(entry[2], 4), "reliability": round(entry[3], 4)}
                for entry in ranked
            ],
        }

    def _read_reliability(
        self, node_id: str, label: str, template_key: str,
    ) -> dict[str, Any]:
        try:
            payload = json.loads(self.graph_path.read_text(encoding="utf-8"))
            entries = payload.get("tap_reliability") or {}
            key = f"{node_id}|{label}|{template_key}"
            return dict(entries.get(key) or {})
        except (OSError, ValueError, TypeError):
            return {}

    def record_tap_outcome(
        self, node_id: str, region: dict[str, Any], method: str, success: bool,
    ) -> dict[str, Any]:
        node = str(node_id or "unknown")
        label = _normal(region.get("label"))
        template_key = str(region.get("template_file") or label)
        safe_method = method if method in {"Template", "OCR", "Landmark Anchor"} else "OCR"
        key = f"{node}|{label}|{template_key}"
        with self._lock:
            try:
                if self.graph_path.is_symlink():
                    return {"saved": False, "reason": "ui_graph_symlink"}
                payload = json.loads(self.graph_path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    return {"saved": False, "reason": "invalid_ui_graph"}
                entries = payload.setdefault("tap_reliability", {})
                record = entries.setdefault(key, {})
                previous = dict(record.get(safe_method) or {})
                attempts = int(previous.get("attempts", 0)) + 1
                successes = int(previous.get("successes", 0)) + int(bool(success))
                record[safe_method] = {
                    "attempts": attempts, "successes": successes,
                    "failures": attempts - successes,
                    "success_rate": round(successes / max(1, attempts), 4),
                    "updated_at": _utc_now(),
                }
                payload["vision_intelligence_v4_schema"] = 1
                payload["updated_at"] = _utc_now()
                temporary = self.graph_path.with_suffix(".v4.tmp")
                temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                temporary.replace(self.graph_path)
                return {"saved": True, "key": key, "method": safe_method, **record[safe_method]}
            except (OSError, ValueError, TypeError) as exc:
                return {"saved": False, "reason": str(exc)[:180]}


vision_intelligence_v4 = VisionIntelligenceV4()


@router.get("/status")
def api_vision_v4_status(instance_id: str | None = Query(default=None)):
    if instance_id:
        return vision_intelligence_v4_status_payload(instance_id)
    return {"instances": list(vision_intelligence_v4._last_scene.values())}


def vision_intelligence_v4_status_payload(instance_id: str) -> dict[str, Any]:
    scene = vision_intelligence_v4.last_stable_scene(instance_id)
    plan = vision_intelligence_v4.planned_transition(instance_id)
    return {
        "instance_id": str(instance_id),
        "scene": scene or "unknown",
        "planned_transition": plan,
    }


@router.get("/xray")
def api_vision_v4_xray(instance_id: str = Query(min_length=1, max_length=128)):
    """Return fresh OCR/semantic bounds for the live Vision X-Ray SVG overlay."""
    try:
        from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan, brain
        _adb_path, _serial, raw = _capture_instance(instance_id)
        image = _screen_from_bytes(raw)
        regions, screen_text, ocr_status = _ocr_scan(image)
        classified = vision_intelligence_v4.classify(instance_id, image, regions, screen_text)
        graph = brain.graph()
        vision_intelligence_v4.annotate_landmark_scores(
            image, regions, graph, str(classified.get("scene") or "unknown"),
        )
        boxes = []
        for region in regions:
            confidence = round(_confidence(region) * 100.0, 1)
            label = str(region.get("label") or "").strip()
            normalized = _normal(label)
            if not label:
                continue
            if (
                "$" in label or "💎" in label
                or re.search(r"\b(?:diamond|diamonds|gem|gems|purchase|buy|top[\s-]*up|spend|price)\b", label, re.I)
            ):
                kind = "blocked"
                match_method = "Resource Guardian"
            elif float(region.get("landmark_anchor_score") or 0) >= 0.50:
                kind = "landmark"
                match_method = "Landmark Anchor"
            else:
                # Green means this control has already succeeded through the
                # runtime's Vision + Resource Guardian gate, not merely that OCR
                # happened to read its label with high confidence.
                node = SCENE_NODE.get(str(classified.get("scene") or ""), "unknown")
                normalized_label = _normal(label)
                prefix = f"{node}|{normalized_label}|"
                reliability = {}
                try:
                    graph_payload = json.loads(
                        vision_intelligence_v4.graph_path.read_text(encoding="utf-8")
                    )
                    records = (graph_payload.get("tap_reliability") or {})
                    for key, record in records.items():
                        if str(key).startswith(prefix) and isinstance(record, dict):
                            for method_name, method_record in record.items():
                                if not isinstance(method_record, dict):
                                    continue
                                previous = reliability.get(method_name) or {
                                    "attempts": 0, "successes": 0,
                                }
                                reliability[method_name] = {
                                    "attempts": int(previous["attempts"]) + int(method_record.get("attempts", 0)),
                                    "successes": int(previous["successes"]) + int(method_record.get("successes", 0)),
                                }
                except (OSError, ValueError, TypeError):
                    reliability = {}
                successful_methods = [
                    (float(item["successes"]) / max(1, int(item["attempts"])), name)
                    for name, item in reliability.items()
                    if int(item["attempts"]) > 0 and int(item["successes"]) > 0
                ]
                safe_point = vision_intelligence_v4.safe_tap_point(
                    region, image.width, image.height, regions,
                    edge_inset=0.20, safety_buffer=30.0,
                )
                verified_method = max(successful_methods, default=(0.0, "OCR"))
                if (
                    confidence >= 80.0 and verified_method[0] >= 0.70
                    and safe_point.get("safe")
                ):
                    kind = "safe"
                    match_method = verified_method[1]
                else:
                    kind = "unverified"
                    match_method = (
                        "Template" if region.get("template_score") is not None
                        else "OCR"
                    )
            boxes.append({
                "label": label[:80],
                "left": int(region.get("left", 0)),
                "top": int(region.get("top", 0)),
                "width": int(region.get("width", 0)),
                "height": int(region.get("height", 0)),
                "confidence": confidence,
                "kind": kind,
                "match_method": match_method,
            })
        return {
            "instance_id": str(instance_id),
            "width": image.width, "height": image.height,
            "scene": classified["scene"], "scene_confidence": classified["confidence"],
            "features": classified.get("features", {}),
            "ocr_status": ocr_status, "boxes": boxes,
            "captured_at": _utc_now(),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Vision X-Ray capture failed: {str(exc)[:180]}") from exc
