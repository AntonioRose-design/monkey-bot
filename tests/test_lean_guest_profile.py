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
from engine import installer as experimental_installer  # noqa: E402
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
            drive = next(a for a in args if "managed_disk" in a)
            # cache=none = Windows FILE_FLAG_NO_BUFFERING: QEMU misreads a
            # fresh ~197120-byte QCOW2 header ("not in qcow2 format").
            self.assertIn("cache=writeback", drive)
            self.assertNotIn("cache=none", drive)

    def test_every_qemu_argv_has_exactly_one_pmu_off_cpu(self):
        # WHPX exposed host PMU counters to the 4.19 guest kernel, which
        # panicked in intel_pmu_init (live 2026-12-26). Every argv --
        # installer, guest, experimental installer -- carries exactly one
        # -cpu qemu64,pmu=off, identical on WHPX/KVM/TCG; host/max would
        # break WHPX (no host passthrough) and TCG (host invalid).
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            disk = base / unattended_install.DISK_NAME
            iso, kernel, initrd = base / "a.iso", base / "kernel", base / "initrd.img"
            for path in (disk, iso, kernel, initrd):
                path.write_bytes(b"x" * 4096)
            instance = {"disk": str(disk), "adb_port": 16555,
                        "display_mode": "none"}
            for accel in ("whpx", "kvm", "tcg"):
                with self.subTest(accel=accel), \
                     patch.object(unattended_install, "verify_iso",
                                  return_value=iso.resolve()), \
                     patch.object(runtime, "qemu_binary",
                                  return_value="qemu-system-x86_64"), \
                     patch.object(runtime.shutil, "which",
                                  return_value="qemu-system-x86_64"):
                    argvs = [
                        unattended_install.build_installer_command(
                            "qemu", iso, disk, kernel, initrd,
                            base / "log", 19055, accel),
                        qemu_launch.launch_command(
                            "qemu", disk, accelerator=accel),
                        runtime.launch_args(instance, accel_override=accel),
                        experimental_installer.installer_command(
                            "qemu", iso, disk, accelerator=accel),
                    ]
                for args in argvs:
                    self.assertEqual(args.count("-cpu"), 1, args)
                    self.assertEqual(
                        args[args.index("-cpu") + 1], "qemu64,pmu=off")
                    self.assertNotIn("host", args)
                    self.assertNotIn("max", args)
            # Installer kernel belt: clearcpuid=107 clears ARCH_PERFMON
            # (3*32+11) if a WHPX build still exposes CPUID leaf 0xA.
            with patch.object(unattended_install, "verify_iso",
                              return_value=iso.resolve()):
                args = unattended_install.build_installer_command(
                    "qemu", iso, disk, kernel, initrd, base / "log",
                    19055, "whpx")
            self.assertIn("clearcpuid=107", args[args.index("-append") + 1])

    def test_accelerator_probes_pin_pmu_off_cpu(self):
        # Both probes launch real QEMU; they must carry the same single
        # -cpu qemu64,pmu=off or WHPX probe/guest behaviour diverges.
        from engine import smoke_test_host

        class FakeProc:
            returncode = 1

            def communicate(self, timeout=None):
                return "", "probe exited"

            def poll(self):
                return 1

        captured = []

        def fake_popen(args, **_kwargs):
            captured.append(list(args))
            return FakeProc()

        for accel in ("whpx", "kvm"):
            captured.clear()
            with patch.object(unattended_install, "popen_hidden",
                              side_effect=fake_popen):
                ok, _detail = unattended_install.probe_accelerator(
                    "qemu", accel)
            self.assertFalse(ok)
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0].count("-cpu"), 1, captured[0])
            self.assertEqual(
                captured[0][captured[0].index("-cpu") + 1],
                "qemu64,pmu=off")

        # Smoke-host probe: WHPX attempt then TCG fallback, both pinned.
        captured.clear()

        def failing_popen(args, **_kwargs):
            captured.append(list(args))
            raise OSError("no qemu in test")

        with patch.object(unattended_install, "select_accelerator",
                          return_value="whpx"), \
             patch.object(unattended_install, "popen_hidden",
                          side_effect=failing_popen):
            result = smoke_test_host._qemu_acceleration_probe("qemu")
        self.assertFalse(result["ok"])
        self.assertEqual(len(captured), 2)
        for args in captured:
            self.assertEqual(args.count("-cpu"), 1, args)
            self.assertEqual(args[args.index("-cpu") + 1],
                             "qemu64,pmu=off")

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
        from app.fleet_canonical import disk_backed_rows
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
            kept = disk_backed_rows(rows)
            self.assertEqual(len([r for r in kept if r["emulator_engine"] == "LDPlayer"]), 13)
            self.assertEqual(len(kept), 14)


