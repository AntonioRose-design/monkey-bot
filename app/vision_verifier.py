"""Fail-closed visual state verifier for audited routine actions.

This module records evidence and supports selector recovery without ever
confirming purchases, spending premium currency, or accepting unknown dialogs.
"""
from __future__ import annotations

import json
import random
import re
from difflib import SequenceMatcher
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(tags=["vision-verification"])
_DATA = Path(__file__).resolve().parents[1] / "data" / "healed_selectors.json"
_LOCK = Lock()
_FORBIDDEN = ("purchase", "buy", "diamond", "confirm", "spend", "popup", "unknown", "accept", "upgrade")
_SAFE_POPUPS = {"close", "close x", "x", "back", "tap to continue"}


def safe_selector(label: str) -> bool:
    value = str(label or "").casefold()
    return bool(value.strip()) and not any(word in value for word in _FORBIDDEN)


def bounded_gaussian_offset(sigma: float = 2.0, bound: int = 5, *, rng=None) -> tuple[int, int]:
    """Return bounded integer tap dispersion; caller must already have a verified target."""
    if not 0 <= sigma <= 5 or not 0 <= bound <= 8:
        raise ValueError("Tap dispersion must stay within sigma 0..5 and bound 0..8 pixels.")
    source = rng or random
    return tuple(max(-bound, min(bound, round(source.gauss(0, sigma)))) for _ in range(2))


def disperse_verified_point(x: int, y: int, bounds: tuple[int, int, int, int], *, rng=None) -> tuple[int, int]:
    """Apply at most three pixels of Gaussian dispersion inside verified hit bounds."""
    left, top, right, bottom = bounds
    if right <= left or bottom <= top:
        return int(x), int(y)
    dx, dy = bounded_gaussian_offset(1.5, 3, rng=rng)
    return (max(left, min(right, int(x) + dx)), max(top, min(bottom, int(y) + dy)))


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


def apply_verified_offset(screen: str, label: str, region: dict[str, Any]) -> dict[str, Any]:
    """Apply a persisted fleet-wide offset only to the exact verified selector."""
    if not safe_selector(label):
        return dict(region)
    try:
        payload = json.loads(_DATA.read_text(encoding="utf-8"))
        saved = payload.get("selectors", {}).get(f"{screen}|{label.casefold().strip()}")
        if not isinstance(saved, dict) or saved.get("verified") is not True:
            return dict(region)
        result = dict(region)
        result["left"] = float(result.get("left", result.get("x", 0))) + int(saved["dx"])
        result["top"] = float(result.get("top", result.get("y", 0))) + int(saved["dy"])
        result["healed_selector_applied"] = True
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return dict(region)


def sync_verified_selector(screen: str, label: str, dx: int, dy: int,
                           active_instance_ids: list[str], *, verified: bool) -> dict[str, Any]:
    """Persist one proven offset in the shared fleet selector map for active guests."""
    accepted = persist_verified_offset(screen, label, dx, dy, verified=verified)
    return {"synced": accepted, "selector": f"{screen}|{label.casefold().strip()}",
            "instances": list(dict.fromkeys(str(x) for x in active_instance_ids)) if accepted else []}


def fuzzy_ocr_selector(regions: list[dict[str, Any]], requested_label: str,
                       *, minimum_score: float = 0.82) -> dict[str, Any] | None:
    """Relocate a safe label by normalized fuzzy OCR, never matching dangerous labels."""
    if not safe_selector(requested_label):
        return None
    normalize = lambda text: re.sub(r"[^a-z0-9]+", "", str(text or "").casefold())
    target = normalize(requested_label)
    ranked = []
    for region in regions or []:
        label = str(region.get("label") or "")
        if not safe_selector(label):
            continue
        score = SequenceMatcher(None, target, normalize(label)).ratio()
        if score >= minimum_score:
            ranked.append((score, region))
    return {**dict(max(ranked, key=lambda item: item[0])[1]),
            "fuzzy_ocr_score": round(max(ranked, key=lambda item: item[0])[0], 4)} if ranked else None


def recover_selector(image, regions: list[dict[str, Any]], requested_label: str) -> dict[str, Any] | None:
    """Try explicit multi-scale templates first, then a conservative fuzzy OCR match."""
    if not safe_selector(requested_label):
        return None
    try:
        from .vision_intelligence_v4 import multi_scale_pyramid_match
        matches = []
        for region in regions or []:
            if str(region.get("label") or "").casefold() != requested_label.casefold():
                continue
            template = region.get("template_path") or region.get("template_image")
            if template is None:
                continue
            found = multi_scale_pyramid_match(image, region, template)
            if float(found.get("score") or 0) >= 0.84:
                matches.append(({**dict(region), "template_score": found["score"],
                                 "template_scale": found.get("scale")}, float(found["score"])))
        if matches:
            return max(matches, key=lambda item: item[1])[0]
    except (ImportError, OSError, TypeError, ValueError):
        pass
    return fuzzy_ocr_selector(regions, requested_label)


def safe_popup_dismissal_candidate(regions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return only exact, high-confidence harmless dismissal controls."""
    candidates = [r for r in (regions or [])
                  if str(r.get("label") or "").strip().casefold() in _SAFE_POPUPS
                  and float(r.get("confidence") or 0) >= 80
                  and not any(word in str(r.get("context") or "").casefold() for word in _FORBIDDEN)]
    return max(candidates, key=lambda r: float(r.get("confidence") or 0), default=None)


def verify_action_transition(before: dict[str, Any], after: dict[str, Any],
                             expected_scene: str | None = None) -> dict[str, Any]:
    """Assert a real visual state change, and exact expected scene when supplied."""
    before_scene = str(before.get("scene") or "unknown")
    after_scene = str(after.get("scene") or "unknown")
    changed = before.get("fingerprint") != after.get("fingerprint") or before_scene != after_scene
    matched = expected_scene in (None, "", "same_scene") or expected_scene == after_scene
    return {"verified": bool(changed and matched), "changed": bool(changed),
            "expected_scene": expected_scene, "actual_scene": after_scene}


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
