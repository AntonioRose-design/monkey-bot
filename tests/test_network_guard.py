import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import connect, initialize_database
from app.network_guard import inspect_host_network, persist_host_network_state


class NetworkGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "network-guard.sqlite3"
        self.env = {
            "MONKEY_BOT_DB": str(self.db_path),
            "MONKEY_BOT_DIRECT_PC_ALLOWED": "1",
        }
        self.patch_env = patch.dict(os.environ, self.env, clear=False)
        self.patch_env.start()
        from app import network_guard
        network_guard._CACHE.update({"key": None, "expires": 0.0, "value": None})
        initialize_database()

    def tearDown(self):
        self.patch_env.stop()
        self.temp.cleanup()

    def test_direct_pc_mode_detects_host_outbound_ip(self):
        with patch.dict(os.environ, {"MONKEY_BOT_STICKY_PROXY_URL": ""}, clear=False), \
             patch("app.network_guard._probe_public_ip", return_value="203.0.113.44") as probe:
            result = inspect_host_network(force=True)
        self.assertEqual(result["mode"], "direct_pc")
        self.assertTrue(result["connected"])
        self.assertTrue(result["direct_pc_active"])
        self.assertEqual(result["outbound_ip"], "203.0.113.44")
        probe.assert_called_once_with(None)

    def test_sticky_proxy_takes_precedence_and_never_falls_back_to_direct(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_STICKY_PROXY_URL": "http://user:secret@proxy.example:8080",
            "MONKEY_BOT_STICKY_PROXY_EXPECTED_IP": "203.0.113.9",
            "MONKEY_BOT_DIRECT_PC_ALLOWED": "1",
        }, clear=False), patch("app.network_guard._probe_public_ip", return_value=None) as probe:
            result = inspect_host_network(force=True)
        self.assertEqual(result["mode"], "sticky_proxy")
        self.assertFalse(result["connected"])
        self.assertFalse(result["direct_pc_active"])
        probe.assert_called_once_with("http://user:secret@proxy.example:8080")
        self.assertNotIn("secret", result["details"])

    def test_expected_sticky_proxy_ip_mismatch_triggers_pause(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_STICKY_PROXY_URL": "http://proxy.example:8080",
            "MONKEY_BOT_STICKY_PROXY_EXPECTED_IP": "203.0.113.9",
        }, clear=False), patch("app.network_guard._probe_public_ip", return_value="203.0.113.10"):
            result = inspect_host_network(force=True)
        self.assertFalse(result["connected"])
        self.assertFalse(result["expected_ip_match"])
        self.assertIn("changed", result["details"])

    def test_sticky_proxy_failure_revokes_claimed_task_lease(self):
        with connect() as db:
            db.execute(
                "INSERT INTO android_instances(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                ("emu-1", "LDPlayer 1", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,
                    created_at,updated_at,available_at,claimed_by,claimed_at,lease_expires_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("task-1", "nest-1", "daily_login_rewards", "emu-1", "claimed", "{}", 1, 3,
                 "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
                 "2026-01-01T00:00:00+00:00", "agent-1",
                 "2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00"),
            )
        with patch.dict(os.environ, {
            "MONKEY_BOT_STICKY_PROXY_URL": "http://proxy.example:8080",
            "MONKEY_BOT_STICKY_PROXY_EXPECTED_IP": "",
            "MONKEY_BOT_DIRECT_PC_ALLOWED": "1",
        }, clear=False), patch("app.network_guard._probe_public_ip", return_value=None):
            state = persist_host_network_state(force=True)
        self.assertFalse(state["connected"])
        with connect() as db:
            guard = db.execute("SELECT connected,mode FROM network_guard_states WHERE instance_id='emu-1'").fetchone()
            task = db.execute("SELECT status,claimed_by,lease_expires_at FROM automation_tasks WHERE id='task-1'").fetchone()
        self.assertEqual(guard["connected"], 0)
        self.assertEqual(guard["mode"], "sticky_proxy")
        self.assertEqual(task["status"], "blocked")
        self.assertIsNone(task["claimed_by"])
        self.assertIsNone(task["lease_expires_at"])


if __name__ == "__main__":
    unittest.main()
