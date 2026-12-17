import os
import base64
import json
import tempfile
import unittest
from unittest.mock import patch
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
            if os.name == "nt":
                secured = __import__("subprocess").run(
                    ["icacls", str(stored)], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=10, check=False,
                )
                self.assertEqual(secured.returncode, 0, secured.stderr or secured.stdout)
                acl_output = secured.stdout + secured.stderr
                self.assertTrue(
                    "S-1-5-18" in acl_output or "NT AUTHORITY\\SYSTEM" in acl_output,
                    acl_output,
                )
                self.assertNotRegex(
                    acl_output,
                    r"(?i)(Everyone|BUILTIN\\Users|Authenticated Users)",
                )
            else:
                self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
            self.assertEqual(manager.export_config("nest-01"), self.sample())

    def test_binding_requires_fresh_wireguard_handshake(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True,
                                              runner=lambda *_a, **_k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())
            path = Path(folder) / "nest-01.json"
            path.write_text(json.dumps({
                "schema": 1, "nest_id": "nest-01", "namespace": "mb-abcdef1",
                "ns_ip": "169.254.1.2", "host_ip": "169.254.1.1",
                "ns_veth": "mbnabcdef1", "kill_switch": True,
            }), encoding="utf-8")
            manager.status = lambda _nest: {"connected": True, "handshake_fresh": False}
            with patch("app.monkey_emulator_manager.run_cli") as cli:
                with self.assertRaisesRegex(VPNError, "handshake is not fresh"):
                    manager.bind_instance("nest-01", "guest-01")
                cli.assert_not_called()

    def test_binding_creates_only_private_adb_and_qmp_firewall_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            calls = []
            def runner(args, **kwargs):
                calls.append(args)
                # The production helper checks with iptables -C and inserts
                # only absent rules with -I. Model both outcomes explicitly.
                return type("R", (), {
                    "returncode": 1 if "-C" in args else 0,
                    "stdout": "", "stderr": "",
                })()
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True,
                                              runner=runner)
            path = Path(folder) / "nest-01.json"
            path.write_text(json.dumps({
                "schema": 1, "nest_id": "nest-01", "namespace": "mb-abcdef1",
                "ns_ip": "169.254.1.2", "host_ip": "169.254.1.1",
                "ns_veth": "mbnabcdef1", "kill_switch": True,
            }), encoding="utf-8")
            manager.status = lambda _nest: {"connected": True, "handshake_fresh": True}
            with patch("app.monkey_emulator_manager.run_cli", return_value={
                "adb_port": 5555, "qmp_port": 24567, "adb_endpoint": "169.254.1.2:5555",
                "qmp_host": "169.254.1.2",
            }) as cli:
                result = manager.bind_instance("nest-01", "guest-01")
            self.assertTrue(result["bound"])
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["bound_instance_id"], "guest-01")
            self.assertEqual(result["network_ip"], "169.254.1.2")
            self.assertTrue(any("5555" in arg for cmd in calls for arg in cmd))
            self.assertTrue(any("24567" in arg for cmd in calls for arg in cmd))
            allowed = [cmd for cmd in calls if "-I" in cmd and "INPUT" in cmd]
            self.assertEqual(len(allowed), 2)
            self.assertTrue(all("169.254.1.1" in cmd for cmd in allowed))
            self.assertTrue(all("mbnabcdef1" in cmd for cmd in allowed))
            self.assertEqual(
                {cmd[cmd.index("--dport") + 1] for cmd in allowed},
                {"5555", "24567"},
            )
            self.assertTrue(all(cmd[cmd.index("-s") + 1] == "169.254.1.1" for cmd in allowed))
            cli.assert_called_once()

    def test_binding_rolls_back_guest_and_firewall_when_state_write_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nest-01.json"
            path.write_text(json.dumps({
                "schema": 1, "nest_id": "nest-01", "namespace": "mb-abcdef1",
                "ns_ip": "169.254.1.2", "host_ip": "169.254.1.1",
                "ns_veth": "mbnabcdef1", "kill_switch": True,
            }), encoding="utf-8")
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True)
            manager.status = lambda _nest: {"connected": True, "handshake_fresh": True}
            manager._allow_control_ports = lambda *_args, **_kwargs: None
            cleanup = []
            manager._remove_control_ports = lambda state, ports: cleanup.append((state, ports))
            calls = []
            def fake_cli(command, *args, **_kwargs):
                instance_id = args[0]
                calls.append((command, instance_id))
                if command == "bind-network-namespace":
                    return {"adb_port": 5555, "qmp_port": 24567}
                return {"unbound": True}
            with (
                patch("app.monkey_emulator_manager.run_cli", side_effect=fake_cli),
                patch("app.universe_vpn._atomic_private_write", side_effect=OSError("disk write failed")),
            ):
                with self.assertRaisesRegex(OSError, "disk write failed"):
                    manager.bind_instance("nest-01", "guest-01")
            self.assertEqual(calls, [
                ("bind-network-namespace", "guest-01"),
                ("unbind-network-namespace", "guest-01"),
            ])
            self.assertEqual(len(cleanup), 1)
            self.assertEqual(cleanup[0][1], [5555, 24567])
            self.assertNotIn("bound_instance_id", json.loads(path.read_text(encoding="utf-8")))


    def test_disconnect_refuses_to_remove_bound_vpn_namespace(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True)
            path = Path(folder) / "nest-01.json"
            path.write_text(json.dumps({
                "schema": 1, "nest_id": "nest-01", "namespace": "mb-abcdef1",
                "host_veth": "mbhabcdef1", "ns_veth": "mbnabcdef1",
                "network": "169.254.1.0/30", "host_ip": "169.254.1.1",
                "ns_ip": "169.254.1.2", "uplink": "eth0", "bound_instance_id": "guest-01",
                "bound_adb_port": 5555, "bound_qmp_port": 24567, "kill_switch": True,
            }), encoding="utf-8")
            with self.assertRaisesRegex(VPNError, "Unbind and stop"):
                manager.disconnect("nest-01")
            self.assertTrue(path.is_file())

    def test_unbind_keeps_kill_switch_until_explicit_disconnect(self):
        with tempfile.TemporaryDirectory() as folder:
            calls = []
            def runner(args, **kwargs):
                calls.append(args)
                return type("R", (), {"returncode": 1 if "-C" in args else 0, "stdout": "", "stderr": ""})()
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Linux", is_root=lambda: True,
                                              runner=runner)
            path = Path(folder) / "nest-01.json"
            path.write_text(json.dumps({
                "schema": 1, "nest_id": "nest-01", "namespace": "mb-abcdef1",
                "host_veth": "mbhabcdef1", "ns_veth": "mbnabcdef1",
                "network": "169.254.1.0/30", "host_ip": "169.254.1.1",
                "ns_ip": "169.254.1.2", "uplink": "eth0", "bound_instance_id": "guest-01",
                "bound_adb_port": 5555, "bound_qmp_port": 24567, "kill_switch": True,
            }), encoding="utf-8")
            with patch("app.monkey_emulator_manager.run_cli", return_value={"unbound": True}):
                result = manager.unbind_instance("nest-01")
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(result["unbound"])
            self.assertTrue(state["kill_switch"])
            self.assertNotIn("bound_instance_id", state)
            self.assertTrue(any("-D" in cmd for cmd in calls))

    def test_non_linux_runtime_fails_closed_but_keeps_config_support(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LinuxNamespaceWireGuard(state_root=folder, system="Windows", is_root=lambda: True)
            manager.import_config("nest-01", self.sample())
            with self.assertRaisesRegex(VPNError, "Linux only"):
                manager.connect("nest-01")


if __name__ == "__main__":
    unittest.main()
