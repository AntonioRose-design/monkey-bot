import os
import unittest
from unittest.mock import patch

from scripts.android_runtime_heartbeat import (
    Config,
    is_android_runtime,
    main,
    send_runtime_heartbeat,
    _inspect_via_adb,
    _is_game_foreground,
)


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

    def test_main_fails_closed_outside_android(self):
        with patch("scripts.android_runtime_heartbeat.is_android_runtime", return_value=False):
            with patch("scripts.android_runtime_heartbeat.run") as run:
                with patch("scripts.android_runtime_heartbeat.sys.stderr"):
                    with patch("scripts.android_runtime_heartbeat.sys.argv", ["android_runtime_heartbeat"]):
                        self.assertEqual(main(), 2)
                run.assert_not_called()

    def test_config_requires_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Set MONKEY_BOT_URL"):
                Config.from_env()

    def test_remote_endpoint_requires_https(self):
        env = {
            "MONKEY_BOT_URL": "http://example.com",
            "MONKEY_BOT_INSTANCE_ID": "android-1",
            "MONKEY_BOT_HEARTBEAT_TOKEN": "private-token",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "Use HTTPS"):
                Config.from_env()

    def test_runtime_interval_is_bounded(self):
        env = {
            "MONKEY_BOT_URL": "https://bot.example",
            "MONKEY_BOT_INSTANCE_ID": "android-1",
            "MONKEY_BOT_HEARTBEAT_TOKEN": "private-token",
            "MONKEY_BOT_RUNTIME_INTERVAL": "5",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "between 15 and 3600"):
                Config.from_env()

    def test_check_once_reports_success(self):
        from scripts.android_runtime_heartbeat import check_once
        config = Config("https://bot.example", "android-1", "private-token")
        with patch(
            "scripts.android_runtime_heartbeat.send_runtime_heartbeat",
            return_value={"id": "android-1"},
        ):
            with patch("scripts.android_runtime_heartbeat.sys.stdout"):
                self.assertEqual(check_once(config), 0)

    def test_check_once_reports_failure_without_exposing_token(self):
        from scripts.android_runtime_heartbeat import check_once
        config = Config("https://bot.example", "android-1", "do-not-print-this")
        with patch(
            "scripts.android_runtime_heartbeat.send_runtime_heartbeat",
            side_effect=RuntimeError("request failed"),
        ):
            with patch("scripts.android_runtime_heartbeat.sys.stderr") as stderr:
                self.assertEqual(check_once(config), 1)
                self.assertNotIn("do-not-print-this", str(stderr.write.call_args_list))

    def test_posts_to_android_runtime_endpoint_with_instance_token(self):
        config = Config("https://bot.example", "android/one", "private-token")

        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{"id":"android/one","runtime_seen_at":"2026-11-30T12:00:00+00:00"}'

        def fake_urlopen(request, timeout):
            self.assertEqual(
                request.full_url,
                "https://bot.example/api/instances/android%2Fone/runtime-heartbeat",
            )
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer private-token")
            self.assertEqual(timeout, 10)
            return Response()

        with patch("scripts.android_runtime_heartbeat.urlopen", side_effect=fake_urlopen):
            result = send_runtime_heartbeat(config)
        self.assertEqual(result["id"], "android/one")


    def test_foreground_requires_ant_legion_on_the_resumed_activity_line(self):
        dump = """Hist #0: ActivityRecord{com.global.antgame/.MainActivity}
        mResumedActivity: ActivityRecord{com.android.launcher/.Launcher}"""
        self.assertFalse(_is_game_foreground(dump))
        self.assertTrue(_is_game_foreground("topResumedActivity: ActivityRecord{com.global.antgame/.MainActivity}"))

    def test_adb_agent_reports_boot_game_version_foreground_and_doze(self):
        def fake_run(command, timeout=8):
            joined = " ".join(command)
            if "getprop sys.boot_completed" in joined:
                return "1"
            if "pm path" in joined:
                return "package:/data/app/com.global.antgame/base.apk"
            if "dumpsys package" in joined:
                return "versionName=9.3.1 versionCode=931"
            if "pidof" in joined:
                return "2468"
            if "dumpsys activity activities" in joined:
                return "mResumedActivity: ActivityRecord{com.global.antgame/.MainActivity}"
            if "dumpsys deviceidle whitelist" in joined:
                return "system,com.termux"
            return ""
        with patch("scripts.android_runtime_heartbeat.shutil.which", return_value="/usr/bin/adb"), \
             patch("scripts.android_runtime_heartbeat._run", side_effect=fake_run):
            report = _inspect_via_adb("127.0.0.1:5555", watchdog=True)
        self.assertTrue(report["boot_completed"])
        self.assertTrue(report["package_installed"])
        self.assertEqual(report["package_version_name"], "9.3.1")
        self.assertEqual(report["package_version_code"], 931)
        self.assertTrue(report["game_process_running"])
        self.assertTrue(report["game_foreground"])
        self.assertTrue(report["doze_exempt"])
        self.assertTrue(report["watchdog_enabled"])
        self.assertEqual(report["watchdog_restart_count"], 0)

    def test_adb_watchdog_restores_foreground_when_game_process_is_alive_but_backgrounded(self):
        activity_calls = {"count": 0}
        commands = []
        def fake_run(command, timeout=8):
            joined = " ".join(command)
            commands.append(joined)
            if "getprop sys.boot_completed" in joined: return "1"
            if "pm path com.global.antgame" in joined: return "package:/data/app/com.global.antgame/base.apk"
            if "dumpsys package com.global.antgame" in joined: return "versionName=9.3.1 versionCode=931"
            if "pidof com.global.antgame" in joined: return "2468"
            if "dumpsys activity activities" in joined:
                activity_calls["count"] += 1
                if activity_calls["count"] == 1:
                    return "mResumedActivity: com.android.launcher/.Launcher"
                return "mResumedActivity: com.global.antgame/.MainActivity"
            if "dumpsys deviceidle whitelist" in joined: return "com.termux"
            return ""
        with patch("scripts.android_runtime_heartbeat.shutil.which", return_value="/usr/bin/adb"), \\
             patch("scripts.android_runtime_heartbeat._run", side_effect=fake_run), \\
             patch("scripts.android_runtime_heartbeat.time.sleep"):
            report = _inspect_via_adb("127.0.0.1:5555", watchdog=True)
        self.assertTrue(report["game_process_running"])
        self.assertTrue(report["game_foreground"])
        self.assertEqual(report["watchdog_restart_count"], 1)
        self.assertTrue(any("monkey -p com.global.antgame 1" in item for item in commands))


    def test_adb_watchdog_relaunches_ant_legion_when_not_foreground(self):
        activity_calls = {"count": 0}
        commands = []
        def fake_run(command, timeout=8):
            joined = " ".join(command)
            commands.append(joined)
            if "getprop sys.boot_completed" in joined: return "1"
            if "pm path" in joined: return "package:/data/app/com.global.antgame/base.apk"
            if "dumpsys package" in joined: return "versionName=9.3.1 versionCode=931"
            if "pidof" in joined: return ""
            if "dumpsys activity activities" in joined:
                activity_calls["count"] += 1
                return "mResumedActivity: com.android.launcher/.Launcher"
            if "dumpsys deviceidle whitelist" in joined: return ""
            return ""
        with patch("scripts.android_runtime_heartbeat.shutil.which", return_value="/usr/bin/adb"), \
             patch("scripts.android_runtime_heartbeat._run", side_effect=fake_run), \
             patch("scripts.android_runtime_heartbeat.time.sleep"):
            report = _inspect_via_adb("127.0.0.1:5555", watchdog=True)
        self.assertTrue(report["watchdog_enabled"])
        self.assertEqual(report["watchdog_restart_count"], 1)
        self.assertTrue(any("monkey -p com.global.antgame 1" in item for item in commands))



if __name__ == "__main__":
    unittest.main()
