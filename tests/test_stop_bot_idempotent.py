"""Stop Bot / Emulator Stop idempotency + never-close character slots.

Bundle (2026-12-25): Stop Bot logged 4x in the same second and
Emulator Stop logged "Stopped Beard of Oz as part of the active
rotation shutdown" 4x; rotation later rebooted the slot. Rules: Stop
Bot stops routines only, one log event, no emulator stop; character
slots are never closed; a stopped slot is never rebooted by rotation.
"""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from app.rotation_scheduler import RotationScheduler

NOW = "2026-12-26T02:21:17+00:00"


class StopBotIdempotentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "stop-test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "stop-test-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer stop-test-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key in ("MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN",
                    "MONKEY_BOT_AUTOMATION_SCHEDULER"):
            os.environ.pop(key, None)
        self.temp.cleanup()

    def _instance(self, name="Beard of Oz", character_slot=False,
                  emulator_state="running"):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True, exist_ok=True)
        console.write_text("test console", encoding="utf-8")
        created = self.client.post("/api/instances", json={
            "name": name, "provider": "LDPlayer"})
        self.assertEqual(created.status_code, 201, created.text)
        instance_id = created.json()["id"]
        with connect() as db:
            db.execute(
                """UPDATE android_instances SET emulator_engine='LDPlayer',
                   emulator_index=2,adb_port=5559,console_path=?,
                   emulator_state=?,status='online',bot_enabled=1
                   WHERE id=?""",
                (str(console), emulator_state, instance_id))
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,created_at,
                    updated_at,available_at)
                   VALUES ('task-1','nest-1','daily_quest',?,'queued',?,?,?)""",
                (instance_id, NOW, NOW, NOW))
            if character_slot:
                db.execute(
                    """INSERT INTO instance_characters
                       (id,instance_id,sort_order,game_state,character_name,
                        is_active,include_in_rotation,discovered_at,updated_at)
                       VALUES ('char-1',?,0,'374','Main',1,1,?,?)""",
                    (instance_id, NOW, NOW))
        return instance_id, console

    def _logs(self, instance_id, routine):
        with connect() as db:
            return [row["message"] for row in db.execute(
                "SELECT message FROM execution_logs WHERE instance_id=? AND routine=?",
                (instance_id, routine)).fetchall()]

    def test_stop_bot_four_times_single_log_emulator_left_running(self):
        instance_id, _console = self._instance(character_slot=True)
        with patch("app.main.run_hidden") as run:
            responses = [
                self.client.post(f"/api/instances/{instance_id}/stop-bot")
                for _ in range(4)
            ]
        for response in responses:
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["emulator_closed"])
        self.assertFalse(responses[0].json()["already_stopped"])
        self.assertEqual(responses[0].json()["cancelled_queued"], 1)
        for response in responses[1:]:
            self.assertTrue(response.json()["already_stopped"])
            self.assertEqual(response.json()["cancelled_queued"], 0)
        run.assert_not_called()  # no LDPlayer quit, ever
        logs = self._logs(instance_id, "Bot Control")
        self.assertEqual(len(logs), 1, logs)
        self.assertIn("emulator left running", logs[0])
        with connect() as db:
            row = db.execute(
                "SELECT bot_enabled,emulator_state FROM android_instances WHERE id=?",
                (instance_id,)).fetchone()
        self.assertEqual((row["bot_enabled"], row["emulator_state"]), (0, "running"))

    def test_emulator_stop_character_slot_never_quits_single_log(self):
        instance_id, _console = self._instance(character_slot=True)
        with patch("app.main.WINDOWS_ONLY", True), \
                patch("app.main.run_hidden") as run:
            responses = [
                self.client.post(f"/api/instances/{instance_id}/stop")
                for _ in range(4)
            ]
        run.assert_not_called()
        for response in responses:
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertFalse(body["emulator_closed"])
            self.assertTrue(body["never_close_character_slot"])
            self.assertEqual(body["emulator_state"], "running")
        self.assertEqual(len(self._logs(instance_id, "Bot Control")), 1)
        self.assertEqual(self._logs(instance_id, "Emulator Stop"), [])
        with connect() as db:
            row = db.execute(
                "SELECT bot_enabled,emulator_state FROM android_instances WHERE id=?",
                (instance_id,)).fetchone()
        self.assertEqual((row["bot_enabled"], row["emulator_state"]), (0, "running"))

    def test_emulator_stop_plain_slot_quits_once_then_noop(self):
        instance_id, console = self._instance(name="Farm Slot")
        completed = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("app.main.WINDOWS_ONLY", True), \
                patch("app.main.run_hidden", return_value=completed) as run:
            responses = [
                self.client.post(f"/api/instances/{instance_id}/stop")
                for _ in range(4)
            ]
        for response in responses:
            self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(responses[0].json()["emulator_closed"])
        for response in responses[1:]:
            self.assertTrue(response.json()["already_stopped"])
            self.assertFalse(response.json()["emulator_closed"])
        run.assert_called_once_with(
            [str(console), "quit", "--index", "2"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=25, check=False)
        self.assertEqual(len(self._logs(instance_id, "Bot Control")), 1)
        self.assertEqual(len(self._logs(instance_id, "Emulator Stop")), 1)

    def test_rotation_stop_idempotent_single_log(self):
        scheduler = RotationScheduler(slot_runner=lambda *a: {"state": "completed"})
        first = scheduler.stop()
        second = scheduler.stop()
        self.assertTrue(first["already_stopped"])  # never started
        self.assertTrue(second["already_stopped"])
        with connect() as db:
            rows = db.execute(
                """SELECT message FROM execution_logs
                   WHERE routine='Rotation Scheduler'
                     AND message LIKE 'Rotation queue stop requested%'""").fetchall()
        self.assertEqual(rows, [])

    def test_rotation_slot_never_boots_after_stop(self):
        instance_id, _console = self._instance(character_slot=True,
                                               emulator_state="stopped")
        scheduler = RotationScheduler()
        stop_event = threading.Event()
        stop_event.set()
        with patch("app.rotation_scheduler.launch_ldplayer_instance") as launch:
            outcome = scheduler._run_slot(
                instance_id, stop_event, threading.Event(), 1,
                lambda *a, **k: None)
        launch.assert_not_called()
        self.assertFalse(outcome["emulator_closed"])

    def test_close_ldplayer_refuses_character_slot(self):
        instance_id, console = self._instance(character_slot=True)
        scheduler = RotationScheduler()
        with patch("app.rotation_scheduler.run_hidden") as run:
            closed = scheduler._close_ldplayer(instance_id, str(console), 2)
        self.assertFalse(closed)
        run.assert_not_called()
        with connect() as db:
            row = db.execute(
                "SELECT emulator_state FROM android_instances WHERE id=?",
                (instance_id,)).fetchone()
        self.assertEqual(row["emulator_state"], "running")


if __name__ == "__main__":
    unittest.main()
