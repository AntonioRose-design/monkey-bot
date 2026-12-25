"""Deterministic macro + 3-clean-replay gate (Macro Automation Studio pattern).

A routine's successful run may be recorded as a deterministic macro
(ordered OCR-label steps with normalized coordinates and expected
evidence). The macro is NOT trusted for replay until the same macro
hash completes 3 consecutive clean replays: destination proven, zero
spend, no failure. Any dirty run resets the streak. Spend controls
(diamond/gem/buy/instant/Train Now/cash) can never enter a macro.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

CLEAN_REPLAYS_REQUIRED = 3
_SPEND_RE = re.compile(
    r"(\$|\b(?:buy|purchase|top\s?up|recharge|diamond|gem|premium|paid|"
    r"cash|instant|train now|heal now|speed up now)\b)", re.I)


def validate_macro(routine: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate a deterministic macro; returns hash or named rejection."""
    if not steps:
        return {"valid": False, "code": "macro_empty", "routine": routine}
    normalized = []
    for index, step in enumerate(steps):
        label = str(step.get("label") or "").strip()
        if not label or _SPEND_RE.search(label):
            return {"valid": False, "code": "macro_spend_or_unlabeled_step",
                    "routine": routine, "step": index, "label": label}
        try:
            x, y = float(step["x_pct"]), float(step["y_pct"])
        except (KeyError, TypeError, ValueError):
            return {"valid": False, "code": "macro_step_missing_coordinates",
                    "routine": routine, "step": index}
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return {"valid": False, "code": "macro_step_out_of_bounds",
                    "routine": routine, "step": index}
        if not str(step.get("expected") or "").strip():
            return {"valid": False, "code": "macro_step_missing_expected_evidence",
                    "routine": routine, "step": index}
        normalized.append({"label": label, "x_pct": round(x, 4),
                           "y_pct": round(y, 4),
                           "expected": str(step["expected"])})
    digest = hashlib.sha256(json.dumps(
        {"routine": routine, "steps": normalized},
        sort_keys=True).encode()).hexdigest()[:16]
    return {"valid": True, "code": "macro_valid", "routine": routine,
            "macro_hash": digest, "steps": normalized}


class ReplayGate:
    """Per-routine 3-clean-replay promotion gate."""

    def __init__(self, required: int = CLEAN_REPLAYS_REQUIRED):
        self.required = max(1, int(required))
        self._streak: dict[str, dict[str, Any]] = {}

    def record_run(self, routine: str, macro_hash: str, *, success: bool,
                   destination_proven: bool, spend: float = 0) -> dict[str, Any]:
        clean = bool(success and destination_proven and not spend)
        state = self._streak.get(routine)
        if not clean or state is None or state["macro_hash"] != macro_hash:
            streak = 1 if clean else 0
        else:
            streak = state["streak"] + 1
        self._streak[routine] = {"macro_hash": macro_hash, "streak": streak}
        return {"routine": routine, "macro_hash": macro_hash, "clean": clean,
                "clean_streak": streak, "required": self.required,
                "promoted": streak >= self.required,
                "code": "macro_promoted" if streak >= self.required
                        else "macro_replay_gate_pending"}

    def status(self, routine: str) -> dict[str, Any]:
        state = self._streak.get(routine) or {"macro_hash": None, "streak": 0}
        return {"routine": routine, **state, "required": self.required,
                "promoted": state["streak"] >= self.required}
