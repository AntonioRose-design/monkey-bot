"""Execution-path tests: AUTOMATIC failure labeling + queue/BOT honesty.

Antonio 2026-12-24: Jungle Vision failure labeling is automatic, no
manual Label Failure step. Live stall: rotation "started" for 6
characters, Daily Quest queued not running, BOT OFF.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.failure_dataset import (
    FailureDataset, auto_label_failure_frame, derive_expected_observed)
from app.resource_capacity import plan_rotation_capacity


class AutoLabelDatasetTests(unittest.TestCase):
    def test_auto_label_carries_scene_expected_observed_code_and_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = FailureDataset(Path(tmp) / "failure_dataset")
            rec = ds.add_auto_label(
                routine="daily_quests", scene="mail",
                expected="Collect quest rewards and return to the nest.",
                failure_code="button_not_found", failure_class="transient",
                error="Button Not Found: Claim All region was not visible "
                      "(expected quest_rewards).",
                instance_id="inst-1", task_id="task-1",
                ocr_text="Mail Claim All token=sekrit",
                ocr_regions=[{"label": "Claim All", "confidence": 91.2,
                              "x_pct": 0.5, "y_pct": 0.8,
                              "api_key": "sekrit"}],
                screenshot_bytes=b"\x89PNGfake-frame")
            self.assertFalse(rec["duplicate"])
            self.assertEqual(rec["source"], "automatic")
            self.assertEqual(rec["label_kind"], "auto_failure")
            self.assertEqual(rec["scene"], "mail")
            self.assertEqual(rec["observed_scene"], "mail")
            self.assertIn("quest rewards", rec["expected"])
            self.assertIn("scene=mail", rec["observed"])
            self.assertIn("Claim All", rec["observed"])
            self.assertEqual(rec["failure_code"], "button_not_found")
            self.assertEqual(rec["ocr_evidence"]["labels"], ["Claim All"])
            self.assertNotIn("sekrit", str(rec["ocr_evidence"]["regions"]))
            self.assertFalse(rec["verified"])
            self.assertFalse(rec["golden_regression"])
            self.assertFalse(rec["tap_authority"])
            self.assertIsNone(rec["correct_control"])
            self.assertTrue(rec["screenshot"].startswith("auto_failure_"))
            # Auto labels are never golden cases.
            self.assertEqual(ds.golden_cases(), [])
            self.assertEqual(ds.counts()["auto_count"], 1)
            self.assertEqual(ds.counts()["manual_count"], 0)
            # Identical failure dedupes instead of growing the dataset.
            again = ds.add_auto_label(
                routine="daily_quests", scene="mail",
                failure_code="button_not_found",
                error="Button Not Found: Claim All region was not visible "
                      "(expected quest_rewards).",
                screenshot_bytes=b"\x89PNGfake-frame")
            self.assertTrue(again["duplicate"])
            self.assertEqual(len(ds.list_labels()), 1)

    def test_expected_observed_derivation_is_grounded(self):
        expected, observed = derive_expected_observed(
            "Transition not verified (expected nest_overview), observed mail",
            scene="mail", ocr_labels=["Mail", "Claim"])
        self.assertEqual(expected, "nest_overview")
        self.assertIn("scene=mail", observed)
        self.assertIn("Mail", observed)

    def test_auto_label_helper_never_raises_and_honors_opt_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("not a directory", encoding="utf-8")
            with patch.dict(os.environ, {
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(blocker / "ds")}):
                self.assertIsNone(auto_label_failure_frame(
                    routine="daily_quests", scene="mail",
                    failure_code="x", error="boom"))
            with patch.dict(os.environ, {
                    "MONKEY_BOT_AUTO_FAILURE_LABELING": "0",
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(Path(tmp) / "ds")}):
                self.assertIsNone(auto_label_failure_frame(
                    routine="daily_quests", error="boom"))
                self.assertFalse((Path(tmp) / "ds").exists())


def _executor(tmp, inner):
    from app.runtime_worker import DirectADBExecutor
    executor = DirectADBExecutor.__new__(DirectADBExecutor)
    executor._last_inspections = {}
    executor._begin_telemetry_run = lambda task, instance: {
        "instance_id": instance.get("id"), "routine_key": task.get("routine_key")}
    executor._finish_telemetry_run = lambda *args, **kwargs: None
    executor._record_telemetry_event = lambda *args, **kwargs: None
    executor._execute_inner = inner
    return executor


def _inspection():
    from PIL import Image
    return {
        "image": Image.new("RGB", (900, 1600), (20, 30, 40)),
        "text": "Quests Daily Quest Claim",
        "regions": [{"label": "Daily Quest", "confidence": 88.0,
                     "left": 100, "top": 200, "width": 200, "height": 60}],
        "vision_intelligence_v4": {"scene": "quest_rewards"},
        "vision_intelligence": {"screen_state": "sub_menu"},
    }


class ExecutorAutoLabelTests(unittest.TestCase):
    def test_exception_failure_is_auto_labeled_with_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            def inner(task, instance, options, stop_event, rules):
                executor._last_inspections[instance["id"]] = _inspection()
                raise RuntimeError(
                    "Button Not Found: Claim button region was not visible.")
            executor = _executor(tmp, inner)
            with patch.dict(os.environ, {
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(Path(tmp) / "ds")}):
                with self.assertRaisesRegex(RuntimeError, "Button Not Found"):
                    executor.execute(
                        {"id": "task-9", "routine_key": "daily_quests"},
                        {"id": "inst-9"}, {}, None, None)
            labels = FailureDataset(Path(tmp) / "ds").list_labels()
            self.assertEqual(len(labels), 1)
            rec = labels[0]
            self.assertEqual(rec["source"], "automatic")
            self.assertEqual(rec["routine"], "daily_quests")
            self.assertEqual(rec["scene"], "quest_rewards")
            self.assertIn("scene=quest_rewards", rec["observed"])
            self.assertIn("Daily Quest", rec["observed"])
            self.assertTrue(rec["expected"])
            self.assertTrue(rec["failure_code"])
            self.assertEqual(rec["instance_id"], "inst-9")
            self.assertEqual(rec["task_id"], "task-9")
            self.assertTrue(rec["screenshot"])
            frame = Path(tmp) / "ds" / "screenshots" / rec["screenshot"]
            self.assertTrue(frame.is_file())
            self.assertGreater(frame.stat().st_size, 0)

    def test_success_false_result_is_auto_labeled(self):
        with tempfile.TemporaryDirectory() as tmp:
            def inner(task, instance, options, stop_event, rules):
                executor._last_inspections[instance["id"]] = _inspection()
                return {"success": False, "executor": "ooda_agent_loop",
                        "reason": "OODA goal stopped safely: no claim evidence"}
            executor = _executor(tmp, inner)
            with patch.dict(os.environ, {
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(Path(tmp) / "ds")}):
                result = executor.execute(
                    {"id": "task-2", "routine_key": "quest_rewards"},
                    {"id": "inst-2"}, {}, None, None)
            self.assertFalse(result["success"])
            labels = FailureDataset(Path(tmp) / "ds").list_labels()
            self.assertEqual(len(labels), 1)
            self.assertEqual(labels[0]["routine"], "quest_rewards")
            self.assertTrue(labels[0]["failure_code"])

    def test_failure_before_any_frame_still_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            def inner(task, instance, options, stop_event, rules):
                raise RuntimeError("ADB serial could not be resolved.")
            executor = _executor(tmp, inner)
            with patch.dict(os.environ, {
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(Path(tmp) / "ds")}):
                with self.assertRaises(RuntimeError):
                    executor.execute(
                        {"id": "task-3", "routine_key": "daily_quests"},
                        {"id": "inst-3"}, {}, None, None)
            labels = FailureDataset(Path(tmp) / "ds").list_labels()
            self.assertEqual(len(labels), 1)
            self.assertEqual(labels[0]["scene"], "unknown_no_frame")
            self.assertIsNone(labels[0]["screenshot"])

    def test_labeling_failure_never_masks_routine_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("x", encoding="utf-8")

            def inner(task, instance, options, stop_event, rules):
                raise RuntimeError("original routine failure")
            executor = _executor(tmp, inner)
            with patch.dict(os.environ, {
                    "MONKEY_BOT_FAILURE_DATASET_DIR": str(blocker / "ds")}):
                with self.assertRaisesRegex(
                        RuntimeError, "original routine failure"):
                    executor.execute(
                        {"id": "task-4", "routine_key": "daily_quests"},
                        {"id": "inst-4"}, {}, None, None)


class QueueAdmissionTests(unittest.TestCase):
    def test_budget_zero_plan_has_named_code(self):
        plan = plan_rotation_capacity(1, {
            "logical_cpus": 16, "available_memory_mb": 900})
        self.assertEqual(plan["effective_concurrency"], 0)
        self.assertFalse(plan["admitted"])
        self.assertEqual(plan["failure_code"], "host_budget_zero")
        admitted = plan_rotation_capacity(1, {
            "logical_cpus": 16, "available_memory_mb": 3122})
        self.assertEqual(admitted["effective_concurrency"], 1)
        self.assertIsNone(admitted["failure_code"])

    def test_rotation_status_queued_not_running_named(self):
        from app.rotation_scheduler import RotationScheduler
        scheduler = RotationScheduler(slot_runner=lambda *a: {})
        scheduler._instance_ids = ["inst-1"]
        scheduler._requested_max_slots = 1
        scheduler._max_slots = 0
        scheduler._capacity_plan = {
            "effective_concurrency": 0, "admitted": False,
            "failure_code": "host_budget_zero",
            "message": "Not enough free RAM for even one guest."}
        scheduler._slots = {"inst-1": {
            "instance_id": "inst-1", "state": "queued", "queue_position": 1,
            "running_slot": None, "message": "Waiting",
            "failure_code": None}}
        scheduler._thread = Mock(is_alive=lambda: True)
        status = scheduler.status()
        self.assertTrue(status["active"])
        self.assertFalse(status["running"])
        self.assertEqual(status["queued_count"], 1)
        self.assertEqual(status["failure_code"], "host_budget_zero")
        self.assertFalse(status["admission"]["admitted"])
        self.assertIn("NOT running", status["admission"]["message"])
        self.assertEqual(status["slots"][0]["failure_code"],
                         "host_budget_zero")
        self.assertIn("BOT stays OFF", status["slots"][0]["message"])

    def test_capacity_recovery_admits_queued_slots(self):
        from app import rotation_scheduler as module
        scheduler = module.RotationScheduler(slot_runner=lambda *a: {})
        scheduler._requested_max_slots = 2
        scheduler._zero_budget_logged = True
        plan = {"effective_concurrency": 1, "admitted": True,
                "failure_code": None}
        with patch.object(module, "plan_rotation_capacity",
                          return_value=plan), \
                patch.object(module, "record_execution_log") as log:
            scheduler._refresh_capacity()
        self.assertEqual(scheduler._max_slots, 1)
        self.assertFalse(scheduler._zero_budget_logged)
        self.assertTrue(any("recovered" in str(call)
                            for call in log.call_args_list))

    def test_start_bot_response_queued_waiting_host_is_honest(self):
        from app.main import _character_rotation_response
        queued = _character_rotation_response("inst-1", 6, {
            "slots": [{"instance_id": "inst-1", "state": "queued",
                       "failure_code": "host_budget_zero",
                       "message": "[host_budget_zero] Queued but NOT running"}],
            "admission": {"effective_concurrency": 0,
                          "failure_code": "host_budget_zero",
                          "message": "[host_budget_zero] Queued but NOT running"},
            "capacity": {"effective_concurrency": 0},
        })
        self.assertFalse(queued["execution_started"])
        self.assertEqual(queued["status"], "queued_waiting_host")
        self.assertEqual(queued["failure_code"], "host_budget_zero")
        self.assertFalse(queued["bot_enabled"])
        self.assertIn("NOT running yet", queued["message"])
        self.assertIn("6", queued["message"])
        running = _character_rotation_response("inst-1", 6, {
            "slots": [{"instance_id": "inst-1", "state": "running"}],
            "admission": {"effective_concurrency": 1, "failure_code": None},
        })
        self.assertTrue(running["execution_started"])
        self.assertEqual(running["status"], "running")


class QueuedCandidateTests(unittest.TestCase):
    def test_manual_run_now_is_candidate_regardless_of_active_character(self):
        from app.database import connect, initialize_database
        from app.runtime_worker import _queued_candidates
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "queue.sqlite3"
            with patch.dict(os.environ, {"MONKEY_BOT_DB": str(db_path)}):
                initialize_database()
                now = "2026-12-24T18:00:00+00:00"
                with connect() as db:
                    db.execute(
                        """INSERT INTO android_instances
                           (id,name,provider,status,created_at,updated_at)
                           VALUES('inst-1','Slot 1','LDPlayer','online',?,?)""",
                        (now, now))
                    for task_id, nest, payload in (
                            ("manual", "character:other",
                             '{"source":"matrix_run_now"}'),
                            ("ordinary-other", "character:other",
                             '{"source":"routine_scheduler"}'),
                            ("ordinary-active", "character:active",
                             '{"source":"routine_scheduler"}')):
                        db.execute(
                            """INSERT INTO automation_tasks
                               (id,nest_id,routine_key,instance_id,status,
                                payload_json,attempt_count,max_attempts,
                                created_at,updated_at,available_at)
                               VALUES(?,?,'daily_quests','inst-1','queued',
                                      ?,0,1,?,?,?)""",
                            (task_id, nest, payload, now, now, now))
                    candidates = _queued_candidates(
                        db, "inst-1", "character:active", now)
            ids = {item["id"] for item in candidates}
            # Daily Quest manual test runs even though another character
            # is active and BOT is OFF; ordinary work stays nest-scoped.
            self.assertEqual(ids, {"manual", "ordinary-active"})


class FleetHonestyTests(unittest.TestCase):
    def test_queued_rotation_slot_is_bot_queued_not_paused(self):
        from app.database import connect, initialize_database
        from app.fleet_command import fleet_status
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fleet.sqlite3"
            with patch.dict(os.environ, {"MONKEY_BOT_DB": str(db_path)}):
                initialize_database()
                now = "2026-12-24T18:00:00+00:00"
                with connect() as db:
                    db.execute(
                        """INSERT INTO android_instances
                           (id,name,provider,status,emulator_state,
                            bot_enabled,created_at,updated_at)
                           VALUES('inst-1','Slot 1','LDPlayer','online',
                                  'running',0,?,?)""", (now, now))
                    db.execute(
                        """INSERT INTO automation_tasks
                           (id,nest_id,routine_key,instance_id,status,
                            payload_json,attempt_count,max_attempts,
                            created_at,updated_at,available_at)
                           VALUES('task-1','character:a','daily_quests',
                                  'inst-1','queued','{}',0,5,?,?,?)""",
                        (now, now, now))
                rotation = {
                    "active": True, "running": False, "queued_count": 1,
                    "failure_code": "host_budget_zero",
                    "admission": {"admitted": False,
                                  "failure_code": "host_budget_zero",
                                  "message": "[host_budget_zero] NOT running"},
                    "slots": [{"instance_id": "inst-1", "state": "queued",
                               "queue_position": 1,
                               "failure_code": "host_budget_zero",
                               "message": "[host_budget_zero] NOT running"}],
                }
                with patch("app.rotation_scheduler.rotation_scheduler.status",
                           return_value=rotation), \
                        patch("app.runtime_worker.direct_runtime_manager."
                              "active_instances", return_value=[]):
                    result = fleet_status()
            item = result["instances"][0]
            self.assertEqual(item["status"], "Queued")
            self.assertEqual(item["bot_state"], "BOT QUEUED")
            self.assertEqual(item["waiting_code"], "host_budget_zero")
            self.assertIn("NOT running", item["waiting_reason"])
            self.assertEqual(result["counts"]["queued"], 1)
            self.assertFalse(result["global_paused"])


class UiHonestyTests(unittest.TestCase):
    def test_no_manual_label_failure_step_and_bot_queued_ui(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "app" / "static" / "index.html").read_text(
            encoding="utf-8")
        self.assertNotIn(">LABEL FAILURE<", html)
        self.assertIn("AUTO-LABELED FAILURES", html)
        self.assertIn("BOT QUEUED", html)
        self.assertIn("WAITING: HOST RAM", html)
        self.assertIn("QUEUED but NOT running", html)
        self.assertIn("Queued — BOT OFF", html)
        page = (root / "app" / "static" / "failure-labeling.html").read_text(
            encoding="utf-8")
        self.assertIn("Labeling is automatic", page)
        self.assertIn("no\nmanual Label Failure step", page.replace("\r", ""))
        self.assertIn("Optional: manual correction", page)


if __name__ == "__main__":
    unittest.main()
