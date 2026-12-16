import argparse
import unittest
from unittest.mock import patch

from scripts.android_runtime_heartbeat import Config, collect_runtime, is_android_runtime, main, send_runtime_heartbeat


class FakeStore:
    def __init__(self):
        self.values = {}
    def get_secret(self, key):
        return self.values.get(key)
    def set_secret(self, key, value):
        self.values[key] = value


def args(**overrides):
    values = {
        "base_url": None, "instance_id": "instance-1", "adb_serial": "127.0.0.1:5555",
        "interval": None, "timeout": None, "watchdog": False
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class AndroidRuntimeHeartbeatTests(unittest.TestCase):
    def test_linux_environment_is_not_android(self):
        with patch("scripts.android_runtime_heartbeat.shutil.which", return_value=None):
            self.assertFalse(is_android_runtime({}))

    def test_android_root_marker_identifies_android(self):
        self.assertTrue(is_android_runtime({"ANDROID_ROOT": "/system"}))

    def test_android_data_marker_identifies_android(self):
        self.assertTrue(is_android_runtime({"ANDROID_DATA": "/data"}))

    def test_getprop_identifies_android(self):
        with patch("scripts.android_runtime_heartbeat.shutil.which", return_value="/system/bin/getprop"):
            self.assertTrue(is_android_runtime({}))

    def test_config_requires_a_registered_instance(self):
        with self.assertRaisesRegex(ValueError, "valid --instance-id"):
            Config.from_args(args(instance_id=""))

    def test_config_rejects_remote_plain_http(self):
        with self.assertRaisesRegex(ValueError, "require HTTPS"):
            Config.from_args(args(base_url="http://example.com"))

    def test_config_accepts_local_host_and_adb_serial(self):
        config = Config.from_args(args())
        self.assertEqual(config.base_url, "http://127.0.0.1:8000")
        self.assertEqual(config.adb_serial, "127.0.0.1:5555")

    def test_config_validates_adb_serial(self):
        with self.assertRaisesRegex(ValueError, "ADB serial"):
            Config.from_args(args(adb_serial="bad serial"))

    def test_guest_probe_reports_boot_package_version_foreground_and_doze(self):
        def fake_shell(serial, command, timeout=12):
            if command == ["getprop", "sys.boot_completed"]:
                return "1"
            if command == ["pm", "path", "com.global.antgame"]:
                return "package:/data/app/base.apk"
            if command == ["dumpsys", "package", "com.global.antgame"]:
                return "versionCode=12345 minSdk=23 targetSdk=33\nversionName=8.1.0"
            if command == ["pidof", "com.global.antgame"]:
                return "5432"
            if command == ["dumpsys", "activity", "activities"]:
                return "mResumedActivity: ActivityRecord{ab12 com.global.antgame/.MainActivity}"
            if command == ["pm", "list", "packages", "com.termux"]:
                return "package:com.termux"
            if command == ["dumpsys", "deviceidle", "whitelist"]:
                return "Whitelist user apps: com.termux"
            if command == ["dumpsys", "battery"]:
                return "level: 84\nstatus: 2"
            raise AssertionError(command)
        config = Config("http://127.0.0.1:8000", "instance-1", "127.0.0.1:5555", 60, 10, False)
        with patch("scripts.android_runtime_heartbeat._adb_or_android", side_effect=fake_shell):
            result = collect_runtime(config)
        self.assertTrue(result["boot_completed"])
        self.assertTrue(result["package_installed"])
        self.assertEqual(result["version_code"], 12345)
        self.assertEqual(result["version_name"], "8.1.0")
        self.assertTrue(result["process_running"])
        self.assertTrue(result["foreground"])
        self.assertTrue(result["doze_whitelisted"])
        self.assertEqual(result["battery_state"], "84% · charging")

    def test_watchdog_relaunches_closed_game_only_when_enabled(self):
        calls = []
        def fake_shell(serial, command, timeout=12):
            calls.append(command)
            if command == ["getprop", "sys.boot_completed"]: return "1"
            if command == ["pm", "path", "com.global.antgame"]: return "package:/data/app/base.apk"
            if command == ["dumpsys", "package", "com.global.antgame"]: return "versionCode=12 versionName=1.2"
            if command == ["pidof", "com.global.antgame"]: return "" if calls.count(command) == 1 else "99"
            if command == ["ps", "-A"]: return "USER PID NAME"
            if command == ["dumpsys", "activity", "activities"]: return "mResumedActivity: com.global.antgame/.Main"
            if command == ["monkey", "-p", "com.global.antgame", "1"]: return "Events injected: 1"
            if command == ["pm", "list", "packages", "com.termux"]: return ""
            raise AssertionError(command)
        config = Config("http://127.0.0.1:8000", "instance-1", "127.0.0.1:5555", 60, 10, True)
        with patch("scripts.android_runtime_heartbeat._adb_or_android", side_effect=fake_shell), \
             patch("scripts.android_runtime_heartbeat.time.sleep"):
            result = collect_runtime(config)
        self.assertTrue(result["watchdog_restart_attempted"])
        self.assertIn(["monkey", "-p", "com.global.antgame", "1"], calls)

    def test_auto_registration_stores_instance_token_without_env_token(self):
        config = Config("http://127.0.0.1:8000", "instance-1", "127.0.0.1:5555")
        store = FakeStore()
        calls = []
        def fake_request(url, payload, token=None, timeout=10):
            calls.append((url, payload, token))
            if url.endswith("/heartbeat/auto-register"):
                return {"heartbeat_token": "generated-token"}
            self.assertEqual(token, "generated-token")
            return {"id": "instance-1", "runtime_seen_at": "now"}
        telemetry = {"boot_completed": True, "package_installed": True}
        with patch("scripts.android_runtime_heartbeat.collect_runtime", return_value=telemetry), \
             patch("scripts.android_runtime_heartbeat._request_json", side_effect=fake_request):
            result = send_runtime_heartbeat(config, store)
        self.assertTrue(result["success"])
        self.assertEqual(store.values["instance:instance-1"], "generated-token")
        self.assertTrue(calls[0][0].endswith("/api/instances/instance-1/heartbeat/auto-register"))

    def test_main_fails_closed_on_desktop_without_adb_serial(self):
        with patch("scripts.android_runtime_heartbeat.is_android_runtime", return_value=False):
            with patch("scripts.android_runtime_heartbeat.sys.stderr"):
                self.assertEqual(main(["--instance-id", "instance-1"]), 2)


if __name__ == "__main__":
    unittest.main()
