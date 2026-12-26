"""ADB capture completeness (Beard, 2026-12-26).

Oz routines died 0/15 on truncated/invalid PNG streams that header-only
checks accepted as success. These tests pin the one validated capture
path: complete-PNG proof inside the retry loop, alternating transports,
per-serial serialization, and the named [adb_capture_truncated] failure.
"""
from __future__ import annotations

import io
import subprocess
import threading
import time

import pytest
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
            return subprocess.CompletedProcess(argv, outcome[0], outcome[1], outcome[2])
        return subprocess.CompletedProcess(argv, 0, outcome, b"")

    return run


NO_SLEEP = lambda seconds: None  # noqa: E731


def test_validate_accepts_complete_png_unchanged():
    data = png_bytes()
    assert validate_png_bytes(data) == data


@pytest.mark.parametrize("bad", [
    b"",
    b"not a png",
    png_bytes()[:40],                      # truncated, header intact
    png_bytes()[:-12],                     # IEND trailer missing
    png_bytes()[:-20] + b"\x00" * 8,       # corrupt tail
])
def test_validate_rejects_incomplete_png(bad):
    with pytest.raises(ValueError):
        validate_png_bytes(bad)


def test_valid_via_socket_first_attempt():
    data = png_bytes()
    sock = FakeSocket([data])
    assert capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                       subprocess_runner=fake_runner([]),
                       sleeper=NO_SLEEP) == data
    assert sock.calls == 1


def test_truncated_socket_then_valid_subprocess():
    data = png_bytes()
    sock = FakeSocket([data[:40]])
    calls = []
    result = capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                         subprocess_runner=fake_runner([data], calls),
                         sleeper=NO_SLEEP)
    assert result == data
    assert calls[0][1:] == ["-s", "127.0.0.1:5555", "exec-out",
                             "screencap", "-p"]


def test_empty_and_corrupt_retry_then_named_failure_after_exactly_three():
    data = png_bytes()
    sock = FakeSocket([b"", data[:-12]])
    with pytest.raises(AdbCaptureError) as caught:
        capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                    subprocess_runner=fake_runner([b"junk"]),
                    sleeper=NO_SLEEP)
    err = caught.value
    assert "[adb_capture_truncated]" in str(err)
    assert err.attempts == 3
    assert err.byte_count == len(data) - 12
    assert err.tail_hex == (data[:-12])[-16:].hex()
    assert err.transport == "socket"
    assert sock.calls == 2


def test_timeout_is_retryable_then_named_failure():
    sock = FakeSocket([TimeoutError("deadline"), TimeoutError("deadline")])
    with pytest.raises(AdbCaptureError, match="adb_capture_truncated"):
        capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                    subprocess_runner=fake_runner(
                        [subprocess.TimeoutExpired("adb", 15)]),
                    sleeper=NO_SLEEP)


def test_socket_early_eof_never_returns_partial():
    data = png_bytes()
    sock = FakeSocket([data[:100], data])
    result = capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                         subprocess_runner=fake_runner([data[:100]]),
                         sleeper=NO_SLEEP)
    assert result == data


def test_offline_classified_error_preserved_with_code(monkeypatch):
    monkeypatch.setattr(adb_transport, "reconnect_adb", lambda *a, **k: None)
    sock = FakeSocket([RuntimeError("device offline"),
                       RuntimeError("device offline")])
    with pytest.raises(RuntimeError, match=r"\[adb_device_offline\]"):
        capture_png("adb", "127.0.0.1:5555", socket_client=sock,
                    subprocess_runner=fake_runner([(1, b"", b"device offline")]),
                    sleeper=NO_SLEEP)


def test_same_serial_serialized_different_serials_parallel():
    data = png_bytes()
    active = {"now": 0, "peak_same": 0}
    guard = threading.Lock()

    class SlowSocket:
        def execute(self, serial, command, timeout=None):
            with guard:
                active["now"] += 1
                active["peak_same"] = max(active["peak_same"], active["now"])
            time.sleep(0.05)
            with guard:
                active["now"] -= 1
            return data

    def run(serial):
        capture_png("adb", serial, socket_client=SlowSocket(),
                    subprocess_runner=fake_runner([]), sleeper=NO_SLEEP)

    threads = [threading.Thread(target=run, args=("127.0.0.1:5555",))
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert active["peak_same"] == 1

    active["peak_same"] = 0
    threads = [threading.Thread(target=run, args=(f"127.0.0.1:{5600 + i}",))
               for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert active["peak_same"] > 1


def test_inspect_live_frame_never_decode_fails_from_capture_result(tmp_path):
    from app.auto_harvester import AutoHarvester
    harvester = AutoHarvester(tmp_path)
    data = png_bytes((320, 180))
    captured = capture_png("adb", "127.0.0.1:5555",
                           socket_client=FakeSocket([data[:60], data]),
                           subprocess_runner=fake_runner([data[:60]]),
                           sleeper=NO_SLEEP)
    result = harvester.inspect_live_frame("slot-1", captured)
    assert isinstance(result, dict)
