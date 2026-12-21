"""Ceiling Tranche A #2: per-routine deadlines + cancellation."""
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.database import connect, initialize_database
from app.routine_deadlines import (
    DeadlineContext,
    RoutineCancelledError,
    RoutineDeadlineError,
    bump_generation,
    resolve_deadline_seconds,
)
from app.runtime_worker import (
    DirectADBExecutor,
    DirectRuntimeManager,
    _block_direct_task,
    _claim_direct_task,
    _finish_direct_task,
    classify_failure,
)
from app.telemetry import failure_code_for, outcome_for_failure
from app.wait_for_condition import WaitTimeoutError, wait_for_condition


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ResolveDeadlineTests(unittest.TestCase):
    def test_category_and_override_defaults(self):
        self.assertEqual(resolve_deadline_seconds("mail"), 180.0)       # flyer
        self.assertEqual(resolve_deadline_seconds("arena"), 1800.0)     # long
        self.assertEqual(resolve_deadline_seconds("scan_characters"), 1200.0)
        self.assertEqual(resolve_deadline_seconds("talents"), 600.0)    # Daily & Base
        self.assertEqual(resolve_deadline_seconds("gather_resources"), 900.0)
        self.assertEqual(resolve_deadline_seconds("unknown_thing"), 600.0)

    def test_options_and_rules_override(self):
        self.assertEqual(
            resolve_deadline_seconds("arena", {"deadline_seconds": 42}), 42.0)
        self.assertEqual(
            resolve_deadline_seconds(
                "arena", {}, {"routine_deadlines": {"arena": 900}}), 900.0)
        self.assertEqual(
            resolve_deadline_seconds(
                "talents", {}, {"routine_deadlines": {"default": 300}}), 300.0)
        # Options beat rules; garbage is ignored, values are clamped.
        self.assertEqual(
            resolve_deadline_seconds(
                "arena", {"deadline_seconds": "junk"},
                {"routine_deadlines": {"arena": 900}}), 900.0)
        self.assertEqual(
            resolve_deadline_seconds("arena", {"deadline_seconds": 999999}),
            7200.0)


class DeadlineContextTests(unittest.TestCase):
    def test_expiry_raises_deadline_error(self):
        clock = FakeClock()
        ctx = DeadlineContext("mail", 60, clock=clock)
        ctx.check()
        clock.now += 61
        self.assertTrue(ctx.expired())
        with self.assertRaises(RoutineDeadlineError):
            ctx.check("capture")

    def test_operator_stop_semantics_preserved(self):
        stop = threading.Event()
        ctx = DeadlineContext("mail", 60, stop_event=stop)
        stop.set()
        with self.assertRaisesRegex(
                RuntimeError, "Direct execution stopped by operator"):
            ctx.check()

    def test_cancel_and_generation(self):
        ctx = DeadlineContext("mail", 600, instance_id="slot-gen")
        ctx.cancel("scheduler quarantine")
        with self.assertRaises(RoutineCancelledError):
            ctx.check()

        ctx2 = DeadlineContext("mail", 600, instance_id="slot-gen2")
        bump_generation("slot-gen2", "watchdog relaunch")
        with self.assertRaises(RoutineCancelledError):
            ctx2.check("tap")

    def test_sleep_never_past_deadline(self):
        clock = FakeClock()
        ctx = DeadlineContext("mail", 5, clock=clock)
        with self.assertRaises(RoutineDeadlineError):
            ctx.sleep(60, sleeper=clock.sleep)
        self.assertLessEqual(clock.now, 1005.25)

    def test_classification_and_telemetry_codes(self):
        deadline_msg = str(RoutineDeadlineError("arena", 1800, 1801))
        self.assertEqual(classify_failure(deadline_msg), "transient")
        self.assertEqual(failure_code_for(deadline_msg), "routine_deadline")
        self.assertEqual(
            outcome_for_failure(deadline_msg, "transient"), "timeout")
        cancelled_msg = str(RoutineCancelledError("watchdog relaunch"))
        self.assertEqual(classify_failure(cancelled_msg), "transient")
        self.assertEqual(failure_code_for(cancelled_msg), "routine_cancelled")
        self.assertEqual(
            outcome_for_failure(cancelled_msg, "transient"),
            "transient_failure")
        # Stopped stays distinct from timeout.
        self.assertEqual(
            outcome_for_failure(
                "Direct execution stopped by operator.", "transient"),
            "stopped")


