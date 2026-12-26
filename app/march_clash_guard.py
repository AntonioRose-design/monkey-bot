"""Fail-closed march-clash guard for Gather tile dispatch (Beard).

Bug (2026-12-25): the bot dispatched a gathering march to a tile another
player was already marching to, clashing with them.  The old guard only
looked once per routine step, only for a colored occupied nameplate, and
never re-checked immediately before the final Gather/March tap -- so an
inbound march that started after the step check was invisible.

This module is the pre-dispatch recheck.  Immediately before the final
dispatch tap the caller captures two frames ~600-1000 ms apart and this
guard decides, fail-closed:

* an occupied player/alliance nameplate near the target tile, or
* OCR text saying the tile is contested / occupied / another player is
  marching or gathering there, or
* a moving march line / ant column converging on the tile (frame diff
  inside the tile ROI, shaped like a line reaching from the ROI edge
  toward the tile centre -- local tile animation does not qualify), or
* anything unknown/ambiguous (no explicit empty/unoccupied proof in
  either frame, unreadable frames, heavy unexplained motion)

...means the march is simply not sent to that tile.  This is a
pre-send check only: nothing has marched yet, so there is nothing to
undo.  The caller picks another tile via world-map search (up to two
new tiles, each checked the same way before any march) and only sends
to a tile proven clear; if no candidate is clear the run ends as a
verified skip with failure code ``gather_tile_not_clear_skip`` and
zero dispatch taps.

Pure functions only: no ADB, no database, no diamond/Train Now surface.
Images are duck-typed PIL images (``size``/``convert``/``getdata``).
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

FAILURE_CODE = "gather_tile_not_clear_skip"

# Two-frame capture spacing the caller must use (milliseconds).
FRAME_GAP_MS_MIN = 600
FRAME_GAP_MS_MAX = 1000
# Retarget budget: initial tile + up to this many fresh tiles.
MAX_RETARGETS = 2

# Frame-diff tuning.  A pixel counts as changed when any channel moves
# by more than this (compression/OCR shimmer stays well under it).
_PIXEL_DELTA = 28
# Below this changed-pixel ratio inside the ROI, motion is treated as
# tile/UI animation noise -- unless it is line-shaped (see below).
_NOISE_RATIO = 0.008
# At/above this ratio with no march-line shape the scene is moving too
# much to prove the tile is uncontested: ambiguous, skip.
_AMBIGUOUS_RATIO = 0.02
# A march line must cover at least this much of the ROI to count; a
# handful of changed pixels is never a column of ants.
_LINE_MIN_RATIO = 0.0015
_LINE_MIN_ELONGATION = 2.0

_NOT_CLEAR_OCR = (
    ("ocr_contested", re.compile(r"\bcontested\b", re.I)),
    # "occupied" but never "unoccupied" (negative lookbehind, same rule
    # as runtime_worker.tile_is_verified_empty).
    ("ocr_occupied", re.compile(r"(?<!un)\boccupied\b", re.I)),
    ("ocr_other_player_marching", re.compile(
        r"\b(?:another|other)\s+player\b[^.\n]{0,40}\b(?:march|gather|occup|arriv|approach)",
        re.I)),
    ("ocr_marching_to_tile", re.compile(
        r"\bmarching\s+(?:to|toward|towards)\b[^.\n]{0,30}\b(?:tile|this|here)\b", re.I)),
    ("ocr_already_gathering", re.compile(
        r"\b(?:already|currently)\s+(?:being\s+)?(?:gathered|gathering|occupied)\b", re.I)),
    ("ocr_tile_taken", re.compile(
        r"\btile\s+(?:is\s+)?(?:taken|claimed|in\s+use)\b", re.I)),
)

_EMPTY_PROOF = re.compile(r"\bunoccupied\b|\bempty\b", re.I)


@dataclass(frozen=True)
class GuardVerdict:
    """One pre-dispatch decision.  ``clear`` is the only dispatchable state."""

    clear: bool
    kind: str  # clear | occupied_nameplate | ocr_* | inbound_march | ambiguous
    detail: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def failure_code(self) -> str | None:
        return None if self.clear else FAILURE_CODE


class GatherTileNotClearSkip(RuntimeError):
    """Raised when no candidate tile could be proven uncontested.

    The message carries the stable ``gather_tile_not_clear_skip`` code so
    telemetry maps it without guessing, and deliberately avoids the
    safety-block vocabulary: a contested tile is transient (another
    tile, or the same tile later), never a 24-hour suppression.
    """

    failure_code = FAILURE_CODE

    def __init__(self, verdicts: Sequence[GuardVerdict]):
        self.verdicts = tuple(verdicts)
        kinds = ", ".join(v.kind for v in self.verdicts) or "unknown"
        super().__init__(
            f"[{FAILURE_CODE}] gather tile contested on every candidate "
            f"({kinds}); no gathering march was dispatched."
        )


def not_clear_ocr_kind(screen_text: str) -> str | None:
    """Return the contested-OCR kind in ``screen_text``, or None."""
    text = str(screen_text or "")
    for kind, pattern in _NOT_CLEAR_OCR:
        if pattern.search(text):
            return kind
    return None


def has_empty_proof(screen_text: str) -> bool:
    """Explicit Empty/Unoccupied marker, with no contested wording."""
    text = str(screen_text or "")
    return bool(_EMPTY_PROOF.search(text)) and not_clear_ocr_kind(text) is None


def frame_fingerprint(image: Any) -> str:
    """Stable short fingerprint of a frame for evidence logging."""
    try:
        rgb = image.convert("RGB")
        digest = hashlib.sha256()
        digest.update(f"{rgb.size[0]}x{rgb.size[1]}:".encode())
        digest.update(rgb.tobytes())
        return digest.hexdigest()[:16]
    except Exception:
        return "unreadable"


def tile_roi(
    image_size: Sequence[int],
    target_box: Mapping[str, Any] | None = None,
) -> tuple[int, int, int, int]:
    """ROI (left, top, right, bottom) watched for an inbound march.

    With a target box, watch a generous neighbourhood around the tile.
    Without one (world-map search centres the tile), watch the central
    map area, excluding the top HUD band and the bottom action bar so
    UI animation never counts as motion.
    """
    width, height = int(image_size[0]), int(image_size[1])
    if target_box:
        left = int(target_box.get("left", 0))
        top = int(target_box.get("top", 0))
        box_w = max(1, int(target_box.get("width", 1)))
        box_h = max(1, int(target_box.get("height", 1)))
        pad_x, pad_y = box_w * 2, box_h * 2
        return (
            max(0, left - pad_x),
            max(0, top - pad_y),
            min(width, left + box_w + pad_x),
            min(height, top + box_h + pad_y),
        )
    return (
        int(width * 0.18),
        int(height * 0.22),
        int(width * 0.82),
        int(height * 0.78),
    )


def _roi_pixels(image: Any, roi: tuple[int, int, int, int]):
    """Downsampled RGB pixel list for the ROI, or None if unreadable."""
    try:
        rgb = image.convert("RGB")
        crop = rgb.crop(roi)
        # Cap the diff at ~480px wide: plenty to see a march line, and
        # cheap enough to run immediately before a tap.
        if crop.size[0] > 480:
            scale = 480.0 / crop.size[0]
            crop = crop.resize(
                (480, max(1, int(crop.size[1] * scale))))
        return crop.size, list(crop.getdata())
    except Exception:
        return None


def motion_metrics(
    frame_a: Any,
    frame_b: Any,
    target_box: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Frame-diff shape metrics inside the tile ROI; None if unreadable."""
    try:
        if tuple(frame_a.size) != tuple(frame_b.size):
            return None
        roi = tile_roi(frame_a.size, target_box)
    except Exception:
        return None
    first = _roi_pixels(frame_a, roi)
    second = _roi_pixels(frame_b, roi)
    if first is None or second is None or first[0] != second[0]:
        return None
    (width, height), pixels_a = first
    _, pixels_b = second
    if width < 8 or height < 8:
        return None
    changed: list[tuple[int, int]] = []
    for index, (before, after) in enumerate(zip(pixels_a, pixels_b)):
        if max(abs(before[0] - after[0]), abs(before[1] - after[1]),
               abs(before[2] - after[2])) > _PIXEL_DELTA:
            changed.append((index % width, index // width))
    total = width * height
    ratio = len(changed) / total if total else 0.0
    metrics: dict[str, Any] = {
        "roi": roi,
        "changed_ratio": round(ratio, 5),
        "changed_pixels": len(changed),
        "line_shaped": False,
    }
    if not changed:
        return metrics
    xs = [point[0] for point in changed]
    ys = [point[1] for point in changed]
    box_w = max(xs) - min(xs) + 1
    box_h = max(ys) - min(ys) + 1
    elongation = max(box_w, box_h) / max(1, min(box_w, box_h))
    edge_margin_x = max(2, int(width * 0.06))
    edge_margin_y = max(2, int(height * 0.06))
    touches_edge = (
        min(xs) <= edge_margin_x or max(xs) >= width - 1 - edge_margin_x
        or min(ys) <= edge_margin_y or max(ys) >= height - 1 - edge_margin_y
    )
    centre_x, centre_y = width / 2.0, height / 2.0
    nearest_centre = min(
        math.hypot(x - centre_x, y - centre_y) for x, y in changed)
    reaches_centre = nearest_centre <= 0.18 * math.hypot(width, height)
    metrics.update({
        "bbox": (min(xs), min(ys), max(xs), max(ys)),
        "elongation": round(elongation, 2),
        "touches_edge": touches_edge,
        "reaches_centre": reaches_centre,
        # A march column enters from the map edge and converges on the
        # tile: elongated, edge-touching, centre-reaching.  Tile
        # animation (water, fire, sparkle) is local and fails this.
        "line_shaped": bool(
            ratio >= _LINE_MIN_RATIO
            and elongation >= _LINE_MIN_ELONGATION
            and touches_edge
            and reaches_centre
        ),
    })
    return metrics


def _nameplate_near_target(
    detections: Iterable[Mapping[str, Any]],
    image_size: Sequence[int],
    target_box: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """First occupied-nameplate detection overlapping the tile ROI."""
    left, top, right, bottom = tile_roi(image_size, target_box)
    for item in detections or ():
        try:
            item_left = int(item.get("left", 0))
            item_top = int(item.get("top", 0))
            item_right = item_left + int(item.get("width", 0))
            item_bottom = item_top + int(item.get("height", 0))
        except (TypeError, ValueError):
            # An unreadable detection near a dispatch is ambiguous, and
            # ambiguous fails closed.
            return item
        if item_left < right and item_right > left \
                and item_top < bottom and item_bottom > top:
            return item
    return None


def evaluate_tile_clear(
    frame_a: Any,
    frame_b: Any,
    *,
    text_a: str = "",
    text_b: str = "",
    occupied_a: Iterable[Mapping[str, Any]] = (),
    occupied_b: Iterable[Mapping[str, Any]] = (),
    target_box: Mapping[str, Any] | None = None,
    resource: str = "",
    level: int | None = None,
    require_empty_proof: bool = True,
) -> GuardVerdict:
    """Decide whether the tile may be dispatched to.  Fail-closed.

    ``frame_a``/``frame_b`` are the two pre-dispatch captures;
    ``occupied_*`` are ``vision_detectors.detect_occupied_tiles``
    results for each frame.  Only an explicit ``clear`` verdict may be
    followed by a dispatch tap.
    """
    evidence: dict[str, Any] = {
        "resource": str(resource or ""),
        "level": level,
        "frame_a_fingerprint": frame_fingerprint(frame_a),
        "frame_b_fingerprint": frame_fingerprint(frame_b),
    }

    def blocked(kind: str, detail: str) -> GuardVerdict:
        return GuardVerdict(False, kind, detail, dict(evidence))

    if frame_a is None or frame_b is None:
        return blocked("ambiguous", "pre-dispatch frame missing; skipping this tile")
    try:
        image_size = tuple(frame_b.size)
    except Exception:
        return blocked("ambiguous", "pre-dispatch frame unreadable; skipping this tile")

    for label, detections in (("a", occupied_a), ("b", occupied_b)):
        near = _nameplate_near_target(detections, image_size, target_box)
        if near is not None:
            evidence["nameplate_frame"] = label
            evidence["nameplate"] = {
                key: near.get(key)
                for key in ("left", "top", "width", "height",
                            "owner_color", "label")
                if isinstance(near, Mapping)
            }
            return blocked(
                "occupied_nameplate",
                "occupied player/alliance nameplate near the target tile")

    for label, text in (("a", text_a), ("b", text_b)):
        kind = not_clear_ocr_kind(text)
        if kind is not None:
            evidence["ocr_frame"] = label
            return blocked(kind, f"OCR reports the tile is contested ({kind})")

    metrics = motion_metrics(frame_a, frame_b, target_box)
    if metrics is None:
        return blocked("ambiguous", "frame diff unreadable; skipping this tile")
    evidence["motion"] = {
        key: metrics[key]
        for key in ("changed_ratio", "changed_pixels", "line_shaped",
                    "elongation", "touches_edge", "reaches_centre")
        if key in metrics
    }
    if metrics["line_shaped"]:
        return blocked(
            "inbound_march",
            "moving march line converging on the tile between frames")
    if metrics["changed_ratio"] >= _AMBIGUOUS_RATIO:
        return blocked(
            "ambiguous",
            "heavy unexplained motion near the tile; cannot prove it "
            "is uncontested")
    if require_empty_proof and metrics["changed_ratio"] >= _NOISE_RATIO \
            and not (has_empty_proof(text_a) and has_empty_proof(text_b)):
        return blocked(
            "ambiguous",
            "motion near the tile without empty-tile proof in both frames")

    # Gather tiles must prove Empty/Unoccupied.  Hunt/rally targets are
    # not tiles, so their callers pass require_empty_proof=False and
    # rely on the nameplate / contested-OCR / inbound-march checks.
    if require_empty_proof and not (
            has_empty_proof(text_a) or has_empty_proof(text_b)):
        return blocked(
            "ambiguous",
            "no explicit empty/unoccupied proof in either pre-dispatch frame")

    return GuardVerdict(
        True, "clear",
        "tile proven empty with no nameplate, contested OCR, or inbound "
        "march between the two pre-dispatch frames",
        evidence,
    )


def run_guarded_dispatch(
    *,
    capture_pair: Callable[[int], tuple[GuardVerdict, Any]],
    dispatch: Callable[[int, Any], Any],
    retarget: Callable[[int, GuardVerdict], bool] | None = None,
    close_tile_view: Callable[[int, GuardVerdict], None] | None = None,
    log_evidence: Callable[[int, GuardVerdict], None] | None = None,
    max_retargets: int = MAX_RETARGETS,
) -> dict[str, Any]:
    """Guard -> dispatch, retargeting contested tiles.  Never clashes.

    ``capture_pair(attempt)`` returns ``(verdict, context)`` for the
    current candidate tile (the caller captures the two frames and
    evaluates them).  ``dispatch(attempt, context)`` performs the final
    tap and is only ever called on a ``clear`` verdict.  On a blocked
    verdict the caller simply does not send, then ``retarget`` searches
    for a fresh tile (returning False when none is available); each
    new tile is fully re-guarded.  Exhaustion returns a verified
    blocked no-op result with zero dispatch taps -- it never raises
    into a retry that might re-approach the same contested tile, and
    it never dispatches.
    """
    verdicts: list[GuardVerdict] = []
    attempts = 1 + max(0, int(max_retargets))
    for attempt in range(attempts):
        verdict, context = capture_pair(attempt)
        verdicts.append(verdict)
        if log_evidence is not None:
            log_evidence(attempt, verdict)
        if verdict.clear:
            result = dispatch(attempt, context)
            return {
                "dispatched": True,
                "dispatch_taps": 1,
                "attempts": attempt + 1,
                "retargets": attempt,
                "verdicts": [v.kind for v in verdicts],
                "result": result,
            }
        if close_tile_view is not None:
            close_tile_view(attempt, verdict)
        if attempt >= attempts - 1 or retarget is None:
            break
        if not retarget(attempt, verdict):
            break
    return {
        "dispatched": False,
        "dispatch_taps": 0,
        "blocked": True,
        "verified_noop": True,
        "failure_code": FAILURE_CODE,
        "attempts": len(verdicts),
        "retargets": max(0, len(verdicts) - 1),
        "verdicts": [v.kind for v in verdicts],
        "evidence": [dict(v.evidence) for v in verdicts],
    }
