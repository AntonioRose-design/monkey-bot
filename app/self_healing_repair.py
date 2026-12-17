"""Deterministic, allowlisted ADB recovery with an append-only-style audit trail.

This module never restarts the global ADB server, replaces host keys, kills
processes, executes shell strings, or connects to non-loopback TCP endpoints.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_DEFAULT_AUDIT_PATH = Path(__file__).resolve().parents[1] / "data" / "self_heal_audit.json"
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_LOOPBACK_RE = re.compile(r"^(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})$")
_MAX_AUDIT_RECORDS = 500
_AUDIT_LOCK = threading.RLock()


def _resolve_adb(explicit: str | None = None) -> str:
    configured = (explicit or os.getenv("MONKEY_BOT_ADB_PATH") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        located = shutil.which(configured)
        if located:
            return located
        # A bare executable name is also a valid subprocess target; the OS
        # will resolve it at execution time, and the failure is audited.
        if candidate.parent == Path("."):
            return configured
        raise FileNotFoundError("Configured ADB binary was not found. Check MONKEY_BOT_ADB_PATH.")
    located = shutil.which("adb") or shutil.which("adb.exe")
    if located:
        return located
    raise FileNotFoundError("ADB is not available on PATH. Set MONKEY_BOT_ADB_PATH to the trusted local platform-tools binary.")


def _valid_serial(serial: str) -> str:
    value = str(serial or "").strip()
    if not _SERIAL_RE.fullmatch(value) or value.startswith("-"):
        raise ValueError("A valid ADB serial or loopback host:port is required.")
    match = _LOOPBACK_RE.fullmatch(value)
    if match and int(match.group(1)) > 65535:
        raise ValueError("The ADB TCP port must be between 1 and 65535.")
    return value


def _run(args: list[str], *, runner: Callable[..., Any], timeout: float = 8.0):
    # Argument arrays only: never invoke a shell or interpolate user input.
    return runner(args, capture_output=True, text=True, timeout=timeout, check=False)


def _audit_path(explicit: str | Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    configured = os.getenv("MONKEY_BOT_SELF_HEAL_AUDIT", "").strip()
    return Path(configured).expanduser() if configured else _DEFAULT_AUDIT_PATH


def _read_audit(path: Path) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        records = parsed.get("records", []) if isinstance(parsed, dict) else []
        return [item for item in records if isinstance(item, dict)][-_MAX_AUDIT_RECORDS:]
    except (OSError, ValueError, TypeError):
        return []


def _write_audit(record: dict[str, Any], path: Path) -> None:
    with _AUDIT_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        records = _read_audit(path)
        records.append(record)
        payload = {"schema": 1, "records": records[-_MAX_AUDIT_RECORDS:]}
        temp = Path(str(path) + ".tmp")
        temp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp, path)


def read_self_heal_audit(limit: int = 50, *, audit_file: str | Path | None = None) -> list[dict[str, Any]]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Audit limit must be between 1 and 100.")
    with _AUDIT_LOCK:
        return list(reversed(_read_audit(_audit_path(audit_file))[-limit:]))


def repair_adb_target(
    serial: str,
    *,
    adb_binary: str | None = None,
    audit_file: str | Path | None = None,
    runner: Callable[..., Any] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Probe and, only for loopback TCP guests, reconnect one ADB target.

    Unauthorized USB devices and offline non-loopback targets are reported
    for manual authorization/recovery. No global server or host credential
    changes are attempted.
    """
    target = _valid_serial(serial)
    if not 0.1 <= float(wait_seconds) <= 30.0:
        raise ValueError("ADB recovery wait must be between 0.1 and 30 seconds.")
    adb = _resolve_adb(adb_binary)
    started = time.monotonic()
    action = "probe"
    success = False
    state = "unknown"
    message = ""
    details = ""

    def command(*parts: str, timeout: float = 8.0):
        return _run([adb, *parts], runner=runner, timeout=timeout)

    try:
        initial = command("-s", target, "get-state", timeout=5)
        state = (getattr(initial, "stdout", "") or "").strip().lower()
        details = (getattr(initial, "stderr", "") or "").strip()[:300]
        if getattr(initial, "returncode", 1) == 0 and state == "device":
            success, action, message = True, "none", "ADB target is already online; no repair was needed."
        elif "unauthorized" in (state + " " + details).lower():
            action = "manual_authorization_required"
            message = "ADB reports this target as unauthorized. Confirm the Android debugging authorization prompt on the device."
        elif "offline" in (state + " " + details).lower() and _LOOPBACK_RE.fullmatch(target):
            action = "reconnect_loopback"
            connected = command("connect", target, timeout=8)
            connect_text = ((getattr(connected, "stdout", "") or "") + " " +
                            (getattr(connected, "stderr", "") or "")).strip()[:300]
            deadline = time.monotonic() + float(wait_seconds)
            while time.monotonic() < deadline:
                waited = command("-s", target, "wait-for-device", timeout=min(4.0, max(0.5, deadline-time.monotonic())))
                checked = command("-s", target, "get-state", timeout=5)
                state = (getattr(checked, "stdout", "") or "").strip().lower()
                if getattr(waited, "returncode", 1) == 0 and getattr(checked, "returncode", 1) == 0 and state == "device":
                    success = True
                    break
                sleep(0.25)
            message = ("Loopback ADB target reconnected and verified online."
                       if success else "Loopback reconnect was attempted, but the target did not become ready.")
            details = connect_text
        elif "offline" in (state + " " + details).lower():
            action = "manual_recovery_required"
            message = "Target is offline but is not a loopback TCP guest; no broad ADB reconnect was attempted."
        else:
            action = "no_safe_playbook"
            message = "ADB did not verify this target and no safe targeted repair playbook matched."
    except (OSError, subprocess.SubprocessError) as exc:
        action = "repair_error"
        message = "ADB recovery failed safely: " + str(exc)[:240]
        details = type(exc).__name__

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "serial": target,
        "action": action,
        "state": state,
        "success": bool(success),
        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
        "message": message,
        "details": details,
    }
    _write_audit(record, _audit_path(audit_file))
    return record
