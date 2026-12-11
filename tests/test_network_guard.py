import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import connect, initialize_database
from app.network_guard import refresh_direct_pc_states


class DirectPcNetworkGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "network.sqlite3"
        self.old_db = os.environ.get("MONKEY_BOT_DB")
        os.environ["MONKEY_BOT_DB"] = str(self.db_path)
        initialize_database()
        with connect() as db:
            db.execute("""INSERT INTO android_instances
                (id,name,status,created_at,updated_at,discovery_key,emulator_engine,emulator_state)
                VALUES('slot-1','LDPlayer 1','online','now','now','ldplayer:test:1','LDPlayer','running')""")
        self.old_proxy = os.environ.get("MONKEY_BOT_STICKY_PROXY_URL")

    def tearDown(self):
        if self.old_db is None:
            os.environ.pop("MONKEY_BOT_DB", None)
        else:
            os.environ["MONKEY_BOT_DB"] = self.old_db
        if self.old_proxy is None:
            os.environ.pop("MONKEY_BOT_STICKY_PROXY_URL", None)
        else:
            os.environ["MONKEY_BOT_STICKY_PROXY_URL"] = self.old_proxy
        self.tmp.cleanup()

    def test_direct_pc_mode_reports_host_ip_to_discovered_slots(self):
        os.environ.pop("MONKEY_BOT_STICKY_PROXY_URL", None)
        with patch("app.network_guard.direct_pc_allowed", return_value=True), \
             patch("app.network_guard._probe_outbound_ip", return_value="203.0.113.8"):
            with connect() as db:
                result = refresh_direct_pc_states(db)
                state = db.execute("SELECT connected,details FROM network_guard_states WHERE instance_id='slot-1'").fetchone()
        self.assertTrue(result["enabled"])
        self.assertEqual(result["mode"], "direct_pc")
        self.assertEqual(result["outbound_ip"], "203.0.113.8")
        self.assertTrue(state["connected"])
        self.assertIn("203.0.113.8", state["details"])

    def test_sticky_proxy_failure_pauses_slot_and_revokes_task_lease(self):
        os.environ["MONKEY_BOT_STICKY_PROXY_URL"] = "http://user:secret@proxy.example:8080"
        with connect() as db:
            db.execute("""INSERT INTO automation_tasks
                (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at,claimed_by,claimed_at,lease_expires_at)
                VALUES('task-1','nest-1','daily_login_rewards','slot-1','claimed','{}',1,3,'now','now','now','agent-1','now','later')""")
        with patch("app.network_guard.direct_pc_allowed", return_value=True), \
             patch("app.network_guard._probe_outbound_ip", return_value=None):
            with connect() as db:
                result = refresh_direct_pc_states(db)
                state = db.execute("SELECT connected,details FROM network_guard_states WHERE instance_id='slot-1'").fetchone()
                task = db.execute("SELECT status,claimed_by,lease_expires_at FROM automation_tasks WHERE id='task-1'").fetchone()
        self.assertEqual(result["mode"], "sticky_proxy")
        self.assertFalse(result["connected"])
        self.assertFalse(state["connected"])
        self.assertNotIn("secret", state["details"])
        self.assertEqual(task["status"], "blocked")
        self.assertIsNone(task["claimed_by"])
        self.assertIsNone(task["lease_expires_at"])


if __name__ == "__main__":
    unittest.main()
