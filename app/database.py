"""SQLite persistence for Monkey Bot's core registry."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path('./data/monkey-bot.sqlite3')

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS membership_licenses (
 license_id TEXT PRIMARY KEY, license_key_hash TEXT NOT NULL UNIQUE,
 tier TEXT NOT NULL CHECK(tier IN ('STANDARD','ELITE','LEGENDARY_VIP')),
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked','expired')),
 activated_at TEXT NOT NULL, expires_at TEXT, promo_code TEXT, metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS membership_interest (
 interest_id TEXT PRIMARY KEY, tier TEXT NOT NULL
  CHECK(tier IN ('STANDARD','ELITE','LEGENDARY_VIP')),
 contact TEXT, founding_offer_code TEXT,
 created_at TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'local_ui'
);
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
 last_seen_at TEXT, heartbeat_token_hash TEXT, runtime_seen_at TEXT,
 discovery_key TEXT, emulator_engine TEXT, emulator_index INTEGER,
 adb_port INTEGER, emulator_state TEXT, console_path TEXT, characters_scanned_at TEXT,
 bot_enabled INTEGER NOT NULL DEFAULT 0 CHECK(bot_enabled IN (0,1)),
 explicitly_linked INTEGER NOT NULL DEFAULT 0 CHECK(explicitly_linked IN (0,1))
);
CREATE TABLE IF NOT EXISTS instance_characters (
 id TEXT PRIMARY KEY,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 sort_order INTEGER NOT NULL,
 game_state TEXT NOT NULL,
 character_name TEXT NOT NULL,
 queen_level INTEGER,
 server_number INTEGER,
 alliance_tag TEXT,
 is_active INTEGER NOT NULL DEFAULT 0 CHECK(is_active IN (0,1)),
 include_in_rotation INTEGER NOT NULL DEFAULT 1 CHECK(include_in_rotation IN (0,1)),
 discovered_at TEXT NOT NULL,
 scanned_at TEXT,
 updated_at TEXT NOT NULL,
 UNIQUE(instance_id,game_state,character_name)
);
CREATE INDEX IF NOT EXISTS ix_instance_characters_order
 ON instance_characters(instance_id,sort_order);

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

CREATE TABLE IF NOT EXISTS nest_routine_profiles (
 nest_id TEXT NOT NULL, routine_key TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
 sub_options_json TEXT NOT NULL DEFAULT '{}',
 cooldown_hours INTEGER NOT NULL DEFAULT 24 CHECK(cooldown_hours BETWEEN 0 AND 720),
 last_run_at TEXT, last_status TEXT, updated_at TEXT NOT NULL,
 PRIMARY KEY(nest_id,routine_key)
);
CREATE TABLE IF NOT EXISTS nest_execution_rules (
 nest_id TEXT PRIMARY KEY,
 execution_rules_json TEXT NOT NULL DEFAULT '{}',
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nest_execution_rules (
 nest_id TEXT PRIMARY KEY,
 execution_rules_json TEXT NOT NULL DEFAULT '{}',
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nest_routine_orders (
 nest_id TEXT PRIMARY KEY,
 routine_order_json TEXT NOT NULL DEFAULT '[]',
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_tasks (
 id TEXT PRIMARY KEY, nest_id TEXT NOT NULL, routine_key TEXT NOT NULL,
 instance_id TEXT REFERENCES android_instances(id) ON DELETE SET NULL,
 status TEXT NOT NULL DEFAULT 'queued'
 CHECK(status IN ('queued','claimed','running','completed','failed','blocked','cancelled')),
 payload_json TEXT NOT NULL DEFAULT '{}',
 attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
 max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts BETWEEN 1 AND 10),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, available_at TEXT NOT NULL,
 claimed_by TEXT, claimed_at TEXT, lease_expires_at TEXT, completed_at TEXT, last_error TEXT
);
CREATE INDEX IF NOT EXISTS automation_tasks_queue ON automation_tasks(status,available_at,created_at);
CREATE INDEX IF NOT EXISTS automation_tasks_nest ON automation_tasks(nest_id,routine_key,created_at DESC);
CREATE TABLE IF NOT EXISTS instance_routine_status (
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 routine_key TEXT NOT NULL,
 nest_id TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('queued','running','completed','blocked','failed')),
 message TEXT NOT NULL DEFAULT '',
 started_at TEXT,
 finished_at TEXT,
 cooldown_until TEXT,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(instance_id,routine_key)
);
CREATE INDEX IF NOT EXISTS instance_routine_status_updated
 ON instance_routine_status(instance_id,updated_at DESC);
CREATE TABLE IF NOT EXISTS host_metrics (
 host_id TEXT PRIMARY KEY REFERENCES compute_hosts(id) ON DELETE CASCADE,
 cpu_percent REAL CHECK(cpu_percent IS NULL OR (cpu_percent >= 0 AND cpu_percent <= 100)),
 ram_total_mb INTEGER CHECK(ram_total_mb IS NULL OR ram_total_mb >= 0),
 ram_used_mb INTEGER CHECK(ram_used_mb IS NULL OR ram_used_mb >= 0),
 active_ldplayer_slots INTEGER NOT NULL DEFAULT 0 CHECK(active_ldplayer_slots >= 0),
 max_ldplayer_slots INTEGER NOT NULL DEFAULT 0 CHECK(max_ldplayer_slots >= 0),
 active_avd_slots INTEGER NOT NULL DEFAULT 0 CHECK(active_avd_slots >= 0),
 max_avd_slots INTEGER NOT NULL DEFAULT 0 CHECK(max_avd_slots >= 0),
 recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS instance_screen_frames (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 frame BLOB NOT NULL,
 mime_type TEXT NOT NULL CHECK(mime_type IN ('image/jpeg','image/webp')),
 screen_state TEXT NOT NULL, width INTEGER, height INTEGER,
 captured_at TEXT NOT NULL, recognized_at TEXT
);
CREATE TABLE IF NOT EXISTS network_guard_states (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 connected INTEGER NOT NULL CHECK(connected IN (0,1)),
 details TEXT,
 checked_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS network_guard_recent ON network_guard_states(connected,checked_at DESC);
CREATE TABLE IF NOT EXISTS nest_ledger (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 nest_id TEXT NOT NULL,
 food INTEGER,
 leaf INTEGER,
 water INTEGER,
 fungus INTEGER,
 diamonds INTEGER,
 vip_level INTEGER,
 shield_seconds INTEGER,
 daily_quest_points INTEGER,
 daily_quest_total INTEGER NOT NULL DEFAULT 150,
 last_run_at TEXT,
 captured_at TEXT NOT NULL,
 raw_ocr TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS nest_ledger_nest ON nest_ledger(nest_id,captured_at DESC);
CREATE TABLE IF NOT EXISTS vision7_frame_telemetry (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 captured_at TEXT NOT NULL,
 raw_ocr TEXT NOT NULL DEFAULT '',
 screen_state TEXT NOT NULL DEFAULT 'Unknown'
);
CREATE TABLE IF NOT EXISTS farm_presets (
 preset_id TEXT PRIMARY KEY,
 label TEXT NOT NULL,
 preset_json TEXT NOT NULL,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS instance_farm_presets (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 preset_id TEXT NOT NULL,
 assigned_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchdog_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 event_type TEXT NOT NULL,
 detail TEXT NOT NULL,
 occurred_at TEXT NOT NULL,
 recovered INTEGER NOT NULL DEFAULT 0 CHECK(recovered IN (0,1))
);
CREATE INDEX IF NOT EXISTS watchdog_events_instance ON watchdog_events(instance_id,occurred_at DESC);
CREATE TABLE IF NOT EXISTS execution_logs (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 timestamp TEXT NOT NULL,
 instance_id TEXT,
 instance_name TEXT,
 routine TEXT NOT NULL,
 level TEXT NOT NULL CHECK(level IN ('INFO','SUCCESS','WARN','ERROR')),
 message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS execution_logs_recent ON execution_logs(id DESC);
CREATE INDEX IF NOT EXISTS execution_logs_instance_level ON execution_logs(instance_id,level,id DESC);
CREATE TABLE IF NOT EXISTS routine_runs (
 run_id TEXT PRIMARY KEY,
 task_id TEXT,
 routine_key TEXT NOT NULL,
 instance_id TEXT,
 nest_id TEXT,
 account_id TEXT,
 character_id TEXT,
 character_name TEXT,
 source TEXT,
 attempt INTEGER NOT NULL DEFAULT 1 CHECK(attempt >= 0),
 started_at TEXT NOT NULL,
 finished_at TEXT,
 duration_ms INTEGER CHECK(duration_ms IS NULL OR duration_ms >= 0),
 outcome TEXT NOT NULL DEFAULT 'running'
 CHECK(outcome IN ('running','success','transient_failure','safety_block',
                    'permanent_failure','stopped','timeout')),
 failure_class TEXT CHECK(failure_class IS NULL OR failure_class IN ('transient','safety','permanent')),
 failure_code TEXT,
 failure_message TEXT,
 popup_count INTEGER NOT NULL DEFAULT 0 CHECK(popup_count >= 0),
 dismissal_count INTEGER NOT NULL DEFAULT 0 CHECK(dismissal_count >= 0),
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS routine_runs_routine_started
 ON routine_runs(routine_key,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_instance_started
 ON routine_runs(instance_id,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_task_started
 ON routine_runs(task_id,started_at DESC);
CREATE INDEX IF NOT EXISTS routine_runs_finished
 ON routine_runs(finished_at);
CREATE TABLE IF NOT EXISTS routine_run_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 run_id TEXT NOT NULL REFERENCES routine_runs(run_id) ON DELETE CASCADE,
 seq INTEGER NOT NULL CHECK(seq >= 1),
 ts TEXT NOT NULL,
 event_type TEXT NOT NULL,
 step_name TEXT,
 scene_before TEXT,
 scene_after TEXT,
 duration_ms INTEGER CHECK(duration_ms IS NULL OR duration_ms >= 0),
 detail_json TEXT NOT NULL DEFAULT '{}',
 UNIQUE(run_id,seq)
);
CREATE INDEX IF NOT EXISTS routine_run_events_run_seq
 ON routine_run_events(run_id,seq);
CREATE INDEX IF NOT EXISTS routine_run_events_type_ts
 ON routine_run_events(event_type,ts DESC);
CREATE TABLE IF NOT EXISTS commander_intent_settings (
 scope_id TEXT PRIMARY KEY,
 intent_id TEXT NOT NULL DEFAULT 'manual',
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_intelligence_state (
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 event_name TEXT NOT NULL,
 tab_name TEXT NOT NULL,
 status TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '',
 reset_at TEXT,
 remaining_seconds INTEGER,
 progress TEXT,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
 observed_at TEXT NOT NULL,
 PRIMARY KEY(instance_id,event_name)
);
CREATE INDEX IF NOT EXISTS event_intelligence_reset
 ON event_intelligence_state(instance_id,reset_at,status);
"""
def row_to_dict(row):
    """Convert one SQLite row to a plain dict before application code uses dict APIs."""
    return dict(row) if row is not None else None


