"""ADB serial stability (Beard, 2026-12-25): canonical serial, reconnect
with backoff, server version-mismatch restart, wrong-device guard.

Live defect: Beard of Oz (leidian2) as both emulator-5558 and
127.0.0.1:5559; ADB server 36 vs client 41 restart killed the TCP alias
and every rotation switch / Daily Quest died device-not-found.
"""
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from app import adb_transport
from app.adb_stability import (
    AdbStabilityError, canonical_serial_for, choose_canonical_ldplayer_serial,
    clear_registry, classify_adb_error, ldplayer_aliases,
    ldplayer_index_for_serial, register_identity, verify_input_identity,
)
from app.emulator_scanner import resolve_ldplayer_adb_serial

OZ_INDEX = 2            # leidian2: emulator-5558 / 127.0.0.1:5559
OZ_EMULATOR = "emulator-5558"
OZ_TCP = "127.0.0.1:5559"
FROSTY_INDEX = 12       # leidian12: emulator-5578 / 127.0.0.1:5579
FROSTY_EMULATOR = "emulator-5578"


def _adb_fixture(folder):
    root = Path(folder)
    console = root / "ldconsole.exe"
    adb = root / "adb.exe"
    console.write_text("console", encoding="utf-8")
    adb.write_text("adb", encoding="utf-8")
    return console, adb


class CanonicalSerialTests(unittest.TestCase):
    def setUp(self):
        clear_registry()

    def tearDown(self):
        clear_registry()

    def test_alias_index_mapping_is_exact(self):
        self.assertEqual(ldplayer_aliases(OZ_INDEX), (OZ_EMULATOR, OZ_TCP))
        self.assertEqual(ldplayer_index_for_serial(OZ_EMULATOR), OZ_INDEX)
        self.assertEqual(ldplayer_index_for_serial(OZ_TCP), OZ_INDEX)
        self.assertEqual(ldplayer_index_for_serial(FROSTY_EMULATOR), FROSTY_INDEX)
        # Even TCP port 5578 is not an LDPlayer slot alias.
        self.assertIsNone(ldplayer_index_for_serial("127.0.0.1:5578"))
        self.assertIsNone(ldplayer_index_for_serial("serial-0"))

    def test_both_aliases_attached_canonical_is_tcp_form(self):
        states = {OZ_EMULATOR: "device", OZ_TCP: "device"}
        # TCP canonical wins over the stored emulator alias.
        self.assertEqual(
            choose_canonical_ldplayer_serial(states, OZ_INDEX, OZ_EMULATOR),
            OZ_TCP)
        self.assertEqual(
            choose_canonical_ldplayer_serial({OZ_TCP: "device"}, OZ_INDEX),
            OZ_TCP)
        self.assertIsNone(choose_canonical_ldplayer_serial(
            {OZ_EMULATOR: "offline", OZ_TCP: "offline"}, OZ_INDEX))

    def test_error_classification_named_codes(self):
        self.assertEqual(
            classify_adb_error("error: device '127.0.0.1:5559' not found"),
            "adb_device_not_found")
        self.assertEqual(classify_adb_error("error: device offline"),
                         "adb_device_offline")
        self.assertEqual(
            classify_adb_error(
                "adb server version (36) doesn't match this client (41); "
                "killing..."),
            "adb_server_version_mismatch")
        self.assertIsNone(classify_adb_error("some other failure"))

    def test_registered_alias_rewrites_to_canonical_and_sticks(self):
        register_identity("adb.exe", OZ_EMULATOR, index=OZ_INDEX,
                          name="Beard of Oz")
        self.assertEqual(canonical_serial_for("adb.exe", OZ_TCP), OZ_EMULATOR)
        self.assertEqual(canonical_serial_for("adb.exe", OZ_EMULATOR),
                         OZ_EMULATOR)
        self.assertEqual(
            verify_input_identity("adb.exe", OZ_TCP, expected_index=OZ_INDEX),
            OZ_EMULATOR)

    def test_wrong_device_guard_and_unproven_identity(self):
        register_identity("adb.exe", FROSTY_EMULATOR, index=FROSTY_INDEX)
        with self.assertRaises(AdbStabilityError) as ctx:
            verify_input_identity("adb.exe", FROSTY_EMULATOR,
                                  expected_index=OZ_INDEX)
        self.assertEqual(ctx.exception.code, "adb_wrong_device_guard")
        with self.assertRaises(AdbStabilityError) as ctx:
            verify_input_identity("adb.exe", OZ_EMULATOR)
        self.assertEqual(ctx.exception.code, "adb_identity_unproven")


