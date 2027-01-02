"""Structured telemetry: schema, taxonomy, lifecycle, stats, retention."""
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.database import connect, initialize_database
from app.runtime_worker import DirectADBExecutor, _block_direct_task, _claim_direct_task
from app.telemetry import (
    failure_code_for,
    finish_routine_run,
    outcome_for_failure,
    prune_routine_telemetry,
    recent_routine_runs,
    record_run_event,
    routine_stats,
    safe_record_run_event,
    start_routine_run,
)


class TelemetryTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db_path = Path(self.folder.name) / "telemetry.sqlite3"
        self.env = patch.dict(os.environ, {"MONKEY_BOT_DB": str(self.db_path)})
        self.env.start()
        initialize_database()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def insert_run(self, routine_key="mail", *, outcome="success",
                   started=None, duration_ms=1000, instance_id="slot-1",
                   failure_code=None, popup_count=0, dismissal_count=0):
        started = started or datetime.now(timezone.utc)
        run_id = start_routine_run(
            routine_key=routine_key, instance_id=instance_id,
            task_id=f"task-{run_id_suffix()}", now=started,
        )
        failure_class = None
        if outcome == "safety_block":
            failure_class = "safety"
        elif outcome in {"transient_failure", "timeout", "stopped"}:
            failure_class = "transient"
        elif outcome == "permanent_failure":
            failure_class = "permanent"
        finish_routine_run(
            run_id, outcome, failure_class=failure_class,
            failure_code=failure_code,
            error="synthetic failure" if outcome != "success" else None,
            popup_count=popup_count, dismissal_count=dismissal_count,
            duration_ms=duration_ms,
            now=started + timedelta(milliseconds=duration_ms),
        )
        return run_id


_counter = 0


def run_id_suffix():
    global _counter
    _counter += 1
    return _counter


