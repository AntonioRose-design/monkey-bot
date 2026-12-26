from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

try:
    import cv2
except Exception:  # broken cv2 must not block import; OCR path remains
    cv2 = None  # type: ignore[assignment]
import numpy as np
from PIL import Image


def _cv2_ok() -> bool:
    if cv2 is None:
        return False
    try:
        from .opencv_health import opencv_usable
        return opencv_usable(cv2)
    except Exception:
        return False

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "assets" / "templates"

# Process-wide cache for immutable OpenCV template pyramids. The file mtime
# invalidates the entry when a verified crop is refreshed during a run.
# Bounded LRU: the previous clear-on-insert held exactly one pyramid, so
# alternating templates (ladybug vs scene anchors) re-read the PNG and
# rebuilt all 32 scales on every call.
from collections import OrderedDict as _OrderedDict

_TEMPLATE_PYRAMID_CACHE: _OrderedDict[tuple[str, int, tuple[float, ...]], tuple[np.ndarray, ...]] = _OrderedDict()
_TEMPLATE_PYRAMID_CACHE_MAX = 32
_TEMPLATE_CACHE_LOCK = __import__("threading").RLock()


def _cached_template_pyramid(path: Path, scales: Sequence[float]) -> tuple[np.ndarray, ...] | None:
    try:
        stat = path.stat()
        scale_key = tuple(float(scale) for scale in scales)
        key = (str(path.resolve()), stat.st_mtime_ns, scale_key)
        with _TEMPLATE_CACHE_LOCK:
            cached = _TEMPLATE_PYRAMID_CACHE.get(key)
            if cached is not None:
                _TEMPLATE_PYRAMID_CACHE.move_to_end(key)
                return cached
            template = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if template is None or template.size == 0:
                return None
            gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            if float(gray.std()) < 2.0:
                return None
            pyramid = tuple(
                cv2.resize(gray, (round(gray.shape[1] * scale), round(gray.shape[0] * scale)),
                           interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
                for scale in scale_key
                if round(gray.shape[1] * scale) >= 12 and round(gray.shape[0] * scale) >= 12
            )
            # Drop stale-mtime entries for this path, keep other templates.
            for stale in [k for k in _TEMPLATE_PYRAMID_CACHE
                          if k[0] == key[0] and k[1] != key[1]]:
                del _TEMPLATE_PYRAMID_CACHE[stale]
            _TEMPLATE_PYRAMID_CACHE[key] = pyramid
            _TEMPLATE_PYRAMID_CACHE.move_to_end(key)
            while len(_TEMPLATE_PYRAMID_CACHE) > _TEMPLATE_PYRAMID_CACHE_MAX:
                _TEMPLATE_PYRAMID_CACHE.popitem(last=False)
            return pyramid
    except (OSError, ValueError, TypeError):
        return None


@dataclass(frozen=True)
class TemplateMatch:
    name: str
    score: float
    left: int
    top: int
    width: int
    height: int
    x_norm: float
    y_norm: float

    @property
    def center(self) -> tuple[int, int]:
        return self.left + self.width // 2, self.top + self.height // 2

    def to_target_dict(self, label: str | None = None) -> dict[str, object]:
        return {
            "label": label or self.name, "text": label or self.name,
            "x_norm": self.x_norm, "y_norm": self.y_norm,
            "left": self.left, "top": self.top, "width": self.width,
            "height": self.height, "confidence": round(self.score * 100.0, 2),
            "source": f"opencv_template:{self.name}", "match_method": "opencv_template",
            "template_score": self.score, "bypass_currency_buffer": True,
        }


def pil_to_bgr(image: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)


def save_template_crop(image: Image.Image, name: str,
                       norm_box: tuple[float, float, float, float]) -> Path:
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    w, h = image.size
    x1, y1, x2, y2 = norm_box
    crop = image.crop((max(0, round(w*x1)), max(0, round(h*y1)),
                       min(w, round(w*x2)), min(h, round(h*y2))))
    if crop.width < 12 or crop.height < 12:
        raise ValueError("Template crop is too small to be useful.")
    path = TEMPLATE_DIR / f"{name}.png"
    crop.save(path)
    return path


def match_template_multiscale(
    screen: Image.Image, template_name: str, *,
    search_region_norm: tuple[float, float, float, float] = (0, 0, 1, 1),
    scales: Sequence[float] = tuple(round(v, 2) for v in np.arange(0.50, 2.051, 0.05)),
    threshold: float = 0.74,
) -> TemplateMatch | None:
    if not _cv2_ok():
        return None  # broken cv2: OCR-only, never crash
    path = TEMPLATE_DIR / f"{template_name}.png"
    if not path.is_file():
        return None
    full = pil_to_bgr(screen)
    height, width = full.shape[:2]
    x1, y1 = max(0, round(width*search_region_norm[0])), max(0, round(height*search_region_norm[1]))
    x2, y2 = min(width, round(width*search_region_norm[2])), min(height, round(height*search_region_norm[3]))
    roi = full[y1:y2, x1:x2]
    if roi.size == 0:
        return None
    roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    pyramid = _cached_template_pyramid(path, scales)
    if not pyramid:
        return None
    best = None
    for resized in pyramid:
        th, tw = resized.shape[:2]
        if tw >= roi_gray.shape[1] or th >= roi_gray.shape[0]:
            continue
        scores = cv2.matchTemplate(roi_gray, resized, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(scores)
        if score >= threshold and (best is None or score > best.score):
            left, top = x1 + loc[0], y1 + loc[1]
            best = TemplateMatch(template_name, float(score), left, top, tw, th,
                round((left + tw/2)/width, 4), round((top + th/2)/height, 4))
    return best


def find_ladybug_hud_icon(
    screen: Image.Image,
    blocked_boxes: Iterable[tuple[int, int, int, int]] = (),
) -> TemplateMatch | None:
    if not _cv2_ok():
        return None  # broken cv2: OCR-only, never crash
    # Cover both operator-observed Ladybug positions: top-right rail
    # (~0.92, 0.18) and the verified tap anchor (~0.85, 0.34).  The old
    # y<=0.26 window could not see the icon at the tap position at all.
    hit = match_template_multiscale(
        screen, "nest_hud_ladybug",
        search_region_norm=(0.78, 0.08, 0.99, 0.42), threshold=0.74,
    )
    blocked = tuple(blocked_boxes)
    if hit is not None:
        cx, cy = hit.center
        if not any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in blocked):
            return hit
    bgr = pil_to_bgr(screen)
    h, w = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    x1, y1, x2, y2 = int(w*.78), int(h*.08), int(w*.99), int(h*.42)
    roi = hsv[y1:y2, x1:x2]
    red = cv2.bitwise_or(
        cv2.inRange(roi, np.array([0,135,120]), np.array([10,255,255])),
        cv2.inRange(roi, np.array([168,135,120]), np.array([180,255,255])),
    )
    gold = cv2.dilate(cv2.inRange(roi, np.array([15,120,140]), np.array([34,255,255])),
                      np.ones((19,19), np.uint8))
    paired = cv2.morphologyEx(cv2.bitwise_and(red, gold), cv2.MORPH_CLOSE,
                              np.ones((7,7), np.uint8))
    contours, _ = cv2.findContours(paired, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_box, best_area = None, 0.0
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 35:
            continue
        bx, by, bw, bh = cv2.boundingRect(contour)
        cx, cy = x1 + bx + bw//2, y1 + by + bh//2
        if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in blocked):
            continue
        if area > best_area:
            best_area, best_box = area, (x1+bx, y1+by, bw, bh)
    if best_box is None:
        return None
    left, top, bw, bh = best_box
    pad = max(12, round(min(w,h)*.018))
    left, top = max(0,left-pad), max(0,top-pad)
    bw, bh = min(w-left,bw+2*pad), min(h-top,bh+2*pad)
    return TemplateMatch("nest_hud_ladybug_hsv", .86, left, top, bw, bh,
                         round((left+bw/2)/w,4), round((top+bh/2)/h,4))


def region_has_red_badge(screen: Image.Image,
                         norm_box: tuple[float,float,float,float]) -> bool:
    if not _cv2_ok():
        return False  # broken cv2: OCR-only, never crash
    bgr = pil_to_bgr(screen)
    h,w = bgr.shape[:2]
    x1,y1 = max(0,round(w*norm_box[0])),max(0,round(h*norm_box[1]))
    x2,y2 = min(w,round(w*norm_box[2])),min(h,round(h*norm_box[3]))
    roi = bgr[y1:y2,x1:x2]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)
    mask = cv2.bitwise_or(
        cv2.inRange(hsv,np.array([0,150,140]),np.array([9,255,255])),
        cv2.inRange(hsv,np.array([170,150,140]),np.array([180,255,255])),
    )
    return cv2.countNonZero(mask) >= 28


