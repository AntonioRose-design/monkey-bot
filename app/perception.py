"""Unified Perception facade for MonkeyBot vision (PR 1 foundation, PR 2 runtime).

MonkeyBot grew five vision stacks (v1/v3/v4/v5/v7) plus a verifier,
detectors, a YOLO HUD model and a fast screen inspector.  Each speaks a
slightly different confidence dialect: OCR regions carry 0-100 percent,
v4 scene scores are 0-1, YOLO scores are 0-1 with a 0.35 detector floor,
template scores are 0-1 correlations, and two different floors (80 in
``vision_verifier``/``popup_interrupter``, 0.70 in v4) guarded what was
nominally the same dismissal decision.

This module is the single entry point new code should use.  It does not
replace the stacks yet -- it delegates to them, normalizes every
confidence onto one calibrated 0-1 scale, returns typed results with
evidence and latency, and owns the frame/region caching that keeps
polling loops from re-OCR-ing an unchanged screen.

Confidence contract (the only floors in the codebase from now on):

- ``ACT_CONFIDENCE`` (0.90): act on the evidence as-is.
- ``VERIFY_CONFIDENCE`` (0.70): usable only with a second, independent
  check (fresh recapture, expected-scene match, Guardian approval).
- Below ``VERIFY_CONFIDENCE``: park.  Do not tap; retry later.
- ``SAFE_CONTROL_MIN_CONFIDENCE`` (0.80): exact-label dismissal/safe
  controls.  Stricter than the general verify floor because a wrong
  dismissal tap can land on a purchase control; this preserves the
  historical popup-interrupter/verifier floor of 80 while v4's 0.70
  becomes the general verify floor.  One scale, two named thresholds,
  no magic numbers at call sites.

Normalization mapping (documented, unit-tested):

- Values > 1 are percent (OCR regions, verifier anchors): divide by 100.
- Values in [0, 1] are already unit confidence (v4 scene, template,
  YOLO): used as-is.
- When a measured reliability rate for the source/anchor is known, the
  calibrated confidence blends evidence with track record:
  ``0.70 * normalized + 0.30 * reliability`` -- the same weighting v4's
  ``choose_match_method`` already uses, now applied uniformly.
- Missing/garbage confidence is 0.0 (park), never an optimistic default.

Safety: this facade never taps.  It classifies, scores and recommends
(act / verify / park); executors and the Resource Guardian keep tap
authority, and the popup interrupter keeps dismissal policy.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Sequence

# --- The single confidence scale -------------------------------------------
ACT_CONFIDENCE = 0.90
VERIFY_CONFIDENCE = 0.70
SAFE_CONTROL_MIN_CONFIDENCE = 0.80

# Historical percent form, for callers whose regions still carry 0-100.
SAFE_CONTROL_MIN_CONFIDENCE_PERCENT = SAFE_CONTROL_MIN_CONFIDENCE * 100.0

_EVIDENCE_WEIGHT = 0.70
_RELIABILITY_WEIGHT = 0.30

_FORBIDDEN_LABEL = re.compile(
    r"\b(?:buy|purchase|confirm|spend|pay|top[ -]?up|recharge|accept|upgrade|"
    r"claim|use|yes|ok)\b|[$€£¥₩₹₽₺₫₴₦¢]",
    re.IGNORECASE,
)
_SAFE_LABELS = frozenset(
    {"close x", "x", "close", "cancel", "back", "tap to continue"}
)


class Decision(str, Enum):
    """What a confidence level permits."""

    ACT = "act"        # >= ACT_CONFIDENCE: evidence is sufficient
    VERIFY = "verify"  # >= VERIFY_CONFIDENCE: needs a second check
    PARK = "park"      # below floor: do not tap, retry later


def normalize_confidence(value: Any) -> float:
    """Map any legacy confidence dialect onto the calibrated 0-1 scale."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):  # NaN/inf
        return 0.0
    if number > 1.0:
        number /= 100.0
    return max(0.0, min(1.0, number))


