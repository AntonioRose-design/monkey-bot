import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.beta_auth import (
    SESSION_TTL_SECONDS,
    issue_session_token,
    verify_session_token,
    _oauth_state_cookie,
    _verify_oauth_state_cookie,
)
from app.main import app


class BetaAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = {
            key: os.environ.get(key)
            for key in (
                "MONKEY_BOT_DB",
                "MONKEY_BOT_API_TOKEN",
                "MONKEY_BOT_AUTOMATION_SCHEDULER",
                "MONKEY_BOT_SESSION_SECRET",
                "MONKEY_BOT_BETA_ACCESS_KEY",
                "DISCORD_CLIENT_ID",
                "DISCORD_CLIENT_SECRET",
                "DISCORD_REDIRECT_URI",
                "MONKEY_BOT_AUTH_ALLOWED_REDIRECTS",
            )
        }
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "beta-auth.sqlite3")
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        os.environ["MONKEY_BOT_SESSION_SECRET"] = "test-session-signing-secret-at-least-32-bytes"
        os.environ["MONKEY_BOT_BETA_ACCESS_KEY"] = "test-beta-key"
        for key in ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "DISCORD_REDIRECT_URI"):
            os.environ.pop(key, None)
        os.environ["MONKEY_BOT_AUTH_ALLOWED_REDIRECTS"] = "https://accountmaster.pages.dev"
        self.context = TestClient(app)
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def test_beta_key_issues_a_48_hour_all_features_session(self):
        response = self.client.post("/api/auth/beta", json={"access_key": "test-beta-key"})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["expires_in"], SESSION_TTL_SECONDS)
        self.assertEqual(result["features_unlocked"], "all")
        claims = verify_session_token(result["session_token"])
        self.assertEqual(claims["provider"], "beta")
        self.assertEqual(claims["exp"], result["expires_at"])

    def test_wrong_beta_key_is_rejected(self):
        response = self.client.post("/api/auth/beta", json={"access_key": "wrong"})
        self.assertEqual(response.status_code, 401)

    def test_signed_session_unlocks_protected_api_without_local_api_token(self):
        token, _expires = issue_session_token("discord-user-42", "discord", "Test User")
        response = self.client.get("/api/accounts", headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200, response.text)

    def test_session_verification_endpoint_reports_expiry(self):
        token, expires = issue_session_token("beta-access", "beta")
        response = self.client.get("/api/auth/verify", headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["expires_at"], expires)
        self.assertEqual(response.json()["features_unlocked"], "all")

    def test_expired_session_is_rejected(self):
        with patch("app.beta_auth.time.time", return_value=1000):
            token, _ = issue_session_token("beta-access", "beta")
        with patch("app.beta_auth.time.time", return_value=1000 + SESSION_TTL_SECONDS + 1):
            self.assertIsNone(verify_session_token(token))

    def test_oauth_return_state_is_signed_and_rejects_tampering(self):
        cookie = _oauth_state_cookie("random-state", "https://accountmaster.pages.dev/")
        self.assertEqual(
            _verify_oauth_state_cookie(cookie, "random-state"),
            "https://accountmaster.pages.dev/",
        )
        self.assertIsNone(_verify_oauth_state_cookie(cookie + "x", "random-state"))
        self.assertIsNone(_verify_oauth_state_cookie(cookie, "different-state"))

    def test_discord_return_to_requires_configured_origin_allowlist(self):
        os.environ["DISCORD_CLIENT_ID"] = "client-id"
        os.environ["DISCORD_CLIENT_SECRET"] = "client-secret"
        os.environ["DISCORD_REDIRECT_URI"] = "https://monkeybot.example/api/auth/discord/callback"
        blocked = self.client.get(
            "/api/auth/discord/start?return_to=https%3A%2F%2Fevil.example%2F",
            follow_redirects=False,
        )
        self.assertEqual(blocked.status_code, 403)
        allowed = self.client.get(
            "/api/auth/discord/start?return_to=https%3A%2F%2Faccountmaster.pages.dev%2F",
            follow_redirects=False,
        )
        self.assertEqual(allowed.status_code, 302)
        self.assertIn("discord.com/oauth2/authorize", allowed.headers["location"])
        self.assertIn("monkeybot_oauth_state=", allowed.headers["set-cookie"])

    def test_discord_option_only_appears_when_all_oauth_credentials_exist(self):
        response = self.client.get("/api/auth/options")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["discord_enabled"])
        os.environ["DISCORD_CLIENT_ID"] = "client-id"
        os.environ["DISCORD_CLIENT_SECRET"] = "client-secret"
        os.environ["DISCORD_REDIRECT_URI"] = "https://example.test/api/auth/discord/callback"
        response = self.client.get("/api/auth/options")
        self.assertTrue(response.json()["discord_enabled"])


if __name__ == "__main__":
    unittest.main()
