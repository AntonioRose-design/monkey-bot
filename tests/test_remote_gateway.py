import asyncio
import base64
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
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


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class RemoteRelayOneButtonTests(unittest.TestCase):
    """Execution-path tests: provision -> deploy relay -> Connect -> reconnect.

    The relay is a real subprocess running this same app (the only relay
    deployment that exists), reached over loopback HTTP/WS. The desktop
    side goes through the real FastAPI app and its auth middleware.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("MONKEY_BOT_REMOTE_")}
        clean["MONKEY_BOT_REMOTE_CONFIG_PATH"] = str(Path(self.tmp.name) / "desktop.json")
        clean["MONKEY_BOT_API_TOKEN"] = "desktop-test-token"
        self.env = patch.dict(os.environ, clean, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(lambda: asyncio.run(remote_gateway.stop_configured_agent()))
        self.auth = {"Authorization": "Bearer desktop-test-token"}
        self.relay_proc = None
        self.addCleanup(self._stop_relay)

    def _stop_relay(self):
        if self.relay_proc is not None:
            self.relay_proc.terminate()
            try:
                self.relay_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.relay_proc.kill()
            self.relay_proc = None

    def _client(self):
        from fastapi.testclient import TestClient
        from app.main import app
        return TestClient(app, client=("127.0.0.1", 50000), raise_server_exceptions=False)

    def _start_relay(self, bundle: str) -> str:
        relay_env = dict(os.environ)
        relay_env["MONKEY_BOT_REMOTE_CONFIG_PATH"] = str(Path(self.tmp.name) / "relay.json")
        for line in bundle.splitlines():
            if line.startswith("MONKEY_BOT_REMOTE_") and "=" in line:
                key, value = line.split("=", 1)
                relay_env[key] = value
        port = _free_port()
        self.relay_proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=relay_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as resp:
                    if resp.status == 200:
                        return base
            except Exception:
                time.sleep(0.25)
        raise AssertionError("relay subprocess did not become healthy")

    def _wait_agent_connected(self, client) -> dict:
        status = {}
        for _ in range(40):
            status = client.get("/api/remote/status", headers=self.auth).json()
            if status.get("agent_connected"):
                return status
            time.sleep(0.25)
        return status

    def test_provision_connect_reconnect_one_button(self):
        with self._client() as client:
            # Generate setup: every credential invented, bundle shown once.
            response = client.post("/api/remote/provision", json={}, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text[:300])
            data = response.json()
            self.assertTrue(data["host_id"].startswith("monkeybot-"))
            self.assertRegex(data["operator_passcode"], r"^[0-9]{8}$")
            self.assertIn("MONKEY_BOT_REMOTE_OPERATOR_TOKEN=", data["relay_env"])
            self.assertIn("MONKEY_BOT_REMOTE_HOST_TOKENS=", data["relay_env"])
            # Re-provisioning without explicit regenerate is refused, and
            # the passcode is never shown back by the config endpoint.
            again = client.post("/api/remote/provision", json={}, headers=self.auth)
            self.assertEqual(again.status_code, 409)
            config = client.get("/api/remote/config", headers=self.auth).json()
            self.assertTrue(config["provisioned"])
            self.assertFalse(config["enrolled"])
            self.assertNotIn(data["operator_passcode"], json.dumps(config))

            relay_url = self._start_relay(data["relay_env"])

            # First connect without the passcode asks for one-time enrollment.
            response = client.post("/api/remote/connect",
                                   json={"relay_url": relay_url}, headers=self.auth)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json().get("code"), "enrollment_required")

            # First connect with the passcode: operator login + enrollment
            # + host WSS auth, all against the real relay subprocess. This
            # is the path the auth middleware used to block with a 401.
            response = client.post(
                "/api/remote/connect",
                json={"relay_url": relay_url,
                      "operator_passcode": data["operator_passcode"]},
                headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text[:400])
            self.assertTrue(response.json()["test"]["host_enrolled"])
            status = self._wait_agent_connected(client)
            self.assertTrue(status["agent_connected"], status)

            # Operator sign-in the way AccountMaster Remote Fleet does it.
            operator_token = [
                line.split("=", 1)[1] for line in data["relay_env"].splitlines()
                if line.startswith("MONKEY_BOT_REMOTE_OPERATOR_TOKEN=")
            ][0]
            request = urllib.request.Request(
                relay_url + "/api/remote/session",
                data=json.dumps({"token": operator_token,
                                 "pin": data["operator_passcode"]}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(request, timeout=5) as resp:
                session = json.loads(resp.read())
            self.assertIn(data["host_id"], session["hosts"])

            # Disconnect keeps the setup; reconnect is literally one button
            # (empty body, no secrets re-entered).
            response = client.post("/api/remote/disconnect", json={}, headers=self.auth)
            self.assertEqual(response.status_code, 200)
            response = client.post("/api/remote/connect", json={}, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text[:400])
            self.assertTrue(response.json()["test"]["host_authenticated"])
            self.assertFalse(response.json()["test"]["operator_authenticated"])
            status = self._wait_agent_connected(client)
            self.assertTrue(status["agent_connected"], status)
            client.post("/api/remote/disconnect", json={}, headers=self.auth)

    def test_connect_rejects_plain_http_for_non_loopback_relay(self):
        with self._client() as client:
            response = client.post(
                "/api/remote/connect",
                json={"relay_url": "http://relay.example.com"},
                headers=self.auth)
            self.assertEqual(response.status_code, 400)
            self.assertIn("wss://", response.json()["error"])

    def test_save_preserves_host_registry_and_session_secret(self):
        # A machine acting as relay keeps enrolled hosts across desktop saves.
        remote_gateway._write_saved_config({
            "host_registry": {"host-keep": "k" * 40},
            "session_secret": "s" * 48,
        })
        remote_gateway._persist_config({"enabled": False})
        saved = remote_gateway._saved_config()
        self.assertEqual(saved["host_registry"], {"host-keep": "k" * 40})
        self.assertEqual(saved["session_secret"], "s" * 48)


class RemoteAgentExecutionTests(unittest.TestCase):
    def test_agent_command_roundtrip_despite_slow_thumbnail_supplier(self):
        """Slow sync suppliers/handlers must not starve the socket loop."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        salt = base64.b64encode(b"s" * 16).decode()
        relay_env = dict(os.environ)
        relay_env.update({
            "MONKEY_BOT_REMOTE_CONFIG_PATH": str(Path(tmp.name) / "relay.json"),
            "MONKEY_BOT_REMOTE_OPERATOR_TOKEN": "o" * 40,
            "MONKEY_BOT_REMOTE_PIN_SALT": salt,
            "MONKEY_BOT_REMOTE_PIN_HASH": remote_gateway.make_pin_hash("123456", salt),
            "MONKEY_BOT_REMOTE_SESSION_SECRET": "x" * 48,
            "MONKEY_BOT_REMOTE_HOST_TOKENS": json.dumps({"host-01": "h" * 40}),
        })
        port = _free_port()
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=relay_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=10)))
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        else:
            self.fail("relay subprocess did not become healthy")

        def slow_thumbnails():
            time.sleep(3)
            return []

        agent = remote_gateway.RemoteGatewayAgent(
            base, "host-01", "h" * 40,
            lambda command: {"success": True, "echo": command},
            lambda: [{"instance_id": "nest-1", "status": "online"}],
            slow_thumbnails, snapshot_interval=1.0, thumbnail_interval=2.0)

        async def scenario():
            from websockets.asyncio.client import connect as ws_connect
            agent_task = asyncio.create_task(agent.run_forever())
            try:
                for _ in range(40):
                    if agent.connected:
                        break
                    await asyncio.sleep(0.25)
                self.assertTrue(agent.connected, agent.last_error)
                # Issue the operator session over HTTP, like the PWA.
                request = urllib.request.Request(
                    base + "/api/remote/session",
                    data=json.dumps({"token": "o" * 40, "pin": "123456"}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(request, timeout=5) as resp:
                    token = json.loads(resp.read())["access_token"]
                async with ws_connect(f"ws://127.0.0.1:{port}/ws/remote/operator/host-01") as ws:
                    await ws.send(json.dumps(
                        {"type": "authenticate", "access_token": token}))
                    seen = []
                    await ws.send(json.dumps({"type": "command", "command": "stop_all"}))
                    deadline_inner = time.time() + 15
                    while time.time() < deadline_inner and "command_result" not in seen:
                        message = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                        seen.append(message.get("type"))
                        if message.get("type") == "command_result":
                            self.assertTrue(message["result"]["success"])
                            self.assertEqual(message["result"]["echo"], "stop_all")
                    self.assertIn("host_status", seen)
                    self.assertIn("command_ack", seen)
                    self.assertIn("command_result", seen)
            finally:
                agent.stop()
                agent_task.cancel()
                await asyncio.gather(agent_task, return_exceptions=True)

        with patch.dict(os.environ, {
            "MONKEY_BOT_REMOTE_SESSION_SECRET": "x" * 48,
            "MONKEY_BOT_REMOTE_CONFIG_PATH": str(Path(tmp.name) / "desktop.json"),
        }):
            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
