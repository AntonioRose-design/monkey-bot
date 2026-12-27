"""Deterministic, allowlisted ADB recovery with an append-only-style audit trail.

This module never restarts the global ADB server, replaces host keys, kills
processes, executes shell strings, or connects to non-loopback TCP endpoints.
"""
from __future__ import annotations

import ast
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_DEFAULT_AUDIT_PATH = Path(__file__).resolve().parents[1] / "data" / "self_heal_audit.json"
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_LOOPBACK_RE = re.compile(r"^(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})$")
_MAX_AUDIT_RECORDS = 500
_AUDIT_LOCK = threading.RLock()


def _resolve_adb(explicit: str | None = None) -> str:
    # Canonical binary first, always: a PATH/explicit adb with a
    # different server version kills the canonical shared-port (5037)
    # server on every self-heal probe (60s loop).  An explicit or
    # MONKEY_BOT_ADB_PATH override is honored only when no canonical
    # binary resolves; there is no PATH-only resolution.
    try:
        from .emulator_scanner import find_monkeybot_adb
        canonical = find_monkeybot_adb()
    except Exception:
        canonical = None
    if canonical:
        return canonical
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
    raise FileNotFoundError("No canonical ADB binary resolved. Set MONKEY_BOT_ADB_PATH to the trusted local platform-tools binary.")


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


_SOURCES = {"manual", "auto", "watchdog", "supervisor"}


def record_self_heal_event(
    *,
    source: str,
    serial: str,
    action: str,
    success: bool,
    message: str,
    state: str = "",
    details: str = "",
    instance_id: str | None = None,
    audit_file: str | Path | None = None,
) -> dict[str, Any]:
    """Append one heal record (any source) to the shared self-heal audit."""
    if source not in _SOURCES:
        raise ValueError(f"Unknown self-heal source: {source!r}")
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "serial": str(serial or ""),
        "action": str(action or "unknown"),
        "state": str(state or ""),
        "success": bool(success),
        "duration_ms": 0,
        "message": str(message or "")[:500],
        "details": str(details or "")[:300],
    }
    if instance_id:
        record["instance_id"] = str(instance_id)
    _write_audit(record, _audit_path(audit_file))
    return record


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
    source: str = "manual",
) -> dict[str, Any]:
    """Probe and, only for loopback TCP guests, reconnect one ADB target.

    Unauthorized USB devices and offline non-loopback targets are reported
    for manual authorization/recovery. No global server or host credential
    changes are attempted.
    """
    if source not in _SOURCES:
        raise ValueError(f"Unknown self-heal source: {source!r}")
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
        elif _LOOPBACK_RE.fullmatch(target) and (
            "offline" in (state + " " + details).lower()
            or "not found" in (state + " " + details).lower()
        ):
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
        "source": source,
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


# ---- Tiered repair supervisor ------------------------------------------------

def _safe_child(root: str | Path, candidate: str | Path) -> Path:
    base = Path(root).expanduser().resolve(strict=True)
    value = Path(candidate).expanduser()
    if value.is_symlink():
        raise ValueError("Repair targets cannot be symlinks.")
    resolved = value.resolve()
    if resolved == base or base not in resolved.parents:
        raise ValueError("Repair target must be a child of its configured managed root.")
    return resolved


