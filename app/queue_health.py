"""Queue-stall degradation policy: errors degrade, never block the fleet.

Pure decision helpers for the direct runtime scheduler.  Each stall
found in the reliability audit gets an explicit, testable policy here:

* Commander Intent plan failure -> dispatch only work that no
  fail-closed plan gate could have skipped, retry the plan with
  backoff instead of every tick.
* Colony Action phase deferral -> bounded; expired deferrals park
  with a code instead of waiting forever.
* Slot errors -> bounded pause with auto-resume; emulator reboot
  only on defined fatal signals, with a reboot cooldown.
* Poison tasks -> repeated claim failures park the task, not the slot.
* Aging -> long-waiting routines outrank fresh low-priority work.

Telemetry: degradation paths emit structured ``queue_event`` lines
through the execution log (same pattern as popup telemetry) carrying
a stable failure code from :mod:`app.telemetry`.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

# Commander plan retry backoff (seconds), capped at the last tier.
PLAN_RETRY_BACKOFF_SECONDS = (30, 120, 300)

# A phase-gated task may wait for its Colony Action phase, but not
# forever: after this age it parks as phase_deferral_expired so the
# queue (and the operator) can see it instead of silently starving.
PHASE_MAX_DEFERRAL_SECONDS = 12 * 60 * 60

# Aging: a queued task older than this outranks fresh routine work
# (manual Run-Now and the pre-sleep sweep still go first).
TASK_AGING_THRESHOLD_SECONDS = 10 * 60  # bundle 2026-12-24: Train Ants queued, never executed behind fresh work

# Repeated claim failures for the same task park it as poison.
POISON_CLAIM_FAILURE_LIMIT = 3

# Slot pause: bounded, escalating, auto-resuming.  Safety-class
# pauses start longer; nothing here disables the bot permanently.
SLOT_PAUSE_BASE_SECONDS = 600
SLOT_PAUSE_SAFETY_SECONDS = 1800
SLOT_PAUSE_MAX_SECONDS = 3600
SLOT_REBOOT_COOLDOWN_SECONDS = 1800
SLOT_ERROR_STRIKE_LIMIT = 3

# Routines a Commander Intent plan can skip for fail-closed reasons
# (stamina/resource Guardian reserves, Diamond-guard prerequisites,
# manual-confirmation quiz).  When plan generation fails these stay
# held -- an unavailable gate is never permission to dispatch them --
# while every other routine falls back to the standard queue.
# Keep in sync with commander_intent.STAMINA_ROUTINES /
# RESOURCE_SPENDING_ROUTINES (asserted in tests).
GUARD_GATED_ROUTINES = frozenset({
    # stamina reserve gate
    "gather_resources", "hunt_predator", "host_rally", "join_rally",
    "pheromone",
    # resource Guardian floors
    "building_upgrading", "research", "train_ants", "heal_wounded",
    "supply_caravan",
    # prerequisite / manual-confirmation gates
    "hatch_special_ants", "in_game_quiz",
})

# Defined fatal signals that may justify an emulator reboot.  Routine
# failures, OCR misses, and safety blocks are never reboot reasons.
_FATAL_SLOT_PATTERNS = (
    r"device (?:offline|not found|unauthorized)",
    r"adb.*(?:offline|no devices|connection refused|cannot connect)",
    r"emulator.*(?:crashed|not responding|process (?:died|exited))",
    r"ldplayer.*(?:crashed|not responding|boot.*(?:failed|timeout))",
    r"guest.*(?:unreachable|not booted)",
)


def is_fatal_slot_signal(error: Any) -> bool:
    text = str(error or "").casefold()
    return any(re.search(pattern, text) for pattern in _FATAL_SLOT_PATTERNS)


def slot_pause_seconds(pause_count: int, failure_class: str | None) -> int:
    """Bounded pause for the Nth consecutive slot pause (1-based)."""
    base = (SLOT_PAUSE_SAFETY_SECONDS if failure_class == "safety"
            else SLOT_PAUSE_BASE_SECONDS)
    escalated = base * (2 ** max(0, int(pause_count) - 1))
    return min(escalated, SLOT_PAUSE_MAX_SECONDS)


class DegradationBackoff:
    """Retry-with-backoff state for a degradable dependency."""

    def __init__(self, tiers=PLAN_RETRY_BACKOFF_SECONDS):
        self.tiers = tuple(tiers)
        self.failures = 0
        self.next_attempt_at = 0.0  # monotonic clock

    def should_attempt(self, now_mono: float) -> bool:
        return now_mono >= self.next_attempt_at

    def record_failure(self, now_mono: float) -> float:
        """Register a failure; return the delay before the next retry."""
        delay = self.tiers[min(self.failures, len(self.tiers) - 1)]
        self.failures += 1
        self.next_attempt_at = now_mono + delay
        return delay

    def record_success(self) -> None:
        self.failures = 0
        self.next_attempt_at = 0.0


class PoisonTracker:
    """Counts repeated claim failures per task; parks at the limit."""

    def __init__(self, limit: int = POISON_CLAIM_FAILURE_LIMIT):
        self.limit = limit
        self._counts: dict[str, int] = {}

    def record_failure(self, task_id: str) -> bool:
        """True when this task has hit the poison limit."""
        count = self._counts.get(str(task_id), 0) + 1
        self._counts[str(task_id)] = count
        return count >= self.limit

    def clear(self, task_id: str) -> None:
        self._counts.pop(str(task_id), None)

    def count(self, task_id: str) -> int:
        return self._counts.get(str(task_id), 0)


def _task_payload(task: dict) -> dict:
    try:
        payload = json.loads(task.get("payload_json") or "{}")
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def plan_fallback_candidates(candidates: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split candidates into (dispatchable, held) when planning fails.

    Manual Run-Now and pre-sleep sweep tasks keep operator intent;
    guard-gated routines stay held fail-closed; everything else is
    unaffected work that must not stall behind a plan error.
    """
    dispatchable, held = [], []
    for candidate in candidates:
        source = _task_payload(candidate).get("source")
        if source in {"matrix_run_now", "pre_sleep_sweep"}:
            dispatchable.append(candidate)
        elif str(candidate.get("routine_key") or "") in GUARD_GATED_ROUTINES:
            held.append(candidate)
        else:
            dispatchable.append(candidate)
    return dispatchable, held


