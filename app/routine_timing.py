"""Per-routine timing budgets and step evidence (Beard, 2027-01-02).

Antonio live: routines felt slower than a snail, Scan Characters
first, then every routine. Peak performance bar for the whole
catalog: near-instant, not too fast. Speed comes from cheaper proof
(cheap cropped fingerprint polls, cached OCR, preview yielding the
serial, no fixed sleep floors), never from skipped proof: exact
identity, dialog, HUD and spend guards are unchanged.

Every catalog routine has a total typical/hard budget plus shared
step budgets. Over typical, a run may still complete safely but its
verdict reads slow (over hard or a hard step: slow_step), it is
never clean-fast, and it earns no clean proof credit. Missing step
timing is unproven speed, never clean-fast.
"""
from __future__ import annotations

import time
from typing import Any

# Shared step budgets, milliseconds.
STEP_BUDGETS_MS = {
    "first_action": 2000,        # press Run to first visible action
    "tap_scene_typical": 1500,   # tap to next proven scene
    "tap_scene_hard": 4000,      # named slow_step beyond this
}

# Total budgets per catalog routine: (typical_ms, hard_ms). Typical is
# a healthy run on a loaded PC; hard is the slow_step ceiling. Long
# sweeps (arena, dark cavern, daily quest composite, event center)
# legitimately do more verified steps, so their totals scale; the
# per-step budgets above still bind every tap/wait inside them.
ROUTINE_BUDGETS_MS: dict[str, tuple[int, int]] = {
    # Flyer / simple claim routines: a few verified taps.
    "mail": (20000, 45000),
    "alliance_support": (20000, 45000),
    "auto_shield_defense": (20000, 45000),
    "daily_login_rewards": (30000, 60000),
    "base_rewards": (30000, 60000),
    "quest_rewards": (25000, 50000),
    "rank_rewards": (25000, 50000),
    "collect_resources": (25000, 50000),
    "gift_center": (30000, 60000),
    "vip_points": (30000, 60000),
    "shield": (30000, 60000),
    "honey_jar": (30000, 60000),
    "merchant": (45000, 90000),
    "resource_output_boost": (30000, 60000),
    # Account & Fleet: roster walks with exact identity proof.
    "scan_characters": (15000, 25000),      # 6 characters; scales
    "switch_characters": (20000, 35000),    # one switch, double verify
    "deep_tally_scan": (120000, 300000),
    # Daily & Base builders.
    "alliance_tasks": (45000, 90000),
    "building_upgrading": (60000, 120000),
    "research": (45000, 90000),
    "talents": (45000, 90000),
    "daily_quest": (240000, 600000),        # composite of sub-routines
    # Ants & Troops.
    "hatch_special_ants": (45000, 90000),
    "train_ants": (60000, 120000),
    "heal_wounded": (45000, 90000),
    "daisy": (30000, 60000),
    "snail": (45000, 90000),
    "peanut": (30000, 60000),
    "pheromone": (120000, 300000),
    "in_game_quiz": (60000, 120000),
    "mechanical_workshop": (90000, 180000),
    "insect_farm": (90000, 180000),
    "evolution_cave_legacy": (60000, 120000),
    "evolution_cave_odyssey": (60000, 120000),
    "commander_info": (45000, 90000),
    "specialized_ant": (60000, 120000),
    "beast_den": (90000, 180000),
    # World Map & Combat: map search + march dispatch.
    "gather_resources": (90000, 180000),
    "mantis_gathering": (90000, 180000),
    "hunt_predator": (90000, 180000),
    "host_rally": (90000, 180000),
    "join_rally": (60000, 120000),
    "adventure": (90000, 180000),
    "arena": (180000, 420000),
    "showdown_sweep": (90000, 180000),
    "dark_cavern": (180000, 420000),
    "alliance_hub": (45000, 90000),
    "alliance_shop": (45000, 90000),
    "supply_caravan": (120000, 300000),
    # Events sweep: many scan-only surfaces.
    "event_center_sweep": (240000, 600000),
}

DEFAULT_BUDGET_MS = (60000, 120000)
_STEP_KINDS = ("tap", "scroll", "back", "wait", "capture", "sleep")


def budget_for(routine_key: str, result: dict | None = None) -> dict[str, int]:
    """Budgets for one routine; scan scales past 6 characters."""
    typical, hard = ROUTINE_BUDGETS_MS.get(
        str(routine_key), DEFAULT_BUDGET_MS)
    if str(routine_key) == "scan_characters" and isinstance(result, dict):
        count = result.get("characters_scanned")
        if not isinstance(count, (int, float)) or isinstance(count, bool):
            roster = result.get("characters") or result.get("roster")
            count = len(roster) if isinstance(roster, (list, tuple)) else 6
        scale = max(1.0, float(count) / 6.0)
        typical, hard = int(typical * scale), int(hard * scale)
    return {**STEP_BUDGETS_MS, "total_typical": typical, "total_hard": hard}