def calibrate_confidence(value: Any, *, reliability: float | None = None) -> float:
    """Normalize, then blend with a measured reliability rate if known.

    ``reliability`` is a Laplace-smoothed success rate in [0, 1] for the
    anchor/method (as v4 tracks).  Without it this is pure normalization,
    so adoption never silently changes a decision.
    """
    normalized = normalize_confidence(value)
    if reliability is None:
        return round(normalized, 4)
    rate = max(0.0, min(1.0, float(reliability)))
    return round(_EVIDENCE_WEIGHT * normalized + _RELIABILITY_WEIGHT * rate, 4)


def decide(confidence: Any, *, safety_critical: bool = False) -> Decision:
    """Confidence-aware decision helper -- the one policy for all callers.

    Safety-critical decisions (dismissals, anything adjacent to spend)
    raise the park floor to ``SAFE_CONTROL_MIN_CONFIDENCE``: between
    0.80 and 0.90 they still require verification, below 0.80 they park
    even though a general-purpose read would be allowed to verify.
    """
    score = normalize_confidence(confidence)
    if score >= ACT_CONFIDENCE:
        return Decision.ACT
    floor = SAFE_CONTROL_MIN_CONFIDENCE if safety_critical else VERIFY_CONFIDENCE
    if score >= floor:
        return Decision.VERIFY
    return Decision.PARK


# --- Template/icon fusion (tech audit P4) ---------------------------------
# OCR text, OpenCV template correlation and icon/YOLO detections are
# independent evidence kinds.  Agreement between kinds at the same place
# raises confidence; a single kind is capped so no lone detector can
# fabricate certainty, and the fused value is never 1.0.  Notification
# badges are evidence, never tap targets (2026-12-24 Base Rewards loop).
_SINGLE_SOURCE_CAP = 0.92
_FUSED_CAP = 0.98
_BADGE_LABEL = re.compile(r"^\d{1,3}\+?$")


def _evidence_kind(source: Any) -> str:
    raw = str(source or "").casefold()
    if raw.startswith("opencv_template") or "template" in raw:
        return "template"
    if "yolo" in raw or "icon" in raw or "detector" in raw:
        return "icon"
    return "ocr"


def is_badge_region(item: Mapping[str, Any]) -> bool:
    """True for notification-badge-like regions: evidence, never a target."""
    if item.get("is_badge") is True or item.get("badge") is True:
        return True
    label = normal_label(item.get("label") or item.get("text"))
    try:
        width, height = float(item.get("width") or 0), float(item.get("height") or 0)
    except (TypeError, ValueError):
        return False
    return bool(_BADGE_LABEL.match(label)) and 0 < width <= 64 and 0 < height <= 64