class SchemaTests(TelemetryTestCase):
    def test_initialize_is_idempotent_and_adds_tables_to_old_db(self):
        # Simulate a pre-telemetry database, then migrate twice.
        old_path = Path(self.folder.name) / "old.sqlite3"
        raw = sqlite3.connect(old_path)
        raw.execute(
            "CREATE TABLE execution_logs (id INTEGER PRIMARY KEY, timestamp TEXT,"
            " instance_id TEXT, instance_name TEXT, routine TEXT, level TEXT,"
            " message TEXT)")
        raw.commit()
        raw.close()
        initialize_database(old_path)
        initialize_database(old_path)
        raw = sqlite3.connect(old_path)
        tables = {row[0] for row in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        raw.close()
        self.assertIn("routine_runs", tables)
        self.assertIn("routine_run_events", tables)
        self.assertIn("execution_logs", tables)


class FailureCodeTests(unittest.TestCase):
    def test_taxonomy_mapping(self):
        cases = {
            "Popup interrupter parked a offer popup: no control.": "popup_blocked",
            "wait-for-condition timed out after 8.0s waiting for Mail": "wait_timeout",
            "Direct execution stopped by operator.": "stopped",
            "Agent lease expired before completion.": "lease_expired",
            "Unknown routine key blocked.": "unknown_routine",
            "Routine is disabled or its profile is missing.": "routine_disabled",
            "Resource Guardian blocked 'Buy': Diamond policy.": "guardian_block",
            "HARD BLOCK: Diamond spend prompt detected.": "safety_monetization",
            "ADB command timed out after 15s.": "adb_timeout",
            "ADB tap command failed.": "adb_error",
            "Network Guard is not freshly verified": "network_guard",
            "Button Not Found: Collect was not visible.": "ocr_miss",
            "Could not verify step 2/3 (Claim) with live OCR confidence.": "ocr_miss",
            "Vision Intelligence 4.0: unexpected destination scene after Mail": "unverified_transition",
            "[shield_use_unverified] Use button was not OCR-confirmed": "shield_use_unverified",
            "[shield_outcome_unverified] no outcome evidence": "shield_outcome_unverified",
            "[shield_hud_unverified] Nest HUD not verified": "shield_hud_unverified",
            "[shield_timer_unreadable] timer could not be read": "shield_timer_unreadable",
            "[shield_entry_not_found] Bag not visible": "shield_entry_not_found",
            "shield_return_to_hud_unverified": "shield_return_to_hud_unverified",
            "something entirely novel happened": "unclassified_routine_failure",
        }
        for message, code in cases.items():
            self.assertEqual(failure_code_for(message), code, message)

    def test_no_spend_reassurance_is_not_monetization(self):
        self.assertEqual(
            failure_code_for("Shield response was not verified. No premium spend was attempted."),
            "unclassified_routine_failure",
        )

    def test_outcome_mapping(self):
        self.assertEqual(outcome_for_failure("wait-for-condition timed out", "transient"), "timeout")
        self.assertEqual(outcome_for_failure("stopped by operator", "transient"), "stopped")
        self.assertEqual(outcome_for_failure("Diamond spend prompt", "safety"), "safety_block")
        self.assertEqual(outcome_for_failure("Unknown routine", "permanent"), "permanent_failure")
        self.assertEqual(outcome_for_failure("OCR miss", "transient"), "transient_failure")


class RunLifecycleTests(TelemetryTestCase):
    def test_run_and_events_recorded(self):
        run_id = start_routine_run(
            routine_key="scan_characters", task_id="task-1",
            instance_id="slot-1", nest_id="character:char-1",
            character_id="char-1", character_name="Queen Bee", attempt=2)
        self.assertEqual(record_run_event(run_id, "run_started"), 1)
        self.assertEqual(
            record_run_event(run_id, "verified_tap", step_name="Characters",
                             scene_before="nest_hud", scene_after="characters",
                             duration_ms=420, detail={"success": True}), 2)
        self.assertTrue(finish_routine_run(
            run_id, "success", popup_count=1, dismissal_count=1))
        # Second finish is fenced.
        self.assertFalse(finish_routine_run(run_id, "success"))
        runs = recent_routine_runs(include_events=True)
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual(run["outcome"], "success")
        self.assertEqual(run["attempt"], 2)
        self.assertEqual(run["character_name"], "Queen Bee")
        self.assertIsNotNone(run["duration_ms"])
        self.assertEqual([e["event_type"] for e in run["events"]],
                         ["run_started", "verified_tap"])
        self.assertEqual(run["events"][1]["detail"], {"success": True})

    def _fake_executor(self, inner):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._telemetry_runs = {}
        import threading
        executor._telemetry_lock = threading.Lock()
        executor._clock = time.monotonic
        executor._last_telemetry_prune = time.monotonic()
        executor._execute_inner = inner
        return executor

    def _task_instance(self):
        return ({"id": "task-9", "routine_key": "mail", "nest_id": "nest-1",
                 "payload_json": '{"source":"routine_scheduler"}',
                 "attempt_count": 1},
                {"id": "slot-1"})

    def test_executor_records_success_with_popup_counts(self):
        def inner(task, instance, options, stop_event, rules):
            executor._record_popup_telemetry(
                "slot-1", popup_class="announcement", action="dismiss",
                success=True, control_label="close")
            executor._record_telemetry_event(
                "slot-1", "verified_tap", step_name="Mail",
                detail={"success": True})
            return {"verified": True, "tap_count": 3}

        executor = self._fake_executor(inner)
        task, instance = self._task_instance()
        result = executor.execute(task, instance, {})
        self.assertTrue(result["verified"])
        run = recent_routine_runs(include_events=True)[0]
        self.assertEqual(run["outcome"], "success")
        self.assertEqual(run["popup_count"], 1)
        self.assertEqual(run["dismissal_count"], 1)
        self.assertEqual(run["source"], "routine_scheduler")
        types = [e["event_type"] for e in run["events"]]
        self.assertEqual(types, ["run_started", "deadline_started", "popup", "verified_tap", "run_finished"])

    def test_executor_records_transient_and_safety_failures(self):
        task, instance = self._task_instance()

        def transient(task, instance, options, stop_event, rules):
            raise RuntimeError("Button Not Found: Collect was not visible.")

        executor = self._fake_executor(transient)
        with self.assertRaises(RuntimeError):
            executor.execute(task, instance, {})
        run = recent_routine_runs()[0]
        self.assertEqual(run["outcome"], "transient_failure")
        self.assertEqual(run["failure_class"], "transient")
        self.assertEqual(run["failure_code"], "ocr_miss")

        def safety(task, instance, options, stop_event, rules):
            raise RuntimeError("HARD BLOCK: Diamond spend prompt detected.")

        executor = self._fake_executor(safety)
        with self.assertRaises(RuntimeError):
            executor.execute(task, instance, {})
        run = recent_routine_runs()[0]
        self.assertEqual(run["outcome"], "safety_block")
        self.assertEqual(run["failure_class"], "safety")
        self.assertEqual(run["failure_code"], "safety_monetization")

    def test_executor_records_reported_failure_result(self):
        executor = self._fake_executor(
            lambda *args: {"success": False, "reason": "timer could not be read"})
        task, instance = self._task_instance()
        executor.execute(task, instance, {})
        run = recent_routine_runs()[0]
        self.assertEqual(run["outcome"], "transient_failure")
        self.assertEqual(run["failure_code"], "routine_reported_failure")

    def test_telemetry_write_failure_never_breaks_routine(self):
        executor = self._fake_executor(lambda *args: {"verified": True})
        task, instance = self._task_instance()
        with patch("app.telemetry.connect", side_effect=OSError("disk gone")):
            result = executor.execute(task, instance, {})
            self.assertIsNone(safe_record_run_event("run-x", "popup"))
        self.assertTrue(result["verified"])

    def test_retry_scheduling_event_linked_to_run(self):
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,endpoint,created_at,updated_at,emulator_engine,adb_port,bot_enabled)
                   VALUES('slot-1','Slot','online','127.0.0.1:5555',?,?,'monkeyemu',5555,1)""",
                (now, now))
            db.execute(
                """INSERT INTO network_guard_states (instance_id,connected,checked_at,updated_at)
                   VALUES('slot-1',1,?,?)""", (now, now))
            db.execute(
                """INSERT INTO nest_routine_profiles
                   (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at)
                   VALUES('nest-1','talents',1,'{}',24,?)""", (now,))
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,
                    max_attempts,created_at,updated_at,available_at)
                   VALUES('task-r','nest-1','talents','slot-1','queued','{}',0,5,?,?,?)""",
                (now, now, now))
        _claim_direct_task("task-r", "agent-a")
        run_id = start_routine_run(
            routine_key="talents", task_id="task-r", instance_id="slot-1")
        finish_routine_run(run_id, "transient_failure",
                           failure_class="transient", failure_code="ocr_miss",
                           error="Button Not Found")
        self.assertTrue(_block_direct_task(
            "task-r", "Button Not Found: Collect was not visible.", owner="agent-a"))
        run = recent_routine_runs(include_events=True)[0]
        retry_events = [e for e in run["events"] if e["event_type"] == "retry_scheduled"]
        self.assertEqual(len(retry_events), 1)
        self.assertEqual(retry_events[0]["detail"]["backoff_minutes"], 2)
        self.assertEqual(retry_events[0]["detail"]["failure_code"], "ocr_miss")


