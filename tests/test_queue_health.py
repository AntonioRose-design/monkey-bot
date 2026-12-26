"""Queue-stall fixes: errors degrade, never block the fleet."""
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.commander_intent import RESOURCE_SPENDING_ROUTINES, STAMINA_ROUTINES
from app.database import connect, initialize_database
from app.event_phase_sync import select_phase_eligible_tasks
from app.queue_health import (
    GUARD_GATED_ROUTINES, DegradationBackoff, PoisonTracker,
    format_queue_event, is_fatal_slot_signal, phase_deferral_expired,
    plan_fallback_candidates, slot_pause_seconds, task_priority_key,
)
from app.rotation_scheduler import RotationScheduler
from app.runtime_worker import DirectADBExecutor, DirectRuntimeManager, enqueue_due_tasks
from app.telemetry import failure_code_for


def task(task_id, routine, *, source="routine_scheduler", age_seconds=0, now=None):
    now = now or datetime.now(timezone.utc)
    return {
        "id": task_id, "routine_key": routine,
        "payload_json": json.dumps({"source": source}),
        "created_at": (now - timedelta(seconds=age_seconds)).isoformat(),
    }


class PlanFallbackTests(unittest.TestCase):
    def test_guard_gated_set_covers_commander_gates(self):
        self.assertTrue(STAMINA_ROUTINES <= GUARD_GATED_ROUTINES)
        self.assertTrue(RESOURCE_SPENDING_ROUTINES <= GUARD_GATED_ROUTINES)

    def test_plan_error_dispatches_unaffected_holds_guard_gated(self):
        candidates = [
            task("1", "mail"), task("2", "gather_resources"),
            task("3", "research"), task("4", "daily_quests"),
            task("5", "hatch_special_ants"),
            task("6", "gather_resources", source="matrix_run_now"),
        ]
        dispatchable, held = plan_fallback_candidates(candidates)
        self.assertEqual([c["id"] for c in dispatchable], ["1", "4", "6"])
        self.assertEqual([c["id"] for c in held], ["2", "3", "5"])

    def test_plan_backoff_not_every_tick(self):
        backoff = DegradationBackoff()
        self.assertTrue(backoff.should_attempt(100.0))
        self.assertEqual(backoff.record_failure(100.0), 30)
        self.assertFalse(backoff.should_attempt(110.0))
        self.assertTrue(backoff.should_attempt(131.0))
        self.assertEqual(backoff.record_failure(131.0), 120)
        backoff.record_success()
        self.assertTrue(backoff.should_attempt(132.0))
        self.assertEqual(backoff.failures, 0)


class PhaseGateTests(unittest.TestCase):
    def test_non_phase_routines_not_starved_by_phase_gate(self):
        candidates = [task("1", "research"), task("2", "mail")]
        eligible = select_phase_eligible_tasks(
            candidates, {"phase": "Gather Resources"})
        self.assertEqual([c["id"] for c in eligible], ["2"])
        # Even with an unreadable banner, non-phase work proceeds.
        eligible = select_phase_eligible_tasks(candidates, None)
        self.assertEqual([c["id"] for c in eligible], ["2"])

    def test_phase_deferral_is_bounded(self):
        now = datetime.now(timezone.utc)
        fresh = task("1", "research", age_seconds=3600, now=now)
        stale = task("2", "research", age_seconds=13 * 3600, now=now)
        self.assertFalse(phase_deferral_expired(fresh, now))
        self.assertTrue(phase_deferral_expired(stale, now))


class AgingAndPoisonTests(unittest.TestCase):
    def test_aged_task_outranks_fresh_higher_priority(self):
        now = datetime.now(timezone.utc)
        rank = {"mail": 0, "daily_quests": 5}
        fresh = task("1", "mail", age_seconds=60, now=now)
        aged = task("2", "daily_quests", age_seconds=3600, now=now)
        manual = task("3", "daily_quests", source="matrix_run_now", now=now)
        ordered = sorted([fresh, aged, manual],
                         key=lambda item: task_priority_key(item, rank, now))
        self.assertEqual([c["id"] for c in ordered], ["3", "2", "1"])

    def test_poison_tracker_parks_at_limit(self):
        tracker = PoisonTracker()
        self.assertFalse(tracker.record_failure("t1"))
        self.assertFalse(tracker.record_failure("t1"))
        self.assertTrue(tracker.record_failure("t1"))
        tracker.clear("t1")
        self.assertEqual(tracker.count("t1"), 0)