def cleanup_orphan_qemu_lock(
    lock_path: str | Path,
    *,
    managed_root: str | Path,
    pid_probe: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    """Remove a stale PID/JSON lock only when its process is positively absent."""
    path = _safe_child(managed_root, lock_path)
    if not path.is_file():
        return {"success": True, "action": "lock_absent", "path": str(path)}
    if path.stat().st_size > 4096:
        raise ValueError("QEMU lock file exceeds the 4 KiB safety bound.")
    raw = path.read_text(encoding="utf-8").strip()
    try:
        parsed = json.loads(raw)
        pid = int(parsed.get("pid", 0)) if isinstance(parsed, dict) else int(raw)
    except (ValueError, TypeError, AttributeError):
        return {"success": False, "action": "manual_review", "reason": "lock contents are malformed"}
    if pid < 2:
        return {"success": False, "action": "manual_review", "reason": "lock PID is not valid"}

    def process_exists(value: int) -> bool:
        try:
            os.kill(value, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Lack of permission is not proof that the process is gone.
            return True
        except OSError:
            return True

    exists = (pid_probe or process_exists)(pid)
    if exists:
        return {"success": False, "action": "lock_preserved", "pid": pid,
                "reason": "QEMU process may still be running"}
    path.unlink()
    return {"success": True, "action": "orphan_lock_removed", "pid": pid, "path": str(path)}


def restore_corrupt_json(
    path: str | Path,
    *,
    managed_root: str | Path,
    backup_path: str | Path | None = None,
) -> dict[str, Any]:
    """Restore JSON from a valid sibling backup while preserving the corrupt file."""
    target = _safe_child(managed_root, path)
    backup = _safe_child(managed_root, backup_path or (str(target) + ".bak"))
    if not backup.is_file() or backup.stat().st_size > 8 * 1024 * 1024:
        return {"success": False, "action": "backup_unavailable"}
    try:
        current = json.loads(target.read_text(encoding="utf-8"))
        return {"success": True, "action": "already_valid", "value": current}
    except (OSError, ValueError, TypeError):
        pass
    raw = backup.read_bytes()
    try:
        restored = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError):
        return {"success": False, "action": "backup_invalid"}
    corrupt_copy = Path(str(target) + ".corrupt." + str(int(time.time())))
    temporary = Path(str(target) + ".restore.tmp")
    if target.exists():
        shutil.copy2(target, corrupt_copy)
    try:
        with temporary.open("wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return {"success": True, "action": "json_restored", "path": str(target),
            "preserved_corrupt_copy": str(corrupt_copy) if corrupt_copy.exists() else None,
            "value": restored}


class RecoverySupervisor:
    """Tier-1 deterministic recovery and Tier-2 operator-approved source repair."""

    def __init__(
        self,
        *,
        audit_file: str | Path | None = None,
        managed_root: str | Path | None = None,
        adb_binary: str | None = None,
        runner: Callable[..., Any] = subprocess.run,
    ):
        self.audit_file = _audit_path(audit_file)
        self.managed_root = Path(managed_root or Path.cwd()).expanduser().resolve()
        self.adb_binary = adb_binary
        self.runner = runner

    def _record(self, tier: int, action: str, success: bool, detail: dict[str, Any]) -> None:
        _write_audit({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": "supervisor",
            "tier": tier, "action": action, "success": bool(success),
            "detail": detail,
        }, self.audit_file)

    def recover(self, context: dict[str, Any]) -> dict[str, Any]:
        """Run exactly one named Tier-1 playbook. Unknown playbooks do nothing."""
        if not isinstance(context, dict):
            raise TypeError("Recovery context must be an object.")
        kind = str(context.get("playbook") or "")
        try:
            if kind == "adb_reconnect":
                result = repair_adb_target(
                    str(context.get("serial") or ""),
                    adb_binary=self.adb_binary, audit_file=self.audit_file,
                    runner=self.runner, source="supervisor",
                )
                success = bool(result.get("success"))
            elif kind == "vision_anchor_rescan":
                callback = context.get("rescanner")
                if not callable(callback):
                    raise ValueError("Vision anchor rescan requires an injected safe rescanner callback.")
                result = callback(str(context.get("instance_id") or ""))
                success = bool(result.get("success", result))
            elif kind == "orphan_qemu_lock":
                result = cleanup_orphan_qemu_lock(
                    str(context.get("lock_path") or ""),
                    managed_root=self.managed_root,
                    pid_probe=context.get("pid_probe"),
                )
                success = bool(result.get("success"))
            elif kind == "restore_json":
                result = restore_corrupt_json(
                    str(context.get("path") or ""),
                    managed_root=self.managed_root,
                    backup_path=context.get("backup_path"),
                )
                success = bool(result.get("success"))
            else:
                result = {"success": False, "action": "no_safe_playbook",
                          "reason": "No Tier-1 playbook matches this failure."}
                success = False
        except Exception as exc:
            result = {"success": False, "action": "repair_error",
                      "error_type": type(exc).__name__, "message": str(exc)[:240]}
            success = False
        self._record(1, kind or "unknown", success, result)
        return result

    def stage_patch(
        self,
        source_path: str | Path,
        candidate_source: str,
        *,
        test_command: list[str],
        module_name: str | None = None,
        approved: bool = False,
        timeout_seconds: int = 120,
    ) -> dict[str, Any]:
        """AST-parse and test a candidate in a disposable tree before any apply.

        The test run is process-isolated and uses a temporary copy, but it is not
        an OS security sandbox. Source application requires explicit approval.
        """
        if not isinstance(test_command, list) or not test_command or not all(
            isinstance(part, str) and part and "\x00" not in part for part in test_command
        ):
            raise ValueError("Patch tests must be a non-empty argument array; shell strings are forbidden.")
        if not 5 <= int(timeout_seconds) <= 600:
            raise ValueError("Patch test timeout must be between 5 and 600 seconds.")
        target = _safe_child(self.managed_root, source_path)
        if target.suffix != ".py" or not target.is_file():
            raise ValueError("Only an existing Python source file beneath the managed root can be patched.")
        if len(candidate_source.encode("utf-8")) > 1024 * 1024:
            raise ValueError("Patch candidate exceeds the 1 MiB source bound.")
        try:
            ast.parse(candidate_source, filename=str(target))
            compile(candidate_source, str(target), "exec")
        except (SyntaxError, ValueError) as exc:
            self._record(2, "candidate_ast_rejected", False, {"path": str(target), "error": str(exc)[:240]})
            return {"success": False, "stage": "ast_rejected", "error": str(exc)[:240]}

        with tempfile.TemporaryDirectory(prefix="monkeybot-repair-") as folder:
            staging_root = Path(folder) / "repo"
            shutil.copytree(
                self.managed_root, staging_root,
                ignore=shutil.ignore_patterns(
                    ".git", ".venv", "venv", "node_modules", "__pycache__",
                    "*.sqlite3", "*.db", "dist", "build",
                ),
            )
            staged_target = staging_root / target.relative_to(self.managed_root)
            staged_target.parent.mkdir(parents=True, exist_ok=True)
            staged_target.write_text(candidate_source, encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(staging_root) + os.pathsep + env.get("PYTHONPATH", "")
            try:
                result = subprocess.run(
                    test_command, cwd=staging_root, env=env,
                    capture_output=True, text=True, timeout=timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                detail = {"path": str(target), "error_type": type(exc).__name__,
                          "message": str(exc)[:240]}
                self._record(2, "candidate_test_error", False, detail)
                return {"success": False, "stage": "test_error", **detail}
            if result.returncode != 0:
                detail = {"path": str(target), "returncode": result.returncode,
                          "stdout_tail": (result.stdout or "")[-1200:],
                          "stderr_tail": (result.stderr or "")[-1200:]}
                self._record(2, "candidate_test_failed", False, detail)
                return {"success": False, "stage": "tests_failed", **detail}

        if not approved:
            detail = {"path": str(target), "tests": test_command,
                      "message": "Candidate passed in a temporary copy; explicit operator approval is required to apply."}
            self._record(2, "candidate_ready_for_review", True, detail)
            return {"success": True, "stage": "approval_required", **detail}

        backup = Path(str(target) + ".repair-backup." + str(int(time.time())))
        temporary = Path(str(target) + ".repair.tmp")
        shutil.copy2(target, backup)
        try:
            temporary.write_text(candidate_source, encoding="utf-8")
            os.replace(temporary, target)
            if module_name:
                if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module_name):
                    raise ValueError("module_name must be a dotted Python import name.")
                importlib.invalidate_caches()
                module = sys.modules.get(module_name)
                if module is not None:
                    importlib.reload(module)
        except Exception as exc:
            shutil.copy2(backup, temporary)
            os.replace(temporary, target)
            if module_name and module_name in sys.modules:
                try:
                    importlib.invalidate_caches()
                    importlib.reload(sys.modules[module_name])
                except Exception:
                    pass
            detail = {"path": str(target), "backup": str(backup),
                      "error_type": type(exc).__name__, "message": str(exc)[:240]}
            self._record(3, "patch_rollback", True, detail)
            return {"success": False, "stage": "rolled_back", **detail}
        finally:
            temporary.unlink(missing_ok=True)
        detail = {"path": str(target), "backup": str(backup), "tests": test_command}
        self._record(2, "approved_patch_applied", True, detail)
        return {"success": True, "stage": "applied", **detail}

    def rollback_patch(
        self, source_path: str | Path, backup_path: str | Path, *,
        approved: bool = False, module_name: str | None = None,
    ) -> dict[str, Any]:
        """Tier-3 rollback requires an explicit operator approval flag."""
        if not approved:
            return {"success": False, "stage": "approval_required"}
        target = _safe_child(self.managed_root, source_path)
        backup = _safe_child(self.managed_root, backup_path)
        if not backup.is_file() or ".repair-backup." not in backup.name:
            raise ValueError("Rollback source must be a recorded repair backup.")
        temporary = Path(str(target) + ".rollback.tmp")
        current_backup = Path(str(target) + ".pre-rollback." + str(int(time.time())))
        shutil.copy2(target, current_backup)
        try:
            shutil.copy2(backup, temporary)
            os.replace(temporary, target)
            if module_name and module_name in sys.modules:
                importlib.invalidate_caches()
                importlib.reload(sys.modules[module_name])
        except Exception:
            shutil.copy2(current_backup, temporary)
            os.replace(temporary, target)
            if module_name and module_name in sys.modules:
                try:
                    importlib.invalidate_caches()
                    importlib.reload(sys.modules[module_name])
                except Exception:
                    pass
            self._record(3, "manual_rollback_failed", False, {"path": str(target)})
            raise
        finally:
            temporary.unlink(missing_ok=True)
        detail = {"path": str(target), "backup": str(backup),
                  "pre_rollback_backup": str(current_backup)}
        self._record(3, "manual_rollback_complete", True, detail)
        return {"success": True, **detail}


_DEFAULT_SUPERVISOR = RecoverySupervisor()


def auto_heal(
    *,
    supervisor: RecoverySupervisor | None = None,
    context_factory: Callable[..., dict[str, Any]] | None = None,
):
    """Retry a failed operation once only after its named Tier-1 playbook succeeds."""
    active_supervisor = supervisor or _DEFAULT_SUPERVISOR

    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except Exception:
                context = context_factory(*args, **kwargs) if context_factory else {}
                result = active_supervisor.recover(context)
                if result.get("success"):
                    return function(*args, **kwargs)
                raise
        return wrapped
    return decorate
