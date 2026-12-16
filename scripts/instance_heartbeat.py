"""Cross-platform MonkeyBot host heartbeat agent.

Configuration metadata is kept in the user's application-data directory.  The
per-instance bearer credential is stored only in an OS-protected secret store.
The agent reports host telemetry and never interacts with game accounts.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

try:
    from scripts.heartbeat_secrets import get_secret, set_secret
except ImportError:
    from heartbeat_secrets import get_secret, set_secret


def config_path(instance_id: str | None = None) -> Path:
    system = platform.system()
    if system == "Windows":
        configured_root = (
            os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
            or os.environ.get("USERPROFILE") or os.environ.get("HOME")
        )
        if configured_root:
            root = Path(configured_root)
        else:
            try:
                root = Path.home() / "AppData" / "Roaming"
            except RuntimeError:
                # CI and service accounts may not have a discoverable profile.
                # This stores only non-secret metadata; bearer tokens stay in DPAPI/keyring.
                root = Path(os.environ.get("TEMP") or os.environ.get("TMP") or Path.cwd()) / "MonkeyBotData"
    elif system == "Darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if instance_id is None:
        filename = "heartbeat-agent.json"
    else:
        safe_id = str(instance_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", safe_id):
            raise ValueError("Instance ID may contain only letters, numbers, underscores, and hyphens.")
        filename = f"heartbeat-agent-{safe_id}.json"
    return root / "MonkeyBot" / filename


def read_saved_config(instance_id: str | None = None) -> dict:
    try:
        payload = json.loads(config_path(instance_id).read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_config(base_url: str, instance_id: str, adb_serial: str | None = None, adb_path: str | None = None) -> None:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("MonkeyBot URL must be an absolute HTTP(S) URL.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote MonkeyBot connections require HTTPS.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(instance_id)):
        raise ValueError("Instance ID may contain only letters, numbers, underscores, and hyphens.")
    if adb_serial is not None and (len(str(adb_serial)) > 160 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", str(adb_serial))):
        raise ValueError("ADB serial is invalid.")
    path = config_path(instance_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = read_saved_config(instance_id)
    saved = {"version": 1, "base_url": base_url.rstrip("/"), "instance_id": instance_id}
    serial = str(adb_serial if adb_serial is not None else previous.get("adb_serial") or "").strip()
    if serial:
        saved["adb_serial"] = serial
    elif adb_serial is not None:
        saved.pop("adb_serial", None)
    resolved_adb = str(adb_path if adb_path is not None else previous.get("adb_path") or "").strip()
    if resolved_adb:
        saved["adb_path"] = resolved_adb
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, indent=2) + "\n",
                         encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, path)


@dataclass(frozen=True)
class Config:
    base_url: str
    instance_id: str
    token: str
    interval_seconds: int = 60
    timeout_seconds: int = 10

    @classmethod
    def from_env(cls, instance_id_override: str | None = None) -> "Config":
        requested_id = str(instance_id_override or os.environ.get("MONKEY_BOT_INSTANCE_ID") or "").strip()
        saved = read_saved_config(requested_id or None)
        base_url = os.environ.get("MONKEY_BOT_URL", str(saved.get("base_url") or "127.0.0.1:8000")).strip().rstrip("/")
        if "://" not in base_url:
            base_url = "http://" + base_url
        instance_id = requested_id or str(saved.get("instance_id") or "").strip()
        token = os.environ.get("MONKEY_BOT_HEARTBEAT_TOKEN", "").strip()
        if not token and instance_id:
            try:
                token = get_secret(instance_id)
            except RuntimeError:
                token = ""
        if not instance_id or not token:
            raise ValueError("Set MONKEY_BOT_URL, MONKEY_BOT_INSTANCE_ID, and MONKEY_BOT_HEARTBEAT_TOKEN or register this host from MonkeyBot Desktop.")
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
        return cls(base_url, instance_id, token, interval, timeout)


def _process_names() -> list[str]:
    candidates = ("qemu-system", "qemu-system-x86_64", "ldplayer", "dnplayer", "hd-player",
                  "bluestacks", "bstk", "virtualbox", "monkeyemu")
    names: set[str] = set()
    try:
        import psutil  # type: ignore
        for process in psutil.process_iter(["name", "exe"]):
            try:
                value = (process.info.get("name") or Path(process.info.get("exe") or "").name).lower()
                if any(key in value for key in candidates):
                    names.add(value[:100])
            except (psutil.Error, OSError):
                continue
    except ImportError:
        if platform.system() == "Windows":
            result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                                    text=True, timeout=8, check=False)
            for line in result.stdout.splitlines():
                name = line.split(",", 1)[0].strip('"').lower()
                if any(key in name for key in candidates):
                    names.add(name)
        elif Path("/proc").is_dir():
            for entry in Path("/proc").iterdir():
                if entry.name.isdigit():
                    try:
                        name = (entry / "comm").read_text(encoding="utf-8").strip().lower()
                    except OSError:
                        continue
                    if any(key in name for key in candidates):
                        names.add(name[:100])
    return sorted(names)


def _memory_percent() -> float | None:
    try:
        import psutil  # type: ignore
        return round(float(psutil.virtual_memory().percent), 1)
    except Exception:
        if platform.system() == "Windows":
            import ctypes
            from ctypes import wintypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return float(status.dwMemoryLoad)
        if Path("/proc/meminfo").is_file():
            try:
                data = {}
                for line in Path("/proc/meminfo").read_text().splitlines():
                    key, value = line.split(":", 1)
                    data[key] = int(value.strip().split()[0])
                total, available = data.get("MemTotal"), data.get("MemAvailable")
                if total:
                    return round((1 - available / total) * 100, 1)
            except (OSError, ValueError, ZeroDivisionError):
                pass
        return None


def _cpu_percent() -> float | None:
    try:
        import psutil  # type: ignore
        return round(float(psutil.cpu_percent(interval=0.1)), 1)
    except Exception:
        if platform.system() == "Windows":
            import ctypes
            from ctypes import wintypes
            class FILETIME(ctypes.Structure):
                _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]
                def value(self):
                    return (self.high << 32) | self.low
            kernel, user, idle = FILETIME(), FILETIME(), FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            first = (kernel.value(), user.value(), idle.value())
            time.sleep(0.1)
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            second = (kernel.value(), user.value(), idle.value())
            total = (second[0] - first[0]) + (second[1] - first[1])
            idle_delta = second[2] - first[2]
            return round(max(0.0, min(100.0, (total - idle_delta) * 100.0 / total)), 1) if total > 0 else 0.0
        if Path("/proc/stat").is_file():
            try:
                def sample():
                    fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
                    values = [int(value) for value in fields]
                    idle_value = values[3] + (values[4] if len(values) > 4 else 0)
                    return sum(values), idle_value
                first_total, first_idle = sample()
                time.sleep(0.1)
                second_total, second_idle = sample()
                total_delta, idle_delta = second_total - first_total, second_idle - first_idle
                return round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 1) if total_delta > 0 else 0.0
            except (OSError, ValueError, IndexError, ZeroDivisionError):
                return None
        return None


def _uptime_seconds() -> int | None:
    try:
        import psutil  # type: ignore
        return max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        try:
            if Path("/proc/uptime").is_file():
                return max(0, int(float(Path("/proc/uptime").read_text().split()[0])))
            if platform.system() == "Windows":
                import ctypes
                return int(ctypes.windll.kernel32.GetTickCount64() / 1000)
        except (OSError, ValueError, AttributeError):
            pass
        return None


def _adb_ports() -> list[dict]:
    ports = {5037, *range(5555, 5586, 2)}
    healthy = []
    for port in sorted(ports):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                healthy.append({"host": "127.0.0.1", "port": port, "healthy": True})
        except OSError:
            continue
    return healthy


def collect_telemetry() -> dict:
    return {
        "platform": platform.platform()[:160],
        "architecture": platform.machine()[:80],
        "cpu_percent": _cpu_percent(),
        "memory_percent": _memory_percent(),
        "processes": _process_names(),
        "adb_ports": _adb_ports(),
        "uptime_seconds": _uptime_seconds(),
        "reported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def send_heartbeat(config: Config) -> dict:
    url = f"{config.base_url}/api/instances/{quote(config.instance_id, safe='')}/heartbeat"
    request = Request(url, data=json.dumps({"telemetry": collect_telemetry()}).encode("utf-8"),
                      headers={"Authorization": f"Bearer {config.token}",
                               "Content-Type": "application/json", "Accept": "application/json"},
                      method="POST")
    with urlopen(request, timeout=config.timeout_seconds) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Heartbeat returned HTTP {response.status}.")
        return json.loads(response.read().decode("utf-8"))


def configure_agent(base_url: str, instance_id: str, token: str, adb_serial: str | None = None, adb_path: str | None = None) -> None:
    save_config(base_url, instance_id, adb_serial=adb_serial, adb_path=adb_path)
    set_secret(instance_id, token)


def _service_details(agent: str, instance_id: str, adb_serial: str | None = None,
                    watchdog: bool = False) -> tuple[str, Path, list[str]]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(instance_id or "")):
        raise ValueError("A valid registered instance_id is required for the heartbeat service.")
    if agent == "host":
        return f"MonkeyBot-Host-Heartbeat-{instance_id}", Path(__file__).resolve(), [
            "--run", "--instance-id", instance_id
        ]
    if agent == "android":
        if not adb_serial or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", adb_serial):
            raise ValueError("An authorized ADB serial is required for Android runtime monitoring.")
        script = Path(__file__).with_name("android_runtime_heartbeat.py").resolve()
        args = ["--run", "--instance-id", instance_id, "--adb-serial", adb_serial]
        if watchdog:
            args.append("--watchdog")
        return f"MonkeyBot-Android-Runtime-Heartbeat-{instance_id}", script, args
    raise ValueError("Unknown MonkeyBot heartbeat service type.")


def _install_windows_service(agent: str = "host", instance_id: str = "",
                             adb_serial: str | None = None, watchdog: bool = False) -> dict:
    executable = shutil.which("schtasks")
    if not executable:
        raise RuntimeError("Windows Task Scheduler (schtasks) is unavailable.")
    name, script_path, args = _service_details(agent, instance_id, adb_serial, watchdog)
    command = subprocess.list2cmdline([sys.executable, str(script_path), *args])
    completed = subprocess.run([executable, "/Create", "/F", "/SC", "ONLOGON",
                                "/TN", name, "/TR", command,
                                "/RL", "LIMITED"],
                               capture_output=True, text=True, timeout=30, check=False)
    if completed.returncode:
        raise RuntimeError((completed.stderr or completed.stdout or "Could not register Windows heartbeat task.")[:400])
    subprocess.run([executable, "/Run", "/TN", name],
                   capture_output=True, text=True, timeout=15, check=False)
    return {"registered": True, "service": "Windows Scheduled Task", "name": name}


def _install_linux_service(agent: str = "host", instance_id: str = "", adb_serial: str | None = None, watchdog: bool = False) -> dict:
    systemctl = shutil.which("systemctl")
    if not systemctl:
        raise RuntimeError("systemd is not available on this Linux host.")
    directory = Path.home() / ".config" / "systemd" / "user"
    directory.mkdir(parents=True, exist_ok=True)
    name, script, args = _service_details(agent, instance_id, adb_serial, watchdog)
    unit = directory / (name.lower() + ".service")
    command = " ".join(shlex.quote(value) for value in [sys.executable, str(script), *args])
    description = "MonkeyBot Android Runtime Heartbeat Agent" if agent == "android" else "MonkeyBot Host Heartbeat Agent"
    unit.write_text(
        "[Unit]\nDescription=" + description + "\nAfter=default.target\n\n"
        "[Service]\nType=simple\nExecStart=" + command + "\n"
        "Restart=always\nRestartSec=10\nNoNewPrivileges=true\nUMask=0077\n\n"
        "[Install]\nWantedBy=default.target\n", encoding="utf-8")
    os.chmod(unit, 0o600)
    subprocess.run([systemctl, "--user", "daemon-reload"], capture_output=True, timeout=20, check=False)
    enabled = subprocess.run([systemctl, "--user", "enable", "--now", unit.name],
                             capture_output=True, text=True, timeout=30, check=False)
    if enabled.returncode:
        raise RuntimeError((enabled.stderr or enabled.stdout or "Could not enable the user heartbeat service.")[:400])
    return {"registered": True, "service": "systemd --user", "unit": str(unit)}


def _install_macos_service(agent: str = "host", instance_id: str = "", adb_serial: str | None = None, watchdog: bool = False) -> dict:
    launchctl = shutil.which("launchctl")
    if not launchctl:
        raise RuntimeError("launchctl is not available.")
    directory = Path.home() / "Library" / "LaunchAgents"
    directory.mkdir(parents=True, exist_ok=True)
    name, script, args = _service_details(agent, instance_id, adb_serial, watchdog)
    suffix = re.sub(r"[^A-Za-z0-9_-]", "-", instance_id)[:100]
    label = ("com.monkeybot.android-runtime-heartbeat" if agent == "android"
             else "com.monkeybot.host-heartbeat") + "." + suffix
    plist = directory / (label + ".plist")
    import plistlib
    payload = {"Label": label,
               "ProgramArguments": [sys.executable, str(script), *args],
               "RunAtLoad": True, "KeepAlive": True}
    plist.write_bytes(plistlib.dumps(payload))
    uid = os.getuid()
    target = f"gui/{uid}"
    # Replacing a previously registered LaunchAgent is idempotent; bootout may
    # return non-zero when the label was not loaded, which is safe to ignore.
    subprocess.run([launchctl, "bootout", target, str(plist)],
                   capture_output=True, text=True, timeout=20, check=False)
    registered = subprocess.run([launchctl, "bootstrap", target, str(plist)],
                                capture_output=True, text=True, timeout=20, check=False)
    if registered.returncode:
        raise RuntimeError((registered.stderr or registered.stdout or
                            "launchctl could not register the MonkeyBot heartbeat agent.")[:400])
    return {"registered": True, "service": "macOS LaunchAgent", "plist": str(plist)}


def install_service(agent: str = "host", instance_id: str = "", adb_serial: str | None = None,
                    watchdog: bool = False) -> dict:
    system = platform.system()
    if system == "Windows":
        return _install_windows_service(agent, instance_id, adb_serial, watchdog)
    if system == "Linux":
        return _install_linux_service(agent, instance_id, adb_serial, watchdog)
    if system == "Darwin":
        return _install_macos_service(agent, instance_id, adb_serial, watchdog)
    raise RuntimeError(f"Heartbeat service registration is not supported on {system}.")


def run(config: Config) -> None:
    while True:
        try:
            result = send_heartbeat(config)
            print(f"Heartbeat accepted for instance {result.get('id', config.instance_id)}.", flush=True)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            status = getattr(exc, "code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            print(f"Heartbeat failed ({detail}); will retry.", file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def check_once(config: Config) -> int:
    try:
        result = send_heartbeat(config)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        status = getattr(exc, "code", None)
        detail = f"HTTP {status}" if status else type(exc).__name__
        print(f"Heartbeat failed ({detail}).", file=sys.stderr, flush=True)
        return 1
    print(f"Heartbeat accepted for {result.get('id', config.instance_id)}.", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="run as a background heartbeat agent")
    parser.add_argument("--once", action="store_true", help="send one heartbeat and exit")
    parser.add_argument("--instance-id", help="registered instance identity for this background service")
    args = parser.parse_args()
    try:
        config = Config.from_env(args.instance_id)
    except (ValueError, RuntimeError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.once:
        return check_once(config)
    run(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