if __name__ == "__main__":
    unittest.main()


def _iso_record(name: bytes, extent: int, size: int, is_dir: bool = False) -> bytes:
    record = bytearray(33 + len(name) + (0 if len(name) % 2 else 1))
    record[0] = len(record)
    record[2:6] = extent.to_bytes(4, "little")
    record[6:10] = extent.to_bytes(4, "big")
    record[10:14] = size.to_bytes(4, "little")
    record[14:18] = size.to_bytes(4, "big")
    record[25] = 0x02 if is_dir else 0
    record[32] = len(name)
    record[33:33 + len(name)] = name
    return bytes(record)


def _make_iso(path: Path) -> None:
    kernel, initrd = b"K" * 5000, b"I" * 7000
    root = b"".join([
        _iso_record(b"\x00", 20, 2048, True),
        _iso_record(b"\x01", 20, 2048, True),
        _iso_record(b"KERNEL.;1", 21, len(kernel)),
        _iso_record(b"INITRD.IMG;1", 24, len(initrd)),
    ]).ljust(2048, b"\x00")
    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[156:190] = _iso_record(b"\x00", 20, 2048, True).ljust(34, b"\x00")[:34]
    image = bytearray(28 * 2048)
    image[16 * 2048:17 * 2048] = pvd
    image[20 * 2048:21 * 2048] = root
    image[21 * 2048:21 * 2048 + len(kernel)] = kernel
    image[24 * 2048:24 * 2048 + len(initrd)] = initrd
    path.write_bytes(bytes(image))


