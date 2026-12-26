"""Rotating, structured, secret-redacted MonkeyBot log files.

Execution events already live in SQLite (bounded ring, shown in the UI and
exported in the diagnostics bundle), but a database is the wrong thing to
hand someone when the app will not start, and the desktop launchers wrote
unbounded plain-text logs.  This module is the one file-logging setup for
every entry point (API, Windows/Linux/Universe desktop):

* one JSON object per line (timestamp, level, logger, message, source,
  pid/thread, plus structured execution fields when present);
* size rotation with a bounded number of backups, so logs can never eat
  the disk the way an append-forever launcher log can;
* every message, exception, and structured field passes the same
  redaction as the diagnostics bundle (app/diagnostics.py) *before* it
  touches disk -- tokens, passwords, license keys, and home-directory
  usernames never land in a log file;
* logging must never break the bot: configuration or write failures are
  swallowed and reported through ``log_file_status()`` instead.

Configuration (environment, all optional):
``MONKEY_BOT_LOG_DIR``       directory (default: ``<repo>/logs``)
``MONKEY_BOT_LOG_FILES``     ``0``/``off``/``false`` disables file logging
``MONKEY_BOT_LOG_LEVEL``     DEBUG/INFO/WARNING/ERROR (default INFO)
``MONKEY_BOT_LOG_MAX_BYTES`` per-file cap (default 5 MiB, clamped)
``MONKEY_BOT_LOG_BACKUPS``   rotated files kept (default 5, clamped)
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .diagnostics import redact_text, redact_value

LOG_FILENAME = "monkeybot.log"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5
_MIN_MAX_BYTES = 64 * 1024
_MAX_MAX_BYTES = 64 * 1024 * 1024
_MAX_BACKUPS = 20

_lock = threading.RLock()
_configured_path: Path | None = None
_last_error: str | None = None


def _env_flag_disabled() -> bool:
    return os.environ.get("MONKEY_BOT_LOG_FILES", "").strip().lower() in {
        "0", "off", "false", "no",
    }


def default_log_dir() -> Path:
    configured = os.environ.get("MONKEY_BOT_LOG_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[1] / "logs"


def _clamped_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, "").strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _level_value(level: str | int | None) -> int:
    if isinstance(level, int):
        return level
    name = str(level or os.environ.get("MONKEY_BOT_LOG_LEVEL") or "INFO")
    return getattr(logging, name.strip().upper(), logging.INFO)


class StructuredJsonFormatter(logging.Formatter):
    """One redacted JSON object per record; never raises on odd args."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad %-arg must not kill logging
            message = str(record.msg)
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(message, limit=2000),
            "source": f"{record.module}:{record.lineno}",
            "pid": record.process,
            "thread": record.threadName,
        }
        execution = getattr(record, "monkeybot_execution", None)
        if isinstance(execution, dict) and execution:
            payload["execution"] = redact_value(execution)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = redact_text(
                self.formatException(record.exc_info), limit=6000)
        return json.dumps(payload, ensure_ascii=False, default=str)


def _is_our_handler(handler: logging.Handler) -> bool:
    return bool(getattr(handler, "_monkeybot_log_file", False))


