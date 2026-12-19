"""ADB server socket transport. One service socket per command, no adb subprocess per action.

ADB's host protocol binds a selected device to a single service on a socket; shell/exec
services are one-shot streams. The client object is persistent and reuses the configured
ADB server endpoint, while each command gets a correctly scoped service socket.
"""
from __future__ import annotations
import socket
import subprocess
import threading

class ADBSocketClient:
    def __init__(self, host="127.0.0.1", port=5037, timeout=5.0, adb_path="adb"):
        self.host, self.port, self.timeout, self.adb_path = host, int(port), float(timeout), adb_path
        self._lock = threading.RLock()

    @staticmethod
    def _read_exact(sock, size):
        chunks = []
        while size:
            chunk = sock.recv(size)
            if not chunk:
                raise ConnectionError("ADB server closed the socket")
            chunks.append(chunk)
            size -= len(chunk)
        return b"".join(chunks)

    def _service(self, serial, service, timeout=None):
        payload = (f"host:transport:{serial}" if serial else service).encode("utf-8")
        sock = socket.create_connection((self.host, self.port), timeout or self.timeout)
        sock.settimeout(timeout or self.timeout)
        try:
            sock.sendall(f"{len(payload):04x}".encode("ascii") + payload)
            status = self._read_exact(sock, 4)
            if status == b"FAIL":
                length = int(self._read_exact(sock, 4), 16)
                raise RuntimeError(self._read_exact(sock, length).decode("utf-8", "replace"))
            if status != b"OKAY":
                raise ConnectionError("Invalid ADB server response")
            if serial:
                command = service.encode("utf-8")
                sock.sendall(f"{len(command):04x}".encode("ascii") + command)
                status = self._read_exact(sock, 4)
                if status == b"FAIL":
                    length = int(self._read_exact(sock, 4), 16)
                    raise RuntimeError(self._read_exact(sock, length).decode("utf-8", "replace"))
                if status != b"OKAY":
                    raise ConnectionError("Invalid ADB transport response")
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            sock.close()

    def execute(self, serial, command, timeout=None):
        with self._lock:
            service = ("exec:" if command.startswith("screencap ") else "shell:") + command
            return self._service(str(serial), service, timeout)

    def run(self, serial, args, timeout=15):
        command = list(args)
        if command and command[0] in ("exec-out", "shell"):
            shell = " ".join(command[1:])
            try:
                output = self.execute(serial, shell, timeout)
                return subprocess.CompletedProcess(command, 0, output, b"")
            except (OSError, RuntimeError, ConnectionError, ValueError, TimeoutError):
                pass
        return subprocess.run([self.adb_path, "-s", str(serial), *command],
                              capture_output=True, timeout=timeout, check=False)


_CLIENTS = {}
_CLIENTS_LOCK = threading.RLock()

def run_adb_command(adb_path, serial, args, timeout=8):
    """Route shell actions through a cached ADB-server client, falling back safely."""
    key = (str(adb_path), str(serial))
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = ADBSocketClient(adb_path=str(adb_path), timeout=float(timeout))
            _CLIENTS[key] = client
    return client.run(str(serial), list(args), timeout=timeout)