class InstallerBlockerTests(unittest.TestCase):
    def test_pure_python_iso9660_extract_no_7z(self):
        with tempfile.TemporaryDirectory() as folder:
            iso = Path(folder) / "android.iso"
            _make_iso(iso)
            with patch.object(unattended_install.shutil, "which", return_value=None):
                kernel, initrd = unattended_install.extract_boot_files(
                    iso, Path(folder) / "boot")
            self.assertEqual(kernel.read_bytes(), b"K" * 5000)
            self.assertEqual(initrd.read_bytes(), b"I" * 7000)

    def test_empty_pending_disk_is_not_resumable_and_quarantined(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            header = bytearray(197120)
            header[:4] = b"QFI\xfb"
            header[24:32] = (8 * 1024**3).to_bytes(8, "big")
            disk.write_bytes(bytes(header))
            Path(str(disk) + ".installing").write_text(json.dumps({
                "schema": 1, "disk": unattended_install.DISK_NAME,
                "iso_sha256": "a" * 64}), encoding="utf-8")
            self.assertFalse(unattended_install.pending_disk_is_resumable(disk))
            moved = unattended_install.quarantine_incomplete_disk(disk)
            self.assertFalse(disk.exists())
            self.assertTrue(moved and all(Path(m).exists() for m in moved))
            # A genuinely installed-size pending disk does resume.
            disk.write_bytes(bytes(header[:32]))
            with disk.open("r+b") as stream:
                stream.truncate(300 * 1024**2)
            Path(str(disk) + ".installing").write_text(json.dumps({
                "schema": 1, "disk": unattended_install.DISK_NAME,
                "iso_sha256": "a" * 64}), encoding="utf-8")
            self.assertTrue(unattended_install.pending_disk_is_resumable(disk))

    def test_whpx_compiled_but_unusable_falls_back_to_tcg(self):
        with patch.object(unattended_install, "select_accelerator", return_value="whpx"), \
             patch.object(unattended_install, "probe_accelerator",
                          return_value=(False, "WHPX feature not enabled")):
            accel, reason = unattended_install.select_accelerator_with_fallback("qemu")
        self.assertEqual(accel, "tcg")
        self.assertIn("WHPX", reason)

    def test_early_qemu_death_retries_once_on_tcg(self):
        calls = []

        def fake_once(**kwargs):
            calls.append(kwargs.get("accelerator_override"))
            if len(calls) == 1:
                raise unattended_install.InstallerEarlyExit(
                    "died", accelerator="whpx", stderr_tail="whpx error")
            return {"installed": True, "accelerator": "tcg"}

        with patch.object(unattended_install, "_install_android_x86_once",
                          side_effect=fake_once):
            result = unattended_install.install_android_x86(
                qemu="qemu", qemu_img="qemu-img", base_dir="/tmp/x", iso="/tmp/x.iso")
        self.assertEqual(calls, [None, "tcg"])
        self.assertTrue(result["accelerator_fallback"])

    def test_tcg_qcow2_format_death_quarantines_and_retries_once(self):
        calls = []
        def fake_once(**kwargs):
            calls.append(kwargs.get("accelerator_override"))
            if len(calls) == 1:
                raise unattended_install.InstallerEarlyExit(
                    "died", accelerator="tcg",
                    stderr_tail="qemu: Image is not in qcow2 format")
            return {"installed": True, "accelerator": "tcg"}
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            disk = base / unattended_install.DISK_NAME
            disk.write_bytes(b"QFI\xfb" + b"\0" * 100)
            Path(str(disk) + unattended_install.PENDING).write_text(json.dumps({
                "schema": 1, "disk": unattended_install.DISK_NAME,
                "iso_sha256": "a" * 64}), encoding="utf-8")
            with patch.object(unattended_install, "_install_android_x86_once",
                              side_effect=fake_once):
                result = unattended_install.install_android_x86(
                    qemu="qemu", qemu_img="qemu-img", base_dir=base, iso="x.iso")
            self.assertTrue(result["installed"])
            self.assertEqual(calls, [None, None])  # already TCG: fresh disk only
            self.assertFalse(disk.exists())  # quarantined aside, not deleted
            self.assertTrue(list(base.glob("*.incomplete-*")))

    def test_verify_fresh_disk_rejects_bad_header(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            disk.write_bytes(b"not-qcow2")
            ok, detail = unattended_install.verify_fresh_disk("qemu-img", disk)
            self.assertFalse(ok)
            self.assertIn("header", detail)

    def test_official_store_status_honest_manual_sign_in(self):
        play = type("R", (), {"returncode": 0,
                              "stdout": "package:/data/app/vending/base.apk",
                              "stderr": ""})()
        with patch.object(runtime, "_adb", return_value=play), \
             patch.object(runtime, "_package_installed", return_value=False):
            status = runtime.official_store_status("127.0.0.1:16555")
        self.assertTrue(status["play_store_installed"])
        self.assertFalse(status["ant_legion_installed"])
        self.assertTrue(status["manual_sign_in_required"])
        self.assertIn("com.global.antgame", status["store_url"])
        with self.assertRaisesRegex(RuntimeError, "official Google Play"):
            runtime.extract_local_apk()

    def test_manager_surfaces_real_stage_and_error_not_unknown_100(self):
        from app import monkey_emulator_manager as manager
        events = []

        def fake_cli(command, *args, timeout=0, progress_callback=None):
            progress_callback("extract_kernel", 12, "Extracting kernel")
            return {"runtime_verified": False, "message": "ISO extract failed: no kernel"}

        with patch.object(manager, "install_qemu", return_value={"installed": True}), \
             patch.object(manager, "run_cli", side_effect=fake_cli), \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.auto_provision_all(
                progress_callback=lambda s, p, m: events.append((s, p, m)))
        self.assertEqual(result["stage"], "extract_kernel")
        self.assertFalse(result["success"])
        self.assertIn("ISO extract failed", result["error"])
        self.assertLess(events[-1][1], 100)
