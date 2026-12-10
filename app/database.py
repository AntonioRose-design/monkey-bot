"""SQLite persistence for Monkey Bot's core registry."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path('./data/monkey-bot.sqlite3')

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS accounts (
 id TEXT PRIMARY KEY, label TEXT NOT NULL, game_server TEXT,
 account_reference TEXT, status TEXT NOT NULL DEFAULT 'active'
 CHECK(status IN ('active','paused','archived')),
 notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS android_instances (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT, region TEXT,
 status TEXT NOT NULL DEFAULT 'planned'
 CHECK(status IN ('planned','provisioning','online','offline','error')),
 endpoint TEXT, host_id TEXT REFERENCES compute_hosts(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 last_seen_at TEXT, heartbeat_token_hash TEXT, runtime_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS compute_hosts (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, platform TEXT, architecture TEXT,
 provider TEXT, region TEXT, status TEXT NOT NULL DEFAULT 'planned'
 CHECK(status IN ('planned','ready','offline','error')),
 capacity_slots INTEGER NOT NULL DEFAULT 0 CHECK(capacity_slots >= 0),
 active_guests INTEGER NOT NULL DEFAULT 0 CHECK(active_guests >= 0),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 last_seen_at TEXT, heartbeat_token_hash TEXT
);
CREATE TABLE IF NOT EXISTS assignments (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 assigned_at TEXT NOT NULL, released_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_assignment_per_account
 ON assignments(account_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_active_assignment_per_instance
 ON assignments(instance_id) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS assignments_history ON assignments(account_id, assigned_at DESC);
CREATE TABLE IF NOT EXISTS account_activity (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 activity_type TEXT NOT NULL CHECK(activity_type IN ('stamina','rally','event_points','upgrade','note')),
 amount REAL,
 details TEXT,
 occurred_at TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS account_activity_recent
 ON account_activity(account_id, occurred_at DESC);
"""

def database_path() -> Path:
    return Path(os.environ.get('MONKEY_BOT_DB', str(DEFAULT_DB_PATH))).expanduser()

@contextmanager
def connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a configured connection and always close its file handle.

    sqlite3.Connection's native context manager commits or rolls back, but does
    not close the connection. Explicit closure is important on Windows, where
    an open SQLite handle prevents TemporaryDirectory cleanup and file rotation.
    """
    path = Path(db_path) if db_path is not None else database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys = ON')
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

def initialize_database(db_path: str | Path | None = None) -> None:
    with connect(db_path) as connection:
        connection.executescript(SCHEMA)
        # Additive migration for databases created before instance heartbeats existed.
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(android_instances)')}
        if 'last_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN last_seen_at TEXT')
        if 'heartbeat_token_hash' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN heartbeat_token_hash TEXT')
        if 'runtime_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN runtime_seen_at TEXT')
        if 'host_id' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN host_id TEXT REFERENCES compute_hosts(id)')
