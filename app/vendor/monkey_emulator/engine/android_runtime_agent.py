"""Read and optionally recover Ant Legion guest runtime state over local ADB.

This module is scoped to Monkey Emulator's loopback-only guest ports. It does not
attempt to inspect or control physical devices. The watchdog only relaunches the
game's verified launcher activity; it never performs game-play actions.
"""
from __future__ import annotations

import re
import subprocess
import time

from engine import ant_legion_runtime as runtime

# Reuse the runtime's Windows CREATE_NO_WINDOW process wrapper for ADB calls.
run_hidden = runtime._run_hidden


PACKAGE = "com.global.antgame"
RESUMED_ACTIVITY_MARKERS = ("ResumedActivity", "mResumedActivity", "topResumedActivity")


def _run(adb: str, serial: str, *args: str, timeout: int = 8) -> str:
    result = run_hidden(
        [str(adb), "-s", serial, "shell", *[str(value) for value in args]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(2, min(int(timeout), 30)),
        check=False,
    )
    if result.returncode:
        return ""
    return (result.stdout or "").strip()


def _foreground(package: str, activity_dump: str) -> bool:
    return package in activity_dump and any(marker in activity_dump for marker in RESUMED_ACTIVITY_MARKERS)


def probe_guest(adb: str, serial: str, watchdog: bool = False) -> dict:
    """Inspect a reachable local ADB guest and optionally restart a stopped game."""
    if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", str(serial or "")):
        raise ValueError("Only a loopback Monkey Emulator ADB serial is supported.")
    port = int(serial.rsplit(":", 1)[1])
    if not 1024 <= port <= 65535:
        raise ValueError("ADB serial port must be between 1024 and 65535.")

    state = run_hidden(
        [str(adb), "-s", serial, "get-state"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=10, check=False,
    )
    if state.returncode != 0 or (state.stdout or "").strip() != "device":
        return {
            "serial": serial, "adb_connected": False, "android_boot_completed": False,
            "ant_legion_installed": False, "process_running": False,
            "foreground": False, "watchdog_enabled": bool(watchdog),
            "watchdog_restarted": False, "reason": "adb_guest_unavailable",
            "checked_at": int(time.time()),
        }

    boot_completed = _run(adb, serial, "getprop", "sys.boot_completed", timeout=5) == "1"
    package_dump = _run(adb, serial, "dumpsys", "package", PACKAGE, timeout=12) if boot_completed else ""
    installed = bool(package_dump and ("versionName=" in package_dump or "versionCode=" in package_dump))
    version_name = re.search(r"versionName=([^\s]+)", package_dump)
    version_code = re.search(r"versionCode=(\d+)", package_dump)
    pid = _run(adb, serial, "pidof", PACKAGE, timeout=4) if installed else ""
    process_running = bool(pid)
    activity_dump = _run(adb, serial, "dumpsys", "activity", "activities", timeout=8) if installed else ""
    foreground = _foreground(PACKAGE, activity_dump)
    restarted = False

    if watchdog and boot_completed and installed and not process_running:
        launch = run_hidden(
            [str(adb), "-s", serial, "shell", "am", "start", "-a",
             "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
             "-p", PACKAGE],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, check=False,
        )
        if launch.returncode != 0:
            run_hidden(
                [str(adb), "-s", serial, "shell", "monkey", "-p", PACKAGE,
                 "-c", "android.intent.category.LAUNCHER", "1"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, check=False,
            )
        time.sleep(1)
        pid = _run(adb, serial, "pidof", PACKAGE, timeout=4)
        process_running = bool(pid)
        activity_dump = _run(adb, serial, "dumpsys", "activity", "activities", timeout=8)
        foreground = _foreground(PACKAGE, activity_dump)
        restarted = process_running

    whitelist = _run(adb, serial, "dumpsys", "deviceidle", "whitelist", timeout=8)
    battery = _run(adb, serial, "dumpsys", "battery", timeout=5)
    return {
        "serial": serial,
        "adb_connected": True,
        "android_boot_completed": boot_completed,
        "android_release": _run(adb, serial, "getprop", "ro.build.version.release", timeout=5),
        "android_sdk": _run(adb, serial, "getprop", "ro.build.version.sdk", timeout=5),
        "package": PACKAGE,
        "ant_legion_installed": installed,
        "version_name": version_name.group(1) if version_name else None,
        "version_code": int(version_code.group(1)) if version_code else None,
        "process_running": process_running,
        "process_id": pid.split()[0] if pid else None,
        "foreground": foreground,
        "watchdog_enabled": bool(watchdog),
        "watchdog_restarted": restarted,
        "termux_doze_exempt": "com.termux" in whitelist,
        "battery_state_available": bool(battery),
        "reason": "ready" if boot_completed and installed else
                  "android_boot_pending" if not boot_completed else "ant_legion_not_installed",
        "checked_at": int(time.time()),
    }


def probe_instance(instance_id: str, watchdog: bool = False) -> dict:
    """Resolve an existing Monkey Emulator instance and inspect its local ADB guest."""
    item = runtime._find(instance_id)
    if not item.get("running"):
        return {
            "instance_id": instance_id, "serial": f"127.0.0.1:{int(item['adb_port'])}",
            "adb_connected": False, "android_boot_completed": False,
            "ant_legion_installed": False, "process_running": False,
            "foreground": False, "watchdog_enabled": bool(watchdog),
            "watchdog_restarted": False, "reason": "qemu_instance_stopped",
            "checked_at": int(time.time()),
        }
    serial = f"127.0.0.1:{int(item['adb_port'])}"
    adb = runtime.adb_binary()
    try:
        run_hidden([adb, "connect", serial], capture_output=True, text=True,
                       timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"instance_id": instance_id, **probe_guest(adb, serial, watchdog=watchdog)}
