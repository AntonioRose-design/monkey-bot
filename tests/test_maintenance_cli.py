"""Integration tests for the scheduled maintenance command."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import connect, initialize_database


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "reconcile_instance_health.py"


class MaintenanceCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "cli-test.sqlite3"
        initialize_database(self.db_path)
        self.env = os.environ.copy()
        self.env["MONKEY_BOT_DB"] = str(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_command_outputs_json_and_marks_stale_instance_offline(self):
        now = datetime.now(timezone.utc)
        stale = (now - timedelta(seconds=600)).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id, name, status, created_at, updated_at, last_seen_at)
                   VALUES (?, ?, 'online', ?, ?, ?)""",
                ("stale-cli", "android-cli-stale", now.isoformat(),
                 now.isoformat(), stale),
            )

        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--stale-after-seconds", "300"],
            cwd=PROJECT_ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["marked_offline"][0]["id"], "stale-cli")
        with connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM android_instances WHERE id='stale-cli'"
            ).fetchone()["status"]
        self.assertEqual(status, "offline")

    def test_command_rejects_invalid_threshold(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--stale-after-seconds", "10"],
            cwd=PROJECT_ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("between 30 and 86400", completed.stderr)


if __name__ == "__main__":
    unittest.main()
