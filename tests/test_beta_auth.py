import hashlib
import json
import os
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.beta_auth import (
    SESSION_TTL_SECONDS,
    issue_session_token,
    verify_session_token,
    _oauth_state_cookie,
    _verify_oauth_state_cookie,
    _discord_config,
    _validate_return_target,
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
                "MONKEY_BOT_AUTH_SUCCESS_REDIRECT",
                "MONKEY_BOT_DESKTOP",
                "MONKEY_BOT_PORT",
                "MONKEY_BOT_GUEST_ALLOWED_ORIGINS",
            )
        }
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "beta-auth.sqlite3")
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        os.environ.pop("MONKEY_BOT_PORT", None)
        os.environ["MONKEY_BOT_SESSION_SECRET"] = "test-session-signing-secret-at-least-32-bytes"
        os.environ["MONKEY_BOT_BETA_ACCESS_KEY"] = "test-beta-key"
        for key in ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "DISCORD_REDIRECT_URI"):
            os.environ.pop(key, None)
        os.environ["MONKEY_BOT_AUTH_ALLOWED_REDIRECTS"] = "https://ant-legion-multiverse.pages.dev"
        self.context = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        self.client = self.context.__enter__()
        # App startup may import real OAuth credentials from a developer .env.
        # Keep this suite deterministic: individual OAuth tests opt in explicitly.
        for key in ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "DISCORD_REDIRECT_URI"):
            os.environ.pop(key, None)

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def test_trusted_accountmaster_origin_can_bootstrap_a_local_guest_session(self):
        origin = {"Origin": "https://ant-legion-multiverse.pages.dev"}
        options = self.client.get("/api/auth/options", headers=origin)
        self.assertEqual(options.status_code, 200, options.text)
        self.assertTrue(options.json()["guest_mode_enabled"])

        guest = self.client.post("/api/auth/guest", json={}, headers=origin)
        self.assertEqual(guest.status_code, 200, guest.text)
        claims = verify_session_token(guest.json()["session_token"])
        self.assertEqual(claims["provider"], "guest")
        self.assertEqual(claims["sub"], "local-desktop-guest")

    def test_untrusted_remote_origin_cannot_bootstrap_local_guest_session(self):
        origin = {"Origin": "https://evil.example"}
        options = self.client.get("/api/auth/options", headers=origin)
        self.assertEqual(options.status_code, 200, options.text)
        self.assertFalse(options.json()["guest_mode_enabled"])
        guest = self.client.post("/api/auth/guest", json={}, headers=origin)
        self.assertEqual(guest.status_code, 403, guest.text)

    def test_operator_can_add_a_trusted_guest_origin_explicitly(self):
        os.environ["MONKEY_BOT_GUEST_ALLOWED_ORIGINS"] = "https://preview.ant-legion-multiverse.pages.dev"
        response = self.client.get(
            "/api/auth/options",
            headers={"Origin": "https://preview.ant-legion-multiverse.pages.dev"},
        )
        self.assertTrue(response.json()["guest_mode_enabled"])

    def test_legacy_portal_candidate_migrates_to_multiverse(self):
        legacy = "https://accountmaster" + ".pages.dev"
        os.environ["MONKEY_BOT_AUTH_ALLOWED_REDIRECTS"] = legacy
        target = _validate_return_target(self._request(), legacy + "/welcome")
        self.assertEqual(target, "https://ant-legion-multiverse.pages.dev/welcome")

    def test_legacy_success_redirect_fallback_migrates_to_multiverse(self):
        legacy = "https://accountmaster" + ".pages.dev"
        os.environ["MONKEY_BOT_AUTH_SUCCESS_REDIRECT"] = legacy + "/home"
        target = _validate_return_target(self._request(), "")
        self.assertEqual(target, "https://ant-legion-multiverse.pages.dev/home")

    def _request(self):
        from starlette.requests import Request as StarletteRequest
        return StarletteRequest({"type": "http", "method": "GET", "path": "/",
                                 "headers": [], "scheme": "http",
                                 "server": ("127.0.0.1", 8000)})

    def test_beta_key_issues_a_48_hour_all_features_session(self):
        response = self.client.post("/api/auth/beta-key", json={"access_key": "test-beta-key"})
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
        cookie = _oauth_state_cookie("random-state", "https://ant-legion-multiverse.pages.dev/")
        self.assertEqual(
            _verify_oauth_state_cookie(cookie, "random-state"),
            "https://ant-legion-multiverse.pages.dev/",
        )
        self.assertIsNone(_verify_oauth_state_cookie(cookie + "x", "random-state"))
        self.assertIsNone(_verify_oauth_state_cookie(cookie, "different-state"))

    def test_discord_return_to_requires_configured_origin_allowlist(self):
        os.environ["DISCORD_CLIENT_ID"] = "client-id"
        os.environ["DISCORD_CLIENT_SECRET"] = "client-secret"
        os.environ["DISCORD_REDIRECT_URI"] = "https://monkeybot.example/api/auth/discord/callback"
        blocked = self.client.get(
            "/api/auth/discord/login?return_to=https%3A%2F%2Fevil.example%2F",
            follow_redirects=False,
        )
        self.assertEqual(blocked.status_code, 302)
        self.assertEqual(urlparse(blocked.headers["location"]).path, "/")
        self.assertIn("auth_error=", blocked.headers["location"])
        allowed = self.client.get(
            "/api/auth/discord/login?return_to=https%3A%2F%2Fant-legion-multiverse.pages.dev%2F",
            follow_redirects=False,
        )
        self.assertEqual(allowed.status_code, 302)
        self.assertIn("discord.com/oauth2/authorize", allowed.headers["location"])
        self.assertIn("monkeybot_oauth_state=", allowed.headers["set-cookie"])

    def test_discord_redirect_validator_accepts_127_0_0_and_localhost_loopback(self):
        os.environ["DISCORD_CLIENT_ID"] = "client-id"
        os.environ["DISCORD_CLIENT_SECRET"] = "client-secret"
        for host in ("localhost", "127.0.0", "127.0.0.1", "[::1]"):
            with self.subTest(host=host):
                callback = f"http://{host}:8000/api/auth/discord/callback"
                os.environ["DISCORD_REDIRECT_URI"] = callback
                self.assertEqual(_discord_config()[2], callback)

        for host in ("192.168.1.20", "example.test"):
            with self.subTest(blocked_host=host):
                os.environ["DISCORD_REDIRECT_URI"] = (
                    f"http://{host}:8000/api/auth/discord/callback"
                )
                with self.assertRaises(HTTPException):
                    _discord_config()

    def test_discord_option_only_appears_when_all_oauth_credentials_exist(self):
        response = self.client.get("/api/auth/options")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["discord_enabled"])
        credentials = {
            "DISCORD_CLIENT_ID": "client-id",
            "DISCORD_CLIENT_SECRET": "client-secret",
            "DISCORD_REDIRECT_URI": "https://example.test/api/auth/discord/callback",
        }
        for missing in credentials:
            with self.subTest(missing=missing):
                os.environ.update(credentials)
                os.environ.pop(missing)
                response = self.client.get("/api/auth/options")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertFalse(response.json()["discord_enabled"])
        os.environ.update(credentials)
        response = self.client.get("/api/auth/options")
        self.assertTrue(response.json()["discord_enabled"])


    def test_runtime_dotenv_loads_discord_credentials_without_overriding_process_values(self):
        from app import main as main_module

        with tempfile.TemporaryDirectory() as folder:
            env_file = Path(folder) / ".env"
            env_file.write_text(
                'DISCORD_CLIENT_ID=file-client-id\n'
                'DISCORD_CLIENT_SECRET="file-client-secret"\n'
                'DISCORD_REDIRECT_URI=http://127.0.0.1:8007/api/auth/discord/callback\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DISCORD_CLIENT_ID": "process-client-id"}, clear=False):
                os.environ.pop("DISCORD_CLIENT_SECRET", None)
                os.environ.pop("DISCORD_REDIRECT_URI", None)
                with patch.object(main_module, "_RUNTIME_ENV_FILE", env_file):
                    main_module._load_runtime_dotenv()
                self.assertEqual(os.environ["DISCORD_CLIENT_ID"], "process-client-id")
                self.assertEqual(os.environ["DISCORD_CLIENT_SECRET"], "file-client-secret")
                self.assertEqual(
                    os.environ["DISCORD_REDIRECT_URI"],
                    "http://127.0.0.1:8007/api/auth/discord/callback",
                )

    def test_default_discord_callback_is_stable_and_does_not_follow_runtime_port(self):
        from app import main as main_module

        with patch.dict(os.environ, {"MONKEY_BOT_PORT": "8010"}, clear=False):
            os.environ.pop("DISCORD_REDIRECT_URI", None)
            self.assertEqual(
                main_module._configure_discord_redirect_uri(),
                "http://localhost:8000/api/auth/discord/callback",
            )

    def test_configured_discord_callback_uri_is_returned_exactly(self):
        from app import main as main_module

        configured = "https://bot.example.test/api/auth/discord/callback?tenant=monkey"
        with patch.dict(os.environ, {"DISCORD_REDIRECT_URI": configured}, clear=False):
            self.assertEqual(main_module._configure_discord_redirect_uri(), configured)

    def test_discord_login_configuration_failure_redirects_back_to_login(self):
        os.environ.pop("DISCORD_CLIENT_ID", None)
        os.environ.pop("DISCORD_CLIENT_SECRET", None)
        response = self.client.get("/api/auth/discord/login", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlparse(response.headers["location"]).path, "/")
        self.assertIn("auth_error=", response.headers["location"])

    def test_discord_callback_state_failure_redirects_back_to_login(self):
        response = self.client.get(
            "/api/auth/discord/callback?code=invalid-code&state=invalid-state",
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlparse(response.headers["location"]).path, "/")
        self.assertIn("auth_error=", response.headers["location"])

    def test_discord_callback_sets_signed_48_hour_http_only_cookie_and_redirects_dashboard(self):
        os.environ["DISCORD_CLIENT_ID"] = "client-id"
        os.environ["DISCORD_CLIENT_SECRET"] = "client-secret"
        from app import main as main_module
        main_module._configure_discord_redirect_uri()

        configured_redirect_uri = os.environ["DISCORD_REDIRECT_URI"]
        started = self.client.get("/api/auth/discord/login", follow_redirects=False)
        self.assertEqual(started.status_code, 302)
        authorization_query = parse_qs(urlparse(started.headers["location"]).query)
        self.assertEqual(authorization_query["redirect_uri"], [configured_redirect_uri])
        state = authorization_query["state"][0]

        with patch("app.beta_auth._discord_json", side_effect=[
            {"access_token": "discord-access-token"},
            {"id": "123456789", "username": "MonkeyTester", "global_name": "Monkey Tester"},
        ]) as discord_json:
            completed = self.client.get(
                "/api/auth/discord/callback?code=valid-code&state=" + state,
                follow_redirects=False,
            )

        self.assertEqual(completed.status_code, 302)
        self.assertEqual(urlparse(completed.headers["location"]).path, "/")
        session_cookie_headers = [
            value for value in completed.headers.get_list("set-cookie")
            if value.startswith("monkeybot_session=")
        ]
        self.assertTrue(session_cookie_headers)
        self.assertIn("httponly", session_cookie_headers[0].lower())
        self.assertIn("max-age=172800", session_cookie_headers[0].lower())
        token = parse_qs(urlparse(completed.headers["location"]).fragment)["monkey-bot-session"][0]
        claims = verify_session_token(token)
        self.assertEqual(claims["sub"], "123456789")
        self.assertEqual(claims["provider"], "discord")
        self.assertEqual(claims["exp"] - claims["iat"], SESSION_TTL_SECONDS)
        self.assertEqual(discord_json.call_count, 2)
        self.assertEqual(discord_json.call_args_list[0].args[1]["redirect_uri"], configured_redirect_uri)

        verified = self.client.get("/api/auth/verify")
        self.assertEqual(verified.status_code, 200, verified.text)
        self.assertTrue(verified.json()["valid"])

    def test_desktop_discord_oauth_uses_one_localhost_origin_for_cookie_and_return(self):
        from app.beta_auth import SESSION_COOKIE

        with patch.dict(os.environ, {
            "MONKEY_BOT_DESKTOP": "1",
            "DISCORD_CLIENT_ID": "client-id",
            "DISCORD_CLIENT_SECRET": "client-secret",
            "DISCORD_REDIRECT_URI": "http://localhost:8000/api/auth/discord/callback",
        }, clear=False):
            with TestClient(
                app,
                base_url="http://localhost:8000",
                client=("127.0.0.1", 50001),
            ) as desktop_client:
                started = desktop_client.get("/api/auth/discord/start", follow_redirects=False)
                self.assertEqual(started.status_code, 302, started.text)
                authorization = parse_qs(urlparse(started.headers["location"]).query)
                self.assertEqual(
                    authorization["redirect_uri"],
                    ["http://localhost:8000/api/auth/discord/callback"],
                )
                self.assertIn("monkeybot_oauth_state=", started.headers["set-cookie"])
                state = authorization["state"][0]

                with patch("app.beta_auth._discord_json", side_effect=[
                    {"access_token": "discord-access-token"},
                    {"id": "123456789", "username": "MonkeyTester", "global_name": "Monkey Tester"},
                ]):
                    completed = desktop_client.get(
                        "/api/auth/discord/callback?code=valid-code&state=" + state,
                        follow_redirects=False,
                    )

                self.assertEqual(completed.status_code, 302, completed.text)
                destination = urlparse(completed.headers["location"])
                self.assertEqual(destination.scheme, "http")
                self.assertEqual(destination.netloc, "localhost:8000")
                self.assertEqual(destination.path, "/")
                session_headers = [
                    value for value in completed.headers.get_list("set-cookie")
                    if value.startswith(SESSION_COOKIE + "=")
                ]
                self.assertEqual(len(session_headers), 1)
                session_header = session_headers[0].lower()
                self.assertIn("httponly", session_header)
                self.assertIn("max-age=172800", session_header)
                self.assertIn("path=/", session_header)
                self.assertNotIn("domain=", session_header)
                token = parse_qs(destination.fragment)["monkey-bot-session"][0]
                claims = verify_session_token(token)
                self.assertEqual(claims["sub"], "123456789")
                self.assertEqual(claims["provider"], "discord")

    def test_desktop_discord_login_canonicalizes_127_origin_and_returns_session_to_it(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_DESKTOP": "1",
            "DISCORD_CLIENT_ID": "client-id",
            "DISCORD_CLIENT_SECRET": "client-secret",
            "DISCORD_REDIRECT_URI": "http://localhost:8000/api/auth/discord/callback",
        }, clear=False):
            with TestClient(
                app,
                base_url="http://127.0.0.1:8000",
                client=("127.0.0.1", 50002),
            ) as ipv4_client:
                started = ipv4_client.get("/api/auth/discord/login", follow_redirects=False)
                self.assertEqual(started.status_code, 302)
                canonical = urlparse(started.headers["location"])
                self.assertEqual(canonical.netloc, "localhost:8000")
                self.assertEqual(canonical.path, "/api/auth/discord/login")
                self.assertEqual(
                    parse_qs(canonical.query)["return_to"],
                    ["http://127.0.0.1:8000/"],
                )

            with TestClient(
                app,
                base_url="http://localhost:8000",
                client=("127.0.0.1", 50003),
            ) as canonical_client:
                started = canonical_client.get(
                    "/api/auth/discord/login?return_to=http%3A%2F%2F127.0.0.1%3A8000%2F",
                    follow_redirects=False,
                )
                self.assertEqual(started.status_code, 302)
                authorization = parse_qs(urlparse(started.headers["location"]).query)
                self.assertEqual(
                    authorization["redirect_uri"],
                    ["http://localhost:8000/api/auth/discord/callback"],
                )
                state = authorization["state"][0]
                self.assertIn("monkeybot_oauth_state=", started.headers["set-cookie"])
                with patch("app.beta_auth._discord_json", side_effect=[
                    {"access_token": "discord-access-token"},
                    {"id": "123456789", "username": "MonkeyTester", "global_name": "Monkey Tester"},
                ]):
                    completed = canonical_client.get(
                        "/api/auth/discord/callback?code=valid-code&state=" + state,
                        follow_redirects=False,
                    )
                destination = urlparse(completed.headers["location"])
                self.assertEqual(destination.netloc, "127.0.0.1:8000")
                self.assertEqual(destination.path, "/")
                token = parse_qs(destination.fragment)["monkey-bot-session"][0]
                self.assertEqual(verify_session_token(token)["provider"], "discord")

    def test_desktop_discord_callback_accepts_loopback_alias_and_returns_to_initiating_host(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_DESKTOP": "1",
            "DISCORD_CLIENT_ID": "client-id",
            "DISCORD_CLIENT_SECRET": "client-secret",
            "DISCORD_REDIRECT_URI": "http://localhost:8000/api/auth/discord/callback",
        }, clear=False):
            with TestClient(
                app,
                base_url="http://localhost:8000",
                client=("127.0.0.1", 50101),
            ) as login_client:
                started = login_client.get(
                    "/api/auth/discord/login?return_to=http%3A%2F%2F127.0.0.1%3A8000%2F",
                    follow_redirects=False,
                )
                self.assertEqual(started.status_code, 302)
                authorization = parse_qs(urlparse(started.headers["location"]).query)
                state = authorization["state"][0]
                state_cookie = started.cookies.get("monkeybot_oauth_state")
                self.assertTrue(state_cookie)
                alias_client = TestClient(
                    app,
                    base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 50102),
                )
                alias_client.cookies.set("monkeybot_oauth_state", state_cookie, path="/api/auth/discord")
                with patch("app.beta_auth._discord_json", side_effect=[
                    {"access_token": "discord-access-token"},
                    {"id": "123456789", "username": "MonkeyTester", "global_name": "Monkey Tester"},
                ]):
                    completed = alias_client.get(
                        "/api/auth/discord/callback?code=valid-code&state=" + state,
                        follow_redirects=False,
                    )
                self.assertEqual(completed.status_code, 302, completed.text)
                destination = urlparse(completed.headers["location"])
                self.assertEqual(destination.netloc, "127.0.0.1:8000")
                self.assertEqual(destination.path, "/")
                token = parse_qs(destination.fragment)["monkey-bot-session"][0]
                self.assertEqual(verify_session_token(token)["provider"], "discord")

    def test_packaged_login_hero_is_served_from_the_static_asset_alias(self):
        response = self.client.get("/static/login-hero.png?v=100")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("image/png", response.headers.get("content-type", ""))
        self.assertEqual(response.content[:8], b"\x89PNG\r\n\x1a\n")

    def test_guest_mode_works_on_loopback_for_uvicorn_without_desktop_flag(self):
        os.environ.pop("MONKEY_BOT_DESKTOP", None)
        response = self.client.post("/api/auth/guest", json={})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["expires_in"], SESSION_TTL_SECONDS)
        self.assertEqual(result["features_unlocked"], "all")
        self.assertEqual(result["provider"], "guest")
        claims = verify_session_token(result["session_token"])
        self.assertEqual(claims["provider"], "guest")
        self.assertEqual(claims["sub"], "local-desktop-guest")

    def test_guest_mode_is_available_on_both_supported_desktop_loopback_hosts(self):
        with patch.dict(os.environ, {"MONKEY_BOT_DESKTOP": "1"}, clear=False):
            for host in ("localhost", "127.0.0.1"):
                with self.subTest(host=host):
                    client = TestClient(
                        app,
                        base_url=f"http://{host}:8000",
                        client=("127.0.0.1", 50100),
                    )
                    options = client.get("/api/auth/options")
                    self.assertEqual(options.status_code, 200, options.text)
                    self.assertTrue(options.json()["guest_mode_enabled"])
                    guest = client.post(
                        "/api/auth/guest",
                        json={},
                        headers={"Origin": f"http://{host}:8000"},
                    )
                    self.assertEqual(guest.status_code, 200, guest.text)
                    self.assertEqual(guest.json()["provider"], "guest")
                    self.assertEqual(
                        verify_session_token(guest.json()["session_token"])["provider"],
                        "guest",
                    )

    def test_guest_mode_rejects_non_loopback_clients_without_desktop_flag(self):
        os.environ.pop("MONKEY_BOT_DESKTOP", None)
        remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.25", 50000))
        response = remote.post("/api/auth/guest", json={})
        self.assertEqual(response.status_code, 403)

    def test_startup_bootstraps_persistent_secret_and_generated_beta_key_without_env(self):
        from app import main as main_module

        os.environ.pop("MONKEY_BOT_SESSION_SECRET", None)
        os.environ.pop("MONKEY_BOT_BETA_ACCESS_KEY", None)
        self.auth_path = Path(self.temp.name) / "data" / "desktop_auth.json"
        with patch.object(main_module, "_DESKTOP_AUTH_FILE", self.auth_path):
            first = main_module._bootstrap_desktop_auth()
            self.assertGreaterEqual(len(first["MONKEY_BOT_SESSION_SECRET"]), 32)
            self.assertGreaterEqual(len(first["MONKEY_BOT_BETA_ACCESS_KEY"]), 40)
            persisted = json.loads(self.auth_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["MONKEY_BOT_SESSION_SECRET"], first["MONKEY_BOT_SESSION_SECRET"])
            self.assertEqual(persisted["MONKEY_BOT_BETA_ACCESS_KEY"], first["MONKEY_BOT_BETA_ACCESS_KEY"])

            os.environ.pop("MONKEY_BOT_SESSION_SECRET", None)
            os.environ.pop("MONKEY_BOT_BETA_ACCESS_KEY", None)
            second = main_module._bootstrap_desktop_auth()
            self.assertEqual(second, first)

        response = self.client.get("/api/auth/options")
        self.assertTrue(response.json()["beta_key_enabled"])
        self.assertTrue(response.json()["guest_mode_enabled"])
        beta = self.client.post("/api/auth/beta-key", json={"access_key": first["MONKEY_BOT_BETA_ACCESS_KEY"]})
        self.assertEqual(beta.status_code, 200, beta.text)
        guest = self.client.post("/api/auth/guest", json={})
        self.assertEqual(guest.status_code, 200, guest.text)

    def test_bootstrap_rotates_compromised_stored_beta_key(self):
        from app import beta_auth as beta_auth_module
        from app import main as main_module

        compromised = "compromised-test-beta-key"
        digest = hashlib.sha256(compromised.encode("utf-8")).hexdigest()
        self.auth_path = Path(self.temp.name) / "data" / "desktop_auth.json"
        self.auth_path.parent.mkdir(parents=True, exist_ok=True)
        self.auth_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "MONKEY_BOT_SESSION_SECRET": "stored-session-secret-at-least-32-bytes",
                    "MONKEY_BOT_BETA_ACCESS_KEY": compromised,
                }
            ),
            encoding="utf-8",
        )
        os.environ.pop("MONKEY_BOT_SESSION_SECRET", None)
        os.environ.pop("MONKEY_BOT_BETA_ACCESS_KEY", None)
        with patch.object(beta_auth_module, "_COMPROMISED_BETA_ACCESS_KEY_SHA256", digest), patch.object(
            main_module, "_DESKTOP_AUTH_FILE", self.auth_path
        ):
            first = main_module._bootstrap_desktop_auth()
            self.assertNotEqual(first["MONKEY_BOT_BETA_ACCESS_KEY"], compromised)
            self.assertGreaterEqual(len(first["MONKEY_BOT_BETA_ACCESS_KEY"]), 40)
            persisted = json.loads(self.auth_path.read_text(encoding="utf-8"))
            self.assertEqual(
                persisted["MONKEY_BOT_BETA_ACCESS_KEY"], first["MONKEY_BOT_BETA_ACCESS_KEY"]
            )
            os.environ.pop("MONKEY_BOT_SESSION_SECRET", None)
            os.environ.pop("MONKEY_BOT_BETA_ACCESS_KEY", None)
            second = main_module._bootstrap_desktop_auth()
            self.assertEqual(second, first)

    def test_compromised_beta_key_never_authenticates(self):
        from app import beta_auth as beta_auth_module

        compromised = "compromised-test-beta-key"
        digest = hashlib.sha256(compromised.encode("utf-8")).hexdigest()
        os.environ["MONKEY_BOT_BETA_ACCESS_KEY"] = compromised
        with patch.object(beta_auth_module, "_COMPROMISED_BETA_ACCESS_KEY_SHA256", digest):
            options = self.client.get("/api/auth/options")
            self.assertFalse(options.json()["beta_key_enabled"])
            beta = self.client.post("/api/auth/beta-key", json={"access_key": compromised})
            self.assertEqual(beta.status_code, 503, beta.text)

    def test_session_secret_does_not_fall_back_to_other_credentials(self):
        os.environ.pop("MONKEY_BOT_SESSION_SECRET", None)
        os.environ["MONKEY_BOT_BETA_ACCESS_KEY"] = "some-beta-key"
        os.environ["DISCORD_CLIENT_SECRET"] = "some-discord-secret"
        with self.assertRaises(HTTPException) as raised:
            issue_session_token("beta-access", "beta")
        self.assertEqual(raised.exception.status_code, 503)

    def test_desktop_build_metadata_is_public_for_login_screen(self):
        response = self.client.get("/api/desktop/build")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("commit_hash", response.json())
        self.assertIn("update_status", response.json())

if __name__ == "__main__":
    unittest.main()