class WaitDeadlineTests(unittest.TestCase):
    def test_wait_capped_by_routine_deadline(self):
        clock = FakeClock()
        ctx = DeadlineContext("mail", 3, clock=clock)
        polls = []

        def capture():
            polls.append(clock.now)
            return {"scene": "loading"}

        with self.assertRaises(RoutineDeadlineError):
            wait_for_condition(
                capture, lambda _: False, timeout=60, deadline=ctx,
                clock=clock, sleep=clock.sleep, description="screen")
        # Wait gave up at the routine deadline, not its own 60s timeout.
        self.assertLessEqual(clock.now, 1003.5)

    def test_wait_timeout_still_plain_when_deadline_roomy(self):
        clock = FakeClock()
        ctx = DeadlineContext("mail", 600, clock=clock)
        with self.assertRaises(WaitTimeoutError):
            wait_for_condition(
                lambda: {"scene": "loading"}, lambda _: False, timeout=2,
                deadline=ctx, clock=clock, sleep=clock.sleep,
                description="screen")

    def test_stop_interrupts_wait(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(
                RuntimeError, "Direct execution stopped by operator"):
            wait_for_condition(
                lambda: {}, lambda _: False, timeout=60, stop_event=stop,
                description="screen")


class FlyerDeadlineTests(unittest.TestCase):
    def _machine(self, ctx):
        from app.routines.base import BaseRoutineStateMachine
        return BaseRoutineStateMachine(
            "mail",
            capture=lambda: Image.new("RGB", (100, 100)),
            tap=lambda x, y, label: None,
            swipe=lambda *a, **k: None,
            inspect=lambda: [],
            deadline_context=ctx,
        )

    def test_tap_and_capture_boundaries(self):
        clock = FakeClock()
        ctx = DeadlineContext("mail", 10, clock=clock)
        machine = self._machine(ctx)
        machine.tap_normalized(0.5, 0.5, "Mail")  # inside deadline: fine
        clock.now += 11
        with self.assertRaises(RoutineDeadlineError):
            machine.tap_normalized(0.5, 0.5, "Mail")
        with self.assertRaises(RoutineDeadlineError):
            machine._frame()


class ExecutorDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict(
            os.environ,
            {"MONKEY_BOT_DB": str(Path(self.folder.name) / "runtime.sqlite3")})
        self.env.start()
        initialize_database()
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,endpoint,created_at,updated_at,
                    emulator_engine,adb_port,bot_enabled)
                   VALUES('slot-1','Slot','online','127.0.0.1:5555',?,?,
                          'monkeyemu',5555,1)""", (now, now))
            db.execute(
                """INSERT INTO network_guard_states
                   (instance_id,connected,checked_at,updated_at)
                   VALUES('slot-1',1,?,?)""", (now, now))
            db.execute(
                """INSERT INTO nest_routine_profiles
                   (nest_id,routine_key,enabled,sub_options_json,
                    cooldown_hours,updated_at)
                   VALUES('nest-1','talents',1,'{}',24,?)""", (now,))

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def _queue_and_claim(self, task_id="task-1"):
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,payload_json,
                    attempt_count,max_attempts,created_at,updated_at,
                    available_at)
                   VALUES(?,'nest-1','talents','slot-1','queued','{}',
                          0,5,?,?,?)""", (task_id, now, now, now))
        return _claim_direct_task(task_id, "agent-1")

    def test_executor_deadline_aborts_at_boundary(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._clock = time.monotonic
        executor._sleep = time.sleep
        executor._telemetry_runs = {}
        executor._telemetry_lock = threading.Lock()
        executor._last_telemetry_prune = 0.0

        def slow_inner(task, instance, options, stop_event, rules):
            # Simulate a routine looping on capture boundaries.
            for _ in range(200):
                executor._check_deadline(str(instance["id"]), "capture")
                time.sleep(0.02)
            return {"success": True}

        executor._execute_inner = slow_inner
        task = {"id": "task-x", "routine_key": "mail", "nest_id": "nest-1",
                "payload_json": "{}"}
        instance = {"id": "slot-1"}
        with self.assertRaises(RoutineDeadlineError):
            executor.execute(task, instance, {"deadline_seconds": 0.15})
        # Registry cleaned up after the abort.
        self.assertIsNone(executor._active_deadline("slot-1"))
        # Telemetry recorded a timeout outcome with the deadline code.
        with connect() as db:
            row = db.execute(
                "SELECT outcome,failure_code,duration_ms FROM routine_runs "
                "ORDER BY started_at DESC LIMIT 1").fetchone()
        self.assertEqual(row["outcome"], "timeout")
        self.assertEqual(row["failure_code"], "routine_deadline")
        self.assertIsNotNone(row["duration_ms"])

    def test_normal_routine_unaffected(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._clock = time.monotonic
        executor._sleep = time.sleep
        executor._telemetry_runs = {}
        executor._telemetry_lock = threading.Lock()
        executor._last_telemetry_prune = 0.0
        executor._execute_inner = (
            lambda task, instance, options, stop_event, rules:
            {"success": True, "verified": True})
        result = executor.execute(
            {"id": "task-y", "routine_key": "mail", "nest_id": "nest-1",
             "payload_json": "{}"},
            {"id": "slot-1"}, {})
        self.assertTrue(result["success"])

    def test_scheduler_timeout_quarantine_and_fencing(self):
        context = self._queue_and_claim()
        self.assertIsNotNone(context)
        context["options"] = {"deadline_seconds": 0.2}
        release = threading.Event()

        class StubbornExecutor:
            def execute(self, task, instance, options, stop_event, rules):
                release.wait(5)  # ignores every boundary
                return {"success": True, "verified": True}

            def cancel_routine(self, instance_id, reason):
                return True

        manager = DirectRuntimeManager(executor=StubbornExecutor())
        manager.deadline_grace_seconds = 0.1
        with self.assertRaises(RoutineDeadlineError):
            manager._execute_task_with_deadline(
                "slot-1", "task-1", context, threading.Event(), "agent-1")
        # Slot quarantined while the zombie thread lives.
        self.assertTrue(manager._slot_quarantined("slot-1"))
        # Caller marks transient timeout; retry is scheduled (backoff),
        # profile cooldown untouched.
        self.assertTrue(_block_direct_task(
            "task-1",
            str(RoutineDeadlineError("talents", 0.2, 0.3)),
            owner="agent-1"))
        with connect() as db:
            task = dict(db.execute(
                "SELECT * FROM automation_tasks WHERE id='task-1'"
            ).fetchone())
            profile = dict(db.execute(
                "SELECT * FROM nest_routine_profiles WHERE nest_id='nest-1'"
            ).fetchone())
        self.assertEqual(task["status"], "queued")
        self.assertIsNone(task["claimed_by"])
        self.assertIsNone(profile["last_run_at"])
        # Zombie's late finish is fenced and cannot overwrite the retry.
        self.assertFalse(_finish_direct_task(
            "task-1", context, {"success": True}, owner="agent-1"))
        release.set()
        deadline = time.monotonic() + 5
        while manager._slot_quarantined("slot-1"):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)


class StrikeFirstCapTests(unittest.TestCase):
    def test_claim_loop_capped(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._clock = time.monotonic
        executor._sleep = lambda s: None
        taps = []
        inspection = {"text": "Phase 1 Claim", "regions": []}
        executor._best_region = (
            lambda insp, labels: {"label": labels[0]} if labels else None)
        executor._green_button_region = lambda insp, region: True
        executor._event_safe_tap = (
            lambda *a, **k: (taps.append(1), inspection)[1])
        executor._claim_event_red_dot_milestones = (
            lambda *a, **k: (inspection, 0))
        executor._safe_swipe_page = lambda *a, **k: None
        _insp, result = executor._run_strike_first(
            "slot-1", "Strike First", "adb", "serial", inspection, [],
            threading.Event())
        # 10 phases x (phase tap + <=25 claim taps + back tap) bounded.
        self.assertLessEqual(result["claims"], 10 * 25)
        self.assertLess(len(taps), 300)


class ADBTotalDeadlineTests(unittest.TestCase):
    def test_slow_drip_read_hits_total_deadline(self):
        from app.adb_transport import ADBSocketClient

        class DripSocket:
            def __init__(self):
                self.timeout = None

            def settimeout(self, value):
                self.timeout = value

            def recv(self, size):
                time.sleep(0.05)
                return b"x"  # one byte per recv, forever

        client = ADBSocketClient(timeout=0.12)
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            client._read_exact(
                DripSocket(), 100, deadline_at=started + 0.12)
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()
