import base64
import tempfile
import unittest
from pathlib import Path

from app.universe_vpn import (
    VPNError, LinuxNamespaceWireGuard, parse_wireguard_config,
    render_wireguard_config,
)


KEY_A = base64.b64encode(b"a" * 32).decode("ascii")
KEY_B = base64.b64encode(b"b" * 32).decode("ascii")


class WireGuardConfigTests(unittest.TestCase):
    def sample(self):
        return render_wireguard_config(
            private_key=KEY_A,
            addresses=["10.88.0.2/32"],
            dns=["10.88.0.1"],
            peer_public_key=KEY_B,
            endpoint="vpn.example.net:51820",
            allowed_ips=["0.0.0.0/0", "::/0"],
        )

    def test_round_trip_config_keeps_default_routes_and_dns(self):
        profile = parse_wireguard_config(self.sample())
        self.assertEqual(profile.addresses, ("10.88.0.2/32",))
        self.assertEqual(profile.dns, ("10.88.0.1",))
        self.assertEqual(profile.endpoint_host, "vpn.example.net")
        self.assertEqual(profile.endpoint_port, 51820)
        self.assertIn("0.0.0.0/0", profile.allowed_ips)

    def test_ipv6_endpoint_is_rendered_with_brackets(self):
        config = render_wireguard_config(
            private_key=KEY_A, addresses=["fd10::2/128"], dns=["fd10::1"],
            peer_public_key=KEY_B, endpoint="[2001:db8::1]:51820",
            allowed_ips=["::/0"],
        )
        self.assertIn("Endpoint = [2001:db8::1]:51820", config)

    def test_rejects_postup_and_other_imported_shell_hooks(self):
        config = self.sample().replace("[Peer]", "PostUp = curl https://example.invalid/x\n[Peer]")
        with self.assertRaisesRegex(ValueError, "Hooks"):
            parse_wireguard_config(config)

    def test_rejects_missing_tunnel_dns(self):
        config = self.sample().replace("DNS = 10.88.0.1\n", "")
        with self.assertRaisesRegex(ValueError, "tunnel DNS"):
            parse_wireguard_config(config)

    def test_rejects_non_full_tunnel_routes(self):
        config = self.sample().replace("AllowedIPs = 0.0.0.0/0, ::/0", "AllowedIPs = 10.0.0.0/8")
        with self.assertRaisesRegex(ValueError, "default route"):
            parse_wireguard_config(config)

    def test_rejects_invalid_endpoint_port(self):
        with self.assertRaisesRegex(ValueError, "port"):
            render_wireguard_config(
                private_key=KEY_A, addresses=["10.0.0.2/32"], dns=["10.0.0.1"],
                peer_public_key=KEY_B, endpoint="vpn.example.net:70000",
            )

    def test_rejects_unknown_sections_and_directives(self):
        config = self.sample() + "\n[PostUp]\nExec = echo unsafe\n"
        with self.assertRaisesRegex(ValueError, "Unsupported or duplicate"):
            parse_wireguard_config(config)

    def test_profile_storage_is_private_and_roundtrips(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True)
            result = manager.import_config("nest-01", self.sample())
            stored = Path(result["path"])
            self.assertTrue(stored.is_file())
            self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
            self.assertEqual(manager.export_config("nest-01"), self.sample())

    def test_non_linux_runtime_fails_closed_but_keeps_config_support(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Windows", is_root=lambda: True)
            manager.import_config("nest-01", self.sample())
            with self.assertRaisesRegex(VPNError, "Linux only"):
                manager.connect("nest-01")


if __name__ == "__main__":
    unittest.main()
