"""Per-routine deadlines and unified cancellation.

Before this module a routine had no overall deadline: a stuck routine
could hold its slot until the lease machinery or an operator intervened,
stop was cooperative and often unchecked, and the watchdog could
relaunch the game under a live routine thread that kept tapping into
the fresh session.

The model here is deliberately cooperative -- Python threads cannot be
force-killed safely -- so cancellation is a signal checked at every
capture / tap / sleep / wait boundary:

* operator stop (the existing stop_event; semantics unchanged),
* routine deadline expiry (transient timeout, retry with backoff),
* explicit cancel (scheduler deadline enforcement / quarantine),
* watchdog generation change (the game was relaunched under us).

``DeadlineContext.check()`` raises the precise error for whichever
fired first, so telemetry can tell ``stopped`` from ``timeout``.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class RoutineDeadlineError(RuntimeError):
    """Routine exceeded its deadline.  Always transient: the routine is
    requeued with backoff by the failure policy, never 24h-suppressed."""

    def __init__(self, routine_key: str, deadline_seconds: float,
                 elapsed_seconds: float | None = None):
        self.routine_key = routine_key
        self.deadline_seconds = float(deadline_seconds)
        self.elapsed_seconds = elapsed_seconds
        super().__init__(
            f"routine deadline exceeded: {routine_key} exceeded its "
            f"{float(deadline_seconds):.0f}s deadline"
            + (f" after {float(elapsed_seconds):.0f}s"
               if elapsed_seconds is not None else "")
            + "; execution cancelled at a safe boundary."
        )


class RoutineStallError(RoutineDeadlineError):
    """No progress heartbeat inside the stall budget. Transient.

    Deadline semantics, kept distinct: the routine deadline is the
    total ceiling (Scan 300s, Switch 1800s); the 45s heartbeat stall
    is a no-progress budget only. A progressing routine past 45s is
    healthy; a routine with no completed substep for 45s is terminally
    failed and fenced, and its late finish can never become a PASS.
    """

    def __init__(self, routine_key: str, stall_seconds: float = 45.0,
                 deadline_seconds: float | None = None):
        self.routine_key = routine_key
        self.stall_seconds = float(stall_seconds)
        self.deadline_seconds = float(
            deadline_seconds if deadline_seconds is not None
            else stall_seconds)
        self.elapsed_seconds = self.stall_seconds
        RuntimeError.__init__(
            self,
            "[routine_timeout_no_heartbeat] routine deadline exceeded: "
            f"{routine_key} made no progress heartbeat for "
            f"{self.stall_seconds:.0f}s (stall budget, not the "
            f"{self.deadline_seconds:.0f}s routine deadline); run "
            "terminally failed, slot quarantined, emulator not closed.")


class RoutineCancelledError(RuntimeError):
    """Execution cancelled for a non-operator reason (watchdog relaunch,
    scheduler quarantine).  Transient: retrying on a fresh session is
    the correct recovery."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"routine cancelled: {reason}")


# ---------------------------------------------------------------------------
# Default deadlines
# ---------------------------------------------------------------------------
# Derived from the catalog categories in app/automation.py plus explicit
# overrides for routines whose shape is known: flyer routines are a few
# verified taps; arena/caravan/event sweeps legitimately run long;
# Scan Characters walks the whole roster.  Defaults are ceilings, not
# targets -- a healthy routine finishes far inside them.  They exist so
# a stuck routine releases its slot in minutes, not hours.

CATEGORY_DEADLINE_SECONDS: dict[str, float] = {
    "Daily & Base": 600.0,          # standard claim/collect routines
    "Alliance": 300.0,
    "Account & Fleet": 1200.0,      # roster-wide scans
    "Ants & Troops": 600.0,
    "World Map & Combat": 900.0,    # march dispatch / map search
    "Regular & Holiday Events": 1800.0,
}

ROUTINE_DEADLINE_OVERRIDES: dict[str, float] = {
    # Flyer routines: bottom-nav tap + verified claim, minutes at most.
    "mail": 180.0,
    "alliance_support": 180.0,
    "auto_shield_defense": 180.0,
    # Purpose-built state machines with a known short path.
    "daily_login_rewards": 300.0,
    "shield": 300.0,
    # Roster / ledger scans.
    "scan_characters": 300.0,
    # Roster scan + switch + active-check re-verification walks the
    # Manage Char. list up to three times on large rosters.
    "switch_characters": 1800.0,
    "deep_tally_scan": 900.0,
    # Long legitimate sweeps.
    "arena": 1800.0,
    "supply_caravan": 1800.0,
    "event_center_sweep": 1800.0,
    "dark_cavern": 1800.0,
    "daily_quest": 1800.0,
    "mechanical_workshop": 1200.0,
    "insect_farm": 1200.0,
    "beast_den": 1200.0,
    # March dispatch routines.
    "gather_resources": 900.0,
    "hunt_predator": 900.0,
    "host_rally": 900.0,
    "join_rally": 900.0,
    "mantis_gathering": 900.0,
}

DEFAULT_DEADLINE_SECONDS = 600.0
MIN_DEADLINE_SECONDS = 0.1
MAX_DEADLINE_SECONDS = 7200.0


