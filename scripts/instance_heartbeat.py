"""Cross-platform MonkeyBot host heartbeat and local service bootstrap.

Credentials are stored only in the operating-system credential vault (via keyring).
The agent reports host telemetry and never interacts with Ant Legion game accounts.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess



def _run_hidden(*popenargs, **kwargs):
    """Run host/ADB probes without flashing a Windows console window."""
    if os.name == "nt":
        kwargs["creationflags"] = (
            int(kwargs.get("creationflags", 0) or 0)
            | int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        )
        startupinfo = kwargs.get("startupinfo") or subprocess.STARTUPINFO()
        startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 1))
        startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
        kwargs["startupinfo"] = startupinfo
    return subprocess.run(*popenargs, **kwargs)
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

SERVICE_NAME = "MonkeyBot Host Heartbeat"
DEFAULT_URL = "http://127.0.0.1:8000"


def _secure_keyring():
    """Return an OS vault backend and reject known plaintext or null fallback backends."""
    import keyring
    backend = keyring.get_keyring()
    backend_type = type(backend)
    identity = (backend_type.__module__ + "." + backend_type.__name__).casefold()
    priority = float(getattr(backend, "priority", 0) or 0)
    if (
        priority <= 0
        or "keyrings.alt" in identity
        or "plaintext" in identity
        or "nullkeyring" in identity
        or ".fail." in identity
    ):
        raise RuntimeError("The selected keyring backend is not an encrypted OS credential vault.")
    return keyring


def secure_store_get(key: str) -> str:
    """Read a secret from the operating-system credential vault; never read a plaintext fallback."""
    try:
        keyring = _secure_keyring()
        return str(keyring.get_password(SERVICE_NAME, key) or "").strip()
    except Exception:
        return ""


def secure_store_set(key: str, value: str) -> None:
    """Persist a secret through Windows Credential Manager, macOS Keychain or Secret Service."""
    if not str(value or "").strip():
        raise ValueError("Refusing to store an empty credential.")
    try:
        keyring = _secure_keyring()
        keyring.set_password(SERVICE_NAME, key, str(value))
        if keyring.get_password(SERVICE_NAME, key) != str(value):
            raise RuntimeError("The operating-system credential vault did not verify the stored secret.")
    except Exception as exc:
        raise RuntimeError(
            "Secure credential storage is unavailable or the selected backend is not an encrypted OS vault. "
            "Configure Windows Credential Manager, macOS Keychain or Linux Secret Service; MonkeyBot will not "
            "write heartbeat tokens to plaintext files or environment files."
        ) from exc


def _request_json(url: str, token: str, payload: dict | None = None, timeout: int = 10) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urlopen(request, timeout=timeout) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"MonkeyBot returned HTTP {response.status}.")
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError("MonkeyBot returned an invalid JSON response.")
    return value


def _safe_process_inventory() -> dict:
    names: list[str] = []
    if shutil.which("powershell.exe") or os.name == "nt":
        try:
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                       "Get-Process | Select-Object -ExpandProperty ProcessName"]
            result = _run_hidden(command, capture_output=True, text=True, timeout=8, check=False)
            names = [line.strip().lower() for line in result.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.TimeoutExpired):
            names = []
    else:
        try:
            result = _run_hidden(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=8, check=False)
            names = [Path(line.strip()).name.lower() for line in result.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.TimeoutExpired):
            names = []
    return {
        "qemu_processes": sum(1 for name in names if "qemu-system" in name or name.startswith("qemu")),
        "ldplayer_processes": sum(1 for name in names if "ldplayer" in name or name in {"dnplayer", "ldconsole"}),
        "process_inventory_available": bool(names),
    }


def _adb_status() -> dict:
    adb = os.environ.get("MONKEY_BOT_ADB") or shutil.which("adb")
    if not adb:
        return {"adb_available": False, "adb_online_devices": 0, "adb_port_5555_healthy": False}
    try:
        result = _run_hidden([adb, "devices"], capture_output=True, text=True, timeout=8, check=False)
        devices = [line for line in result.stdout.splitlines()[1:] if "\tdevice" in line]
        return {
            "adb_available": result.returncode == 0,
            "adb_online_devices": len(devices),
            "adb_port_5555_healthy": any(line.startswith("127.0.0.1:5555") or line.startswith("localhost:5555") for line in devices),
        }
    except (OSError, subprocess.TimeoutExpired):
        return {"adb_available": False, "adb_online_devices": 0, "adb_port_5555_healthy": False}


def collect_host_telemetry() -> dict:
    """Collect bounded CPU/RAM/process/ADB/uptime telemetry without shell secrets."""
    cpu = ram_total = ram_used = uptime = None
    try:
        import psutil
        cpu = round(float(psutil.cpu_percent(interval=0.1)), 1)
        memory = psutil.virtual_memory()
        ram_total = int(memory.total // (1024 * 1024))
        ram_used = int(memory.used // (1024 * 1024))
        uptime = max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        if Path("/proc/meminfo").is_file():
            try:
                values = {}
                for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                    name, raw = line.split(":", 1)
                    values[name] = int(raw.strip().split()[0])
                ram_total = values.get("MemTotal", 0) // 1024
                ram_used = max(0, (values.get("MemTotal", 0) - values.get("MemAvailable", 0)) // 1024)
                uptime = int(float(Path("/proc/uptime").read_text().split()[0]))
            except (OSError, ValueError, IndexError):
                pass
    payload = {
        "platform": platform.system(),
        "architecture": platform.machine(),
        "cpu_percent": cpu,
        "ram_total_mb": ram_total,
        "ram_used_mb": ram_used,
        "uptime_seconds": uptime,
        **_safe_process_inventory(),
        **_adb_status(),
        "agent_version": "2.0",
        "recorded_at": int(time.time()),
    }
    return payload


@dataclass(frozen=True)
class Config:
    base_url: str
    instance_id: str
    token: str
    interval_seconds: int = 60
    timeout_seconds: int = 10
    admin_token: str = ""

    @classmethod
    def from_env(cls, *, base_url_override: str = "", instance_id_override: str = "") -> "Config":
        base_url = str(base_url_override or os.environ.get("MONKEY_BOT_URL", DEFAULT_URL)).strip().rstrip("/")
        instance_id = str(instance_id_override or os.environ.get("MONKEY_BOT_INSTANCE_ID", "")).strip()
        token = os.environ.get("MONKEY_BOT_HEARTBEAT_TOKEN", "").strip()
        admin_token = os.environ.get("MONKEY_BOT_API_TOKEN", "").strip()
        if instance_id and not token:
            token = secure_store_get(f"heartbeat:{instance_id}")
        if not token and not admin_token:
            admin_token = secure_store_get("desktop-api-token")
        if not base_url or not instance_id or not (token or admin_token):
            raise ValueError(
                "Set MONKEY_BOT_URL, MONKEY_BOT_INSTANCE_ID and provide an enrolled heartbeat credential or "
                "a local MONKEY_BOT_API_TOKEN for one-time auto-registration."
            )
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MONKEY_BOT_URL must be an absolute HTTP(S) URL.")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS except for local loopback testing.")
        try:
            interval = int(os.environ.get("MONKEY_BOT_HEARTBEAT_INTERVAL", "60"))
            timeout = int(os.environ.get("MONKEY_BOT_HEARTBEAT_TIMEOUT", "10"))
        except ValueError as exc:
            raise ValueError("Heartbeat interval and timeout must be integers.") from exc
        if not 15 <= interval <= 3600:
            raise ValueError("Heartbeat interval must be between 15 and 3600 seconds.")
        if not 1 <= timeout <= 60:
            raise ValueError("Heartbeat timeout must be between 1 and 60 seconds.")
        return cls(base_url, instance_id, token, interval, timeout, admin_token)


def auto_register(config: Config) -> Config:
    """Enroll this instance using the already-authenticated local desktop API token."""
    if config.token:
        return config
    if not config.admin_token:
        raise RuntimeError("No enrolled heartbeat credential or local desktop API token is available.")
    url = f"{config.base_url}/api/instances/{quote(config.instance_id, safe='')}/heartbeat/auto-register"
    result = _request_json(url, config.admin_token, {"agent": "host", "version": "2.0"}, config.timeout_seconds)
    token = str(result.get("heartbeat_token") or "").strip()
    if not token:
        raise RuntimeError("MonkeyBot did not return an instance heartbeat credential.")
    secure_store_set(f"heartbeat:{config.instance_id}", token)
    return Config(config.base_url, config.instance_id, token, config.interval_seconds, config.timeout_seconds, config.admin_token)


def send_heartbeat(config: Config) -> dict:
    telemetry = collect_host_telemetry()
    url = f"{config.base_url}/api/instances/{quote(config.instance_id, safe='')}/heartbeat"
    return _request_json(url, config.token, telemetry, config.timeout_seconds)


def run_once(config: Config) -> dict:
    enrolled = auto_register(config)
    result = send_heartbeat(enrolled)
    print(f"Host heartbeat accepted for {result.get('id', enrolled.instance_id)}.", flush=True)
    return result


def install_service(
    config: Config, *,
    service_name: str = SERVICE_NAME,
    script_path: str | Path | None = None,
    extra_args: list[str] | None = None,
) -> str:
    """Register and start a per-user service without placing any bearer credential in its definition."""
    python = str(Path(sys.executable).resolve())
    entry = str(Path(script_path or __file__).resolve())
    working_directory = str(Path(entry).resolve().parents[1])
    service_args = [
        python, entry, "--base-url", config.base_url, "--instance-id", config.instance_id,
        *(str(arg) for arg in (extra_args or [])),
    ]
    import shlex
    command = subprocess.list2cmdline(service_args) if os.name == "nt" else shlex.join(service_args)
    slug = re.sub(r"[^a-z0-9]+", "-", service_name.lower()).strip("-")
    if os.name == "nt":
        result = _run_hidden(
            ["schtasks.exe", "/Create", "/TN", service_name, "/SC", "ONLOGON",
             "/TR", command, "/F", "/RL", "LIMITED"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or "Task Scheduler registration failed")[-500:])
        started = _run_hidden(
            ["schtasks.exe", "/Run", "/TN", service_name],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if started.returncode:
            raise RuntimeError((started.stderr or started.stdout or "Task Scheduler could not start the new service")[-500:])
        return "windows-task-scheduler"
    if platform.system() == "Darwin":
        label = "com.monkeybot." + slug
        launch_agents = Path.home() / "Library" / "LaunchAgents"
        launch_agents.mkdir(parents=True, exist_ok=True)
        log_dir = Path.home() / "Library" / "Logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        plist = launch_agents / (label + ".plist")
        payload = {
            "Label": label,
            "ProgramArguments": service_args,
            "WorkingDirectory": working_directory,
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardOutPath": str(Path.home() / "Library" / "Logs" / (slug + ".log")),
            "StandardErrorPath": str(Path.home() / "Library" / "Logs" / (slug + ".err.log")),
        }
        import plistlib
        plist.write_bytes(plistlib.dumps(payload))
        loaded = _run_hidden(
            ["launchctl", "load", "-w", str(plist)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if loaded.returncode:
            raise RuntimeError((loaded.stderr or loaded.stdout or "launchd could not load the agent")[-500:])
        return "macos-launch-agent"
    service_dir = Path.home() / ".config" / "systemd" / "user"
    service_dir.mkdir(parents=True, exist_ok=True)
    unit_name = slug + ".service"
    unit = service_dir / unit_name
    description = service_name.replace("\\n", " ")[:100]
    unit.write_text(
        "[Unit]\nDescription=" + description + "\nAfter=network-online.target\n"
        "[Service]\nType=simple\nWorkingDirectory=" + working_directory + "\nExecStart=" + command + "\nRestart=always\nRestartSec=15\n"
        "[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    _run_hidden(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=20, check=False)
    enabled = _run_hidden(
        ["systemctl", "--user", "enable", "--now", unit_name],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if enabled.returncode:
        raise RuntimeError((enabled.stderr or enabled.stdout or "systemd user service registration failed")[-500:])
    return "systemd-user"


def run(config: Config) -> None:
    while True:
        try:
            config = auto_register(config)
            result = send_heartbeat(config)
            print(f"Heartbeat accepted for instance {result.get('id', config.instance_id)}.", flush=True)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            status = getattr(exc, "code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            print(f"Heartbeat failed ({detail}); will retry.", file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="send one check-in and exit")
    parser.add_argument("--base-url", default="", help="MonkeyBot endpoint (non-secret)")
    parser.add_argument("--instance-id", default="", help="registered instance ID (non-secret)")
    parser.add_argument("--install-service", action="store_true", help="register a background OS service")
    parser.add_argument("--register-only", action="store_true", help="enroll and securely store the heartbeat token")
    args = parser.parse_args()
    try:
        config = Config.from_env(base_url_override=args.base_url, instance_id_override=args.instance_id)
        if config.admin_token:
            secure_store_set("desktop-api-token", config.admin_token)
        config = auto_register(config)
        if config.token and not config.admin_token:
            secure_store_set(f"heartbeat:{config.instance_id}", config.token)
        if args.register_only:
            print(f"Heartbeat credential registered securely for {config.instance_id}.")
            return 0
        if args.install_service:
            service = install_service(config)
            print(f"Host heartbeat service registered: {service}.")
            return 0
        if args.once:
            send_heartbeat(config)
            print(f"Host heartbeat accepted for {config.instance_id}.")
            return 0
        run(config)
    except (ValueError, RuntimeError) as exc:
        print(f"Heartbeat agent error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
