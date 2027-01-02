"""Resource-aware multi-LDPlayer rotation scheduler for MonkeyBot Desktop."""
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
    _adb_port_from_serial,
    find_adb_for_console,
    launch_ant_legion,
    launch_ldplayer_instance,
    resolve_ldplayer_adb_serial,
)
from .process_utils import run_hidden
from .execution_logs import record_execution_log
from .network_guard import refresh_direct_pc_states
from .runtime_worker import enqueue_due_tasks, start_direct_runtime, stop_direct_runtime
from .automation import canonical_routine_key, safe_execution_rules
from .watchdog import start_watchdog, stop_watchdog
from .character_switcher import CharacterSwitcher, sequential_character_order
from .resource_capacity import plan_rotation_capacity
from .queue_health import format_queue_event
from .protected_slots import (
    PROTECTED_MESSAGE, is_protected_character, is_protected_instance,
)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


# Routines the rotation orchestrator owns between characters.  They are
# never queued inside a character's routine set, where they would change
# the active identity before the remaining routines finish.
ROTATION_ORCHESTRATOR_ONLY_ROUTINES = frozenset({"switch_characters"})


def character_identity(character: dict) -> tuple[str, str]:
    """Exact (State, Character Name) identity; near-identical != same."""
    return (str(character.get("game_state") or "").strip(),
            str(character.get("character_name") or "").strip())


def ordered_rotation_characters(characters: list[dict], *,
                                explicit_protected_override: bool = False) -> list[dict]:
    """Run order starting at the already-active (main) character.

    The main emulator account runs first with no switch; the remaining
    selected characters follow sequentially: from the active character
    all the way down the list, then vice versa back up for any above
    the start (bottom start goes all the way up).  No wrap/jump from
    bottom to top.  Fails
    closed with a named code when the active identity is unproven or
    ambiguous, so no routine runs on a guessed character.
    """
    if not explicit_protected_override:
        # Frosty character is never switched to / run by default.  If it
        # was the active main, the active-proof below fails closed.
        characters = [c for c in characters if not is_protected_character(c)]
    if not characters:
        raise RuntimeError(
            "[rotation_no_characters_selected] Character rotation has no "
            "selected characters; nothing ran and no switch was attempted.")
    identities = [character_identity(character) for character in characters]
    if any(not state or not name for state, name in identities):
        raise RuntimeError(
            "[rotation_character_identity_incomplete] A selected character "
            "is missing its exact State or Character Name; roster stopped "
            "before any routine or switch. Emulator was not closed.")
    if len(set(identities)) != len(identities):
        raise RuntimeError(
            "[rotation_character_identity_ambiguous] Selected roster "
            "contains duplicate exact (State, Character Name) identities; "
            "roster stopped before any routine or switch. Emulator was "
            "not closed.")
    active = [index for index, character in enumerate(characters)
              if character.get("is_active")]
    if len(active) != 1:
        raise RuntimeError(
            "[rotation_active_character_unproven] Character rotation "
            f"could not prove exactly one active main account from the "
            f"selected roster (found {len(active)}); scan characters "
            "first. No routine ran, no switch was attempted, and the "
            "emulator was not closed.")
    start = active[0]
    return [characters[index]
            for index in sequential_character_order(len(characters), start)]