class ResolveStabilityTests(unittest.TestCase):
    def setUp(self):
        clear_registry()

    def tearDown(self):
        clear_registry()

    def test_resolve_both_aliases_sticks_to_tcp_canonical(self):
        with tempfile.TemporaryDirectory() as folder:
            console, adb = _adb_fixture(folder)
            output = (
                "List of devices attached\n"
                f"{OZ_TCP} device model:x\n{OZ_EMULATOR} device model:x\n")
            with patch("app.emulator_scanner._run", return_value=output):
                serial = resolve_ldplayer_adb_serial(
                    str(console), OZ_INDEX, adb_path=str(adb),
                    known_serial=OZ_TCP, timeout=0, name="Beard of Oz")
            self.assertEqual(serial, OZ_TCP)
            self.assertEqual(canonical_serial_for(str(adb), OZ_EMULATOR),
                             OZ_TCP)

    def test_resolve_offline_reconnects_with_backoff_then_canonical(self):
        with tempfile.TemporaryDirectory() as folder:
            console, adb = _adb_fixture(folder)
            outputs = iter([
                f"List of devices attached\n{OZ_TCP} offline\n",
                f"List of devices attached\n{OZ_EMULATOR} device\n{OZ_TCP} device\n",
            ])
            with patch("app.emulator_scanner._run",
                       side_effect=lambda *_a, **_k: next(outputs)), \
                 patch("app.emulator_scanner.run_hidden") as hidden, \
                 patch("app.emulator_scanner.time.sleep") as sleep:
                serial = resolve_ldplayer_adb_serial(
                    str(console), OZ_INDEX, adb_path=str(adb), timeout=30)
            self.assertEqual(serial, OZ_TCP)
            host_calls = [call.args[0][1:] for call in hidden.call_args_list]
            self.assertEqual(host_calls, [["disconnect", OZ_TCP],
                                          ["connect", OZ_TCP]])
            sleep.assert_called_once_with(0.25)

    def test_resolve_version_mismatch_restarts_server_once_and_reresolves(self):
        with tempfile.TemporaryDirectory() as folder:
            console, adb = _adb_fixture(folder)
            outputs = iter([
                "adb server version (36) doesn't match this client (41); "
                "killing...\n* daemon started successfully\n"
                "List of devices attached\n",
                f"List of devices attached\n{OZ_EMULATOR} device\n",
            ])
            with patch("app.emulator_scanner._run",
                       side_effect=lambda *_a, **_k: next(outputs)), \
                 patch("app.emulator_scanner.run_hidden") as hidden, \
                 patch("app.emulator_scanner.time.sleep"):
                serial = resolve_ldplayer_adb_serial(
                    str(console), OZ_INDEX, adb_path=str(adb),
                    known_serial=OZ_TCP, timeout=30)
            self.assertEqual(serial, OZ_EMULATOR)
            host_calls = [call.args[0][1:] for call in hidden.call_args_list]
            self.assertEqual(host_calls, [
                ["kill-server"], ["start-server"],
                ["disconnect", OZ_TCP], ["connect", OZ_TCP],
            ])

    def test_resolve_unreachable_named_failure_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            console, adb = _adb_fixture(folder)
            with patch("app.emulator_scanner._run",
                       return_value="List of devices attached\n"), \
                 patch("app.emulator_scanner.run_hidden"):
                with self.assertRaises(AdbStabilityError) as ctx:
                    resolve_ldplayer_adb_serial(
                        str(console), OZ_INDEX, adb_path=str(adb), timeout=0)
            self.assertEqual(ctx.exception.code, "adb_device_not_found")
            self.assertIn("[adb_device_not_found]", str(ctx.exception))

            with patch("app.emulator_scanner._run",
                       return_value=f"List of devices attached\n{OZ_TCP} offline\n"), \
                 patch("app.emulator_scanner.run_hidden"):
                with self.assertRaises(AdbStabilityError) as ctx:
                    resolve_ldplayer_adb_serial(
                        str(console), OZ_INDEX, adb_path=str(adb), timeout=0)
            self.assertEqual(ctx.exception.code, "adb_device_offline")

    def test_resolve_refuses_stored_serial_of_another_instance(self):
        with tempfile.TemporaryDirectory() as folder:
            console, adb = _adb_fixture(folder)
            with patch("app.emulator_scanner._run") as run:
                with self.assertRaises(AdbStabilityError) as ctx:
                    resolve_ldplayer_adb_serial(
                        str(console), OZ_INDEX, adb_path=str(adb),
                        known_serial=FROSTY_EMULATOR, timeout=0)
            self.assertEqual(ctx.exception.code, "adb_wrong_device_guard")
            run.assert_not_called()