def button_is_gold_active(screen: Image.Image,
                          box_px: tuple[int,int,int,int]) -> bool:
    if not _cv2_ok():
        return False  # broken cv2: OCR-only, never crash
    bgr = pil_to_bgr(screen)
    h,w = bgr.shape[:2]
    x1,y1 = max(0,box_px[0]),max(0,box_px[1])
    x2,y2 = min(w,box_px[2]),min(h,box_px[3])
    roi = bgr[y1:y2,x1:x2]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv,np.array([14,110,140]),np.array([34,255,255]))
    return cv2.countNonZero(gold) / float(roi.shape[0]*roi.shape[1]) >= .22

def reinforce_learned_anchor(scene_key: str, target_key: str, x_norm: float,
                             y_norm: float, *, verified: bool = True) -> None:
    """Persist verified anchor reinforcement or a failed observation."""
    from datetime import datetime, timezone
    from .database import connect
    now=datetime.now(timezone.utc).isoformat()
    with connect() as db:
        db.execute("""INSERT INTO learned_anchors
            (scene_key,target_key,x_norm,y_norm,success_count,fail_count,updated_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(scene_key,target_key) DO UPDATE SET
              x_norm=CASE WHEN excluded.success_count>0 THEN
                (learned_anchors.x_norm*learned_anchors.success_count+excluded.x_norm)/
                (learned_anchors.success_count+1) ELSE learned_anchors.x_norm END,
              y_norm=CASE WHEN excluded.success_count>0 THEN
                (learned_anchors.y_norm*learned_anchors.success_count+excluded.y_norm)/
                (learned_anchors.success_count+1) ELSE learned_anchors.y_norm END,
              success_count=learned_anchors.success_count+excluded.success_count,
              fail_count=learned_anchors.fail_count+excluded.fail_count,
              updated_at=excluded.updated_at""",
            (str(scene_key),str(target_key),float(x_norm),float(y_norm),
             1 if verified else 0,0 if verified else 1,now))

