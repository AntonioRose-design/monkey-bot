"""Fast OCR adapter with a process-wide, thread-safe RapidOCR singleton."""
from __future__ import annotations
import threading
from typing import Any
from PIL import Image
import numpy as np

_lock = threading.RLock()
_engine = None
_engine_error = None

def _get_rapid_ocr():
    global _engine, _engine_error
    with _lock:
        if _engine is None and _engine_error is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _engine = RapidOCR()
            except ImportError as exc:
                _engine_error = exc
        return _engine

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

def rapidocr_words(image: Image.Image):
    engine=_get_rapid_ocr()
    if engine is None:
        return None
    array=np.asarray(image.convert("RGB"))
    result,_=engine(array)
    return normalize_rapidocr_result(result,image.size)

def frame_hash64(png_or_image):
    """Fast deterministic 64-bit grayscale downsample hash (16x28 bytes)."""
    from io import BytesIO
    if isinstance(png_or_image,Image.Image):
        image=png_or_image
    else:
        image=Image.open(BytesIO(png_or_image))
    gray=image.convert("L").resize((16,28),Image.Resampling.BILINEAR)
    data=gray.tobytes()
    value=0
    # Byte hash over the downsample is intentionally exact and cheap.
    import hashlib
    value=int.from_bytes(hashlib.blake2b(data,digest_size=8).digest(),"big")
    return value


_RESOURCE_LABELS = ("Food", "Leaf", "Water", "Fungus", "Diamonds")
_RESOURCE_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*[KMB]?"

def parse_top_nest_hud_resources(text: str) -> dict[str, int | None]:
    """Parse comma-grouped and abbreviated resource counts from top-HUD OCR text."""
    import re
    source = str(text or "")
    values: dict[str, int | None] = {name.casefold(): None for name in _RESOURCE_LABELS}
    for label in _RESOURCE_LABELS:
        match = re.search(rf"\\b{label}\\b\\s*[:：]?\\s*({_RESOURCE_NUMBER})", source, re.IGNORECASE)
        if not match:
            continue
        raw = re.sub(r"\\s+", "", match.group(1)).replace(",", "")
        suffix = raw[-1:].upper() if raw[-1:].isalpha() else ""
        number = float(raw[:-1] if suffix else raw)
        values[label.casefold()] = int(number * {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(suffix, 1))
    return values
