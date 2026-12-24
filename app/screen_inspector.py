"""Fast OCR adapter (RapidOCR 3.x preferred, legacy 1.4.4 fallback).

Engine loading/normalization is owned by app.ocr_second_pass (tech audit
P1) so the fast path and the UI-brain path can never drift onto different
RapidOCR packages again: this module previously imported
rapidocr_onnxruntime directly, bypassing the 3.x adapter merged in #205.
"""
from __future__ import annotations
import threading
import re
from typing import Any
from PIL import Image
import numpy as np

_lock = threading.RLock()
_engine = None
_engine_source = None
_engine_tried = False

def _get_rapid_ocr():
    """(engine, package) via the shared adapter; (None, None) if absent."""
    global _engine, _engine_source, _engine_tried
    with _lock:
        if not _engine_tried:
            from .ocr_second_pass import load_rapidocr_engine
            _engine, _engine_source = load_rapidocr_engine()
            _engine_tried = True
        return _engine, _engine_source

def rapidocr_package() -> str | None:
    """Which RapidOCR package the fast path loaded (None = unavailable)."""
    return _get_rapid_ocr()[1]

def normalize_rapidocr_result(result, image_size):
    """Convert RapidOCR polygon tuples into the stable MonkeyBot OCR word schema."""
    if not result:
        return []
    width, height = image_size
    normalized=[]
    for row in result:
        try:
            box, raw_text, raw_score = row
            text=str(raw_text or "").strip()
            points=[(float(p[0]),float(p[1])) for p in box]
            if not text or len(points)<4:
                continue
            left=max(0,min(width,int(min(p[0] for p in points))))
            top=max(0,min(height,int(min(p[1] for p in points))))
            right=min(width,int(max(p[0] for p in points)))
            bottom=min(height,int(max(p[1] for p in points)))
            if right<=left or bottom<=top:
                continue
            normalized.append({"text":text,"left":left,"top":top,
                "width":right-left,"height":bottom-top,
                "confidence":round(float(raw_score)*100.0,2)})
        except (TypeError,ValueError,IndexError):
            continue
    return sorted(normalized,key=lambda item:(item["top"]//14,item["left"]))

def warm_rapidocr() -> None:
    """Load the RapidOCR model in the background so the first routine
    click does not pay model-load latency. Best-effort, idempotent."""
    def _load():
        try:
            engine, _package = _get_rapid_ocr()
            if engine is not None:
                engine(np.zeros((64, 64, 3), dtype=np.uint8))
        except Exception:
            pass
    threading.Thread(target=_load, name="monkey-ocr-warm", daemon=True).start()

def rapidocr_words(image: Image.Image):
    """Words via the shared adapter, or None when no engine is installed.

    [] means the engine ran and found nothing; callers must treat both
    None and [] as "try the next fallback" (empty never suppresses
    Tesseract -- audit P1).
    """
    engine, package = _get_rapid_ocr()
    if engine is None:
        return None
    from .ocr_second_pass import run_engine
    return run_engine(engine, image, package or "rapidocr")

_NEST_HUD_BOTTOM_LABELS = {"queen", "quests", "quest", "bag", "mail", "alliance"}

def classify_nest_hud_fast(image: Image.Image, regions: list[dict] | None = None) -> dict | None:
    """Recognize Nest HUD from bottom-bar OCR anchors or cached Ladybug template."""
    height = max(1, image.height)
    labels = set()
    combined = " ".join(str(region.get("label") or region.get("text") or "") for region in regions or []).casefold()
    if re.search(r"popup|modal|dialog|gift center|resource and speed", combined):
        return None
    # "Entrance" (often clipped to "Entra..."), Commander, Power and Profile
    # are elements of the nest HUD itself (launcher badge, avatar, power
    # readout), not proof of an overlay screen. They only disqualify the
    # frame when the bottom-nav anchors those overlay screens lack are also
    # absent (checked below, once anchors are counted).
    hud_element_visible = bool(re.search(r"\bentra\w*|commander|power|profile", combined))
    if any(str(region.get("label") or "").strip().casefold() == "bag"
           and float(region.get("top", 0)) / height < 0.20 for region in regions or []):
        return None
    for region in regions or []:
        label = str(region.get("label") or region.get("text") or "").casefold().strip()
        try:
            top = float(region.get("top", 0))
            region_height = float(region.get("height", 0))
            center_y = (top + region_height / 2) / height
            confidence = float(region.get("confidence") or 0)
        except (TypeError, ValueError):
            continue
        if center_y >= 0.88 and confidence >= 35:
            normalized = re.sub(r"[^a-z]", "", label)
            for candidate in _NEST_HUD_BOTTOM_LABELS:
                if normalized == re.sub(r"[^a-z]", "", candidate):
                    labels.add(candidate)
    if len(labels) >= 2:
        # Honest confidence from evidence count, capped below 1.0: two
        # bottom-bar anchors is good evidence, not a fabricated flat 0.95.
        confidence = round(min(0.97, 0.86 + 0.04 * len(labels)), 4)
        return {"screen_state": "nest_hud", "screen_confidence": confidence,
                "confidence_known": True,
                "reason": "fast_bottom_bar_anchors", "matched_anchors": sorted(labels)}
    if hud_element_visible:
        # Entrance/Commander/Power without bottom-nav anchors is an overlay
        # screen (or unverifiable); do not let the Ladybug template promote it.
        return None
    try:
        from .template_matcher import match_template_multiscale
        hit = match_template_multiscale(image, "nest_hud_ladybug", search_region_norm=(0.78, 0.08, 0.99, 0.27), threshold=0.72)
        if hit and float(getattr(hit, "score", 0.0)) >= 0.72:
            # Confidence derives from the measured template correlation
            # (constrained search region is the second evidence), never
            # a fabricated flat 0.95: a 0.72 hit reports 0.86 and the
            # fast-path 0.92 gate falls through to full classification.
            score = float(hit.score)
            return {"screen_state": "nest_hud",
                    "screen_confidence": round(min(0.97, 0.5 + 0.5 * score), 4),
                    "confidence_known": True,
                    "reason": "cached_nest_hud_ladybug_template", "template_score": score}
    except (ImportError, OSError, ValueError, AttributeError):
        pass
    return None


def frame_hash64(png_or_image):
    """Delegate to the canonical Perception hash (identical values)."""
    from .perception import frame_hash64 as _canonical

    return _canonical(png_or_image)


_RESOURCE_LABELS = ("Food", "Leaf", "Water", "Fungus", "Diamonds")
_RESOURCE_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*[KMB]?"

def parse_top_nest_hud_resources(text: str) -> dict[str, int | None]:
    """Parse comma-grouped and abbreviated resource counts from top-HUD OCR text."""
    import re
    source = str(text or "")
    values: dict[str, int | None] = {name.casefold(): None for name in _RESOURCE_LABELS}
    for label in _RESOURCE_LABELS:
        match = re.search(rf"\b{label}\b\s*[:：]?\s*({_RESOURCE_NUMBER})", source, re.IGNORECASE)
        if not match:
            continue
        raw = re.sub(r"\s+", "", match.group(1)).replace(",", "")
        suffix = raw[-1:].upper() if raw[-1:].isalpha() else ""
        number = float(raw[:-1] if suffix else raw)
        values[label.casefold()] = int(number * {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(suffix, 1))
    return values
