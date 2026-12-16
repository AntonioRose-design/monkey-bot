import os
import unittest
from unittest.mock import patch

from scripts.instance_heartbeat import Config, collect_telemetry, send_heartbeat


class FakeStore:
    def __init__(self, values=None):
        self.values = dict(values or {})
    def get_secret(self, name):
        return self.values.get(name)
    def set_secret(self, name, value):
        self.values[name] = value
    def delete_secret(self, name):
        self.values.pop(name, None)


class HeartbeatAgentTests(unittest.TestCase):
    def test_config_defaults_to_localhost_without_env_tokens(self):
        with patch.dict(os.environ, {}, clear=True):
            config = Config.from_env()
        self.assertEqual(config.base_url, "http://127.0.0.1:8000")
        self.assertEqual(config.interval_seconds, 60)

    def test_config_rejects_non_https_remote_url(self):
        with patch.dict(os.environ, {"MONKEY_BOT_URL": "http://example.com"}, clear=True):
            with self.assertRaisesRegex(ValueError, "Remote MonkeyBot endpoints require HTTPS"):
                Config.from_env()

    def test_config_accepts_loopback_and_reads_interval(self):
        env = {"MONKEY_BOT_URL": "http://127.0.0.1:8000/", "MONKEY_BOT_HEARTBEAT_INTERVAL": "30"}
        with patch.dict(os.environ, env, clear=True):
            config = Config.from_env()
        self.assertEqual(config.base_url, "http://127.0.0.1:8000")
        self.assertEqual(config.interval_seconds, 30)

    def test_config_bounds_heartbeat_interval(self):
        with patch.dict(os.environ, {"MONKEY_BOT_HEARTBEAT_INTERVAL": "2"}, clear=True):
            with self.assertRaisesRegex(ValueError, "between 15 and 3600"):
                Config.from_env()

    def test_collect_telemetry_includes_processes_memory_adb_and_uptime(self):
        with patch("scripts.instance_heartbeat._process_names", return_value=[
            "qemu-system-x86_64", "dnplayer.exe", "HD-Player.exe"
        ]), patch("scripts.instance_heartbeat._memory_snapshot", return_value=(8192, 4096)), \
             patch("scripts.instance_heartbeat._cpu_percent", return_value=23.5), \
             patch("scripts.instance_heartbeat._uptime_seconds", return_value=900), \
             patch("scripts.instance_heartbeat._port_open", side_effect=lambda port: port == 5037):
            result = collect_telemetry()
        self.assertEqual(result["processes"], {"qemu": 1, "ldplayer": 1, "bluestacks": 1})
        self.assertEqual(result["ram_total_mb"], 8192)
        self.assertEqual(result["cpu_percent"], 23.5)
        self.assertTrue(result["adb_server_healthy"])
        self.assertEqual(result["uptime_seconds"], 900)

    def test_bootstrap_uses_local_loopback_api_and_os_store(self):
        config = Config("http://127.0.0.1:8000", 60, 10)
        store = FakeStore()
        calls = []
        def fake_request(url, payload=None, token=None, timeout=10):
            calls.append((url, payload, token, timeout))
            return {"host_id": "host-1", "heartbeat_token": "one-time-secret"}
        with patch("scripts.instance_heartbeat._request_json", side_effect=fake_request):
            from scripts.instance_heartbeat import _bootstrap
            host_id, token = _bootstrap(config, store)
        self.assertEqual((host_id, token), ("host-1", "one-time-secret"))
        self.assertEqual(calls[0][0], "http://127.0.0.1:8000/api/heartbeat/agent/auto-register")
        self.assertEqual(store.values["host_token"], "one-time-secret")
        self.assertIn("agent_id", store.values)

    def test_sends_telemetry_with_cached_host_credential(self):
        config = Config("https://bot.example", 60, 10)
        store = FakeStore({"host_id": "host-1", "host_token": "private-token"})
        telemetry = {"cpu_percent": 13.0, "ram_total_mb": 4096, "processes": {"qemu": 1}}
        def fake_request(url, payload=None, token=None, timeout=10):
            self.assertEqual(url, "https://bot.example/api/hosts/host-1/heartbeat")
            self.assertEqual(token, "private-token")
            self.assertEqual(payload, telemetry)
            self.assertEqual(timeout, 10)
            return {"id": "host-1", "status": "ready"}
        with patch("scripts.instance_heartbeat.collect_telemetry", return_value=telemetry), \
             patch("scripts.instance_heartbeat._request_json", side_effect=fake_request):
            result = send_heartbeat(config, store)
        self.assertTrue(result["success"])
        self.assertEqual(result["server"]["status"], "ready")


if __name__ == "__main__":
    unittest.main()
