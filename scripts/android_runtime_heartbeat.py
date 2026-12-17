"""Android guest health agent with Termux and host-side ADB execution modes.

The ADB mode lets MonkeyBot monitor Android-x86, LDPlayer and BlueStacks without
installing Python inside the guest. Secrets remain in the host OS credential vault.
"""
from __future__ import annotations

import argparse
import json
import os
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
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

PACKAGE = "com.global.antgame"
DEFAULT_URL = "http://127.0.0.1:8000"


def is_android_runtime(environ: dict[str, str] | None = None) -> bool:
    environment = os.environ if environ is None else environ
    if environment.get("ANDROID_ROOT") or environment.get("ANDROID_DATA"):
        return True
    return shutil.which("getprop") is not None


def _secure_token(instance_id: str) -> str:
    try:
        from scripts.instance_heartbeat import secure_store_get
    except ModuleNotFoundError:
        # The OS service may invoke this file directly from the scripts directory.
        try:
            from instance_heartbeat import secure_store_get
        except Exception:
            return ""
    try:
        return secure_store_get(f"heartbeat:{instance_id}")
    except Exception:
        return ""


@dataclass(frozen=True)
class Config:
    base_url: str
    instance_id: str
    token: str
    interval_seconds: int = 60
    timeout_seconds: int = 10
    watchdog: bool = False
    adb_serial: str = ""

    @classmethod
    def from_env(cls, *, base_url_override: str = "", instance_id: str = "", watchdog: bool = False, adb_serial: str = "") -> "Config":
        base_url = str(base_url_override or os.environ.get("MONKEY_BOT_URL", DEFAULT_URL)).strip().rstrip("/")
        selected_id = str(instance_id or os.environ.get("MONKEY_BOT_INSTANCE_ID", "")).strip()
        token = os.environ.get("MONKEY_BOT_HEARTBEAT_TOKEN", "").strip()
        if selected_id and not token:
            token = _secure_token(selected_id)
        if not base_url or not selected_id or not token:
            raise ValueError(
                "Set MONKEY_BOT_URL and MONKEY_BOT_INSTANCE_ID; an OS-vault heartbeat credential is required. "
                "Enroll the instance from MonkeyBot Desktop before starting this agent."
            )
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MONKEY_BOT_URL must be an absolute HTTP(S) URL.")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS except for local loopback testing.")
        try:
            interval = int(os.environ.get("MONKEY_BOT_RUNTIME_INTERVAL", "60"))
            timeout = int(os.environ.get("MONKEY_BOT_RUNTIME_TIMEOUT", "10"))
        except ValueError as exc:
            raise ValueError("Runtime interval and timeout must be integers.") from exc
        if not 15 <= interval <= 3600:
            raise ValueError("Runtime interval must be between 15 and 3600 seconds.")
        if not 1 <= timeout <= 60:
            raise ValueError("Runtime timeout must be between 1 and 60 seconds.")
        return cls(base_url, selected_id, token, interval, timeout, bool(watchdog), str(adb_serial or "").strip())


def _run(command: list[str], timeout: int = 8) -> str:
    try:
        result = _run_hidden(command, capture_output=True, text=True, timeout=timeout, check=False)
        return (result.stdout or "").strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _android_shell(command: str) -> str:
    return _run(["sh", "-c", command], timeout=12)


def _version_from_package_dump(value: str) -> tuple[str | None, int | None]:
    name = re.search(r"versionName=([^\s]+)", value)
    code = re.search(r"versionCode=(\d+)", value)
    return name.group(1) if name else None, int(code.group(1)) if code else None


def _is_game_foreground(activity_dump: str) -> bool:
    """Only inspect the active resumed activity; task-history mentions are not foreground."""
    resumed = next(
        (line for line in str(activity_dump or "").splitlines()
         if "mResumedActivity" in line or "topResumedActivity" in line),
        "",
    )
    return PACKAGE in resumed


def _inspect_android(*, watchdog: bool = False) -> dict:
    boot = _android_shell("getprop sys.boot_completed") == "1"
    package_path = _android_shell(f"pm path {PACKAGE}")
    package_dump = _android_shell(f"dumpsys package {PACKAGE}")
    version_name, version_code = _version_from_package_dump(package_dump)
    process = _android_shell(f"pidof {PACKAGE}")
    activity = _android_shell("dumpsys activity activities")
    foreground = _is_game_foreground(activity)
    installed = bool(package_path)
    restarts = 0
    if watchdog and boot and installed and not foreground:
        _android_shell(f"monkey -p {PACKAGE} 1")
        time.sleep(2)
        process = _android_shell(f"pidof {PACKAGE}")
        activity = _android_shell("dumpsys activity activities")
        foreground = _is_game_foreground(activity)
        restarts = 1
    doze = _android_shell("dumpsys deviceidle whitelist") 
    doze_exempt = "com.termux" in doze
    if not doze_exempt:
        _android_shell("cmd deviceidle whitelist +com.termux")
        doze = _android_shell("dumpsys deviceidle whitelist")
        doze_exempt = "com.termux" in doze
    return {
        "boot_completed": boot,
        "package_installed": installed,
        "package_version_name": version_name,
        "package_version_code": version_code,
        "game_process_running": bool(process),
        "game_foreground": foreground,
        "doze_exempt": doze_exempt,
        "watchdog_enabled": bool(watchdog),
        "watchdog_restart_count": restarts,
        "recorded_at": int(time.time()),
    }


