"""ADB server socket transport. One service socket per command, no adb subprocess per action.

ADB's host protocol binds a selected device to a single service on a socket; shell/exec
services are one-shot streams. The client object is persistent and reuses the configured
ADB server endpoint, while each command gets a correctly scoped service socket.

Serial stability (Beard, 2026-12-25): every command is rewritten to the
registered canonical serial for its instance (see app.adb_stability), input
commands verify identity before anything is sent, and device-not-found /
device-offline / ADB server version-mismatch failures reconnect with bounded
backoff and retry -- those errors prove the command never reached the device.
Exhausted retries surface a named ``[adb_*]`` failure code.
"""
from __future__ import annotations
import re
import socket
import subprocess
import threading
import time

class ADBSocketClient:
    def __init__(self, host="127.0.0.1", port=5037, timeout=5.0, adb_path="adb"):
        self.host, self.port, self.timeout, self.adb_path = host, int(port), float(timeout), adb_path
        self._lock = threading.RLock()

    @staticmethod
    def _read_exact(sock, size, deadline_at=None):
        chunks = []
        while size:
            if deadline_at is not None:
                remaining = deadline_at - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "ADB socket read exceeded its total deadline")
                sock.settimeout(remaining)
            chunk = sock.recv(size)
            if not chunk:
                raise ConnectionError("ADB server closed the socket")
            chunks.append(chunk)
            size -= len(chunk)
        return b"".join(chunks)

    def _service(self, serial, service, timeout=None):
        # Total deadline for the whole exchange: a peer that drips one
        # byte per per-recv timeout must not extend the read forever.
        total = float(timeout or self.timeout)
        deadline_at = time.monotonic() + total
        payload = (f"host:transport:{serial}" if serial else service).encode("utf-8")
        sock = socket.create_connection((self.host, self.port), total)
        sock.settimeout(total)
        try:
            sock.sendall(f"{len(payload):04x}".encode("ascii") + payload)
            status = self._read_exact(sock, 4, deadline_at)
            if status == b"FAIL":
                length = int(self._read_exact(sock, 4, deadline_at), 16)
                raise RuntimeError(self._read_exact(sock, length, deadline_at).decode("utf-8", "replace"))
            if status != b"OKAY":
                raise ConnectionError("Invalid ADB server response")
            if serial:
                command = service.encode("utf-8")
                sock.sendall(f"{len(command):04x}".encode("ascii") + command)
                status = self._read_exact(sock, 4, deadline_at)
                if status == b"FAIL":
                    length = int(self._read_exact(sock, 4, deadline_at), 16)
                    raise RuntimeError(self._read_exact(sock, length, deadline_at).decode("utf-8", "replace"))
                if status != b"OKAY":
                    raise ConnectionError("Invalid ADB transport response")
            chunks = []
            while True:
                remaining = deadline_at - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "ADB socket read exceeded its total deadline")
                sock.settimeout(remaining)
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            sock.close()

    def execute(self, serial, command, timeout=None):
        serial = canonical_adb_serial(serial)
        with self._lock:
            service = ("exec:" if command.startswith("screencap ") else "shell:") + command
            return self._service(str(serial), service, timeout)

    def run(self, serial, args, timeout=15):
        serial = canonical_adb_serial(serial)
        command = list(args)
        if command and command[0] in ("exec-out", "shell"):
            shell = " ".join(command[1:])
            try:
                output = self.execute(serial, shell, timeout)
                return subprocess.CompletedProcess(command, 0, output, b"")
            except (OSError, RuntimeError, ConnectionError, ValueError, TimeoutError):
                pass
        # Single attempt here: reconnect/backoff retry lives only in
        # run_adb_command (clean replacement of the old reconnect-once
        # layer, so retries are bounded by one schedule, not two).
        return subprocess.run([self.adb_path, "-s", serial, *command],
                              capture_output=True, timeout=timeout, check=False)


def canonical_adb_serial(serial):
    """One canonical serial per guest: emulator-5558 == 127.0.0.1:5559.

    LDPlayer exposes the same guest under a console serial
    (emulator-<even>) and a TCP serial (127.0.0.1:<even+1>).  Callers
    resolving at different moments picked different forms, so logs,
    caches and device checks flip-flopped and mid-routine commands hit
    "device not found" for a guest that was running.  Every execution
    path normalizes to the TCP form, which can also be reconnected
    with `adb connect` after a server restart.
    """
    text = str(serial).strip()
    match = re.fullmatch(r"emulator-(\d{1,5})", text)
    if match:
        return f"127.0.0.1:{int(match.group(1)) + 1}"
    match = re.fullmatch(r"localhost:(\d{1,5})", text, re.IGNORECASE)
    if match:
        return f"127.0.0.1:{int(match.group(1))}"
    return text



PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_IEND_TRAILER = b"\x00\x00\x00\x00IEND\xaeB`\x82"
ADB_CAPTURE_TRUNCATED = "adb_capture_truncated"
_CAPTURE_LOCKS = {}
_CAPTURE_STATE = {}
_CAPTURE_LOCKS_GUARD = threading.RLock()


class CaptureDeferred(RuntimeError):
    """Preview capture deferred: a routine owns this serial right now.

    The live preview refreshed every 400ms on the same per-serial lock
    as routine captures, so preview and routine queued behind each
    other and every routine action dragged (Beard live 2027-01-02).
    Preview is expendable; routine proof is not. A preview capture
    that would contend with a waiting/active routine capture defers
    immediately instead of queueing ahead of it.
    """

    code = "preview_deferred_routine_running"


def _capture_state_for(serial):
    with _CAPTURE_LOCKS_GUARD:
        state = _CAPTURE_STATE.get(serial)
        if state is None:
            state = {"routine_waiting": 0, "routine_active": 0,
                     "preview_active": 0}
            _CAPTURE_STATE[serial] = state
        return state


def capture_priority_state(serial):
    """Snapshot of per-serial capture contention (tests/monitor)."""
    with _CAPTURE_LOCKS_GUARD:
        return dict(_capture_state_for(canonical_adb_serial(serial)))

_CAPTURE_BACKOFF_SECONDS = (0.25, 0.5)


class AdbCaptureError(RuntimeError):
    """Named, evidenced screen-capture failure (fail closed, no blind taps)."""

    def __init__(self, message, *, code=ADB_CAPTURE_TRUNCATED, byte_count=0,
                 tail_hex="", transport="", attempts=0):
        super().__init__(message)
        self.code = code
        self.byte_count = byte_count
        self.tail_hex = tail_hex
        self.transport = transport
        self.attempts = attempts


def validate_png_bytes(data):
    """Return data only if it is a complete, fully decodable PNG.

    Header-only checks let truncated ADB streams through to PIL load()
    deep inside routines, where they died as generic decode errors.
    Completeness is proven here: signature + IEND trailer + full decode
    with truncated-image loading never enabled.
    """
    raw = bytes(data or b"")
    if not raw.startswith(PNG_SIGNATURE):
        raise ValueError("missing PNG signature")
    if not raw.endswith(PNG_IEND_TRAILER):
        raise ValueError("missing PNG IEND trailer (truncated stream)")
    import io
    from PIL import Image, ImageFile
    previous = ImageFile.LOAD_TRUNCATED_IMAGES
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except Exception as exc:
        raise ValueError(f"PNG decode failed: {exc}") from exc
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous
    return raw


def _capture_lock_for(serial):
    with _CAPTURE_LOCKS_GUARD:
        lock = _CAPTURE_LOCKS.get(serial)
        if lock is None:
            lock = threading.RLock()
            _CAPTURE_LOCKS[serial] = lock
        return lock


def capture_png(adb_path, serial, timeout=15, *, attempts=3,
                socket_client=None, subprocess_runner=None, sleeper=None,
                priority="routine"):
    """The one ADB screen-capture path for every caller (Beard, 2026-12-26).

    A partial/empty socket stream used to be returned as success and die
    later as a generic decode error, poisoning routine after routine.
    Now: one screencap in flight per guest (per-serial lock), bounded
    retries alternating socket -> subprocess exec-out, completeness
    validated inside the retry loop, device-not-found/offline/version
    mismatch reconnects, and exhaustion raises the named
    [adb_capture_truncated] failure with byte-count/tail/transport
    evidence instead of returning partial bytes.
    """
    canonical = canonical_adb_serial(serial)
    sleep = sleeper or time.sleep
    total_attempts = max(1, int(attempts))
    is_preview = str(priority or "routine").casefold() == "preview"
    state = _capture_state_for(canonical)
    with _CAPTURE_LOCKS_GUARD:
        if is_preview and (state["routine_waiting"] or state["routine_active"]):
            raise CaptureDeferred(
                "[preview_deferred_routine_running] Live preview paused "
                "for this slot while a routine capture owns the serial; "
                "the last frame stays on screen.")
        if is_preview:
            state["preview_active"] += 1
        else:
            state["routine_waiting"] += 1
    try:
        return _capture_png_locked(
            adb_path, canonical, timeout=timeout, attempts=total_attempts,
            socket_client=socket_client,
            subprocess_runner=subprocess_runner, sleep=sleep,
            state=state, is_preview=is_preview)
    finally:
        with _CAPTURE_LOCKS_GUARD:
            if is_preview:
                state["preview_active"] = max(0, state["preview_active"] - 1)