def rows_to_dicts(rows):
    """Convert a fetched SQLite row collection to plain dictionaries."""
    return [dict(row) for row in (rows or [])]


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
    connection.execute('PRAGMA journal_mode = WAL')
    connection.execute('PRAGMA busy_timeout = 5000')
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

def consolidate_daily_quest_routine(connection) -> None:
    """Fold the retired gold-claim-only ``daily_quests`` routine into the
    single ``daily_quest`` routine (Beard, 2026-12-25).

    Idempotent.  A stored selection stays selected (enabled if either
    card was on), cooldown/last-run are preserved (latest last-run wins
    so a cooldown is never shortened), queued tasks and routine status
    rows are re-pointed, and saved routine orders drop the duplicate.
    """
    legacy = connection.execute(
        "SELECT * FROM nest_routine_profiles WHERE routine_key='daily_quests'"
    ).fetchall()
    for row in legacy:
        canon = connection.execute(
            "SELECT * FROM nest_routine_profiles "
            "WHERE nest_id=? AND routine_key='daily_quest'",
            (row['nest_id'],)).fetchone()
        if canon is None:
            connection.execute(
                "UPDATE nest_routine_profiles SET routine_key='daily_quest' "
                "WHERE nest_id=? AND routine_key='daily_quests'",
                (row['nest_id'],))
        else:
            enabled = int(bool(canon['enabled']) or bool(row['enabled']))
            cooldown = (row['cooldown_hours'] if row['enabled']
                        and not canon['enabled'] else canon['cooldown_hours'])
            last_run, last_status = canon['last_run_at'], canon['last_status']
            if (row['last_run_at'] or '') > (last_run or ''):
                last_run, last_status = row['last_run_at'], row['last_status']
            connection.execute(
                "UPDATE nest_routine_profiles SET enabled=?, "
                "cooldown_hours=?, last_run_at=?, last_status=? "
                "WHERE nest_id=? AND routine_key='daily_quest'",
                (enabled, cooldown, last_run, last_status, row['nest_id']))
            connection.execute(
                "DELETE FROM nest_routine_profiles "
                "WHERE nest_id=? AND routine_key='daily_quests'",
                (row['nest_id'],))
    connection.execute(
        "UPDATE automation_tasks SET routine_key='daily_quest' "
        "WHERE routine_key='daily_quests' "
        "AND status IN ('queued','claimed','running')")
    connection.execute(
        "DELETE FROM instance_routine_status WHERE routine_key='daily_quests' "
        "AND EXISTS (SELECT 1 FROM instance_routine_status s "
        "WHERE s.instance_id=instance_routine_status.instance_id "
        "AND s.routine_key='daily_quest')")
    connection.execute(
        "UPDATE instance_routine_status SET routine_key='daily_quest' "
        "WHERE routine_key='daily_quests'")
    for row in connection.execute(
            "SELECT nest_id, routine_order_json FROM nest_routine_orders").fetchall():
        try:
            order = json.loads(row['routine_order_json'] or '[]')
        except (ValueError, TypeError):
            continue
        if not isinstance(order, list) or 'daily_quests' not in order:
            continue
        deduped = []
        for key in order:
            key = 'daily_quest' if key == 'daily_quests' else key
            if key not in deduped:
                deduped.append(key)
        connection.execute(
            "UPDATE nest_routine_orders SET routine_order_json=? "
            "WHERE nest_id=?",
            (json.dumps(deduped, separators=(',', ':')), row['nest_id']))


