import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from scripts import android_runtime_heartbeat as android_agent
from scripts import instance_heartbeat as host_agent


class HeartbeatAgentProbeTests(unittest.TestCase):
    def test_host_config_reads_os_secret_without_plaintext_token_file(self):
        with tempfile.TemporaryDirectory() as folder:
            config_file = Path(folder) / "heartbeat-agent.json"
            config_file.write_text('{"base_url":"http://127.0.0.1:8000","instance_id":"emu-01"}')
            with patch("scripts.instance_heartbeat.config_path", return_value=config_file), \
                 patch("scripts.instance_heartbeat.get_secret", return_value="protected-token"), \
                 patch.dict(os.environ, {}, clear=True):
                config = host_agent.Config.from_env()
            self.assertEqual(config.token, "protected-token")
            stored = config_file.read_text()
            self.assertNotIn("protected-token", stored)

    def test_android_adb_runtime_probe_reports_guest_game_and_doze_state(self):
        def fake_run(args, **kwargs):
            command = " ".join(str(part) for part in args)
            outputs = {
                "getprop sys.boot_completed": "1",
                "dumpsys package com.global.antgame": "versionName=8.2.1 versionCode=8201",
                "pidof com.global.antgame": "6123",
                "dumpsys activity activities": "topResumedActivity=ActivityRecord{ com.global.antgame/.MainActivity}",
                "dumpsys deviceidle whitelist": "system,com.termux",
                "dumpsys battery": "level: 88",
                "getprop ro.build.version.release": "13",
                "getprop ro.build.version.sdk": "33",
            }
            if "pidof com.global.antgame" in command:
                return subprocess.CompletedProcess(args, 0, outputs["pidof com.global.antgame"], "")
            for marker, output in outputs.items():
                if marker in command:
                    return subprocess.CompletedProcess(args, 0, output, "")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("scripts.android_runtime_heartbeat.shutil.which", side_effect=lambda name: "/opt/android/adb" if name == "adb" else None), \
             patch("scripts.android_runtime_heartbeat.read_saved_config", return_value={"adb_path": "/opt/android/adb"}), \
             patch("scripts.android_runtime_heartbeat.subprocess.run", side_effect=fake_run):
            report = android_agent.runtime_probe_adb("127.0.0.1:5555")
        self.assertTrue(report["android_boot_completed"])
        self.assertTrue(report["ant_legion_installed"])
        self.assertEqual(report["version_name"], "8.2.1")
        self.assertEqual(report["version_code"], 8201)
        self.assertTrue(report["process_running"])
        self.assertTrue(report["foreground"])
        self.assertTrue(report["termux_doze_exempt"])

    def test_android_watchdog_starts_stopped_verified_game(self):
        calls = []
        def fake_run(args, **kwargs):
            calls.append(list(args))
            command = " ".join(str(part) for part in args)
            if "getprop sys.boot_completed" in command:
                return subprocess.CompletedProcess(args, 0, "1", "")
            if "dumpsys package com.global.antgame" in command:
                return subprocess.CompletedProcess(args, 0, "versionName=8.2.1 versionCode=8201", "")
            if "pidof com.global.antgame" in command:
                started = any("am" in call and "start" in call for call in calls)
                return subprocess.CompletedProcess(args, 0, "4242" if started else "", "")
            if "am start" in command:
                return subprocess.CompletedProcess(args, 0, "Starting: Intent", "")
            if "dumpsys activity activities" in command:
                return subprocess.CompletedProcess(args, 0, "ResumedActivity com.global.antgame", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("scripts.android_runtime_heartbeat.shutil.which", side_effect=lambda name: "/opt/android/adb" if name == "adb" else None), \
             patch("scripts.android_runtime_heartbeat.read_saved_config", return_value={"adb_path": "/opt/android/adb"}), \
             patch("scripts.android_runtime_heartbeat.subprocess.run", side_effect=fake_run), \
             patch("scripts.android_runtime_heartbeat.time.sleep"):
            report = android_agent.runtime_probe_adb("127.0.0.1:5555", watchdog=True)
        self.assertTrue(report["watchdog_enabled"])
        self.assertTrue(report["watchdog_restarted"])
        self.assertTrue(report["process_running"])


    def test_instance_configs_and_service_names_are_isolated(self):
        self.assertNotEqual(
            host_agent.config_path("nest-01"),
            host_agent.config_path("nest-02"),
        )
        host_name, _, host_args = host_agent._service_details("host", "nest-01")
        android_name, _, android_args = host_agent._service_details(
            "android", "nest-02", "127.0.0.1:5557", watchdog=True
        )
        self.assertNotEqual(host_name, android_name)
        self.assertIn("--instance-id", host_args)
        self.assertIn("nest-01", host_args)
        self.assertIn("--instance-id", android_args)
        self.assertIn("nest-02", android_args)
        self.assertIn("--adb-serial", android_args)

    def test_android_check_once_passes_adb_watchdog_and_instance_identity(self):
        config = android_agent.Config(
            "http://127.0.0.1:8000", "nest-01", "secret-token"
        )
        with patch("scripts.android_runtime_heartbeat.runtime_probe",
                   return_value={"android_boot_completed": True}) as probe, \
             patch("scripts.android_runtime_heartbeat.send_runtime_heartbeat",
                   return_value={"id": "nest-01"}), \
             patch("scripts.android_runtime_heartbeat.sys.stdout"):
            result = android_agent.check_once(
                config, watchdog=True, adb_serial="127.0.0.1:5555"
            )
        self.assertEqual(result, 0)
        probe.assert_called_once_with(
            watchdog=True, adb_serial="127.0.0.1:5555", instance_id="nest-01"
        )


class HeartbeatApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_env = {
            key: os.environ.get(key)
            for key in ("MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN",
                        "MONKEY_BOT_AUTOMATION_SCHEDULER", "ANT_LEGION_UPDATE_MONITOR")
        }
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "heartbeat.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "heartbeat-test-api-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        os.environ["ANT_LEGION_UPDATE_MONITOR"] = "0"
        self.context = TestClient(app, headers={"Authorization": "Bearer heartbeat-test-api-token"})
        self.client = self.context.__enter__()
        self.instance = self.client.post("/api/instances", json={"name": "heartbeat-test"}).json()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def issue_heartbeat_token(self):
        response = self.client.post(f"/api/instances/{self.instance['id']}/heartbeat-token")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["heartbeat_token"]

    def test_host_and_android_reports_persist_without_exposing_token(self):
        token = self.issue_heartbeat_token()
        auth = {"Authorization": "Bearer " + token}
        host = self.client.post(
            f"/api/instances/{self.instance['id']}/heartbeat",
            json={"telemetry": {"cpu_percent": 14.2, "memory_percent": 54.1,
                                "processes": ["qemu-system-x86_64"], "uptime_seconds": 9000}},
            headers=auth,
        )
        self.assertEqual(host.status_code, 200, host.text)
        runtime = self.client.post(
            f"/api/instances/{self.instance['id']}/runtime-heartbeat",
            json={"runtime": {"android_boot_completed": True, "package": "com.global.antgame",
                              "version_name": "8.2.1", "version_code": 8201, "foreground": True}},
            headers=auth,
        )
        self.assertEqual(runtime.status_code, 200, runtime.text)
        report = self.client.get(f"/api/instances/{self.instance['id']}/heartbeat-report")
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual(report.json()["host"]["cpu_percent"], 14.2)
        self.assertTrue(report.json()["runtime"]["android_boot_completed"])
        self.assertNotIn("token", str(report.json()).lower())

    def test_host_heartbeat_rejects_wrong_instance_secret(self):
        response = self.client.post(
            f"/api/instances/{self.instance['id']}/heartbeat",
            json={"telemetry": {"cpu_percent": 1}},
            headers={"Authorization": "Bearer wrong-secret"},
        )
        self.assertEqual(response.status_code, 401)

    def test_host_auto_registration_uses_os_store_and_background_service(self):
        with patch("scripts.heartbeat_secrets.get_secret", side_effect=RuntimeError("not registered")), \
             patch("scripts.instance_heartbeat.configure_agent") as configure, \
             patch("scripts.instance_heartbeat.install_service",
                   return_value={"registered": True, "service": "Windows Scheduled Task"}):
            response = self.client.post(
                f"/api/instances/{self.instance['id']}/heartbeat/auto-register"
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["credential_storage"], "OS-backed")
        self.assertNotIn("heartbeat_token", response.json())
        configure.assert_called_once()

    def test_android_agent_deploys_to_authorized_local_adb_guest(self):
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET adb_port=?,endpoint=? WHERE id=?",
                (5555, "127.0.0.1:5555", self.instance["id"]),
            )
        with patch("app.main.probe_monkey_emulator", return_value={"adb_path": "/opt/android/adb"}), \
             patch("app.main.run_hidden", return_value=subprocess.CompletedProcess([], 0, "device", "")), \
             patch("scripts.heartbeat_secrets.get_secret", side_effect=RuntimeError("not registered")), \
             patch("scripts.instance_heartbeat.configure_agent") as configure, \
             patch("scripts.instance_heartbeat.install_service",
                   return_value={"registered": True, "service": "Windows Scheduled Task"}), \
             patch("scripts.android_runtime_heartbeat.runtime_probe_adb",
                   return_value={"android_boot_completed": True, "ant_legion_installed": True}):
            response = self.client.post(
                "/api/monkey-emulator/deploy-android-agent",
                json={"instance_id": self.instance["id"], "watchdog": True},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["deployment_mode"], "host-managed-adb")
        self.assertTrue(response.json()["watchdog_enabled"])
        self.assertEqual(response.json()["adb_serial"], "127.0.0.1:5555")
        self.assertIn("does not install Python", response.json()["limitations"][0])
        configure.assert_called_once()


if __name__ == "__main__":
    unittest.main()