def _coerce_deadline(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return min(MAX_DEADLINE_SECONDS, max(MIN_DEADLINE_SECONDS, seconds))


def resolve_deadline_seconds(
    routine_key: str,
    options: dict | None = None,
    rules: dict | None = None,
    *,
    category: str | None = None,
) -> float:
    """Deadline for one routine run.

    Precedence: per-run options (``deadline_seconds`` /
    ``routine_deadline_seconds``), then execution rules
    (``routine_deadlines[routine_key]`` / ``routine_deadlines.default``,
    the operator settings surface), then the explicit override table,
    then the catalog-category default.
    """
    options = options or {}
    for key in ("deadline_seconds", "routine_deadline_seconds"):
        coerced = _coerce_deadline(options.get(key))
        if coerced is not None:
            return coerced
    configured = (rules or {}).get("routine_deadlines")
    if isinstance(configured, dict):
        for key in (str(routine_key), "default"):
            coerced = _coerce_deadline(configured.get(key))
            if coerced is not None:
                return coerced
    if str(routine_key) in ROUTINE_DEADLINE_OVERRIDES:
        return ROUTINE_DEADLINE_OVERRIDES[str(routine_key)]
    if category is None:
        # Lazy import: automation imports a lot; deadlines stay cheap
        # for pure-logic callers that pass the category themselves.
        try:
            from .automation import CATALOG
            entry = CATALOG.get(str(routine_key))
            category = str(entry[1]) if entry and len(entry) > 1 else None
        except Exception:
            category = None
    if category in CATEGORY_DEADLINE_SECONDS:
        return CATEGORY_DEADLINE_SECONDS[category]
    return DEFAULT_DEADLINE_SECONDS


# ---------------------------------------------------------------------------
# Watchdog generation registry
# ---------------------------------------------------------------------------
# The emulator watchdog relaunches the game when it detects a freeze /
# crash / launcher.  Bumping the instance generation before the relaunch
# makes any live routine abort at its next boundary instead of tapping
# into the relaunched session.

_GENERATIONS: dict[str, int] = {}
_GENERATIONS_LOCK = threading.Lock()


def current_generation(instance_id: str) -> int:
    with _GENERATIONS_LOCK:
        return _GENERATIONS.get(str(instance_id), 0)


def bump_generation(instance_id: str, reason: str = "") -> int:
    """Invalidate in-flight routine executions for one instance."""
    with _GENERATIONS_LOCK:
        generation = _GENERATIONS.get(str(instance_id), 0) + 1
        _GENERATIONS[str(instance_id)] = generation
        return generation


# ---------------------------------------------------------------------------
# Deadline context
# ---------------------------------------------------------------------------


class DeadlineContext:
    """Unified stop / deadline / cancel / generation signal for one run."""

    def __init__(
        self,
        routine_key: str,
        deadline_seconds: float,
        *,
        instance_id: str = "",
        stop_event: Any = None,
        clock: Callable[[], float] = time.monotonic,
        generation: int | None = None,
    ):
        self.routine_key = str(routine_key)
        self.instance_id = str(instance_id or "")
        self.deadline_seconds = max(
            MIN_DEADLINE_SECONDS, float(deadline_seconds))
        self.stop_event = stop_event
        self._clock = clock
        self.started_at = clock()
        self.deadline_at = self.started_at + self.deadline_seconds
        self._cancel_event = threading.Event()
        self._cancel_reason = ""
        self.generation = (
            current_generation(self.instance_id)
            if generation is None and self.instance_id else generation
        )

    # -- state ---------------------------------------------------------
    def elapsed(self) -> float:
        return max(0.0, self._clock() - self.started_at)

    def remaining(self) -> float:
        return self.deadline_at - self._clock()

    def expired(self) -> bool:
        return self.remaining() <= 0

    def operator_stopped(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def generation_stale(self) -> bool:
        return (
            self.generation is not None and bool(self.instance_id)
            and current_generation(self.instance_id) != self.generation
        )

    def cancel(self, reason: str) -> None:
        if not self._cancel_event.is_set():
            self._cancel_reason = str(reason or "cancelled")
            self._cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def is_set(self) -> bool:
        """stop_event-compatible: True when any cancellation fired.

        Callers that need to distinguish *why* must use ``check()`` --
        the precise error matters for telemetry (stopped vs timeout).
        """
        return (
            self.operator_stopped() or self.cancelled
            or self.expired() or self.generation_stale()
        )

    # -- enforcement ---------------------------------------------------
    def check(self, where: str = "") -> None:
        """Raise the precise cancellation error if any signal fired."""
        if self.operator_stopped():
            # Preserve the long-standing operator-stop message exactly.
            raise RuntimeError("Direct execution stopped by operator.")
        if self.generation_stale():
            raise RoutineCancelledError(
                "watchdog relaunched the game under this routine "
                f"(generation {self.generation} superseded)"
                + (f" at {where}" if where else "") + "."
            )
        if self.cancelled:
            raise RoutineCancelledError(self._cancel_reason)
        if self.expired():
            raise RoutineDeadlineError(
                self.routine_key, self.deadline_seconds, self.elapsed())

    def cap_timeout(self, timeout: float) -> float:
        """A nested wait may not outlive the routine deadline."""
        return max(0.0, min(float(timeout), self.remaining()))

    def sleep(self, seconds: float,
              sleeper: Callable[[float], None] = time.sleep) -> None:
        """Interruptible sleep: never sleeps past the deadline, and
        raises the precise error instead of returning into a dead run.

        Sleeps in short slices against the injected sleeper so fake
        clocks in tests advance deterministically.
        """
        self.check("sleep")
        target = min(self._clock() + max(0.0, float(seconds)),
                     self.deadline_at)
        while True:
            remaining = target - self._clock()
            if remaining <= 0:
                break
            sleeper(min(remaining, 0.25))
            if self.is_set():
                break
        self.check("sleep")
