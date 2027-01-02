"""Windows host discovery for Android emulator instances.

The scanner is strictly read-only with respect to emulator configuration files.
It discovers LDPlayer, BlueStacks 5, MEmu, Nox, and generic ADB devices; launching
is an explicit API action routed through each supported provider's native manager.
"""
from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .process_utils import popen_visible, run_hidden, run_visible
from .fleet_canonical import canonical_fleet

WINDOWS_ONLY = os.name == "nt"
LINUX_HOST = sys.platform.startswith("linux")
_VALID_PORT = re.compile(r"^\d{1,5}$")


def _quiet_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_with_status(argv: list[str], timeout: int = 12) -> tuple[str, bool]:
    """Run a host command and preserve whether it completed successfully."""
    try:
        result = run_hidden(
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "", False
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    return output, result.returncode == 0


def _run(argv: list[str], timeout: int = 12) -> str:
    return _run_with_status(argv, timeout)[0]


def parse_ldconsole_list2(output: str, console_path: str) -> list[dict[str, Any]]:
    """Parse LDPlayer list2 rows: index,title,window handles,started,pids,..."""
    records = []
    for line in (output or "").splitlines():
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 5 or not fields[0].isdigit() or fields[4] not in {"0", "1"}:
            continue
        index = int(fields[0])
        title = fields[1].strip()
        # list2 is authoritative: an empty title is not a real named instance.
        if not title:
            continue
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
    elif "nox" in lower_path:
        engine = "Nox"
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
            "adb_serial": serial,
            "adb_state": adb_state,
            "console_path": None,
        })
    return records


def _registry_install_roots() -> list[Path]:
    """Read emulator installation directories from Windows registry (never write registry)."""
    if not WINDOWS_ONLY:
        return []
    roots: list[Path] = []
    try:
        import winreg
    except ImportError:
        return roots

    keys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\BlueStacks_nxt"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\BlueStacks_nxt"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Nox"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microvirt"),
    ]
    for hive, key_path in keys:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                values = {}
                for value_name in ("InstallDir", "InstallLocation", "InstallPath"):
                    try:
                        value = winreg.QueryValueEx(key, value_name)[0]
                        if value:
                            values[value_name] = str(value)
                    except OSError:
                        pass
                if values:
                    roots.extend(Path(value) for value in values.values())
                count = winreg.QueryInfoKey(key)[0]
                for i in range(count):
                    try:
                        sub_name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, sub_name) as sub:
                            display = str(
                                winreg.QueryValueEx(sub, "DisplayName")[0]
                            ).casefold()
                            if not any(
                                term in display for term in
                                ("ldplayer", "bluestacks", "memu", "nox")
                            ):
                                continue
                            for value_name in ("InstallDir", "InstallLocation", "InstallPath"):
                                try:
                                    value = winreg.QueryValueEx(sub, value_name)[0]
                                    if value:
                                        roots.append(Path(str(value)))
                                except OSError:
                                    continue
                    except OSError:
                        continue
        except OSError:
            continue
    return roots

def _known_roots() -> list[Path]:
    """Return likely emulator directories using environment, defaults, and registry hints."""
    env_names = (
        "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "ProgramData",
        "USERPROFILE",
    )
    roots = [Path(os.environ[name]) for name in env_names if os.environ.get(name)]
    roots.append(Path(os.environ.get("SystemDrive", "C:") + "\\"))
    for name in (
        "LDPLAYER_HOME", "LDPLAYER9_HOME", "LDPLAYER4_HOME", "MEMU_HOME",
        "BLUESTACKS_HOME", "BLUESTACKS_DATA_DIR", "NOX_HOME",
    ):
        if os.environ.get(name):
            roots.append(Path(os.environ[name]))
    roots += _registry_install_roots()

    expanded = list(roots)
    for root in roots:
        expanded.extend([
            root / "LDPlayer", root / "LDPlayer" / "LDPlayer9",
            root / "LDPlayer" / "LDPlayer14", root / "LDPlayer" / "LDPlayer4",
            root / "LDPlayer9", root / "LDPlayer14", root / "LDPlayer4",
            root / "BlueStacks_nxt", root / "BlueStacks_nxt" / "Engine",
            root / "BlueStacks", root / "Microvirt" / "MEmu",
            root / "Microvirt" / "MEmuHyperv", root / "MEmu",
            root / "MEmuHyperv", root / "Nox", root / "Nox" / "bin",
            root / "NoxPlayer" / "bin", root / "Program Files" / "Nox" / "bin",
            root / "Program Files (x86)" / "Nox" / "bin",
            root / "Android" / "Sdk" / "platform-tools",
        ])
    unique: list[Path] = []
    seen: set[str] = set()
    for root in expanded:
        key = str(root).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _find_executables(names: tuple[str, ...]) -> list[Path]:
    """Find known executable names in likely roots without recursively walking user data."""
    found: dict[str, Path] = {}
    for name in names:
        path = shutil.which(name)
        if path:
            candidate = Path(path)
            found[str(candidate.resolve()).casefold()] = candidate

    for root in _known_roots():
        for candidate in (
            root / name for name in names
        ):
            if candidate.is_file():
                found[str(candidate.resolve()).casefold()] = candidate
        # Provider launchers and ADB tools are often one directory below InstallDir.
        for folder in ("bin", "Engine", "HD-Player", "Nox", "MEmu"):
            for name in names:
                candidate = root / folder / name
                if candidate.is_file():
                    found[str(candidate.resolve()).casefold()] = candidate
    return list(found.values())


def _remember_tool_directory(directory: Path) -> None:
    """Expose a discovered tool directory to child processes without PATH duplication."""
    try:
        resolved = str(directory.resolve())
    except OSError:
        return
    current = os.environ.get("PATH", "")
    existing = {os.path.normcase(os.path.abspath(item)) for item in current.split(os.pathsep) if item}
    if os.path.normcase(os.path.abspath(resolved)) not in existing:
        os.environ["PATH"] = resolved + (os.pathsep + current if current else "")


def _remember_shared_adb(path: str | Path) -> str:
    """Export the exact discovered ADB executable to the bundled runtime."""
    resolved = str(Path(path).resolve())
    os.environ["MONKEY_EMULATOR_ADB"] = resolved
    _remember_tool_directory(Path(resolved).parent)
    return resolved


def _established_canonical_adb() -> str | None:
    """The canonical binary already established for this process, if any.

    Only a remembered MONKEY_EMULATOR_ADB that still exists counts as
    established.  A fresh host search is NOT established canonical: it
    can turn up an unrelated PATH adb, and letting that override a
    caller-verified provider binary (or a test fixture) is what broke
    the resolvers on CI runners that ship their own adb.
    """
    configured = os.environ.get("MONKEY_EMULATOR_ADB", "").strip()
    if configured and Path(configured).is_file():
        return _remember_shared_adb(configured)
    return None


def find_monkeybot_adb() -> str | None:
    """Resolve the ONE canonical ADB binary for this process.

    Two adb binaries (LDPlayer's bundled server v36 and a PATH
    platform-tools v41) share server port 5037 and kill each other's
    server on every invocation -- "adb server version doesn't match;
    killing... device not found" mid-routine.  The first binary
    resolved wins process-wide via MONKEY_EMULATOR_ADB, and LDPlayer's
    bundled adb outranks PATH so the fleet and MonkeyEmu agree.
    """
    established = _established_canonical_adb()
    if established:
        return established
    if WINDOWS_ONLY:
        for console in _find_executables(("ldconsole.exe", "dnconsole.exe")):
            for candidate in (console.parent / "adb.exe", console.parent / "adb" / "adb.exe", console.parent.parent / "adb.exe"):
                if candidate.is_file():
                    return _remember_shared_adb(candidate)
    found = shutil.which("adb.exe") or shutil.which("adb")
    if found:
        return _remember_shared_adb(found)

    if LINUX_HOST and not WINDOWS_ONLY:
        found = _linux_adb_path()
        return _remember_shared_adb(found) if found else None

    if WINDOWS_ONLY:
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        winget_root = local / "Microsoft" / "WinGet" / "Packages"
        roots = [
            local / "Android" / "Sdk" / "platform-tools",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Android" / "platform-tools",
        ]
        if winget_root.is_dir():
            roots.extend(winget_root.glob("Google.PlatformTools_*"))
        for root in roots:
            candidate = next((p for p in (root / "adb.exe", root / "platform-tools" / "adb.exe") if p.is_file()), None)
            if candidate:
                return _remember_shared_adb(candidate)

        # Keep the fleet scanner's provider-specific ADB choices authoritative.
        for console in _find_executables(("ldconsole.exe", "dnconsole.exe")):
            for candidate in (console.parent / "adb.exe", console.parent / "adb" / "adb.exe", console.parent.parent / "adb.exe"):
                if candidate.is_file():
                    return _remember_shared_adb(candidate)

        for player in _find_executables(("HD-Player.exe",)):
            try:
                blue_adb = find_adb_for_bluestacks(str(player))
                if blue_adb:
                    return _remember_shared_adb(blue_adb)
            except (OSError, FileNotFoundError, RuntimeError):
                continue

    candidates = _find_executables(("adb.exe", "adb", "HD-Adb.exe", "nox_adb.exe"))
    if candidates:
        candidates.sort(key=lambda p: (
            0 if ("platform-tools" in str(p).casefold()
                  or "ldplayer" in str(p).casefold()
                  or "bluestacks" in str(p).casefold()
                  or p.name.casefold() in {"hd-adb.exe", "nox_adb.exe"}) else 1
        ))
        return _remember_shared_adb(candidates[0])
    return None