def _capture_png_locked(adb_path, canonical, *, timeout, attempts,
                        socket_client, subprocess_runner, sleep,
                        state, is_preview):
    total_attempts = attempts
    with _capture_lock_for(canonical):
        if not is_preview:
            with _CAPTURE_LOCKS_GUARD:
                state["routine_waiting"] = max(
                    0, state["routine_waiting"] - 1)
                state["routine_active"] += 1
        try:
            return _capture_png_attempts(
                adb_path, canonical, timeout=timeout,
                total_attempts=total_attempts,
                socket_client=socket_client,
                subprocess_runner=subprocess_runner, sleep=sleep)
        finally:
            if not is_preview:
                with _CAPTURE_LOCKS_GUARD:
                    state["routine_active"] = max(
                        0, state["routine_active"] - 1)


def _capture_png_attempts(adb_path, canonical, *, timeout, total_attempts,
                          socket_client, subprocess_runner, sleep):
    from .adb_stability import (
        ADB_SERVER_VERSION_MISMATCH, RETRYABLE_CODES, classify_adb_error,
    )
    if True:
        last_detail = "no capture attempt ran"
        last_bytes = b""
        last_transport = ""
        last_classified = None
        server_restarted = False
        for attempt in range(total_attempts):
            transport = "socket" if attempt % 2 == 0 else "subprocess"
            last_transport = transport
            data = b""
            detail = ""
            try:
                if transport == "socket":
                    client = socket_client or ADBSocketClient(
                        adb_path=str(adb_path), timeout=float(timeout))
                    data = client.execute(canonical, "screencap -p",
                                          timeout=timeout) or b""
                else:
                    if subprocess_runner is None:
                        from .process_utils import run_hidden
                        runner = run_hidden
                    else:
                        runner = subprocess_runner
                    result = runner(
                        [str(adb_path), "-s", canonical,
                         "exec-out", "screencap", "-p"],
                        capture_output=True, timeout=timeout, check=False)
                    data = result.stdout or b""
                    if getattr(result, "returncode", 0) != 0:
                        stderr = result.stderr or b""
                        detail = (stderr.decode("utf-8", "replace")
                                  if isinstance(stderr, bytes)
                                  else str(stderr)).strip()
                        raise RuntimeError(
                            detail or "ADB screencap exited non-zero")
                return validate_png_bytes(data)
            except Exception as exc:  # transport, timeout, or validation
                last_bytes = bytes(data or b"")
                detail = detail or str(exc).strip() or exc.__class__.__name__
                if isinstance(exc, ValueError) and last_bytes:
                    detail = f"invalid PNG ({exc})"
                last_detail = detail
                code = classify_adb_error(detail)
                if code in RETRYABLE_CODES:
                    last_classified = (code, detail)
                    if attempt < total_attempts - 1:
                        restart = (code == ADB_SERVER_VERSION_MISMATCH
                                   and not server_restarted)
                        server_restarted = server_restarted or restart
                        reconnect_adb(str(adb_path), canonical, code,
                                      restart_server=restart)
                if attempt < total_attempts - 1:
                    sleep(_CAPTURE_BACKOFF_SECONDS[
                        min(attempt, len(_CAPTURE_BACKOFF_SECONDS) - 1)])
        if last_classified is not None:
            code, detail = last_classified
            raise RuntimeError(f"[{code}] {detail[:300]}")
        tail_hex = last_bytes[-16:].hex()
        raise AdbCaptureError(
            f"[{ADB_CAPTURE_TRUNCATED}] ADB screen capture returned no "
            f"complete PNG after {total_attempts} attempts "
            f"(bytes={len(last_bytes)} tail={tail_hex or 'none'} "
            f"transport={last_transport}): {last_detail[:200]}",
            byte_count=len(last_bytes), tail_hex=tail_hex,
            transport=last_transport, attempts=total_attempts)


_CLIENTS = {}
_MAX_CACHED_CLIENTS = 64
_CLIENTS_LOCK = threading.RLock()


def _is_input_command(args) -> bool:
    command = [str(part) for part in args]
    return len(command) >= 2 and command[0] == "shell" and command[1] == "input"