class SlotPolicyTests(unittest.TestCase):
    def manager(self):
        return DirectRuntimeManager(executor=DirectADBExecutor(harvester=object()))

    def test_transient_errors_never_strike(self):
        manager = self.manager()
        event = threading.Event()
        with patch("app.runtime_worker.record_execution_log"):
            for _ in range(5):
                self.assertFalse(manager._record_slot_error(
                    "slot-1", RuntimeError("OCR miss, button not found"), event))
        self.assertEqual(manager._slot_pause_remaining("slot-1"), 0.0)
        self.assertNotIn("slot-1", manager._consecutive_errors)

    def test_reboot_only_on_fatal_signal_with_cooldown(self):
        manager = self.manager()
        event = threading.Event()
        with patch("app.runtime_worker.record_execution_log"), \
                patch.object(manager, "_attempt_ldplayer_recovery",
                             return_value=True) as recover:
            # Non-fatal safety errors: pause, never reboot.
            for _ in range(3):
                manager._record_slot_error(
                    "slot-1", RuntimeError("monetization hard block"), event)
            recover.assert_not_called()
            self.assertGreater(manager._slot_pause_remaining("slot-1"), 0)
            manager._slot_pause_until["slot-1"] = 0.0
            manager._slot_pause_remaining("slot-1")
            # Fatal signal: reboot attempted once...
            for _ in range(3):
                manager._record_slot_error(
                    "slot-1", RuntimeError("device offline"), event,
                    failure_class="permanent")
            recover.assert_called_once()
            # ...and not again inside the reboot cooldown.
            for _ in range(3):
                manager._record_slot_error(
                    "slot-1", RuntimeError("device offline"), event,
                    failure_class="permanent")
            recover.assert_called_once()
            self.assertGreater(manager._slot_pause_remaining("slot-1"), 0)

    def test_pause_seconds_bounded_and_escalating(self):
        self.assertEqual(slot_pause_seconds(1, "permanent"), 600)
        self.assertEqual(slot_pause_seconds(2, "permanent"), 1200)
        self.assertEqual(slot_pause_seconds(1, "safety"), 1800)
        self.assertEqual(slot_pause_seconds(9, "safety"), 3600)