def _inspect_via_adb(serial: str, *, watchdog: bool = False) -> dict:
    adb = os.environ.get("MONKEY_BOT_ADB") or shutil.which("adb")
    if not adb:
        raise RuntimeError("ADB is not available on the MonkeyBot host.")
    prefix = [adb, "-s", serial, "shell"]
    def shell(command: str) -> str:
        return _run(prefix + ["sh", "-c", command], timeout=12)
    boot = shell("getprop sys.boot_completed") == "1"
    package_path = shell(f"pm path {PACKAGE}")
    package_dump = shell(f"dumpsys package {PACKAGE}")
    version_name, version_code = _version_from_package_dump(package_dump)
    process = shell(f"pidof {PACKAGE}")
    activity = shell("dumpsys activity activities")
    foreground = _is_game_foreground(activity)
    installed = bool(package_path)
    restarts = 0
    if watchdog and boot and installed and not foreground:
        shell(f"monkey -p {PACKAGE} 1")
        time.sleep(2)
        process = shell(f"pidof {PACKAGE}")
        activity = shell("dumpsys activity activities")
        foreground = _is_game_foreground(activity)
        restarts = 1
    doze = shell("dumpsys deviceidle whitelist")
    termux_installed = bool(shell("pm path com.termux"))
    if termux_installed and "com.termux" not in doze:
        shell("cmd deviceidle whitelist +com.termux")
        doze = shell("dumpsys deviceidle whitelist")
    return {
        "boot_completed": boot,
        "package_installed": installed,
        "package_version_name": version_name,
        "package_version_code": version_code,
        "game_process_running": bool(process),
        "game_foreground": foreground,
        "doze_exempt": "com.termux" in doze,
        "watchdog_enabled": bool(watchdog),
        "watchdog_restart_count": restarts,
        "adb_serial": serial,
        "recorded_at": int(time.time()),
    }


def collect_android_runtime(config: Config | None = None) -> dict:
    if config and config.adb_serial:
        return _inspect_via_adb(config.adb_serial, watchdog=config.watchdog)
    return _inspect_android(watchdog=bool(config and config.watchdog))


def send_runtime_heartbeat(config: Config, payload: dict | None = None) -> dict:
    report = payload if isinstance(payload, dict) else collect_android_runtime(config)
    url = f"{config.base_url}/api/instances/{quote(config.instance_id, safe='')}/runtime-heartbeat"
    request = Request(
        url,
        data=json.dumps(report, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=config.timeout_seconds) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Runtime heartbeat returned HTTP {response.status}.")
        result = json.loads(response.read().decode("utf-8"))
        return result if isinstance(result, dict) else {}


def run(config: Config) -> None:
    while True:
        try:
            report = collect_android_runtime(config)
            result = send_runtime_heartbeat(config, report)
            print(
                f"Android runtime report accepted for {result.get('id', config.instance_id)} "
                f"(boot={report.get('boot_completed')}, game={report.get('package_installed')}, "
                f"foreground={report.get('game_foreground')}).",
                flush=True,
            )
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            status = getattr(exc, "code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            print(f"Runtime check-in failed ({detail}); will retry.", file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def check_once(config: Config) -> int:
    try:
        report = collect_android_runtime(config)
        result = send_runtime_heartbeat(config, report)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        status = getattr(exc, "code", None)
        detail = f"HTTP {status}" if status else type(exc).__name__
        print(f"Runtime check-in failed ({detail}).", file=sys.stderr, flush=True)
        return 1
    print(
        f"Android runtime check-in accepted for {result.get('id', config.instance_id)} "
        f"(boot={report.get('boot_completed')}, installed={report.get('package_installed')}).",
        flush=True,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="send one check-in and exit")
    parser.add_argument("--base-url", default="", help="MonkeyBot endpoint (non-secret)")
    parser.add_argument("--instance-id", default="")
    parser.add_argument("--adb-serial", default="", help="monitor an Android guest from the host over ADB")
    parser.add_argument("--watchdog", action="store_true", help="restart Ant Legion when not running in the foreground")
    args = parser.parse_args()
    if not args.adb_serial and not is_android_runtime():
        print(
            "Platform error: run inside Android (Termux) or supply --adb-serial from the MonkeyBot host.",
            file=sys.stderr,
        )
        return 2
    try:
        config = Config.from_env(base_url_override=args.base_url, instance_id=args.instance_id, watchdog=args.watchdog, adb_serial=args.adb_serial)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.once:
        return check_once(config)
    run(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
