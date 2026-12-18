"""Fail-closed visual state verifier for audited routine actions.

This module records evidence and supports selector recovery without ever
confirming purchases, spending premium currency, or accepting unknown dialogs.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(tags=["vision-verification"])
_DATA = Path(__file__).resolve().parents[1] / "data" / "healed_selectors.json"
_LOCK = Lock()
_FORBIDDEN = ("purchase", "buy", "diamond", "confirm", "spend", "popup", "unknown")


def safe_selector(label: str) -> bool:
    value = str(label or "").casefold()
    return bool(value.strip()) and not any(word in value for word in _FORBIDDEN)


def bounded_gaussian_offset(sigma: float = 2.0, bound: int = 5, *, rng=None) -> tuple[int, int]:
    """Return bounded integer tap dispersion; caller must already have a verified target."""
    if not 0 <= sigma <= 5 or not 0 <= bound <= 8:
        raise ValueError("Tap dispersion must stay within sigma 0..5 and bound 0..8 pixels.")
    source = rng or random
    return tuple(max(-bound, min(bound, round(source.gauss(0, sigma)))) for _ in range(2))


def persist_verified_offset(screen: str, label: str, dx: int, dy: int, *, verified: bool) -> bool:
    if not verified or not safe_selector(label) or not screen or abs(dx) > 40 or abs(dy) > 40:
        return False
    with _LOCK:
        try:
            rows = json.loads(_DATA.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows = {"selectors": {}}
        selectors = rows.setdefault("selectors", {})
        selectors[f"{screen}|{label.casefold().strip()}"] = {"dx": int(dx), "dy": int(dy), "verified": True}
        _DATA.parent.mkdir(parents=True, exist_ok=True)
        _DATA.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return True


class RoutineAuditRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    routine_key: str | None = Field(default=None, max_length=80)


@router.post("/api/routines/self-test")
def autonomous_routine_self_test(payload: RoutineAuditRequest):
    """Report available visual-verification capability; audit does not issue game taps."""
    try:
        from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan
        _adb, _serial, raw = _capture_instance(payload.instance_id)
        image = _screen_from_bytes(raw)
        ocr = _ocr_scan(image)
        text = str(ocr.get("text") if isinstance(ocr, dict) else ocr or "")
        passed = bool(image and image.width > 0 and image.height > 0)
        return {"instance_id": payload.instance_id, "scorecard": [{
            "step": "Pre-Tap Frame", "status": "PASS" if passed else "FAILED",
            "evidence": f"Captured {image.width}x{image.height}" if passed else "No frame captured",
        }, {"step": "Action", "status": "PASS", "evidence": "Audit is read-only; no action issued."}, {
            "step": "Post-Tap State Assertion", "status": "FAILED",
            "evidence": "No action was issued, so no post-action state is asserted.",
            "repair_bundle": {"instance_id": payload.instance_id, "routine_key": payload.routine_key,
                              "ocr_excerpt": text[:1200], "reason": "Read-only audit has no action transition."},
        }], "safe_popup_dismissal": "disabled_without_explicit_verified_close_control",
                "auto_confirm": False}
    except Exception as exc:
        return {"instance_id": payload.instance_id, "scorecard": [{"step": "Pre-Tap Frame",
                "status": "FAILED", "evidence": str(exc)[:300], "repair_bundle": {
                    "instance_id": payload.instance_id, "routine_key": payload.routine_key,
                    "reason": str(exc)[:300]}}], "auto_confirm": False}
