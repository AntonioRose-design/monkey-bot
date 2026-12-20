"""Reliability fixes 1+2: failure-policy split and lease heartbeat/fencing."""
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.database import connect, initialize_database
from app.runtime_worker import (
    _LeaseHeartbeat,
    _block_direct_task,
    _claim_direct_task,
    _finish_direct_task,
    _renew_task_lease,
    classify_failure,
    enqueue_due_tasks,
)


class ClassifyFailureTests(unittest.TestCase):
    def test_safety_patterns(self):
        for message in (
            "HARD BLOCK: Diamond spend prompt detected in a shop.",
            "monetization / Diamond purchase surface detected; action stopped.",
            "Resource Guardian blocked 'Buy': Diamond policy.",
            "Daily Login Rewards paid-control guard blocked this tap.",
            "Universal action solver never taps inside a monetization overlay.",
        ):
            self.assertEqual(classify_failure(message), "safety", message)

    def test_transient_default(self):
        for message in (
            "Button Not Found: Collect button region was not visible.",
            "No transition verified after tap; observed modal_dialog.",
            "ADB command timed out after 15s.",
            "Shield response was not verified. No premium spend was attempted.",
        ):
            self.assertEqual(classify_failure(message), "transient", message)

    def test_permanent_patterns(self):
        self.assertEqual(classify_failure("Unknown routine key blocked."), "permanent")
        self.assertEqual(classify_failure("Routine is disabled or its profile is missing."), "permanent")


class FailurePolicyLeaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict(
            os.environ, {"MONKEY_BOT_DB": str(Path(self.folder.name) / "runtime.sqlite3")})
        self.env.start()
        initialize_database()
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

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def _queue_task(self, task_id="task-1", attempt_count=0, max_attempts=3):
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,
                    max_attempts,created_at,updated_at,available_at)
                   VALUES(?,'nest-1','talents','slot-1','queued','{}',?,?,?,?,?)""",
                (task_id, attempt_count, max_attempts, now, now, now))

    def _task(self, task_id="task-1"):
        with connect() as db:
            return dict(db.execute(
                "SELECT * FROM automation_tasks WHERE id=?", (task_id,)).fetchone())

    def _profile(self):
        with connect() as db:
            return dict(db.execute(
                "SELECT * FROM nest_routine_profiles WHERE nest_id='nest-1'").fetchone())

    def test_claim_marks_running_with_lease(self):
        self._queue_task()
        context = _claim_direct_task("task-1", "agent-a")
        self.assertIsNotNone(context)
        task = self._task()
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["claimed_by"], "agent-a")
        self.assertEqual(task["attempt_count"], 1)
        self.assertIsNotNone(task["lease_expires_at"])

    def test_transient_failure_requeues_with_backoff_no_cooldown(self):
        self._queue_task()
        _claim_direct_task("task-1", "agent-a")
        before = datetime.now(timezone.utc)
        self.assertTrue(_block_direct_task(
            "task-1", "Button Not Found: Collect was not visible.", owner="agent-a"))
        task = self._task()
        self.assertEqual(task["status"], "queued")
        self.assertIsNone(task["claimed_by"])
        available = datetime.fromisoformat(task["available_at"])
        # First retry backoff is ~2 minutes, not the 24h profile cooldown.
        self.assertGreaterEqual(available, before + timedelta(minutes=1, seconds=50))
        self.assertLess(available, before + timedelta(minutes=3))
        profile = self._profile()
        self.assertIsNone(profile["last_run_at"])
        self.assertEqual(profile["last_status"], "retry_scheduled")

    def test_safety_failure_still_suppresses_with_cooldown(self):
        self._queue_task()
        _claim_direct_task("task-1", "agent-a")
        self.assertTrue(_block_direct_task(
            "task-1", "HARD BLOCK: Diamond spend prompt detected.", owner="agent-a"))
        task = self._task()
        self.assertEqual(task["status"], "blocked")
        profile = self._profile()
        self.assertIsNotNone(profile["last_run_at"])
        self.assertEqual(profile["last_status"], "blocked")

    def test_transient_retries_exhaust_at_max_attempts(self):
        self._queue_task(attempt_count=2, max_attempts=3)
        _claim_direct_task("task-1", "agent-a")  # attempt 3 of 3
        self.assertTrue(_block_direct_task(
            "task-1", "OCR miss: expected scene not verified.", owner="agent-a"))
        task = self._task()
        self.assertEqual(task["status"], "blocked")
        self.assertIsNotNone(self._profile()["last_run_at"])

    def test_backoff_grows_with_attempt(self):
        self._queue_task(attempt_count=1, max_attempts=5)
        _claim_direct_task("task-1", "agent-a")  # attempt 2
        before = datetime.now(timezone.utc)
        _block_direct_task("task-1", "Screen transition not verified.", owner="agent-a")
        available = datetime.fromisoformat(self._task()["available_at"])
        self.assertGreaterEqual(available, before + timedelta(minutes=4, seconds=50))
        self.assertLess(available, before + timedelta(minutes=6))

    def test_lease_renewal_extends_and_fences(self):
        self._queue_task()
        _claim_direct_task("task-1", "agent-a")
        with connect() as db:
            db.execute("UPDATE automation_tasks SET lease_expires_at=? WHERE id='task-1'",
                       ((datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),))
        self.assertTrue(_renew_task_lease("task-1", "agent-a"))
        lease = datetime.fromisoformat(self._task()["lease_expires_at"])
        self.assertGreater(lease, datetime.now(timezone.utc) + timedelta(minutes=4))
        self.assertFalse(_renew_task_lease("task-1", "agent-b"))

    def test_finish_and_block_fencing_reject_stale_owner(self):
        self._queue_task()
        context = _claim_direct_task("task-1", "agent-a")
        self.assertFalse(_finish_direct_task(
            "task-1", context, {"verified": True}, owner="agent-b"))
        self.assertEqual(self._task()["status"], "running")
        self.assertFalse(_block_direct_task(
            "task-1", "OCR miss.", owner="agent-b"))
        self.assertEqual(self._task()["status"], "running")
        self.assertTrue(_finish_direct_task(
            "task-1", context, {"verified": True}, owner="agent-a"))
        self.assertEqual(self._task()["status"], "completed")

    def test_heartbeat_keeps_long_routine_from_requeue(self):
        self._queue_task()
        _claim_direct_task("task-1", "agent-a")
        # Simulate a lease about to expire, then heartbeat with a short
        # interval while the scheduler sweep runs past the original expiry.
        with connect() as db:
            db.execute("UPDATE automation_tasks SET lease_expires_at=? WHERE id='task-1'",
                       ((datetime.now(timezone.utc) + timedelta(milliseconds=300)).isoformat(),))
        with _LeaseHeartbeat("task-1", "agent-a", interval_seconds=0.1):
            time.sleep(0.6)
            enqueue_due_tasks()
        task = self._task()
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["claimed_by"], "agent-a")

    def test_expired_running_lease_is_requeued(self):
        self._queue_task()
        _claim_direct_task("task-1", "agent-a")
        with connect() as db:
            db.execute("UPDATE automation_tasks SET lease_expires_at=? WHERE id='task-1'",
                       ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),))
        enqueue_due_tasks()
        task = self._task()
        self.assertEqual(task["status"], "queued")
        self.assertIsNone(task["claimed_by"])


if __name__ == "__main__":
    unittest.main()
