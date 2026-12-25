"""ROI-only RapidOCR: OCR the strip that matters, not the whole frame.

Free-stack rule (Antonio 2026-12-24): no full OCR every step. Bottom-nav
labels live in the bottom band, donate controls in the lower panel,
headers in the top band. ``ocr_roi`` crops the normalized ROI, runs
RapidOCR on the crop only, and maps boxes back to full-frame pixels.
Falls back to [] when the engine is absent -- callers then use the
full-frame path; ROI results never invent a control.
"""
from __future__ import annotations

ROI_PRESETS = {
    "bottom_nav": (0.0, 0.86, 1.0, 1.0),
    "header": (0.0, 0.0, 1.0, 0.16),
    "lower_panel": (0.0, 0.55, 1.0, 1.0),
    "center_modal": (0.08, 0.18, 0.92, 0.82),
}


def map_roi_regions(regions, *, roi_norm, image_size):
    """Map ROI-crop region boxes to full-frame pixel coordinates."""
    width, height = image_size
    x0, y0, x1, y1 = (float(v) for v in roi_norm)
    left_px, top_px = round(x0 * width), round(y0 * height)
    mapped = []
    for region in regions or []:
        if not isinstance(region, dict):
            continue
        item = dict(region)
        try:
            item["left"] = int(item.get("left") or 0) + left_px
            item["top"] = int(item.get("top") or 0) + top_px
        except (TypeError, ValueError):
            continue
        item["source"] = item.get("source") or "rapidocr_roi"
        mapped.append(item)
    return mapped


def ocr_roi(image, roi="bottom_nav", *, ocr_words=None):
    """RapidOCR on one ROI crop only; regions in full-frame pixels."""
    roi_norm = ROI_PRESETS.get(roi, roi)
    width, height = image.size
    x0, y0, x1, y1 = (float(v) for v in roi_norm)
    crop = image.crop((round(x0 * width), round(y0 * height),
                       round(x1 * width), round(y1 * height)))
    if ocr_words is None:
        try:
            from .ocr_second_pass import rapidocr_words_compat
            words = rapidocr_words_compat(crop)
        except Exception:
            return []
    else:
        words = ocr_words(crop)
    regions = [{
        "label": str(word.get("text") or ""),
        "left": int(word.get("left") or 0), "top": int(word.get("top") or 0),
        "width": int(word.get("width") or 0),
        "height": int(word.get("height") or 0),
        "confidence": float(word.get("confidence") or 0),
    } for word in words or [] if isinstance(word, dict)]
    return map_roi_regions(regions, roi_norm=roi_norm,
                           image_size=(width, height))
