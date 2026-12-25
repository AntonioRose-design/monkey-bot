"""Deterministic macro + 3-clean-replay gate (Macro Automation Studio pattern).

Union of the two add/add versions (#221 + #222, resolved onto main):
- #222: a routine's successful run may be recorded as a deterministic
  macro (ordered OCR-label steps with normalized coordinates and
  expected evidence), hashed; promotion needs 3 consecutive clean
  replays of the same hash, destination proven, zero spend.
  ``validate_macro(routine, steps)`` / ``ReplayGate.record_run()``.
- #221: a macro step must carry target + destination proof + spend
  guard, no blind coordinates; a routine counts PROVEN only after 3
  consecutive clean replays on live frames -- merged code, green CI,
  or one lucky run is not proof. Any failure resets the streak and
  auto-labels. ``validate_macro(steps)`` / ``ReplayGate.record()`` /
  ``verdict()`` / ``proof_criteria()``.

Both call shapes are supported and share one streak store, so either
API observes the same gate. Spend controls (diamond/gem/buy/instant/
Train Now/cash) can never enter a macro without an explicit guard,
and never at all in the routine/label form.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

CLEAN_REPLAYS_REQUIRED = 3
REQUIRED_CLEAN_REPLAYS = CLEAN_REPLAYS_REQUIRED
_SPEND_RE = re.compile(
    r"(\$|\b(?:buy|purchase|top\s?up|recharge|diamond|gem|premium|paid|"
    r"cash|instant|train now|heal now|speed up now)\b)", re.I)


def _validate_routine_macro(routine: str,
                            steps: list[dict[str, Any]]) -> dict[str, Any]:
    """#222 form: label + normalized coords + expected evidence, hashed."""
    if not steps:
        return {"valid": False, "code": "macro_empty", "routine": routine,
                "problems": ["macro_empty"]}
    normalized = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            return {"valid": False, "code": "macro_step_not_a_mapping",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: not a mapping"]}
        # #221 guards, enforced whenever the fields are present.
        if step.get("blind_coordinate"):
            return {"valid": False, "code": "macro_blind_coordinate_forbidden",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: blind coordinate forbidden"]}
        if step.get("spend") and not step.get("spend_guard"):
            return {"valid": False, "code": "macro_spend_without_guard",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: spend step without guard"]}
        if "destination_proof" in step and not step.get("destination_proof"):
            return {"valid": False,
                    "code": "macro_step_missing_destination_proof",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: missing destination proof"]}
        label = str(step.get("label") or step.get("target") or "").strip()
        if not label or _SPEND_RE.search(label):
            return {"valid": False, "code": "macro_spend_or_unlabeled_step",
                    "routine": routine, "step": index, "label": label,
                    "problems": [f"step {index}: spend or unlabeled step"]}
        try:
            x, y = float(step["x_pct"]), float(step["y_pct"])
        except (KeyError, TypeError, ValueError):
            return {"valid": False, "code": "macro_step_missing_coordinates",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: missing coordinates"]}
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return {"valid": False, "code": "macro_step_out_of_bounds",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: out of bounds"]}
        if not str(step.get("expected") or "").strip():
            return {"valid": False,
                    "code": "macro_step_missing_expected_evidence",
                    "routine": routine, "step": index,
                    "problems": [f"step {index}: missing expected evidence"]}
        normalized.append({"label": label, "x_pct": round(x, 4),
                           "y_pct": round(y, 4),
                           "expected": str(step["expected"])})
    digest = hashlib.sha256(json.dumps(
        {"routine": routine, "steps": normalized},
        sort_keys=True).encode()).hexdigest()[:16]
    return {"valid": True, "code": "macro_valid", "routine": routine,
            "macro_hash": digest, "steps": normalized, "problems": []}


def _validate_proof_macro(steps) -> dict[str, Any]:
    """#221 form: target + destination proof + guard; no blind taps."""
    problems = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict):
            problems.append(f"step {index}: not a mapping")
            continue
        target = str(step.get("target") or step.get("label") or "").strip()
        if not target:
            problems.append(f"step {index}: missing OCR/template target")
        elif _SPEND_RE.search(target) and not step.get("spend_guard"):
            problems.append(f"step {index}: spend step without guard")
        if not step.get("destination_proof"):
            problems.append(f"step {index}: missing destination proof")
        if step.get("blind_coordinate"):
            problems.append(f"step {index}: blind coordinate forbidden")
        if step.get("spend") and not step.get("spend_guard"):
            problems.append(f"step {index}: spend step without guard")
    valid = not problems and bool(steps)
    result: dict[str, Any] = {
        "valid": valid,
        "code": "macro_valid" if valid else (
            "macro_empty" if not steps else "macro_invalid"),
        "problems": problems,
        "steps": list(steps or []),
    }
    if valid:
        result["macro_hash"] = hashlib.sha256(json.dumps(
            result["steps"], sort_keys=True, default=str).encode()
        ).hexdigest()[:16]
    return result


def validate_macro(*args, routine=None, steps=None) -> dict[str, Any]:
    """Validate a deterministic macro; both historical call shapes.

    ``validate_macro(routine, steps)`` (#222, label/coords/expected,
    returns hash or named rejection) and ``validate_macro(steps)``
    (#221, target/destination_proof/guard, returns problems list).
    Keyword forms ``routine=``/``steps=`` work for either.
    """
    if args:
        if len(args) == 2:
            routine, steps = args
        elif len(args) == 1:
            if isinstance(args[0], (list, tuple)) or args[0] is None:
                steps = args[0]
            else:
                routine = args[0]
        else:
            raise TypeError(
                "validate_macro takes (steps) or (routine, steps)")
    if routine is not None:
        return _validate_routine_macro(str(routine), list(steps or []))
    return _validate_proof_macro(list(steps) if steps is not None else None)


class ReplayGate:
    """Per-routine 3-clean-replay promotion/proof gate (shared store).

    ``record_run()`` (#222, hash-bound, destination/spend aware) and
    ``record()``/``verdict()`` (#221, routine streak) update the same
    per-routine streak; ``status()`` and ``verdict()`` both read it.
    """

    def __init__(self, required: int = CLEAN_REPLAYS_REQUIRED):
        self.required = max(1, int(required))
        self._state: dict[str, dict[str, Any]] = {}
        # Back-compat views of the shared store.
        self._streak = self._state
        self._streaks: dict[str, int] = {}
        self._last: dict[str, dict] = {}

    def _sync(self, key: str) -> dict[str, Any]:
        state = self._state.setdefault(
            key, {"macro_hash": None, "streak": 0})
        self._streaks[key] = state["streak"]
        return state

    def record_run(self, routine: str, macro_hash: str, *, success: bool,
                   destination_proven: bool, spend: float = 0) -> dict[str, Any]:
        key = str(routine)
        clean = bool(success and destination_proven and not spend)
        state = self._state.get(key)
        if not clean or state is None or state["macro_hash"] != macro_hash:
            streak = 1 if clean else 0
        else:
            streak = state["streak"] + 1
        self._state[key] = {"macro_hash": macro_hash, "streak": streak}
        self._sync(key)
        promoted = streak >= self.required
        return {"routine": key, "routine_key": key,
                "macro_hash": macro_hash, "clean": clean,
                "clean_streak": streak, "required": self.required,
                "promoted": promoted, "proven": promoted,
                "code": "macro_promoted" if promoted
                        else "macro_replay_gate_pending"}

    def record(self, routine_key: str, *, success: bool,
               failure_code: str | None = None,
               evidence: dict | None = None) -> dict:
        key = str(routine_key)
        state = self._sync(key)
        state["streak"] = state["streak"] + 1 if success else 0
        self._sync(key)
        verdict = self.verdict(key)
        verdict["last_failure_code"] = None if success else failure_code
        verdict["evidence"] = evidence or {}
        self._last[key] = verdict
        return verdict

    def verdict(self, routine_key: str) -> dict:
        key = str(routine_key)
        state = self._state.get(key) or {"macro_hash": None, "streak": 0}
        streak = state["streak"]
        proven = streak >= self.required
        return {"routine_key": key, "routine": key,
                "macro_hash": state.get("macro_hash"),
                "clean_streak": streak, "streak": streak,
                "required": self.required,
                "proven": proven, "promoted": proven,
                "status": "PROVEN" if proven else
                          f"UNPROVEN {streak}/{self.required} clean replays"}

    def status(self, routine: str) -> dict[str, Any]:
        key = str(routine)
        state = self._state.get(key) or {"macro_hash": None, "streak": 0}
        promoted = state["streak"] >= self.required
        return {"routine": key, "routine_key": key, **state,
                "clean_streak": state["streak"],
                "required": self.required,
                "promoted": promoted, "proven": promoted}


def proof_criteria(routine_key: str) -> dict:
    """What 'proven' means for one routine, in one place."""
    return {
        "routine_key": str(routine_key),
        "required_clean_replays": REQUIRED_CLEAN_REPLAYS,
        "consecutive": True,
        "each_replay": [
            "destination proof on entry (scene evidences, not tile alone)",
            "exact OCR/template target, no blind coordinate",
            "outcome evidence per action (counter/toast/limit/already-done)",
            "spend guards pass; zero diamond beyond intended action",
            "verified exit (nest HUD or named return proof)",
            "failure auto-labeled with scene/expected/observed/code/OCR",
        ],
        "not_proof": ["merged code", "green CI", "one successful run",
                      "screenshot of UI only"],
    }