class AggregationTests(TelemetryTestCase):
    def test_success_rate_median_p95_and_failure_breakdown(self):
        now = datetime.now(timezone.utc)
        for index in range(10):
            self.insert_run(
                "mail", started=now - timedelta(hours=index),
                duration_ms=(index + 1) * 100)
        self.insert_run("mail", outcome="transient_failure",
                        failure_code="ocr_miss", started=now, duration_ms=500)
        self.insert_run("mail", outcome="transient_failure",
                        failure_code="ocr_miss", started=now, duration_ms=500)
        self.insert_run("mail", outcome="safety_block",
                        failure_code="safety_monetization",
                        started=now + timedelta(seconds=1),
                        duration_ms=500)
        # Outside 7d but inside 30d.
        self.insert_run("mail", outcome="transient_failure",
                        failure_code="wait_timeout",
                        started=now - timedelta(days=10), duration_ms=9000)

        stats = routine_stats(routine_key="mail", now=now)
        self.assertEqual(len(stats), 1)
        mail = stats[0]
        self.assertEqual(mail["windows"]["7d"]["runs"], 13)
        self.assertAlmostEqual(mail["success_rate_7d"], 10 / 13)
        self.assertEqual(mail["windows"]["30d"]["runs"], 14)
        self.assertEqual(mail["windows"]["all"]["runs"], 14)
        self.assertIsNotNone(mail["median_duration_ms"])
        self.assertIsNotNone(mail["p95_duration_ms"])
        self.assertEqual(mail["failure_code_breakdown_30d"]["ocr_miss"], 2)
        self.assertEqual(mail["failure_code_breakdown_30d"]["wait_timeout"], 1)
        self.assertEqual(mail["last_outcome"], "safety_block")
        self.assertFalse(mail["dev_verified_eligible"])

    def test_duration_percentiles_nearest_rank(self):
        now = datetime.now(timezone.utc)
        for index in range(10):
            self.insert_run("arena", started=now - timedelta(minutes=index),
                            duration_ms=(index + 1) * 100)
        arena = routine_stats(routine_key="arena", now=now)[0]
        self.assertEqual(arena["median_duration_ms"], 500)
        self.assertEqual(arena["p95_duration_ms"], 1000)

    def test_popup_survival_and_dismissal_rates(self):
        now = datetime.now(timezone.utc)
        self.insert_run("mail", started=now, popup_count=2, dismissal_count=2)
        self.insert_run("mail", outcome="transient_failure",
                        failure_code="popup_blocked", started=now,
                        popup_count=1, dismissal_count=0)
        self.insert_run("mail", started=now)  # no popup; excluded from survival
        mail = routine_stats(routine_key="mail", now=now)[0]
        self.assertEqual(mail["popup_count_30d"], 3)
        self.assertAlmostEqual(mail["popup_dismissal_rate_30d"], 2 / 3)
        self.assertAlmostEqual(mail["popup_survival_rate_30d"], 0.5)

    def test_dev_verified_eligibility_and_auto_revoke_condition(self):
        now = datetime.now(timezone.utc)
        # 49/50 = 98% over 7d -> eligible.
        for index in range(49):
            self.insert_run("scan_characters",
                            started=now - timedelta(hours=index))
        self.insert_run("scan_characters", outcome="transient_failure",
                        failure_code="ocr_miss", started=now)
        stats = routine_stats(routine_key="scan_characters", now=now)[0]
        self.assertTrue(stats["dev_verified_eligible"], stats["dev_verified_reason"])
        self.assertAlmostEqual(stats["success_rate_7d"], 0.98)

        # One more failure drops below 98% -> eligibility revoked.
        self.insert_run("scan_characters", outcome="transient_failure",
                        failure_code="ocr_miss", started=now)
        stats = routine_stats(routine_key="scan_characters", now=now)[0]
        self.assertFalse(stats["dev_verified_eligible"])
        self.assertIn("below", stats["dev_verified_reason"])

        # Perfect rate but too few runs -> not eligible.
        for index in range(10):
            self.insert_run("daily_login_rewards",
                            started=now - timedelta(hours=index))
        stats = routine_stats(routine_key="daily_login_rewards", now=now)[0]
        self.assertFalse(stats["dev_verified_eligible"])
        self.assertIn("more runs", stats["dev_verified_reason"])

    def test_instance_filter(self):
        now = datetime.now(timezone.utc)
        self.insert_run("mail", started=now, instance_id="slot-1")
        self.insert_run("mail", outcome="transient_failure",
                        failure_code="ocr_miss", started=now,
                        instance_id="slot-2")
        slot1 = routine_stats(instance_id="slot-1", now=now)[0]
        self.assertEqual(slot1["windows"]["all"]["runs"], 1)
        self.assertEqual(slot1["success_rate_7d"], 1.0)


