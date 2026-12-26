import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import bootstrap, unattended_install


class UnattendedInstallSafetyTests(unittest.TestCase):
    def test_managed_disk_allowlist_accepts_only_base_qcow2(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            target = base / unattended_install.DISK_NAME
            accepted = unattended_install.validate_managed_disk(base, target)
            self.assertEqual(accepted.name, unattended_install.DISK_NAME)
            self.assertEqual(accepted.parent, base.resolve())

    def test_managed_disk_allowlist_rejects_host_block_devices(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            forbidden = [
                r"\\.\PhysicalDrive0",
                "/dev/sda",
                "/dev/sda1",
                "/dev/nvme0n1",
                "/dev/mmcblk0p1",
                "/dev/mapper/root",
            ]
            for path in forbidden:
                with self.subTest(path=path):
                    with self.assertRaisesRegex(ValueError, "Host block devices are forbidden"):
                        unattended_install.validate_managed_disk(base, path)

    def test_allowlist_rejects_other_files_inside_base_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            with self.assertRaisesRegex(ValueError, "expected exactly"):
                unattended_install.validate_managed_disk(base, base / "other.qcow2")

    def test_qemu_installer_graph_contains_only_managed_disk_and_read_only_iso(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            disk = base / unattended_install.DISK_NAME
            iso = base / "android-x86_64-9.0-r2.iso"
            kernel = base / "kernel"
            initrd = base / "initrd.img"
            for path in (disk, iso, kernel, initrd):
                path.write_bytes(b"x" * 4096)
            with patch.object(unattended_install, "verify_iso", return_value=iso.resolve()):
                command = unattended_install.build_installer_command(
                    "qemu-system-x86_64", iso, disk, kernel, initrd,
                    base / "installer.serial.log", 19055, "tcg",
                )
            drive_args = [
                command[index + 1] for index, item in enumerate(command[:-1])
                if item == "-drive"
            ]
            self.assertEqual(len(drive_args), 2)
            # Exactly one writable storage device (the allowlisted managed
            # QCOW2) and one immutable installer ISO may be attached.
            writable = [arg for arg in drive_args if "readonly=on" not in arg]
            readonly = [arg for arg in drive_args if "readonly=on" in arg]
            self.assertEqual(len(writable), 1)
            self.assertEqual(len(readonly), 1)
            # AUTO_INSTALL=0 targets the first enumerated hard disk. The only
            # writable disk is the managed QCOW2 on AHCI slot 0; the ISO is a
            # read-only CD-ROM on slot 1, so no host disk is exposed.
            device_args = [
                command[index + 1] for index, item in enumerate(command[:-1])
                if item == "-device"
            ]
            self.assertIn(
                "ide-hd,drive=managed_disk,bus=installer_ahci.0,bootindex=1",
                device_args,
            )
            self.assertIn(
                "ide-cd,drive=installer_media,bus=installer_ahci.1",
                device_args,
            )
            self.assertTrue(Path(writable[0].split("file=", 1)[1].split(",", 1)[0]).samefile(disk))
            self.assertTrue(any(
                Path(arg.split("file=", 1)[1].split(",", 1)[0]).samefile(disk)
                for arg in drive_args
            ))
            self.assertTrue(any(
                "readonly=on" in arg
                and Path(arg.split("file=", 1)[1].split(",", 1)[0]).samefile(iso)
                for arg in drive_args
            ))
            joined = " ".join(command)
            self.assertIn("-nodefaults", command)
            self.assertIn("-nic none", joined)
            self.assertIn("INSTALL=1", joined)
            self.assertIn("AUTO_INSTALL=0", joined)
            self.assertNotIn("AUTO_INSTALL=force", joined)
            self.assertIn("-serial", command)
            self.assertIn("stdio", command)
            self.assertNotIn("file:" + str((base / "installer.serial.log").resolve()), joined)
            self.assertNotIn("-virtfs", command)
            self.assertNotIn("-fsdev", command)
            self.assertNotIn("PhysicalDrive", joined)
            self.assertNotIn("/dev/sda", joined)

    def test_command_builder_rejects_host_disk_as_target(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            iso = base / "installer.iso"
            kernel = base / "kernel"
            initrd = base / "initrd.img"
            for path in (iso, kernel, initrd):
                path.write_bytes(b"x" * 4096)
            with self.assertRaises(ValueError):
                unattended_install.build_installer_command(
                    "qemu", iso, "/dev/sda", kernel, initrd,
                    base / "serial.log", 19056, "tcg",
                )

    def test_installed_marker_is_bound_to_disk_digest_and_live_boot(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            disk.write_bytes(b"android-system" * 100000)
            unattended_install.write_installed_marker(disk, "a" * 64, verified_boot=True)
            self.assertTrue(unattended_install.marker_is_valid(disk))
            disk.write_bytes(b"modified-disk" * 100000)
            self.assertFalse(unattended_install.marker_is_valid(disk))

    def test_installer_final_confirmation_selects_yes_on_duplex_serial_console(self):
        class SerialInput:
            closed = False

            def __init__(self):
                self.written = []
                self.flush_count = 0

            def write(self, value):
                self.written.append(value)

            def flush(self):
                self.flush_count += 1

        serial = SerialInput()
        unattended_install._confirm_yes_in_installer_dialog(serial)
        self.assertEqual(serial.written, [b"\x1b[D", b"\r"])
        self.assertEqual(serial.flush_count, 2)

    def test_installer_confirmation_refuses_closed_serial_console(self):
        class ClosedSerial:
            closed = True

        with self.assertRaisesRegex(RuntimeError, "serial console is not writable"):
            unattended_install._confirm_yes_in_installer_dialog(ClosedSerial())

    def test_confirm_state_machine_settles_verifies_and_caps(self):
        # Live 2026-12-26: one blind Left+Enter hung confirm_install at
        # 55%. The state machine must settle after the prompt, send
        # bounded alternate sequences, verify only on serial/disk
        # progress, and fail named instead of hanging.
        prompt = ("the installer will erase the whole /dev/sda. "
                  "are you sure to do so? < yes > < no >")
        sent = []
        state = unattended_install._InstallerConfirmState(
            settle_seconds=2, verify_seconds=30)
        # No prompt: never sends blind.
        self.assertEqual(state.observe(0, "booting", 100, sent.append),
                         "waiting_prompt")
        self.assertEqual(sent, [])
        # Prompt seen: settle first, still no send.
        self.assertEqual(state.observe(10, prompt, 100, sent.append),
                         "settling")
        self.assertEqual(state.observe(11, prompt, 100, sent.append),
                         "settling")
        self.assertEqual(sent, [])
        # Settled: attempt 0 (Left+Enter).
        self.assertEqual(state.observe(12, prompt, 100, sent.append), "sent")
        self.assertEqual(sent, [0])
        # Dialog redraw alone is not progress; inside verify window.
        redraw = prompt + " < yes >< no >"
        self.assertEqual(state.observe(20, redraw, 100, sent.append),
                         "verifying")
        self.assertFalse(state.verified)
        # Window expires, dialog still latest: attempt 1 resends.
        self.assertEqual(state.observe(43, redraw, 100, sent.append), "sent")
        self.assertEqual(sent, [0, 1])
        # Real installer output verifies; no further sends ever.
        progress = redraw + " formatting /dev/sda, installing android"
        self.assertEqual(state.observe(50, progress, 100, sent.append),
                         "verified")
        self.assertEqual(state.observe(500, progress, 100, sent.append),
                         "verified")
        self.assertEqual(sent, [0, 1])

        # Disk growth alone also verifies.
        sent2 = []
        state2 = unattended_install._InstallerConfirmState(
            settle_seconds=0, verify_seconds=30)
        state2.observe(0, prompt, 100, sent2.append)
        state2.observe(1, prompt, 100, sent2.append)
        grown = 100 + unattended_install.CONFIRM_DISK_GROWTH_BYTES
        self.assertEqual(state2.observe(5, prompt, grown, sent2.append),
                         "verified")

        # No progress ever: exactly the capped sequences, then failed.
        sent3 = []
        state3 = unattended_install._InstallerConfirmState(
            settle_seconds=0, verify_seconds=10)
        now = 0
        status = state3.observe(now, prompt, 100, sent3.append)
        while status != "failed":
            now += 11
            status = state3.observe(now, prompt, 100, sent3.append)
            self.assertLess(now, 500, "confirm must be bounded, not hang")
        self.assertEqual(sent3, [0, 1, 2, 3])
        # Left+Enter variants only: Tab cycles focus and plain Enter
        # activates the focused button, so either could select < No >.
        self.assertEqual(
            unattended_install.CONFIRM_SEQUENCES,
            ((b"\x1b[D", b"\r"), (b"\x1b[D", b"\x1b[D", b"\r"),
             (b"\x1bOD", b"\r"), (b"\x1b[D", b"\n")))
        for sequence in unattended_install.CONFIRM_SEQUENCES:
            self.assertNotIn(b"\t", sequence)
            self.assertTrue(any(k in (b"\x1b[D", b"\x1bOD")
                                for k in sequence), sequence)
            self.assertIn(sequence[-1], (b"\r", b"\n"))

    def test_confirm_sequences_are_separate_flushed_writes(self):
        class SerialInput:
            closed = False

            def __init__(self):
                self.written = []
                self.flush_count = 0

            def write(self, value):
                self.written.append(value)

            def flush(self):
                self.flush_count += 1

        for attempt, expected in enumerate(
                unattended_install.CONFIRM_SEQUENCES):
            serial = SerialInput()
            unattended_install._send_confirm_sequence(
                serial, attempt, sleep=lambda _s: None)
            self.assertEqual(serial.written, list(expected))
            self.assertEqual(serial.flush_count, len(expected))

    def test_confirm_progress_rejects_repaint_late_paint_truncation(self):
        # Review block: bare install/creating/complete false-verified a
        # still-open dialog on full repaint / late paint, and the
        # whole-log fallback false-verified on truncation.
        dialog = ("android-x86 installer\n"
                  "the installer will erase the whole /dev/sda and "
                  "install android-x86 to it.\n"
                  "are you sure to do so?\n< yes > < no >\n")
        progressed = unattended_install._installer_dialog_progressed
        # Full dialog repaint appended after the send: not progress,
        # even though it repeats install/erase wording.
        self.assertFalse(progressed(dialog, dialog + dialog, 100, 100))
        # Late paint of dialog-adjacent text with bare words only.
        late = dialog + ("creating install media, installation will "
                         "complete after you confirm\n" + dialog)
        self.assertFalse(progressed(dialog, late, 100, 100))
        for bare in ("install", "creating", "complete", "finished",
                     "please wait", "reboot", "writing", "filesystem"):
            self.assertFalse(
                progressed(dialog, dialog + bare + "\n", 100, 100), bare)
        # Specific post-confirmation work tokens do verify.
        for work in ("formatting /dev/sda1", "mkfs.ext4 /dev/sda1",
                     "copying files", "extracting system image",
                     "partitioning disk", "42%", "installing grub"):
            self.assertTrue(
                progressed(dialog, dialog + work + "\n", 100, 100), work)
        # Truncated/rotated log (non-prefix) proves nothing from text,
        # even if the surviving tail contains a work token.
        self.assertFalse(progressed(dialog, "formatting /dev/sda1\n",
                                    100, 100))
        self.assertFalse(progressed(dialog, dialog[-40:] + "copying\n",
                                    100, 100))
        # Disk growth from a 0 (stat-failed) baseline never verifies;
        # growth from a real baseline does.
        grown = 100 + unattended_install.CONFIRM_DISK_GROWTH_BYTES
        self.assertFalse(progressed(dialog, dialog, 0, grown))
        self.assertTrue(progressed(dialog, dialog, 100, grown))

    def test_confirm_resend_gated_on_dialog_still_latest(self):
        dialog = ("the installer will erase the whole /dev/sda.\n"
                  "are you sure to do so?\n< yes > < no >\n")
        is_latest = unattended_install._installer_dialog_is_latest
        self.assertTrue(is_latest(dialog))
        # Full repaint: dialog is still the latest content.
        self.assertTrue(is_latest(dialog + dialog))
        # A later screen after the dialog: no longer latest.
        later = dialog + "choose a bootloader option to continue\n"
        self.assertFalse(is_latest(later))

        # Resend gate in the state machine: after attempt 0, a later
        # screen with no progress evidence blocks resends (never fire
        # Left+Enter into another prompt), then fails named bounded.
        sent = []
        state = unattended_install._InstallerConfirmState(
            settle_seconds=0, verify_seconds=10)
        self.assertEqual(state.observe(0, dialog, 100, sent.append),
                         "settling")
        self.assertEqual(state.observe(1, dialog, 100, sent.append),
                         "sent")
        self.assertEqual(state.observe(5, later, 100, sent.append),
                         "verifying")
        self.assertEqual(state.observe(12, later, 100, sent.append),
                         "blocked_not_latest")
        self.assertEqual(sent, [0])
        self.assertEqual(state.observe(22, later, 100, sent.append),
                         "failed")
        self.assertEqual(sent, [0])

        # First send is gated too: dialog already superseded before
        # the first attempt means zero keystrokes, bounded failure.
        sent2 = []
        state2 = unattended_install._InstallerConfirmState(
            settle_seconds=0, verify_seconds=10)
        state2.observe(0, dialog, 100, sent2.append)
        self.assertEqual(state2.observe(1, later, 100, sent2.append),
                         "blocked_not_latest")
        self.assertEqual(state2.observe(25, later, 100, sent2.append),
                         "failed")
        self.assertEqual(sent2, [])

        # 0 disk baseline (stat failed) establishes a real baseline
        # instead of verifying on current - 0.
        sent3 = []
        state3 = unattended_install._InstallerConfirmState(
            settle_seconds=0, verify_seconds=10)
        state3.observe(0, dialog, 0, sent3.append)
        self.assertEqual(state3.observe(1, dialog, 10**9, sent3.append),
                         "sent")
        self.assertFalse(state3.verified)

    def test_installed_marker_requires_explicit_live_boot_proof(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            disk.write_bytes(b"android-system" * 100000)
            with self.assertRaisesRegex(ValueError, "only be written after live Android/ADB boot verification"):
                unattended_install.write_installed_marker(disk, "a" * 64)
            self.assertFalse(unattended_install.marker_path(disk).exists())

    def test_pending_install_digest_survives_until_marker_is_written(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / unattended_install.DISK_NAME
            disk.write_bytes(b"x" * (1024 * 1024))
            Path(str(disk) + unattended_install.PENDING).write_text(json.dumps({
                "schema": 1, "disk": unattended_install.DISK_NAME,
                "iso_sha256": "b" * 64,
            }), encoding="utf-8")
            self.assertEqual(unattended_install.pending_iso_digest(disk), "b" * 64)
            unattended_install.write_installed_marker(disk, "b" * 64, verified_boot=True)
            self.assertTrue(unattended_install.marker_is_valid(disk))
            self.assertFalse(Path(str(disk) + unattended_install.PENDING).exists())

    def test_resume_pending_install_persists_digest_before_runtime_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            disk = base / unattended_install.DISK_NAME
            # A resumable pending install: QCOW2 header + installed-size
            # allocation (an empty ~197120B disk is quarantined instead).
            header = bytearray(64)
            header[:4] = b"QFI\xfb"
            header[24:32] = (8 * 1024**3).to_bytes(8, "big")
            disk.write_bytes(bytes(header))
            with disk.open("r+b") as stream:
                stream.truncate(300 * 1024**2)
            pending = Path(str(disk) + unattended_install.PENDING)
            pending.write_text(json.dumps({
                "schema": 1,
                "disk": unattended_install.DISK_NAME,
                "iso_sha256": "d" * 64,
            }), encoding="utf-8")

            def verify_base_after_sidecar():
                sidecar = Path(str(disk) + ".sha256")
                self.assertTrue(sidecar.is_file())
                self.assertEqual(
                    sidecar.read_text(encoding="ascii").strip(),
                    unattended_install.sha256(disk),
                )
                return disk

            running_instance = {
                "name": "MonkeyEmu-01", "id": "guest-01", "running": True,
                "boot_verified": True, "adb_port": 5555,
            }
            with (
                patch.object(bootstrap, "BASE_DIR", base),
                patch.object(bootstrap, "BASE_IMAGE", disk),
                patch.object(bootstrap, "install_qemu", return_value={
                    "installed": True, "qemu": "qemu", "qemu_img": "qemu-img"
                }),
                patch("engine.ant_legion_runtime.verify_base", side_effect=verify_base_after_sidecar),
                patch("engine.ant_legion_runtime.list_instances", return_value=[running_instance]),
                patch("engine.ant_legion_runtime._find", return_value=running_instance),
                patch("engine.ant_legion_runtime.official_store_status",
                      return_value={"ant_legion_installed": False, "play_store_installed": True, "manual_sign_in_required": True, "next_step": "Sign in to Google Play and install Ant Legion."}),
                patch("engine.ant_legion_runtime.status", return_value={"runtime_verified": False}),
            ):
                result = bootstrap.auto_provision_all()

            self.assertEqual(result["stage"], "android_base_ready")
            self.assertTrue(unattended_install.marker_is_valid(disk))
            self.assertFalse(pending.exists())

    def test_valid_marker_skips_iso_download_extraction_and_installer(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            disk = base / unattended_install.DISK_NAME
            disk.write_bytes(b"installed-android" * 100000)
            unattended_install.write_installed_marker(disk, "c" * 64, verified_boot=True)
            with patch.object(bootstrap, "BASE_DIR", base), \
                 patch.object(bootstrap, "BASE_IMAGE", disk), \
                 patch.object(bootstrap, "install_qemu", return_value={
                     "installed": True, "qemu": "qemu", "qemu_img": "qemu-img"
                 }), \
                 patch.object(bootstrap, "download_official_android_x86_iso") as download, \
                 patch.object(unattended_install, "extract_boot_files") as extract, \
                 patch.object(unattended_install, "install_android_x86") as install, \
                 patch("engine.ant_legion_runtime.verify_base"), \
                 patch("engine.ant_legion_runtime.list_instances", return_value=[{
                     "name": "MonkeyEmu-01", "id": "guest-01", "running": True,
                     "boot_verified": True, "adb_port": 5555,
                 }]), \
                 patch("engine.ant_legion_runtime._find", return_value={
                     "id": "guest-01", "name": "MonkeyEmu-01", "running": True,
                     "boot_verified": True, "adb_port": 5555,
                 }), \
                 patch("engine.ant_legion_runtime.official_store_status",
                       return_value={"ant_legion_installed": False, "play_store_installed": True, "manual_sign_in_required": True, "next_step": "Sign in to Google Play and install Ant Legion."}), \
                 patch("engine.ant_legion_runtime.status", return_value={"runtime_verified": False}):
                result = bootstrap.auto_provision_all()
            self.assertEqual(result["stage"], "android_base_ready")
            self.assertTrue(result["image"]["already_installed"])
            download.assert_not_called()
            extract.assert_not_called()
            install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
