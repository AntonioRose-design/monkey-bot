"""RapidOCR 3.x compatibility adapter + P1 OCR second pass.

Migration path (free only): prefer the new ``rapidocr`` package (3.x,
``from rapidocr import RapidOCR``; calling the engine returns an object with
``boxes``/``txts``/``scores``), fall back to the frozen
``rapidocr_onnxruntime`` 1.4.4 package (engine returns
``([(box, text, score), ...], elapse)``).  Both normalize to the stable
MonkeyBot word schema::

    {"text", "raw_text", "left", "top", "width", "height",
     "confidence", "confidence_known", "source"}

Confidences are honest: a missing/unparseable score becomes ``0.0`` with
``confidence_known=False`` -- never a fabricated 100/1.0.  Raw OCR text is
always preserved in ``raw_text`` even when a fuzzy candidate is accepted.

Second pass (audit P1): when the primary pass fails or returns empty, retry
RapidOCR on an ROI-cropped, upscaled, contrast-normalized copy and map boxes
back to original coordinates; callers then fall through to Tesseract
``--psm 11`` when its executable is present.  An empty RapidOCR result must
never suppress that Tesseract fallback.

Fuzzy candidates are bounded (small edit distance, unique best, length >= 4),
require the same >=78 confidence gate as exact matches, require geometry
corroboration (expected zone and/or neighbour anchors), and never resolve
into spend/blocked labels.  This module lowers no safety or spend guard.
"""
from __future__ import annotations

import importlib
import re
import threading
from typing import Any, Callable

from PIL import Image, ImageFilter, ImageOps

EXACT_CONFIDENCE_GATE = 78.0

_BLOCKED_RE = re.compile(
    r"(?:\$|diamond|gem|top.?up|recharge|purchase|\bbuy\b|spend|paid|premium|"
    r"bundle|real.?money|payment|subscribe|vip.?pack|growth.?fund|"
    r"special.?offer|quick.?complete|heal.?now|reset|replace|unequip|quit)",
    re.IGNORECASE,
)

_lock = threading.RLock()
_engine: Any = None
_engine_source: str | None = None
_engine_tried = False


def _normalize_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _honest_confidence(raw: Any) -> tuple[float, bool]:
    """Return (percent 0-100, known). Unknown scores are 0.0, never 100."""
    try:
        score = float(raw)
    except (TypeError, ValueError):
        return 0.0, False
    if score != score or score in (float("inf"), float("-inf")) or score < 0:
        return 0.0, False
    percent = score * 100.0 if score <= 1.0 else score
    return round(max(0.0, min(100.0, percent)), 2), True


def _word(text: Any, box: Any, score: Any, image_size, source: str) -> dict | None:
    raw_text = str(text or "").strip()
    if not raw_text:
        return None
    try:
        points = [(float(p[0]), float(p[1])) for p in box]
    except (TypeError, ValueError, IndexError):
        return None
    if len(points) < 2:
        return None
    width_px, height_px = image_size
    left = max(0, min(width_px, int(min(p[0] for p in points))))
    top = max(0, min(height_px, int(min(p[1] for p in points))))
    right = min(width_px, int(max(p[0] for p in points)))
    bottom = min(height_px, int(max(p[1] for p in points)))
    if right <= left or bottom <= top:
        return None
    confidence, known = _honest_confidence(score)
    return {
        "text": raw_text,
        "raw_text": raw_text,
        "left": left, "top": top,
        "width": right - left, "height": bottom - top,
        "confidence": confidence,
        "confidence_known": known,
        "source": source,
    }


