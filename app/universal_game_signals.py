"""Universal, language-independent Ant Legion visual signal detectors.

OpenCV is optional at import time; callers receive empty detections when unavailable.
All coordinates are absolute pixel hit-boxes. OCR is only used inside candidate
action-button boxes, never against popup headlines.
"""
from __future__ import annotations

import re
from typing import Any, Callable

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - exercised on minimal desktop installs
    cv2 = None
    np = None

COST_RE = re.compile(r"(?:\$|€|£|¥|USD\b|\bBUY\b|TOP[ -]?UP)", re.I)
DIAMOND_RE = re.compile(r"(?:♦|◆|💎|◇)\s*\d+|\d+\s*(?:♦|◆|💎|◇)")
ACTION_HUES = {"gold": ((15, 70, 70), (38, 255, 255)),
               "green": ((38, 55, 45), (95, 255, 255))}


def _array(image: Any):
    if cv2 is None or np is None or image is None:
        return None
    if hasattr(image, "convert"):
        image = np.asarray(image.convert("RGB"))[:, :, ::-1]
    arr = np.asarray(image)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return None
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return arr[:, :, :3]


def _contours(mask):
    found = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return found[0] if len(found) == 2 else found[1]


def detect_notification_badges(image: Any, *, exclude_top_left: float = 0.26) -> list[dict]:
    """Find red circular dots and gold exclamation badges; skip avatar/VIP corner."""
    frame = _array(image)
    if frame is None:
        return []
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    red1 = cv2.inRange(hsv, np.array((0, 95, 85)), np.array((12, 255, 255)))
    red2 = cv2.inRange(hsv, np.array((168, 95, 85)), np.array((180, 255, 255)))
    gold = cv2.inRange(hsv, np.array((15, 100, 105)), np.array((39, 255, 255)))
    output = []
    for mask, kind, priority in ((cv2.bitwise_or(red1, red2), "red_dot", 0),
                                 (gold, "gold_exclamation", 1)):
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        for contour in _contours(mask):
            x, y, bw, bh = cv2.boundingRect(contour)
            area = cv2.contourArea(contour)
            if area < 12 or bw < 4 or bh < 4 or bw > w * .12 or bh > h * .12:
                continue
            cx, cy = x + bw / 2, y + bh / 2
            if cx < w * exclude_top_left and cy < h * .28:
                continue
            ratio = bw / max(1, bh)
            perimeter = cv2.arcLength(contour, True)
            circularity = (4 * 3.14159 * area / (perimeter * perimeter)) if perimeter else 0
            if kind == "red_dot" and (not .62 <= ratio <= 1.45 or circularity < .42):
                continue
            if kind == "gold_exclamation" and not .45 <= ratio <= 1.65:
                continue
            output.append({"kind": kind, "priority": priority, "left": x, "top": y,
                           "width": bw, "height": bh, "center_x": round(cx),
                           "center_y": round(cy), "confidence": round(min(0.99, .55 + circularity * .4), 3)})
    return sorted(output, key=lambda item: (item["priority"], item["top"], item["left"]))


def button_cost_safe(text: str) -> bool:
    """Reject empty OCR and price/purchase evidence within a candidate button box."""
    value = str(text or "").strip()
    return bool(value) and not COST_RE.search(value) and not DIAMOND_RE.search(value)


def _diamond_icon_with_number(crop, text: str) -> bool:
    """Detect a small diamond-shaped icon paired with a numeric cost in the same box."""
    if not re.search(r"\d+", str(text or "")):
        return False
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    bright = cv2.inRange(hsv, np.array((0, 0, 150)), np.array((180, 110, 255)))
    contours = _contours(cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)))
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 12 or area > 700:
            continue
        perimeter = cv2.arcLength(contour, True)
        polygon = cv2.approxPolyDP(contour, .07 * perimeter, True)
        if len(polygon) != 4:
            continue
        x, y, w, h = cv2.boundingRect(polygon)
        if .55 <= w / max(1, h) <= 1.8 and max(w, h) <= 34:
            return True
    return False


def detect_action_buttons(image: Any, ocr: Callable[[Any], Any] | None = None) -> list[dict]:
    """Detect rounded gold/green buttons and OCR only their cropped pixels."""
    frame = _array(image)
    if frame is None:
        return []
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    candidates = []
    for color, (low, high) in ACTION_HUES.items():
        mask = cv2.inRange(hsv, np.array(low), np.array(high))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        for contour in _contours(mask):
            x, y, bw, bh = cv2.boundingRect(contour)
            area = cv2.contourArea(contour)
            ratio = bw / max(1, bh)
            if bw < max(34, int(w * .045)) or bh < max(14, int(h * .018)):
                continue
            if bw > w * .72 or bh > h * .22 or not 1.35 <= ratio <= 8.5:
                continue
            if area < bw * bh * .35:
                continue
            crop = frame[y:y+bh, x:x+bw]
            label = ""
            if ocr is not None:
                try:
                    result = ocr(crop)
                    label = str(result.get("text", "") if isinstance(result, dict) else result or "")
                except Exception:
                    label = ""
            safe = button_cost_safe(label) and not _diamond_icon_with_number(crop, label)
            candidates.append({"kind": color, "left": x, "top": y, "width": bw, "height": bh,
                               "center_x": x + bw // 2, "center_y": y + bh // 2,
                               "ocr_text": label, "cost_safe": safe,
                               "tap_approved": bool(safe), "confidence": .78})
    candidates.sort(key=lambda item: (not item["tap_approved"], -item["width"] * item["height"]))
    return candidates


def detect_corner_navigation(image: Any) -> dict:
    """Detect likely close-X (top-right) and back-arrow (bottom-left) controls."""
    frame = _array(image)
    if frame is None:
        return {"close": [], "back": []}
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 65, 160)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=12,
                            minLineLength=max(5, int(min(w, h) * .012)),
                            maxLineGap=max(2, int(min(w, h) * .008)))
    close, back = [], []
    if lines is not None:
        # OpenCV 4 returns (N,1,4), OpenCV 5 returns (N,4).
        for line in lines.reshape(-1, 4):
            x1, y1, x2, y2 = map(int, line)
            dx, dy = x2-x1, y2-y1
            length = (dx*dx + dy*dy) ** .5
            if length < min(w, h) * .012:
                continue
            cx, cy = (x1+x2)//2, (y1+y2)//2
            if cx > w * .78 and cy < h * .25 and abs(dx) > 0 and .45 < abs(dy/dx) < 2.2:
                close.append((cx, cy))
            if cx < w * .24 and cy > h * .72 and abs(dx) >= abs(dy) * 1.2:
                back.append((cx, cy))
    def cluster(points):
        result = []
        for x, y in points:
            if not any((x-a)**2 + (y-b)**2 < 100 for a, b in result):
                result.append((x, y))
        return [{"center_x": x, "center_y": y} for x, y in result]
    return {"close": cluster(close), "back": cluster(back)}
