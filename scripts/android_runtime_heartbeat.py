"""Android guest runtime check-in for Termux or another Python Android runtime.

Reports boot, Ant Legion package/version/process/foreground and battery-doze state.
Optional watchdog relaunches the game only when the package is installed and the
process is not running. It does not automate game play or bypass Android permissions.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

try:
    from scripts.instance_heartbeat import read_saved_config
    from scripts.heartbeat_secrets import get_secret
except ImportError:
    from instance_heartbeat import read_saved_config
    from heartbeat_secrets import get_secret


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
        base_url = os.environ.get("MONKEY_BOT_URL", str(saved.get("base_url") or "")).strip().rstrip("/")
        instance_id = requested_id or str(saved.get("instance_id") or "").strip()
        token = os.environ.get("MONKEY_BOT_HEARTBEAT_TOKEN", "").strip()
        if not token and instance_id:
            try:
                token = get_secret(instance_id)
            except RuntimeError:
                token = ""
        if not base_url or not instance_id or not token:
            raise ValueError("Set MONKEY_BOT_URL, MONKEY_BOT_INSTANCE_ID, and MONKEY_BOT_HEARTBEAT_TOKEN or register this guest from MonkeyBot Desktop.")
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
        return cls(base_url, instance_id, token, interval, timeout)


PACKAGE = "com.global.antgame"


def is_android_runtime(environ: dict[str, str] | None = None) -> bool:
    environment = os.environ if environ is None else environ
    return bool(environment.get("ANDROID_ROOT") or environment.get("ANDROID_DATA") or shutil.which("getprop"))


def _command(*args: str, timeout: int = 8) -> str:
    result = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        return ""
    return (result.stdout or "").strip()


def _getprop(name: str) -> str:
    return _command("getprop", name, timeout=5)


def _restart_game() -> bool:
    if shutil.which("am"):
        result = subprocess.run(
            ["am", "start", "-a", "android.intent.action.MAIN",
             "-c", "android.intent.category.LAUNCHER", "-p", PACKAGE],
            capture_output=True, text=True, timeout=12, check=False,
        )
        if result.returncode == 0:
            return True
    if shutil.which("monkey"):
        result = subprocess.run(["monkey", "-p", PACKAGE, "-c", "android.intent.category.LAUNCHER", "1"],
                                capture_output=True, text=True, timeout=12, check=False)
        return result.returncode == 0
    return False


def _adb_shell(serial: str, *args: str, timeout: int = 8, instance_id: str | None = None) -> str:
    saved = read_saved_config(instance_id)
    adb = os.environ.get("MONKEY_BOT_ADB_PATH", "").strip() or str(saved.get("adb_path") or "").strip() or shutil.which("adb")
    if not adb:
        raise RuntimeError("ADB is not available on the host running the Android runtime service.")
    result = subprocess.run([adb, "-s", serial, "shell", *[str(value) for value in args]],
                            capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        return ""
    return (result.stdout or "").strip()


def runtime_probe_adb(serial: str, watchdog: bool = False, instance_id: str | None = None) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", str(serial or "")):
        raise ValueError("ADB serial is invalid.")
    boot_completed = _adb_shell(serial, "getprop", "sys.boot_completed",
                                timeout=5, instance_id=instance_id) == "1"
    package_dump = _adb_shell(serial, "dumpsys", "package", PACKAGE,
                              timeout=12, instance_id=instance_id) if boot_completed else ""
    installed = bool(package_dump and ("versionName=" in package_dump or "versionCode=" in package_dump))
    version_name_match = re.search(r"versionName=([^\s]+)", package_dump)
    version_code_match = re.search(r"versionCode=(\d+)", package_dump)
    pid = _adb_shell(serial, "pidof", PACKAGE, timeout=4,
                     instance_id=instance_id) if installed else ""
    process_running = bool(pid)
    activity_dump = _adb_shell(serial, "dumpsys", "activity", "activities",
                               timeout=8, instance_id=instance_id) if installed else ""
    foreground = PACKAGE in activity_dump and bool(
        re.search(r"ResumedActivity|mResumedActivity|topResumedActivity", activity_dump)
    )
    restarted = False
    if watchdog and installed and not process_running:
        started = _adb_shell(
            serial, "am", "start", "-a", "android.intent.action.MAIN",
            "-c", "android.intent.category.LAUNCHER", "-p", PACKAGE,
            timeout=12, instance_id=instance_id,
        )
        if not started:
            _adb_shell(
                serial, "monkey", "-p", PACKAGE,
                "-c", "android.intent.category.LAUNCHER", "1",
                timeout=12, instance_id=instance_id,
            )
        restarted = bool(_adb_shell(serial, "pidof", PACKAGE, timeout=5,
                                     instance_id=instance_id))
        time.sleep(2 if restarted else 0)
        pid = _adb_shell(serial, "pidof", PACKAGE, timeout=4,
                         instance_id=instance_id) if restarted else ""
        process_running = bool(pid)
        activity_dump = _adb_shell(
            serial, "dumpsys", "activity", "activities",
            timeout=8, instance_id=instance_id,
        ) if installed else ""
        foreground = PACKAGE in activity_dump and bool(
            re.search(r"ResumedActivity|mResumedActivity|topResumedActivity", activity_dump)
        )
    whitelist = _adb_shell(
        serial, "dumpsys", "deviceidle", "whitelist",
        timeout=8, instance_id=instance_id,
    )
    doze_attempted = False
    if watchdog and "com.termux" not in whitelist:
        doze_attempted = True
        _adb_shell(
            serial, "dumpsys", "deviceidle", "whitelist", "+com.termux",
            timeout=8, instance_id=instance_id,
        )
        whitelist = _adb_shell(
            serial, "dumpsys", "deviceidle", "whitelist",
            timeout=8, instance_id=instance_id,
        )
    battery_dump = _adb_shell(
        serial, "dumpsys", "battery", timeout=5, instance_id=instance_id,
    )
    return {
        "agent_mode": "host-managed-adb",
        "adb_serial": serial,
        "android_boot_completed": boot_completed,
        "android_release": _adb_shell(
            serial, "getprop", "ro.build.version.release",
            timeout=5, instance_id=instance_id,
        ),
        "android_sdk": _adb_shell(
            serial, "getprop", "ro.build.version.sdk",
            timeout=5, instance_id=instance_id,
        ),
        "package": PACKAGE,
        "ant_legion_installed": installed,
        "version_name": version_name_match.group(1) if version_name_match else None,
        "version_code": int(version_code_match.group(1)) if version_code_match else None,
        "process_running": process_running,
        "process_id": pid.split()[0] if pid else None,
        "foreground": foreground,
        "watchdog_enabled": watchdog,
        "watchdog_restarted": restarted,
        "termux_doze_exempt": "com.termux" in whitelist,
        "termux_doze_exemption_attempted": doze_attempted,
        "battery_state_available": bool(battery_dump),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

def runtime_probe(watchdog: bool = False, adb_serial: str | None = None,
                  instance_id: str | None = None) -> dict:
    if adb_serial:
        return runtime_probe_adb(adb_serial, watchdog=watchdog, instance_id=instance_id)
    if not is_android_runtime():
        return {
            "agent_mode": "not-android",
            "android_boot_completed": False,
            "package": PACKAGE,
            "ant_legion_installed": False,
            "version_name": None,
            "version_code": None,
            "process_running": False,
            "process_id": None,
            "foreground": False,
            "watchdog_enabled": watchdog,
            "watchdog_restarted": False,
            "termux_doze_exempt": False,
            "termux_doze_exemption_attempted": False,
            "battery_state_available": False,
            "reason": "not_android_runtime",
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    boot_completed = _getprop("sys.boot_completed") == "1"
    package_dump = _command("dumpsys", "package", PACKAGE, timeout=12) if boot_completed else ""
    installed = bool(package_dump and ("versionName=" in package_dump or "versionCode=" in package_dump))
    version_name_match = re.search(r"versionName=([^\s]+)", package_dump)
    version_code_match = re.search(r"versionCode=(\d+)", package_dump)
    pid = _command("pidof", PACKAGE, timeout=4) if installed else ""
    process_running = bool(pid)
    activity_dump = _command("dumpsys", "activity", "activities", timeout=8) if installed else ""
    foreground = PACKAGE in activity_dump and bool(re.search(r"ResumedActivity|mResumedActivity|topResumedActivity", activity_dump))
    restarted = False
    if watchdog and installed and not process_running:
        restarted = _restart_game()
        if restarted:
            time.sleep(2)
            pid = _command("pidof", PACKAGE, timeout=4)
            process_running = bool(pid)
            activity_dump = _command("dumpsys", "activity", "activities", timeout=8)
            foreground = PACKAGE in activity_dump and bool(re.search(r"ResumedActivity|mResumedActivity|topResumedActivity", activity_dump))
    whitelist = _command("dumpsys", "deviceidle", "whitelist", timeout=8)
    doze_attempted = False
    if watchdog and "com.termux" not in whitelist:
        doze_attempted = True
        _command("dumpsys", "deviceidle", "whitelist", "+com.termux", timeout=8)
        whitelist = _command("dumpsys", "deviceidle", "whitelist", timeout=8)
    battery_exempt = "com.termux" in whitelist
    battery_dump = _command("dumpsys", "battery", timeout=5)
    return {
        "android_boot_completed": boot_completed,
        "android_release": _getprop("ro.build.version.release"),
        "android_sdk": _getprop("ro.build.version.sdk"),
        "package": PACKAGE,
        "ant_legion_installed": installed,
        "version_name": version_name_match.group(1) if version_name_match else None,
        "version_code": int(version_code_match.group(1)) if version_code_match else None,
        "process_running": process_running,
        "process_id": pid.split()[0] if pid else None,
        "foreground": foreground,
        "watchdog_enabled": watchdog,
        "watchdog_restarted": restarted,
        "termux_doze_exempt": battery_exempt,
        "termux_doze_exemption_attempted": doze_attempted,
        "battery_state_available": bool(battery_dump),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def send_runtime_heartbeat(config: Config, runtime: dict | None = None) -> dict:
    url = f"{config.base_url}/api/instances/{quote(config.instance_id, safe='')}/runtime-heartbeat"
    body = {"runtime": runtime or runtime_probe(instance_id=config.instance_id)}
    request = Request(url, data=json.dumps(body).encode("utf-8"),
                      headers={"Authorization": f"Bearer {config.token}",
                               "Content-Type": "application/json", "Accept": "application/json"},
                      method="POST")
    with urlopen(request, timeout=config.timeout_seconds) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Runtime heartbeat returned HTTP {response.status}.")
        return json.loads(response.read().decode("utf-8"))


def run(config: Config, watchdog: bool = False, adb_serial: str | None = None) -> None:
    while True:
        try:
            report = runtime_probe(watchdog=watchdog, adb_serial=adb_serial, instance_id=config.instance_id)
            result = send_runtime_heartbeat(config, report)
            print(f"Android runtime accepted for {result.get('id', config.instance_id)}: "
                  f"boot={report['android_boot_completed']} game={report['ant_legion_installed']} "
                  f"foreground={report['foreground']}.", flush=True)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            status = getattr(exc, "code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            print(f"Runtime check-in failed ({detail}); will retry.", file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def check_once(config: Config, watchdog: bool = False, adb_serial: str | None = None) -> int:
    try:
        report = runtime_probe(watchdog=watchdog, adb_serial=adb_serial, instance_id=config.instance_id)
        result = send_runtime_heartbeat(config, report)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        status = getattr(exc, "code", None)
        detail = f"HTTP {status}" if status else type(exc).__name__
        print(f"Runtime check-in failed ({detail}).", file=sys.stderr, flush=True)
        return 1
    print(f"Android runtime check-in accepted for {result.get('id', config.instance_id)}.", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="send one runtime check-in")
    parser.add_argument("--watchdog", action="store_true", help="restart Ant Legion if its process exits")
    parser.add_argument("--run", action="store_true", help="run a background Android runtime check-in")
    parser.add_argument("--adb-serial", help="monitor an Android guest over host ADB instead of requiring Termux")
    parser.add_argument("--instance-id", help="registered instance identity for this background service")
    args = parser.parse_args()
    if not args.adb_serial and not is_android_runtime():
        print("Platform error: this client must run inside Android (for example, in Termux).",
              file=sys.stderr)
        return 2
    try:
        config = Config.from_env(args.instance_id)
    except (ValueError, RuntimeError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.once:
        return check_once(config, watchdog=args.watchdog, adb_serial=args.adb_serial)
    run(config, watchdog=args.watchdog, adb_serial=args.adb_serial)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