def _canonical_adb_devices() -> tuple[str | None, str]:
    """``devices -l`` via the ONE canonical adb binary, exactly once.

    Discovery must never poll every adb binary on the host: LDPlayer's
    adb.exe (server v41) and Nox's nox_adb.exe (server v36) share server
    port 5037, so each invocation kills the other's server and the
    device registration vanishes mid-scan ("adb server version doesn't
    match; killing... device '127.0.0.1:5559' not found", Beard of Oz
    2026-12-27).  Provider-specific binaries (HD-Adb.exe, nox_adb.exe)
    are not invoked for discovery at all; the canonical binary sees
    every transport already connected to the shared server.
    """
    adb = find_monkeybot_adb()
    if not adb:
        return None, ""
    return adb, _run([adb, "devices", "-l"])

def _enforce_canonical_adb(adb_path: str | Path | None) -> Path | None:
    """One binary process-wide, without a fresh search overriding proof.

    An established canonical binary wins over any caller-supplied
    provider binary: a caller passing HD-Adb.exe/nox_adb.exe after the
    fleet canonical is known would otherwise fight its server on
    shared port 5037, including kill-server/start-server on version
    mismatch.  When nothing is established yet, a caller-verified
    binary becomes the canonical one (remembered resolved) instead of
    a fresh host search overriding it with an unrelated PATH adb --
    that search-first override broke resolve_tcp/resolve_ldplayer on
    hosts (CI runners) whose PATH adb differs from the verified
    provider binary.  With no caller binary, canonical discovery runs.
    The caller spelling is returned so identity-registry keys keep
    matching the path the caller verified.
    """
    established = _established_canonical_adb()
    if established:
        return Path(established)
    if adb_path and Path(adb_path).is_file():
        _remember_shared_adb(adb_path)
        return Path(adb_path)
    canonical = find_monkeybot_adb()
    if canonical:
        return Path(canonical)
    return Path(adb_path) if adb_path else None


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


def _drive_roots() -> list[Path]:
    """Return mounted drive roots on Windows (including secondary data drives)."""
    roots = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        candidate = Path(f"{letter}:\\")
        try:
            if candidate.is_dir():
                roots.append(candidate)
        except OSError:
            continue
    return roots


def _scan_ldplayer_filesystem() -> tuple[list[Path], dict[str, list[Path]]]:
    """Find LDPlayer console executables using filesystem paths only (read-only)."""
    consoles: dict[str, Path] = {}
    search_roots: dict[str, Path] = {}
    for drive in _drive_roots():
        ldplayer_root = drive / "LDPlayer"
        if ldplayer_root.is_dir():
            search_roots[str(ldplayer_root.resolve()).casefold()] = ldplayer_root

    for root in _known_roots():
        candidate = root if root.name.casefold().startswith("ldplayer") else root / "LDPlayer"
        try:
            if candidate.is_dir():
                search_roots[str(candidate.resolve()).casefold()] = candidate
            if root.name.casefold().startswith("ldplayer") and root.is_dir():
                search_roots[str(root.resolve()).casefold()] = root
        except OSError:
            continue

    for root in search_roots.values():
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        candidates = [root, *[child for child in children if child.is_dir()]]
        for install_root in candidates:
            try:
                for current, dirs, files in os.walk(
                    str(install_root), topdown=True, onerror=lambda _error: None
                ):
                    dirs[:] = [
                        name for name in dirs
                        if name.casefold() not in {
                            "$recycle.bin", "system volume information", "windows",
                            "winsxs", "windowsapps", "node_modules", ".git",
                            "__pycache__", ".venv", "venv",
                        }
                    ]
                    lowered = {name.casefold(): name for name in files}
                    for executable in ("ldconsole.exe", "dnconsole.exe"):
                        actual = lowered.get(executable)
                        if actual:
                            path = Path(current) / actual
                            consoles[str(path.resolve()).casefold()] = path
            except OSError:
                continue
    return list(consoles.values()), {}

def _config_instance_name(path: Path) -> str:
    """Extract a useful VM title from common LDPlayer config key/value formats."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            content = handle.read()
    except OSError:
        return f"LDPlayer-{_config_instance_index(path)}"
    for pattern in (
        r'(?im)^\s*(?:vm_name|name|title|computer_name)\s*=\s*["\']?([^\r\n"\']+)',
        r'(?im)^\s*(?:vm_name|name|title)\s*:\s*["\']?([^\r\n"\']+)',
    ):
        match = re.search(pattern, content)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return f"LDPlayer-{_config_instance_index(path)}"


def _config_instance_index(path: Path) -> int | None:
    match = re.fullmatch(r"leidian(\d+)\.config", path.name, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def ldplayer_config_path(console_path: str | Path, index: int) -> Path:
    """Return the existing LDPlayer per-instance config path; the caller opens it read-only."""
    return Path(console_path).parent / "vms" / "config" / f"leidian{int(index)}.config"


def read_ldplayer_adb_status(config_path: str | Path) -> tuple[str, str]:
    """Inspect LDPlayer's local-ADB flag in read-only mode; never alter the file."""
    path = Path(config_path)
    if not path.is_file():
        return (
            "unknown",
            "LDPlayer config was not found; verify 'Open local connection' in emulator settings.",
        )
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            content = handle.read()
    except OSError as exc:
        return ("unknown", f"Could not read LDPlayer ADB settings: {exc}")

    patterns = (
        r'["\']?basicSettings\.adbDebug["\']?\s*[:=]\s*["\']?([01])',
        r'["\']?basicSettings["\']?\s*:\s*\{[^}]*?["\']?adbDebug["\']?\s*:\s*["\']?([01])',
    )
    value = None
    for pattern in patterns:
        match = re.search(pattern, content, flags=re.IGNORECASE | re.DOTALL)
        if match:
            value = match.group(1)
            break
    if value == "1":
        return ("enabled", "LDPlayer local ADB connection is enabled.")
    if value == "0":
        return (
            "disabled",
            "ADB debugging is disabled. Enable 'Open local connection' in LDPlayer settings; MonkeyBot will not edit emulator configs.",
        )
    return (
        "unknown",
        "LDPlayer ADB setting could not be identified. Verify 'Open local connection' in emulator settings.",
    )


def _read_bluestacks_conf(path: Path) -> tuple[dict[str, str], str | None]:
    """Read BlueStacks settings as key/value text; no config writes are permitted."""
    if not path.is_file():
        return {}, f"BlueStacks config not found: {path}"
    values: dict[str, str] = {}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith(("#", ";")) or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError as exc:
        return {}, f"Could not read BlueStacks settings: {exc}"
    return values, None


def _find_bluestacks_conf() -> Path | None:
    candidates: list[Path] = []
    data_dir = os.environ.get("ProgramData", r"C:\ProgramData")
    candidates.append(Path(data_dir) / "BlueStacks_nxt" / "bluestacks.conf")
    if os.environ.get("BLUESTACKS_DATA_DIR"):
        candidates.append(Path(os.environ["BLUESTACKS_DATA_DIR"]) / "bluestacks.conf")
    for root in _known_roots():
        candidates.append(root / "bluestacks.conf")
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).casefold()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            return candidate
    return None


def parse_bluestacks_conf(
    content: str, launcher_path: str, adb_path: str | None = None,
    adb_devices_output: str = "", conf_path: str | None = None,
) -> list[dict[str, Any]]:
    """Parse named BlueStacks 5 instances from a read-only bluestacks.conf snapshot."""
    values: dict[str, str] = {}
    for line in (content or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")) or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")

    instance_ids = sorted({
        match.group(1)
        for key in values
        if (match := re.fullmatch(
            r"bst\.instance\.([^.]+)\.display_name", key, flags=re.IGNORECASE
        ))
    })
    global_adb = values.get("bst.enable_adb_access", "1").casefold() not in {
        "0", "false", "no", "disabled",
    }
    attached = {
        row["endpoint"]: row for row in parse_adb_devices(adb_devices_output, adb_path or "HD-Adb.exe")
    }
    records: list[dict[str, Any]] = []
    for order, instance_id in enumerate(instance_ids):
        display_name = values.get(f"bst.instance.{instance_id}.display_name", "").strip()
        if not display_name:
            continue
        raw_port = (
            values.get(f"bst.instance.{instance_id}.adb_port")
            or values.get(f"bst.instance.{instance_id}.status.adb_port")
            or ""
        )
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            continue
        if not 1 <= port <= 65535:
            continue
        serial = f"127.0.0.1:{port}"
        device = attached.get(serial)
        instance_adb = values.get(f"bst.instance.{instance_id}.enable_adb_access")
        enabled = global_adb and instance_adb.casefold() not in {
            "0", "false", "no", "disabled",
        } if instance_adb is not None else global_adb
        if not enabled:
            adb_status = "disabled"
            adb_message = (
                "BlueStacks ADB access is disabled in its settings. Enable ADB in BlueStacks settings; "
                "MonkeyBot will not edit bluestacks.conf."
            )
        elif device and device.get("adb_state") == "device":
            adb_status = "connected"
            adb_message = "BlueStacks ADB device is attached."
        else:
            adb_status = "waiting"
            adb_message = "BlueStacks ADB is configured; the device will be connected when Ant Legion launches."

        records.append({
            "discovery_key": f"bluestacks5:{instance_id}",
            "name": f"[BS5] {display_name}",
            "provider": "BlueStacks",
            "emulator_engine": "BlueStacks",
            "emulator_index": order,
            "adb_port": port,
            "adb_serial": serial if device and device.get("adb_state") == "device" else None,
            "emulator_state": "running" if device and device.get("adb_state") == "device" else "stopped",
            "status": "online" if device and device.get("adb_state") == "device" else "offline",
            "endpoint": serial if device and device.get("adb_state") == "device" else None,
            "console_path": str(Path(launcher_path)),
            "adb_status": adb_status,
            "adb_message": adb_message,
            "provider_badge": "BS5",
            "provider_instance_id": instance_id,
            "config_path": conf_path,
        })
    return records


