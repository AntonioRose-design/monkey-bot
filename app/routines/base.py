"""Reusable, fail-closed state-machine primitives for Ant Legion routines.

All device operations are injected callbacks. Importing this module never starts
ADB, OCR, a worker, or a background thread.
"""
from __future__ import annotations

import json
import logging
import re
import traceback
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from PIL import Image

from ..template_matcher import (
    button_is_gold_active, match_template_multiscale, region_has_red_badge,
    reinforce_learned_anchor, select_anchor_tier, save_template_crop,
)

PAID_PASS_BLOCKLIST = (
    "growth weekly pass", "golden monthly pass", "silver weekly pass",
    "cell weekly pass", "queen fund", "supply monthly card",
    "permanent worker queue", "first top-up", "1st top-up", "top-up",
    "adv. supply", "monthly card", "weekly pass",
)
_PRICE_RE = re.compile(r"(?:\$\s*\d|\d[\d,.]*\s*\$|\b(?:usd|eur|gbp)\s*\d)", re.I)


class UnsafeTapError(RuntimeError):
    """Raised when a target could spend premium currency or enter a paid surface."""


class BaseRoutineStateMachine:
    """Deterministic routine base with injected I/O and conservative tap policy.

    Required callbacks: capture() -> PIL.Image, tap(x_px,y_px,label),
    swipe(x1,y1,x2,y2,duration_ms), and inspect() -> OCR region list.
    Optional callbacks are intentionally small so existing runtime workers can
    adapt without coupling this base class to a particular emulator transport.
    """
    def __init__(self, routine_key: str, *, capture: Callable[[], Image.Image],
                 tap: Callable[[int,int,str], Any], swipe: Callable[..., Any],
                 inspect: Callable[[], list[dict]] | None = None,
                 press_back: Callable[[float,float], Any] | None = None,
                 logs: Iterable[str] = (), failure_dir: str | Path = "logs/failures",
                 scene_key: str = "unknown", freeze_reset: Callable[[], Any] | None = None,
                 ocr: Callable[[Image.Image], list[dict]] | None = None,
                 template_names: Iterable[str] = (),
                 paid_tap_allowlist: Iterable[str] = ()):
        self.routine_key = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(routine_key)).strip("_") or "routine"
        self.capture, self.tap_callback, self.swipe_callback = capture, tap, swipe
        self.inspect_callback, self.press_back_callback = inspect, press_back
        self.failure_dir = Path(failure_dir)
        self.scene_key = str(scene_key)
        self.freeze_reset = freeze_reset
        self.ocr_callback = ocr
        self.template_names = tuple(template_names)
        self.paid_tap_allowlist = {str(x).casefold().strip() for x in paid_tap_allowlist}
        self.last_frame: Image.Image | None = None
        self.logs = deque((str(x) for x in logs), maxlen=15)
        self.state = "ready"
        self.step = 0

    def log(self, message: str) -> None:
        self.logs.append(str(message))

    def _frame(self) -> Image.Image:
        frame = self.capture()
        if not isinstance(frame, Image.Image):
            raise TypeError("capture() must return a PIL.Image.Image")
        self.last_frame = frame
        return frame

    def resolve_anchor(self, target: str, *, regions: list[dict] | None = None,
                       template_names: Iterable[str] | None = None,
                       search_region_norm=(0,0,1,1), threshold=0.78) -> dict | None:
        """Resolve template first, then OCR+learned reinforcement, then HSV cues."""
        frame = self._frame()
        names = tuple(template_names or self.template_names)
        for name in names:
            hit = match_template_multiscale(frame, name, search_region_norm=search_region_norm, threshold=threshold)
            if hit:
                candidate = hit.to_target_dict(target)
                candidate["anchor_tier"] = 1
                return candidate
        live = regions if regions is not None else (self.inspect_callback() if self.inspect_callback else [])
        if not live and self.ocr_callback:
            live = self.ocr_callback(frame) or []
        candidate = select_anchor_tier(frame, self.scene_key, target, live or [])
        if candidate:
            return candidate
        # HSV fallback is deliberately a detector-only result; no coordinate is
        # synthesized unless a concrete red badge or gold button is observed.
        for region in live or []:
            try:
                left, top = int(region.get("left",0)), int(region.get("top",0))
                width, height = int(region.get("width",0)), int(region.get("height",0))
                if width <= 0 or height <= 0:
                    continue
                if region_has_red_badge(frame, (left/frame.width, top/frame.height,
                                                 (left+width)/frame.width, (top+height)/frame.height)):
                    return {**region, "anchor_tier": 3, "detector": "red_badge"}
                if button_is_gold_active(frame, (left,top,left+width,top+height)):
                    return {**region, "anchor_tier": 3, "detector": "gold_button"}
            except (TypeError, ValueError, ZeroDivisionError):
                continue
        return None

    def _guard_target(self, label: str, *, ocr_text: str = "", paid_whitelisted=False) -> None:
        normalized = str(label or "").casefold().strip()
        combined = f"{normalized} {ocr_text}".casefold()
        if paid_whitelisted or normalized in self.paid_tap_allowlist:
            return
        if _PRICE_RE.search(combined):
            raise UnsafeTapError("Tap blocked: visible currency price detected.")
        if any(term in combined for term in PAID_PASS_BLOCKLIST):
            raise UnsafeTapError("Tap blocked: paid-pass or monetization surface detected.")

    def tap_normalized(self, x_norm: float, y_norm: float, label: str, *,
                       ocr_text: str = "", paid_whitelisted=False) -> Any:
        self._guard_target(label, ocr_text=ocr_text, paid_whitelisted=paid_whitelisted)
        frame = self._frame()
        x, y = float(x_norm), float(y_norm)
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("Normalized tap coordinates must be within 0..1.")
        result = self.tap_callback(round(x*(frame.width-1)), round(y*(frame.height-1)), str(label))
        self.log(f"tap: {label}")
        return result

    def tap_ocr_target(self, terms: Iterable[str], *, blocklist: Iterable[str] = (),
                       y_range=(0.0,1.0), x_range=(0.0,1.0), minimum_confidence=65.0) -> Any:
        regions = self.inspect_callback() if self.inspect_callback else []
        wanted = tuple(str(x).casefold() for x in terms)
        blocked = tuple(str(x).casefold() for x in blocklist) + PAID_PASS_BLOCKLIST
        candidates = []
        for region in regions or []:
            label = str(region.get("label") or region.get("text") or "").casefold()
            try:
                x = float(region.get("x_norm", (float(region.get("left",0))+float(region.get("width",0))/2)/self.last_frame.width if self.last_frame else region.get("x",0)))
                y = float(region.get("y_norm", (float(region.get("top",0))+float(region.get("height",0))/2)/self.last_frame.height if self.last_frame else region.get("y",0)))
                confidence = float(region.get("confidence") or 0)
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            if not any(term in label for term in wanted) or any(term in label for term in blocked):
                continue
            if not (y_range[0] <= y <= y_range[1] and x_range[0] <= x <= x_range[1]) or confidence < minimum_confidence:
                continue
            candidates.append((confidence, x, y, label))
        if not candidates:
            return None
        _, x, y, label = max(candidates)
        return self.tap_normalized(x, y, label, ocr_text=label)

    def swipe_normalized(self, x1: float, y1: float, x2: float, y2: float,
                         duration_ms=350, label="swipe") -> Any:
        values = (x1,y1,x2,y2)
        if any(not 0 <= float(v) <= 1 for v in values):
            raise ValueError("Normalized swipe coordinates must be within 0..1.")
        frame = self._frame()
        points = tuple(round(float(v)*((frame.width if i%2==0 else frame.height)-1)) for i,v in enumerate(values))
        result = self.swipe_callback(*points, duration_ms=int(duration_ms))
        self.log(f"swipe: {label}")
        return result

    def press_in_game_back_to(self, predicate: Callable[[], bool], max_presses=3) -> bool:
        """Use the game's own top-left arrow, never Android KEYCODE_BACK."""
        if not self.press_back_callback:
            raise RuntimeError("No in-game back-arrow callback is configured.")
        for _ in range(max(0,min(3,int(max_presses)))):
            if predicate():
                return True
            self.press_back_callback(0.075, 0.042)
            self._suppress_static_menu_freeze()
            self.log("pressed in-game back arrow")
        return bool(predicate())

    def dismiss_reward_popup(self) -> bool:
        regions = self.inspect_callback() if self.inspect_callback else []
        close_terms = ("close", "close x", "tap to continue", "ok")
        for region in regions or []:
            label = str(region.get("label") or region.get("text") or "").casefold()
            if any(term in label for term in close_terms) and not any(x in label for x in ("buy","purchase","confirm")):
                try:
                    x = float(region.get("x_norm", (float(region.get("left",0))+float(region.get("width",0))/2)/self.last_frame.width))
                    y = float(region.get("y_norm", (float(region.get("top",0))+float(region.get("height",0))/2)/self.last_frame.height))
                    self.tap_normalized(x,y,label)
                    return True
                except (TypeError, ValueError, ZeroDivisionError, AttributeError):
                    continue
        return False

    def _suppress_static_menu_freeze(self) -> None:
        if self.freeze_reset:
            self.freeze_reset()

    def confirmed_transition(self, before: Image.Image, target_name: str,
                             crop_norm=(0.0,0.0,1.0,1.0)) -> Path | None:
        """Call only after caller verifies the expected destination scene."""
        self._suppress_static_menu_freeze()
        try:
            path = save_template_crop(self._frame(), target_name, crop_norm)
            return path
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Could not auto-crop transition template")
            return None

    def save_failure_bundle(self, exc: BaseException) -> dict[str,str]:
        self.failure_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        stem = f"{self.routine_key}_{stamp}"
        png = self.failure_dir / f"{stem}.png"
        metadata = self.failure_dir / f"{stem}.json"
        frame = self.last_frame
        if frame is None:
            try:
                frame = self._frame()
            except Exception:
                frame = None
        if frame is not None:
            frame.save(png, format="PNG")
        payload = {
            "routine": self.routine_key, "timestamp": stamp,
            "error": repr(exc), "traceback": traceback.format_exc(),
            "last_logs": list(self.logs)[-15:],
            "screenshot": png.name if png.exists() else None,
        }
        metadata.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self.log(f"failure bundle saved: {metadata}")
        return {"json": str(metadata), "png": str(png) if png.exists() else ""}

    def run_guarded(self, operation: Callable[[], Any]) -> Any:
        try:
            self.state = "running"
            return operation()
        except Exception as exc:
            self.state = "failed"
            self.save_failure_bundle(exc)
            raise
        finally:
            if self.state == "running":
                self.state = "completed"
