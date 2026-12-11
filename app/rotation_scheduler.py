"""Bounded multi-LDPlayer unattended rotation scheduler for MonkeyBot Desktop."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .database import connect
from .emulator_scanner import (
    find_adb_for_console,
    launch_ant_legion,
    launch_ldplayer_instance,
    resolve_ldplayer_adb_port,
)
from .execution_logs import record_execution_log
from .network_guard import refresh_direct_pc_states
from .runtime_worker import enqueue_due_tasks, start_direct_runtime, stop_direct_runtime


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


class RotationScheduler:
    """Run a bounded pool of selected LDPlayer slots, closing each on cooldown."""

    def __init__(self, slot_runner: Callable | None = None):
        self._slot_runner = slot_runner or self._run_slot
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._instance_ids: list[str] = []
        self._max_slots = 3
        self._slots: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._cycle = 0
        self._started_at: str | None = None
        self._last_error: str | None = None

    def start(self, instance_ids: list[str], max_concurrent_slots: int = 3) -> dict:
        unique = list(dict.fromkeys(str(value) for value in instance_ids if str(value).strip()))
        if not unique:
            raise ValueError("Select at least one LDPlayer instance for the rotation queue.")
        if not 1 <= int(max_concurrent_slots) <= 6:
            raise ValueError("Max Concurrent Slots must be between 1 and 6.")
        if os.name != "nt" or os.getenv("MONKEY_BOT_DESKTOP", "").strip() != "1":
            raise RuntimeError("Unattended direct ADB rotation is available only in MonkeyBot Desktop on Windows.")
        self._validate_slots(unique)
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("A rotation queue is already active. Pause or stop it before starting another.")
            self._instance_ids = unique
            self._max_slots = int(max_concurrent_slots)
            self._slots = {
                instance_id: {
                    "instance_id": instance_id,
                    "state": "queued",
                    "queue_position": index + 1,
                    "running_slot": None,
                    "message": "Waiting for a free rotation slot.",
                    "cooldown_seconds": None,
                    "started_at": None,
                    "finished_at": None,
                }
                for index, instance_id in enumerate(unique)
            }
            self._active = set()
            self._cycle = 0
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._last_error = None
            self._stop_event = threading.Event()
            self._pause_event = threading.Event()
            self._thread = threading.Thread(target=self._run, name="monkeybot-rotation", daemon=True)
            self._thread.start()
        record_execution_log(None, "Rotation Scheduler", "SUCCESS",
                             f"Started unattended rotation for {len(unique)} LDPlayer slot(s), max concurrency {self._max_slots}.")
        return self.status()

    def _validate_slots(self, instance_ids: list[str]) -> None:
        placeholders = ",".join("?" for _ in instance_ids)
        with connect() as db:
            rows = db.execute(
                f"""SELECT id,name,emulator_engine,emulator_index,console_path
                    FROM android_instances WHERE id IN ({placeholders})""",
                instance_ids,
            ).fetchall()
        found = {row["id"]: row for row in rows}
        missing = [item for item in instance_ids if item not in found]
        if missing:
            raise ValueError("Unknown emulator selection: " + ", ".join(missing[:4]))
        invalid = [
            row["name"] for row in rows
            if row["emulator_engine"] != "LDPlayer" or row["emulator_index"] is None
            or not row["console_path"]
        ]
        if invalid:
            raise ValueError("Rotation supports discovered LDPlayer slots only: " + ", ".join(invalid[:4]))

    def pause(self, paused: bool = True) -> dict:
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                raise RuntimeError("No rotation queue is active.")
            if paused:
                self._pause_event.set()
            else:
                self._pause_event.clear()
        record_execution_log(None, "Rotation Scheduler", "WARN" if paused else "INFO",
                             "Rotation paused; active slots will finish the current tap and close." if paused
                             else "Rotation resumed.")
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                self._stop_event.set()
                self._pause_event.clear()
                thread = self._thread
            else:
                thread = None
        if thread and thread is not threading.current_thread():
            thread.join(timeout=12.0)
        record_execution_log(None, "Rotation Scheduler", "WARN", "Rotation queue stop requested.")
        return self.status()

    def status(self) -> dict:
        with self._lock:
            alive = bool(self._thread and self._thread.is_alive())
            selected = [dict(self._slots.get(instance_id, {})) for instance_id in self._instance_ids]
            return {
                "active": alive,
                "paused": bool(self._pause_event.is_set()),
                "max_concurrent_slots": self._max_slots,
                "selected_count": len(self._instance_ids),
                "active_count": len(self._active),
                "cycle": self._cycle,
                "started_at": self._started_at,
                "last_error": self._last_error,
                "slots": selected,
            }

    def _set_state(self, instance_id: str, state: str, message: str,
                   running_slot: int | None = None, cooldown_seconds: int | None = None) -> None:
        with self._lock:
            item = self._slots.get(instance_id)
            if item is None:
                return
            item["state"] = state
            item["message"] = message[:500]
            item["running_slot"] = running_slot
            item["cooldown_seconds"] = cooldown_seconds
            if state == "running" and not item.get("started_at"):
                item["started_at"] = datetime.now(timezone.utc).isoformat()
            if state in {"completed", "cooldown", "error", "paused"}:
                item["finished_at"] = datetime.now(timezone.utc).isoformat()

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    self._pause_event.wait(0.5)
                if self._stop_event.is_set():
                    break
                order = self._prioritized_order()
                if not order:
                    self._stop_event.wait(5)
                    continue
                with self._lock:
                    self._cycle += 1
                    cycle = self._cycle
                    for position, instance_id in enumerate(order, start=1):
                        item = self._slots.get(instance_id)
                        if item and item["state"] not in {"running", "completed", "cooldown", "error"}:
                            item["queue_position"] = position
                pending = list(order)
                futures: dict[Future, tuple[str, int]] = {}
                with ThreadPoolExecutor(max_workers=self._max_slots, thread_name_prefix="monkeybot-rotation-slot") as pool:
                    while (pending or futures) and not self._stop_event.is_set():
                        if self._pause_event.is_set():
                            for instance_id, _slot in list(futures.values()):
                                stop_direct_runtime(instance_id)
                            done, _ = wait(list(futures), timeout=1, return_when=FIRST_COMPLETED)
                        else:
                            while pending and len(futures) < self._max_slots:
                                instance_id = pending.pop(0)
                                position = len(futures) + 1
                                self._set_state(instance_id, "running",
                                                f"Starting rotation cycle {cycle}.", running_slot=position)
                                with self._lock:
                                    self._active.add(instance_id)
                                future = pool.submit(self._slot_runner, instance_id, self._stop_event,
                                                     self._pause_event, position, self._set_state)
                                futures[future] = (instance_id, position)
                            done, _ = wait(list(futures), timeout=1, return_when=FIRST_COMPLETED)
                        for future in done:
                            instance_id, _slot = futures.pop(future)
                            with self._lock:
                                self._active.discard(instance_id)
                            try:
                                outcome = future.result()
                                state = outcome.get("state", "completed") if isinstance(outcome, dict) else "completed"
                                message = outcome.get("message", "Rotation slot finished.") if isinstance(outcome, dict) else "Rotation slot finished."
                                cooldown = outcome.get("cooldown_seconds") if isinstance(outcome, dict) else None
                                self._set_state(instance_id, state, message, cooldown_seconds=cooldown)
                            except Exception as exc:
                                self._last_error = str(exc)[:500]
                                self._set_state(instance_id, "error", str(exc))
                                record_execution_log(instance_id, "Rotation Scheduler", "ERROR",
                                                     f"Rotation slot failed: {exc}")
                            if self._pause_event.is_set():
                                break
                if self._stop_event.is_set():
                    break
                if self._pause_event.is_set():
                    continue
                # Wait until the next routine is due; shield routines with an
                # enabled Auto-Bubble rule determine the earliest wake time.
                seconds = self._seconds_until_next_due()
                wait_seconds = 20 if seconds is None else max(3, min(60, seconds))
                self._stop_event.wait(wait_seconds)
        except Exception as exc:
            self._last_error = str(exc)[:500]
            record_execution_log(None, "Rotation Scheduler", "ERROR", f"Rotation scheduler stopped: {exc}")
        finally:
            with self._lock:
                self._active.clear()
                for instance_id in self._instance_ids:
                    item = self._slots.get(instance_id)
                    if item and item["state"] == "running":
                        item["state"] = "paused" if self._pause_event.is_set() else "completed"
                        item["running_slot"] = None
            record_execution_log(None, "Rotation Scheduler", "INFO", "Rotation scheduler worker exited.")

    def _prioritized_order(self) -> list[str]:
        with self._lock:
            ids = list(self._instance_ids)
        priority: dict[str, tuple[int, float, str]] = {}
        placeholders = ",".join("?" for _ in ids)
        if not ids:
            return []
        with connect() as db:
            rows = db.execute(
                f"""SELECT i.id,COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id,
                    p.last_run_at,p.cooldown_hours,p.sub_options_json
                    FROM android_instances i
                    JOIN assignments x ON x.instance_id=i.id AND x.released_at IS NULL
                    JOIN accounts a ON a.id=x.account_id
                    LEFT JOIN nest_routine_profiles p ON p.nest_id=COALESCE(NULLIF(a.account_reference,''),a.id)
                        AND p.routine_key='shield'
                    WHERE i.id IN ({placeholders})""", ids
            ).fetchall()
        for row in rows:
            remaining = float("inf")
            try:
                import json
                options = json.loads(row["sub_options_json"] or "{}")
                if options.get("auto_shield") is True:
                    last = _parse_time(row["last_run_at"])
                    due = (last + timedelta(hours=int(row["cooldown_hours"]))) if last else datetime.now(timezone.utc)
                    remaining = max(0.0, (due - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError):
                pass
            priority[row["id"]] = (0 if remaining != float("inf") else 1, remaining, row["id"])
        return sorted(ids, key=lambda item: priority.get(item, (2, float("inf"), item)))

    def _seconds_until_next_due(self) -> int | None:
        with self._lock:
            ids = list(self._instance_ids)
        if not ids:
            return None
        placeholders = ",".join("?" for _ in ids)
        now = datetime.now(timezone.utc)
        seconds: list[float] = []
        with connect() as db:
            rows = db.execute(
                f"""SELECT p.last_run_at,p.cooldown_hours
                    FROM nest_routine_profiles p
                    JOIN assignments x ON (x.released_at IS NULL)
                    JOIN accounts a ON a.id=x.account_id
                    JOIN android_instances i ON i.id=x.instance_id
                    WHERE i.id IN ({placeholders}) AND p.nest_id=COALESCE(NULLIF(a.account_reference,''),a.id)
                      AND p.enabled=1""", ids
            ).fetchall()
        for row in rows:
            last = _parse_time(row["last_run_at"])
            due = last + timedelta(hours=int(row["cooldown_hours"])) if last else now
            seconds.append(max(0.0, (due - now).total_seconds()))
        return int(min(seconds)) if seconds else None

    def _run_slot(self, instance_id: str, stop_event: threading.Event,
                  pause_event: threading.Event, running_slot: int,
                  set_state: Callable) -> dict:
        import json
        with connect() as db:
            row = db.execute("SELECT * FROM android_instances WHERE id=?", (instance_id,)).fetchone()
            assignment = db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id,a.label
                FROM assignments x JOIN accounts a ON a.id=x.account_id
                WHERE x.instance_id=? AND x.released_at IS NULL""", (instance_id,)).fetchone()
            due_count = 0
            if assignment:
                now = datetime.now(timezone.utc)
                profiles = db.execute("""SELECT * FROM nest_routine_profiles
                    WHERE nest_id=? AND enabled=1""", (assignment["nest_id"],)).fetchall()
                for profile in profiles:
                    last = _parse_time(profile["last_run_at"])
                    if not last or now >= last + timedelta(hours=int(profile["cooldown_hours"])):
                        due_count += 1
        if not row:
            raise RuntimeError("Selected emulator disappeared from the local registry.")
        if not assignment:
            raise RuntimeError("Selected emulator has no linked nest assignment.")
        if due_count == 0:
            remaining = self._nest_cooldown_seconds(assignment["nest_id"])
            set_state(instance_id, "cooldown", "All enabled routines are cooling down; emulator left closed.",
                      cooldown_seconds=remaining)
            return {"state": "cooldown", "message": "All enabled routines are cooling down.", "cooldown_seconds": remaining}

        console_path = str(row["console_path"] or "")
        index = int(row["emulator_index"])
        if row["emulator_state"] != "running":
            record_execution_log(instance_id, "Rotation Scheduler", "INFO",
                                 f"Booting LDPlayer index {index} for rotation slot {running_slot}.")
            launch_ldplayer_instance(console_path, index)

        adb_path = find_adb_for_console(console_path)
        adb_port = resolve_ldplayer_adb_port(console_path, index, row["adb_port"])
        game = launch_ant_legion(adb_path, adb_port, timeout=180,
            log_event=lambda level, message: record_execution_log(instance_id, "Ant Legion Launch", level, message))
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='online',emulator_state='running',
                adb_port=?,updated_at=? WHERE id=?""",
                (adb_port, datetime.now(timezone.utc).isoformat(), instance_id))
            guard = refresh_direct_pc_states(db)
        if not guard.get("connected"):
            raise RuntimeError("Network Guard failed; no in-game ADB input was sent.")
        with connect() as db:
            db.execute("UPDATE android_instances SET bot_enabled=1,updated_at=? WHERE id=?",
                       (datetime.now(timezone.utc).isoformat(), instance_id))
        queued = enqueue_due_tasks()
        start_direct_runtime(instance_id)
        record_execution_log(instance_id, "Rotation Scheduler", "SUCCESS",
                             f"Ant Legion launched ({game.get('package','package')}); {queued} routine task(s) queued for host ADB execution.")

        idle_since = time.monotonic()
        completed_before = 0
        while not stop_event.is_set() and not pause_event.is_set():
            with connect() as db:
                counts = db.execute("""SELECT
                    SUM(CASE WHEN status IN ('queued','claimed','running') THEN 1 ELSE 0 END) AS active,
                    SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed
                    FROM automation_tasks WHERE instance_id=?""", (instance_id,)).fetchone()
            active = int(counts["active"] or 0)
            completed = int(counts["completed"] or 0)
            if active:
                idle_since = time.monotonic()
            elif time.monotonic() - idle_since >= 10:
                completed_before = completed
                break
            stop_event.wait(1.0)

        stop_direct_runtime(instance_id)
        with connect() as db:
            db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                       (datetime.now(timezone.utc).isoformat(), instance_id))
            db.execute("""UPDATE automation_tasks SET status='cancelled',updated_at=?,
                last_error='Rotation slot is entering cooldown or was paused.'
                WHERE instance_id=? AND status='queued'""",
                (datetime.now(timezone.utc).isoformat(), instance_id))
        # A paused/stopped rotation also closes cleanly; no other emulator index
        # is touched by this owning-console call.
        quit_result = subprocess.run(
            [console_path, "quit", "--index", str(index)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=25, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if quit_result.returncode != 0:
            raise RuntimeError((quit_result.stderr or quit_result.stdout or "LDPlayer refused its quit command.").strip()[:300])
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='offline',emulator_state='stopped',
                bot_enabled=0,updated_at=? WHERE id=?""",
                (datetime.now(timezone.utc).isoformat(), instance_id))
        self._nest_cooldown_seconds(assignment["nest_id"])
        record_execution_log(instance_id, "Rotation Scheduler", "SUCCESS",
                             f"Rotation slot closed LDPlayer index {index}; {completed_before} routine task(s) completed.")
        if pause_event.is_set():
            return {"state": "paused", "message": "Slot closed after its current tap; queue is paused."}
        if stop_event.is_set():
            return {"state": "completed", "message": "Slot closed after rotation stop."}
        remaining = self._nest_cooldown_seconds(assignment["nest_id"])
        return {"state": "cooldown", "message": f"All ready work finished; next routine due in {remaining}s.",
                "cooldown_seconds": remaining}

    @staticmethod
    def _nest_cooldown_seconds(nest_id: str) -> int | None:
        now = datetime.now(timezone.utc)
        with connect() as db:
            rows = db.execute("""SELECT last_run_at,cooldown_hours FROM nest_routine_profiles
                WHERE nest_id=? AND enabled=1""", (nest_id,)).fetchall()
        due = []
        for row in rows:
            last = _parse_time(row["last_run_at"])
            due.append(max(0.0, ((last + timedelta(hours=int(row["cooldown_hours"]))) - now).total_seconds())
                       if last else 0.0)
        return int(min(due)) if due else None


rotation_scheduler = RotationScheduler()
