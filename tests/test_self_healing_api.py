import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app


class SelfHealingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "self-heal-test-token"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer self-heal-test-token"},
        )
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_adb_recovery_endpoint_calls_only_the_allowlisted_repair(self):
        expected = {
            "serial": "127.0.0.1:5555",
            "action": "reconnect_loopback",
            "state": "device",
            "success": True,
            "message": "Loopback ADB target reconnected and verified online.",
        }
        with patch("app.main.repair_adb_target", return_value=expected) as repair:
            response = self.client.post(
                "/api/self-healing/adb", json={"serial": "127.0.0.1:5555"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), expected)
        repair.assert_called_once_with("127.0.0.1:5555")

    def test_adb_recovery_validation_errors_return_422(self):
        with patch("app.main.repair_adb_target", side_effect=ValueError("invalid serial")):
            response = self.client.post(
                "/api/self-healing/adb", json={"serial": "invalid"},
            )
        self.assertEqual(response.status_code, 422)

    def test_audit_endpoint_returns_recent_records(self):
        with patch("app.main.read_self_heal_audit", return_value=[{"success": True}]) as read:
            response = self.client.get("/api/self-healing/audit?limit=1")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"records": [{"success": True}]})
        read.assert_called_once_with(1)

    def test_adb_recovery_endpoint_remains_session_protected(self):
        with TestClient(app) as unauthenticated:
            response = unauthenticated.post(
                "/api/self-healing/adb", json={"serial": "127.0.0.1:5555"},
            )
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
