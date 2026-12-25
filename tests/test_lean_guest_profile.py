"""Execution-path tests: lean MonkeyEmu guest + disk-derived count truth.

QEMU/ADB are mocked; no real guest is started and no APK is fetched.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "vendor" / "monkey_emulator"))

from engine import ant_legion_runtime as runtime  # noqa: E402
from engine import qemu_launch, unattended_install  # noqa: E402


def _record(root: Path, name: str, *, disk: bool = True) -> Path:
    folder = root / "instances" / name
    folder.mkdir(parents=True)
    overlay = folder / "ant-legion.qcow2"
    if disk:
        overlay.write_bytes(b"qcow2")
    (folder / "instance.json").write_text(json.dumps({
        "id": name, "name": name, "disk": str(overlay),
        "adb_port": 16555, "created_at": 1,
    }), encoding="utf-8")
    return folder


class LeanProfileTests(unittest.TestCase):
    def test_lean_profile_caps(self):
        self.assertLessEqual(runtime.MEMORY_MB, 1536)
        self.assertEqual((runtime.VCPUS, runtime.TARGET_FPS, runtime.BASE_DISK_GIB), (2, 30, 8))
        self.assertEqual(unattended_install.INSTALL_BYTES, runtime.BASE_DISK_GIB * 1024**3)

    def test_launch_args_lean_whpx(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / "disk.qcow2"
            disk.touch()
            instance = {"disk": str(disk), "adb_port": 16555, "display_mode": "none"}
            with patch.object(runtime, "host_accelerator", return_value=("whpx", True)), \
                 patch.object(runtime, "qemu_binary", return_value="qemu-system-x86_64.exe"), \
                 patch.object(runtime.shutil, "which", return_value="qemu-system-x86_64.exe"):
                args = runtime.launch_args(instance)
            self.assertEqual(args[args.index("-accel") + 1], "whpx")
            self.assertEqual(args[args.index("-m") + 1], "1536")
            self.assertEqual(args[args.index("-smp") + 1], "2")

    def test_qemu_launch_defaults_and_caps(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / "disk.qcow2"
            disk.touch()
            args = qemu_launch.launch_command("qemu", disk, accelerator="whpx")
            self.assertEqual(args[args.index("-accel") + 1], "whpx")
            self.assertEqual(args[args.index("-m") + 1], "1536")
            self.assertEqual(args[args.index("-smp") + 1], "2")
            with self.assertRaises(ValueError):
                qemu_launch.launch_command("qemu", disk, memory_mb=2048)
            with self.assertRaises(ValueError):
                qemu_launch.launch_command("qemu", disk, cores=4)

    def test_installer_command_lean(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            disk = base / unattended_install.DISK_NAME
            iso, kernel, initrd = base / "a.iso", base / "kernel", base / "initrd.img"
            for path in (disk, iso, kernel, initrd):
                path.write_bytes(b"x" * 4096)
            with patch.object(unattended_install, "verify_iso", return_value=iso.resolve()):
                args = unattended_install.build_installer_command(
                    "qemu", iso, disk, kernel, initrd, base / "log", 19055, "whpx")
            self.assertEqual(args[args.index("-accel") + 1], "whpx")
            self.assertEqual(args[args.index("-m") + 1], "1536")
            self.assertEqual(args[args.index("-smp") + 1], "2")

    def test_marker_new_8gib_and_legacy_16gib_both_valid(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            disk.write_bytes(b"android" * 200000)
            record = unattended_install.write_installed_marker(disk, "a" * 64, verified_boot=True)
            self.assertEqual(record["virtual_size_bytes"], 8 * 1024**3)
            self.assertTrue(unattended_install.marker_is_valid(disk))
            marker = unattended_install.marker_path(disk)
            data = json.loads(marker.read_text(encoding="utf-8"))
            data["virtual_size_bytes"] = 16 * 1024**3  # legacy base stays trusted
            marker.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(unattended_install.marker_is_valid(disk))
            with self.assertRaises(ValueError):
                unattended_install.write_installed_marker(disk, "a" * 64, verified_boot=False)

    def test_create_monkeyemu01_carries_lean_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / "base.qcow2"
            base.write_bytes(b"base")

            def fake_run(args, timeout=90, check=True):
                Path(args[-1]).write_bytes(b"overlay")

            with patch.object(runtime, "runtime_root", return_value=root), \
                 patch.object(runtime, "verify_base", return_value=base), \
                 patch.object(runtime, "_run", side_effect=fake_run):
                record = runtime.create("MonkeyEmu-01", None, 5901, "auto")
                rows = runtime.list_instances()
            self.assertEqual(record["name"], "MonkeyEmu-01")
            self.assertEqual(record["profile"], runtime.LEAN_PROFILE)
            self.assertGreaterEqual(record["adb_port"], 16555)
            self.assertEqual([row["name"] for row in rows], ["MonkeyEmu-01"])
            self.assertTrue(rows[0]["disk_exists"])

    def test_missing_disk_record_is_not_counted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _record(root, "MonkeyEmu-01")
            _record(root, "ghost-02", disk=False)
            with patch.object(runtime, "runtime_root", return_value=root):
                rows = runtime.list_instances()
                self.assertEqual(runtime.missing_disk_count(), 1)
            self.assertEqual([row["id"] for row in rows], ["MonkeyEmu-01"])

    def test_stop_corrupt_pidfile_is_honest_noop(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            folder_path = _record(root, "MonkeyEmu-01")
            (folder_path / "qemu.pid").write_text("not-a-pid", encoding="ascii")
            with patch.object(runtime, "runtime_root", return_value=root):
                result = runtime.stop("MonkeyEmu-01")
            self.assertTrue(result["stopped"])
            self.assertTrue(result["already_stopped"])
            self.assertFalse((folder_path / "qemu.pid").exists())

    def test_fps_capped_at_30(self):
        item = {"running": True, "boot_verified": True, "adb_port": 16555,
                "eco_mode": False, "mute_android_system": False}
        calls = []
        with patch.object(runtime, "_adb", side_effect=lambda *a, **k: calls.append(a)):
            runtime._apply_instance_android_settings(item)
        fps_values = [c[-1] for c in calls if "refresh_rate" in " ".join(c)]
        self.assertEqual(fps_values, ["30", "30"])


class DiskTruthCountTests(unittest.TestCase):
    def test_ldplayer_rows_without_vm_folder_are_stale(self):
        from app.main import _disk_backed_rows
        with tempfile.TemporaryDirectory() as folder:
            console = Path(folder) / "LDPlayer9" / "ldconsole.exe"
            console.parent.mkdir(parents=True)
            console.touch()
            rows = []
            for index in range(17):  # 13 real LD9 nests + 4 deleted leftovers
                if index < 13:
                    (console.parent / "vms" / f"leidian{index}").mkdir(parents=True)
                rows.append({"emulator_engine": "LDPlayer",
                             "console_path": str(console),
                             "emulator_index": index, "name": f"nest-{index}"})
            rows.append({"emulator_engine": "MonkeyEmu", "console_path": None,
                         "emulator_index": None, "name": "MonkeyEmu-01"})
            kept = _disk_backed_rows(rows)
            self.assertEqual(len([r for r in kept if r["emulator_engine"] == "LDPlayer"]), 13)
            self.assertEqual(len(kept), 14)


if __name__ == "__main__":
    unittest.main()
