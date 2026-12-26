import os
import asyncio
import subprocess
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from fastapi import BackgroundTasks

from app.emulator_scanner import probe_monkey_emulator, _monkey_emulator_discovery_record
from app.main import monkey_emulator_status, monkey_emulator_create, monkey_emulator_start, monkey_emulator_auto_provision_all


class MonkeyEmulatorProbeTests(unittest.TestCase):
    def test_qemu_prerequisites_are_detected_without_claiming_verified_runtime(self):
        def which(name):
            return {
                "qemu-system-x86_64": "/usr/bin/qemu-system-x86_64",
                "qemu-img": "/usr/bin/qemu-img",
            }.get(name)
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), \
             patch("app.emulator_scanner.shutil.which", side_effect=which), \
             patch("app.emulator_scanner.find_monkeybot_adb", return_value=None), \
             patch("app.emulator_scanner.run_hidden", return_value=subprocess.CompletedProcess([], 1, "", "")), \
             patch.dict(os.environ, {"MONKEY_EMULATOR_HOME": "", "MONKEY_EMULATOR_ADB_PORT": ""}, clear=False):
            result = probe_monkey_emulator()
        self.assertTrue(result["installation_detected"])
        self.assertTrue(result["qemu_available"])
        self.assertTrue(result["qemu_img_available"])
        self.assertEqual(result["runtime_status"], "Ghost Runtime (QEMU + WHPX/KVM)")
        self.assertFalse(result["runtime_verified"])
        self.assertFalse(result["instance_controls_enabled"])
        self.assertFalse(result["browser_bridge_ready"])
        self.assertEqual(result["adb_readiness"], "Unavailable")

    def test_adb_states_distinguish_detected_running_and_verified_boot(self):
        def which(name):
            return "/usr/bin/adb" if name == "adb" else (
                "/usr/bin/qemu-system-x86_64" if name == "qemu-system-x86_64" else None
            )
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), \
             patch("app.emulator_scanner.shutil.which", side_effect=which), \
             patch("app.emulator_scanner._run", return_value="List of devices attached\n127.0.0.1:5555 device product:android\n"), \
             patch("app.emulator_scanner.run_hidden", side_effect=[
                 subprocess.CompletedProcess([], 0, "not-json", ""),
                 subprocess.CompletedProcess([], 0, "1", ""),
                 subprocess.CompletedProcess([], 0, "Service package: found", ""),
             ]), \
             patch.dict(os.environ, {"MONKEY_EMULATOR_ADB_PORT": "5555"}, clear=False):
            result = probe_monkey_emulator()
        self.assertEqual(result["adb_readiness"], "Android Boot Verified")
        self.assertTrue(result["android_boot_verified"])
        self.assertEqual(result["adb_port"], 5555)

    def test_cli_status_surfaces_verified_runtime_and_local_agent_bridge(self):
        status_json = {"runtime_verified": True, "guest_boot_verified": True, "instance_controls_enabled": True, "base_image_verified": True, "accelerator": "kvm", "ant_legion_version": {"package": "com.global.antgame", "version_code": 123, "version_name": "8.1.0"}, "ant_legion_update_settings": {"auto_update_enabled": True, "update_url": "https://updates.example.invalid/manifest.json"}, "instances": [{"id": "nest-01", "name": "Nest 01", "running": True, "adb_port": 5555, "boot_verified": True, "game_foreground_verified": True, "runtime_verified": True}]}
        completed = subprocess.CompletedProcess([], 0, __import__("json").dumps(status_json), "")
        def which(name):
            return {"monkey-emu": "/opt/monkey-emu", "qemu-system-x86_64": "/usr/bin/qemu-system-x86_64", "qemu-img": "/usr/bin/qemu-img", "adb": "/usr/bin/adb"}.get(name)
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), patch("app.emulator_scanner.shutil.which", side_effect=which), patch("app.emulator_scanner.run_hidden", return_value=completed):
            result = probe_monkey_emulator()
        self.assertTrue(result["runtime_verified"])
        self.assertTrue(result["instance_controls_enabled"])
        self.assertTrue(result["browser_bridge_ready"])
        self.assertEqual(result["adb_readiness"], "Android Boot Verified")
        self.assertEqual(result["browser_bridge_transport"], "Authenticated MonkeyBot Local Agent HTTP API")
        self.assertEqual(result["ant_legion_version"]["version_code"], 123)
        self.assertEqual(result["ant_legion_update_settings"]["auto_update_enabled"], True)

    def test_idle_engine_bridge_is_ready_without_claiming_emulator_verified(self):
        # Regression: browser_bridge_ready used to equal runtime_verified, so
        # an online engine with no guest running read as "NOT VERIFIED" in
        # AccountMaster. Bridge readiness and emulator verification are
        # separate facts.
        status_json = {"runtime_verified": False, "guest_boot_verified": False,
                       "instance_controls_enabled": True, "instances": [
                           {"id": "nest-01", "name": "Nest 01", "running": False,
                            "boot_verified": False, "game_foreground_verified": False,
                            "runtime_verified": False}]}
        completed = subprocess.CompletedProcess([], 0, __import__("json").dumps(status_json), "")
        def which(name):
            return {"monkey-emu": "/opt/monkey-emu", "qemu-system-x86_64": "/usr/bin/qemu-system-x86_64", "qemu-img": "/usr/bin/qemu-img", "adb": "/usr/bin/adb"}.get(name)
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), patch("app.emulator_scanner.shutil.which", side_effect=which), patch("app.emulator_scanner.run_hidden", return_value=completed):
            result = probe_monkey_emulator()
        self.assertTrue(result["engine_online"])
        self.assertTrue(result["browser_bridge_ready"])
        self.assertEqual(result["browser_bridge_transport"], "Authenticated MonkeyBot Local Agent HTTP API")
        self.assertFalse(result["runtime_verified"])
        self.assertEqual(result["emulator_state"], "idle")

    def test_create_endpoint_validates_and_dispatches_to_local_cli(self):
        status = {"cli_path": "/opt/monkey-emu", "installation_detected": True,
                  "qemu_available": True, "qemu_img_available": True,
                  "base_image_verified": True, "instances": []}
        completed = subprocess.CompletedProcess([], 0, '{"id":"nest-01","name":"Nest 01","adb_port":16555}', "")
        with patch("app.main.probe_monkey_emulator", return_value=status), patch("app.main.run_hidden", return_value=completed) as run, patch("app.main._fleet_reserved_ports", return_value=set()), patch("app.main._port_listening", return_value=False):
            response = monkey_emulator_create({"name": "Nest 01", "adb_port": 5555, "display": "gtk", "vnc_port": 5901})
        self.assertTrue(response["success"])
        self.assertEqual(response["result"]["id"], "nest-01")
        # Legacy 5555 request is remapped out of the LDPlayer range.
        self.assertEqual(response["adb_port"], 16555)
        self.assertEqual(run.call_args.args[0], ["/opt/monkey-emu", "create", "Nest 01", "--adb-port", "16555", "--display", "gtk", "--vnc-port", "5901"])

    def test_start_endpoint_passes_boot_timeout_and_returns_readiness(self):
        status = {"cli_path": "/opt/monkey-emu"}
        completed = subprocess.CompletedProcess([], 0, '{"boot_verified":true,"runtime_verified":true}', "")
        with patch("app.main.probe_monkey_emulator", return_value=status), patch("app.main.run_hidden", return_value=completed) as run:
            response = monkey_emulator_start({"instance_id": "nest-01", "boot_timeout": 120})
        self.assertTrue(response["success"])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["/opt/monkey-emu", "status"], commands)
        self.assertIn(["/opt/monkey-emu", "start", "nest-01", "--boot-timeout", "120"], commands)

    def test_auto_provision_route_queues_authenticated_progress_job(self):
        staged = {"stage": "android_installer_open", "requires_interactive_install": True}
        tasks = BackgroundTasks()
        request = SimpleNamespace(headers={"authorization": "Bearer desktop-session"})
        finished = threading.Event()
        def setup(**kwargs):
            try:
                kwargs["progress_callback"]("qemu", 8, "QEMU is present.")
                return staged
            finally:
                finished.set()
        with patch("app.main.monkey_emulator_manager.auto_provision_all", side_effect=setup) as run:
            response = monkey_emulator_auto_provision_all({"finalize": False}, tasks, request)
            self.assertEqual(response["state"], "queued")
            self.assertTrue(finished.wait(2), "host provisioning worker did not start promptly")
        from app import main
        job = main._AUTO_SETUP_JOBS[response["job_id"]]
        self.assertEqual(job["state"], "needs_action")
        self.assertTrue(any(entry["message"] == "QEMU is present." for entry in job["logs"]))
        self.assertIsNone(job["error"])
        self.assertTrue(job["result"]["requires_interactive_install"])
        self.assertEqual(run.call_args.kwargs["finalize"], False)
        self.assertEqual(run.call_args.kwargs["api_token"], "desktop-session")
        self.assertTrue(callable(run.call_args.kwargs["progress_callback"]))

    def test_generic_job_route_reads_live_auto_setup_snapshot(self):
        from app import main
        job_id = "test-auto-setup-job"
        main._AUTO_SETUP_JOBS[job_id] = {
            "job_id": job_id, "state": "running", "stage": "iso_download",
            "progress": 17, "message": "Downloading ISO", "logs": [], "error": None,
        }
        snapshot = main.monkey_emulator_job_progress(job_id)
        self.assertEqual(snapshot["stage"], "iso_download")
        self.assertEqual(snapshot["progress"], 17)

    def test_status_includes_recent_auto_setup_jobs(self):
        from app import main
        main._AUTO_SETUP_JOBS["status-job"] = {
            "job_id": "status-job", "state": "running", "stage": "qemu",
            "progress": 8, "logs": [{"stage": "qemu", "progress": 8, "message": "QEMU check"}],
            "error": None,
        }
        with patch("app.main.probe_monkey_emulator", return_value={"qemu_available": True}):
            response = main.monkey_emulator_status()
        self.assertEqual(response["auto_setup_jobs"][-1]["job_id"], "status-job")
        self.assertEqual(response["auto_setup_jobs"][-1]["logs"][0]["message"], "QEMU check")

    def test_auto_provision_route_rejects_non_boolean_finalize_flag(self):
        from fastapi import HTTPException
        tasks = BackgroundTasks()
        request = SimpleNamespace(headers={"authorization": "Bearer desktop-session"})
        with self.assertRaises(HTTPException) as caught:
            monkey_emulator_auto_provision_all({"finalize": "yes"}, tasks, request)
        self.assertEqual(caught.exception.status_code, 400)

    def test_discovery_record_is_explicitly_gated(self):
        status = {
            "installation_detected": True, "adb_readiness": "Detected",
            "adb_port": 5555, "adb_serial": "127.0.0.1:5555",
            "cli_path": None, "qemu_path": "/usr/bin/qemu-system-x86_64",
            "installation_path": None, "message": "Prerequisites only."
        }
        with patch("app.emulator_scanner.probe_monkey_emulator", return_value=status):
            record = _monkey_emulator_discovery_record()
        self.assertEqual(record["provider"], "MonkeyEmu")
        self.assertTrue(record["discovery_key"].startswith("monkeyemu:"))
        self.assertEqual(record["emulator_state"], "stopped")
        self.assertFalse(record["runtime_verified"])
        self.assertFalse(record["instance_controls_enabled"])

    def test_status_api_reports_read_only_probe(self):
        with patch("app.main.probe_monkey_emulator", return_value={
            "provider": "MonkeyEmu", "installation_detected": True,
            "runtime_status": "Experimental QEMU Runtime",
            "adb_readiness": "Detected", "runtime_verified": False,
            "instance_controls_enabled": False, "browser_bridge_ready": False,
        }):
            response = monkey_emulator_status()
        self.assertEqual(response["provider"], "MonkeyEmu")
        self.assertFalse(response["instance_controls_enabled"])
        self.assertFalse(response["browser_bridge_ready"])


if __name__ == "__main__":
    unittest.main()
