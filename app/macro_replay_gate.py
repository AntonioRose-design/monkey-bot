"""Deterministic macro replay + 3-clean-replay proof gate.

Pattern stolen from paid Macro Automation Studio-style tools, without
the spend and without blind coordinates: a routine is a deterministic
macro of verified steps (each step: OCR/template target, destination
proof, outcome evidence, spend guard). A routine counts PROVEN only
after 3 consecutive clean replays on live frames -- merged code, green
CI, or one lucky run is not proof (Antonio's bar: at least 5 routines
working live). Any failure resets the streak and auto-labels.
"""
from __future__ import annotations

REQUIRED_CLEAN_REPLAYS = 3


def validate_macro(steps) -> dict:
    """A macro step must carry target + proof + guard; no blind taps."""
    problems = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict):
            problems.append(f"step {index}: not a mapping")
            continue
        if not str(step.get("target") or "").strip():
            problems.append(f"step {index}: missing OCR/template target")
        if not step.get("destination_proof"):
            problems.append(f"step {index}: missing destination proof")
        if step.get("blind_coordinate"):
            problems.append(f"step {index}: blind coordinate forbidden")
        if step.get("spend") and not step.get("spend_guard"):
            problems.append(f"step {index}: spend step without guard")
    return {"valid": not problems and bool(steps), "problems": problems}


class ReplayGate:
    """Per-routine clean-replay streak; 3 consecutive = proven."""

    def __init__(self, required: int = REQUIRED_CLEAN_REPLAYS):
        self.required = max(1, int(required))
        self._streaks: dict[str, int] = {}
        self._last: dict[str, dict] = {}

    def record(self, routine_key: str, *, success: bool,
               failure_code: str | None = None,
               evidence: dict | None = None) -> dict:
        key = str(routine_key)
        if success:
            self._streaks[key] = self._streaks.get(key, 0) + 1
        else:
            self._streaks[key] = 0
        verdict = self.verdict(key)
        verdict["last_failure_code"] = None if success else failure_code
        verdict["evidence"] = evidence or {}
        self._last[key] = verdict
        return verdict

    def verdict(self, routine_key: str) -> dict:
        streak = self._streaks.get(str(routine_key), 0)
        return {"routine_key": str(routine_key), "clean_streak": streak,
                "required": self.required,
                "proven": streak >= self.required,
                "status": "PROVEN" if streak >= self.required else
                          f"UNPROVEN {streak}/{self.required} clean replays"}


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
