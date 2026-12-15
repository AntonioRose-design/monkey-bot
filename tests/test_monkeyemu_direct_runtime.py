import unittest
from unittest.mock import patch

from app.runtime_worker import (
    DirectRuntimeManager,
    _resolve_direct_adb_target,
    _supports_direct_adb_instance,
)


class MonkeyEmuDirectRuntimeTests(unittest.TestCase):
    def _instance(self, **overrides):
        row = {
            "id": "qemu-main",
            "emulator_engine": "MonkeyEmu",
            "emulator_index": None,
            "console_path": "/opt/monkey-emulator/runner.py",
            "adb_port": 5561,
            "endpoint": "127.0.0.1:5561",
            "status": "online",
        }
        row.update(overrides)
        return row

    def test_direct_runtime_accepts_only_localhost_monkeyemu_adb_routes(self):
        self.assertTrue(_supports_direct_adb_instance(self._instance()))
        self.assertTrue(_supports_direct_adb_instance(
            self._instance(endpoint="localhost:5561")
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(endpoint="192.168.1.20:5561")
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(endpoint="127.0.0.1:5563")
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(endpoint=None)
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(status="offline")
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(adb_port=0, endpoint=None)
        ))
        self.assertFalse(_supports_direct_adb_instance(
            self._instance(emulator_engine="ADB")
        ))

    def test_monkeyemu_adb_target_uses_verified_tcp_port_resolver(self):
        with patch("app.runtime_worker.find_monkeybot_adb", return_value="/usr/bin/adb"), \
             patch("app.runtime_worker.resolve_tcp_adb_serial",
                   return_value="127.0.0.1:5561") as resolve:
            adb_path, serial = _resolve_direct_adb_target(self._instance())
        self.assertEqual(adb_path, "/usr/bin/adb")
        self.assertEqual(serial, "127.0.0.1:5561")
        resolve.assert_called_once_with("/usr/bin/adb", 5561, timeout=30)

    def test_monkeyemu_adb_resolution_fails_closed_without_adb(self):
        with patch("app.runtime_worker.find_monkeybot_adb", return_value=None):
            with self.assertRaisesRegex(FileNotFoundError, "Android Debug Bridge"):
                _resolve_direct_adb_target(self._instance())

    def test_monkeyemu_runtime_manager_starts_a_local_adb_worker(self):
        class FakeDatabase:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, *_args):
                return self

            def fetchone(self):
                return {
                    "emulator_engine": "MonkeyEmu",
                    "emulator_index": None,
                    "console_path": "/opt/monkey-emulator/runner.py",
                    "adb_port": 5561,
                    "endpoint": "127.0.0.1:5561",
                    "status": "online",
                }

        manager = DirectRuntimeManager(executor=object())
        with patch.object(DirectRuntimeManager, "enabled", return_value=True), \
             patch("app.runtime_worker.connect", return_value=FakeDatabase()), \
             patch("app.runtime_worker.threading.Thread") as thread_class:
            thread = thread_class.return_value
            thread.is_alive.return_value = False
            result = manager.start("qemu-main")
        self.assertTrue(result["active"])
        self.assertEqual(result["mode"], "monkeyemu_adb")
        thread.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
