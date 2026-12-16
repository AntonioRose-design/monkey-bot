"""Cross-platform MonkeyBot host telemetry and heartbeat agent.

The agent discovers and registers its host against the local MonkeyBot API,
stores its per-host credential in the OS keyring (or Windows DPAPI), and
reports bounded host telemetry. No token environment variable or plaintext
.env file is required.
"""
from __future__ import annotations

import argparse
import ctypes
import csv
import io
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts.heartbeat_credentials import CredentialStore, CredentialStoreError
except ModuleNotFoundError:  # Running scripts/instance_heartbeat.py directly.
    from heartbeat_credentials import CredentialStore, CredentialStoreError


AGENT_VERSION = "2.0.0"
DEFAULT_URL = "http://127.0.0.1:8000"
DEFAULT_INTERVAL = 60
DEFAULT_TIMEOUT = 10
PROCESS_MARKERS = {
    "qemu": ("qemu-system", "qemu-system-x86", "qemu-system-x86_64"),
    "ldplayer": ("ldplayer", "dnplayer", "ldconsole"),
    "bluestacks": ("bluestacks", "hd-player", "bstk"),
}


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_URL
    interval_seconds: int = DEFAULT_INTERVAL
    timeout_seconds: int = DEFAULT_TIMEOUT

    @classmethod
    def from_env(cls) -> "Config":
        base = (os.getenv("MONKEY_BOT_URL") or os.getenv("MONKEY_BOT_BASE_URL") or DEFAULT_URL).strip().rstrip("/")
        if not base.startswith(("http://", "https://")) or any(ch.isspace() for ch in base):
            raise ValueError("MonkeyBot URL must be a valid HTTP(S) origin.")
        host = (urllib.parse.urlparse(base).hostname or "").lower()
        if base.startswith("http://") and host not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Remote MonkeyBot endpoints require HTTPS.")
        interval = int(os.getenv("MONKEY_BOT_HEARTBEAT_INTERVAL", str(DEFAULT_INTERVAL)))
        timeout = int(os.getenv("MONKEY_BOT_HEARTBEAT_TIMEOUT", str(DEFAULT_TIMEOUT)))
        if not 15 <= interval <= 3600:
            raise ValueError("Heartbeat interval must be between 15 and 3600 seconds.")
        if not 2 <= timeout <= 60:
            raise ValueError("Heartbeat timeout must be between 2 and 60 seconds.")
        return cls(base, interval, timeout)


