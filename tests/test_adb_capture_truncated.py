"""ADB capture completeness (Beard, 2026-12-26).

Oz routines died 0/15 on truncated/invalid PNG streams that header-only
checks accepted as success. These tests pin the one validated capture
path: complete-PNG proof inside the retry loop, alternating transports,
per-serial serialization, and the named [adb_capture_truncated] failure.
"""
from __future__ import annotations

import io
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from PIL import Image

from app import adb_transport
from app.adb_transport import AdbCaptureError, capture_png, validate_png_bytes


def png_bytes(size=(64, 48)):
    out = io.BytesIO()
    Image.new("RGB", size, (20, 40, 60)).save(out, format="PNG")
    return out.getvalue()


class FakeSocket:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def execute(self, serial, command, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else b""
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def fake_runner(outcomes, calls=None):
    queue = list(outcomes)

    def run(argv, **kwargs):
        if calls is not None:
            calls.append(argv)
        outcome = queue.pop(0) if queue else b""
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, tuple):
            return subprocess.CompletedProcess(
                argv, outcome[0], outcome[1], outcome[2])
        return subprocess.CompletedProcess(argv, 0, outcome, b"")

    return run


def no_sleep(seconds):
    return None


class AdbCaptureTruncatedTests(unittest.TestCase):
    def test_validate_accepts_complete_png_unchanged(self):
        data = png_bytes()
        self.assertEqual(validate_png_bytes(data), data)

    def test_validate_rejects_incomplete_png(self):
        for bad in (b"", b"not a png", png_bytes()[:40],
                    png_bytes()[:-12], png_bytes()[:-20] + b"\x00" * 8):
            with self.subTest(bad=bad[:12]):
                with self.assertRaises(ValueError):
                    validate_png_bytes(bad)

    def test_valid_via_socket_first_attempt(self):
        data = png_bytes()
        sock = FakeSocket([data])
        self.assertEqual(
            capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                        subprocess_runner=fake_runner([]), sleeper=no_sleep),
            data)
        self.assertEqual(sock.calls, 1)

    def test_truncated_socket_then_valid_subprocess(self):
        data = png_bytes()
        sock = FakeSocket([data[:40]])
        calls = []
        result = capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                             subprocess_runner=fake_runner([data], calls),
                             sleeper=no_sleep)
        self.assertEqual(result, data)
        self.assertEqual(calls[0][1:], ["-s", "127.0.0.1:5555", "exec-out",
                                        "screencap", "-p"])

    def test_empty_and_corrupt_retry_then_named_failure_after_three(self):
        data = png_bytes()
        sock = FakeSocket([b"", data[:-12]])
        with self.assertRaises(AdbCaptureError) as caught:
            capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                        subprocess_runner=fake_runner([b"junk"]),
                        sleeper=no_sleep)
        err = caught.exception
        self.assertIn("[adb_capture_truncated]", str(err))
        self.assertEqual(err.attempts, 3)
        self.assertEqual(err.byte_count, len(data) - 12)
        self.assertEqual(err.tail_hex, (data[:-12])[-16:].hex())
        self.assertEqual(err.transport, "socket")
        self.assertEqual(sock.calls, 2)

    def test_timeout_is_retryable_then_named_failure(self):
        sock = FakeSocket([TimeoutError("deadline"), TimeoutError("deadline")])
        with self.assertRaisesRegex(AdbCaptureError, "adb_capture_truncated"):
            capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                        subprocess_runner=fake_runner(
                            [subprocess.TimeoutExpired("adb", 15)]),
                        sleeper=no_sleep)

    def test_socket_early_eof_never_returns_partial(self):
        data = png_bytes()
        sock = FakeSocket([data[:100], data])
        result = capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                             subprocess_runner=fake_runner([data[:100]]),
                             sleeper=no_sleep)
        self.assertEqual(result, data)

    def test_offline_classified_error_preserved_with_code(self):
        patcher = mock.patch.object(
            adb_transport, "reconnect_adb", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        sock = FakeSocket([RuntimeError("device offline"),
                           RuntimeError("device offline")])
        with self.assertRaisesRegex(RuntimeError, r"\[adb_device_offline\]"):
            capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                        subprocess_runner=fake_runner(
                            [(1, b"", b"device offline")]),
                        sleeper=no_sleep)

    def test_same_serial_serialized_different_serials_parallel(self):
        data = png_bytes()
        active = {"now": 0, "peak": 0}
        guard = threading.Lock()

        class SlowSocket:
            def execute(self, serial, command, timeout=None):
                with guard:
                    active["now"] += 1
                    active["peak"] = max(active["peak"], active["now"])
                time.sleep(0.05)
                with guard:
                    active["now"] -= 1
                return data

        def run(serial):
            capture_png("adb", serial, socket_client=SlowSocket(),
                        subprocess_runner=fake_runner([]), sleeper=no_sleep)

        threads = [threading.Thread(target=run, args=("127.0.0.1:5555",))
                   for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(active["peak"], 1)

        active["peak"] = 0
        threads = [threading.Thread(target=run, args=(f"127.0.0.1:{5600 + i}",))
                   for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertGreater(active["peak"], 1)

    def test_inspect_live_frame_never_decode_fails_from_capture(self):
        from app.auto_harvester import AutoHarvester
        harvester = AutoHarvester(tempfile.mkdtemp())
        data = png_bytes((320, 180))
        captured = capture_png("adb", "127.0.0.1:5555",
                               socket_client=FakeSocket([data[:60], data]),
                               subprocess_runner=fake_runner([data[:60]]),
                               sleeper=no_sleep)
        result = harvester.inspect_live_frame("slot-1", captured)
        self.assertIsInstance(result, dict)


if __name__ == "__main__":
    unittest.main()
