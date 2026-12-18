import unittest
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch

from app import main
VENDORED_MONKEY_EMULATOR = Path(__file__).resolve().parents[1] / "app" / "vendor" / "monkey_emulator"
if str(VENDORED_MONKEY_EMULATOR) not in sys.path:
    sys.path.insert(0, str(VENDORED_MONKEY_EMULATOR))
from engine import ant_legion_runtime


class AntLegionUpdateMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_monitor_does_not_run_vision_or_package_update(self):
        status = {"ant_legion_update_settings": {"auto_update_enabled": False},
                  "instances": [{"id": "emu-1", "running": True}]}

        async def fake_to_thread(function, *args, **kwargs):
            if function is main.probe_monkey_emulator:
                return status
            raise AssertionError("Disabled auto-update must not scan packages or invoke Vision.")

        with patch.object(main.asyncio, "to_thread", side_effect=fake_to_thread), \
             patch.object(main.monkey_emulator_manager, "run_cli") as run, \
             patch("app.vision_intelligence_v5.detect_ant_legion_update_required") as detect:
            result = await main._run_ant_legion_update_check_once()

        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "auto_update_disabled")
        run.assert_not_called()
        detect.assert_not_called()

    async def test_enabled_monitor_uses_vision_update_signal_for_running_guest(self):
        status = {"ant_legion_update_settings": {"auto_update_enabled": True},
                  "instances": [{"id": "emu-1", "running": True}]}
        detected = {"detected": True, "phrase": "Update Required"}
        expected = {"success": True, "applied": True}
        with patch("app.vision_intelligence_v5.detect_ant_legion_update_required", return_value=detected) as detect, \
             patch.object(main.monkey_emulator_manager, "run_cli", return_value=expected) as run:
            async def fake_to_thread(function, *args, **kwargs):
                if function is main.probe_monkey_emulator:
                    return status
                if function is detect:
                    return function(*args, **kwargs)
                if function is run:
                    return function(*args, **kwargs)
                raise AssertionError(f"Unexpected threaded operation: {function}")

            with patch.object(main.asyncio, "to_thread", side_effect=fake_to_thread):
                result = await main._run_ant_legion_update_check_once()

        self.assertEqual(result, expected)
        detect.assert_called_once_with("emu-1")
        run.assert_called_once_with("sync-game-update", "--vision-update-required", timeout=7200)

    async def test_enabled_monitor_still_checks_versions_without_running_guest(self):
        status = {"ant_legion_update_settings": {"auto_update_enabled": True},
                  "instances": []}
        expected = {"success": True, "update_available": False}
        with patch.object(main.monkey_emulator_manager, "run_cli", return_value=expected) as run:
            async def fake_to_thread(function, *args, **kwargs):
                if function is main.probe_monkey_emulator:
                    return status
                if function is run:
                    return function(*args, **kwargs)
                raise AssertionError(f"Unexpected threaded operation: {function}")

            with patch.object(main.asyncio, "to_thread", side_effect=fake_to_thread):
                result = await main._run_ant_legion_update_check_once()

        self.assertEqual(result, expected)
        run.assert_called_once_with("sync-game-update", timeout=7200)


    def test_game_auto_update_defaults_to_enabled_without_saved_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "update-settings.json"
            with patch.object(ant_legion_runtime, "game_update_settings_path", return_value=path):
                settings = ant_legion_runtime.game_update_settings()
        self.assertTrue(settings["auto_update_enabled"])



if __name__ == "__main__":
    unittest.main()
