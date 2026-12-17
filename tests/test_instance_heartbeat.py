import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.instance_heartbeat import Config, auto_register, collect_host_telemetry, install_service, main, secure_store_set, send_heartbeat


class HeartbeatAgentTests(unittest.TestCase):
    def test_config_requires_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Set MONKEY_BOT_URL"):
                Config.from_env()

    def test_secure_store_rejects_plaintext_keyring_backend(self):
        import keyring
        class PlaintextKeyring:
            priority = 1
        PlaintextKeyring.__module__ = "keyrings.alt.file"
        with patch.object(keyring, "get_keyring", return_value=PlaintextKeyring()):
            with self.assertRaisesRegex(RuntimeError, "not an encrypted OS vault"):
                secure_store_set("heartbeat:instance-1", "secret-token")

    def test_config_rejects_non_https_remote_url(self):
        env = {
            "MONKEY_BOT_URL": "http://example.com",
            "MONKEY_BOT_INSTANCE_ID": "instance-1",
            "MONKEY_BOT_HEARTBEAT_TOKEN": "secret",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "Use HTTPS"):
                Config.from_env()

    def test_config_accepts_loopback_and_reads_interval(self):
        env = {
            "MONKEY_BOT_URL": "http://127.0.0.1:8000/",
            "MONKEY_BOT_INSTANCE_ID": "instance-1",
            "MONKEY_BOT_HEARTBEAT_TOKEN": "secret",
            "MONKEY_BOT_HEARTBEAT_INTERVAL": "30",
        }
        with patch.dict(os.environ, env, clear=True):
            config = Config.from_env()
        self.assertEqual(config.base_url, "http://127.0.0.1:8000")
        self.assertEqual(config.interval_seconds, 30)

    def test_sends_authorized_post_and_parses_response(self):
        config = Config("https://bot.example", "instance/one", "private-token")
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{"id":"instance/one","status":"online"}'

        def fake_urlopen(request, timeout):
            self.assertEqual(request.full_url, "https://bot.example/api/instances/instance%2Fone/heartbeat")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer private-token")
            self.assertEqual(timeout, 10)
            return Response()

        with patch("scripts.instance_heartbeat.urlopen", side_effect=fake_urlopen):
            result = send_heartbeat(config)
        self.assertEqual(result["status"], "online")


    def test_config_loads_heartbeat_credential_from_os_vault(self):
        env = {"MONKEY_BOT_URL": "https://bot.example", "MONKEY_BOT_INSTANCE_ID": "host-1"}
        with patch.dict(os.environ, env, clear=True), \
             patch("scripts.instance_heartbeat.secure_store_get", return_value="vault-token") as get:
            config = Config.from_env()
        self.assertEqual(config.token, "vault-token")
        get.assert_called_once_with("heartbeat:host-1")

    def test_auto_register_stores_rotated_token_only_in_os_vault(self):
        config = Config("http://127.0.0.1:8000", "instance-7", "", admin_token="desktop-token")
        with patch("scripts.instance_heartbeat._request_json", return_value={"heartbeat_token": "new-agent-token"}) as request, \
             patch("scripts.instance_heartbeat.secure_store_set") as store:
            enrolled = auto_register(config)
        self.assertEqual(enrolled.token, "new-agent-token")
        request.assert_called_once()
        self.assertIn("/api/instances/instance-7/heartbeat/auto-register", request.call_args.args[0])
        self.assertEqual(request.call_args.args[1], "desktop-token")
        store.assert_called_once_with("heartbeat:instance-7", "new-agent-token")

    def test_host_telemetry_contains_platform_process_and_adb_signals(self):
        with patch("scripts.instance_heartbeat._safe_process_inventory", return_value={
            "qemu_processes": 2, "ldplayer_processes": 1, "process_inventory_available": True
        }), patch("scripts.instance_heartbeat._adb_status", return_value={
            "adb_available": True, "adb_online_devices": 2, "adb_port_5555_healthy": True
        }):
            report = collect_host_telemetry()
        self.assertIn(report["platform"], {"Windows", "Linux", "Darwin"})
        self.assertIn("cpu_percent", report)
        self.assertIn("ram_total_mb", report)
        self.assertEqual(report["qemu_processes"], 2)
        self.assertEqual(report["adb_online_devices"], 2)
        self.assertIn("uptime_seconds", report)

    def test_auto_register_rejects_missing_agent_token(self):
        config = Config("http://127.0.0.1:8000", "instance-8", "", admin_token="desktop-token")
        with patch("scripts.instance_heartbeat._request_json", return_value={}), \
             patch("scripts.instance_heartbeat.secure_store_set") as store:
            with self.assertRaisesRegex(RuntimeError, "did not return"):
                auto_register(config)
        store.assert_not_called()



    def test_service_registration_uses_os_service_and_never_embeds_bearer_token(self):
        config = Config("http://127.0.0.1:8000", "guest-1", "SECRET-BEARER", 60)
        with tempfile.TemporaryDirectory() as folder:
            # pathlib.Path selects its concrete implementation from os.name. Keep
            # the runner's native path class while simulating the Linux service branch.
            path_type = type(Path(folder))
            home = path_type(folder)
            script_path = home / "scripts" / "android_runtime_heartbeat.py"
            unit = home / ".config" / "systemd" / "user" / "monkeybot-android-runtime-heartbeat.service"
            with patch("scripts.instance_heartbeat.Path", path_type), \
                 patch("scripts.instance_heartbeat.os.name", "posix"), \
                 patch("scripts.instance_heartbeat.Path.home", return_value=home), \
                 patch("scripts.instance_heartbeat.platform.system", return_value="Linux"), \
                 patch("scripts.instance_heartbeat.subprocess.run") as run:
                run.return_value = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
                service = install_service(
                    config,
                    service_name="MonkeyBot Android Runtime Heartbeat",
                    script_path=script_path,
                    extra_args=["--adb-serial", "127.0.0.1:5555", "--watchdog"],
                )
                self.assertTrue(unit.is_file())
                unit_text = unit.read_text(encoding="utf-8")
        self.assertEqual(service, "systemd-user")
        self.assertIn("--adb-serial", unit_text)
        self.assertIn("127.0.0.1:5555", unit_text)
        self.assertNotIn("SECRET-BEARER", unit_text)
        self.assertEqual(run.call_count, 2)


    def test_install_service_persists_supplied_heartbeat_token_in_os_vault(self):
        config = Config("https://bot.example", "guest-1", "one-time-agent-token")
        with patch("scripts.instance_heartbeat.Config.from_env", return_value=config), \\
             patch("scripts.instance_heartbeat.auto_register", return_value=config), \\
             patch("scripts.instance_heartbeat.secure_store_set") as store, \\
             patch("scripts.instance_heartbeat.install_service", return_value="systemd-user"), \\
             patch("scripts.instance_heartbeat.sys.argv", ["instance_heartbeat.py", "--install-service"]), \\
             patch("scripts.instance_heartbeat.sys.stdout"):
            self.assertEqual(main(), 0)
        store.assert_called_once_with("heartbeat:guest-1", "one-time-agent-token")



if __name__ == "__main__":
    unittest.main()
