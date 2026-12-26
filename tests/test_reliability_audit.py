"""Execution-path regressions for the overnight reliability/security audit.

Each test drives the real code path that previously failed silently:
Discord sign-in failing open, undefined-name NameErrors swallowed by
broad except blocks, and unbounded caches/reads.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from app import adb_transport, beta_auth, remote_gateway
from app.character_switcher import CharacterSwitcher


class DiscordOwnerBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.owner_path = Path(self.temp.name) / "discord_owner.json"
        self.env = patch.dict(os.environ, {
            "MONKEY_BOT_DISCORD_OWNER_PATH": str(self.owner_path),
            "DISCORD_ALLOWED_USER_IDS": "",
            "DISCORD_OWNER_USER_ID": "",
            "DISCORD_OPEN_BETA": "",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_first_signer_claims_owner_and_strangers_are_denied(self):
        beta_auth._authorize_discord_user("111")  # operator claims the install
        self.assertEqual(
            json.loads(self.owner_path.read_text())["discord_user_id"], "111")
        beta_auth._authorize_discord_user("111")  # owner can sign in again
        with self.assertRaises(HTTPException) as denied:
            beta_auth._authorize_discord_user("222")
        self.assertEqual(denied.exception.status_code, 403)
        self.assertEqual(beta_auth.discord_access_mode(), "owner_claimed")

    def test_allowlist_admits_listed_and_denies_others_without_claiming(self):
        with patch.dict(os.environ, {"DISCORD_ALLOWED_USER_IDS": "333, 444"}):
            beta_auth._authorize_discord_user("444")
            with self.assertRaises(HTTPException):
                beta_auth._authorize_discord_user("555")
            self.assertEqual(beta_auth.discord_access_mode(), "allowlist")
        self.assertFalse(self.owner_path.exists())

    def test_explicit_owner_admitted_alongside_allowlist(self):
        with patch.dict(os.environ, {
            "DISCORD_ALLOWED_USER_IDS": "333",
            "DISCORD_OWNER_USER_ID": "999",
        }):
            beta_auth._authorize_discord_user("999")
            with self.assertRaises(HTTPException):
                beta_auth._authorize_discord_user("111")

    def test_open_beta_is_explicit_opt_in_only(self):
        self.assertEqual(beta_auth.discord_access_mode(), "owner_bootstrap")
        with patch.dict(os.environ, {"DISCORD_OPEN_BETA": "1"}):
            beta_auth._authorize_discord_user("anyone")
            beta_auth._authorize_discord_user("someone-else")
            self.assertEqual(beta_auth.discord_access_mode(), "open_beta")
        self.assertFalse(self.owner_path.exists())


class RemoteGatewayManagedQemuTests(unittest.TestCase):
    def test_inventory_drops_rows_without_wellformed_ids(self):
        rows = {"instances": [
            {"id": "monkeyemu-01", "running": True, "adb_port": 5555},
            {"id": "--help", "running": True},
            {"id": "", "running": True},
            "not-a-row",
        ]}
        with patch("app.monkey_emulator_manager.run_cli", return_value=rows) as run:
            result = remote_gateway._managed_qemu_instances()
        self.assertEqual([row["id"] for row in result], ["monkeyemu-01"])
        run.assert_called_once_with("instance-manager-status", timeout=40)

    def test_restart_validates_id_and_stops_before_starting(self):
        with patch("app.monkey_emulator_manager.run_cli",
                   side_effect=[{"stopped": True}, {"started": True}]) as run:
            result = remote_gateway._restart_managed_qemu("monkeyemu-01")
        self.assertEqual(result, {"stopped": {"stopped": True},
                                  "started": {"started": True}})
        self.assertEqual(run.call_args_list[0].args, ("stop", "monkeyemu-01"))
        self.assertEqual(run.call_args_list[1].args[0], "start")
        with patch("app.monkey_emulator_manager.run_cli") as run:
            with self.assertRaises(ValueError):
                remote_gateway._restart_managed_qemu("--force")
            run.assert_not_called()

    def test_stop_all_actually_stops_managed_guests(self):
        inventory = {"instances": [
            {"id": "monkeyemu-01", "running": True},
            {"id": "monkeyemu-02", "running": False},
        ]}
        calls = []

        def fake_run_cli(command, *args, **kwargs):
            calls.append((command, args))
            return inventory if command == "instance-manager-status" else {"ok": True}

        with patch("app.monkey_emulator_manager.run_cli", side_effect=fake_run_cli), \
                patch("app.fleet_command.emergency_pause_fleet",
                      return_value={"paused": True}):
            result = remote_gateway.execute_allowlisted_fleet_command("stop_all")
        self.assertIsNone(result["inventory_error"])
        self.assertEqual(
            [row["instance_id"] for row in result["managed_qemu"]],
            ["monkeyemu-01"])
        self.assertIn(("stop", ("monkeyemu-01",)), calls)


class CharacterSwitcherTemplatePathTests(unittest.TestCase):
    def test_real_pil_template_scoring_finds_manage_char_tile(self):
        # No injected scorer: this is the path that raised NameError on the
        # unimported PIL Image name and silently returned no region.
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            gradient = Image.new("L", (64, 64))
            gradient.putdata([(x * 4) % 256 for _y in range(64) for x in range(64)])
            gradient.convert("RGB").save(
                template_dir / "screen_manage_char_abc.png")
            image = Image.new("RGB", (600, 900), (0, 0, 0))
            image.paste(gradient.resize((124, 90)).convert("RGB"), (38, 260))
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None, template_dir=template_dir)
            result = switcher._manage_char_template_region({
                "image": image,
                "lines": [{"text": "Settings", "confidence": 98, "left": 240,
                           "top": 28, "width": 120, "height": 28}],
            })
        self.assertIsNotNone(result)
        self.assertEqual(result["label"], "Manage Char.")
        self.assertGreaterEqual(result["template_score"], 0.80)


class AdbClientCacheTests(unittest.TestCase):
    def test_client_cache_is_bounded_and_reuses_clients(self):
        with patch.object(adb_transport.ADBSocketClient, "run",
                          return_value="ok") as run:
            first = adb_transport.run_adb_command("adb", "serial-0", ["shell", "true"])
            again = adb_transport.run_adb_command("adb", "serial-0", ["shell", "true"])
            for index in range(adb_transport._MAX_CACHED_CLIENTS + 10):
                adb_transport.run_adb_command(
                    "adb", f"serial-{index + 1}", ["shell", "true"])
        self.assertEqual(first, "ok")
        self.assertEqual(again, "ok")
        self.assertLessEqual(len(adb_transport._CLIENTS),
                             adb_transport._MAX_CACHED_CLIENTS)
        self.assertEqual(run.call_count, adb_transport._MAX_CACHED_CLIENTS + 12)


def _load_vendor_module(name):
    engine_dir = (Path(__file__).resolve().parents[1]
                  / "app" / "vendor" / "monkey_emulator")
    if str(engine_dir) not in sys.path:
        sys.path.insert(0, str(engine_dir))
    spec = importlib.util.spec_from_file_location(
        f"audit_vendor_{name}", engine_dir / "engine" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VendorUndefinedNameTests(unittest.TestCase):
    def test_bootstrap_status_runs_without_name_error(self):
        bootstrap = _load_vendor_module("bootstrap")
        with tempfile.TemporaryDirectory() as folder:
            bootstrap.BASE_IMAGE = Path(folder) / "base.qcow2"
            status = bootstrap.status()
        self.assertIsNone(status["base_image"])
        self.assertFalse(status["installed_marker_valid"])
        self.assertFalse(status["install_pending"])

    def test_android_agent_probe_survives_adb_timeout(self):
        agent = _load_vendor_module("android_runtime_agent")
        item = {"running": True, "adb_port": 5555}
        with patch.object(agent.runtime, "_find", return_value=item), \
                patch.object(agent.runtime, "adb_binary", return_value="adb"), \
                patch.object(agent, "run_hidden",
                             side_effect=subprocess.TimeoutExpired("adb", 8)), \
                patch.object(agent, "probe_guest",
                             return_value={"serial": "127.0.0.1:5555", "foreground": True}):
            result = agent.probe_instance("monkeyemu-01")
        self.assertTrue(result["foreground"])
        self.assertEqual(result["serial"], "127.0.0.1:5555")


if __name__ == "__main__":
    unittest.main()