def _request_json(url: str, payload: dict[str, Any] | None = None,
                  token: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": f"MonkeyBot-HostHeartbeat/{AGENT_VERSION}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data=data, headers=headers, method="GET" if data is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(1024 * 1024)
    except urllib.error.HTTPError as exc:
        detail = exc.read(4096).decode("utf-8", errors="replace")
        raise RuntimeError(f"MonkeyBot API returned HTTP {exc.code}: {detail[:240]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"MonkeyBot API is unreachable: {exc}") from exc
    try:
        result = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError("MonkeyBot API returned invalid JSON.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("MonkeyBot API returned an unexpected response.")
    return result


def _agent_identity(store: CredentialStore) -> str:
    current = store.get_secret("agent_id")
    if current:
        return current
    identity = str(uuid.uuid4())
    store.set_secret("agent_id", identity)
    return identity


def _memory_snapshot() -> tuple[int | None, int | None]:
    try:
        import psutil  # type: ignore
        memory = psutil.virtual_memory()
        return int(memory.total // (1024 * 1024)), int(memory.used // (1024 * 1024))
    except Exception:
        pass
    if platform.system() == "Linux":
        try:
            values: dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                key, value = line.split(":", 1)
                values[key] = int(value.strip().split()[0]) * 1024
            total = values.get("MemTotal")
            available = values.get("MemAvailable")
            if total is not None and available is not None:
                return total // (1024 * 1024), (total - available) // (1024 * 1024)
        except (OSError, ValueError, IndexError):
            pass
    if platform.system() == "Windows":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            import ctypes
            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                total = int(status.ullTotalPhys)
                used = total - int(status.ullAvailPhys)
                return total // (1024 * 1024), used // (1024 * 1024)
        except Exception:
            pass
    return None, None


def _cpu_percent() -> float | None:
    try:
        import psutil  # type: ignore
        return round(max(0.0, min(100.0, float(psutil.cpu_percent(interval=0.15)))), 1)
    except Exception:
        if hasattr(os, "getloadavg"):
            try:
                load = os.getloadavg()[0]
                return round(max(0.0, min(100.0, load / max(1, os.cpu_count() or 1) * 100)), 1)
            except OSError:
                pass
    return None


def _process_names() -> list[str]:
    try:
        import psutil  # type: ignore
        return [str(process.info.get("name") or "").lower()
                for process in psutil.process_iter(["name"], ad_value="")]
    except Exception:
        pass
    system = platform.system()
    command = ["tasklist", "/FO", "CSV", "/NH"] if system == "Windows" else ["ps", "-axo", "comm"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
        if result.returncode:
            return []
        if system == "Windows":
            return [str(row[0]).lower() for row in csv.reader(io.StringIO(result.stdout)) if row]
        return [line.strip().rsplit("/", 1)[-1].lower() for line in result.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _uptime_seconds() -> int | None:
    try:
        if platform.system() == "Windows":
            import ctypes
            return max(0, int(ctypes.windll.kernel32.GetTickCount64() / 1000))
        if hasattr(time, "CLOCK_BOOTTIME"):
            return max(0, int(time.clock_gettime(time.CLOCK_BOOTTIME)))
        if platform.system() == "Linux":
            return max(0, int(float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        import psutil  # type: ignore
        return max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        return None


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.18) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def collect_telemetry() -> dict[str, Any]:
    names = _process_names()
    counts = {kind: sum(1 for name in names if any(marker in name for marker in markers))
              for kind, markers in PROCESS_MARKERS.items()}
    ram_total, ram_used = _memory_snapshot()
    adb_ports = {str(port): _port_open(port) for port in (5037, 5555, 5556, 5557, 5558, 5559)}
    return {
        "agent_version": AGENT_VERSION,
        "platform": platform.system(),
        "architecture": platform.machine(),
        "hostname": socket.gethostname()[:120],
        "cpu_percent": _cpu_percent(),
        "ram_total_mb": ram_total,
        "ram_used_mb": ram_used,
        "processes": counts,
        "adb_server_healthy": bool(adb_ports.get("5037")),
        "adb_ports": adb_ports,
        "uptime_seconds": _uptime_seconds(),
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def _bootstrap(config: Config, store: CredentialStore) -> tuple[str, str]:
    host_id, token = store.get_secret("host_id"), store.get_secret("host_token")
    if host_id and token:
        return host_id, token
    machine_id = _agent_identity(store)
    payload = {
        "machine_fingerprint": machine_id,
        "name": socket.gethostname()[:100] or "MonkeyBot Host",
        "platform": platform.system(),
        "architecture": platform.machine(),
        "agent_version": AGENT_VERSION,
    }
    result = _request_json(config.base_url + "/api/heartbeat/agent/auto-register",
                           payload, timeout=config.timeout_seconds)
    host_id = str(result.get("host_id") or "")
    token = str(result.get("heartbeat_token") or "")
    if not host_id or not token:
        raise RuntimeError("MonkeyBot local auto-registration did not return a host credential.")
    store.set_secret("host_id", host_id)
    store.set_secret("host_token", token)
    return host_id, token


def send_heartbeat(config: Config | None = None, store: CredentialStore | None = None) -> dict[str, Any]:
    config = config or Config.from_env()
    store = store or CredentialStore()
    host_id, token = _bootstrap(config, store)
    payload = collect_telemetry()
    try:
        result = _request_json(
            f"{config.base_url}/api/hosts/{host_id}/heartbeat",
            payload, token=token, timeout=config.timeout_seconds
        )
    except RuntimeError as exc:
        if "HTTP 401" not in str(exc) and "HTTP 404" not in str(exc):
            raise
        store.delete_secret("host_id")
        store.delete_secret("host_token")
        host_id, token = _bootstrap(config, store)
        result = _request_json(
            f"{config.base_url}/api/hosts/{host_id}/heartbeat",
            payload, token=token, timeout=config.timeout_seconds
        )
    return {"success": True, "host_id": host_id, "telemetry": payload, "server": result}


def _install_windows_task() -> None:
    script = str(Path(__file__).resolve())
    command = f'"{sys.executable}" "{script}"'
    result = subprocess.run(
        ["schtasks", "/Create", "/TN", "MonkeyBot Host Heartbeat",
         "/SC", "ONLOGON", "/RL", "LIMITED", "/TR", command, "/F"],
        capture_output=True, text=True, timeout=30, check=False
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "Could not register the Windows Scheduled Task.")[-500:])
    started = subprocess.run(["schtasks", "/Run", "/TN", "MonkeyBot Host Heartbeat"],
                             capture_output=True, text=True, timeout=20, check=False)
    if started.returncode:
        raise RuntimeError((started.stderr or started.stdout or "Could not start the Windows Scheduled Task.")[-500:])


def _install_systemd_user() -> None:
    home = Path.home()
    directory = home / ".config" / "systemd" / "user"
    directory.mkdir(parents=True, exist_ok=True)
    unit = directory / "monkeybot-host-heartbeat.service"
    unit.write_text(
        "[Unit]\nDescription=MonkeyBot Host Heartbeat Agent\nAfter=network-online.target\nWants=network-online.target\n\n"
        "[Service]\nType=simple\nExecStart=" + json.dumps(sys.executable) + " " + json.dumps(str(Path(__file__).resolve())) + "\n"
        "Restart=always\nRestartSec=10\nNoNewPrivileges=true\nPrivateTmp=true\nUMask=0077\n\n"
        "[Install]\nWantedBy=default.target\n",
        encoding="utf-8"
    )
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=20)
    subprocess.run(["systemctl", "--user", "enable", "--now", "monkeybot-host-heartbeat.service"], check=True, timeout=30)


def _install_launch_agent() -> None:
    import plistlib
    directory = Path.home() / "Library" / "LaunchAgents"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "com.monkeybot.host-heartbeat.plist"
    payload = {
        "Label": "com.monkeybot.host-heartbeat",
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve())],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": str(Path.home() / "Library/Logs/monkeybot-heartbeat.log"),
        "StandardErrorPath": str(Path.home() / "Library/Logs/monkeybot-heartbeat-error.log"),
    }
    target.write_bytes(plistlib.dumps(payload))
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(target)], check=False, timeout=20)


def install_service() -> dict[str, str]:
    system = platform.system()
    if system == "Windows":
        _install_windows_task()
        return {"platform": system, "service": "Task Scheduler", "name": "MonkeyBot Host Heartbeat"}
    if system == "Linux":
        _install_systemd_user()
        return {"platform": system, "service": "systemd --user", "name": "monkeybot-host-heartbeat.service"}
    if system == "Darwin":
        _install_launch_agent()
        return {"platform": system, "service": "launchd", "name": "com.monkeybot.host-heartbeat"}
    raise RuntimeError(f"Host heartbeat service registration is unsupported on {system}.")


def run_forever(config: Config | None = None) -> None:
    config = config or Config.from_env()
    store = CredentialStore()
    while True:
        try:
            result = send_heartbeat(config, store)
            print(json.dumps({"success": True, "host_id": result["host_id"],
                              "observed_at": result["telemetry"]["observed_at"]}), flush=True)
        except Exception as exc:
            print(json.dumps({"success": False, "error": str(exc)[:300]}), file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MonkeyBot cross-platform host heartbeat agent")
    parser.add_argument("--once", action="store_true", help="send one heartbeat and exit")
    parser.add_argument("--install-service", action="store_true", help="register a per-user background service")
    args = parser.parse_args(argv)
    try:
        config = Config.from_env()
        if args.install_service:
            print(json.dumps(install_service(), indent=2))
            return 0
        if args.once:
            print(json.dumps(send_heartbeat(config), indent=2))
            return 0
        run_forever(config)
        return 0
    except (ValueError, CredentialStoreError, RuntimeError, OSError) as exc:
        print(json.dumps({"success": False, "error": str(exc)[:500]}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
