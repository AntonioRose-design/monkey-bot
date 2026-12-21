"""Wait-for-condition polling primitive.

Replaces fixed sleeps + single checks after taps.  The first poll runs
immediately (no sleep floor), so fast transitions return as soon as the
condition is met; slow transitions get up to the deadline instead of
aborting the routine.  A timeout is a transient failure: nothing extra
was tapped while waiting, so the failure-policy retry (PR #146) is safe.

Capture and predicate are injected, and clock/sleep are injectable, so
the primitive is unit-testable with a fake clock and no emulator.
Popup handling lives in the capture callable (the popup-interrupter
capture hook), so popups that appear mid-wait are dismissed or parked
transient by that layer before the predicate ever sees the frame.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_INITIAL_INTERVAL_SECONDS = 0.20
DEFAULT_MAX_INTERVAL_SECONDS = 0.50
_INTERVAL_GROWTH = 1.6


class WaitTimeoutError(RuntimeError):
    """Condition not met before the deadline.  Always transient."""

    def __init__(self, description: str, *, timeout: float, polls: int,
                 last_inspection: Any = None, last_scene: str = ""):
        self.description = description
        self.timeout = timeout
        self.polls = polls
        self.last_inspection = last_inspection
        self.last_scene = last_scene
        scene = f"; last scene={last_scene}" if last_scene else ""
        super().__init__(
            f"wait-for-condition timed out after {timeout:.1f}s "
            f"({polls} polls) waiting for {description}{scene}."
        )


class WaitStoppedError(RuntimeError):
    """Operator stop interrupted the wait; preserves stop semantics."""

    def __init__(self, description: str = ""):
        super().__init__("Direct execution stopped by operator.")
        self.description = description


@dataclass
class WaitResult:
    inspection: Any
    elapsed_seconds: float
    polls: int


def _scene_of(inspection: Any) -> str:
    if isinstance(inspection, dict):
        scene = str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "")
        if scene:
            return scene
        return str(inspection.get("scene") or inspection.get("screen_state") or "")
    return ""


def wait_for_condition(
    capture: Callable[[], Any],
    predicate: Callable[[Any], bool],
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    initial_interval: float = DEFAULT_INITIAL_INTERVAL_SECONDS,
    max_interval: float = DEFAULT_MAX_INTERVAL_SECONDS,
    stop_event: Any = None,
    deadline: Any = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    description: str = "condition",
) -> WaitResult:
    """Poll ``capture`` until ``predicate(inspection)`` or the deadline.

    Bounded by construction: at most ``timeout`` seconds of waiting,
    with the poll interval growing from ``initial_interval`` to
    ``max_interval``.  Capture exceptions (e.g. a parked popup) and
    predicate exceptions propagate unchanged.

    ``deadline`` is an optional routine DeadlineContext: the wait is
    capped at the routine's remaining time and expiry raises the
    routine-deadline error (transient timeout), never a plain wait
    timeout that would let the routine keep running past its ceiling.
    """
    if deadline is not None:
        deadline.check("wait")
        timeout = deadline.cap_timeout(timeout)
    timeout = max(0.0, float(timeout))
    interval = max(0.01, float(initial_interval))
    max_interval = max(interval, float(max_interval))
    started = clock()
    polls = 0
    while True:
        if deadline is not None:
            deadline.check("wait")
        if stop_event is not None and stop_event.is_set():
            raise WaitStoppedError(description)
        inspection = capture()
        polls += 1
        if predicate(inspection):
            return WaitResult(inspection, clock() - started, polls)
        elapsed = clock() - started
        if elapsed >= timeout:
            if deadline is not None and deadline.expired():
                deadline.check("wait")
            raise WaitTimeoutError(
                description, timeout=timeout, polls=polls,
                last_inspection=inspection, last_scene=_scene_of(inspection),
            )
        if stop_event is not None and stop_event.is_set():
            raise WaitStoppedError(description)
        nap = min(interval, timeout - elapsed)
        if deadline is not None:
            nap = min(nap, max(0.0, deadline.remaining()))
        sleep(nap)
        interval = min(max_interval, interval * _INTERVAL_GROWTH)