def initialize_database(db_path: str | Path | None = None) -> None:
    with connect(db_path) as connection:
        connection.executescript(SCHEMA)
        connection.execute("""CREATE TABLE IF NOT EXISTS learned_anchors (
            scene_key TEXT NOT NULL, target_key TEXT NOT NULL,
            x_norm REAL NOT NULL CHECK(x_norm BETWEEN 0 AND 1),
            y_norm REAL NOT NULL CHECK(y_norm BETWEEN 0 AND 1),
            success_count INTEGER NOT NULL DEFAULT 0 CHECK(success_count >= 0),
            fail_count INTEGER NOT NULL DEFAULT 0 CHECK(fail_count >= 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY(scene_key,target_key)
        )""")
        ledger_columns = {row['name'] for row in connection.execute('PRAGMA table_info(nest_ledger)')}
        if 'vip_level' not in ledger_columns:
            connection.execute('ALTER TABLE nest_ledger ADD COLUMN vip_level INTEGER')
        for column in ('deep_resources_json', 'speed_seconds_json'):
            if column not in ledger_columns:
                connection.execute(f"ALTER TABLE nest_ledger ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
        instance_columns = {row['name'] for row in connection.execute('PRAGMA table_info(android_instances)')}
        if 'characters_scanned_at' not in instance_columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN characters_scanned_at TEXT')
        character_columns = {row['name'] for row in connection.execute('PRAGMA table_info(instance_characters)')}
        if 'scanned_at' not in character_columns:
            connection.execute('ALTER TABLE instance_characters ADD COLUMN scanned_at TEXT')
            connection.execute('UPDATE instance_characters SET scanned_at=discovered_at WHERE scanned_at IS NULL')
        if 'server_number' not in character_columns:
            connection.execute('ALTER TABLE instance_characters ADD COLUMN server_number INTEGER')
        if 'alliance_tag' not in character_columns:
            connection.execute('ALTER TABLE instance_characters ADD COLUMN alliance_tag TEXT')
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
        # Additive metadata fields for host-local emulator discovery. console_path
        # remains private to the host and is never returned by API list routes.
        for column, sql_type in (
            ('discovery_key', 'TEXT'),
            ('emulator_engine', 'TEXT'),
            ('emulator_index', 'INTEGER'),
            ('adb_port', 'INTEGER'),
            ('emulator_state', 'TEXT'),
            ('console_path', 'TEXT'),
            ('adb_status', 'TEXT'),
            ('adb_message', 'TEXT'),
            ('bot_enabled', 'INTEGER NOT NULL DEFAULT 0'),
            ('explicitly_linked', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if column not in columns:
                connection.execute(f'ALTER TABLE android_instances ADD COLUMN {column} {sql_type}')
        connection.execute('''CREATE UNIQUE INDEX IF NOT EXISTS ix_android_instances_discovery_key
            ON android_instances(discovery_key) WHERE discovery_key IS NOT NULL''')
        # Structured, bounded host/guest telemetry is additive and separate from credentials.
        connection.execute('''CREATE TABLE IF NOT EXISTS instance_host_telemetry (
            instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
            payload_json TEXT NOT NULL DEFAULT '{}',
            recorded_at TEXT NOT NULL
        )''')
        consolidate_daily_quest_routine(connection)
        connection.execute('''CREATE TABLE IF NOT EXISTS android_runtime_reports (
            instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
            payload_json TEXT NOT NULL DEFAULT '{}',
            recorded_at TEXT NOT NULL
        )''')
