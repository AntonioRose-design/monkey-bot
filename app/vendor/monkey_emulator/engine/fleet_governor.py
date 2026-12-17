"""Hardware-aware QEMU guest suspension/resumption with hysteresis.

The governor never kills QEMU or changes guest disks. It uses QMP stop/cont
to suspend/resume managed guests. Missing telemetry, missing QMP or a QMP
failure is a no-op for that guest. By default it is opt-in via CLI/service
configuration, so a normal runtime start never unexpectedly pauses a user.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

from engine import ant_legion_runtime as runtime
from engine.ghost_runtime import QMPError, set_guest_paused


class FleetGovernor:
    def __init__(
        self,
        *,
        cpu_high: float = 85.0,
        cpu_low: float = 70.0,
        memory_high: float = 90.0,
        memory_low: float = 82.0,
        interval_seconds: float = 20.0,
        metrics_provider: Callable[[], dict[str, float | int | None]] | None = None,
        instances_provider: Callable[[], list[dict[str, Any]]] | None = None,
        pause_guest: Callable[[str, bool], dict[str, Any]] | None = None,
    ):
        if not (0 < cpu_low < cpu_high <= 100):
            raise ValueError("CPU thresholds must satisfy 0 < low < high <= 100.")
        if not (0 < memory_low < memory_high <= 100):
            raise ValueError("Memory thresholds must satisfy 0 < low < high <= 100.")
        if not 5 <= float(interval_seconds) <= 300:
            raise ValueError("Governor interval must be between 5 and 300 seconds.")
        self.cpu_high, self.cpu_low = float(cpu_high), float(cpu_low)
        self.memory_high, self.memory_low = float(memory_high), float(memory_low)
        self.interval_seconds = float(interval_seconds)
        self.metrics_provider = metrics_provider or self._host_metrics
        self.instances_provider = instances_provider or runtime.list_instances
        self.pause_guest = pause_guest or set_guest_paused
        self._stop = threading.Event()

    @staticmethod
    def _host_metrics() -> dict[str, float | int | None]:
        try:
            import psutil
            cpu = float(psutil.cpu_percent(interval=0.2))
            memory = float(psutil.virtual_memory().percent)
            available_mb = int(psutil.virtual_memory().available // (1024 * 1024))
            return {"cpu_percent": cpu, "memory_percent": memory,
                    "available_memory_mb": available_mb}
        except (ImportError, OSError, RuntimeError, AttributeError, ValueError):
            return {"cpu_percent": None, "memory_percent": None,
                    "available_memory_mb": None}

    def tick(self) -> dict[str, Any]:
        metrics = self.metrics_provider()
        cpu = metrics.get("cpu_percent") if isinstance(metrics, dict) else None
        memory = metrics.get("memory_percent") if isinstance(metrics, dict) else None
        if not isinstance(cpu, (float, int)) or not isinstance(memory, (float, int)):
            return {"action": "no_change", "reason": "host telemetry unavailable",
                    "metrics": metrics if isinstance(metrics, dict) else {}}
        rows = [item for item in self.instances_provider()
                if isinstance(item, dict) and item.get("running") and item.get("qmp_port")]
        suspended = [item for item in self.instances_provider()
                     if isinstance(item, dict) and item.get("suspended_by_governor")]
        high = float(cpu) >= self.cpu_high or float(memory) >= self.memory_high
        low = float(cpu) <= self.cpu_low and float(memory) <= self.memory_low

        if high and rows:
            # Larger fleet_priority means more important. Pause the lowest
            # priority, then largest current RAM guest first.
            candidates = sorted(
                rows,
                key=lambda item: (
                    int(item.get("fleet_priority", 50)),
                    -float(item.get("ram_mb") or 0),
                    int(item.get("started_at") or 0),
                ),
            )
            for item in candidates:
                instance_id = str(item.get("id") or "")
                if not instance_id or item.get("suspended_by_governor"):
                    continue
                try:
                    result = self.pause_guest(instance_id, True)
                    return {
                        "action": "suspended", "instance_id": instance_id,
                        "reason": "host pressure reached high threshold",
                        "metrics": metrics, "result": result,
                    }
                except (OSError, RuntimeError, ValueError, QMPError) as exc:
                    return {
                        "action": "no_change", "instance_id": instance_id,
                        "reason": "QMP pause failed safely: " + type(exc).__name__,
                        "metrics": metrics,
                    }
            return {"action": "no_change", "reason": "no eligible managed QMP guest",
                    "metrics": metrics}

        if low and suspended:
            # Resume the most important governor-suspended guest first. Manual
            # pauses are not marked suspended_by_governor and are never resumed.
            candidates = sorted(
                suspended,
                key=lambda item: (-int(item.get("fleet_priority", 50)),
                                  int(item.get("governor_suspended_at") or 0)),
            )
            for item in candidates:
                instance_id = str(item.get("id") or "")
                if not instance_id:
                    continue
                try:
                    result = self.pause_guest(instance_id, False)
                    return {
                        "action": "resumed", "instance_id": instance_id,
                        "reason": "host pressure returned below low thresholds",
                        "metrics": metrics, "result": result,
                    }
                except (OSError, RuntimeError, ValueError, QMPError) as exc:
                    return {
                        "action": "no_change", "instance_id": instance_id,
                        "reason": "QMP resume failed safely: " + type(exc).__name__,
                        "metrics": metrics,
                    }

        return {"action": "no_change", "reason": "hysteresis band or no governor-suspended guest",
                "metrics": metrics}

    def run_forever(self) -> None:
        """Run until interrupted; intended for an operator-managed service."""
        if os.getenv("MONKEY_EMULATOR_AUTO_GOVERNOR", "").strip().lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Set MONKEY_EMULATOR_AUTO_GOVERNOR=1 to explicitly enable automatic guest suspension.")
        self._stop.clear()
        while not self._stop.wait(self.interval_seconds):
            self.tick()

    def stop(self) -> None:
        self._stop.set()


__all__ = ["FleetGovernor"]