def _parse_created(task: dict) -> datetime | None:
    raw = task.get("created_at")
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def task_age_seconds(task: dict, now: datetime) -> float:
    created = _parse_created(task)
    if created is None:
        return 0.0
    return max(0.0, (now - created).total_seconds())


def phase_deferral_expired(task: dict, now: datetime,
                           max_seconds: float = PHASE_MAX_DEFERRAL_SECONDS) -> bool:
    return task_age_seconds(task, now) > max_seconds


def task_priority_key(item: dict, rank: dict, now: datetime) -> tuple:
    """Scheduler ordering with aging.

    Tier 0: manual Run-Now, then pre-sleep sweep (operator intent).
    Tier 1: aged tasks (oldest first) so low-priority routines
    cannot starve indefinitely behind fresh higher-ranked work.
    Tier 2: normal rank order, FIFO within a routine.
    """
    payload = _task_payload(item)
    source = payload.get("source")
    created = str(item.get("created_at") or "")
    task_id = str(item.get("id") or "")
    if source == "matrix_run_now":
        return (0, 0, created, task_id)
    if source == "pre_sleep_sweep":
        sweep_rank = {"gather_resources": 0, "shield": 1}
        return (0, 1 + sweep_rank.get(str(item.get("routine_key") or ""), 2), created, task_id)
    if task_age_seconds(item, now) >= TASK_AGING_THRESHOLD_SECONDS:
        return (1, 0, created, task_id)
    return (2, rank.get(str(item.get("routine_key") or ""), len(rank)), created, task_id)


def format_queue_event(code: str, **fields: Any) -> str:
    """Structured degradation telemetry line (popup_event pattern)."""
    parts = [f"queue_event code={code}"]
    for key in sorted(fields):
        value = fields[key]
        if value is None:
            continue
        text = str(value).replace(" ", "_")[:120]
        parts.append(f"{key}={text}")
    return " ".join(parts)