class RotationScheduler:
    """Run a resource-admitted pool of selected LDPlayer slots, closing each on cooldown."""

    def __init__(self, slot_runner: Callable | None = None):
        self._slot_runner = slot_runner or self._run_slot
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._instance_ids: list[str] = []
        self._max_slots = 3
        self._requested_max_slots = 3
        self._capacity_plan: dict[str, Any] = {}
        self._slots: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._character_completed: dict[str, list[str]] = {}
        self._paused_slots: set[str] = set()
        self._slot_wakeup = threading.Event()
        self._cycle = 0
        self._started_at: str | None = None
        self._last_error: str | None = None
        self._zero_budget_logged = False

    @staticmethod
    def _waiting_message(capacity_plan: dict[str, Any]) -> str:
        """Honest queued-not-running message with a named code."""
        if int(capacity_plan.get("effective_concurrency") or 0) > 0:
            return "Waiting for a free rotation slot."
        code = str(capacity_plan.get("failure_code") or "host_budget_zero")
        detail = str(capacity_plan.get("message") or capacity_plan.get("error")
                     or "Host budget is 0; no slot can be admitted yet.")
        return (f"[{code}] Queued but NOT running: {detail} "
                "BOT stays OFF until a slot is admitted; admission is "
                "re-checked automatically and starts when host RAM frees.")

    def _admission(self) -> dict[str, Any]:
        plan = dict(self._capacity_plan or {})
        effective = int(plan.get("effective_concurrency") or 0)
        admitted = effective > 0
        return {
            "admitted": admitted,
            "effective_concurrency": effective,
            "requested_concurrency": self._requested_max_slots,
            "failure_code": None if admitted else str(
                plan.get("failure_code") or "host_budget_zero"),
            "message": "" if admitted else self._waiting_message(plan),
            "limited_by": list(plan.get("limited_by") or []),
        }

    def start(self, instance_ids: list[str], max_concurrent_slots: int = 3,
              *, explicit_protected_override: bool = False) -> dict:
        unique = list(dict.fromkeys(str(value) for value in instance_ids if str(value).strip()))
        if not unique:
            raise ValueError("Select at least one LDPlayer instance for the rotation queue.")
        if type(max_concurrent_slots) is not int or max_concurrent_slots < 1:
            raise ValueError("Requested concurrent slots must be a positive whole number.")
        try:
            capacity_plan = plan_rotation_capacity(max_concurrent_slots)
        except RuntimeError as exc:
            capacity_plan = {
                "requested_concurrency": max_concurrent_slots,
                "effective_concurrency": 0,
                "limited_by": ["telemetry"],
                "admitted": False,
                "failure_code": "host_telemetry_unavailable",
                "error": str(exc),
            }
        # Protected-slot guard first, on every platform: Frosty is
        # never queued, whatever else would have blocked the start.
        self._validate_slots(unique, explicit_protected_override=explicit_protected_override)
        if os.name != "nt" or os.getenv("MONKEY_BOT_DESKTOP", "").strip() != "1":
            raise RuntimeError("Unattended direct ADB rotation is available only in MonkeyBot Desktop on Windows.")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("A rotation queue is already active. Pause or stop it before starting another.")
            self._instance_ids = unique
            self._requested_max_slots = max_concurrent_slots
            self._capacity_plan = capacity_plan
            self._max_slots = int(capacity_plan["effective_concurrency"])
            self._slots = {
                instance_id: {
                    "instance_id": instance_id,
                    "state": "queued",
                    "queue_position": index + 1,
                    "running_slot": None,
                    "message": self._waiting_message(capacity_plan),
                    "failure_code": (None if int(capacity_plan.get(
                        "effective_concurrency") or 0) > 0 else str(
                        capacity_plan.get("failure_code")
                        or "host_budget_zero")),
                    "cooldown_seconds": None,
                    "started_at": None,
                    "finished_at": None,
                }
                for index, instance_id in enumerate(unique)
            }
            self._active = set()
            self._character_completed = {instance_id: [] for instance_id in unique}
            self._paused_slots = set()
            self._slot_wakeup = threading.Event()
            self._cycle = 0
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._last_error = None
            self._zero_budget_logged = self._max_slots == 0
            self._stop_event = threading.Event()
            self._pause_event = threading.Event()
            self._thread = threading.Thread(target=self._run, name="monkeybot-rotation", daemon=True)
            self._thread.start()
        record_execution_log(
            None, "Rotation Scheduler",
            "SUCCESS" if self._max_slots > 0 else "WARN",
            f"Queued {len(unique)} LDPlayer slot(s); requested concurrency {self._requested_max_slots}, "
            f"initial host-admitted concurrency {self._max_slots}."
            + ("" if self._max_slots > 0 else
               f" NOT running yet: {self._waiting_message(capacity_plan)}")
            + (f" {capacity_plan['message']}" if capacity_plan.get("message") else ""))
        return self.status()

    def _validate_slots(self, instance_ids: list[str], *,
                        explicit_protected_override: bool = False) -> None:
        # Chunk queries for SQLite builds whose bound-variable limit is 999.
        rows = []
        with connect() as db:
            for offset in range(0, len(instance_ids), 500):
                chunk = instance_ids[offset:offset + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(db.execute(
                    f"""SELECT id,name,emulator_engine,emulator_index,console_path
                        FROM android_instances WHERE id IN ({placeholders})""",
                    chunk,
                ).fetchall())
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
        if not explicit_protected_override and any(
                is_protected_instance(row) for row in rows):
            raise RuntimeError(PROTECTED_MESSAGE)

    def pause(self, paused: bool = True) -> dict:
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                raise RuntimeError("No rotation queue is active.")
            if paused:
                self._pause_event.set()
            else:
                self._pause_event.clear()
        self._slot_wakeup.set()
        record_execution_log(None, "Rotation Scheduler", "WARN" if paused else "INFO",
                             "Rotation paused; active slots will finish the current tap and close." if paused
                             else "Rotation resumed.")
        return self.status()

    def manages_instance(self, instance_id: str) -> bool:
        with self._lock:
            return bool(
                self._thread and self._thread.is_alive()
                and str(instance_id) in self._slots
            )

    def slot_paused(self, instance_id: str) -> bool:
        with self._lock:
            return str(instance_id) in self._paused_slots

    def pause_instance(self, instance_id: str, log_event: bool = True) -> dict:
        key = str(instance_id)
        with self._lock:
            if not self._thread or not self._thread.is_alive() or key not in self._slots:
                raise RuntimeError("This nest is not part of an active rotation queue.")
            if key in self._paused_slots:
                # Idempotent: already paused, no duplicate log event.
                return self.status()
            self._paused_slots.add(key)
            slot = self._slots[key]
            slot["state"] = "paused"
            slot["message"] = "Individual Pause requested; the active verified action will finish before this slot stops."
            slot["running_slot"] = slot.get("running_slot")
            self._slot_wakeup.set()
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), key),
            )
        if log_event:
            record_execution_log(key, "Nest Fleet Command", "WARN",
                                 "Individual Pause requested for this rotation slot; other nests remain active.")
        return self.status()

    def resume_instance(self, instance_id: str) -> dict:
        key = str(instance_id)
        with self._lock:
            if not self._thread or not self._thread.is_alive() or key not in self._slots:
                raise RuntimeError("This nest is not part of an active rotation queue.")
            self._paused_slots.discard(key)
            slot = self._slots[key]
            slot["state"] = "queued"
            slot["message"] = ("Individual Resume requested; "
                               + self._waiting_message(self._capacity_plan))
            slot["running_slot"] = None
            self._slot_wakeup.set()
        # BOT turns ON only when the slot is admitted and running
        # (_run_slot sets bot_enabled=1 after launch + Network Guard).
        # A resumed-but-queued slot is BOT OFF / QUEUED, never BOT ON.
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), key),
            )
        record_execution_log(key, "Nest Fleet Command", "INFO",
                             "Individual Resume requested for this rotation slot.")
        return self.status()

    def _slot_paused(self, instance_id: str) -> bool:
        with self._lock:
            return str(instance_id) in self._paused_slots

    def stop(self) -> dict:
        # Idempotent: only the first stop request logs. Repeats while the
        # queue is stopping (or after it exited) are a silent no-op, so
        # duplicate Stop presses cannot stack duplicate events or reboot
        # a slot the operator already stopped.
        with self._lock:
            alive = bool(self._thread and self._thread.is_alive())
            transition = alive and not self._stop_event.is_set()
            if alive:
                self._stop_event.set()
                self._pause_event.clear()
                thread = self._thread
            else:
                thread = None
            self._slot_wakeup.set()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=35.0)
        if transition:
            record_execution_log(None, "Rotation Scheduler", "WARN",
                                 "Rotation queue stop requested; routines stop and character-slot emulators are left running.")
        result = self.status()
        result["already_stopped"] = not transition
        result["emulator_closed"] = False
        return result

    def status(self) -> dict:
        with self._lock:
            alive = bool(self._thread and self._thread.is_alive())
            admission = self._admission()
            selected = []
            for instance_id in self._instance_ids:
                slot = dict(self._slots.get(instance_id, {}))
                if alive and slot.get("state") == "queued":
                    # A queued slot's reason is the current admission
                    # state, never a stale generic "waiting".
                    slot["failure_code"] = admission["failure_code"]
                    if admission["message"]:
                        slot["message"] = admission["message"]
                selected.append(slot)
            return {
                "active": alive,
                # "active" means the queue thread lives; it does NOT mean
                # any slot is running. running/queued counts + admission
                # say which. Budget 0 => queued, NOT running, named code.
                "running": bool(alive and self._active),
                "queued_count": sum(
                    1 for slot in selected if slot.get("state") == "queued"),
                "admission": admission,
                "failure_code": admission["failure_code"] if alive else None,
                "paused": bool(self._pause_event.is_set()),
                "paused_instances": sorted(self._paused_slots),
                "max_concurrent_slots": self._max_slots,
                "requested_max_concurrent_slots": self._requested_max_slots,
                "capacity": dict(self._capacity_plan),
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
            if state != "queued":
                item["failure_code"] = None
            item["running_slot"] = running_slot
            item["cooldown_seconds"] = cooldown_seconds
            if state == "running" and not item.get("started_at"):
                item["started_at"] = datetime.now(timezone.utc).isoformat()
            if state in {"completed", "cooldown", "error", "paused"}:
                item["finished_at"] = datetime.now(timezone.utc).isoformat()

    def _refresh_capacity(self) -> None:
        """Refresh admission budget without interrupting guests already running."""
        try:
            plan = plan_rotation_capacity(self._requested_max_slots)
        except (RuntimeError, ValueError) as exc:
            plan = {
                "requested_concurrency": self._requested_max_slots,
                "effective_concurrency": 0,
                "limited_by": ["telemetry_or_configuration"],
                "admitted": False,
                "failure_code": "host_telemetry_unavailable",
                "error": str(exc),
            }
        with self._lock:
            self._capacity_plan = plan
            self._max_slots = int(plan.get("effective_concurrency") or 0)
            if plan.get("error"):
                self._last_error = str(plan["error"])[:500]
            zero = self._max_slots == 0
            log_transition = zero != self._zero_budget_logged
            self._zero_budget_logged = zero
            waiting = self._waiting_message(plan)
        if log_transition and zero:
            record_execution_log(
                None, "Rotation Scheduler", "WARN",
                f"Rotation queued but NOT running: {waiting}")
        elif log_transition and not zero:
            record_execution_log(
                None, "Rotation Scheduler", "SUCCESS",
                "Host budget recovered; queued rotation slot(s) are now "
                f"admitted (concurrency {self._max_slots}).")

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    self._stop_event.wait(0.5)
                if self._stop_event.is_set():
                    break
                order = self._prioritized_order()
                if not order:
                    self._slot_wakeup.wait(5)
                    self._slot_wakeup.clear()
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
                # The executor ceiling is the requested limit; submissions are
                # admitted only up to the continuously refreshed hardware budget.
                with ThreadPoolExecutor(max_workers=self._requested_max_slots, thread_name_prefix="monkeybot-rotation-slot") as pool:
                    while (pending or futures) and not self._stop_event.is_set():
                        if self._pause_event.is_set():
                            for instance_id, _slot in list(futures.values()):
                                stop_direct_runtime(instance_id)
                            if futures:
                                done, _ = wait(list(futures), timeout=1, return_when=FIRST_COMPLETED)
                            else:
                                self._stop_event.wait(0.5)
                                done = set()
                        else:
                            self._refresh_capacity()
                            while pending and len(futures) < self._max_slots:
                                instance_id = pending.pop(0)
                                if self._slot_paused(instance_id):
                                    self._set_state(instance_id, "paused",
                                                    "Individually paused from Nest Fleet Command.")
                                    continue
                                occupied_slots = {slot for _future, (_active_id, slot) in futures.items()}
                                position = next(slot for slot in range(1, self._max_slots + 1) if slot not in occupied_slots)
                                self._set_state(instance_id, "running",
                                                f"Starting rotation cycle {cycle}.", running_slot=position)
                                with self._lock:
                                    self._active.add(instance_id)
                                future = pool.submit(self._slot_runner, instance_id, self._stop_event,
                                                     self._pause_event, position, self._set_state)
                                futures[future] = (instance_id, position)
                            if futures:
                                done, _ = wait(list(futures), timeout=1, return_when=FIRST_COMPLETED)
                            else:
                                # A zero admission budget is a wait state, not
                                # permission to overcommit CPU or RAM.
                                self._slot_wakeup.wait(2)
                                self._slot_wakeup.clear()
                                done = set()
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
                            if self._pause_event.is_set() and not futures:
                                break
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
                self._slot_wakeup.wait(wait_seconds)
                self._slot_wakeup.clear()
        except Exception as exc:
            self._last_error = str(exc)[:500]
            record_execution_log(None, "Rotation Scheduler", "ERROR", f"Rotation scheduler stopped: {exc}")
        finally:
            with self._lock:
                self._active.clear()
                for instance_id in self._instance_ids:
                    item = self._slots.get(instance_id)
                    if item and item["state"] in {"running", "queued"}:
                        item["state"] = "paused" if self._pause_event.is_set() else "completed"
                        item["message"] = "Rotation paused." if self._pause_event.is_set() else "Rotation stopped or completed."
                        item["running_slot"] = None
            record_execution_log(None, "Rotation Scheduler", "INFO", "Rotation scheduler worker exited.")

    def _prioritized_order(self) -> list[str]:
        with self._lock:
            ids = [item for item in self._instance_ids if item not in self._paused_slots]
        if not ids:
            return []
        priority: dict[str, tuple[int, float, str]] = {}
        now = datetime.now(timezone.utc)
        for instance_id in ids:
            with connect() as db:
                assignment = db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
                    FROM assignments x JOIN accounts a ON a.id=x.account_id
                    WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""", (instance_id,)).fetchone()
                profile_key = assignment["nest_id"] if assignment else "instance:" + instance_id
                shield = db.execute("""SELECT last_run_at,cooldown_hours,sub_options_json
                    FROM nest_routine_profiles WHERE nest_id=? AND routine_key='shield' AND enabled=1""",
                    (profile_key,)).fetchone()
            remaining = float("inf")
            if shield:
                try:
                    import json
                    options = json.loads(shield["sub_options_json"] or "{}")
                    if options.get("auto_shield") is True:
                        last = _parse_time(shield["last_run_at"])
                        due = last + timedelta(hours=int(shield["cooldown_hours"])) if last else now
                        candidate = max(0.0, (due-now).total_seconds())
                        threshold = max(1, int(options.get("auto_shield_below_minutes", 30))) * 60
                        if candidate <= threshold:
                            remaining = candidate
                except (ValueError, TypeError):
                    pass
            priority[instance_id] = (0 if remaining != float("inf") else 1, remaining, instance_id)
        return sorted(ids, key=lambda item: priority[item])

    def _seconds_until_next_due(self) -> int | None:
        with self._lock:
            ids = list(self._instance_ids)
        if not ids:
            return None
        now = datetime.now(timezone.utc)
        due: list[float] = []
        for instance_id in ids:
            with connect() as db:
                characters = db.execute("""SELECT id,include_in_rotation FROM instance_characters
                    WHERE instance_id=? ORDER BY sort_order,id""",
                    (instance_id,)).fetchall()
                if characters:
                    profile_keys = ["character:" + str(item["id"]) for item in characters if item["include_in_rotation"]]
                    if profile_keys:
                        placeholders = ",".join("?" for _ in profile_keys)
                        rows = db.execute(f"""SELECT last_run_at,cooldown_hours,routine_key
                            FROM nest_routine_profiles WHERE nest_id IN ({placeholders}) AND enabled=1""",
                            profile_keys).fetchall()
                    else:
                        rows = []
                else:
                    assignment = db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
                        FROM assignments x JOIN accounts a ON a.id=x.account_id
                        WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""", (instance_id,)).fetchone()
                    profile_key = assignment["nest_id"] if assignment else "instance:" + instance_id
                    rows = db.execute("""SELECT last_run_at,cooldown_hours,routine_key
                        FROM nest_routine_profiles WHERE nest_id=? AND enabled=1""", (profile_key,)).fetchall()
            for row in rows:
                if row["routine_key"] == "in_game_quiz":
                    continue
                last = _parse_time(row["last_run_at"])
                next_run = last + timedelta(hours=int(row["cooldown_hours"])) if last else now
                due.append(max(0.0, (next_run-now).total_seconds()))
        return int(min(due)) if due else None

    def _close_ldplayer(self, instance_id: str, console_path: str, index: int) -> bool:
        # Hard rule: a character-rotation slot's emulator is never closed
        # by rotation -- not on stop, pause, cooldown, failure, or success.
        with connect() as db:
            roster = db.execute(
                "SELECT 1 FROM instance_characters WHERE instance_id=? LIMIT 1",
                (instance_id,)).fetchone()
        if roster:
            with connect() as db:
                db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                           (datetime.now(timezone.utc).isoformat(), instance_id))
            return False
        try:
            from .main import harvester
            harvester.stop(instance_id)
        except Exception:
            pass
        if not stop_direct_runtime(instance_id, timeout=25.0):
            raise RuntimeError("The direct ADB worker did not finish its current action; refusing to close this LDPlayer instance.")
        with connect() as db:
            db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                       (datetime.now(timezone.utc).isoformat(), instance_id))
            db.execute("""UPDATE automation_tasks SET status='cancelled',updated_at=?,
                last_error='Rotation slot is entering cooldown or was paused.'
                WHERE instance_id=? AND status='queued'""",
                (datetime.now(timezone.utc).isoformat(), instance_id))
        if not console_path or not os.path.isfile(console_path):
            raise RuntimeError("The owning LDPlayer console executable is missing; slot state was not changed.")
        if console_path:
            quit_result = run_hidden(
                [console_path, "quit", "--index", str(int(index))],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=25, check=False,
            )
            if quit_result.returncode != 0:
                raise RuntimeError((quit_result.stderr or quit_result.stdout or
                                    "LDPlayer refused its quit command.").strip()[:300])
        with connect() as db:
            db.execute("""UPDATE android_instances SET status='offline',emulator_state='stopped',
                bot_enabled=0,updated_at=? WHERE id=?""",
                (datetime.now(timezone.utc).isoformat(), instance_id))
        return True

    def _run_character_roster(
        self, instance_id: str, row, characters: list[dict], adb_path: str,
        adb_serial: str, adb_port: int, stop_event: threading.Event, pause_event: threading.Event,
    ) -> dict:
        """Active character first; switch only after all its routines succeed.

        Beard spec (2026-12-25): log the main emulator account (the
        character already active when rotation starts), run ALL selected
        routines on that character, and only on complete success switch
        to the next selected character and repeat the same routines.
        Scan never switches (see CharacterSwitcher.scan_all); switching
        is owned here, between characters, never inside a character's
        routine set.  Any routine/switch/identity failure stops the
        roster with a named code: no advance to the next character and
        no emulator close.
        """
        from .main import harvester
        from .run_verdict import beat as _beat
        # Progress beats on the rotation run key from the first
        # switcher step, so a working switch never reads stalled.
        switcher = CharacterSwitcher(
            progress_callback=lambda step: _beat(instance_id, step))
        # Exact identity guard before any tap/task: exactly one active
        # character, no duplicate (State, Name) identities.
        ordered = ordered_rotation_characters(characters)
        main_character = ordered[0]
        main_identity = character_identity(main_character)
        roster_labels = [
            f'{character["character_name"]} ({character["game_state"]})'
            for character in ordered
        ]
        record_execution_log(
            instance_id, "Character Rotation", "INFO",
            "[rotation_main_account] Main emulator account is "
            f"{main_identity[1]} ({main_identity[0]}); selected roster in "
            f"run order: {'; '.join(roster_labels)}. All selected routines "
            "run on the main account first; no character switch happens "
            "until every one of them succeeds.")
        selected_ids = {str(character["id"]) for character in characters}
        with self._lock:
            completed_order = [
                value for value in self._character_completed.get(instance_id, [])
                if value in selected_ids
            ]
            self._character_completed[instance_id] = list(completed_order)
        completed_in_cycle: set[str] = set(completed_order)
        completed_tasks = 0
        watchdog_started = False
        console_path = str(row["console_path"])
        index = int(row["emulator_index"])
        current_identity = main_identity
        try:
            try:
                harvester.start(instance_id, console_path, index, adb_port, interval_seconds=2.0)
            except Exception as exc:
                record_execution_log(instance_id, "Auto-Capture & Learn", "WARN",
                    f"Automatic template harvesting could not start: {exc}")
            try:
                watch = start_watchdog(instance_id, console_path, index, adb_path, adb_serial)
                watchdog_started = bool(watch.get("active"))
            except Exception as exc:
                record_execution_log(instance_id, "Emulator Watchdog", "WARN",
                    f"Watchdog could not start for this slot: {exc}")

            for position, character in enumerate(ordered, start=1):
                character_id = str(character["id"])
                if character_id in completed_in_cycle:
                    continue
                if stop_event.is_set() or pause_event.is_set() or self._slot_paused(instance_id):
                    break
                identity = character_identity(character)
                label = f'{character["character_name"]} • {character["game_state"]}'
                if identity != current_identity:
                    # Reached only when the previous character's selected
                    # routines all succeeded (or completed in an earlier
                    # resumed segment): this is the single switch point.
                    record_execution_log(instance_id, "Character Rotation", "INFO",
                        f"All selected routines succeeded on "
                        f"{current_identity[1]} ({current_identity[0]}); "
                        f"switching to next character {position}/{len(ordered)}: {label}.")
                    try:
                        switched = switcher.switch_to(
                            instance_id, adb_path, adb_serial,
                            identity[0], identity[1],
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            "[rotation_switch_failed_no_advance] Character "
                            f"switch to {label} failed: {exc} Roster "
                            "stopped; no further character was attempted "
                            "and the emulator was not closed.") from exc
                    proof = dict(switched.get("proof") or {}) if isinstance(switched, dict) else {}
                    proof_before = (
                        tuple(str(value) for value in proof["identity_before"])
                        if proof.get("identity_before") else None)
                    proof_after = (
                        tuple(str(value) for value in proof["identity_after"])
                        if proof.get("identity_after") else None)
                    if (not isinstance(switched, dict)
                            or switched.get("verified") is not True
                            or switched.get("switched") is not True
                            or switched.get("already_active")
                            or proof_before != current_identity
                            or proof_after != identity):
                        raise RuntimeError(
                            "[rotation_switch_identity_unproven_no_advance] "
                            f"Character switch to {label} did not prove an "
                            f"exact identity change {current_identity} -> "
                            f"{identity} (result={str(switched)[:300]}). "
                            "Roster stopped; no routines ran on an "
                            "unproven character and the emulator was not closed.")
                    current_identity = identity
                else:
                    record_execution_log(instance_id, "Character Rotation", "INFO",
                        f"Running selected routines on the already-active "
                        f"character {position}/{len(ordered)}: {label}. "
                        "No switch before its routines.")
                with connect() as db:
                    db.execute("""UPDATE instance_characters SET is_active=CASE WHEN id=? THEN 1 ELSE 0 END,
                        updated_at=? WHERE instance_id=?""",
                        (character_id, datetime.now(timezone.utc).isoformat(), instance_id))
                nest_id = "character:" + character_id
                if stop_event.is_set() or pause_event.is_set() or self._slot_paused(instance_id):
                    break
                # Selected routines for this character.  Switch Characters
                # is orchestrator-only inside rotation: it is the step
                # between characters, never a task inside the set (that
                # would change identity mid-set).  Scan Characters may
                # run: it only logs the roster/main account, never switches.
                turn_started = datetime.now(timezone.utc)
                with connect() as db:
                    profiles = db.execute(
                        """SELECT routine_key,last_run_at,cooldown_hours
                           FROM nest_routine_profiles
                           WHERE nest_id=? AND enabled=1 ORDER BY routine_key""",
                        (nest_id,)).fetchall()
                    rules_row = db.execute("""SELECT execution_rules_json FROM nest_execution_rules
                        WHERE nest_id=?""", (nest_id,)).fetchone()
                    if not rules_row:
                        rules_row = db.execute("""SELECT execution_rules_json FROM nest_execution_rules
                            WHERE nest_id='__global__'""").fetchone()
                    # Retire any stale queued switch task for this nest so
                    # it cannot fire mid-set; a claimed/running one means
                    # identity may already be moving: stop named.
                    running_switch = db.execute(
                        """SELECT id,status FROM automation_tasks
                           WHERE instance_id=? AND nest_id=?
                             AND routine_key='switch_characters'
                             AND status IN ('claimed','running') LIMIT 1""",
                        (instance_id, nest_id)).fetchone()
                    if running_switch:
                        raise RuntimeError(
                            "[rotation_switch_task_already_running_no_advance] "
                            f"A Switch Characters task is already "
                            f"{running_switch['status']} for {label}; roster "
                            "stopped before running routines on a possibly "
                            "changing identity. Emulator was not closed.")
                    db.execute(
                        """UPDATE automation_tasks SET status='cancelled',
                           last_error='[rotation_switch_deferred] Switch Characters runs only between characters, after all selected routines succeed.',
                           updated_at=?
                           WHERE instance_id=? AND nest_id=?
                             AND routine_key='switch_characters'
                             AND status='queued'""",
                        (turn_started.isoformat(), instance_id, nest_id))
                # Legacy selections (retired daily_quests duplicate) resolve
                # to the single canonical routine enqueue creates, deduped,
                # so due-vs-queued proof compares the same key.
                selected_keys = list(dict.fromkeys(
                    canonical_routine_key(item["routine_key"])
                    for item in profiles))
                if "switch_characters" in selected_keys:
                    record_execution_log(instance_id, "Character Rotation", "INFO",
                        "[rotation_switch_deferred] Switch Characters is "
                        f"selected for {label} but runs only as the "
                        "between-character step after all other selected "
                        "routines succeed; it is not queued inside this set.")
                due_keys: list[str] = []
                cooldown_keys: list[str] = []
                for item in profiles:
                    key = canonical_routine_key(item["routine_key"])
                    if key in due_keys or key in cooldown_keys:
                        continue
                    if key in ROTATION_ORCHESTRATOR_ONLY_ROUTINES:
                        continue
                    last = _parse_time(item["last_run_at"])
                    try:
                        cooldown = timedelta(hours=int(item["cooldown_hours"]))
                    except (TypeError, ValueError):
                        cooldown = timedelta(0)
                    if last and turn_started < last + cooldown:
                        cooldown_keys.append(key)
                    else:
                        due_keys.append(key)
                record_execution_log(instance_id, "Character Rotation", "INFO",
                    f"[rotation_character_routines] {label}: selected="
                    f"{selected_keys or '[]'} due={due_keys or '[]'} "
                    f"on_cooldown={cooldown_keys or '[]'}. Every due "
                    "selected routine must complete successfully before "
                    "any switch to the next character.")
                try:
                    import json
                    char_rules = safe_execution_rules(
                        json.loads(rules_row["execution_rules_json"] or "{}")
                    ) if rules_row else safe_execution_rules({})
                except (ValueError, TypeError):
                    char_rules = safe_execution_rules({})
                max_minutes = int(char_rules.get("rotation_limits", {}).get("max_minutes", 30))
                max_seconds = max(5, min(180, max_minutes)) * 60
                enqueue_due_tasks()
                with connect() as db:
                    task_rows = db.execute("""SELECT id,routine_key,status,last_error
                        FROM automation_tasks
                        WHERE instance_id=? AND nest_id=?
                          AND routine_key<>'switch_characters'
                          AND (status IN ('queued','claimed','running')
                               OR (status='completed' AND updated_at>=?))
                        ORDER BY created_at,id""",
                        (instance_id, nest_id, turn_started.isoformat())).fetchall()
                # One task per due selected routine; extra pre-existing
                # queued work for this nest is also part of the set and
                # must succeed before switching.
                tasks_by_routine: dict[str, dict] = {}
                for item in task_rows:
                    tasks_by_routine.setdefault(
                        str(item["routine_key"]), dict(item))
                missing = [key for key in due_keys if key not in tasks_by_routine]
                if missing:
                    raise RuntimeError(
                        "[rotation_routines_not_queued_no_switch] Selected "
                        f"routine(s) {missing} for {label} were due but "
                        "did not queue, so success cannot be proven. "
                        "Roster stopped; no switch to the next character "
                        "and the emulator was not closed.")
                task_ids = [str(item["id"]) for item in tasks_by_routine.values()]
                expected_keys = sorted(tasks_by_routine)
                if task_ids:
                    runtime = start_direct_runtime(instance_id)
                    if not runtime.get("active"):
                        raise RuntimeError(
                            "[rotation_runtime_unavailable_no_switch] "
                            "Windows host-side direct ADB runtime could not "
                            f"start for {label}; no switch was attempted "
                            "and the emulator was not closed.")
                    started = time.monotonic()
                    idle_since = started
                    timed_out = False
                    while not stop_event.is_set() and not pause_event.is_set() and not self._slot_paused(instance_id):
                        elapsed = time.monotonic() - started
                        if elapsed >= max_seconds:
                            timed_out = True
                            with connect() as db:
                                db.execute("""UPDATE automation_tasks SET status='cancelled',updated_at=?,
                                    last_error='[rotation_character_time_cap_no_switch] Per-character rotation cap reached; roster stopped without switching.'
                                    WHERE instance_id=? AND nest_id=? AND status='queued'""",
                                    (datetime.now(timezone.utc).isoformat(), instance_id, nest_id))
                            break
                        with connect() as db:
                            counts = db.execute("""SELECT
                                SUM(CASE WHEN status IN ('queued','claimed','running') THEN 1 ELSE 0 END) AS active,
                                SUM(CASE WHEN status IN ('failed','blocked','cancelled') THEN 1 ELSE 0 END) AS failed,
                                SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed
                                FROM automation_tasks WHERE id IN (%s)""" %
                                ",".join("?" for _ in task_ids), task_ids).fetchone()
                        if int(counts["failed"] or 0):
                            break
                        if int(counts["completed"] or 0) >= len(task_ids):
                            break
                        if int(counts["active"] or 0):
                            idle_since = time.monotonic()
                        elif time.monotonic() - idle_since >= 2.0:
                            break
                        stop_event.wait(0.5)
                    if not stop_direct_runtime(instance_id, timeout=25.0):
                        raise RuntimeError(
                            "[rotation_runtime_stop_unproven_no_switch] The "
                            "direct ADB runtime did not stop cleanly, so no "
                            "switch to the next character was attempted. "
                            "Emulator was not closed.")
                    with connect() as db:
                        final_rows = [dict(item) for item in db.execute(
                            """SELECT id,routine_key,status,last_error
                               FROM automation_tasks WHERE id IN (%s)""" %
                            ",".join("?" for _ in task_ids), task_ids).fetchall()]
                    completed_tasks += sum(
                        1 for item in final_rows if item["status"] == "completed")
                    if stop_event.is_set() or pause_event.is_set() or self._slot_paused(instance_id):
                        # Operator pause/stop: character stays active and
                        # unfinished; resume retries this exact character.
                        break
                    incomplete = [
                        f"{item['routine_key']}={item['status']}"
                        + (f" ({str(item['last_error'])[:160]})" if item.get("last_error") else "")
                        for item in final_rows if item["status"] != "completed"
                    ]
                    if timed_out or incomplete or len(final_rows) != len(task_ids):
                        code = ("rotation_character_time_cap_no_switch"
                                if timed_out else
                                "rotation_routines_incomplete_no_switch")
                        raise RuntimeError(
                            f"[{code}] Not all selected routines succeeded "
                            f"on {label}: {incomplete or 'task set changed'}. "
                            "Roster stopped on this character; no switch "
                            "to the next character and the emulator was "
                            "not closed.")
                if stop_event.is_set() or pause_event.is_set() or self._slot_paused(instance_id):
                    break
                completed_in_cycle.add(character_id)
                completed_order.append(character_id)
                with self._lock:
                    self._character_completed[instance_id] = list(completed_order)
                record_execution_log(instance_id, "Character Rotation", "SUCCESS",
                    f"All selected routines succeeded on {label} "
                    f"(due={expected_keys or '[]'}, "
                    f"on_cooldown={cooldown_keys or '[]'}); "
                    f"{len(completed_in_cycle)}/{len(ordered)} selected "
                    "character(s) completed in this cycle.")
            if not stop_direct_runtime(instance_id, timeout=25.0):
                raise RuntimeError(
                    "[rotation_runtime_stop_unproven_no_switch] The direct "
                    "ADB runtime did not stop cleanly at the end of "
                    "character rotation; emulator was not closed.")
            if len(completed_in_cycle) >= len(ordered):
                with self._lock:
                    self._character_completed.pop(instance_id, None)
            return {
                "completed_in_cycle": completed_order,
                "selected_count": len(ordered),
                "completed_count": len(completed_in_cycle),
                "failed_characters": [],
                "completed_tasks": completed_tasks,
                "main_account": list(main_identity),
                "run_order": [list(character_identity(item)) for item in ordered],
                "emulator_closed": False,
                "paused": pause_event.is_set() or self._slot_paused(instance_id),
                "stopped": stop_event.is_set(),
            }
        finally:
            if watchdog_started:
                try:
                    stop_watchdog(instance_id, timeout=8.0)
                except Exception:
                    pass


    def _run_slot(self, instance_id: str, stop_event: threading.Event,
                  pause_event: threading.Event, running_slot: int,
                  set_state: Callable) -> dict:
        import json
        with connect() as db:
            row = db.execute("SELECT * FROM android_instances WHERE id=?", (instance_id,)).fetchone()
            assignment = db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id,a.label
                FROM assignments x JOIN accounts a ON a.id=x.account_id
                WHERE x.instance_id=? AND x.released_at IS NULL""", (instance_id,)).fetchone()
            roster_exists = bool(db.execute("""SELECT 1 FROM instance_characters
                WHERE instance_id=? LIMIT 1""", (instance_id,)).fetchone())
            characters = [dict(item) for item in db.execute("""SELECT * FROM instance_characters
                WHERE instance_id=? AND include_in_rotation=1 ORDER BY sort_order,id""",
                (instance_id,)).fetchall()]
        if not row:
            raise RuntimeError("Selected emulator disappeared from the local registry.")
        if row["emulator_engine"] != "LDPlayer" or row["emulator_index"] is None or not row["console_path"]:
            raise RuntimeError("Rotation supports discovered LDPlayer slots only.")
        if is_protected_instance(row):
            # Defense in depth: a stale queue entry must not launch,
            # tap, or close the manual-play slot.  BOT OFF, in place.
            with connect() as db:
                db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                           (datetime.now(timezone.utc).isoformat(), instance_id))
            set_state(instance_id, "paused", PROTECTED_MESSAGE)
            return {"state": "paused", "message": PROTECTED_MESSAGE,
                    "emulator_closed": False, "bot_enabled": False}
        characters = [c for c in characters if not is_protected_character(c)]
        if stop_event.is_set():
            return {"state": "completed",
                    "message": "Rotation stopped before this slot launched; emulator was not booted or closed.",
                    "emulator_closed": False}
        if self._slot_paused(instance_id):
            return {"state": "paused", "message": "Individually paused before launch."}
        multi_character = roster_exists
        if multi_character:
            profile_keys = ["character:" + str(item["id"]) for item in characters]
            profile_key = profile_keys[0] if profile_keys else "__no_character_selected__"
            nest_label = f"{len(characters)} selected game character(s)" if characters else "No characters selected for rotation"
            if profile_keys:
                placeholders = ",".join("?" for _ in profile_keys)
                with connect() as db:
                    profiles = db.execute(
                        f"""SELECT * FROM nest_routine_profiles
                            WHERE nest_id IN ({placeholders}) AND enabled=1""", profile_keys,
                    ).fetchall()
            else:
                profiles = []
        else:
            profile_keys = [assignment["nest_id"] if assignment else "instance:" + instance_id]
            profile_key = profile_keys[0]
            nest_label = assignment["label"] if assignment else row["name"]
            with connect() as db:
                profiles = db.execute("""SELECT * FROM nest_routine_profiles
                    WHERE nest_id=? AND enabled=1""", (profile_key,)).fetchall()
        with connect() as db:
            rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",(profile_key,)).fetchone()
            if not rules_row:rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
        try:rules=safe_execution_rules(json.loads(rules_row["execution_rules_json"] or "{}")) if rules_row else safe_execution_rules({})
        except (ValueError,TypeError):rules=safe_execution_rules({})
        rotation_limits=rules.get("rotation_limits",{})
        now = datetime.now(timezone.utc)
        due_profiles = []
        for profile in profiles:
            if profile["routine_key"] == "in_game_quiz":
                continue
            if multi_character and profile["routine_key"] in ROTATION_ORCHESTRATOR_ONLY_ROUTINES:
                # Switching alone is not due work: it happens only between
                # characters after their selected routines succeed.
                continue
            last = _parse_time(profile["last_run_at"])
            if not last or now >= last + timedelta(hours=int(profile["cooldown_hours"])):
                due_profiles.append(profile)
        if not due_profiles:
            remaining = self._nest_cooldown_seconds(profile_key)
            if multi_character:
                # Character rotation never closes the emulator: log the
                # main account and leave it running on that character.
                try:
                    main = ordered_rotation_characters(characters)[0]
                    main_label = f'{main["character_name"]} ({main["game_state"]})'
                except RuntimeError:
                    main_label = "unproven (scan characters first)"
                record_execution_log(instance_id, "Character Rotation", "INFO",
                    "[rotation_main_account] Main emulator account is "
                    f"{main_label}; all selected routines are on cooldown, "
                    "so nothing ran, no switch was attempted, and the "
                    "emulator was left running.")
                set_state(instance_id, "cooldown",
                          "All selected routines are cooling down; emulator left running on the main account.",
                          cooldown_seconds=remaining)
                return {"state": "cooldown",
                        "message": "All selected routines are cooling down; emulator left running.",
                        "cooldown_seconds": remaining, "emulator_closed": False}
            if str(row["emulator_state"] or "").lower() == "running":
                self._close_ldplayer(instance_id, str(row["console_path"]), int(row["emulator_index"]))
                record_execution_log(instance_id, "Rotation Scheduler", "INFO",
                                     "LDPlayer closed because this slot's enabled routines are cooling down.")
            set_state(instance_id, "cooldown", f"All enabled routines for {nest_label} are cooling down; emulator is closed.",
                      cooldown_seconds=remaining)
            return {"state": "cooldown", "message": "All enabled routines are cooling down.", "cooldown_seconds": remaining}

        console_path = str(row["console_path"])
        index = int(row["emulator_index"])
        watchdog_started=False
        try:
            if str(row["emulator_state"] or "").lower() != "running":
                if stop_event.is_set() or pause_event.is_set() or self._slot_paused(instance_id):
                    # Stop/pause landed while this slot was queued: never
                    # reboot an emulator the operator just stopped.
                    return {"state": "paused" if (pause_event.is_set() or self._slot_paused(instance_id)) else "completed",
                            "message": "Stop/pause requested before launch; emulator was not booted.",
                            "emulator_closed": False}
                record_execution_log(instance_id, "Rotation Scheduler", "INFO",
                                     f"Booting LDPlayer index {index} for rotation slot {running_slot}.")
                launch_ldplayer_instance(console_path, index)

            adb_path = find_adb_for_console(console_path)
            adb_serial = resolve_ldplayer_adb_serial(
                console_path, index, adb_path=adb_path, known_serial=row["endpoint"],
                timeout=45,
            )
            adb_port = _adb_port_from_serial(adb_serial)
            if adb_port is None:
                raise RuntimeError("Resolved LDPlayer ADB serial has no compatible host port.")
            game = launch_ant_legion(adb_path, adb_serial, timeout=180,
                log_event=lambda level, message: record_execution_log(instance_id, "Ant Legion Launch", level, message),
                console_path=console_path, emulator_index=index)
            with connect() as db:
                db.execute("""UPDATE android_instances SET status='online',emulator_state='running',
                    adb_port=?,endpoint=?,updated_at=? WHERE id=?""",
                    (adb_port, adb_serial, datetime.now(timezone.utc).isoformat(), instance_id))
                guard = refresh_direct_pc_states(db)
            if not guard.get("connected"):
                raise RuntimeError("Network Guard failed; no in-game ADB input was sent.")
            with connect() as db:
                db.execute("UPDATE android_instances SET bot_enabled=1,updated_at=? WHERE id=?",
                           (datetime.now(timezone.utc).isoformat(), instance_id))
            if multi_character:
                record_execution_log(instance_id, "Character Rotation", "INFO",
                    f"Starting character cycle with {len(characters)} selected character(s): "
                    "main (already-active) account first, switch only after "
                    "all its selected routines succeed.")
                try:
                    roster_result = self._run_character_roster(
                        instance_id, row, characters, adb_path, adb_serial, adb_port, stop_event, pause_event,
                    )
                except Exception as exc:
                    # Roster failure stops in place: no advance, and the
                    # emulator is left running on the current character
                    # for inspection/retry -- never closed on failure.
                    stop_direct_runtime(instance_id, timeout=25.0)
                    with connect() as db:
                        db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                                   (datetime.now(timezone.utc).isoformat(), instance_id))
                    record_execution_log(instance_id, "Character Rotation", "ERROR",
                        f"{exc} Emulator left running; not closed.")
                    return {"state": "error", "message": str(exc)[:500],
                            "emulator_closed": False}
                _close_ok = stop_direct_runtime(instance_id, timeout=25.0)
                if not _close_ok:
                    raise RuntimeError("Direct ADB runtime could not be stopped before the emulator slot closed.")
                # Character rotation never closes the emulator -- not on
                # success, pause, stop, or failure.  It stays running on
                # the last character; closing is an operator action.
                with connect() as db:
                    db.execute("UPDATE android_instances SET bot_enabled=0 WHERE id=?", (instance_id,))
                remaining_values = [
                    value for value in (self._nest_cooldown_seconds("character:" + str(item["id"]))
                                        for item in characters)
                    if value is not None
                ]
                remaining = min(remaining_values) if remaining_values else None
                message = (
                    f"Character cycle completed {roster_result['completed_count']}/{roster_result['selected_count']} selected character(s); "
                    f"{roster_result['completed_tasks']} routine task(s) completed."
                )
                if pause_event.is_set() or self._slot_paused(instance_id):
                    return {"state": "paused", "message": "Character cycle paused after the current verified action.",
                            "completed_in_cycle": roster_result["completed_in_cycle"]}
                if stop_event.is_set():
                    return {"state": "completed", "message": "Character cycle stopped cleanly.",
                            "completed_in_cycle": roster_result["completed_in_cycle"]}
                record_execution_log(instance_id, "Character Rotation", "SUCCESS", message)
                return {"state": "cooldown", "message": message, "cooldown_seconds": remaining,
                        "completed_in_cycle": roster_result["completed_in_cycle"]}
            queued = enqueue_due_tasks()
            with connect() as db:
                rotation_tasks = db.execute("""SELECT id FROM automation_tasks
                    WHERE instance_id=? AND status IN ('queued','claimed','running')""",
                    (instance_id,)).fetchall()
            rotation_task_ids = [item["id"] for item in rotation_tasks]
            runtime = start_direct_runtime(instance_id)
            if not runtime.get("active"):
                raise RuntimeError("Windows host-side direct ADB runtime could not start for this LDPlayer slot.")
            try:
                from .main import harvester
                harvester.start(instance_id, console_path, index, adb_port, interval_seconds=2.0)
            except Exception as exc:
                record_execution_log(instance_id, "Auto-Capture & Learn", "WARN",
                                     f"Automatic template harvesting could not start: {exc}")
            try:
                watch=start_watchdog(instance_id,console_path,index,adb_path,adb_serial)
                watchdog_started=bool(watch.get("active"))
            except Exception as exc:
                record_execution_log(instance_id,"Emulator Watchdog","WARN",
                    f"Watchdog could not start for this slot: {exc}")
            record_execution_log(instance_id, "Rotation Scheduler", "SUCCESS",
                                 f"Ant Legion launched ({game.get('package','package')}); {queued} routine task(s) queued for direct ADB execution.")

            idle_since = time.monotonic()
            slot_started = idle_since
            max_slot_seconds = int(rotation_limits.get("max_minutes",30))*60
            fast_rotate = bool(rotation_limits.get("smart_fast_rotate",True))
            with connect() as db:
                initial = db.execute("""SELECT COUNT(*) AS total FROM automation_tasks
                    WHERE instance_id=? AND status='completed'""", (instance_id,)).fetchone()
            completed_initial = int(initial["total"] or 0)
            completed_delta = 0
            rotation_limit_reached=False
            while not stop_event.is_set() and not pause_event.is_set() and not self._slot_paused(instance_id):
                if time.monotonic()-slot_started>=max_slot_seconds:
                    rotation_limit_reached=True
                    record_execution_log(instance_id,"Rotation Scheduler","WARN",
                        f"Per-nest rotation cap reached ({max_slot_seconds//60} minutes); closing this slot before the next account.")
                    break
                if rotation_task_ids:
                    placeholders = ",".join("?" for _ in rotation_task_ids)
                    with connect() as db:
                        counts = db.execute(f"""SELECT
                            SUM(CASE WHEN status IN ('queued','claimed','running') THEN 1 ELSE 0 END) AS active,
                            SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed
                            FROM automation_tasks WHERE id IN ({placeholders})""", rotation_task_ids).fetchone()
                else:
                    counts = {"active": 0, "completed": 0}
                active = int(counts["active"] or 0)
                completed = int(counts["completed"] or 0)
                if active:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since >= (1.5 if fast_rotate else 10):
                    completed_delta = max(0, completed-completed_initial)
                    break
                stop_event.wait(1.0)

            if watchdog_started:
                stop_watchdog(instance_id,timeout=8.0)
                watchdog_started=False
            stop_direct_runtime(instance_id, timeout=5.0)
            individually_paused = self._slot_paused(instance_id)
            if not individually_paused:
                self._close_ldplayer(instance_id, console_path, index)
            else:
                with connect() as db:
                    db.execute("UPDATE android_instances SET bot_enabled=0 WHERE id=?", (instance_id,))
            remaining = self._nest_cooldown_seconds(profile_key)
            record_execution_log(instance_id, "Rotation Scheduler", "SUCCESS",
                                 f"Rotation slot closed LDPlayer index {index}; {completed_delta} routine task(s) completed.")
            if pause_event.is_set() or individually_paused:
                return {"state": "paused", "message": "Slot paused after the current verified action; other rotation slots may continue."}
            if stop_event.is_set():
                return {"state": "completed", "message": "Slot closed after rotation stop."}
            return {"state": "cooldown", "message": (f"Per-nest {max_slot_seconds//60}-minute cap reached for {nest_label}; slot closed." if rotation_limit_reached else f"All ready work finished for {nest_label}; next routine due in {remaining}s."),
                    "cooldown_seconds": remaining, "fast_rotated": bool(fast_rotate and not rotation_limit_reached)}
        except Exception:
            if watchdog_started:
                try: stop_watchdog(instance_id,timeout=8.0)
                except Exception: pass
            if multi_character:
                # Never close a character-rotation emulator on failure.
                with connect() as db:
                    db.execute("UPDATE android_instances SET bot_enabled=0 WHERE id=?", (instance_id,))
                raise
            try:
                self._close_ldplayer(instance_id, console_path, index)
            except Exception as close_error:
                record_execution_log(instance_id, "Rotation Scheduler", "ERROR",
                                     f"Could not close failed slot: {close_error}")
            raise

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
