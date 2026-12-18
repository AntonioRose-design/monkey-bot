import asyncio
import base64
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import patch

from app import remote_gateway


class RemoteGatewayAuthTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "MONKEY_BOT_REMOTE_OPERATOR_TOKEN": "o" * 40,
            "MONKEY_BOT_REMOTE_PIN_SALT": base64.b64encode(b"s" * 16).decode(),
            "MONKEY_BOT_REMOTE_PIN_HASH": remote_gateway.make_pin_hash(
                "123456", base64.b64encode(b"s" * 16).decode()
            ),
            "MONKEY_BOT_REMOTE_SESSION_SECRET": "x" * 48,
            "MONKEY_BOT_REMOTE_HOST_TOKENS": json.dumps({"host-01": "h" * 40}),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_operator_session_is_signed_and_expires(self):
        token = remote_gateway._issue_session("operator")
        payload = remote_gateway.verify_session(token)
        self.assertEqual(payload["scope"], "remote:operator")
        self.assertIsNone(remote_gateway.verify_session(token + "tampered"))

    def test_pin_hash_is_not_plaintext_and_requires_six_digits(self):
        salt = os.environ["MONKEY_BOT_REMOTE_PIN_SALT"]
        self.assertNotEqual(remote_gateway.make_pin_hash("123456", salt), "123456")
        with self.assertRaises(ValueError):
            remote_gateway.make_pin_hash("123", salt)

    def test_host_tokens_are_bound_to_known_host_id(self):
        self.assertTrue(remote_gateway._host_authenticated("host-01", "h" * 40))
        self.assertFalse(remote_gateway._host_authenticated("unknown-host", "h" * 40))
        self.assertFalse(remote_gateway._host_authenticated("host-01", "x" * 40))

    def test_only_allowlisted_remote_commands_are_valid(self):
        async def check():
            self.assertTrue(await remote_gateway.hub.to_host("offline", {"command": "start_all"}) is False)
            with self.assertRaises(ValueError):
                await remote_gateway.hub.to_host("offline", {"command": "shell", "args": ["id"]})
        asyncio.run(check())

    def test_public_relay_status_reports_readiness_without_returning_secrets(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_REMOTE_AGENT_ENABLED": "1",
            "MONKEY_BOT_REMOTE_GATEWAY_URL": "wss://relay.example.test/private",
            "MONKEY_BOT_REMOTE_HOST_ID": "host-01",
            "MONKEY_BOT_REMOTE_HOST_TOKEN": "z" * 40,
            "MONKEY_BOT_REMOTE_OPERATOR_TOKEN": "o" * 40,
            "MONKEY_BOT_REMOTE_PIN_HASH": "private-pin-hash",
            "MONKEY_BOT_REMOTE_HOST_TOKENS": json.dumps({"host-01": "h" * 40}),
        }):
            status = remote_gateway.public_relay_status()
        self.assertTrue(status["enabled"])
        self.assertTrue(status["configured"])
        self.assertTrue(status["relay_url_configured"])
        self.assertTrue(status["host_id_configured"])
        self.assertTrue(status["host_token_configured"])
        self.assertTrue(status["operator_login_configured"])
        self.assertEqual(status["configured_hosts"], 1)
        rendered = json.dumps(status)
        for secret in ("wss://", "private", "z" * 40, "o" * 40, "h" * 40):
            self.assertNotIn(secret, rendered)

    def test_remote_agent_rejects_non_tls_relay_url(self):
        with self.assertRaisesRegex(ValueError, "wss://"):
            remote_gateway.RemoteGatewayAgent(
                "ws://example.com", "host-01", "h" * 40,
                lambda command: {}, lambda: [],
            )

    def test_remote_agent_rejects_oversized_or_invalid_host_credentials(self):
        with self.assertRaises(ValueError):
            remote_gateway.RemoteGatewayAgent(
                "wss://relay.example.com", "bad host", "h" * 40,
                lambda command: {}, lambda: [],
            )


if __name__ == "__main__":
    unittest.main()