def _result_text(result) -> str:
    parts = []
    for value in (getattr(result, "stderr", ""), getattr(result, "stdout", "")):
        if isinstance(value, bytes):
            parts.append(value.decode("utf-8", "replace"))
        elif value:
            parts.append(str(value))
    return "\n".join(parts)


def _adb_host_command(adb_path, args, timeout=5):
    """One host-side adb command (connect/disconnect/server restart)."""
    from .process_utils import run_hidden
    try:
        return run_hidden(
            [str(adb_path), *[str(part) for part in args]],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def reconnect_adb(adb_path, serial, code, *, restart_server=False):
    """Reconnect one instance after a retryable ADB failure.

    Version mismatch: restart the server once with this same adb binary so
    server and client versions match, then re-connect the TCP canonical
    serial (the one canonical form; the emulator alias is never driven).
    Not-found/offline: drop any stale TCP connect state and reconnect the
    alias for the registered index. Never touches another instance's serial.
    """
    from .adb_stability import (
        ADB_SERVER_VERSION_MISMATCH, ldplayer_aliases, ldplayer_index_for_serial,
        lookup_identity,
    )
    identity = lookup_identity(adb_path, serial)
    index = identity.index if identity is not None else ldplayer_index_for_serial(serial)
    tcp_alias = ldplayer_aliases(index)[1] if index is not None else None
    if code == ADB_SERVER_VERSION_MISMATCH and restart_server:
        _adb_host_command(adb_path, ["kill-server"])
        _adb_host_command(adb_path, ["start-server"])
    if tcp_alias:
        _adb_host_command(adb_path, ["disconnect", tcp_alias])
        _adb_host_command(adb_path, ["connect", tcp_alias])
    elif str(serial).strip():
        # Generic TCP serial: reconnect exactly that endpoint, nothing else.
        _adb_host_command(adb_path, ["disconnect", str(serial).strip()])
        _adb_host_command(adb_path, ["connect", str(serial).strip()])


def run_adb_command(adb_path, serial, args, timeout=8, *,
                    expected_index=None, expected_name=None):
    """Route shell actions through a cached ADB-server client, falling back safely.

    Canonical-serial rewrite + input identity guard + reconnect/retry with
    backoff on device-not-found/offline/server-version-mismatch. A command
    that still fails after reconnects returns with a named ``[adb_*]`` code
    prefixed to stderr; an identity refusal raises AdbStabilityError before
    any input is sent.
    """
    from .adb_stability import (
        ADB_SERVER_VERSION_MISMATCH, RECONNECT_BACKOFF_SECONDS, RETRYABLE_CODES,
        canonical_serial_for, classify_adb_error, verify_input_identity,
    )
    command = list(args)
    if _is_input_command(command):
        canonical = verify_input_identity(
            adb_path, serial,
            expected_index=expected_index, expected_name=expected_name,
        )
    else:
        canonical = canonical_serial_for(adb_path, serial)
    canonical = canonical_adb_serial(canonical)
    key = (str(adb_path), canonical)
    with _CLIENTS_LOCK:
        client = _CLIENTS.pop(key, None)
        if client is None:
            client = ADBSocketClient(adb_path=str(adb_path), timeout=float(timeout))
        _CLIENTS[key] = client  # most-recently-used last
        while len(_CLIENTS) > _MAX_CACHED_CLIENTS:
            _CLIENTS.pop(next(iter(_CLIENTS)))
    result = client.run(canonical, command, timeout=timeout)
    server_restarted = False
    for delay in RECONNECT_BACKOFF_SECONDS:
        if getattr(result, "returncode", 0) == 0:
            return result
        code = classify_adb_error(_result_text(result))
        if code not in RETRYABLE_CODES:
            return result
        restart = code == ADB_SERVER_VERSION_MISMATCH and not server_restarted
        server_restarted = server_restarted or restart
        reconnect_adb(adb_path, canonical, code, restart_server=restart)
        time.sleep(delay)
        result = client.run(canonical, command, timeout=timeout)
    if getattr(result, "returncode", 0) != 0:
        code = classify_adb_error(_result_text(result))
        if code in RETRYABLE_CODES:
            prefix = f"[{code}] "
            stderr = getattr(result, "stderr", b"")
            if isinstance(stderr, bytes):
                if not stderr.startswith(prefix.encode()):
                    result.stderr = prefix.encode() + stderr
            elif not str(stderr or "").startswith(prefix):
                result.stderr = prefix + str(stderr or "")
    return result
