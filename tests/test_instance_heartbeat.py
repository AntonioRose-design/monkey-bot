import os
import unittest
from unittest.mock import patch

from scripts.instance_heartbeat import Config, send_heartbeat


class HeartbeatAgentTests(unittest.TestCase):
    def test_config_requires_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Set MONKEY_BOT_URL"):
                Config.from_env()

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


if __name__ == "__main__":
    unittest.main()
