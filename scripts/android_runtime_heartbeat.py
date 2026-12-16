"""Ant Legion guest runtime agent for Android/Termux and ADB-managed guests.

When run on an emulator host, this agent inspects the Android guest over ADB.
When run inside Termux, it runs the same probes locally. Instance credentials
are auto-issued by the localhost API and stored in the OS keyring; tokens are
never written to env files. ADB-hosted mode is the dependable deployment path
for Android-x86, LDPlayer and BlueStacks because stock Android guests do not
ship with Python.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    from scripts.heartbeat_credentials import CredentialStore, CredentialStoreError
except ModuleNotFoundError:
    from heartbeat_credentials import CredentialStore, CredentialStoreError


AGENT_VERSION = "2.0.0"
PACKAGE = "com.global.antgame"
DEFAULT_URL = "http://127.0.0.1:8000"


def is_android_runtime(environ: dict[str, str] | None = None) -> bool:
    environment = os.environ if environ is None else environ
    return bool(environment.get("ANDROID_ROOT") or environment.get("ANDROID_DATA") or shutil.which("getprop"))


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_URL
    instance_id: str = ""
    adb_serial: str | None = None
    interval_seconds: int = 60
    timeout_seconds: int = 10
    watchdog: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "Config":
        base_url = (args.base_url or os.getenv("MONKEY_BOT_URL") or DEFAULT_URL).strip().rstrip("/")
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MonkeyBot base URL must be an absolute HTTP(S) URL.")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Remote MonkeyBot endpoints require HTTPS.")
        if not args.instance_id or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", args.instance_id):
            raise ValueError("Provide a valid --instance-id for the registered Android guest.")
        interval = int(args.interval or os.getenv("MONKEY_BOT_RUNTIME_INTERVAL", "60"))
        timeout = int(args.timeout or os.getenv("MONKEY_BOT_RUNTIME_TIMEOUT", "10"))
        if not 15 <= interval <= 3600:
            raise ValueError("Runtime interval must be between 15 and 3600 seconds.")
        if not 2 <= timeout <= 60:
            raise ValueError("Runtime timeout must be between 2 and 60 seconds.")
        if args.adb_serial and not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", args.adb_serial):
            raise ValueError("ADB serial contains unsupported characters.")
        return cls(base_url, args.instance_id, args.adb_serial, interval, timeout, bool(args.watchdog))


def _adb_or_android(serial: str | None, args: list[str], timeout: int = 12) -> str:
    if serial:
        adb = shutil.which("adb")
        if not adb:
            raise RuntimeError("ADB is required for host-managed Android guest health checks.")
        command = [adb, "-s", serial, "shell", *args]
    else:
        if not is_android_runtime():
            raise RuntimeError("Use --adb-serial on a desktop host, or run directly inside Android/Termux.")
        command = args
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout, check=False)
    if result.returncode:
        detail = (result.stderr or result.stdout or "Android command failed").strip()
        raise RuntimeError(detail[:240])
    return (result.stdout or "").strip()


def _package_info(serial: str | None) -> dict[str, Any]:
    path_output = _adb_or_android(serial, ["pm", "path", PACKAGE])
    installed = any(line.strip().startswith("package:") for line in path_output.splitlines())
    info = _adb_or_android(serial, ["dumpsys", "package", PACKAGE]) if installed else ""
    version_code = None
    version_name = ""
    match = re.search(r"versionCode=(\d+)", info)
    if match:
        version_code = int(match.group(1))
    match = re.search(r"versionName=([^\s]+)", info)
    if match:
        version_name = match.group(1)[:120]
    return {"installed": installed, "version_code": version_code, "version_name": version_name}


def _foreground_activity(serial: str | None) -> str:
    output = _adb_or_android(serial, ["dumpsys", "activity", "activities"])
    for pattern in (r"topResumedActivity\s*[:=]\s*([^\s}]+)", r"mResumedActivity\s*[:=]\s*([^\s}]+)",
                    r"ResumedActivity[^\n]*?([^\s]+/[^\s]+)"):
        match = re.search(pattern, output)
        if match:
            return match.group(1)[:200]
    return ""


def _process_running(serial: str | None) -> bool:
    try:
        value = _adb_or_android(serial, ["pidof", PACKAGE])
        if value:
            return True
    except RuntimeError:
        pass
    try:
        output = _adb_or_android(serial, ["ps", "-A"])
    except RuntimeError:
        return False
    return any(PACKAGE in line for line in output.splitlines())


def _doze_status(serial: str | None, errors: list[str]) -> tuple[bool, bool, bool]:
    """Check Termux exemption and safely request it when Termux is installed."""
    try:
        packages = _adb_or_android(serial, ["pm", "list", "packages", "com.termux"])
        termux_installed = "package:com.termux" in packages
        if not termux_installed:
            return False, False, False
        before = _adb_or_android(serial, ["dumpsys", "deviceidle", "whitelist"])
        whitelisted = "com.termux" in before
        attempted = False
        if not whitelisted:
            attempted = True
            try:
                _adb_or_android(serial, ["cmd", "deviceidle", "whitelist", "+com.termux"])
                after = _adb_or_android(serial, ["dumpsys", "deviceidle", "whitelist"])
                whitelisted = "com.termux" in after
            except RuntimeError as exc:
                errors.append("Doze whitelist request: " + str(exc)[:140])
        return True, whitelisted, attempted
    except RuntimeError as exc:
        errors.append("Doze status: " + str(exc)[:140])
        return False, False, False


def _battery_summary(serial: str | None) -> str:
    try:
        output = _adb_or_android(serial, ["dumpsys", "battery"])
    except RuntimeError:
        return ""
    level = re.search(r"level:\s*(\d+)", output)
    status = re.search(r"status:\s*(\d+)", output)
    if not level:
        return ""
    labels = {"2": "charging", "3": "discharging", "4": "not charging", "5": "full"}
    return f"{level.group(1)}% · {labels.get(status.group(1), 'status unknown') if status else 'status unknown'}"


def collect_runtime(config: Config) -> dict[str, Any]:
    errors: list[str] = []
    boot_completed = _adb_or_android(config.adb_serial, ["getprop", "sys.boot_completed"]) == "1"
    package: dict[str, Any] = {"installed": False, "version_code": None, "version_name": ""}
    try:
        package = _package_info(config.adb_serial)
    except RuntimeError as exc:
        errors.append("Package inspection: " + str(exc)[:180])
    process_running = False
    if package["installed"]:
        process_running = _process_running(config.adb_serial)
    try:
        foreground_activity = _foreground_activity(config.adb_serial) if package["installed"] else ""
    except RuntimeError as exc:
        foreground_activity = ""
        errors.append("Foreground inspection: " + str(exc)[:180])
    foreground = PACKAGE in foreground_activity
    watchdog_restart_attempted = False
    if config.watchdog and package["installed"] and boot_completed and (not process_running or not foreground):
        watchdog_restart_attempted = True
        try:
            _adb_or_android(config.adb_serial, ["monkey", "-p", PACKAGE, "1"], timeout=25)
            time.sleep(2)
            process_running = _process_running(config.adb_serial)
            foreground_activity = _foreground_activity(config.adb_serial)
            foreground = PACKAGE in foreground_activity
        except RuntimeError as exc:
            errors.append("Watchdog relaunch: " + str(exc)[:180])
    doze_checked, doze_whitelisted, doze_attempted = _doze_status(config.adb_serial, errors)
    return {
        "agent_version": AGENT_VERSION,
        "adb_serial": config.adb_serial or "android-local",
        "boot_completed": boot_completed,
        "package_installed": bool(package["installed"]),
        "package_name": PACKAGE,
        "version_name": package.get("version_name") or "",
        "version_code": package.get("version_code"),
        "process_running": process_running,
        "foreground": foreground,
        "foreground_activity": foreground_activity,
        "watchdog_enabled": config.watchdog,
        "watchdog_restart_attempted": watchdog_restart_attempted,
        "doze_whitelist_checked": doze_checked,
        "doze_whitelisted": doze_whitelisted,
        "doze_whitelist_attempted": doze_attempted,
        "battery_state": _battery_summary(config.adb_serial),
        "probe_errors": errors,
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def _request_json(url: str, payload: dict[str, Any], token: str | None = None,
                  timeout: int = 10) -> dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={"Accept": "application/json", "Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read(1024 * 1024).decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read(2048).decode("utf-8", errors="replace")
        raise RuntimeError(f"MonkeyBot API returned HTTP {exc.code}: {body[:200]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"MonkeyBot API is unreachable: {exc}") from exc
    if not isinstance(result, dict):
        raise RuntimeError("MonkeyBot API returned an unexpected response.")
    return result


def _instance_token(config: Config, store: CredentialStore, *, force_register: bool = False) -> str:
    key = "instance:" + config.instance_id
    existing = None if force_register else store.get_secret(key)
    if existing:
        return existing
    result = _request_json(
        f"{config.base_url}/api/instances/{urllib.parse.quote(config.instance_id, safe='')}/heartbeat/auto-register",
        {"agent_version": AGENT_VERSION}, timeout=config.timeout_seconds
    )
    token = str(result.get("heartbeat_token") or "")
    if not token:
        raise RuntimeError("Local auto-registration did not return an Android guest token.")
    store.set_secret(key, token)
    return token


def send_runtime_heartbeat(config: Config, store: CredentialStore | None = None) -> dict[str, Any]:
    store = store or CredentialStore("MonkeyBotAndroidRuntimeAgent")
    telemetry = collect_runtime(config)
    token = _instance_token(config, store)
    url = f"{config.base_url}/api/instances/{urllib.parse.quote(config.instance_id, safe='')}/runtime-heartbeat"
    try:
        result = _request_json(url, telemetry, token=token, timeout=config.timeout_seconds)
    except RuntimeError as exc:
        if "HTTP 401" not in str(exc):
            raise
        token = _instance_token(config, store, force_register=True)
        result = _request_json(url, telemetry, token=token, timeout=config.timeout_seconds)
    return {"success": True, "instance_id": config.instance_id, "runtime": telemetry, "server": result}


def _install_windows_task(config: Config) -> None:
    script = str(Path(__file__).resolve())
    command = f'"{sys.executable}" "{script}" --instance-id "{config.instance_id}"'
    if config.adb_serial:
        command += f' --adb-serial "{config.adb_serial}"'
    if config.watchdog:
        command += " --watchdog"
    result = subprocess.run(
        ["schtasks", "/Create", "/TN", "MonkeyBot Android Runtime " + config.instance_id[:48],
         "/SC", "ONLOGON", "/RL", "LIMITED", "/TR", command, "/F"],
        capture_output=True, text=True, timeout=30, check=False
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "Could not register Android runtime task.")[-500:])
    task_name = "MonkeyBot Android Runtime " + config.instance_id[:48]
    started = subprocess.run(["schtasks", "/Run", "/TN", task_name],
                             capture_output=True, text=True, timeout=20, check=False)
    if started.returncode:
        raise RuntimeError((started.stderr or started.stdout or "Could not start Android runtime task.")[-500:])


def install_service(config: Config) -> dict[str, str]:
    system = platform.system()
    task_args = [sys.executable, str(Path(__file__).resolve()), "--instance-id", config.instance_id]
    if config.adb_serial:
        task_args += ["--adb-serial", config.adb_serial]
    if config.watchdog:
        task_args.append("--watchdog")
    if system == "Windows":
        _install_windows_task(config)
        return {"service": "Task Scheduler", "instance_id": config.instance_id}
    if system == "Linux":
        import shlex
        directory = Path.home() / ".config" / "systemd" / "user"
        directory.mkdir(parents=True, exist_ok=True)
        name = "monkeybot-android-runtime-" + re.sub(r"[^A-Za-z0-9_.-]", "-", config.instance_id)[:48]
        unit = directory / (name + ".service")
        unit.write_text(
            "[Unit]\nDescription=MonkeyBot Android Runtime Agent " + config.instance_id + "\nAfter=network-online.target\n"
            "[Service]\nType=simple\nExecStart=" + shlex.join(task_args) + "\nRestart=always\nRestartSec=10\nNoNewPrivileges=true\nUMask=0077\n"
            "[Install]\nWantedBy=default.target\n", encoding="utf-8"
        )
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=20)
        subprocess.run(["systemctl", "--user", "enable", "--now", name + ".service"], check=True, timeout=30)
        return {"service": "systemd --user", "name": name + ".service", "instance_id": config.instance_id}
    if system == "Darwin":
        import plistlib
        label = "com.monkeybot.android-runtime." + re.sub(r"[^A-Za-z0-9.-]", "-", config.instance_id)[:48]
        target = Path.home() / "Library" / "LaunchAgents" / (label + ".plist")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": task_args,
            "RunAtLoad": True, "KeepAlive": True}))
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(target)], check=False, timeout=20)
        return {"service": "launchd", "name": label, "instance_id": config.instance_id}
    raise RuntimeError(f"Android runtime service registration is unsupported on {system}.")


def run_forever(config: Config) -> None:
    store = CredentialStore("MonkeyBotAndroidRuntimeAgent")
    while True:
        try:
            result = send_runtime_heartbeat(config, store)
            print(json.dumps({"success": True, "instance_id": config.instance_id,
                              "observed_at": result["runtime"]["observed_at"]}), flush=True)
        except Exception as exc:
            print(json.dumps({"success": False, "error": str(exc)[:300]}), file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--adb-serial", default=None, help="Inspect an Android guest through ADB; omit only inside Termux.")
    parser.add_argument("--interval", type=int, default=None)
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--watchdog", action="store_true", help="relaunch Ant Legion when it is not foreground")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--install-service", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not args.adb_serial and not is_android_runtime():
            raise ValueError("Provide --adb-serial when running this agent on a Windows/Linux/macOS host.")
        config = Config.from_args(args)
        if args.install_service:
            print(json.dumps(install_service(config), indent=2))
            return 0
        if args.once:
            print(json.dumps(send_runtime_heartbeat(config), indent=2))
            return 0
        run_forever(config)
        return 0
    except (ValueError, CredentialStoreError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"success": False, "error": str(exc)[:500]}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
