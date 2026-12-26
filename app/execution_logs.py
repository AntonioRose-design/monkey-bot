"""Bounded SQLite-backed execution log ring buffer for live operations telemetry."""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Literal

from .database import connect, database_path
from .diagnostics import redact_text
from .log_files import write_execution_log

LogLevel = Literal["INFO", "SUCCESS", "WARN", "ERROR"]
RING_LIMIT = 2000
def normalize_log_level(level: object) -> LogLevel:
    """Coerce caller-specific levels into the four SQLite-supported values."""
    value = str(level or "INFO").strip().upper()
    if value == "WARNING":
        return "WARN"
    if value in {"INFO", "SUCCESS", "WARN", "ERROR"}:
        return value  # type: ignore[return-value]
    # DEBUG and unknown variants are informational telemetry, never run failures.
    return "INFO"


def _safe_message(value: str) -> str:
    # Same redaction as diagnostics/log files: bearer tokens, labelled
    # secrets, license keys, and home-directory usernames never persist.
    text = redact_text(str(value or "").strip(), limit=1000).strip()
    return text or "Execution event"


_lock = threading.RLock()
_ring: deque[dict] = deque(maxlen=RING_LIMIT)
_loaded_path: str | None = None


def _ensure_loaded_locked() -> None:
    global _loaded_path
    key = str(database_path().expanduser().resolve())
    if _loaded_path == key:
        return
    _ring.clear()
    with connect() as db:
        # Telemetry must never fail a routine on a fresh/uninitialized DB
        # (e.g. donation success logged before initialize_database ran).
        db.execute(
            """CREATE TABLE IF NOT EXISTS execution_logs (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 timestamp TEXT NOT NULL,
                 instance_id TEXT,
                 instance_name TEXT,
                 routine TEXT NOT NULL,
                 level TEXT NOT NULL CHECK(level IN ('INFO','SUCCESS','WARN','ERROR')),
                 message TEXT NOT NULL
               )"""
        )
        rows = db.execute(
            """SELECT id,timestamp,instance_id,instance_name,routine,level,message
               FROM execution_logs ORDER BY id DESC LIMIT ?""",
            (RING_LIMIT,),
        ).fetchall()
    for row in reversed(rows):
        _ring.append(dict(row))
    _loaded_path = key


def record_execution_log(
    instance_id: str | None,
    routine: str,
    level: LogLevel,
    message: str,
    instance_name: str | None = None,
) -> dict:
    """Persist an event and update the process-local ring in one serialized write."""
    routine_value = str(routine or "Host").strip()[:80] or "Host"
    message_value = _safe_message(message)
    level_value = normalize_log_level(level)
    timestamp = datetime.now(timezone.utc).isoformat()
    with _lock:
        _ensure_loaded_locked()
        with connect() as db:
            if instance_id and not instance_name:
                try:
                    row = db.execute("SELECT name FROM android_instances WHERE id=?", (instance_id,)).fetchone()
                except Exception:
                    row = None  # uninitialized DB: name lookup is optional
                instance_name = row["name"] if row else None
            cursor = db.execute(
                """INSERT INTO execution_logs
                   (timestamp,instance_id,instance_name,routine,level,message)
                   VALUES(?,?,?,?,?,?)""",
                (timestamp, instance_id, str(instance_name or "")[:80] or None,
                 routine_value, level_value, message_value),
            )
            entry_id = cursor.lastrowid
            db.execute(
                """DELETE FROM execution_logs
                   WHERE id NOT IN (
                     SELECT id FROM execution_logs ORDER BY id DESC LIMIT ?
                   )""",
                (RING_LIMIT,),
            )
        entry = {
            "id": entry_id,
            "timestamp": timestamp,
            "instance_id": instance_id,
            "instance_name": str(instance_name or "")[:80] or None,
            "routine": routine_value,
            "level": level_value,
            "message": message_value,
        }
        _ring.append(entry)
        # Mirror to the rotating structured log file (never raises), so
        # the trail survives even when SQLite/the app will not open.
        write_execution_log(entry)
        return dict(entry)


def get_execution_logs(
    instance_id: str | None = None,
    level: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Read SQLite's newest matching events and refresh this process's ring cache."""
    global _loaded_path
    bounded_limit = max(1, min(int(limit), 500))
    with _lock:
        _ensure_loaded_locked()
        clauses = []
        values: list[object] = []
        if instance_id:
            clauses.append("instance_id=?")
            values.append(instance_id)
        if level:
            clauses.append("level=?")
            values.append(level.upper())
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with connect() as db:
            rows = db.execute(
                """SELECT id,timestamp,instance_id,instance_name,routine,level,message
                   FROM execution_logs""" + where + " ORDER BY id DESC LIMIT ?",
                (*values, bounded_limit),
            ).fetchall()
            recent = db.execute(
                """SELECT id,timestamp,instance_id,instance_name,routine,level,message
                   FROM execution_logs ORDER BY id DESC LIMIT ?""",
                (RING_LIMIT,),
            ).fetchall()
        _ring.clear()
        for row in reversed(recent):
            _ring.append(dict(row))
        _loaded_path = str(database_path().expanduser().resolve())
        return [dict(row) for row in reversed(rows)]


def clear_execution_logs() -> int:
    """Clear both persistent storage and the current process's in-memory ring."""
    global _loaded_path
    with _lock:
        with connect() as db:
            count = db.execute("SELECT COUNT(*) FROM execution_logs").fetchone()[0]
            db.execute("DELETE FROM execution_logs")
        _ring.clear()
        _loaded_path = str(database_path().expanduser().resolve())
        return int(count)
