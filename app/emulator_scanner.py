"""Windows host discovery for Android emulator instances.

The scanner is observational by default. It never starts an emulator during discovery;
launching is an explicit API action and is currently supported for LDPlayer only.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

WINDOWS_ONLY = os.name == "nt"
_VALID_PORT = re.compile(r"^\d{1,5}$")


def _quiet_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(argv: list[str], timeout: int = 12) -> str:
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
            creationflags=_quiet_flags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (result.stdout or "") + "\n" + (result.stderr or "")


def parse_ldconsole_list2(output: str, console_path: str) -> list[dict[str, Any]]:
    """Parse LDPlayer list2 rows: index,title,window handles,started,pids,..."""
    records = []
    for line in (output or "").splitlines():
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 5 or not fields[0].isdigit() or fields[4] not in {"0", "1"}:
            continue
        index = int(fields[0])
        title = fields[1] or f"LDPlayer-{index}"
        records.append({
            "discovery_key": f"ldplayer:{str(Path(console_path)).lower()}:{index}",
            "name": title,
            "provider": "LDPlayer",
            "emulator_engine": "LDPlayer",
            "emulator_index": index,
            "adb_port": None,
            "emulator_state": "running" if fields[4] == "1" else "stopped",
            "status": "online" if fields[4] == "1" else "offline",
            "endpoint": None,
            "console_path": str(Path(console_path)),
        })
    return records


def parse_adb_devices(output: str, adb_path: str) -> list[dict[str, Any]]:
    """Parse adb devices -l, retaining only device serials and reported state."""
    engine = "ADB"
    lower_path = str(adb_path).lower()
    if "bluestacks" in lower_path:
        engine = "BlueStacks"
    elif "memu" in lower_path or "microvirt" in lower_path:
        engine = "MEmu"
    elif "ldplayer" in lower_path or "ldconsole" in lower_path:
        engine = "LDPlayer"
    records = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith(("list of devices", "* daemon")):
            continue
        parts = line.split()
        if len(parts) < 2 or parts[1] not in {"device", "offline", "unauthorized", "no permissions"}:
            continue
        serial, adb_state = parts[0], parts[1]
        port = None
        tcp_match = re.search(r":(\d+)$", serial)
        emulator_match = re.fullmatch(r"emulator-(\d+)", serial)
        if tcp_match and _VALID_PORT.fullmatch(tcp_match.group(1)):
            candidate = int(tcp_match.group(1))
            if 1 <= candidate <= 65535:
                port = candidate
        elif emulator_match:
            # Android emulator serial uses console port; ADB listens on the next port.
            candidate = int(emulator_match.group(1)) + 1
            if 1 <= candidate <= 65535:
                port = candidate
        model = next((part.split(":", 1)[1] for part in parts[2:] if part.startswith("model:")), "")
        running = adb_state == "device"
        records.append({
            "discovery_key": f"adb:{engine.lower()}:{serial.lower()}",
            "name": model.replace("_", " ") or serial,
            "provider": engine,
            "emulator_engine": engine,
            "emulator_index": None,
            "adb_port": port,
            "emulator_state": "running" if running else "stopped",
            "status": "online" if running else "offline",
            "endpoint": serial,
            "console_path": None,
        })
    return records


def _registry_install_roots() -> list[Path]:
    if not WINDOWS_ONLY:
        return []
    roots: list[Path] = []
    try:
        import winreg
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, key_path in keys:
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    count = winreg.QueryInfoKey(key)[0]
                    for i in range(count):
                        try:
                            sub_name = winreg.EnumKey(key, i)
                            with winreg.OpenKey(key, sub_name) as sub:
                                display = str(winreg.QueryValueEx(sub, "DisplayName")[0]).lower()
                                if not any(term in display for term in ("ldplayer", "bluestacks", "memu")):
                                    continue
                                try:
                                    value = winreg.QueryValueEx(sub, "InstallLocation")[0]
                                    if value:
                                        roots.append(Path(str(value)))
                                except OSError:
                                    pass
                        except OSError:
                            continue
            except OSError:
                continue
    except ImportError:
        return []
    return roots


def _known_roots() -> list[Path]:
    env_names = ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "ProgramData", "USERPROFILE")
    roots = [Path(os.environ[name]) for name in env_names if os.environ.get(name)]
    roots.append(Path(os.environ.get("SystemDrive", "C:") + "\\"))
    roots += [Path(os.environ[name]) for name in ("LDPLAYER_HOME", "LDPLAYER9_HOME", "LDPLAYER4_HOME", "MEMU_HOME", "BLUESTACKS_HOME") if os.environ.get(name)]
    roots += _registry_install_roots()
    bases = list(roots)
    for root in bases:
        roots.extend([
            root / "LDPlayer", root / "LDPlayer" / "LDPlayer9", root / "LDPlayer" / "LDPlayer4",
            root / "LDPlayer9", root / "LDPlayer4", root / "BlueStacks_nxt",
            root / "BlueStacks", root / "Microvirt" / "MEmu", root / "Microvirt" / "MEmuHyperv",
            root / "MEmu", root / "MEmuHyperv",
            root / "Android" / "Sdk" / "platform-tools",
        ])
    unique = []
    seen = set()
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _find_executables(names: tuple[str, ...]) -> list[Path]:
    found: dict[str, Path] = {}
    for name in names:
        path = shutil.which(name)
        if path:
            found[str(Path(path).resolve()).lower()] = Path(path)
    for root in _known_roots():
        for name in names:
            candidate = root / name
            if candidate.is_file():
                found[str(candidate.resolve()).lower()] = candidate
    return list(found.values())


def _ldplayer_adb_port(console: Path, index: int) -> int | None:
    output = _run([
        str(console), "adb", "--index", str(index),
        "--command", "shell getprop service.adb.tcp.port",
    ])
    candidates = re.findall(r"(?<!\d)(\d{1,5})(?!\d)", output)
    for raw in reversed(candidates):
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    return None


def scan_host_emulators() -> list[dict[str, Any]]:
    """Scan supported Windows installs. Returns [] on non-Windows hosts."""
    if not WINDOWS_ONLY:
        return []
    discovered: list[dict[str, Any]] = []
    ld_consoles = _find_executables(("ldconsole.exe", "dnconsole.exe"))
    ld_ports: set[int] = set()
    for console in ld_consoles:
        output = _run([str(console), "list2"])
        for record in parse_ldconsole_list2(output, str(console)):
            port = _ldplayer_adb_port(console, int(record["emulator_index"]))
            record["adb_port"] = port
            if port:
                ld_ports.add(port)
            discovered.append(record)

    adb_paths = _find_executables(("adb.exe", "HD-Adb.exe"))
    for adb in adb_paths:
        for record in parse_adb_devices(_run([str(adb), "devices", "-l"]), str(adb)):
            if record["adb_port"] in ld_ports:
                continue
            discovered.append(record)

    unique: dict[str, dict[str, Any]] = {}
    for record in discovered:
        unique[record["discovery_key"]] = record
    return list(unique.values())


def launch_ldplayer_instance(console_path: str, index: int) -> None:
    """Launch one existing LDPlayer instance without a shell command interpreter."""
    console = Path(console_path)
    if console.name.lower() not in {"ldconsole.exe", "dnconsole.exe"}:
        raise ValueError("The selected executable is not an LDPlayer console.")
    if not console.is_file():
        raise FileNotFoundError("The discovered LDPlayer console executable is no longer available.")
    subprocess.Popen(
        [str(console), "launch", "--index", str(int(index))],
        cwd=str(console.parent), shell=False, close_fds=True,
        creationflags=_quiet_flags(),
    )


def _find_adb_for_console(console_path: str) -> Path:
    console = Path(console_path)
    candidates = [console.parent / "adb.exe", console.parent.parent / "adb.exe"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = _find_executables(("adb.exe",))
    if not found:
        raise FileNotFoundError("ADB executable was not found beside LDPlayer or in the Windows Android tools paths.")
    console_root = str(console.parent).lower()
    return next((path for path in found if str(path).lower().startswith(console_root)), found[0])


def select_ant_legion_package(package_output: str, preferred: str | None = None) -> str:
    packages = {
        line.strip().removeprefix("package:").strip()
        for line in (package_output or "").splitlines()
        if line.strip().startswith("package:")
    }
    configured = (preferred or os.getenv("MONKEY_BOT_ANT_LEGION_PACKAGE", "com.global.antgame")).strip()
    if configured and configured in packages:
        return configured
    if "com.global.antgame" in packages:
        return "com.global.antgame"
    likely = sorted(
        package for package in packages
        if "ant" in package.lower() and any(term in package.lower() for term in ("game", "legion"))
    )
    if len(likely) == 1:
        return likely[0]
    if not likely:
        raise RuntimeError("Ant Legion is not installed on this emulator (no supported Ant Legion package was found).")
    raise RuntimeError("Multiple Ant Legion-like packages are installed. Set MONKEY_BOT_ANT_LEGION_PACKAGE to the intended package name.")


def _adb_result(adb: Path, args: list[str], timeout: int = 12):
    return subprocess.run(
        [str(adb), *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, check=False, creationflags=_quiet_flags(),
    )


def open_ant_legion_for_instance(
    console_path: str, index: int, adb_port: int | None,
    *, timeout_seconds: int = 120,
) -> dict[str, str]:
    """Wait for Android boot, settle for five seconds, then open Ant Legion."""
    if adb_port is None or isinstance(adb_port, bool) or not 1 <= int(adb_port) <= 65535:
        raise ValueError("This LDPlayer slot has no valid ADB port. Scan PC Emulators again.")
    adb = _find_adb_for_console(console_path)
    if adb.name.lower() not in {"adb.exe", "hd-adb.exe"}:
        raise ValueError("The discovered Android bridge is not a supported ADB executable.")
    serial = f"127.0.0.1:{int(adb_port)}"
    connect = _adb_result(adb, ["connect", serial], timeout=10)
    connect_output = (connect.stdout or "") + (connect.stderr or "")
    if connect.returncode != 0 and "already connected" not in connect_output.lower():
        raise RuntimeError("ADB could not connect to the selected LDPlayer slot.")
    deadline = time.monotonic() + max(5, int(timeout_seconds))
    booted = False
    while time.monotonic() < deadline:
        state = _adb_result(adb, ["-s", serial, "get-state"], timeout=8)
        if state.returncode == 0 and (state.stdout or "").strip() == "device":
            boot = _adb_result(adb, ["-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=8)
            if boot.returncode == 0 and (boot.stdout or "").strip() == "1":
                booted = True
                break
        time.sleep(2)
    if not booted:
        raise TimeoutError("LDPlayer did not report Android boot-complete within the readiness window.")
    # Keep this explicit stabilization cooldown after Android reports boot-complete.
    time.sleep(5)
    package_result = _adb_result(adb, ["-s", serial, "shell", "pm", "list", "packages"], timeout=15)
    if package_result.returncode != 0:
        raise RuntimeError("ADB could not enumerate installed Android packages.")
    package_name = select_ant_legion_package(package_result.stdout or "")
    launch_result = _adb_result(adb, [
        "-s", serial, "shell", "monkey", "-p", package_name,
        "-c", "android.intent.category.LAUNCHER", "1",
    ], timeout=20)
    launch_output = (launch_result.stdout or "") + (launch_result.stderr or "")
    if launch_result.returncode != 0 or "No activities found" in launch_output:
        raise RuntimeError("Android found the Ant Legion package, but its launcher activity could not be started.")
    return {"serial": serial, "package_name": package_name, "status": "launched"}
