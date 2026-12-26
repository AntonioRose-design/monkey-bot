"""Execution-path tests for the MultiPlayer backend launch fixes.

QEMU/ADB/CLI are mocked throughout; no real guest is started.
CI rerun note: full local suite 1330 OK; Ubuntu job failed once with no
annotation detail (Windows + lint green) — rerunning to check for flake.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "vendor" / "monkey_emulator"))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import connect  # noqa: E402
from app.main import app  # noqa: E402
from engine import ant_legion_cli, ant_legion_runtime as runtime  # noqa: E402

READY_PROBE = {
    "cli_path": "/opt/monkey-emu", "qemu_available": True,
    "qemu_img_available": True, "base_image_verified": True, "instances": [],
}


class MultiPlayerBackendApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def seed(self, row_id, **overrides):
        row = {
            "id": row_id, "name": row_id, "provider": "LDPlayer", "status": "offline",
            "endpoint": None, "created_at": "2026-12-24T00:00:00Z",
            "updated_at": "2026-12-24T00:00:00Z", "discovery_key": f"ldplayer:{row_id}",
            "emulator_engine": "LDPlayer", "emulator_index": 3, "adb_port": 5561,
            "emulator_state": "stopped", "console_path": None, "bot_enabled": 1,
            "adb_status": "unknown", "adb_message": "",
        }
        row.update(overrides)
        columns = ",".join(row)
        marks = ",".join("?" for _ in row)
        with connect() as db:
            db.execute(f"INSERT INTO android_instances({columns}) VALUES({marks})",
                       tuple(row.values()))
        return row

    def test_create_preflight_is_human_409_with_auto_setup_next_step(self):
        probe = {**READY_PROBE, "base_image_verified": False,
                 "base_image": "C:\\Users\\Admin\\.monkey-emulator\\base\\base.qcow2"}
        with patch("app.main.probe_monkey_emulator", return_value=probe), \
             patch("app.main._monkey_emulator_action") as action:
            response = self.client.post("/api/monkey-emulator/create",
                                        json={"name": "Nest 01", "adb_port": 5555})
        self.assertEqual(response.status_code, 409)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "auto_setup_required")
        self.assertIn("Auto-Setup", detail["next_step"])
        self.assertIn("verified Android base image", detail["message"])
        self.assertNotIn("C:\\", json.dumps(detail))
        action.assert_not_called()

    def test_create_allocates_managed_port_skipping_fleet_and_listening(self):
        self.seed("ld-1", adb_port=16555)
        probe = {**READY_PROBE, "instances": [{"id": "m1", "adb_port": 16556}]}
        captured = {}

        def action(command, *args, timeout=180):
            captured["command"] = command
            captured["args"] = args
            return {"success": True, "result": {"id": "nest-01", "adb_port": int(args[2])}}

        with patch("app.main.probe_monkey_emulator", return_value=probe), \
             patch("app.main._monkey_emulator_action", side_effect=action), \
             patch("app.main._port_listening", side_effect=lambda port: port == 16557):
            response = self.client.post("/api/monkey-emulator/create",
                                        json={"name": "Nest 01", "adb_port": 5555})
        self.assertEqual(response.status_code, 200)
        # 16555 fleet DB, 16556 managed probe, 16557 listening -> 16558.
        self.assertEqual(response.json()["adb_port"], 16558)
        self.assertEqual(captured["args"][1:3], ("--adb-port", "16558"))

    def test_can_launch_and_launch_reason_for_external_adb_and_managed(self):
        console = self.root / "ldconsole.exe"
        console.write_bytes(b"fake")
        (self.root / "vms" / "leidian3").mkdir(parents=True)
        self.seed("ld-1", console_path=str(console))
        self.seed("adb-1", provider="ADB", emulator_engine="ADB", emulator_index=None,
                  discovery_key="adb:127.0.0.1:5599", adb_port=5599)
        self.seed("emu-1", provider="MonkeyEmu", emulator_engine="MonkeyEmu",
                  emulator_index=None, discovery_key="monkeyemu:nest-01",
                  adb_port=16555, emulator_state="running", status="online")
        # Default fleet excludes generic ADB; explicit opt-in shows it.
        default_ids = {row["id"] for row in self.client.get("/api/instances").json()}
        self.assertEqual(default_ids, {"ld-1", "emu-1"})
        response = self.client.get("/api/instances?include_external=true")
        self.assertEqual(response.status_code, 200)
        rows = {row["id"]: row for row in response.json()}
        self.assertTrue(rows["ld-1"]["can_launch"])
        self.assertEqual(rows["ld-1"]["launch_via"], "instance")
        self.assertIn("LDPlayer", rows["ld-1"]["launch_reason"])
        self.assertFalse(rows["ld-1"]["can_delete"])
        self.assertFalse(rows["adb-1"]["can_launch"])
        self.assertIn("ADB-only", rows["adb-1"]["launch_reason"])
        self.assertTrue(rows["emu-1"]["can_launch"])
        self.assertEqual(rows["emu-1"]["launch_via"], "monkey_emulator")
        self.assertEqual(rows["emu-1"]["managed_instance_id"], "nest-01")
        self.assertIn("Already running", rows["emu-1"]["launch_reason"])
        self.assertFalse(rows["emu-1"]["can_delete"])

        state = self.client.get("/api/state")
        self.assertEqual(state.json()["counts"]["total"], 2)
        self.assertEqual(state.json()["counts"]["running"], 1)
        self.assertEqual(state.json()["counts"]["launchable"], 2)

    def test_delete_managed_stopped_refuses_running_and_external(self):
        self.seed("emu-1", provider="MonkeyEmu", emulator_engine="MonkeyEmu",
                  emulator_index=None, discovery_key="monkeyemu:nest-01", adb_port=16555)
        with patch("app.main._monkey_emulator_action",
                   return_value={"success": True, "result": {"deleted": True}}) as action:
            response = self.client.delete("/api/instances/emu-1")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deleted"])
        action.assert_called_once_with("delete", "nest-01", timeout=120)
        with connect() as db:
            self.assertIsNone(db.execute(
                "SELECT id FROM android_instances WHERE id='emu-1'").fetchone())

        self.seed("emu-2", provider="MonkeyEmu", emulator_engine="MonkeyEmu",
                  emulator_index=None, discovery_key="monkeyemu:nest-02",
                  adb_port=16556, emulator_state="running")
        with patch("app.main._monkey_emulator_action") as action:
            response = self.client.delete("/api/instances/emu-2")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "instance_running")
        action.assert_not_called()

        self.seed("ld-1")
        response = self.client.delete("/api/instances/ld-1")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "external_instance")

    def test_start_is_idempotent_when_guest_already_running(self):
        with patch("app.main._monkey_emulator_action",
                   side_effect=HTTPException(409, "Instance already running")), \
             patch("app.main.probe_monkey_emulator", return_value={}):
            response = self.client.post("/api/monkey-emulator/start",
                                        json={"instance_id": "nest-01"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["already_running"])

    def test_start_surfaces_qemu_early_exit_as_502(self):
        launched = {"success": True, "result": {
            "qemu_exited_early": True, "exit_code": 1,
            "message": "QEMU exited immediately (code 1) before Android could boot.",
            "next_step": "Run Auto-Setup to repair QEMU.",
        }}
        with patch("app.main._monkey_emulator_action", return_value=launched):
            response = self.client.post("/api/monkey-emulator/start",
                                        json={"instance_id": "nest-01"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"]["code"], "qemu_exited_early")

    def test_launch_route_delegates_managed_and_is_idempotent_external(self):
        self.seed("emu-1", provider="MonkeyEmu", emulator_engine="MonkeyEmu",
                  emulator_index=None, discovery_key="monkeyemu:nest-01",
                  adb_port=16555, emulator_state="running", status="online")
        started = {"success": True, "result": {"already_running": True, "running": True,
                                               "boot_verified": True}}
        with patch("app.main.monkey_emulator_start", return_value=started) as start:
            response = self.client.post("/api/instances/emu-1/launch")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["already_running"])
        self.assertEqual(response.json()["managed_instance_id"], "nest-01")
        start.assert_called_once_with({"instance_id": "nest-01"})

        console = self.root / "ldconsole.exe"
        console.write_bytes(b"fake")
        self.seed("ld-1", console_path=str(console), emulator_state="running",
                  status="online")
        with patch("app.main.launch_emulator_instance") as launch, \
             patch("app.main._finish_emulator_launch"):
            response = self.client.post("/api/instances/ld-1/launch")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["already_running"])
        self.assertEqual(response.json()["emulator_state"], "running")
        launch.assert_not_called()

    def test_managed_instances_counts_and_labels_are_honest(self):
        payload = {
            "instances": [
                {"id": "a", "running": True, "boot_verified": False,
                 "runtime_verified": False, "game_foreground_verified": False,
                 "state_label": "Ant Legion Active"},
                {"id": "b", "running": False, "state_label": "Ant Legion Active"},
            ],
            "counts": {"total": 99, "running": 99, "active": 99},
        }
        with patch("app.main._monkey_emulator_cli", return_value=payload):
            response = self.client.get("/api/monkey-emulator/instances")
        body = response.json()
        self.assertEqual(body["counts"], {"total": 2, "running": 1, "stopped": 1,
                                          "boot_verified": 0, "active": 0})
        self.assertEqual(body["instances"][0]["state_label"], "Running — boot not verified")
        self.assertEqual(body["instances"][1]["state_label"], "Stopped")
        self.assertTrue(body["instances"][1]["can_delete"])


class ManagedRuntimeTests(unittest.TestCase):
    def make_instance(self, root, instance_id="nest-01", adb_port=16555, running=False):
        folder = root / "instances" / instance_id
        folder.mkdir(parents=True)
        disk = folder / "ant-legion.qcow2"
        disk.write_bytes(b"qcow2")
        record = {"id": instance_id, "name": instance_id, "disk": str(disk),
                  "adb_port": adb_port, "vnc_port": None, "display_mode": "none",
                  "created_at": 1}
        (folder / "instance.json").write_text(json.dumps(record))
        if running:
            (folder / "qemu.pid").write_text(str(os.getpid()))
        return folder, record

    def test_allocate_managed_port_skips_assigned_and_listening(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.make_instance(root, "nest-01", adb_port=16555)
            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "_port_listening",
                              side_effect=lambda port: port == 16556):
                self.assertEqual(runtime.allocate_managed_adb_port(5555), 16557)
                self.assertEqual(runtime.allocate_managed_adb_port(None), 16557)
                self.assertEqual(runtime.allocate_managed_adb_port(16560), 16560)

    def test_create_missing_base_error_is_human_without_raw_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "base_image", return_value=root / "missing.qcow2"), \
                 patch.object(runtime, "_port_listening", return_value=False):
                with self.assertRaises(FileNotFoundError) as caught:
                    runtime.create("Nest 01", 5555)
            self.assertIn("Auto-Setup", str(caught.exception))
            self.assertNotIn(str(root), str(caught.exception))

    def test_delete_refuses_running_and_removes_stopped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder, _ = self.make_instance(root, running=True)
            with patch.object(runtime, "runtime_root", return_value=root):
                with self.assertRaisesRegex(RuntimeError, "Stop this nest"):
                    runtime.delete("nest-01")
                (folder / "qemu.pid").unlink()
                result = runtime.delete("nest-01")
            self.assertTrue(result["deleted"])
            self.assertFalse(folder.exists())

    def test_cli_delete_dispatches_to_runtime(self):
        output = io.StringIO()
        with patch.object(ant_legion_cli.runtime, "delete",
                          return_value={"id": "nest-01", "deleted": True}) as delete, \
             redirect_stdout(output):
            code = ant_legion_cli.main(["delete", "nest-01"])
        self.assertEqual(code, 0)
        delete.assert_called_once_with("nest-01")
        self.assertTrue(json.loads(output.getvalue())["deleted"])

    def test_start_already_running_reuses_guest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.make_instance(root, running=True)
            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "wait_for_boot",
                              return_value={"id": "nest-01", "serial": "127.0.0.1:16555",
                                            "boot_verified": True, "reason": "ready"}), \
                 patch.object(runtime, "launch_ant_legion",
                              return_value={"launched": True, "verified": True}), \
                 patch.object(runtime, "_apply_instance_android_settings"), \
                 patch.object(runtime, "host_accelerator", return_value=("tcg", False)), \
                 patch.object(runtime, "_popen_hidden") as popen:
                result = runtime.start("nest-01", boot_timeout=30)
            self.assertTrue(result["already_running"])
            self.assertTrue(result["boot_verified"])
            popen.assert_not_called()

    def test_start_qemu_early_exit_migrates_legacy_port_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder, _ = self.make_instance(root, adb_port=5555)

            class DeadProc:
                pid = 999999
                returncode = 1

                def poll(self):
                    return 1

            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "_port_listening", return_value=False), \
                 patch.object(runtime, "launch_args", return_value=["qemu-system-x86_64"]), \
                 patch.object(runtime, "_popen_hidden", return_value=DeadProc()), \
                 patch.object(runtime, "host_accelerator", return_value=("tcg", False)):
                result = runtime.start("nest-01", boot_timeout=30)
            self.assertTrue(result["qemu_exited_early"])
            self.assertEqual(result["exit_code"], 1)
            self.assertIn("QEMU exited immediately", result["message"])
            self.assertIn("Auto-Setup", result["next_step"])
            self.assertFalse((folder / "qemu.pid").exists())
            saved = json.loads((folder / "instance.json").read_text())
            self.assertEqual(saved["adb_port"], 16555)
            self.assertFalse(saved["running"])

    def test_start_whpx_early_exit_retries_tcg_and_boots(self):
        # `-accel help` lists WHPX when compiled in, even if the WHPX
        # Windows feature is off; QEMU then exits immediately. Start must
        # retry TCG once instead of declaring MultiPlayer broken.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.make_instance(root)

            class Proc:
                def __init__(self, pid):
                    self.pid = pid
                    self.returncode = None
                def poll(self):
                    return None

            boots = [
                {"id": "nest-01", "serial": "127.0.0.1:16555",
                 "boot_verified": False, "reason": "qemu_exited_early",
                 "qemu_exited_early": True, "exit_code": 1},
                {"id": "nest-01", "serial": "127.0.0.1:16555",
                 "boot_verified": True, "reason": "ready"},
            ]
            accels = []
            def fake_args(item, accel_override=None):
                accels.append(accel_override)
                return ["qemu-system-x86_64", "-accel", accel_override]
            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "_port_listening", return_value=False), \
                 patch.object(runtime, "launch_args", side_effect=fake_args), \
                 patch.object(runtime, "_popen_hidden",
                              side_effect=[Proc(111), Proc(222)]) as popen, \
                 patch.object(runtime, "wait_for_boot", side_effect=boots), \
                 patch.object(runtime, "_apply_instance_android_settings"), \
                 patch.object(runtime, "launch_ant_legion",
                              return_value={"launched": True, "verified": True}), \
                 patch.object(runtime, "host_accelerator", return_value=("whpx", True)):
                result = runtime.start("nest-01", boot_timeout=30)
            self.assertEqual(accels, ["whpx", "tcg"])
            self.assertEqual(popen.call_count, 2)
            self.assertTrue(result["boot_verified"])
            self.assertEqual(result["accelerator"], "tcg")
            self.assertTrue(result["accelerator_fallback"])
            self.assertEqual(result["pid"], 222)


if __name__ == "__main__":
    unittest.main()
