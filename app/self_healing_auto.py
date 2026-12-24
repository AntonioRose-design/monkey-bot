"""Automatic, bounded ADB self-healing for known/registered targets.

One cheap ``adb devices`` probe per cycle (never one probe per emulator),
then the existing targeted playbook (:func:`repair_adb_target`) runs only
for known serials that are not in ``device`` state. Safety invariants are
inherited from the playbook and tightened here:

- never a global ADB restart, host-key change, or device shell;
- unauthorized / non-loopback-offline targets are recorded once per
  episode and then suppressed until their state changes (fail closed,
  no retry loop);
- a serial with an active task lease is deferred, never fought;
- failures back off exponentially with a hard cap on attempts per
  serial per window and on heals per cycle, so a dead fleet cannot
  turn into a polling/connect storm on a RAM-tight host.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .self_healing_repair import _resolve_adb, repair_adb_target

# Actions that only a human can resolve; retrying cannot help.
_MANUAL_ACTIONS = {"manual_authorization_required", "manual_recovery_required"}


def parse_adb_devices(output: str) -> dict[str, str]:
    """Parse ``adb devices`` output into {serial: state}."""
    states: dict[str, str] = {}
    for line in (output or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0] != "List":
            states[parts[0]] = parts[1].lower()
    return states


class AutoAdbHealer:
    """Bounded detector that auto-runs the targeted ADB repair playbook.

    ``targets_provider`` returns known targets as dicts with ``serial``
    and optional ``instance_id`` / ``leased`` (active task lease), or
    plain serial strings.
    """

    def __init__(
        self,
        targets_provider: Callable[[], list[Any]],
        *,
        adb_binary: str | None = None,
        audit_file: str | Path | None = None,
        runner: Callable[..., Any] = subprocess.run,
        repair: Callable[[str], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        interval_seconds: float = 60.0,
        initial_delay_seconds: float = 30.0,
        backoff_base_seconds: float = 60.0,
        backoff_cap_seconds: float = 900.0,
        max_attempts_per_window: int = 5,
        attempt_window_seconds: float = 3600.0,
        max_heals_per_cycle: int = 4,
    ):
        self.targets_provider = targets_provider
        self.adb_binary = adb_binary
        self.audit_file = audit_file
        self.runner = runner
        self._repair_override = repair
        self.clock = clock
        self.interval_seconds = max(15.0, min(3600.0, float(interval_seconds)))
        self.initial_delay_seconds = max(0.0, float(initial_delay_seconds))
        self.backoff_base_seconds = max(1.0, float(backoff_base_seconds))
        self.backoff_cap_seconds = max(self.backoff_base_seconds, float(backoff_cap_seconds))
        self.max_attempts_per_window = max(1, int(max_attempts_per_window))
        self.attempt_window_seconds = max(60.0, float(attempt_window_seconds))
        self.max_heals_per_cycle = max(1, int(max_heals_per_cycle))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # serial -> {attempts: deque[float], failures: int,
        #            next_attempt_at: float, suppressed_state: str|None,
        #            last_action, last_success, last_at}
        self._episodes: dict[str, dict[str, Any]] = {}
        self._last_cycle_at: str | None = None
        self._last_error: str | None = None
        self._last_summary: dict[str, Any] = {}
        self._watched = 0

    # -- probing ---------------------------------------------------------
    def _probe_states(self) -> dict[str, str]:
        adb = _resolve_adb(self.adb_binary)
        result = self.runner(
            [adb, "devices"], capture_output=True, text=True, timeout=10, check=False,
        )
        if getattr(result, "returncode", 1) != 0:
            raise OSError(
                "adb devices failed: " + ((getattr(result, "stderr", "") or "")[:200])
            )
        return parse_adb_devices(getattr(result, "stdout", "") or "")

    def _repair(self, serial: str) -> dict[str, Any]:
        if self._repair_override is not None:
            return self._repair_override(serial)
        return repair_adb_target(
            serial,
            adb_binary=self.adb_binary,
            audit_file=self.audit_file,
            runner=self.runner,
            source="auto",
        )

    @staticmethod
    def _normalize(raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, str):
            serial = raw.strip()
            return {"serial": serial, "instance_id": None, "leased": False} if serial else None
        if isinstance(raw, dict):
            serial = str(raw.get("serial") or "").strip()
            if not serial:
                return None
            return {
                "serial": serial,
                "instance_id": raw.get("instance_id"),
                "leased": bool(raw.get("leased")),
            }
        return None

    # -- one bounded cycle -------------------------------------------------
    def run_once(self, now: float | None = None) -> dict[str, Any]:
        now = self.clock() if now is None else float(now)
        summary: dict[str, Any] = {
            "watched": 0, "healthy": 0, "healed": [], "failed": [],
            "deferred_leased": [], "backoff": [], "capped": [],
            "suppressed_manual": [], "deferred_cycle_cap": [], "error": None,
        }
        try:
            targets = [t for t in (self._normalize(r) for r in self.targets_provider()) if t]
        except Exception as exc:  # provider failure must never crash the app
            summary["error"] = f"targets provider failed: {type(exc).__name__}: {str(exc)[:200]}"
            return self._finish(summary)
        summary["watched"] = len(targets)
        if not targets:
            return self._finish(summary)
        try:
            states = self._probe_states()
        except Exception as exc:
            # ADB itself unavailable: record in status, retry next cycle.
            summary["error"] = f"adb probe failed: {type(exc).__name__}: {str(exc)[:200]}"
            return self._finish(summary)

        heals = 0
        seen: set[str] = set()
        for target in targets:
            serial = target["serial"]
            if serial in seen:
                continue
            seen.add(serial)
            state = states.get(serial, "missing")
            with self._lock:
                episode = self._episodes.setdefault(serial, {
                    "attempts": deque(), "failures": 0, "next_attempt_at": 0.0,
                    "suppressed_state": None, "last_action": None,
                    "last_success": None, "last_at": None,
                })
                if state == "device":
                    episode.update(failures=0, next_attempt_at=0.0, suppressed_state=None)
                    episode["attempts"].clear()
                    summary["healthy"] += 1
                    continue
                if target["leased"]:
                    # A routine holds this serial; never fight its lease.
                    summary["deferred_leased"].append(serial)
                    continue
                if episode["suppressed_state"] == state:
                    summary["suppressed_manual"].append(serial)
                    continue
                if episode["suppressed_state"] is not None:
                    episode["suppressed_state"] = None  # state changed; re-evaluate
                attempts = episode["attempts"]
                while attempts and now - attempts[0] > self.attempt_window_seconds:
                    attempts.popleft()
                if len(attempts) >= self.max_attempts_per_window:
                    summary["capped"].append(serial)
                    continue
                if now < episode["next_attempt_at"]:
                    summary["backoff"].append(serial)
                    continue
                if heals >= self.max_heals_per_cycle:
                    summary["deferred_cycle_cap"].append(serial)
                    continue
                attempts.append(now)
                heals += 1
            try:
                result = self._repair(serial)
            except Exception as exc:  # playbook audits its own failures; this is belt-and-braces
                result = {"success": False, "action": "repair_error",
                          "message": f"{type(exc).__name__}: {str(exc)[:200]}"}
            with self._lock:
                episode["last_action"] = result.get("action")
                episode["last_success"] = bool(result.get("success"))
                episode["last_at"] = datetime.now(timezone.utc).isoformat()
                if result.get("success"):
                    episode.update(failures=0, next_attempt_at=0.0, suppressed_state=None)
                    episode["attempts"].clear()
                    summary["healed"].append(serial)
                elif result.get("action") in _MANUAL_ACTIONS:
                    # Fail closed: one audit record per episode, then silence
                    # until the device state actually changes.
                    episode["suppressed_state"] = state
                    summary["failed"].append(serial)
                else:
                    episode["failures"] += 1
                    delay = min(
                        self.backoff_cap_seconds,
                        self.backoff_base_seconds * (2 ** (episode["failures"] - 1)),
                    )
                    episode["next_attempt_at"] = now + delay
                    summary["failed"].append(serial)
        return self._finish(summary)

    def _finish(self, summary: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._last_cycle_at = datetime.now(timezone.utc).isoformat()
            self._last_error = summary.get("error")
            self._last_summary = summary
            self._watched = summary.get("watched", 0)
        return summary

    # -- background loop ---------------------------------------------------
    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="monkeybot-self-heal-auto", daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, timeout))

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        if self._stop.wait(self.initial_delay_seconds):
            return
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # the loop must survive any single cycle
                with self._lock:
                    self._last_error = f"cycle failed: {type(exc).__name__}: {str(exc)[:200]}"
            self._stop.wait(self.interval_seconds)

    def status(self) -> dict[str, Any]:
        with self._lock:
            episodes = {
                serial: {
                    "attempts_in_window": len(ep["attempts"]),
                    "failures": ep["failures"],
                    "suppressed_state": ep["suppressed_state"],
                    "last_action": ep["last_action"],
                    "last_success": ep["last_success"],
                    "last_at": ep["last_at"],
                }
                for serial, ep in self._episodes.items()
                if ep["last_action"] is not None or ep["suppressed_state"] is not None
            }
            return {
                "enabled": True,
                "running": self.running,
                "interval_seconds": self.interval_seconds,
                "watched_targets": self._watched,
                "last_cycle_at": self._last_cycle_at,
                "last_error": self._last_error,
                "last_summary": self._last_summary,
                "episodes": episodes,
            }


def auto_heal_enabled() -> bool:
    return os.getenv("MONKEY_BOT_SELF_HEAL_AUTO", "1").strip().lower() not in {
        "0", "false", "off", "no",
    }


def auto_heal_interval() -> float:
    try:
        return float(os.getenv("MONKEY_BOT_SELF_HEAL_INTERVAL_SECONDS", "60"))
    except (TypeError, ValueError):
        return 60.0
