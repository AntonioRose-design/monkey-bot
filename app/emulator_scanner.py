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

def wait_for_ldplayer_adb_port(
    console_path: str,
    index: int,
    *,
    timeout_seconds: int = 120,
    poll_seconds: float = 2.0,
) -> int:
    """Resolve a stopped LDPlayer instance's ADB port after its console starts."""
    console = Path(console_path)
    executable_name = str(console_path).replace("\\", "/").rsplit("/", 1)[-1].lower()
    if executable_name not in {"ldconsole.exe", "dnconsole.exe"}:
        raise ValueError("The selected executable is not an LDPlayer console.")
    deadline = time.monotonic() + max(1, int(timeout_seconds))
    while time.monotonic() < deadline:
        output = _run([
            str(console), "adb", "--index", str(int(index)),
            "--command", "shell getprop service.adb.tcp.port",
        ], timeout=10)
        candidates = re.findall(r"(?<!\d)(\d{1,5})(?!\d)", output)
        for raw in reversed(candidates):
            port = int(raw)
            # Exclude the ADB server's default TCP port; return the instance port.
            if 1024 <= port <= 65535 and port != 5037:
                return port
        time.sleep(max(0.25, float(poll_seconds)))
    raise TimeoutError(f"LDPlayer instance {int(index)} did not expose its ADB port within {int(timeout_seconds)} seconds.")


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
    executable_name = str(console_path).replace("\\", "/").rsplit("/", 1)[-1].lower()
    if executable_name not in {"ldconsole.exe", "dnconsole.exe"}:
        raise ValueError("The selected executable is not an LDPlayer console.")
    if not console.is_file():
        raise FileNotFoundError("The discovered LDPlayer console executable is no longer available.")
    subprocess.Popen(
        [str(console), "launch", "--index", str(int(index))],
        cwd=str(console.parent), shell=False, close_fds=True,
        creationflags=_quiet_flags(),
    )


def find_adb_executable(console_path: str | None = None) -> Path:
    """Find the ADB client paired with LDPlayer or available on the Windows host."""
    candidates: list[Path] = []
    if console_path:
        parent = Path(console_path).parent
        candidates.extend((parent / "adb.exe", parent / "adb" / "adb.exe"))
        for ancestor in (parent.parent, parent.parent.parent):
            candidates.append(ancestor / "adb.exe")
    for name in ("adb.exe", "adb"):
        located = shutil.which(name)
        if located:
            candidates.append(Path(located))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    for candidate in _find_executables(("adb.exe",)):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Android Debug Bridge (adb.exe) was not found beside LDPlayer or on PATH.")


def _run_adb(adb_path: str | Path, serial: str, args: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(adb_path), "-s", serial, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False, creationflags=_quiet_flags(),
    )


def wait_for_adb_device(
    adb_path: str | Path,
    port: int,
    timeout_seconds: int = 120,
    poll_seconds: float = 2.0,
) -> str:
    """Connect to and wait for the LDPlayer ADB transport to report the device state."""
    if not 1 <= int(port) <= 65535:
        raise ValueError("A valid LDPlayer ADB port is required before starting Ant Legion.")
    serial = f"127.0.0.1:{int(port)}"
    try:
        subprocess.run(
            [str(adb_path), "connect", serial],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, check=False, creationflags=_quiet_flags(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("ADB could not connect to " + serial + ".") from exc

    deadline = time.monotonic() + max(1, int(timeout_seconds))
    last_state = "not responding"
    while time.monotonic() < deadline:
        try:
            result = _run_adb(adb_path, serial, ["get-state"], timeout=8)
            last_state = (result.stdout or result.stderr or "").strip()
            if result.returncode == 0 and last_state == "device":
                return serial
        except (OSError, subprocess.TimeoutExpired):
            last_state = "not responding"
        time.sleep(max(0.25, float(poll_seconds)))
    raise TimeoutError(f"LDPlayer ADB device {serial} did not become ready (last state: {last_state}).")


def detect_ant_legion_package(adb_path: str | Path, serial: str) -> str:
    """Prefer the global package and otherwise accept one unambiguous Ant Legion variant."""
    result = _run_adb(adb_path, serial, ["shell", "pm", "list", "packages"], timeout=30)
    if result.returncode != 0:
        raise RuntimeError("Android package discovery failed: " + (result.stderr or result.stdout or "ADB error").strip()[:300])
    packages = sorted({
        match.group(1).strip()
        for line in (result.stdout or "").splitlines()
        if (match := re.match(r"\s*package:([A-Za-z0-9_.]+)", line))
    })
    if "com.global.antgame" in packages:
        return "com.global.antgame"
    candidates = [
        package for package in packages
        if "ant" in package.casefold()
        and ("legion" in package.casefold() or "antgame" in package.casefold())
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise FileNotFoundError("Ant Legion is not installed on this emulator. No Ant Legion package was found.")
    raise RuntimeError("More than one Ant Legion package variant was found; install/select the intended package: " + ", ".join(candidates[:8]))


def launch_ant_legion(
    adb_path: str | Path,
    port: int,
    *,
    ready_timeout_seconds: int = 120,
    stabilization_seconds: int = 5,
) -> dict[str, str]:
    """Wait for Android, stabilize for five seconds, then open Ant Legion."""
    serial = wait_for_adb_device(adb_path, port, timeout_seconds=ready_timeout_seconds)
    # Explicit cooldown requested so Android finishes boot services before app launch.
    time.sleep(max(0, int(stabilization_seconds)))
    package = detect_ant_legion_package(adb_path, serial)
    result = _run_adb(
        adb_path, serial,
        ["shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"],
        timeout=30,
    )
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode != 0 or "Events injected: 1" not in output:
        raise RuntimeError("ADB could not open Ant Legion (" + package + "): " + output.strip()[:300])
    return {"serial": serial, "package": package, "launch_output": output.strip()[:300]}