def parse_memu_listvms(output: str, memuc_path: str) -> list[dict[str, Any]]:
    """Parse MEMUC listvms rows (index,title,window handle,status,pid,...)."""
    records: list[dict[str, Any]] = []
    for line in (output or "").splitlines():
        fields = [part.strip().strip('"') for part in line.split(",")]
        if len(fields) < 2 or not fields[0].isdigit() or not fields[1]:
            continue
        index = int(fields[0])
        raw_state = fields[3].casefold() if len(fields) > 3 else ""
        running = raw_state in {"1", "running", "started", "true", "online"}
        name = fields[1]
        records.append({
            "discovery_key": f"memu:{index}",
            "name": f"[MEmu] {name}",
            "provider": "MEmu",
            "emulator_engine": "MEmu",
            "emulator_index": index,
            "adb_port": None,
            "adb_serial": None,
            "emulator_state": "running" if running else "stopped",
            "status": "online" if running else "offline",
            "endpoint": None,
            "console_path": str(Path(memuc_path)),
            "adb_status": "native",
            "adb_message": "MEmu native launcher is available; ADB is not required to open Ant Legion.",
            "provider_badge": "MEmu",
        })
    return records


def parse_nox_list(output: str, nox_console_path: str) -> list[dict[str, Any]]:
    """Parse NoxConsole list rows: internal instance id, display name, handles, PID."""
    records: list[dict[str, Any]] = []
    for line in (output or "").splitlines():
        fields = [part.strip().strip('"') for part in line.split(",")]
        if len(fields) < 2 or not fields[0] or not fields[1]:
            continue
        internal_id, name = fields[0], fields[1]
        if internal_id.casefold() in {"id", "name", "index"}:
            continue
        if internal_id.isdigit():
            index = int(internal_id)
        elif internal_id.casefold() == "nox":
            index = 0
        else:
            numbered = re.fullmatch(r"(?i)nox[_-]?(\d+)", internal_id)
            index = max(0, int(numbered.group(1)) - 1) if numbered else len(records)
        last = fields[-1]
        running = last.isdigit() and int(last) > 0
        records.append({
            "discovery_key": f"nox:{internal_id}",
            "name": f"[Nox] {name}",
            "provider": "Nox",
            "emulator_engine": "Nox",
            "emulator_index": index,
            "adb_port": None,
            "adb_serial": None,
            "emulator_state": "running" if running else "stopped",
            "status": "online" if running else "offline",
            "endpoint": None,
            "console_path": str(Path(nox_console_path)),
            "adb_status": "native",
            "adb_message": "Nox native launcher is available; ADB is not required to open Ant Legion.",
            "provider_badge": "Nox",
            "provider_instance_id": internal_id,
        })
    return records


def _adb_port_from_serial(serial: str | None) -> int | None:
    """Extract the host-side port represented by a confirmed ADB serial."""
    if not serial:
        return None
    tcp = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d{1,5})", str(serial), re.IGNORECASE)
    emulator = re.fullmatch(r"emulator-(\d{1,5})", str(serial))
    raw = tcp.group(1) if tcp else (
        str(int(emulator.group(1)) + 1) if emulator else None
    )
    if not raw:
        return None
    port = int(raw)
    return port if 1 <= port <= 65535 else None

def ldplayer_expected_adb_serials(index: int) -> tuple[str, str]:
    """Return supported serial candidates; callers must verify one through adb devices."""
    slot = int(index)
    if slot < 0:
        raise ValueError("LDPlayer index must be zero or greater.")
    # Canonical form first: the TCP serial.  emulator-<even> is the
    # same guest; returning whichever happened to be attached made
    # serials flip between callers (5558 vs 5559) and broke device
    # checks mid-routine.  The console form is fallback only.
    return (
        f"127.0.0.1:{5555 + slot * 2}",
        f"emulator-{5554 + slot * 2}",
    )


def _matching_ldplayer_adb_serial(
    adb_records: list[dict[str, Any]], index: int, known_serial: str | None = None
) -> str | None:
    """Single canonical serial for a slot from live ``adb devices`` records.

    Both aliases attached -> the TCP canonical always, even when the
    stored known_serial is the emulator alias; the TCP form is
    reconnected after an ADB server restart (Beard of Oz, 2026-12-25).
    """
    from .adb_stability import choose_canonical_ldplayer_serial
    states = {
        str(row.get("endpoint")): str(row.get("adb_state") or "")
        for row in adb_records
    }
    return choose_canonical_ldplayer_serial(states, int(index), known_serial)


def _adb_host(adb: Path, *args: str) -> None:
    try:
        run_hidden(
            [str(adb), *args],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def resolve_ldplayer_adb_serial(
    console_path: str,
    index: int,
    adb_path: str | None = None,
    known_serial: str | None = None,
    timeout: int = 30,
    name: str | None = None,
) -> str:
    """Resolve a running slot to its one canonical, attached ADB serial.

    Resolve once and stick to it: the result is registered as the instance
    identity (see app.adb_stability) so later commands addressed to either
    alias drive the canonical serial. Device-not-found, device-offline and
    ADB server version-mismatch states reconnect with bounded backoff and
    re-resolve the same index -- never another instance. Truly unreachable
    raises AdbStabilityError with a named ``[adb_*]`` failure code.
    """
    from .adb_stability import (
        ADB_DEVICE_NOT_FOUND, ADB_DEVICE_OFFLINE, ADB_SERVER_VERSION_MISMATCH,
        ADB_WRONG_DEVICE_GUARD, RECONNECT_BACKOFF_SECONDS, AdbStabilityError,
        classify_adb_error, ldplayer_index_for_serial, register_identity,
    )
    slot = int(index)
    if known_serial:
        known_index = ldplayer_index_for_serial(known_serial)
        if known_index is not None and known_index != slot:
            raise AdbStabilityError(
                ADB_WRONG_DEVICE_GUARD,
                f"stored serial {known_serial!r} is LDPlayer index "
                f"{known_index}, not index {slot}; refusing to resolve or "
                "drive the wrong emulator.",
            )
    # No caller binary: find_adb_for_console keeps its established-
    # canonical, then LDPlayer-sibling, then PATH priority.  Routing
    # this through a fresh canonical search would let a PATH adb
    # outrank the install's own bundled binary.
    adb = (_enforce_canonical_adb(adb_path) if adb_path
           else Path(find_adb_for_console(console_path)))
    if adb.name.lower() not in {"adb.exe", "adb", "hd-adb.exe", "nox_adb.exe"} or not adb.is_file():
        raise FileNotFoundError(
            "A verified ADB executable is required for this LDPlayer installation."
        )

    candidates = ldplayer_expected_adb_serials(slot)
    tcp_candidate = candidates[0]
    connect_attempted = False
    deadline = time.monotonic() + max(0, min(int(timeout), 240))
    attempt = 0
    server_restarted = False
    last_code = ADB_DEVICE_NOT_FOUND
    while True:
        output = _run([str(adb), "devices", "-l"], timeout=5)
        records = parse_adb_devices(output, str(adb))
        serial = _matching_ldplayer_adb_serial(records, slot, known_serial)
        if serial == candidates[0] or (serial and connect_attempted):
            register_identity(
                str(adb), serial, index=slot,
                console_path=str(console_path), name=name,
            )
            return serial
        if serial and not connect_attempted:
            # Only the emulator alias is attached: try the TCP connect
            # once so every caller converges on the TCP canonical; the
            # emulator form remains the fallback if TCP never appears.
            connect_attempted = True
            _adb_host(adb, "connect", tcp_candidate)
            continue

        states = {
            str(row.get("endpoint")): str(row.get("adb_state") or "")
            for row in records
        }
        if classify_adb_error(output) == ADB_SERVER_VERSION_MISMATCH:
            last_code = ADB_SERVER_VERSION_MISMATCH
        elif any(states.get(alias) == "offline" for alias in candidates):
            last_code = ADB_DEVICE_OFFLINE
        else:
            last_code = ADB_DEVICE_NOT_FOUND

        if attempt > 0 and time.monotonic() >= deadline:
            break
        # Reconnect only this slot's TCP alias. A version mismatch restarts
        # the server once with this same adb binary so server and client
        # match, then re-resolves; offline drops stale connect state first.
        if last_code == ADB_SERVER_VERSION_MISMATCH and not server_restarted:
            server_restarted = True
            _adb_host(adb, "kill-server")
            _adb_host(adb, "start-server")
        if last_code in {ADB_DEVICE_OFFLINE, ADB_SERVER_VERSION_MISMATCH}:
            _adb_host(adb, "disconnect", tcp_candidate)
        _adb_host(adb, "connect", tcp_candidate)
        connect_attempted = True
        attempt += 1
        if time.monotonic() >= deadline:
            if attempt == 1:
                continue  # one final devices check after the reconnect
            break
        delay = RECONNECT_BACKOFF_SECONDS[
            min(attempt - 1, len(RECONNECT_BACKOFF_SECONDS) - 1)]
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))

    raise AdbStabilityError(
        last_code,
        f"LDPlayer index {slot} has no attached ADB device after reconnect "
        f"attempts. Expected canonical {candidates[0]} (alias "
        f"{candidates[1]}); no input was sent.",
    )