def fuse_evidence(items: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Fuse overlapping OCR/template/icon evidence into one honest score.

    Noisy-or over per-kind best confidences, capped: one kind alone
    <= 0.92, agreement <= 0.98, unknown confidence contributes 0.
    Returns {confidence, kinds, agreement, tap_target}.
    """
    best: dict[str, float] = {}
    tap_target = False
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        if is_badge_region(item):
            continue  # badges corroborate presence, never become targets
        tap_target = True
        kind = _evidence_kind(item.get("source"))
        score = normalize_confidence(
            item.get("calibrated_confidence", item.get("confidence"))
        )
        if item.get("confidence_known") is False:
            score = 0.0
        best[kind] = max(best.get(kind, 0.0), score)
    if not best:
        return {"confidence": 0.0, "kinds": [], "agreement": False,
                "tap_target": False}
    survival = 1.0
    for score in best.values():
        survival *= 1.0 - score
    fused = 1.0 - survival
    cap = _FUSED_CAP if len(best) >= 2 else _SINGLE_SOURCE_CAP
    return {"confidence": round(min(cap, fused), 4),
            "kinds": sorted(best), "agreement": len(best) >= 2,
            "tap_target": tap_target}


def _overlap_ratio(a: Mapping[str, Any], b: Mapping[str, Any]) -> float:
    def box(item):
        try:
            left, top = float(item.get("left") or 0), float(item.get("top") or 0)
            return left, top, left + float(item.get("width") or 0), top + float(item.get("height") or 0)
        except (TypeError, ValueError):
            return 0.0, 0.0, 0.0, 0.0
    ax0, ay0, ax1, ay1 = box(a)
    bx0, by0, bx1, by1 = box(b)
    inter = max(0.0, min(ax1, bx1) - max(ax0, bx0)) * max(0.0, min(ay1, by1) - max(ay0, by0))
    smaller = min(max(0.0, (ax1 - ax0) * (ay1 - ay0)), max(0.0, (bx1 - bx0) * (by1 - by0)))
    return inter / smaller if smaller > 0 else 0.0


def annotate_fusion(regions: list[dict[str, Any]]) -> int:
    """Stamp fused_confidence/evidence_kinds on overlapping region groups.

    Wired into Perception.annotate_inspection so live inspections carry
    P4 fusion; never removes regions and never raises a lone source
    above the single-source cap.  Returns how many regions were fused
    from >= 2 evidence kinds.
    """
    fused_count = 0
    for item in regions:
        if not isinstance(item, dict):
            continue
        group = [item] + [
            other for other in regions
            if other is not item and isinstance(other, dict)
            and _overlap_ratio(item, other) >= 0.5
        ]
        fused = fuse_evidence(group)
        item["fused_confidence"] = fused["confidence"]
        item["evidence_kinds"] = fused["kinds"]
        # A badge overlapping a real control is still never the target.
        item["tap_target"] = fused["tap_target"] and not is_badge_region(item)
        if fused["agreement"]:
            fused_count += 1
    return fused_count


def normal_label(value: Any) -> str:
    """Canonical label normalization (retires per-stack ``_normal`` copies)."""
    return re.sub(r"\s+", " ", str(value or "").strip().casefold())


_normal_label = normal_label


@dataclass(frozen=True)
class Region:
    """One perceived control/text region on the calibrated scale."""

    label: str
    left: float
    top: float
    width: float
    height: float
    confidence: float  # calibrated 0-1, always
    source: str = "ocr"
    raw: Mapping[str, Any] = field(default_factory=dict)

    @property
    def center(self) -> tuple[float, float]:
        return (self.left + self.width / 2.0, self.top + self.height / 2.0)

    @property
    def decision(self) -> Decision:
        return decide(self.confidence)

    def to_dict(self) -> dict[str, Any]:
        """Legacy region dict (confidence back in percent for old callers)."""
        merged = dict(self.raw)
        merged.update(
            label=self.label,
            left=self.left,
            top=self.top,
            width=self.width,
            height=self.height,
            confidence=round(self.confidence * 100.0, 2),
            calibrated_confidence=self.confidence,
            source=self.source,
        )
        return merged

    @classmethod
    def from_dict(cls, item: Mapping[str, Any], *, source: str = "ocr") -> "Region":
        def _num(key: str) -> float:
            try:
                return float(item.get(key) or 0.0)
            except (TypeError, ValueError):
                return 0.0

        return cls(
            label=str(item.get("label") or item.get("text") or ""),
            left=_num("left"),
            top=_num("top"),
            width=_num("width"),
            height=_num("height"),
            confidence=calibrate_confidence(
                item.get("calibrated_confidence", item.get("confidence"))
            ),
            source=str(item.get("source") or source),
            raw=dict(item),
        )


@dataclass(frozen=True)
class PerceptionResult:
    """Typed outcome of one perception pass."""

    scene: str
    confidence: float  # calibrated scene confidence, 0-1
    regions: tuple[Region, ...] = ()
    text: str = ""
    evidence: tuple[str, ...] = ()
    latency_ms: float = 0.0
    fingerprint: str = ""
    cache_hit: bool = False
    sources: Mapping[str, Any] = field(default_factory=dict)

    @property
    def decision(self) -> Decision:
        return decide(self.confidence)

    def find(self, labels: Iterable[str]) -> Region | None:
        """Best exact-label region at or above the verify floor."""
        wanted = {_normal_label(label) for label in labels}
        matches = [
            region
            for region in self.regions
            if _normal_label(region.label) in wanted
            and region.confidence >= VERIFY_CONFIDENCE
            and region.width > 0
            and region.height > 0
        ]
        return max(matches, key=lambda r: r.confidence, default=None)

    def safe_controls(
        self, allowed: Iterable[str] | None = None
    ) -> tuple[Region, ...]:
        """Exact-label, non-forbidden dismissal controls at the safe floor."""
        wanted = (
            {_normal_label(label) for label in allowed}
            if allowed is not None
            else set(_SAFE_LABELS)
        )
        controls = [
            region
            for region in self.regions
            if _normal_label(region.label) in wanted
            and not _FORBIDDEN_LABEL.search(_normal_label(region.label))
            and region.confidence >= SAFE_CONTROL_MIN_CONFIDENCE
            and region.width > 0
            and region.height > 0
        ]
        priority = {"close x": 0, "x": 1, "close": 2, "tap to continue": 3,
                    "cancel": 4, "back": 5}
        controls.sort(
            key=lambda r: (priority.get(_normal_label(r.label), 9), -r.confidence)
        )
        return tuple(controls)

    def to_inspection(self) -> dict[str, Any]:
        """Compatibility dict for legacy inspection consumers."""
        return {
            "scene": self.scene,
            "text": self.text,
            "regions": [region.to_dict() for region in self.regions],
            "fingerprint": self.fingerprint,
            "vision_intelligence_v4": {
                "scene": self.scene,
                "confidence": self.confidence,
                "evidence": list(self.evidence),
            },
            "perception": {
                "confidence": self.confidence,
                "decision": self.decision.value,
                "latency_ms": round(self.latency_ms, 3),
                "cache_hit": self.cache_hit,
                "sources": dict(self.sources),
            },
        }


def scene_of_inspection(inspection: Any) -> str:
    """Scene name from any legacy inspection shape ('' when unknown)."""
    if isinstance(inspection, PerceptionResult):
        return inspection.scene
    if isinstance(inspection, Mapping):
        v4 = inspection.get("vision_intelligence_v4") or {}
        if isinstance(v4, Mapping) and v4.get("scene"):
            return str(v4["scene"])
        legacy = inspection.get("vision_intelligence") or {}
        if isinstance(legacy, Mapping) and legacy.get("screen_state"):
            return str(legacy["screen_state"])
        return str(inspection.get("scene") or inspection.get("screen_state") or "")
    return ""


def frame_fingerprint(image: Any) -> str:
    """Cheap exact frame identity from a downsampled grayscale hash.

    Accepts a PIL image or raw bytes.  Identical fingerprints mean the
    frame is unchanged at perception resolution, so cached OCR/scene
    results are still valid; any tap or scene change that matters moves
    pixels and therefore the fingerprint.
    """
    if isinstance(image, (bytes, bytearray)):
        return hashlib.blake2b(bytes(image), digest_size=16).hexdigest()
    convert = getattr(image, "convert", None)
    resize = getattr(image, "resize", None)
    if convert is None or resize is None:
        return ""
    try:
        from PIL import Image

        small = convert("L").resize((32, 56), Image.Resampling.BILINEAR)
        return hashlib.blake2b(small.tobytes(), digest_size=16).hexdigest()
    except Exception:
        return ""


def frame_hash64(png_or_image: Any) -> int:
    """Canonical 64-bit exact frame hash (16x28 grayscale downsample).

    Byte-identical to the historical ``screen_inspector.frame_hash64``
    (which now delegates here) so existing cache keys do not change.
    Accepts a PIL image or encoded image bytes; returns an int-valued
    hash as ``int`` for compatibility with legacy callers.
    """
    from io import BytesIO

    from PIL import Image

    if isinstance(png_or_image, Image.Image):
        image = png_or_image
    else:
        image = Image.open(BytesIO(png_or_image))
    gray = image.convert("L").resize((16, 28), Image.Resampling.BILINEAR)
    return int.from_bytes(
        hashlib.blake2b(gray.tobytes(), digest_size=8).digest(), "big"
    )


def perceptual_dhash(image: Any) -> str:
    """Canonical 64-bit difference hash (v3/v4 copies delegate here)."""
    from PIL import Image

    gray = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return f"{bits:016x}"


def hash_similarity(left: str, right: str) -> float:
    """Similarity in [0, 1] for two 16-hex dHashes; garbage is 0."""
    if not re.fullmatch(r"[0-9a-fA-F]{16}", str(left or "")) or not re.fullmatch(
        r"[0-9a-fA-F]{16}", str(right or "")
    ):
        return 0.0
    distance = (int(left, 16) ^ int(right, 16)).bit_count()
    return 1.0 - distance / 64.0


@dataclass
class _CacheEntry:
    result: PerceptionResult
    stored_at: float


class PerceptionCache:
    """TTL cache for full-frame and region-of-interest perception.

    Keyed by frame fingerprint (plus ROI for region reads), so an
    unchanged frame never re-runs OCR and a changed frame can never be
    served stale regions -- the two failure modes of the old ad-hoc OCR
    caching.  ``invalidate()`` is called by executors after taps as a
    belt-and-braces measure; fingerprint keying already covers it.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 2.0,
        max_entries: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._clock = clock
        self._entries: dict[str, _CacheEntry] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> PerceptionResult | None:
        if not key:
            return None
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or now - entry.stored_at > self.ttl_seconds:
                if entry is not None:
                    del self._entries[key]
                self.misses += 1
                return None
            self.hits += 1
            return replace(entry.result, cache_hit=True, latency_ms=0.0)

    def put(self, key: str, result: PerceptionResult) -> None:
        if not key:
            return
        with self._lock:
            self._entries[key] = _CacheEntry(result, self._clock())
            while len(self._entries) > self.max_entries:
                oldest = min(self._entries, key=lambda k: self._entries[k].stored_at)
                del self._entries[oldest]

    def invalidate(self) -> None:
        """Drop everything (executor tap / scene-change boundary)."""
        with self._lock:
            self._entries.clear()

    def invalidate_prefix(self, prefix: str) -> int:
        """Drop entries whose key starts with ``prefix`` (per-instance)."""
        with self._lock:
            doomed = [key for key in self._entries if key.startswith(prefix)]
            for key in doomed:
                del self._entries[key]
            return len(doomed)

    @property
    def stats(self) -> dict[str, int]:
        return {"hits": self.hits, "misses": self.misses,
                "entries": len(self._entries)}


# Injectable provider signatures (tests and golden harness use fakes):
#   ocr_fn(image) -> (regions, text, status) | regions
#   scene_fn(image, regions, text) -> {"scene":..., "confidence":...}
#   detect_fn(image) -> iterable of region dicts (template/YOLO/detectors)
OcrFn = Callable[[Any], Any]
SceneFn = Callable[[Any, Sequence[Mapping[str, Any]], str], Mapping[str, Any]]
DetectFn = Callable[[Any], Iterable[Mapping[str, Any]]]
EventSink = Callable[[Mapping[str, Any]], None]


class Perception:
    """Single entry point delegating to the existing vision stacks."""

    def __init__(
        self,
        *,
        ocr_fn: OcrFn | None = None,
        scene_fn: SceneFn | None = None,
        detect_fn: DetectFn | None = None,
        cache: PerceptionCache | None = None,
        event_sink: EventSink | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ocr_fn = ocr_fn
        self._scene_fn = scene_fn
        self._detect_fn = detect_fn
        self.cache = cache if cache is not None else PerceptionCache(clock=clock)
        self._event_sink = event_sink
        self._clock = clock
        self.ocr_calls = 0

    # -- provider defaults (lazy imports keep this module light) ----------
    def _ocr(self, image: Any) -> tuple[list[dict[str, Any]], str, str]:
        self.ocr_calls += 1
        if self._ocr_fn is not None:
            raw = self._ocr_fn(image)
        else:
            from .ui_brain import _ocr_scan

            raw = _ocr_scan(image)
        if isinstance(raw, tuple):
            regions, text, status = (list(raw) + ["", ""])[:3]
            return list(regions or []), str(text or ""), str(status or "")
        regions = list(raw or [])
        text = " ".join(
            str(item.get("label") or item.get("text") or "")
            for item in regions
            if isinstance(item, Mapping)
        )
        return regions, text, "ok"

    def _scene(
        self, image: Any, regions: Sequence[Mapping[str, Any]], text: str
    ) -> Mapping[str, Any]:
        if self._scene_fn is not None:
            return self._scene_fn(image, regions, text)
        from .vision_intelligence_v4 import classify_semantic_scene

        return classify_semantic_scene(image, list(regions), text)

    def _detect(self, image: Any) -> list[dict[str, Any]]:
        if self._detect_fn is None:
            return []
        try:
            return [dict(item) for item in self._detect_fn(image) or []]
        except Exception:
            return []  # detectors are advisory; OCR/scene still decide

    def _emit_low_confidence(self, result: PerceptionResult) -> None:
        if self._event_sink is None or result.decision is Decision.ACT:
            return
        try:
            self._event_sink(
                {
                    "event_type": "perception_low_confidence",
                    "scene": result.scene,
                    "confidence": result.confidence,
                    "decision": result.decision.value,
                    "fingerprint": result.fingerprint,
                    "evidence": list(result.evidence)[:6],
                }
            )
        except Exception:
            pass  # telemetry must never break perception

    # -- main entry points -------------------------------------------------
    def perceive(
        self,
        image: Any = None,
        *,
        inspection: Mapping[str, Any] | None = None,
        regions: Sequence[Mapping[str, Any]] | None = None,
        text: str = "",
        roi: tuple[float, float, float, float] | None = None,
        force: bool = False,
    ) -> PerceptionResult:
        """Perceive a frame, an existing inspection, or raw regions.

        ``roi`` is a normalized (left, top, right, bottom) crop: OCR runs
        only on that region and coordinates are offset back to full-frame
        space -- the speed path for polling a known screen area.
        """
        started = self._clock()
        if inspection is not None:
            return self._from_inspection(inspection, started)
        if image is None:
            normalized = tuple(
                Region.from_dict(item) for item in (regions or [])
                if isinstance(item, Mapping)
            )
            result = PerceptionResult(
                scene="unknown",
                confidence=0.0,
                regions=normalized,
                text=text,
                evidence=("regions supplied without frame/scene",),
                latency_ms=(self._clock() - started) * 1000.0,
            )
            self._emit_low_confidence(result)
            return result

        fingerprint = frame_fingerprint(image)
        cache_key = fingerprint
        crop = image
        offset_x = offset_y = 0.0
        if roi is not None:
            width = float(getattr(image, "width", 0) or 0)
            height = float(getattr(image, "height", 0) or 0)
            left = max(0.0, min(1.0, roi[0])) * width
            top = max(0.0, min(1.0, roi[1])) * height
            right = max(left, min(1.0, roi[2]) * width)
            bottom = max(top, min(1.0, roi[3]) * height)
            crop = image.crop((int(left), int(top), int(right), int(bottom)))
            offset_x, offset_y = left, top
            cache_key = f"{fingerprint}|roi:{roi[0]:.3f},{roi[1]:.3f},{roi[2]:.3f},{roi[3]:.3f}"
        if not force:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        raw_regions, ocr_text, ocr_status = self._ocr(crop)
        detected = self._detect(crop) if roi is None else []
        merged: list[Region] = []
        for item in raw_regions:
            if isinstance(item, Mapping):
                region = Region.from_dict(item, source="ocr")
                merged.append(
                    replace(region, left=region.left + offset_x,
                            top=region.top + offset_y)
                )
        for item in detected:
            merged.append(Region.from_dict(item, source=str(item.get("source") or "detector")))
        full_text = text or ocr_text
        scene_payload = self._scene(image, [r.to_dict() for r in merged], full_text)
        evidence = tuple(
            str(item)
            for candidate in (scene_payload.get("candidates") or [])[:3]
            if isinstance(candidate, Mapping)
            for item in (candidate.get("evidence") or [])[:3]
        )
        result = PerceptionResult(
            scene=str(scene_payload.get("scene") or "unknown"),
            confidence=calibrate_confidence(scene_payload.get("confidence")),
            regions=tuple(merged),
            text=full_text,
            evidence=evidence,
            latency_ms=(self._clock() - started) * 1000.0,
            fingerprint=fingerprint,
            sources={
                "ocr_status": ocr_status,
                "ocr_regions": len(raw_regions),
                "detector_regions": len(detected),
                "roi": roi,
            },
        )
        self.cache.put(cache_key, result)
        self._emit_low_confidence(result)
        return result

    def _from_inspection(
        self, inspection: Mapping[str, Any], started: float,
        *, fingerprint: str = "", emit: bool = True,
    ) -> PerceptionResult:
        v4 = inspection.get("vision_intelligence_v4") or {}
        legacy = inspection.get("vision_intelligence") or {}
        scene = scene_of_inspection(inspection) or "unknown"
        raw_confidence: Any = None
        if isinstance(v4, Mapping) and v4.get("confidence") is not None:
            raw_confidence = v4.get("confidence")
        elif isinstance(legacy, Mapping) and legacy.get("screen_confidence") is not None:
            raw_confidence = legacy.get("screen_confidence")
        if raw_confidence is None:
            # Fast-capture inspections carry screen_confidence at top level
            # (e.g. fast Nest HUD 0.95) with no v4 payload yet.
            raw_confidence = inspection.get(
                "screen_confidence", inspection.get("confidence")
            )
        result = PerceptionResult(
            scene=scene,
            confidence=calibrate_confidence(raw_confidence),
            regions=tuple(
                Region.from_dict(item)
                for item in (inspection.get("regions") or [])
                if isinstance(item, Mapping)
            ),
            text=str(inspection.get("text") or ""),
            evidence=(f"normalized from legacy inspection scene={scene}",),
            latency_ms=(self._clock() - started) * 1000.0,
            fingerprint=fingerprint or str(inspection.get("fingerprint") or ""),
            sources={"inspection": True},
        )
        if emit:
            self._emit_low_confidence(result)
        return result

    def annotate_inspection(
        self,
        inspection: dict[str, Any],
        *,
        detector_regions: Sequence[Mapping[str, Any]] = (),
    ) -> PerceptionResult:
        """Runtime wiring: normalize a live inspection in place.

        Merges already-gated detector regions (e.g. YOLO close X),
        stamps calibrated confidence on every region, records a
        ``perception`` summary on the inspection, and emits the
        low-confidence telemetry event at most once per unchanged
        frame (facade cache).  Never taps and never removes legacy
        fields, so existing consumers keep their exact inputs plus
        calibrated annotations.
        """
        regions = inspection.get("regions")
        if not isinstance(regions, list):
            regions = list(regions or [])
            inspection["regions"] = regions
        existing = {
            (normal_label(item.get("label")), item.get("left"), item.get("top"),
             item.get("width"), item.get("height"))
            for item in regions if isinstance(item, dict)
        }
        for item in detector_regions:
            if not isinstance(item, Mapping):
                continue
            key = (normal_label(item.get("label")), item.get("left"),
                   item.get("top"), item.get("width"), item.get("height"))
            if key not in existing:
                regions.append(dict(item))
                existing.add(key)
        for item in regions:
            if isinstance(item, dict):
                item["calibrated_confidence"] = normalize_confidence(
                    item.get("confidence")
                )
        # P4: OCR/template/icon agreement, honest caps, badges not targets.
        fused_regions = annotate_fusion(
            [item for item in regions if isinstance(item, dict)]
        )
        image = inspection.get("image")
        fingerprint = frame_fingerprint(image) if image is not None else ""
        fingerprint = fingerprint or str(inspection.get("fingerprint") or "")
        scene = scene_of_inspection(inspection) or "unknown"
        label_key = hashlib.blake2b(
            " ".join(sorted(
                normal_label(item.get("label"))
                for item in regions if isinstance(item, dict)
            )).encode("utf-8"),
            digest_size=8,
        ).hexdigest()
        v4 = inspection.get("vision_intelligence_v4") or {}
        raw_conf = v4.get("confidence") if isinstance(v4, Mapping) else None
        if raw_conf is None:
            raw_conf = inspection.get("screen_confidence")
        cache_key = (
            f"inspection|{fingerprint}|{scene}|{label_key}|{raw_conf}"
            if fingerprint else ""
        )
        cached = self.cache.get(cache_key) if cache_key else None
        if cached is not None:
            result = cached
        else:
            result = self._from_inspection(
                inspection, self._clock(), fingerprint=fingerprint
            )
            if cache_key:
                self.cache.put(cache_key, result)
        prior = inspection.get("perception")
        summary = dict(prior) if isinstance(prior, Mapping) else {}
        summary.update({
            "scene": result.scene,
            "confidence": result.confidence,
            "decision": result.decision.value,
            "fingerprint": fingerprint,
            "legacy_fingerprint": str(inspection.get("fingerprint") or ""),
            "cache_hit": bool(result.cache_hit or summary.get("cache_hit")),
            "cache_stats": self.cache.stats,
            "detector_regions": len(detector_regions),
            "fused_regions": fused_regions,
        })
        inspection["perception"] = summary
        return result

    def invalidate(self) -> None:
        """Executor boundary hook: call after taps / scene changes."""
        self.cache.invalidate()


# Process-wide default facade for opt-in adopters.
perception = Perception()