def get_learned_anchor(scene_key: str, target_key: str) -> dict | None:
    from .database import connect
    with connect() as db:
        row=db.execute("""SELECT scene_key,target_key,x_norm,y_norm,success_count,fail_count,updated_at
            FROM learned_anchors WHERE scene_key=? AND target_key=?""",
            (str(scene_key),str(target_key))).fetchone()
    return dict(row) if row else None


def record_learned_anchor_failure(scene_key: str, target_key: str) -> None:
    """Record a failed live verification; three failures demote Tier 2."""
    from datetime import datetime, timezone
    from .database import connect
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        db.execute("""UPDATE learned_anchors SET fail_count=fail_count+1, updated_at=?
            WHERE scene_key=? AND target_key=?""", (now, str(scene_key), str(target_key)))


def select_anchor_tier(screen: Image.Image, scene_key: str, target_key: str,
                       live_regions: list[dict], *, min_ocr_confidence: float = 65.0) -> dict | None:
    """Tier 1 template, Tier 2 learned coordinate corroborated by live OCR, Tier 3 live OCR."""
    import re
    safe_scene = re.sub(r"[^a-z0-9_]+", "_", str(scene_key).casefold()).strip("_") or "unknown"
    safe_target = re.sub(r"[^a-z0-9_]+", "_", str(target_key).casefold()).strip("_") or "target"
    template_name = f"{safe_scene}_{safe_target}"
    hit = match_template_multiscale(screen, template_name, threshold=0.78)
    if hit is not None:
        candidate = hit.to_target_dict(target_key)
        candidate["anchor_tier"] = 1
        return candidate
    learned = get_learned_anchor(safe_scene, safe_target)
    if learned and int(learned.get("fail_count", 0)) < 3:
        w, h = screen.size
        px, py = float(learned["x_norm"]) * w, float(learned["y_norm"]) * h
        corroborating = []
        for region in live_regions or []:
            try:
                confidence = float(region.get("confidence") or 0)
                cx = float(region.get("x_norm", (float(region.get("left", 0)) + float(region.get("width", 0))/2) / w))
                cy = float(region.get("y_norm", (float(region.get("top", 0)) + float(region.get("height", 0))/2) / h))
            except (TypeError, ValueError):
                continue
            label = str(region.get("label") or region.get("text") or "").casefold()
            if confidence >= min_ocr_confidence and (safe_target.replace("_", " ") in label or label.replace(" ", "_") == safe_target):
                if abs(cx*w-px) <= max(90, w*.12) and abs(cy*h-py) <= max(110, h*.12):
                    corroborating.append(region)
        if corroborating:
            candidate = dict(max(corroborating, key=lambda r: float(r.get("confidence") or 0)))
            candidate["anchor_tier"] = 2
            candidate["learned_anchor"] = True
            return candidate
    # Tier 3 never invents a coordinate: it returns only a current-frame OCR/HSV region.
    candidates = [r for r in (live_regions or []) if str(r.get("label") or r.get("text") or "").casefold() == str(target_key).casefold()]
    if candidates:
        candidate = dict(max(candidates, key=lambda r: float(r.get("confidence") or 0)))
        candidate["anchor_tier"] = 3
        return candidate
    return None
