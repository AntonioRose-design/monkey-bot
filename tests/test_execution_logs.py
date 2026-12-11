import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.execution_logs import get_execution_logs, record_execution_log
from app.main import app


class ExecutionLogApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous = {key: os.environ.get(key) for key in (
            "MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN", "MONKEY_BOT_AUTOMATION_SCHEDULER"
        )}
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "logs.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "execution-log-admin-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        self.client_context = TestClient(app, headers={
            "Authorization": "Bearer execution-log-admin-token"
        })
        self.client = self.client_context.__enter__()
        self.instance = self.client.post(
            "/api/instances",
            json={"name": "Beardous", "provider": "LDPlayer"},
        ).json()
        self.instance_token = self.client.post(
            f"/api/instances/{self.instance['id']}/heartbeat-token"
        ).json()["heartbeat_token"]

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        for key, value in self.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def test_instance_agent_can_post_structured_logs_without_admin_token(self):
        response = self.client.post(
            "/api/logs",
            headers={"Authorization": "Bearer " + self.instance_token},
            json={
                "instance_id": self.instance["id"],
                "routine": "Template Matching",
                "level": "ERROR",
                "message": "OCR template not found on the rally screen.",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["instance_name"], "Beardous")
        self.assertEqual(response.json()["level"], "ERROR")
        self.assertEqual(response.json()["routine"], "Template Matching")

    def test_instance_agent_cannot_post_logs_with_admin_or_invalid_token(self):
        body = {
            "instance_id": self.instance["id"],
            "routine": "Popup Dismissal",
            "level": "SUCCESS",
            "message": "Popup dismissed.",
        }
        invalid = self.client.post("/api/logs", headers={"Authorization": "Bearer invalid"}, json=body)
        admin = self.client.post("/api/logs", headers={
            "Authorization": "Bearer execution-log-admin-token"
        }, json=body)
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(admin.status_code, 401)

    def test_logs_can_be_filtered_by_instance_and_level(self):
        record_execution_log(self.instance["id"], "Ant Legion Launch", "SUCCESS", "Game opened.")
        record_execution_log(self.instance["id"], "OCR Preflight", "WARN", "Low OCR confidence.")
        other = self.client.post("/api/instances", json={"name": "Other Slot"}).json()
        record_execution_log(other["id"], "Research", "ERROR", "Template missing.")

        response = self.client.get(
            f"/api/logs?instance_id={self.instance['id']}&level=WARN&limit=10"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 1)
        self.assertEqual(response.json()[0]["routine"], "OCR Preflight")
        self.assertEqual(response.json()[0]["instance_name"], "Beardous")

    def test_log_ring_hydrates_from_sqlite_and_retains_newest_limit(self):
        for number in range(4):
            record_execution_log(self.instance["id"], "Test Routine", "INFO", f"step-{number}")
        with connect() as db:
            count = db.execute("SELECT COUNT(*) FROM execution_logs").fetchone()[0]
        self.assertEqual(count, 4)

        # Drop the process cache to simulate a process restart; SQLite remains authoritative.
        from app import execution_logs
        execution_logs._ring.clear()
        execution_logs._loaded_path = None
        rows = get_execution_logs(instance_id=self.instance["id"], limit=2)
        self.assertEqual([row["message"] for row in rows], ["step-2", "step-3"])

    def test_clear_logs_requires_admin_token_and_clears_sqlite_and_memory(self):
        record_execution_log(self.instance["id"], "Daily Login Rewards", "INFO", "Routine started.")
        denied = self.client.delete("/api/logs", headers={"Authorization": "Bearer invalid"})
        self.assertEqual(denied.status_code, 401)
        cleared = self.client.delete("/api/logs")
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json()["deleted"], 1)
        self.assertEqual(get_execution_logs(), [])
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM execution_logs").fetchone()[0], 0)

    def test_log_messages_redact_bearer_credentials(self):
        entry = record_execution_log(
            self.instance["id"], "Diagnostics", "WARN",
            "Observed header Bearer abc.def-secret while collecting diagnostics.",
        )
        self.assertNotIn("abc.def-secret", entry["message"])
        self.assertIn("[REDACTED]", entry["message"])


if __name__ == "__main__":
    unittest.main()
