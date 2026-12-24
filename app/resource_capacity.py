"""Conservative host-resource admission control for large local emulator queues.

A requested queue size is never treated as available physical capacity. The
scheduler admits new workers only while the host has a CPU and RAM budget.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

DEFAULT_RESERVED_MEMORY_MB = 2048
DEFAULT_MEMORY_PER_SLOT_MB = 1536
DEFAULT_CPU_DIVISOR = 2


def _positive_setting(name: str, default: int, *, maximum: int = 1_000_000) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number.") from exc
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} must be between 1 and {maximum}.")
    return value


def host_resources() -> dict[str, int | None]:
    """Return a fresh, best-effort host CPU/RAM snapshot without side effects."""
    logical_cpus = os.cpu_count() or 1
    available_memory_mb: int | None = None
    try:
        import psutil
        logical_cpus = psutil.cpu_count(logical=True) or logical_cpus
        available_memory_mb = int(psutil.virtual_memory().available // (1024 * 1024))
    except (ImportError, OSError, RuntimeError):
        # Linux/ChromeOS fallback when psutil is unavailable.
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            try:
                values = {}
                for line in meminfo.read_text(encoding="ascii").splitlines():
                    key, raw = line.split(":", 1)
                    values[key] = int(raw.strip().split()[0])
                available_memory_mb = values.get("MemAvailable", 0) // 1024
            except (OSError, ValueError, IndexError):
                available_memory_mb = None
    return {"logical_cpus": max(1, int(logical_cpus)),
            "available_memory_mb": available_memory_mb}


def plan_rotation_capacity(
    requested: int,
    resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate safe active concurrency from current CPU and available RAM.

    Defaults reserve 2 GiB for the host, budget 1.5 GiB per guest, and allow
    one active slot per two logical CPUs. Operators can tune those estimates
    for their emulator profile using environment variables. The selected
    queue can be much larger than the active pool; excess slots stay queued.
    """
    if type(requested) is not int or requested < 1:
        raise ValueError("Requested concurrency must be a positive whole number.")
    snapshot = resources if resources is not None else host_resources()
    try:
        cpus = int(snapshot.get("logical_cpus") or 0)
        available = int(snapshot.get("available_memory_mb") or 0)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Host CPU/RAM telemetry is unavailable; rotation admission is paused.") from exc
    if cpus < 1 or available < 1:
        raise RuntimeError("Host CPU/RAM telemetry is unavailable; rotation admission is paused.")

    reserved = _positive_setting("MONKEY_BOT_ROTATION_RESERVED_MEMORY_MB", DEFAULT_RESERVED_MEMORY_MB)
    per_slot = _positive_setting("MONKEY_BOT_ROTATION_SLOT_MEMORY_MB", DEFAULT_MEMORY_PER_SLOT_MB)
    cpu_divisor = _positive_setting("MONKEY_BOT_ROTATION_CPU_DIVISOR", DEFAULT_CPU_DIVISOR, maximum=64)
    cpu_budget = max(1, cpus // cpu_divisor)
    memory_budget = max(0, (available - reserved) // per_slot)
    # Minimum-one admission: the 2 GiB host reserve must never silently
    # deadlock an explicitly requested queue at zero slots forever (the
    # 2026-12-24 live failure: 3,122 MB available admitted 0, so no
    # LDPlayer ever launched). If one guest's budget physically fits in
    # available RAM, admit exactly one and say so; concurrency above one
    # still requires the full reserve. Below one guest, admit none.
    minimum_one = memory_budget == 0 and available >= per_slot
    if minimum_one:
        memory_budget = 1
    effective = min(requested, cpu_budget, memory_budget)
    limits = []
    if cpu_budget < requested:
        limits.append("cpu")
    if memory_budget < requested:
        limits.append("memory")
    return {
        "requested_concurrency": requested,
        "effective_concurrency": int(effective),
        "logical_cpus": cpus,
        "available_memory_mb": available,
        "reserved_memory_mb": reserved,
        "estimated_memory_per_slot_mb": per_slot,
        "cpu_divisor": cpu_divisor,
        "cpu_capacity": cpu_budget,
        "memory_capacity": memory_budget,
        "limited_by": limits,
        "admitted": effective > 0,
        # Named code so a queued-but-not-running slot is never a silent
        # generic "queued": budget 0 means NOT running, waiting on host.
        "failure_code": None if effective > 0 else "host_budget_zero",
        "minimum_one_admitted": bool(minimum_one and effective == 1),
        "message": (
            "Host RAM is tight: admitting 1 slot (reserve waived for the "
            "first guest only). Close other apps for more concurrency."
            if minimum_one and effective == 1 else
            "Not enough free RAM for even one guest; close other apps, "
            "then the queue will start automatically."
            if effective == 0 else ""
        ),
    }
