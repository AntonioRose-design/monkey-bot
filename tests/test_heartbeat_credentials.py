import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.heartbeat_credentials import CredentialStore


class HeartbeatCredentialStoreTests(unittest.TestCase):
    def test_linux_encrypted_fallback_round_trips_without_plaintext_token_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            fake_keyring = types.SimpleNamespace(
                get_keyring=lambda: types.SimpleNamespace(priority=0)
            )
            with patch.dict("sys.modules", {"keyring": fake_keyring}), \
                 patch("scripts.heartbeat_credentials.platform.system", return_value="Linux"), \
                 patch.dict(os.environ, {"XDG_DATA_HOME": temporary}):
                store = CredentialStore("MonkeyBotTests")
                store.set_secret("host_token", "secret-heartbeat-token")
                store.set_secret("instance:one", "instance-secret")
                self.assertEqual(store.get_secret("host_token"), "secret-heartbeat-token")
                self.assertEqual(store.get_secret("instance:one"), "instance-secret")
                encrypted_path = Path(temporary) / "MonkeyBot" / "heartbeat-credentials.enc"
                blob = encrypted_path.read_bytes()
                self.assertTrue(blob.startswith(b"MBH1"))
                self.assertNotIn(b"secret-heartbeat-token", blob)
                self.assertNotIn(b"instance-secret", blob)
                self.assertFalse((Path(temporary) / "MonkeyBot" / ".env").exists())
                self.assertEqual(store.get_secret("missing"), None)
                store.delete_secret("host_token")
                self.assertIsNone(store.get_secret("host_token"))
                self.assertEqual(store.get_secret("instance:one"), "instance-secret")

    def test_plaintext_file_keyring_is_not_selected_as_an_os_vault(self):
        class PlaintextFileKeyring:
            priority = 1
            def get_password(self, service, account):
                return "should-not-be-used"
            def set_password(self, service, account, password):
                raise AssertionError("plaintext file backend must never be used")
        PlaintextFileKeyring.__module__ = "keyring.backends.file"
        fake_keyring = types.SimpleNamespace(get_keyring=lambda: PlaintextFileKeyring())
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict("sys.modules", {"keyring": fake_keyring}), \
                 patch("scripts.heartbeat_credentials.platform.system", return_value="Linux"), \
                 patch.dict(os.environ, {"XDG_DATA_HOME": temporary}):
                store = CredentialStore("SecureOnly")
                self.assertIsNone(store._keyring)
                store.set_secret("token", "encrypted-value")
                self.assertEqual(store.get_secret("token"), "encrypted-value")
                blob = (Path(temporary) / "MonkeyBot" / "heartbeat-credentials.enc").read_bytes()
                self.assertNotIn(b"encrypted-value", blob)

    def test_linux_encrypted_fallback_isolated_by_service_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            fake_keyring = types.SimpleNamespace(
                get_keyring=lambda: types.SimpleNamespace(priority=0)
            )
            with patch.dict("sys.modules", {"keyring": fake_keyring}), \
                 patch("scripts.heartbeat_credentials.platform.system", return_value="Linux"), \
                 patch.dict(os.environ, {"XDG_DATA_HOME": temporary}):
                first = CredentialStore("AgentA")
                first.set_secret("token", "for-agent-a")
                second = CredentialStore("AgentB")
                with self.assertRaises(Exception):
                    second.get_secret("token")


if __name__ == "__main__":
    unittest.main()
