import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app.main as main
from app.main import app


class EmulatorRediscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        # CI isolates unit tests from background host scans
        # (MONKEY_BOT_AUTO_REDISCOVER=0 in tests.yml); this suite is the
        # explicit opt-in that proves the feature.
        os.environ["MONKEY_BOT_AUTO_REDISCOVER"] = "1"
        os.environ.pop("MONKEY_BOT_AUTOMATION_SCHEDULER", None)
        main._REDISCOVERY_LAST_ATTEMPT = 0.0
        main._REDISCOVERY_RUNNING = False
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        os.environ.pop("MONKEY_BOT_AUTO_REDISCOVER", None)
        self.temp.cleanup()

    def _record(self, console, index, name, state):
        return {
            "discovery_key": f"ldplayer9-{index}",
            "name": f"[LD9] {name}",
            "provider": "LDPlayer",
            "emulator_engine": "LDPlayer",
            "emulator_index": index,
            "adb_port": 5555 + index * 2 if state == "running" else None,
            "emulator_state": state,
            "status": "online" if state == "running" else "offline",
            "endpoint": f"emulator-{5554 + index * 2}" if state == "running" else None,
            "console_path": str(console),
            "adb_status": "enabled",
            "adb_message": "",
        }

    def test_poll_rediscovers_nest_started_after_startup(self):
        console = Path(self.temp.name) / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        (console.parent / "vms" / "leidian2").mkdir(parents=True)
        (console.parent / "vms" / "leidian12").mkdir(parents=True)
        frosty = self._record(console, 12, "Beard'sFrostyNutSack", "running")
        oz_stopped = self._record(console, 2, "Beard of Oz", "stopped")
        oz_running = self._record(console, 2, "Beard of Oz", "running")
        scanned = {str(console.resolve()).lower()}
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            side_effect=[([frosty, oz_stopped], scanned),
                         ([frosty, oz_running], scanned)],
        ):
            first = self.client.post("/api/instances/discover").json()
            self.assertEqual(first["running"], 1)
            # Oz starts after MonkeyBot; the plain fleet poll must pick it up
            # (background rediscovery), with no manual Scan click.
            main._REDISCOVERY_LAST_ATTEMPT = 0.0
            self.client.get("/api/instances")
            deadline = time.time() + 5
            names = {}
            while time.time() < deadline:
                rows = self.client.get("/api/instances").json()
                names = {row["name"]: row for row in rows}
                if names.get("[LD9] Beard of Oz", {}).get("emulator_state") == "running":
                    break
                time.sleep(0.05)
        self.assertEqual(names["[LD9] Beard of Oz"]["emulator_state"], "running")
        self.assertEqual(names["[LD9] Beard of Oz"]["status"], "online")
        running = [r for r in names.values() if r["emulator_state"] == "running"]
        self.assertEqual(len(running), 2)

    def test_rediscovery_is_throttled_and_single_flight(self):
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.discover_and_register_instances", return_value={}
        ) as discover:
            main._REDISCOVERY_LAST_ATTEMPT = time.monotonic()
            self.assertFalse(main._maybe_rediscover_instances())
            main._REDISCOVERY_LAST_ATTEMPT = 0.0
            self.assertTrue(main._maybe_rediscover_instances())
            # Immediate second poll: throttled / already running.
            self.assertFalse(main._maybe_rediscover_instances())
            deadline = time.time() + 5
            while main._REDISCOVERY_RUNNING and time.time() < deadline:
                time.sleep(0.02)
        self.assertEqual(discover.call_count, 1)
        # Background scan is pinned to the DB captured at poll time.
        self.assertEqual(
            discover.call_args.kwargs["db_path"],
            main.database_path(),
        )

    def test_rediscovery_off_when_scheduler_off_or_env_off(self):
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.discover_and_register_instances", return_value={}
        ) as discover:
            main._REDISCOVERY_LAST_ATTEMPT = 0.0
            with patch.dict(os.environ, {"MONKEY_BOT_AUTOMATION_SCHEDULER": "0"}):
                self.assertFalse(main._maybe_rediscover_instances())
            with patch.dict(os.environ, {"MONKEY_BOT_AUTO_REDISCOVER": "0"}):
                self.assertFalse(main._maybe_rediscover_instances())
        discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