def _ldplayer_installation_records_with_status(
    consoles: list[Path],
) -> tuple[list[dict[str, Any]], set[int], set[str]]:
    """Use list2 plus VM directory checks; read configs only to report ADB state."""
    by_install: dict[str, dict[str, Any]] = {}
    for console in consoles:
        root = console.parent
        root_key = str(root.resolve()).casefold()
        entry = by_install.setdefault(root_key, {"root": root, "consoles": []})
        entry["consoles"].append(console)

    records: list[dict[str, Any]] = []
    ports: set[int] = set()
    scanned_console_paths: set[str] = set()
    ordered = sorted(by_install.items(), key=lambda item: item[0])
    for install_number, (_key, install) in enumerate(ordered, start=1):
        candidates = sorted(
            install.get("consoles", []),
            key=lambda path: (path.name.casefold() != "ldconsole.exe", str(path).casefold()),
        )
        console = candidates[0] if candidates else None
        if console is None:
            continue

        output, command_succeeded = _run_with_status([str(console), "list2"])
        if command_succeeded:
            scanned_console_paths.add(str(console.resolve()).casefold())

        listed: dict[int, dict[str, Any]] = {}
        # Canonical-aware, not the raw per-install sibling: LD9+LD14
        # installs can bundle different adb versions, and polling each
        # one kills the shared-port server for the others.
        try:
            adb_path = Path(find_adb_for_console(str(console)))
        except (OSError, RuntimeError):
            adb_path = console.parent / "adb.exe"
        for record in parse_ldconsole_list2(output, str(console)):
            index = int(record["emulator_index"])
            vm_directory = console.parent / "vms" / f"leidian{index}"
            if not vm_directory.is_dir():
                continue

            config_path = ldplayer_config_path(console, index)
            adb_status, adb_message = read_ldplayer_adb_status(config_path)
            serial = None
            if record.get("emulator_state") == "running" and adb_path.is_file() and adb_status != "disabled":
                try:
                    serial = resolve_ldplayer_adb_serial(
                        str(console), index, adb_path=str(adb_path), timeout=0
                    )
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    serial = None
            if adb_status == "enabled" and record.get("emulator_state") == "running" and not serial:
                adb_status = "not_attached"
                adb_message = (
                    "LDPlayer reports local ADB enabled, but its serial is not attached in adb devices. "
                    "Check that the instance is fully booted."
                )
            port = _adb_port_from_serial(serial)
            record["adb_port"] = port
            record["adb_serial"] = serial
            record["endpoint"] = serial
            record["console_path"] = str(console)
            record["adb_status"] = adb_status
            record["adb_message"] = adb_message
            record["provider_badge"] = "LD" + (re.search(
                r"ldplayer(\d+)", str(install["root"]), flags=re.IGNORECASE
            ).group(1) if re.search(r"ldplayer(\d+)", str(install["root"]), flags=re.IGNORECASE) else "")
            listed[index] = record
            if port:
                ports.add(port)

        version_match = re.search(
            r"ldplayer(\d+)", str(install["root"]), flags=re.IGNORECASE
        )
        install_label = (
            f"ldplayer{version_match.group(1)}"
            if version_match else f"ldplayer-install{install_number}"
        )
        version_badge = f"LD{version_match.group(1)}" if version_match else f"LD{install_number}"
        for index, record in sorted(listed.items()):
            record["name"] = f"[{version_badge}] {record['name']}"
            record["provider_badge"] = version_badge
            record["discovery_key"] = f"{install_label}-{index}"
            record["ldconsole_path"] = str(console)
            records.append(record)
    return records, ports, scanned_console_paths


def _ldplayer_installation_records(
    consoles: list[Path], config_groups: dict[str, list[Path]] | None = None
) -> tuple[list[dict[str, Any]], set[int]]:
    """Compatibility wrapper; config files are read-only and never create instance rows."""
    records, ports, _scanned = _ldplayer_installation_records_with_status(consoles)
    return records, ports


def _find_provider_executable(name: str, preferred_terms: tuple[str, ...] = ()) -> Path | None:
    candidates = _find_executables((name,))
    if preferred_terms:
        preferred = [
            path for path in candidates
            if all(term.casefold() in str(path).casefold() for term in preferred_terms)
        ]
        if preferred:
            candidates = preferred
    return sorted(candidates, key=lambda path: str(path).casefold())[0] if candidates else None


def _provider_managed_records() -> tuple[list[dict[str, Any]], set[int], set[str]]:
    """Discover BlueStacks 5, MEmu, and Nox instances using their read-only CLI/config APIs."""
    records: list[dict[str, Any]] = []
    managed_ports: set[int] = set()
    scanned_paths: set[str] = set()

    # BlueStacks: read the shared config and match the exact installed launcher.
    conf_path = _find_bluestacks_conf()
    hd_player = _find_provider_executable("HD-Player.exe", ("BlueStacks",))
    hd_adb = _find_provider_executable("HD-Adb.exe", ("BlueStacks",))
    if conf_path and hd_player:
        # Canonical adb only: polling HD-Adb.exe on shared port 5037
        # kills the canonical server (and vice versa).  hd_adb is kept
        # solely as the parse label; it is never invoked here.
        _canonical_adb, raw_adb = _canonical_adb_devices()
        try:
            with conf_path.open("r", encoding="utf-8", errors="replace") as handle:
                conf_text = handle.read()
        except OSError:
            conf_text = ""
        bs_records = parse_bluestacks_conf(
            conf_text, str(hd_player), str(hd_adb) if hd_adb else None,
            raw_adb, str(conf_path),
        )
        records.extend(bs_records)
        managed_ports.update(
            int(row["adb_port"]) for row in bs_records if row.get("adb_port")
        )
        scanned_paths.add(str(hd_player.resolve()).casefold())

    # MEmu: MEMUC listvms is the source of truth for slot names and indexes.
    memuc = _find_provider_executable("memuc.exe", ("memu",))
    if memuc:
        output, succeeded = _run_with_status([str(memuc), "listvms"], timeout=25)
        if succeeded:
            scanned_paths.add(str(memuc.resolve()).casefold())
            records.extend(parse_memu_listvms(output, str(memuc)))

    # Nox: list returns an internal key and a display name per VM.
    nox_console = _find_provider_executable("NoxConsole.exe", ("nox",))
    if nox_console:
        output, succeeded = _run_with_status([str(nox_console), "list"], timeout=25)
        if succeeded:
            scanned_paths.add(str(nox_console.resolve()).casefold())
            records.extend(parse_nox_list(output, str(nox_console)))

    return records, managed_ports, scanned_paths


def _linux_adb_path() -> str | None:
    """Resolve the system ADB executable on Linux/Crostini."""
    return shutil.which("adb") or next(
        (str(path) for path in (Path("/usr/bin/adb"), Path("/usr/local/bin/adb")) if path.is_file()),
        None,
    )


def _linux_provider_record(key: str, name: str, provider: str, endpoint: str | None,
                           state: str, adb_port: int | None = None) -> dict[str, Any]:
    running = state == "running"
    return {
        "discovery_key": key, "name": name, "provider": provider,
        "emulator_engine": provider, "emulator_index": None, "adb_port": adb_port,
        "emulator_state": state, "status": "online" if running else "offline",
        "endpoint": endpoint, "adb_serial": endpoint, "console_path": None,
        "provider_badge": {"Waydroid": "Waydroid", "Genymotion": "Geny", "AVD": "AVD"}.get(provider, provider),
        "adb_status": "device" if running else "offline",
        "adb_message": "" if running else "Provider detected; Android ADB transport is not online.",
    }


def _scan_linux_emulators_with_status() -> tuple[list[dict[str, Any]], set[str]]:
    """Discover Waydroid, Genymotion, Android Studio AVDs, and generic ADB devices."""
    adb_path = _linux_adb_path()
    adb_records = parse_adb_devices(_run([adb_path, "devices", "-l"]), adb_path) if adb_path else []
    by_endpoint = {str(row.get("endpoint") or "").casefold(): row for row in adb_records}
    discovered: list[dict[str, Any]] = []
    claimed: set[str] = set()

    waydroid_path = shutil.which("waydroid")
    if waydroid_path:
        status_text, status_ok = _run_with_status([waydroid_path, "status"], timeout=8)
        session_text, session_ok = _run_with_status([waydroid_path, "session", "status"], timeout=8)
        combined = (status_text + "\n" + session_text).casefold()
        active = (status_ok or session_ok) and ("running" in combined or "session is active" in combined)
        ip_match = re.search(r"(?:ip(?: address)?|waydroid ip)\s*[:=]\s*((?:\d{1,3}\.){3}\d{1,3})", status_text, re.I)
        endpoint = f"{ip_match.group(1)}:5555" if ip_match else "192.168.240.112:5555"
        adb_row = by_endpoint.get(endpoint.casefold())
        running = bool(adb_row and adb_row.get("adb_state") == "device")
        discovered.append(_linux_provider_record(
            f"waydroid:{endpoint.casefold()}", "[Waydroid] Waydroid",
            "Waydroid", endpoint, "running" if running else "stopped", 5555,
        ))
        claimed.add(endpoint.casefold())

    gmtool = shutil.which("gmtool")
    if gmtool:
        output, ok = _run_with_status([gmtool, "admin", "list"], timeout=12)
        if ok:
            seen_geny: set[str] = set()
            for line in output.splitlines():
                value = line.strip()
                if not value or re.search(r"^(?:device|uuid|name|id|status)\b", value, re.I):
                    continue
                uuid_match = re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", value, re.I)
                if not uuid_match:
                    continue
                device_id = uuid_match.group(0).lower()
                if device_id in seen_geny:
                    continue
                seen_geny.add(device_id)
                label = re.sub(r"\s*\(?"+re.escape(uuid_match.group(0))+r"\)?\s*", "", value).strip(" \t|,") or "Android device"
                matched = next((row for serial, row in by_endpoint.items()
                                if serial not in claimed and (device_id in serial or label.casefold() in str(row.get("name") or "").casefold())), None)
                endpoint = str(matched.get("endpoint")) if matched else None
                running = bool(matched and matched.get("adb_state") == "device")
                discovered.append(_linux_provider_record(
                    f"genymotion:{device_id}", f"[Geny] {label[:70]}",
                    "Genymotion", endpoint, "running" if running else "stopped",
                    matched.get("adb_port") if matched else None,
                ))
                if endpoint:
                    claimed.add(endpoint.casefold())

    avd_root = Path.home() / ".android" / "avd"
    avd_names: list[str] = []
    if avd_root.is_dir():
        for config in sorted(avd_root.glob("*.ini")):
            try:
                values = {}
                for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
                    key, sep, value = line.partition("=")
                    if sep:
                        values[key.strip()] = value.strip()
                avd_names.append(values.get("avd.ini.displayname") or config.stem)
            except OSError:
                continue
    emulator_rows = [row for row in adb_records if re.fullmatch(r"emulator-\d+", str(row.get("endpoint") or ""))]
    for index, name in enumerate(avd_names):
        match = emulator_rows[index] if index < len(emulator_rows) else None
        endpoint = str(match.get("endpoint")) if match else None
        running = bool(match and match.get("adb_state") == "device")
        discovered.append(_linux_provider_record(
            f"avd:{name.casefold()}", f"[AVD] {name}", "AVD", endpoint,
            "running" if running else "stopped", match.get("adb_port") if match else None,
        ))
        if endpoint:
            claimed.add(endpoint.casefold())
    for row in emulator_rows[len(avd_names):]:
        endpoint = str(row.get("endpoint") or "")
        if not endpoint:
            continue
        discovered.append(_linux_provider_record(
            f"avd:{endpoint.casefold()}", f"[AVD] Android Emulator ({endpoint})",
            "AVD", endpoint, "running" if row.get("adb_state") == "device" else "stopped",
            row.get("adb_port"),
        ))
        claimed.add(endpoint.casefold())

    for row in adb_records:
        endpoint = str(row.get("endpoint") or "")
        if not endpoint or endpoint.casefold() in claimed:
            continue
        record = dict(row)
        record.update({
            "discovery_key": f"adb:{endpoint.casefold()}",
            "name": f"[ADB] {row.get('name') or endpoint}",
            "provider": "ADB", "emulator_engine": "ADB", "emulator_index": None,
            "console_path": None, "provider_badge": "ADB",
            "adb_status": row.get("adb_state", "unknown"),
            "adb_message": "Connected Android ADB transport. Emulator power controls depend on its provider.",
        })
        discovered.append(record)
    return list({row["discovery_key"]: row for row in discovered}.values()), set()


