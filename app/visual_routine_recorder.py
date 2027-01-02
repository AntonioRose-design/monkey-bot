"""Local visual routine recording storage and template matching."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from threading import RLock
from typing import Any

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover
    cv2 = None
    np = None

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "recorded_routines.json"
TEMPLATE_DIR = ROOT / "data" / "routine_templates"
_LOCK = RLock()

# Routines that must never be recorded or replayed unattended (Beard
# 2027-01-02): shield is inventory-only, and host_rally, join_rally,
# hunt_predator, arena, dark_cavern, and in_game_quiz are explicit
# human-confirmation workflows. A saved recording would preempt the
# guarded routine body and could earn proof credit from tap steps
# alone. Every name here is a real CATALOG key; dead aliases such as
# "rally" or "hunt" protect nothing and must never return. The card,
# the recording API, replay, and run_verdict mirror this set, and the
# gate tests assert all copies stay identical.
PROTECTED_RECORDING_ROUTINES = frozenset({
    "shield", "host_rally", "join_rally", "hunt_predator",
    "arena", "dark_cavern", "in_game_quiz",
})


def _safe_id(value: str) -> str:
    result = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(value or "")).strip("._")
    if not result or len(result) > 100:
        raise ValueError("Invalid routine identifier.")
    return result


def _frame(image: Any):
    if cv2 is None or np is None or image is None:
        raise RuntimeError("OpenCV and NumPy are required for visual routine recording.")
    if hasattr(image, "convert"):
        image = np.asarray(image.convert("RGB"))[:, :, ::-1]
    value = np.asarray(image)
    if value.ndim != 3 or value.shape[2] < 3:
        raise ValueError("A color screenshot is required.")
    return value[:, :, :3].astype("uint8", copy=False)


def _hash(frame) -> str:
    return hashlib.sha256(np.ascontiguousarray(frame).tobytes()).hexdigest()


def _read() -> dict:
    try:
        value = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) and isinstance(value.get("routines"), dict) else {"version": 1, "routines": {}}
    except (OSError, ValueError, TypeError):
        return {"version": 1, "routines": {}}


def _write(value: dict) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".recorded-routines-", suffix=".tmp", dir=str(DATA_FILE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, DATA_FILE)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def list_recordings() -> dict:
    with _LOCK:
        return _read()


def get_recording(routine_id: str) -> dict | None:
    key = _safe_id(routine_id)
    with _LOCK:
        return _read()["routines"].get(key)


def append_step(routine_id: str, image_before: Any, image_after: Any,
                x: int, y: int, *, action_type: str = "tap", wait_ms: int = 900,
                signal_evidence: dict | None = None) -> dict:
    key = _safe_id(routine_id)
    if key in PROTECTED_RECORDING_ROUTINES:
        raise ValueError(
            "Recording blocked: this routine is protected from "
            "unattended visual recording and replay by its "
            "confirmation/inventory-only policy.")
    before, after = _frame(image_before), _frame(image_after)
    h, w = before.shape[:2]
    px, py = max(0, min(w-1, int(x))), max(0, min(h-1, int(y)))
    size = 64
    left, top = max(0, px-size//2), max(0, py-size//2)
    right, bottom = min(w, left+size), min(h, top+size)
    left, top = max(0, right-size), max(0, bottom-size)
    crop = before[top:bottom, left:right]
    crop = cv2.resize(crop, (64, 64), interpolation=cv2.INTER_AREA)
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{key}-{os.urandom(6).hex()}.png"
    template_path = TEMPLATE_DIR / filename
    if not cv2.imwrite(str(template_path), crop):
        raise RuntimeError("Could not save the routine template crop.")
    step = {
        "norm_x": round(px / max(1, w-1), 6),
        "norm_y": round(py / max(1, h-1), 6),
        "template_path": str(template_path.relative_to(ROOT)).replace("\\", "/"),
        "action_type": str(action_type)[:24],
        "wait_ms": max(100, min(10000, int(wait_ms))),
        "before_hash": _hash(before), "after_hash": _hash(after),
        "screen_size": [w, h], "signal_evidence": signal_evidence or {},
    }
    with _LOCK:
        data = _read()
        row = data["routines"].setdefault(key, {"steps": [], "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()})
        if len(row["steps"]) >= 100:
            template_path.unlink(missing_ok=True)
            raise ValueError("A recording is limited to 100 steps.")
        row["steps"].append(step)
        row["updated_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        _write(data)
    return step


def delete_recording(routine_id: str) -> bool:
    key = _safe_id(routine_id)
    with _LOCK:
        data = _read()
        row = data["routines"].pop(key, None)
        if row is None:
            return False
        for step in row.get("steps", []):
            path = (ROOT / str(step.get("template_path") or "")).resolve()
            if TEMPLATE_DIR.resolve() in path.parents:
                path.unlink(missing_ok=True)
        _write(data)
        return True


def match_step(image: Any, step: dict, *, radius: float = .12, threshold: float = .82) -> dict | None:
    """Match the saved 64x64 template in a bounded neighborhood of its normalized point."""
    frame = _frame(image)
    template_path = (ROOT / str(step.get("template_path") or "")).resolve()
    if TEMPLATE_DIR.resolve() not in template_path.parents or not template_path.is_file():
        return None
    template = cv2.imread(str(template_path), cv2.IMREAD_COLOR)
    if template is None:
        return None
    h, w = frame.shape[:2]
    cx, cy = int(float(step["norm_x"]) * w), int(float(step["norm_y"]) * h)
    rx, ry = max(64, int(w*radius)), max(64, int(h*radius))
    x1, y1, x2, y2 = max(0, cx-rx), max(0, cy-ry), min(w, cx+rx), min(h, cy+ry)
    region = frame[y1:y2, x1:x2]
    if region.shape[0] < 64 or region.shape[1] < 64:
        return None
    result = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
    _minv, maxv, _minp, maxp = cv2.minMaxLoc(result)
    if maxv < threshold:
        return None
    x, y = x1 + maxp[0] + 32, y1 + maxp[1] + 32
    return {"x": x, "y": y, "confidence": float(maxv),
            "bounds": [x1+maxp[0], y1+maxp[1], x1+maxp[0]+64, y1+maxp[1]+64]}
