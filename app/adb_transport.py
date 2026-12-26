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
        serial = canonical_adb_serial(serial)
        result = subprocess.run([self.adb_path, "-s", serial, *command],
                                capture_output=True, timeout=timeout, check=False)
        if result.returncode and _is_device_gone(result.stderr or result.stdout):
            # The shared ADB server was restarted (e.g. a second adb
            # binary with a different server version killed it), which
            # drops TCP transports.  Reconnect the canonical serial
            # once and retry the exact command; never guess a device.
            try:
                subprocess.run([self.adb_path, "connect", serial],
                               capture_output=True, timeout=timeout, check=False)
                result = subprocess.run(
                    [self.adb_path, "-s", serial, *command],
                    capture_output=True, timeout=timeout, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
        return result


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


def _is_device_gone(output) -> bool:
    text = output.decode("utf-8", "replace") if isinstance(output, bytes) else str(output or "")
    return bool(re.search(
        r"device .*not found|device offline|no devices/emulators found|"
        r"adb server version .*doesn't match", text, re.IGNORECASE))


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
    server and client versions match, then re-connect the TCP alias; the
    emulator-form canonical is rediscovered by the new server on its own.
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