class TransportReconnectTests(unittest.TestCase):
    def setUp(self):
        clear_registry()
        adb_transport._CLIENTS.clear()
        register_identity("adb.exe", OZ_EMULATOR, index=OZ_INDEX,
                          name="Beard of Oz")

    def tearDown(self):
        clear_registry()
        adb_transport._CLIENTS.clear()

    def test_tap_via_tcp_alias_drives_canonical_and_reconnects(self):
        fail = CompletedProcess([], 1, b"",
                                b"error: device '127.0.0.1:5559' not found")
        ok = CompletedProcess([], 0, b"", b"")
        with patch.object(adb_transport.ADBSocketClient, "run",
                          side_effect=[fail, ok]) as run, \
             patch.object(adb_transport, "reconnect_adb") as reconnect, \
             patch.object(adb_transport.time, "sleep") as sleep:
            result = adb_transport.run_adb_command(
                "adb.exe", OZ_TCP, ["shell", "input", "tap", "10", "20"])
        self.assertEqual(result.returncode, 0)
        # Both attempts drive the canonical serial, never the dead alias.
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [OZ_TCP, OZ_TCP])
        reconnect.assert_called_once_with(
            "adb.exe", OZ_TCP, "adb_device_not_found",
            restart_server=False)
        sleep.assert_called_once_with(0.25)

    def test_version_mismatch_restarts_server_once_then_retries(self):
        fail = CompletedProcess(
            [], 1, b"",
            b"adb server version (36) doesn't match this client (41)")
        ok = CompletedProcess([], 0, b"", b"")
        with patch.object(adb_transport.ADBSocketClient, "run",
                          side_effect=[fail, ok]), \
             patch.object(adb_transport, "reconnect_adb") as reconnect, \
             patch.object(adb_transport.time, "sleep"):
            result = adb_transport.run_adb_command(
                "adb.exe", OZ_EMULATOR, ["shell", "input", "keyevent", "4"])
        self.assertEqual(result.returncode, 0)
        reconnect.assert_called_once_with(
            "adb.exe", OZ_TCP, "adb_server_version_mismatch",
            restart_server=True)

    def test_wrong_or_unproven_device_gets_zero_input(self):
        register_identity("adb.exe", FROSTY_EMULATOR, index=FROSTY_INDEX)
        with patch.object(adb_transport.ADBSocketClient, "run") as run:
            with self.assertRaises(AdbStabilityError) as ctx:
                adb_transport.run_adb_command(
                    "adb.exe", FROSTY_EMULATOR,
                    ["shell", "input", "tap", "1", "1"],
                    expected_index=OZ_INDEX)
            self.assertEqual(ctx.exception.code, "adb_wrong_device_guard")
            clear_registry()
            with self.assertRaises(AdbStabilityError) as ctx:
                adb_transport.run_adb_command(
                    "adb.exe", OZ_TCP, ["shell", "input", "tap", "1", "1"])
            self.assertEqual(ctx.exception.code, "adb_identity_unproven")
        run.assert_not_called()

    def test_exhausted_reconnects_surface_named_code(self):
        fail = CompletedProcess([], 1, b"", b"error: device offline")
        with patch.object(adb_transport.ADBSocketClient, "run",
                          return_value=fail) as run, \
             patch.object(adb_transport, "reconnect_adb"), \
             patch.object(adb_transport.time, "sleep") as sleep:
            result = adb_transport.run_adb_command(
                "adb.exe", OZ_EMULATOR, ["exec-out", "screencap", "-p"])
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith(b"[adb_device_offline] "))
        self.assertEqual(run.call_count, 5)  # initial + 4 backoff retries
        self.assertEqual([call.args[0] for call in sleep.call_args_list],
                         [0.25, 0.5, 1.0, 2.0])

    def test_frosty_input_refused_zero_input_every_path(self):
        # Registered protected name: refused even with matching index.
        register_identity("adb.exe", "127.0.0.1:5579", index=FROSTY_INDEX,
                          name="Beard'sFrostyNutSack")
        with patch.object(adb_transport.ADBSocketClient, "run") as run:
            with self.assertRaises(AdbStabilityError) as ctx:
                adb_transport.run_adb_command(
                    "adb.exe", "127.0.0.1:5579",
                    ["shell", "input", "tap", "1", "1"],
                    expected_index=FROSTY_INDEX)
            self.assertEqual(ctx.exception.code, "adb_wrong_device_guard")
            self.assertIn("[protected_manual_slot]", str(ctx.exception))
        run.assert_not_called()
        # Index 12 with no registered exact name cannot prove it is not
        # Frosty: refused even when the caller expects index 12.
        clear_registry()
        register_identity("adb.exe", "127.0.0.1:5579", index=FROSTY_INDEX)
        with patch.object(adb_transport.ADBSocketClient, "run") as run:
            with self.assertRaises(AdbStabilityError) as ctx:
                adb_transport.run_adb_command(
                    "adb.exe", FROSTY_EMULATOR,
                    ["shell", "input", "tap", "1", "1"],
                    expected_index=FROSTY_INDEX)
            self.assertEqual(ctx.exception.code, "adb_identity_unproven")
        run.assert_not_called()
        # A different, exactly-named account occupying slot 12 is provable
        # and not protected (index alone never protects another account).
        clear_registry()
        register_identity("adb.exe", "127.0.0.1:5579", index=FROSTY_INDEX,
                          name="Some Other Nest")
        self.assertEqual(
            verify_input_identity("adb.exe", FROSTY_EMULATOR,
                                  expected_index=FROSTY_INDEX),
            "127.0.0.1:5579")

    def test_client_run_single_attempt_reconnect_lives_in_transport(self):
        # Clean replacement: no inner reconnect-once layer under the
        # backoff loop; one subprocess attempt per client.run call.
        client = adb_transport.ADBSocketClient(adb_path="adb.exe")
        fail = CompletedProcess([], 1, b"", b"error: device offline")
        with patch.object(adb_transport.ADBSocketClient, "execute",
                          side_effect=OSError("no server")), \
             patch.object(adb_transport.subprocess, "run",
                          return_value=fail) as sub:
            result = client.run(OZ_TCP, ["shell", "input", "tap", "1", "1"])
        self.assertEqual(result.returncode, 1)
        sub.assert_called_once()

    def test_character_switcher_input_uses_canonical_guard(self):
        from app.character_switcher import CharacterSwitcher
        ok = CompletedProcess([], 0, b"", b"")
        with patch.object(adb_transport.ADBSocketClient, "run",
                          return_value=ok) as run:
            CharacterSwitcher._adb(
                "adb.exe", OZ_TCP, "shell", "input", "tap", "5", "6")
        self.assertEqual(run.call_args.args[0], OZ_TCP)
        clear_registry()
        with patch.object(adb_transport.ADBSocketClient, "run") as run:
            with self.assertRaises(AdbStabilityError):
                CharacterSwitcher._adb(
                    "adb.exe", OZ_TCP, "shell", "input", "tap", "5", "6")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
