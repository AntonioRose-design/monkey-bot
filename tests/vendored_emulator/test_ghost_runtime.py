import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import ant_legion_runtime as runtime
from engine import ghost_runtime


class GhostRuntimeValidationTests(unittest.TestCase):
    def test_checkpoint_names_are_safe_and_bounded(self):
        self.assertEqual(ghost_runtime._safe_checkpoint("before-update_1"), "before-update_1")
        for label in ("", "../escape", "spaces not allowed", "a" * 33):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    ghost_runtime._safe_checkpoint(label)

    def test_qmp_client_rejects_non_loopback_hosts(self):
        with self.assertRaisesRegex(ValueError, "loopback"):
            ghost_runtime.QMPClient("192.0.2.10", 4444)

    def test_qmp_client_rejects_arbitrary_human_monitor_commands(self):
        client = ghost_runtime.QMPClient("127.0.0.1", 4444)
        with self.assertRaisesRegex(ValueError, "allowlist"):
            client.execute("human-monitor-command", {"command-line": "system_powerdown"})

    def test_instance_qmp_port_must_be_local_and_valid(self):
        with patch.object(runtime, "_find", return_value={
            "id": "guest-1", "running": True, "qmp_port": 1234
        }):
            item = ghost_runtime._instance("guest-1")
            self.assertEqual(item["qmp_port"], 1234)
        with patch.object(runtime, "_find", return_value={
            "id": "guest-1", "running": True, "qmp_port": 65536
        }):
            with self.assertRaisesRegex(RuntimeError, "QMP monitor"):
                ghost_runtime._instance("guest-1")

    def test_display_none_launch_includes_only_loopback_qmp(self):
        with patch.object(runtime, "host_accelerator", return_value=("tcg", False)),              patch.object(runtime, "qemu_binary", return_value="/usr/bin/qemu-system-x86_64"),              patch("engine.ant_legion_runtime.shutil.which", return_value="/usr/bin/qemu-system-x86_64"):
            args = runtime.launch_args({
                "disk": "/tmp/guest.qcow2", "adb_port": 5555, "vnc_port": None,
                "display_mode": "none", "qmp_port": 24567,
            })
        self.assertIn("-display", args)
        self.assertEqual(args[args.index("-display") + 1], "none")
        self.assertIn("-qmp", args)
        self.assertEqual(args[args.index("-qmp") + 1], "tcp:127.0.0.1:24567,server=on,wait=off")

    def test_qmp_client_accepts_only_loopback_or_private_link_local_veth(self):
        client = ghost_runtime.QMPClient("169.254.10.2", 24567)
        self.assertEqual(client.host, "169.254.10.2")
        with self.assertRaisesRegex(ValueError, "loopback or the private link-local"):
            ghost_runtime.QMPClient("192.0.2.10", 24567)

    def test_bind_network_namespace_requires_wg0_full_tunnel_and_killswitch(self):
        completed = [
            type("R", (), {"returncode": 0, "stdout": "2: wg0: <POINTOPOINT,UP>", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "default dev wg0 scope link", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
        ]
        with patch.object(runtime, "_find", return_value={
            "id": "guest-1", "running": False, "adb_port": 5555, "qmp_port": None,
        }), patch.object(runtime, "_allocate_qmp_port", return_value=24567), \
             patch.object(runtime, "_write_record") as write, \
             patch("engine.ant_legion_runtime.shutil.which", return_value="/usr/sbin/ip"), \
             patch("engine.ant_legion_runtime.subprocess.run", side_effect=completed):
            result = runtime.bind_network_namespace("guest-1", "mb-abcdef1", "169.254.1.2")
        self.assertTrue(result["bound"])
        self.assertEqual(result["adb_endpoint"], "169.254.1.2:5555")
        self.assertEqual(result["qmp_host"], "169.254.1.2")
        self.assertEqual(result["qmp_port"], 24567)
        write.assert_called_once()

    def test_bind_network_namespace_rejects_a_namespace_without_default_wg_route(self):
        completed = [
            type("R", (), {"returncode": 0, "stdout": "wg0: UP", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "default via 169.254.1.1 dev mbnabcdef1", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
        ]
        with patch.object(runtime, "_find", return_value={
            "id": "guest-1", "running": False, "adb_port": 5555,
        }), patch("engine.ant_legion_runtime.shutil.which", return_value="/usr/sbin/ip"), \
             patch("engine.ant_legion_runtime.subprocess.run", side_effect=completed):
            with self.assertRaisesRegex(RuntimeError, "default route through wg0"):
                runtime.bind_network_namespace("guest-1", "mb-abcdef1", "169.254.1.2")

    def test_network_bound_launch_uses_namespace_and_private_adb_qmp_addresses(self):
        completed = [
            type("R", (), {"returncode": 0, "stdout": "wg0: UP", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "default dev wg0 scope link", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
            type("R", (), {"returncode": 0, "stdout": "-P OUTPUT DROP", "stderr": ""})(),
        ]
        with patch.object(runtime, "host_accelerator", return_value=("tcg", False)), \
             patch.object(runtime, "qemu_binary", return_value="/usr/bin/qemu-system-x86_64"), \
             patch("engine.ant_legion_runtime.shutil.which", return_value="/usr/sbin/ip"), \
             patch("engine.ant_legion_runtime.subprocess.run", side_effect=completed):
            args = runtime.launch_args({
                "disk": "/tmp/guest.qcow2", "adb_port": 5555, "vnc_port": None,
                "display_mode": "none", "qmp_port": 24567,
                "network_namespace": "mb-abcdef1", "network_ip": "169.254.1.2",
            })
        self.assertEqual(args[:3], ["/usr/sbin/ip", "netns", "exec"])
        self.assertIn("hostfwd=tcp:169.254.1.2:5555-:5555", args[args.index("-netdev") + 1])
        self.assertEqual(args[args.index("-qmp") + 1],
                         "tcp:169.254.1.2:24567,server=on,wait=off")

    def test_display_none_does_not_enable_public_qmp_or_vnc(self):
        with patch.object(runtime, "host_accelerator", return_value=("tcg", False)),              patch.object(runtime, "qemu_binary", return_value="/usr/bin/qemu-system-x86_64"),              patch("engine.ant_legion_runtime.shutil.which", return_value="/usr/bin/qemu-system-x86_64"):
            args = runtime.launch_args({
                "disk": "/tmp/guest.qcow2", "adb_port": 5555, "vnc_port": None,
                "display_mode": "none",
            })
        self.assertNotIn("-qmp", args)
        self.assertNotIn("-vnc", args)

    def test_linked_clone_uses_qcow2_backing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            disk = root / "source.qcow2"
            disk.write_bytes(b"qcow2-test-data")
            source = {
                "id": "source-01", "name": "source", "disk": str(disk),
                "running": False, "display_mode": "none", "group": "Mains",
            }
            calls = []
            def fake_run(args, timeout=90):
                calls.append(args)
                if args[1:3] == ["create", "-f"]:
                    Path(args[-1]).write_bytes(b"overlay")
                return None
            with patch.object(runtime, "_find", return_value=source),                  patch.object(runtime, "runtime_root", return_value=root),                  patch.object(runtime, "qemu_img_binary", return_value="qemu-img"),                  patch.object(runtime, "_run", side_effect=fake_run),                  patch.object(runtime, "_ensure_unique_ports"):
                result = runtime.clone("source-01", "copy", 5557)
            create = calls[0]
            self.assertIn("-b", create)
            self.assertEqual(create[create.index("-b") + 1], str(disk.resolve()))
            self.assertEqual(result["parent"], "source-01")


if __name__ == "__main__":
    unittest.main()