def assess_timing(routine_key: str, duration_ms: Any,
                  result: dict | None) -> dict[str, Any]:
    """Speed verdict for any catalog routine from step evidence."""
    result = result if isinstance(result, dict) else {}
    timing = result.get("timing") if isinstance(result.get("timing"), dict) else {}
    steps = [s for s in timing.get("steps") or [] if isinstance(s, dict)]
    budgets = budget_for(routine_key, result)
    slow_steps: list[dict[str, Any]] = []
    hard_breach = False
    total = int(duration_ms or timing.get("total_ms") or 0)
    if total > budgets["total_typical"]:
        slow_steps.append({"name": "total", "duration_ms": total,
                           "budget_ms": budgets["total_typical"]})
    if total > budgets["total_hard"]:
        hard_breach = True
    first = timing.get("first_action_ms")
    if first is None:
        slow_steps.append({"name": "first_action_unmeasured",
                           "duration_ms": None,
                           "budget_ms": budgets["first_action"]})
    elif int(first) > budgets["first_action"]:
        slow_steps.append({"name": "first_action",
                           "duration_ms": int(first),
                           "budget_ms": budgets["first_action"]})
        hard_breach = hard_breach or int(first) > budgets["tap_scene_hard"]
    for step in steps:
        if str(step.get("kind") or "tap") not in _STEP_KINDS:
            continue
        duration = step.get("duration_ms")
        if duration is None:
            continue
        duration = int(duration)
        if duration > budgets["tap_scene_typical"]:
            slow_steps.append({
                "name": str(step.get("name") or "step")[:80],
                "duration_ms": duration,
                "budget_ms": budgets["tap_scene_typical"]})
        if duration > budgets["tap_scene_hard"]:
            hard_breach = True
    if not steps:
        slow_steps.append({"name": "steps_unmeasured", "duration_ms": None,
                           "budget_ms": budgets["tap_scene_typical"]})
    speed_class = ("slow_step" if hard_breach else
                   "slow" if slow_steps else "clean_fast")
    return {"speed_class": speed_class,
            "clean_fast": speed_class == "clean_fast",
            "slow_steps": slow_steps, "budgets_ms": budgets,
            "timing": timing}


def worst_steps(timing: dict | None, limit: int = 5) -> list[dict[str, Any]]:
    """Slowest recorded steps, for the per-routine offender report."""
    steps = [s for s in (timing or {}).get("steps") or []
             if isinstance(s, dict) and s.get("duration_ms") is not None]
    return sorted(steps, key=lambda s: -int(s["duration_ms"]))[:limit]


class StepRecorder:
    """Monotonic per-step timing for one routine run on one slot."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.started_at = clock()
        self.first_action_at: float | None = None
        self.steps: list[dict[str, Any]] = []
        self.captures = {"full_ocr": 0, "cheap_poll": 0,
                         "adb_ms": 0, "ocr_ms": 0, "cache_hits": 0}

    def mark_first_action(self) -> None:
        if self.first_action_at is None:
            self.first_action_at = self._clock()

    def record(self, name: str, started: float, kind: str = "tap") -> None:
        if len(self.steps) >= 400:  # bounded evidence, never unbounded
            return
        self.steps.append({
            "name": str(name)[:80], "kind": kind,
            "duration_ms": max(0, int((self._clock() - started) * 1000)),
        })

    def merge(self, timing: dict | None) -> None:
        """Fold a sub-executor's timing (CharacterSwitcher) into this run."""
        if not isinstance(timing, dict):
            return
        for step in timing.get("steps") or []:
            if isinstance(step, dict) and len(self.steps) < 400:
                self.steps.append(step)
        captures = timing.get("captures") or {}
        for key in self.captures:
            try:
                self.captures[key] += int(captures.get(key) or 0)
            except (TypeError, ValueError):
                pass
        first = timing.get("first_action_ms")
        if first is not None and self.first_action_at is None:
            self.first_action_at = self.started_at + int(first) / 1000.0

    def summary(self) -> dict[str, Any]:
        now = self._clock()
        return {
            "total_ms": max(0, int((now - self.started_at) * 1000)),
            "first_action_ms": (
                max(0, int((self.first_action_at - self.started_at) * 1000))
                if self.first_action_at is not None else None),
            "steps": list(self.steps),
            "captures": dict(self.captures),
            "worst_steps": worst_steps({"steps": self.steps}),
        }