class SchedulerIsolationTests(unittest.TestCase):
    """One poison profile must not stall fleet enqueue."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(self.folder.name) / "queue.sqlite3")})
        self.env.start()
        initialize_database()
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute("PRAGMA ignore_check_constraints=ON")
            db.execute(
                "INSERT INTO android_instances(id,name,status,bot_enabled,"
                "emulator_engine,created_at,updated_at) VALUES"
                "('slot-1','Slot 1','online',1,'LDPlayer',?,?)", (now, now))
            db.execute(
                "INSERT INTO network_guard_states(instance_id,connected,"
                "checked_at,updated_at) VALUES('slot-1',1,?,?)", (now, now))
            # Poison profile: cooldown_hours is not an integer.
            db.execute(
                "INSERT INTO nest_routine_profiles(nest_id,routine_key,enabled,"
                "sub_options_json,cooldown_hours,last_run_at,updated_at) VALUES"
                "('instance:slot-1','mail',1,'{}','not-a-number',?,?)",
                (now, now))
            # Healthy profile on the same slot.
            db.execute(
                "INSERT INTO nest_routine_profiles(nest_id,routine_key,enabled,"
                "sub_options_json,cooldown_hours,updated_at) VALUES"
                "('instance:slot-1','daily_quests',1,'{}',0,?)", (now,))

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def test_poison_profile_isolated_healthy_profile_enqueues(self):
        count = enqueue_due_tasks()
        self.assertEqual(count, 1)
        with connect() as db:
            rows = db.execute(
                "SELECT routine_key,status FROM automation_tasks").fetchall()
            logs = db.execute(
                "SELECT message FROM execution_logs").fetchall()
        self.assertEqual([(r["routine_key"], r["status"]) for r in rows],
                         [("daily_quests", "queued")])
        self.assertTrue(any("scheduler_item_isolated" in r["message"]
                            for r in logs))


class RosterDegradationTests(unittest.TestCase):
    """Beard spec: failure stops in place -- no skip, no switch, no close."""

    def run_roster(self, switch_results):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(folder.name) / "roster.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        initialize_database()
        scheduler = RotationScheduler.__new__(RotationScheduler)
        scheduler._lock = threading.RLock()
        scheduler._character_completed = {}
        scheduler._slot_paused = lambda instance_id: False
        characters = [
            {"id": "c1", "character_name": "Alpha", "game_state": "S1 State",
             "is_active": 1},
            {"id": "c2", "character_name": "Bravo", "game_state": "S1 State",
             "is_active": 0},
        ]
        row = {"console_path": "C:/LDPlayer/ldconsole.exe", "emulator_index": 0}
        switcher = unittest.mock.Mock()
        switcher.switch_to.side_effect = switch_results
        with patch("app.rotation_scheduler.CharacterSwitcher",
                   return_value=switcher), \
                patch("app.rotation_scheduler.record_execution_log") as record, \
                patch("app.rotation_scheduler.enqueue_due_tasks"), \
                patch("app.rotation_scheduler.stop_direct_runtime",
                      return_value=True), \
                patch("app.rotation_scheduler.start_watchdog",
                      return_value={"active": False}), \
                patch("app.main.harvester") as harvester:
            harvester.start.side_effect = RuntimeError("no harvester")
            result = scheduler._run_character_roster(
                "slot-1", row, characters, "adb", "serial", 5555,
                threading.Event(), threading.Event())
        return result, record, switcher

    def test_main_account_first_switch_only_after_success(self):
        result, _record, switcher = self.run_roster([{
            "verified": True, "switched": True, "already_active": False,
            "proof": {"identity_before": ["S1 State", "Alpha"],
                      "identity_after": ["S1 State", "Bravo"]}}])
        self.assertEqual(result["completed_count"], 2)
        self.assertEqual(result["main_account"], ["S1 State", "Alpha"])
        # Exactly one switch: Alpha (main, no switch) -> Bravo.
        switcher.switch_to.assert_called_once_with(
            "slot-1", "adb", "serial", "S1 State", "Bravo")

    def test_switch_failure_stops_roster_without_advancing(self):
        with self.assertRaises(RuntimeError) as caught:
            self.run_roster([{"verified": False, "reason": "card not found"}])
        self.assertIn("rotation_switch_identity_unproven_no_advance",
                      str(caught.exception))

    def test_switch_exception_stops_roster_without_advancing(self):
        with self.assertRaises(RuntimeError) as caught:
            self.run_roster([RuntimeError("adb exploded")])
        self.assertIn("rotation_switch_failed_no_advance",
                      str(caught.exception))


class TelemetryCodeTests(unittest.TestCase):
    def test_queue_failure_codes_stable(self):
        cases = {
            "Commander Intent preflight unavailable": "commander_plan_unavailable",
            "phase deferral expired": "phase_deferral_expired",
            "Character switch did not verify for Alpha": "character_switch_failed",
            "poison task parked": "poison_task",
            "SLOT PAUSED for 10 min": "slot_paused",
            "Slot auto-resumed after bounded pause": "slot_resumed",
            "Scheduler item failed and was isolated": "scheduler_item_isolated",
        }
        for message, code in cases.items():
            self.assertEqual(failure_code_for(message), code, message)

    def test_format_queue_event(self):
        line = format_queue_event("poison_task", routine="mail", task="t 1")
        self.assertIn("queue_event code=poison_task", line)
        self.assertIn("routine=mail", line)

    def test_fatal_signal_detection(self):
        self.assertTrue(is_fatal_slot_signal("device offline"))
        self.assertTrue(is_fatal_slot_signal("LDPlayer crashed"))
        self.assertFalse(is_fatal_slot_signal("monetization hard block"))
        self.assertFalse(is_fatal_slot_signal("OCR miss"))


if __name__ == "__main__":
    unittest.main()