def connect_adb_device(endpoint: str, timeout: int = 20) -> str:
    """Connect to a validated host:port ADB transport without invoking a shell."""
    value = str(endpoint or "").strip()
    match = re.fullmatch(r"([A-Za-z0-9.-]+):(\d{1,5})", value)
    if not match or not 1 <= int(match.group(2)) <= 65535:
        raise ValueError("Enter a valid Android device IP or hostname and port (host:port).")
    # Canonical binary first: a second adb client on shared port 5037
    # kills the server every other caller is using.
    adb_path = find_monkeybot_adb() or (_linux_adb_path() if LINUX_HOST else None)
    if not adb_path:
        raise RuntimeError("ADB was not found. Install Android Debug Bridge (adb) first.")
    output, ok = _run_with_status([str(adb_path), "connect", value], timeout=timeout)
    lowered = output.casefold()
    if not ok or any(term in lowered for term in ("unable to connect", "failed to connect", "cannot connect", "no such host")):
        raise RuntimeError((output.strip() or "ADB could not connect to the requested device.")[:500])
    return output.strip() or f"connected to {value}"



def probe_monkey_emulator() -> dict[str, Any]:
    """Read the Monkey Emulator CLI's live guest verification, with a safe prereq fallback."""
    home_raw = os.environ.get("MONKEY_EMULATOR_HOME", "").strip()
    home = Path(home_raw).expanduser() if home_raw else None
    if home is not None:
        search_homes = [home]
    else:
        candidates = (
            Path(os.environ.get("ProgramFiles", r"C:\\Program Files")) / "Monkey Emulator",
            Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "Monkey Emulator",
            Path("/opt/monkey-emulator"),
            Path.home() / ".monkey-emulator" / "venv",
            Path.home() / ".local" / "share" / "monkey-emulator",
        )
        # Search all standard locations: a leftover desktop folder must not hide
        # the managed CLI virtual environment in the user's home directory.
        search_homes = [candidate for candidate in candidates if candidate.is_dir()]
        home = search_homes[0] if search_homes else None

    cli_names = ("monkey-emu.exe", "monkey-emu") if WINDOWS_ONLY else ("monkey-emu",)
    qemu_names = ("qemu-system-x86_64.exe",) if WINDOWS_ONLY else ("qemu-system-x86_64",)
    img_names = ("qemu-img.exe", "qemu-img") if WINDOWS_ONLY else ("qemu-img",)
    adb_names = ("adb.exe", "adb") if WINDOWS_ONLY else ("adb",)

    def locate(names: tuple[str, ...]) -> str | None:
        nonlocal home
        for name in names:
            found = shutil.which(name)
            if found:
                return str(Path(found).resolve())
            for root in search_homes:
                for candidate in (root / name, root / "bin" / name, root / "Scripts" / name, root / "engine" / name):
                    if candidate.is_file():
                        home = root
                        return str(candidate.resolve())
        return None

    bundled_runner = Path(__file__).resolve().parent / "vendor" / "monkey_emulator" / "runner.py"
    bundled_cli = bundled_runner.is_file()
    if bundled_cli:
        cli = str(bundled_runner.resolve())
        home = bundled_runner.parent
    else:
        cli = locate(cli_names)
    qemu, qemu_img = locate(qemu_names), locate(img_names)
    adb = find_monkeybot_adb()
    if not adb:
        located = locate(adb_names)
        # Remember the fallback as canonical so a later resolution
        # cannot pick a second binary for the shared server port.
        adb = _remember_shared_adb(located) if located else None
    if cli:
        try:
            cli_command = [sys.executable, cli] if bundled_cli else [cli]
            completed = run_hidden([*cli_command, "status"], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=30, check=False)
            if completed.returncode == 0:
                engine = json.loads(completed.stdout or "{}")
                if not isinstance(engine, dict):
                    raise TypeError("Monkey Emulator status must be a JSON object.")
                instances = engine.get("instances") if isinstance(engine.get("instances"), list) else []
                verified_instances = [row for row in instances if row.get("running") and row.get("boot_verified") and row.get("game_foreground_verified") and row.get("runtime_verified")]
                running_instances = [row for row in instances if row.get("running")]
                selected = verified_instances[0] if verified_instances else (running_instances[0] if running_instances else {})
                runtime_verified = bool(engine.get("runtime_verified") and verified_instances)
                boot_verified = bool(engine.get("guest_boot_verified") or any(row.get("boot_verified") for row in instances))
                adb_state = "Android Boot Verified" if boot_verified else ("Running" if running_instances else ("Detected" if adb else "Unavailable"))
                available = bool(cli and qemu and qemu_img)
                return {
                    "provider": "MonkeyEmu", "installation_detected": available,
                    "installation_path": str(home.resolve()) if home and home.exists() else None,
                    "cli_path": cli, "qemu_path": qemu, "qemu_img_path": qemu_img,
                    "qemu_available": bool(qemu), "qemu_img_available": bool(qemu_img),
                    "adb_path": adb or engine.get("adb"),
                    "adb_port": selected.get("adb_port"),
                    "adb_serial": selected.get("adb_serial") or (f"127.0.0.1:{selected['adb_port']}" if selected.get("adb_port") else None),
                    "adb_readiness": adb_state, "android_boot_verified": boot_verified,
                    "ant_legion_foreground_verified": runtime_verified,
                    "runtime_status": "Ant Legion Runtime Verified" if runtime_verified else ("Android Guest Boot Verified" if boot_verified else "Ghost Runtime (QEMU + WHPX/KVM)"),
                    "runtime_verified": runtime_verified,
                    "instance_controls_enabled": bool(engine.get("instance_controls_enabled") and available),
                    # The bridge is the authenticated local-agent API answering
                    # this probe. It is ready whenever the engine answered,
                    # even with no guest running; emulator/game verification
                    # is reported separately and must not read as "bridge
                    # not verified" on an idle-but-online engine.
                    "engine_online": True,
                    "emulator_state": (
                        "verified" if runtime_verified
                        else "boot_verified" if boot_verified
                        else "running" if running_instances
                        else "idle"
                    ),
                    "browser_bridge_ready": True,
                    "browser_bridge_transport": "Authenticated MonkeyBot Local Agent HTTP API",
                    "instances": instances,
                    "counts": {"total": len(instances),
                               "running": len(running_instances),
                               "stopped": len(instances) - len(running_instances),
                               "boot_verified": sum(1 for row in instances if row.get("running") and row.get("boot_verified")),
                               "active": len(verified_instances)},
                    "base_image_verified": bool(engine.get("base_image_verified")),
                    "ant_legion_installed": bool(engine.get("ant_legion_installed") or any(row.get("ant_legion_installed") for row in instances)),
                    "ant_legion_version": engine.get("ant_legion_version") if isinstance(engine.get("ant_legion_version"), dict) else {},
                    "ant_legion_update_settings": engine.get("ant_legion_update_settings") if isinstance(engine.get("ant_legion_update_settings"), dict) else {},
                    "accelerator": engine.get("accelerator"),
                    "display_modes": engine.get("display_modes", []),
                    "message": engine.get("note") or "Readiness reflects live QEMU, ADB, package-manager and foreground-package checks."
                }
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
            pass

    port_configured = bool(os.environ.get("MONKEY_EMULATOR_ADB_PORT", "").strip())
    try:
        port = int(os.environ.get("MONKEY_EMULATOR_ADB_PORT", "5555"))
    except (TypeError, ValueError):
        port, port_configured = 5555, False
    if not 1024 <= port <= 65535:
        port, port_configured = 5555, False
    adb_state, boot_verified = "Unavailable", False
    serial = f"127.0.0.1:{port}"
    if adb:
        adb_state = "Detected"
        try:
            output = _run([adb, "devices", "-l"], timeout=5) if port_configured else ""
            row = next((line.split() for line in output.splitlines() if line.split() and line.split()[0] == serial), None)
            if row and len(row) > 1 and row[1] == "device":
                adb_state = "Running"
                boot = run_hidden([adb, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False)
                if boot.returncode == 0 and (boot.stdout or "").strip() == "1":
                    package = run_hidden([adb, "-s", serial, "shell", "service", "check", "package"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False)
                    if package.returncode == 0 and (package.stdout or "").strip() == "Service package: found":
                        boot_verified, adb_state = True, "Android Boot Verified"
        except (OSError, subprocess.TimeoutExpired):
            adb_state = "Detected"
    available = bool(cli or qemu or (home and home.is_dir()))
    return {
        "provider": "MonkeyEmu", "installation_detected": available,
        "installation_path": str(home.resolve()) if home and home.exists() else None,
        "cli_path": cli, "qemu_path": qemu, "qemu_img_path": qemu_img,
        "qemu_available": bool(qemu), "qemu_img_available": bool(qemu_img),
        "adb_path": adb, "adb_port": port if adb and port_configured else None,
        "adb_probe_target_port": port if adb else None, "adb_port_configured": port_configured,
        "adb_serial": serial if adb and port_configured else None, "adb_readiness": adb_state,
        "android_boot_verified": boot_verified, "ant_legion_installed": False,
        "ant_legion_foreground_verified": False,
        "runtime_status": "Ghost Runtime (QEMU + WHPX/KVM)" if available else "Not detected",
        "runtime_verified": False, "instance_controls_enabled": False,
        "engine_online": False, "emulator_state": "unknown",
        "browser_bridge_ready": False, "instances": [],
        "counts": {"total": 0, "running": 0, "stopped": 0, "boot_verified": 0, "active": 0},
        "base_image_verified": False,
        "message": "The bundled Monkey Emulator engine is ready. Install QEMU and provide a verified Android base image to enable host controls; guest/game verification remains fail-closed."
    }


def _monkey_emulator_discovery_records() -> list[dict[str, Any]]:
    """Expose each QEMU guest as its own host-managed Android instance."""
    status = probe_monkey_emulator()
    if not status.get("installation_detected"):
        return []
    raw_instances = status.get("instances")
    if not isinstance(raw_instances, list):
        raw_instances = []
    records: list[dict[str, Any]] = []
    for item in raw_instances:
        if not isinstance(item, dict):
            continue
        instance_id = str(item.get("id") or "").strip()
        if not instance_id or len(instance_id) > 100 or any(ord(char) < 32 for char in instance_id):
            continue
        try:
            port = int(item.get("adb_port"))
        except (TypeError, ValueError):
            continue
        if not 1024 <= port <= 65535:
            continue
        running = bool(item.get("running"))
        boot_verified = bool(item.get("boot_verified"))
        foreground_verified = bool(item.get("game_foreground_verified"))
        endpoint = f"127.0.0.1:{port}" if running and boot_verified else None
        records.append({
            "discovery_key": f"monkeyemu:{instance_id}",
            "name": str(item.get("name") or instance_id)[:80],
            "provider": "MonkeyEmu",
            "emulator_engine": "MonkeyEmu",
            "emulator_index": None,
            "adb_port": port,
            "emulator_state": "running" if running else "stopped",
            "status": "online" if boot_verified and running else "offline",
            "endpoint": endpoint,
            "console_path": status.get("cli_path") or status.get("qemu_path") or status.get("installation_path"),
            "group": str(item.get("group") or "Mains")[:32],
            "adb_status": "Android Boot Verified" if boot_verified else ("Running · Boot Pending" if running else "Stopped"),
            "adb_message": str(item.get("note") or item.get("message") or status.get("message") or "")[:500],
            "provider_badge": "MonkeyEmu",
            "runtime_verified": bool(item.get("runtime_verified")),
            "ant_legion_installed": bool(item.get("ant_legion_installed")),
            "ant_legion_version_code": item.get("ant_legion_version_code"),
            "game_foreground_verified": foreground_verified,
            "instance_controls_enabled": bool(status.get("instance_controls_enabled")),
            "browser_bridge_ready": bool(item.get("runtime_verified")),
        })
    return records


def _monkey_emulator_discovery_record() -> dict[str, Any] | None:
    """Backward-compatible read-only probe row for older integrations."""
    status = probe_monkey_emulator()
    if not status.get("installation_detected"):
        return None
    running = status.get("adb_readiness") in {"Running", "Android Boot Verified"}
    return {
        "discovery_key": "monkeyemu:experimental-runtime",
        "name": "[MonkeyEmu] Ghost Runtime (QEMU + WHPX/KVM)",
        "provider": "MonkeyEmu", "emulator_engine": "MonkeyEmu",
        "emulator_index": None, "adb_port": status.get("adb_port"),
        "emulator_state": "running" if running else "stopped",
        "status": "online" if running else "offline",
        "endpoint": status.get("adb_serial") if running else None,
        "console_path": status.get("cli_path") or status.get("qemu_path") or status.get("installation_path"),
        "adb_status": status.get("adb_readiness", "Unavailable"),
        "adb_message": status.get("message", ""),
        "provider_badge": "MonkeyEmu",
        "runtime_verified": bool(status.get("runtime_verified")),
        "instance_controls_enabled": bool(status.get("instance_controls_enabled")),
        "browser_bridge_ready": bool(status.get("browser_bridge_ready")),
    }

def scan_host_emulators_with_status(
    include_external: bool = False,
    linked_discovery_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Discover the canonical fleet: LDPlayer + Monkey-managed guests.

    Manager-inventoried BlueStacks/MEmu slots are included; external Nox
    VMs and generic ADB transports are excluded by default (they are
    phantoms/aliases on the canonical PC, e.g. [Nox]nox, SM G973N, V2218A)
    unless ``include_external`` is set or their discovery key is explicitly
    linked.  Scanned manager paths are still returned so callers can prune
    stale Nox/ADB rows.
    """
    linked_keys = {str(k) for k in (linked_discovery_keys or set())}
    if LINUX_HOST and not WINDOWS_ONLY:
        linux_rows, scanned = _scan_linux_emulators_with_status()
        linux_rows.extend(_monkey_emulator_discovery_records())
        return canonical_fleet(
            linux_rows, include_external=include_external,
            linked_keys=linked_keys), scanned
    if not WINDOWS_ONLY:
        return [], set()

    filesystem_consoles, _unused_config_groups = _scan_ldplayer_filesystem()
    console_map = {
        str(path.resolve()).casefold(): path for path in
        [*_find_executables(("ldconsole.exe", "dnconsole.exe")), *filesystem_consoles]
    }
    ldplayer_records, ld_ports, scanned_console_paths = (
        _ldplayer_installation_records_with_status(list(console_map.values()))
    )
    provider_records, provider_ports, provider_scanned = _provider_managed_records()
    discovered: list[dict[str, Any]] = [*ldplayer_records, *provider_records]
    discovered.extend(_monkey_emulator_discovery_records())
    managed_ports = {
        int(port) for port in (set(ld_ports) | set(provider_ports))
        if str(port).isdigit() and 1 <= int(port) <= 65535
    }
    managed_serials = {
        str(record.get("endpoint") or "").strip().casefold()
        for record in discovered if record.get("endpoint")
    }
    # Manager inventories occasionally omit one of the serial/port fields.
    # Derive both Android's emulator console port and its adjacent ADB port
    # from the stable per-manager index (5554 + index * 2).
    for record in discovered:
        raw_port = record.get("adb_port")
        if raw_port is not None and str(raw_port).isdigit():
            managed_ports.add(int(raw_port))
        engine = str(record.get("emulator_engine") or record.get("provider") or "").casefold()
        raw_index = record.get("emulator_index")
        if engine in {"ldplayer", "bluestacks", "memu", "nox"} and raw_index is not None:
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                index = -1
            if index >= 0:
                console_port = 5554 + index * 2
                managed_ports.add(console_port)
                managed_ports.add(console_port + 1)

    # Generic ADB entries remain discoverable, but do not duplicate
    # manager-owned slots.  ONE canonical binary, ONE devices call:
    # looping every adb.exe/HD-Adb.exe/nox_adb.exe found on the host
    # made mismatched clients kill each other's shared-port server
    # every poll, so the fleet device vanished mid-scan.
    canonical_adb, canonical_devices = _canonical_adb_devices()
    if canonical_adb:
        for adb_record in parse_adb_devices(canonical_devices, canonical_adb):
            endpoint = str(adb_record.get("endpoint") or "").strip()
            if endpoint.casefold() in managed_serials:
                continue
            raw_port = adb_record.get("adb_port")
            if raw_port is not None and str(raw_port).isdigit() and int(raw_port) in managed_ports:
                continue
            # emulator-N names the Android console port, while a localhost TCP
            # serial names the ADB transport port. Both map to manager-owned slots.
            emulator_match = re.fullmatch(r"emulator-(\d+)", endpoint.casefold())
            tcp_match = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d+)", endpoint.casefold())
            endpoint_port = (
                int(emulator_match.group(1)) if emulator_match else
                int(tcp_match.group(1)) if tcp_match else None
            )
            if endpoint_port is not None and endpoint_port in managed_ports:
                continue
            # Normalize unmatched Android transports into one provider-neutral row.
            serial = str(adb_record.get("endpoint") or "")
            if not serial:
                continue
            record = dict(adb_record)
            record.update({
                "discovery_key": f"adb:{serial.casefold()}",
                "name": f"[ADB] {adb_record['name']}",
                "provider": "ADB",
                "emulator_engine": "ADB",
                "emulator_index": None,
                "console_path": None,
                "provider_badge": "ADB",
                "adb_status": adb_record.get("adb_state", "unknown"),
                "adb_message": (
                    "ADB device is attached, but no supported emulator manager was matched. "
                    "It can be monitored, but MonkeyBot cannot power it on."
                ),
            })
            discovered.append(record)

    # Canonical fleet only by default; this also dedupes duplicate-running
    # aliases of one slot.  Nox/generic-ADB rows survive only when the
    # caller explicitly opted in or the row is explicitly linked.
    return canonical_fleet(
        discovered, include_external=include_external,
        linked_keys=linked_keys), scanned_console_paths | provider_scanned


def scan_host_emulators(include_external: bool = False) -> list[dict[str, Any]]:
    """Backward-compatible scanner entry point returning validated device rows only."""
    return scan_host_emulators_with_status(include_external=include_external)[0]

def launch_ldplayer_instance(console_path: str, index: int) -> None:
    """Launch an existing LDPlayer slot without reading or changing its config."""
    console = Path(console_path)
    if console.name.casefold() not in {"ldconsole.exe", "dnconsole.exe"}:
        raise ValueError("The selected executable is not an LDPlayer console.")
    if not console.is_file():
        raise FileNotFoundError("The discovered LDPlayer console executable is no longer available.")
    # Visible: ldconsole spawns the LDPlayer GUI; hidden startup flags
    # can leave that window hidden so the slot "never opens".
    popen_visible(
        [str(console), "launch", "--index", str(int(index))],
        cwd=str(console.parent), shell=False, close_fds=True,
    )

def launch_ant_legion(
    adb_path: str,
    adb_serial: str | int,
    timeout: int = 120,
    log_event: Callable[[str, str], None] | None = None,
    console_path: str | None = None,
    emulator_index: int | None = None,
) -> dict[str, Any]:
    """Wait for a confirmed ADB serial, stabilize Android, then open Ant Legion."""
    def emit(level: str, message: str) -> None:
        if log_event:
            try:
                log_event(level, message)
            except Exception:
                pass

    # Integer input remains supported for older callers; new paths pass a
    # serial that was explicitly verified in the owning install's adb devices.
    if isinstance(adb_serial, int):
        serial = f"127.0.0.1:{int(adb_serial)}"
    else:
        serial = str(adb_serial).strip()
    if not (
        re.fullmatch(r"emulator-\d{4,5}", serial)
        or re.fullmatch(r"127\.0\.0\.1:\d{1,5}", serial)
    ):
        emit("ERROR", "Invalid or unverified ADB serial; Ant Legion startup was stopped.")
        raise ValueError("A verified LDPlayer ADB serial is required.")

    adb = Path(adb_path)
    if adb.name.lower() not in {"adb.exe", "adb", "hd-adb.exe", "nox_adb.exe"} or not adb.is_file():
        emit("ERROR", "A verified ADB executable was not found for this LDPlayer installation.")
        raise FileNotFoundError("A verified ADB executable is required.")

    def run(*args: str, command_timeout: int = 8) -> str:
        result = run_hidden(
            [str(adb), "-s", serial, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=command_timeout, check=False,
        )
        return (result.stdout or "") + "\n" + (result.stderr or "")

    deadline = time.monotonic() + max(15, min(int(timeout), 240))
    ready = False
    while time.monotonic() < deadline:
        try:
            ready = run("get-state", command_timeout=4).strip().lower() == "device"
        except (OSError, subprocess.TimeoutExpired):
            ready = False
        if ready:
            emit("SUCCESS", f"ADB device {serial} is online.")
            break
        time.sleep(1)
    if not ready:
        emit("ERROR", "LDPlayer started, but its ADB device did not become ready before the timeout.")
        raise TimeoutError("LDPlayer started, but its ADB device did not become ready in time.")

    emit("INFO", "ADB is ready; waiting for Android boot_completed.")
    booted = False
    while time.monotonic() < deadline:
        try:
            booted = run("shell", "getprop", "sys.boot_completed").strip().splitlines()[0:1] == ["1"]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            booted = False
        if booted:
            emit("SUCCESS", "Android reports sys.boot_completed=1.")
            break
        time.sleep(1)
    if not booted:
        emit("ERROR", "Android did not report boot completion before the timeout.")
        raise TimeoutError("ADB connected, but Android did not report boot completion.")

    emit("INFO", "Android boot complete; starting the required 5-second stabilization cooldown.")
    time.sleep(5)
    emit("SUCCESS", "5-second Android stabilization cooldown complete.")

    # Prefer LDPlayer's native runapp, then fall back to an ADB package launch.
    if console_path and emulator_index is not None:
        try:
            native = run_hidden(
                [str(Path(console_path)), "runapp", "--index", str(int(emulator_index)),
                 "--packagename", "com.global.antgame"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20, check=False,
            )
            native_output = (native.stdout or "") + "\n" + (native.stderr or "")
            failed = re.search(
                r"\b(fail(?:ed|ure)?|error|not found)\b", native_output, re.IGNORECASE
            )
            if native.returncode == 0 and not failed:
                emit("SUCCESS", "Ant Legion opened through LDPlayer's native runapp command.")
                return {
                    "serial": serial, "package": "com.global.antgame",
                    "launched": True, "launcher": "ldconsole",
                }
            emit(
                "WARN",
                "LDPlayer native runapp did not succeed; using ADB fallback: "
                + native_output.strip()[:250],
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            emit("WARN", f"LDPlayer native runapp unavailable; using ADB fallback: {exc}")

    emit("INFO", "Scanning installed Android packages for Ant Legion.")
    package_output = run("shell", "pm", "list", "packages", command_timeout=15)
    packages = sorted({
        line.strip().split(":", 1)[1]
        for line in package_output.splitlines()
        if line.strip().startswith("package:") and ":" in line
    })
    candidates = [name for name in packages if "ant" in name.lower()]
    preferred = "com.global.antgame"
    package = preferred if preferred in packages else next(
        (name for name in candidates if "game" in name.lower() or "antlegion" in name.lower()),
        candidates[0] if len(candidates) == 1 else None,
    )
    if not package:
        emit("ERROR", "Ant Legion package was not identified unambiguously; no app was opened.")
        raise RuntimeError("Ant Legion package was not identified unambiguously on this emulator.")
    emit("SUCCESS", f"Ant Legion package identified: {package}.")
    emit("INFO", "Opening Ant Legion launcher activity through ADB.")
    launched = run(
        "shell", "monkey", "-p", package, "-c",
        "android.intent.category.LAUNCHER", "1", command_timeout=20,
    )
    if "No activities found" in launched or "monkey aborted" in launched.lower():
        emit("ERROR", f"Android could not launch {package}: {launched.strip()[:400]}")
        raise RuntimeError("Android did not find a launchable Ant Legion activity.")
    emit("SUCCESS", f"Ant Legion launch command accepted for {package}.")
    return {"serial": serial, "package": package, "launched": True, "launcher": "adb"}


def find_adb_for_bluestacks(player_path: str) -> str:
    """Find BlueStacks' own HD-Adb.exe beside the player or in its Engine folder."""
    player = Path(player_path)
    candidates = [
        player.parent / "HD-Adb.exe",
        player.parent / "Engine" / "HD-Adb.exe",
        player.parent.parent / "HD-Adb.exe",
        player.parent.parent / "Engine" / "HD-Adb.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    found = _find_provider_executable("HD-Adb.exe", ("BlueStacks",))
    if found:
        return str(found.resolve())
    raise FileNotFoundError("BlueStacks HD-Adb.exe was not found in the detected installation.")


def resolve_tcp_adb_serial(
    adb_path: str, port: int, timeout: int = 120
) -> str:
    """Connect to a configured localhost ADB port, then verify it in adb devices.

    The verified serial is registered as the canonical identity so input
    commands drive exactly this endpoint. Offline / server-version-mismatch
    states reconnect with bounded backoff; truly unreachable raises a named
    ``[adb_*]`` AdbStabilityError.
    """
    from .adb_stability import (
        ADB_DEVICE_NOT_FOUND, ADB_DEVICE_OFFLINE, ADB_SERVER_VERSION_MISMATCH,
        RECONNECT_BACKOFF_SECONDS, AdbStabilityError, classify_adb_error,
        register_identity,
    )
    adb = _enforce_canonical_adb(adb_path) or Path(adb_path)
    if adb.name.casefold() not in {"adb.exe", "adb", "hd-adb.exe", "nox_adb.exe"} or not adb.is_file():
        raise FileNotFoundError("The emulator's bundled ADB executable was not found.")
    if not 1 <= int(port) <= 65535:
        raise ValueError("A valid emulator ADB TCP port is required.")
    serial = f"127.0.0.1:{int(port)}"
    try:
        run_hidden(
            [str(adb), "connect", serial],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdbStabilityError(
            ADB_DEVICE_NOT_FOUND,
            f"Could not connect to emulator ADB at {serial}: {exc}",
        ) from exc

    deadline = time.monotonic() + max(1, min(int(timeout), 240))
    attempt = 0
    server_restarted = False
    last_code = ADB_DEVICE_NOT_FOUND
    while True:
        output = _run([str(adb), "devices", "-l"], timeout=5)
        records = parse_adb_devices(output, str(adb))
        match = next(
            (row for row in records
             if row.get("endpoint") == serial and row.get("adb_state") == "device"),
            None,
        )
        if match:
            register_identity(str(adb), serial)
            return serial
        if classify_adb_error(output) == ADB_SERVER_VERSION_MISMATCH:
            last_code = ADB_SERVER_VERSION_MISMATCH
        elif any(row.get("endpoint") == serial
                 and row.get("adb_state") == "offline" for row in records):
            last_code = ADB_DEVICE_OFFLINE
        else:
            last_code = ADB_DEVICE_NOT_FOUND
        if time.monotonic() >= deadline:
            raise AdbStabilityError(
                last_code,
                f"Emulator ADB at {serial} did not appear as a ready device "
                "after reconnect attempts; no input was sent.",
            )
        if last_code == ADB_SERVER_VERSION_MISMATCH and not server_restarted:
            server_restarted = True
            _adb_host(adb, "kill-server")
            _adb_host(adb, "start-server")
        if last_code in {ADB_DEVICE_OFFLINE, ADB_SERVER_VERSION_MISMATCH}:
            _adb_host(adb, "disconnect", serial)
        _adb_host(adb, "connect", serial)
        delay = RECONNECT_BACKOFF_SECONDS[
            min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
        attempt += 1
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))


def _native_command(
    argv: list[str], label: str, timeout: int = 30, visible: bool = False
) -> subprocess.CompletedProcess:
    runner = run_visible if visible else run_hidden
    try:
        result = runner(
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"{label} timed out.") from exc
    except OSError as exc:
        raise RuntimeError(f"{label} could not be started: {exc}") from exc
    output = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
    if result.returncode != 0 or re.search(
        r"\b(fail(?:ed|ure)?|error|not found|invalid command)\b",
        output, flags=re.IGNORECASE,
    ):
        raise RuntimeError(output[:350] or f"{label} returned exit code {result.returncode}.")
    return result


def launch_emulator_instance(
    provider: str,
    launcher_path: str,
    emulator_index: int | None,
    discovery_key: str,
) -> None:
    """Start one manager-owned emulator instance using that provider's native CLI."""
    launcher = Path(launcher_path)
    if not launcher.is_file():
        raise FileNotFoundError(f"The {provider} launcher is missing: {launcher}")

    normalized = str(provider or "").casefold()
    if normalized == "ldplayer":
        if launcher.name.casefold() not in {"ldconsole.exe", "dnconsole.exe"}:
            raise ValueError("The selected executable is not an LDPlayer console.")
        _native_command(
            [str(launcher), "launch", "--index", str(int(emulator_index))],
            "LDPlayer launch", timeout=60, visible=True,
        )
        return

    if normalized == "bluestacks":
        instance_id = str(discovery_key).split(":", 1)[-1]
        if not instance_id or instance_id == discovery_key:
            raise ValueError("BlueStacks instance identity is missing from its discovery record.")
        # HD-Player is a GUI process; Popen uses the same CREATE_NO_WINDOW +
        # STARTF_USESHOWWINDOW/SW_HIDE helper to keep it from flashing a console.
        popen_visible(
            [str(launcher), "--instance", instance_id],
            cwd=str(launcher.parent), shell=False, close_fds=True,
        )
        return

    if normalized == "memu":
        if emulator_index is None:
            raise ValueError("MEmu instance index is missing.")
        _native_command(
            [str(launcher), "start", "-i", str(int(emulator_index))],
            "MEmu start", timeout=120, visible=True,
        )
        return

    if normalized == "nox":
        if emulator_index is None:
            raise ValueError("Nox instance index is missing.")
        _native_command(
            [str(launcher), "launch", f"-index:{int(emulator_index)}"],
            "Nox launch", timeout=60, visible=True,
        )
        return

    raise ValueError(f"Unsupported emulator provider: {provider or 'unknown'}.")


def _emit_event(log_event: Callable[[str, str], None] | None, level: str, message: str) -> None:
    if log_event:
        try:
            log_event(level, message)
        except Exception:
            pass


def launch_ant_legion_for_emulator(
    provider: str,
    launcher_path: str,
    emulator_index: int | None,
    discovery_key: str,
    adb_status: str | None = None,
    adb_port: int | None = None,
    known_serial: str | None = None,
    log_event: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Use the native app launcher for each managed provider and ADB for BlueStacks."""
    normalized = str(provider or "").casefold()
    launcher = Path(launcher_path)

    if normalized == "ldplayer":
        if adb_status == "disabled":
            message = (
                "ADB debugging is disabled. MonkeyBot is leaving the LDPlayer config untouched "
                "and will try LDPlayer's native runapp command."
            )
            _emit_event(log_event, "WARN", message)
            time.sleep(5)
            result = _native_command(
                [str(launcher), "runapp", "--index", str(int(emulator_index)),
                 "--packagename", "com.global.antgame"],
                "LDPlayer Ant Legion runapp", timeout=30,
            )
            _emit_event(log_event, "SUCCESS", "Ant Legion opened through LDPlayer native runapp.")
            return {
                "package": "com.global.antgame", "launched": True,
                "launcher": "ldconsole", "adb_status": "disabled",
            }

        try:
            adb_path = find_adb_for_console(str(launcher))
            serial = resolve_ldplayer_adb_serial(
                str(launcher), int(emulator_index), adb_path=adb_path,
                known_serial=known_serial, timeout=30,
            )
            result = launch_ant_legion(
                adb_path, serial, log_event=log_event,
                console_path=str(launcher), emulator_index=int(emulator_index),
            )
            result["adb_status"] = "connected"
            return result
        except (FileNotFoundError, RuntimeError, TimeoutError, OSError, subprocess.TimeoutExpired) as exc:
            message = (
                "LDPlayer ADB is unavailable or not attached. MonkeyBot did not change the emulator config; "
                "attempting the native Ant Legion launcher instead."
            )
            _emit_event(log_event, "WARN", f"{message} Detail: {str(exc)[:180]}")
            time.sleep(5)
            _native_command(
                [str(launcher), "runapp", "--index", str(int(emulator_index)),
                 "--packagename", "com.global.antgame"],
                "LDPlayer Ant Legion native fallback", timeout=30,
            )
            _emit_event(log_event, "SUCCESS", "Ant Legion opened through LDPlayer native runapp fallback.")
            return {
                "package": "com.global.antgame", "launched": True,
                "launcher": "ldconsole", "adb_status": "not_attached",
            }

    if normalized == "bluestacks":
        if adb_status == "disabled":
            note = (
                "BlueStacks ADB access is disabled. Enable ADB in BlueStacks settings; "
                "MonkeyBot did not edit bluestacks.conf."
            )
            _emit_event(log_event, "WARN", note)
            raise RuntimeError(note)
        if not adb_port:
            raise RuntimeError(
                "BlueStacks ADB port was not present in bluestacks.conf. "
                "MonkeyBot did not change the file."
            )
        adb_path = find_monkeybot_adb() or find_adb_for_bluestacks(str(launcher))
        serial = resolve_tcp_adb_serial(adb_path, int(adb_port), timeout=120)
        _emit_event(log_event, "INFO", f"BlueStacks ADB connected on verified serial {serial}.")
        result = launch_ant_legion(adb_path, serial, log_event=log_event)
        result["adb_status"] = "connected"
        return result

    if normalized == "memu":
        if emulator_index is None:
            raise ValueError("MEmu instance index is missing.")
        time.sleep(5)
        _native_command(
            [str(launcher), "-i", str(int(emulator_index)),
             "startapp", "com.global.antgame"],
            "MEmu Ant Legion startapp", timeout=40,
        )
        _emit_event(log_event, "SUCCESS", "Ant Legion opened through MEmu native startapp.")
        return {
            "package": "com.global.antgame", "launched": True, "launcher": "memuc",
        }

    if normalized == "nox":
        if emulator_index is None:
            raise ValueError("Nox instance index is missing.")
        time.sleep(5)
        _native_command(
            [str(launcher), "runapp", f"-index:{int(emulator_index)}",
             "-packagename:com.global.antgame"],
            "Nox Ant Legion runapp", timeout=40,
        )
        _emit_event(log_event, "SUCCESS", "Ant Legion opened through Nox native runapp.")
        return {
            "package": "com.global.antgame", "launched": True, "launcher": "NoxConsole",
        }

    raise ValueError(f"Ant Legion auto-launch is not supported for provider {provider or 'unknown'}.")


def find_adb_for_console(console_path: str) -> str:
    """Find ADB bundled with the owning LDPlayer install before considering PATH.

    The process-wide canonical binary (MONKEY_EMULATOR_ADB) wins when
    already resolved: mixing binaries kills the shared ADB server.
    """
    established = _established_canonical_adb()
    if established:
        return established
    console = Path(console_path)
    candidates = [
        console.parent / "adb.exe",
        console.parent / "adb" / "adb.exe",
        console.parent.parent / "adb.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return _remember_shared_adb(candidate)
    path_adb = shutil.which("adb.exe") or shutil.which("adb")
    if path_adb:
        return _remember_shared_adb(path_adb)
    for candidate in _find_executables(("adb.exe",)):
        if "ldplayer" in str(candidate).lower():
            return _remember_shared_adb(candidate)
    raise FileNotFoundError("ADB executable for this LDPlayer installation was not found.")


def resolve_ldplayer_adb_port(
    console_path: str, index: int, known_port: int | None = None
) -> int:
    """Compatibility wrapper returning the TCP port represented by a confirmed ADB serial."""
    serial = resolve_ldplayer_adb_serial(console_path, index)
    port = _adb_port_from_serial(serial)
    if not port:
        raise RuntimeError("The resolved LDPlayer ADB serial did not contain a valid port.")
    return port


def capture_ldplayer_screen(
    adb_path: str, adb_serial: str | int, max_width: int = 480, timeout: int = 15,
    priority: str = "routine",
) -> tuple[bytes, int, int]:
    """Capture a PNG frame with the exact serial and return a width-limited JPEG."""
    if isinstance(adb_serial, int):
        serial = f"127.0.0.1:{int(adb_serial)}"
    else:
        serial = str(adb_serial).strip()
    if not (
        re.fullmatch(r"emulator-\d{4,5}", serial)
        or re.fullmatch(r"127\.0\.0\.1:\d{1,5}", serial)
    ):
        raise ValueError("A verified ADB serial is required for screen capture.")

    adb = Path(adb_path)
    if adb.name.lower() not in {"adb.exe", "adb"} or not adb.is_file():
        raise FileNotFoundError("A verified ADB executable is required for screen capture.")

    # Stick to the registered canonical serial for this instance; the
    # one validated capture path retries truncated streams and
    # reconnects on not-found/offline/version-mismatch (Beard, 2026-12-26).
    from .adb_stability import canonical_serial_for
    from .adb_transport import capture_png
    serial = canonical_serial_for(str(adb), serial)
    png_bytes = capture_png(str(adb), serial, timeout=timeout,
                            subprocess_runner=run_hidden, priority=priority)


    try:
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(png_bytes)) as source:
            source.load()
            image = source.copy()
        if image.width > max_width:
            height = max(1, round(image.height * max_width / image.width))
            image = image.resize((max_width, height), Image.Resampling.LANCZOS)
        if image.mode != "RGB":
            image = image.convert("RGB")
        output = BytesIO()
        image.save(output, format="JPEG", quality=78, optimize=True, progressive=True)
        return output.getvalue(), image.width, image.height
    except Exception as exc:
        raise RuntimeError("ADB returned an unreadable screen image.") from exc