def normalize_engine_result(result: Any, image_size, source: str = "rapidocr") -> list[dict]:
    """Normalize RapidOCR 3.x objects, 1.4.4 tuples, dicts, or row lists."""
    if result is None:
        return []
    rows: list[tuple[Any, Any, Any]] = []
    # RapidOCR 3.x: RapidOCROutput with .boxes / .txts / .scores.
    # An empty detection sets all three to None (verified against
    # rapidocr 3.10.1 on a blank frame) -- that is [] words, not an
    # iterable payload.
    if hasattr(result, "boxes") and hasattr(result, "txts"):
        raw_boxes = getattr(result, "boxes")
        raw_txts = getattr(result, "txts")
        # boxes is a numpy array when non-empty: no truthiness checks.
        boxes = [] if raw_boxes is None else list(raw_boxes)
        txts = [] if raw_txts is None else list(raw_txts)
        scores = getattr(result, "scores", None) or [None] * len(txts)
        rows = list(zip(boxes, txts, list(scores) + [None] * max(0, len(txts) - len(scores))))
    elif isinstance(result, dict) and ("txts" in result or "texts" in result):
        txts = result.get("txts") or result.get("texts") or []
        boxes = result.get("boxes") or []
        scores = result.get("scores") or [None] * len(txts)
        rows = list(zip(boxes, txts, list(scores) + [None] * max(0, len(txts) - len(scores))))
    else:
        # 1.4.4: (rows, elapse); also accept a bare row list.
        payload = result[0] if isinstance(result, tuple) and result else result
        if payload is None:
            return []
        for row in payload:
            try:
                if len(row) >= 3:
                    rows.append((row[0], row[1], row[2]))
                elif len(row) == 2:
                    rows.append((row[0], row[1], None))
            except TypeError:
                continue
    words = [w for w in (_word(t, b, s, image_size, source) for b, t, s in rows) if w]
    return sorted(words, key=lambda item: (item["top"] // 14, item["left"]))


def load_rapidocr_engine(importer: Callable[[str], Any] | None = None):
    """Try new ``rapidocr`` first, then ``rapidocr_onnxruntime``.

    Returns ``(engine, package_name)`` or ``(None, None)``.  A package that
    imports but fails to construct also falls through to the legacy one.
    """
    import_module = importer or importlib.import_module
    for package in ("rapidocr", "rapidocr_onnxruntime"):
        try:
            module = import_module(package)
            engine = module.RapidOCR()
        except Exception:
            continue
        return engine, package
    return None, None


def _get_engine():
    global _engine, _engine_source, _engine_tried
    with _lock:
        if not _engine_tried:
            _engine, _engine_source = load_rapidocr_engine()
            _engine_tried = True
        return _engine, _engine_source


def reset_engine_cache() -> None:
    global _engine, _engine_source, _engine_tried
    with _lock:
        _engine, _engine_source, _engine_tried = None, None, False


def run_engine(engine: Any, image: Image.Image, source: str = "rapidocr") -> list[dict]:
    import numpy as np

    array = np.asarray(image.convert("RGB"))
    return normalize_engine_result(engine(array), image.size, source)


def rapidocr_words_compat(image: Image.Image, engine: Any = None,
                          source: str | None = None) -> list[dict] | None:
    """Primary OCR via whichever RapidOCR package is installed.

    ``None`` = no engine available; ``[]`` = engine ran, found nothing.
    Callers MUST treat both as "try the next fallback" (empty must not
    suppress Tesseract).
    """
    if engine is None:
        engine, source = _get_engine()
    if engine is None:
        return None
    return run_engine(engine, image, source or "rapidocr")


def enhance_image(image: Image.Image, roi_norm=None, scale: int = 2):
    """Crop to ``roi_norm`` (x0,y0,x1,y1 in 0-1), upscale, autocontrast.

    Returns ``(enhanced_rgb, (offset_x, offset_y), scale)`` so boxes found
    on the enhanced copy map back with :func:`map_words_back`.
    """
    source = image.convert("RGB")
    offset = (0, 0)
    if roi_norm is not None:
        x0, y0, x1, y1 = (float(v) for v in roi_norm)
        left = max(0, min(source.width - 1, int(x0 * source.width)))
        top = max(0, min(source.height - 1, int(y0 * source.height)))
        right = max(left + 1, min(source.width, int(x1 * source.width)))
        bottom = max(top + 1, min(source.height, int(y1 * source.height)))
        source = source.crop((left, top, right, bottom))
        offset = (left, top)
    scale = max(1, int(scale))
    enhanced = source.convert("L").resize(
        (max(1, source.width * scale), max(1, source.height * scale)),
        Image.Resampling.LANCZOS,
    )
    enhanced = ImageOps.autocontrast(enhanced).filter(ImageFilter.SHARPEN)
    return enhanced.convert("RGB"), offset, scale


def map_words_back(words, offset, scale, image_size) -> list[dict]:
    mapped = []
    for word in words or []:
        item = dict(word)
        item["left"] = max(0, min(image_size[0] - 1, offset[0] + round(word["left"] / scale)))
        item["top"] = max(0, min(image_size[1] - 1, offset[1] + round(word["top"] / scale)))
        item["width"] = max(1, round(word["width"] / scale))
        item["height"] = max(1, round(word["height"] / scale))
        item.setdefault("raw_text", item.get("text", ""))
        mapped.append(item)
    return mapped


def second_pass_rapidocr(image: Image.Image, roi_norm=None, scale: int = 2,
                         rapid_fn: Callable | None = None) -> list[dict]:
    """ROI upscale+contrast RapidOCR retry; [] if engine absent/still empty."""
    enhanced, offset, used_scale = enhance_image(image, roi_norm=roi_norm, scale=scale)
    fn = rapid_fn or rapidocr_words_compat
    try:
        words = fn(enhanced)
    except Exception:
        return []
    if not words:
        return []
    mapped = map_words_back(words, offset, used_scale, image.size)
    for item in mapped:
        item["pass"] = 2
        item["source"] = f"{item.get('source', 'rapidocr')}_second_pass"
    return mapped


def empty_ocr_fallback_words(image: Image.Image,
                             rapid_fn: Callable | None = None) -> list[dict]:
    """Bounded OCR-empty fallback: full-frame, then cropped strips.

    Live failure (2026-12-25): a nest HUD frame OCR'd completely empty
    (scene unknown, 0 regions) although the Quests/Bag/Mail/Alliance/
    More bottom-bar labels were plainly visible, so Daily Quest failed
    entry_not_found with no tap.  After the full-frame second pass,
    retry RapidOCR on the bottom HUD strip and then the top strip,
    upscaled harder; boxes are mapped back to full-frame coordinates
    by :func:`second_pass_rapidocr`.  First non-empty result wins;
    still-empty returns [] and callers fail closed with a named code
    (never a blind tap, never Android Back at HUD/unknown).
    """
    attempts = (
        (None, 2, "full_frame"),
        ((0.0, 0.74, 1.0, 1.0), 3, "bottom_hud_strip"),
        ((0.0, 0.0, 1.0, 0.26), 3, "top_strip"),
    )
    for roi_norm, scale, tag in attempts:
        words = second_pass_rapidocr(
            image, roi_norm=roi_norm, scale=scale, rapid_fn=rapid_fn)
        if words:
            for item in words:
                item["ocr_fallback"] = tag
            return words
    return []


def tesseract_words_psm11(image: Image.Image, command: str | None,
                          data_fn: Callable | None = None,
                          min_confidence: float = 20.0) -> list[dict] | None:
    """Tesseract ``--psm 11`` words, or None when no executable is present."""
    if not command:
        return None
    if data_fn is None:
        try:
            import pytesseract
            from pytesseract import Output
        except ImportError:
            return None
        pytesseract.pytesseract.tesseract_cmd = command

        def data_fn(img):  # noqa: F811 - real runner
            return pytesseract.image_to_data(
                img, lang="eng", config="--psm 11", output_type=Output.DICT)

    data = data_fn(image) or {}
    words = []
    for index, raw in enumerate(data.get("text", [])):
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            confidence, known = _honest_confidence(data["conf"][index])
            # Tesseract conf is already 0-100 (or -1); _honest_confidence
            # treats <=1 as a fraction, so re-read the raw value directly.
            raw_conf = float(data["conf"][index])
            confidence, known = (round(max(0.0, min(100.0, raw_conf)), 2), True) \
                if raw_conf >= 0 else (0.0, False)
            left, top = int(data["left"][index]), int(data["top"][index])
            width, height = int(data["width"][index]), int(data["height"][index])
        except (ValueError, TypeError, KeyError, IndexError):
            continue
        if not known or confidence < min_confidence or width < 1 or height < 1:
            continue
        words.append({
            "text": text, "raw_text": text, "left": left, "top": top,
            "width": width, "height": height, "confidence": confidence,
            "confidence_known": True, "source": "tesseract_psm11",
        })
    return words


def levenshtein(a: str, b: str, max_distance: int) -> int:
    """Edit distance, early-exiting above ``max_distance`` (returns >max)."""
    if abs(len(a) - len(b)) > max_distance:
        return max_distance + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        if min(current) > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]


def _centre(word, image_size) -> tuple[float, float]:
    return ((float(word["left"]) + float(word["width"]) / 2) / max(1, image_size[0]),
            (float(word["top"]) + float(word["height"]) / 2) / max(1, image_size[1]))


def fuzzy_label_candidate(raw_text, candidates, *, word, image_size,
                          confidence, expected_zone=None,
                          neighbour_anchors=None, min_neighbours: int = 1):
    """Bounded fuzzy label match, or None.  Never lowers safety gates.

    Exact matches and fuzzy matches alike require confidence >= 78.
    Fuzzy additionally requires: normalized length >= 4, edit distance
    <=1 (<=2 only for length >= 8), a unique best candidate, geometry
    corroboration (centre inside ``expected_zone`` and/or at least
    ``min_neighbours`` neighbour anchors within 0.35 normalized distance),
    and neither raw text nor candidate may look like a spend/blocked label.
    The returned confidence is the raw OCR confidence, unboosted, and
    ``raw_text`` is preserved.
    """
    raw = str(raw_text or "").strip()
    normalized = _normalize_text(raw)
    try:
        conf = float(confidence)
    except (TypeError, ValueError):
        return None
    if not normalized or conf < EXACT_CONFIDENCE_GATE:
        return None
    if _BLOCKED_RE.search(raw):
        return None
    unique = {}
    for candidate in candidates or []:
        label = str(candidate or "").strip()
        key = _normalize_text(label)
        if key and label != "Spend Block" and not _BLOCKED_RE.search(label):
            unique.setdefault(key, label)
    if normalized in unique:
        return {"label": unique[normalized], "raw_text": raw,
                "edit_distance": 0, "fuzzy": False, "confidence": conf,
                "corroboration": "exact"}
    if len(normalized) < 4:
        return None
    max_distance = 2 if len(normalized) >= 8 else 1
    scored = sorted(
        ((levenshtein(normalized, key, max_distance), label)
         for key, label in unique.items() if len(key) >= 4),
        key=lambda item: item[0],
    )
    if not scored or scored[0][0] > max_distance:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None  # ambiguous: fail closed
    # Geometry corroboration is mandatory for fuzzy.
    try:
        cx, cy = _centre(word, image_size)
    except (KeyError, TypeError, ValueError):
        return None
    corroboration = None
    if expected_zone is not None:
        x0, y0, x1, y1 = (float(v) for v in expected_zone)
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            corroboration = "expected_zone"
    if corroboration is None and neighbour_anchors:
        near = 0
        for anchor in neighbour_anchors:
            try:
                ax, ay = _centre(anchor, image_size)
            except (KeyError, TypeError, ValueError):
                continue
            if abs(ax - cx) <= 0.35 and abs(ay - cy) <= 0.35:
                near += 1
        if near >= max(1, min_neighbours):
            corroboration = "neighbour_anchors"
    if corroboration is None:
        return None
    return {"label": scored[0][1], "raw_text": raw,
            "edit_distance": scored[0][0], "fuzzy": True,
            "confidence": conf, "corroboration": corroboration}