def configure_file_logging(
    log_dir: Path | str | None = None,
    *,
    filename: str = LOG_FILENAME,
    level: str | int | None = None,
    max_bytes: int | None = None,
    backup_count: int | None = None,
) -> Path | None:
    """Attach (once) the rotating JSON handler to the root logger.

    Idempotent for the same target: re-configuring with the same path is
    a no-op, a different path replaces our handler (never duplicates it,
    so lines are never written twice).  Returns the log path, or None
    when disabled/unavailable.  Never raises.
    """
    global _configured_path, _last_error
    if _env_flag_disabled():
        return None
    if (log_dir is None and filename == LOG_FILENAME
            and not os.environ.get("MONKEY_BOT_LOG_DIR", "").strip()
            and _configured_path is not None):
        # A launcher already chose the file (e.g. desktop-launcher.log);
        # the API startup default must not steal/duplicate it.
        return _configured_path
    directory = Path(log_dir).expanduser() if log_dir else default_log_dir()
    path = directory / Path(filename).name
    size = max(_MIN_MAX_BYTES, min(
        _MAX_MAX_BYTES,
        int(max_bytes) if max_bytes else _clamped_int(
            "MONKEY_BOT_LOG_MAX_BYTES", DEFAULT_MAX_BYTES,
            _MIN_MAX_BYTES, _MAX_MAX_BYTES)))
    backups = max(0, min(
        _MAX_BACKUPS,
        int(backup_count) if backup_count is not None else _clamped_int(
            "MONKEY_BOT_LOG_BACKUPS", DEFAULT_BACKUP_COUNT, 0, _MAX_BACKUPS)))
    with _lock:
        root = logging.getLogger()
        existing = [h for h in root.handlers if _is_our_handler(h)]
        for handler in existing:
            if (getattr(handler, "_monkeybot_log_path", None) == str(path)
                    and getattr(handler, "maxBytes", None) == size
                    and getattr(handler, "backupCount", None) == backups):
                _configured_path = path
                return path
        try:
            directory.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=size, backupCount=backups,
                encoding="utf-8", delay=False)
        except OSError as exc:
            _last_error = redact_text(exc, limit=300)
            return None
        handler.setFormatter(StructuredJsonFormatter())
        handler.setLevel(_level_value(level))
        handler._monkeybot_log_file = True  # type: ignore[attr-defined]
        handler._monkeybot_log_path = str(path)  # type: ignore[attr-defined]
        for old in existing:
            root.removeHandler(old)
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        root.addHandler(handler)
        # Root defaults to WARNING, which would starve the file of the
        # INFO execution trail; only ever lower it to INFO, never raise.
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        _configured_path = path
        _last_error = None
        return path


def write_execution_log(entry: dict) -> None:
    """Mirror one SQLite execution event into the log file.  Never raises."""
    if _env_flag_disabled():
        return
    try:
        if _configured_path is None:
            configure_file_logging()
        level_name = str(entry.get("level") or "INFO").upper()
        level = {"SUCCESS": logging.INFO, "WARN": logging.WARNING}.get(
            level_name, getattr(logging, level_name, logging.INFO))
        logging.getLogger("monkey_bot.execution").log(
            level,
            "%s: %s", entry.get("routine") or "Host",
            entry.get("message") or "Execution event",
            extra={"monkeybot_execution": {
                "id": entry.get("id"),
                "timestamp": entry.get("timestamp"),
                "instance_id": entry.get("instance_id"),
                "instance_name": entry.get("instance_name"),
                "routine": entry.get("routine"),
                "level": level_name,
            }},
        )
    except Exception:  # noqa: BLE001 - file logging must never fail a routine
        pass


def flush_file_logging() -> None:
    with _lock:
        for handler in logging.getLogger().handlers:
            if _is_our_handler(handler):
                try:
                    handler.flush()
                except Exception:  # noqa: BLE001
                    pass


def log_file_status(log_dir: Path | str | None = None) -> dict:
    """Diagnostics-safe status: file *names* and sizes, never local paths."""
    directory = (Path(log_dir).expanduser() if log_dir
                 else (_configured_path.parent if _configured_path
                       else default_log_dir()))
    files = []
    try:
        candidates = sorted(directory.glob(LOG_FILENAME + "*"))
    except OSError:
        candidates = []
    for candidate in candidates:
        try:
            if candidate.is_file():
                files.append({"name": candidate.name,
                              "bytes": candidate.stat().st_size})
        except OSError:
            continue
    return {
        "enabled": not _env_flag_disabled(),
        "configured": _configured_path is not None,
        "file": LOG_FILENAME,
        "max_bytes": _clamped_int("MONKEY_BOT_LOG_MAX_BYTES",
                                  DEFAULT_MAX_BYTES,
                                  _MIN_MAX_BYTES, _MAX_MAX_BYTES),
        "backup_count": _clamped_int("MONKEY_BOT_LOG_BACKUPS",
                                     DEFAULT_BACKUP_COUNT, 0, _MAX_BACKUPS),
        "files": files,
        "error": _last_error,
    }


def tail_log_records(limit: int = 50,
                     log_dir: Path | str | None = None) -> list[dict]:
    """Newest structured records, re-redacted, for the diagnostics bundle."""
    bounded = max(0, min(int(limit), 200))
    if not bounded:
        return []
    directory = (Path(log_dir).expanduser() if log_dir
                 else (_configured_path.parent if _configured_path
                       else default_log_dir()))
    path = directory / LOG_FILENAME
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records: list[dict] = []
    for line in lines[-bounded * 2:]:
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            records.append(redact_value(parsed))
    return records[-bounded:]