class RetentionTests(TelemetryTestCase):
    def test_prune_expired_and_excess_but_never_running(self):
        now = datetime.now(timezone.utc)
        old = self.insert_run("mail", started=now - timedelta(days=100))
        record_run_event(old, "verified_tap")
        recent = self.insert_run("mail", started=now - timedelta(days=1))
        running = start_routine_run(
            routine_key="mail", instance_id="slot-1",
            now=now - timedelta(days=200))
        result = prune_routine_telemetry(now=now, retention_days=90)
        self.assertEqual(result["expired_deleted"], 1)
        remaining_ids = {run["run_id"] for run in recent_routine_runs(limit=10)}
        self.assertEqual(remaining_ids, {recent, running})
        with connect() as db:
            events = db.execute(
                "SELECT COUNT(*) FROM routine_run_events WHERE run_id=?",
                (old,)).fetchone()[0]
        self.assertEqual(events, 0)  # cascade

        for index in range(5):
            self.insert_run("arena", started=now - timedelta(hours=index))
        result = prune_routine_telemetry(now=now, retention_days=90, max_rows=3)
        self.assertGreaterEqual(result["excess_deleted"], 3)
        remaining = recent_routine_runs(limit=10)
        self.assertTrue(any(run["run_id"] == running for run in remaining))


class ApiTests(TelemetryTestCase):
    def test_stats_endpoint_functions(self):
        from app.main import telemetry_recent_runs, telemetry_routine_stats
        self.insert_run("mail")
        payload = telemetry_routine_stats(routine_key="mail")
        self.assertEqual(payload["routines"][0]["routine_key"], "mail")
        self.assertEqual(payload["routines"][0]["success_rate_7d"], 1.0)
        runs_payload = telemetry_recent_runs(limit=5, include_events=True)
        self.assertEqual(len(runs_payload["runs"]), 1)


if __name__ == "__main__":
    unittest.main()
