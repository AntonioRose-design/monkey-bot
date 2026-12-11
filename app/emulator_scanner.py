"""Windows host discovery for Android emulator instances.

The scanner is observational by default. It never starts an emulator during discovery;
launching is an explicit API action and is currently supported for LDPlayer only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .process_utils import popen_hidden, run_hidden

WINDOWS_ONLY = os.name == "nt"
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
    """Find LDPlayer console executables without treating VM config files as instances."""
    consoles: dict[str, Path] = {}
    search_roots: dict[str, Path] = {}
    for drive in _drive_roots():
        ldplayer_root = drive / "LDPlayer"
        if ldplayer_root.is_dir():
            search_roots[str(ldplayer_root.resolve()).lower()] = ldplayer_root

    # Also honor custom and registry install roots discovered by the existing
    # registry/environment logic, not just the conventional C:\\LDPlayer tree.
    for root in _known_roots():
        candidate = root if root.name.lower().startswith("ldplayer") else root / "LDPlayer"
        try:
            if candidate.is_dir():
                search_roots[str(candidate.resolve()).lower()] = candidate
            if root.name.lower().startswith("ldplayer") and root.is_dir():
                search_roots[str(root.resolve()).lower()] = root
        except OSError:
            continue

    for root in search_roots.values():
        _ensure_ldplayer_configs(root)
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        # Inspect the top-level install and versioned siblings independently.
        candidates = [root, *[child for child in children if child.is_dir()]]
        for install_root in candidates:
            try:
                for current, dirs, files in os.walk(
                    str(install_root), topdown=True, onerror=lambda _error: None
                ):
                    dirs[:] = [
                        name for name in dirs
                        if name.lower() not in {
                            "$recycle.bin", "system volume information", "windows",
                            "winsxs", "windowsapps", "node_modules", ".git",
                            "__pycache__", ".venv", "venv",
                        }
                    ]
                    lowered = {name.lower(): name for name in files}
                    for executable in ("ldconsole.exe", "dnconsole.exe"):
                        actual = lowered.get(executable)
                        if actual:
                            path = Path(current) / actual
                            consoles[str(path.resolve()).lower()] = path
            except OSError:
                continue
    # Keep the second return value for compatibility with callers/tests; it is
    # intentionally empty because vms\\config files are not inventory records.
    return list(consoles.values()), {}


def _config_instance_name(path: Path) -> str:
    """Extract a useful VM title from common LDPlayer config key/value formats."""
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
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
    """Return the per-instance config path shared by LDPlayer 9 and 14."""
    return Path(console_path).parent / "vms" / "config" / f"leidian{int(index)}.config"


def ensure_ldplayer_adb_debug(
    config_path: str | Path, *, require_existing: bool = False
) -> bool:
    """Set basicSettings.adbDebug to 1 (Open local connection), preserving other settings."""
    path = Path(config_path)
    if not path.is_file():
        if require_existing:
            raise FileNotFoundError(f"LDPlayer instance config was not found: {path}")
        return False

    original = path.read_text(encoding="utf-8", errors="replace")
    try:
        parsed = json.loads(original)
    except (TypeError, ValueError):
        parsed = None

    updated = original
    if isinstance(parsed, dict):
        # LDPlayer builds have used both a literal dotted key and a nested section.
        parsed["basicSettings.adbDebug"] = 1
        section = parsed.get("basicSettings")
        if isinstance(section, dict):
            section["adbDebug"] = 1
        updated = json.dumps(parsed, ensure_ascii=False, indent=2) + (
            "\n" if original.endswith("\n") else ""
        )
    else:
        dotted = re.compile(
            r'(?P<prefix>["\']?basicSettings\.adbDebug["\']?\s*[:=]\s*)'
            r'(?P<value>["\']?\d+["\']?)',
            flags=re.IGNORECASE,
        )
        nested = re.compile(
            r'(?P<prefix>["\']?basicSettings["\']?\s*:\s*\{[^}]*?'
            r'["\']?adbDebug["\']?\s*:\s*)(?P<value>["\']?\d+["\']?)',
            flags=re.IGNORECASE | re.DOTALL,
        )
        match = dotted.search(original) or nested.search(original)
        if match:
            if match.group("value").strip('"\'') == "1":
                return True
            updated = (
                original[:match.start("value")] + "1"
                + original[match.end("value"):]
            )
        else:
            stripped = original.rstrip()
            if stripped.endswith("}"):
                before = stripped[:-1].rstrip()
                separator = "" if before.endswith("{") else ","
                updated = before + separator + '\n  "basicSettings.adbDebug": 1\n}'
                if original.endswith("\n"):
                    updated += "\n"
            elif stripped:
                updated = stripped + '\nbasicSettings.adbDebug=1\n'
            else:
                updated = '"basicSettings.adbDebug": 1\n'

    if updated != original:
        path.write_text(updated, encoding="utf-8", newline="")
    return True


def ensure_ldplayer_instance_adb_debug(
    console_path: str | Path, index: int, *, require_existing: bool = False
) -> bool:
    return ensure_ldplayer_adb_debug(
        ldplayer_config_path(console_path, index), require_existing=require_existing
    )


def _ensure_ldplayer_configs(install_root: Path) -> None:
    """Enable ADB on every existing per-instance config in one LDPlayer installation."""
    candidates = [install_root]
    try:
        candidates.extend(child for child in install_root.iterdir() if child.is_dir())
    except OSError:
        pass
    for candidate in candidates:
        config_dir = candidate / "vms" / "config"
        try:
            config_files = list(config_dir.glob("leidian*.config"))
        except OSError:
            continue
        for config_file in config_files:
            try:
                ensure_ldplayer_adb_debug(config_file)
            except OSError:
                # Discovery stays available on read-only installs; launch reports failures.
                continue


def _adb_port_from_serial(serial: str | None) -> int | None:
    """Extract the host-side port represented by a confirmed ADB serial."""
    if not serial:
        return None
    tcp = re.fullmatch(r"127\.0\.0\.1:(\d{1,5})", str(serial))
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
    return (
        f"emulator-{5554 + slot * 2}",
        f"127.0.0.1:{5555 + slot * 2}",
    )


def _matching_ldplayer_adb_serial(
    adb_records: list[dict[str, Any]], index: int, known_serial: str | None = None
) -> str | None:
    by_serial = {str(row.get("endpoint")): row for row in adb_records}
    candidates = list(ldplayer_expected_adb_serials(index))
    if known_serial in candidates:
        candidates.remove(known_serial)
        candidates.insert(0, known_serial)
    for candidate in candidates:
        row = by_serial.get(candidate)
        if row and row.get("adb_state") == "device":
            return candidate
    return None


def resolve_ldplayer_adb_serial(
    console_path: str,
    index: int,
    adb_path: str | None = None,
    known_serial: str | None = None,
    timeout: int = 30,
) -> str:
    """Resolve a running slot to its real, attached serial using its bundled ADB."""
    adb = Path(adb_path) if adb_path else Path(find_adb_for_console(console_path))
    if adb.name.lower() not in {"adb.exe", "adb"} or not adb.is_file():
        raise FileNotFoundError(
            "A verified ADB executable is required for this LDPlayer installation."
        )

    candidates = ldplayer_expected_adb_serials(index)
    deadline = time.monotonic() + max(0, min(int(timeout), 240))
    connect_attempted = False
    while True:
        output = _run([str(adb), "devices", "-l"], timeout=5)
        records = parse_adb_devices(output, str(adb))
        serial = _matching_ldplayer_adb_serial(records, int(index), known_serial)
        if serial:
            return serial

        # A TCP ADB listener may not appear until explicitly connected. The
        # candidate is still accepted only after it reappears as "device".
        tcp_candidate = candidates[1]
        if not connect_attempted:
            connect_attempted = True
            try:
                run_hidden(
                    [str(adb), "connect", tcp_candidate],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=5, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            continue

        if time.monotonic() >= deadline:
            break
        time.sleep(1)

    raise RuntimeError(
        f"LDPlayer index {int(index)} has no attached ADB device. "
        f"Expected one of: {', '.join(candidates)}."
    )


def _ldplayer_installation_records_with_status(
    consoles: list[Path],
) -> tuple[list[dict[str, Any]], set[int], set[str]]:
    """Use each installation's list2 output plus its matching on-disk VM directory."""
    by_install: dict[str, dict[str, Any]] = {}
    for console in consoles:
        root = console.parent
        root_key = str(root.resolve()).lower()
        entry = by_install.setdefault(root_key, {"root": root, "consoles": []})
        entry["consoles"].append(console)

    records: list[dict[str, Any]] = []
    ports: set[int] = set()
    scanned_console_paths: set[str] = set()
    ordered = sorted(by_install.items(), key=lambda item: item[0])
    for install_number, (_key, install) in enumerate(ordered, start=1):
        candidates = sorted(
            install.get("consoles", []),
            key=lambda path: (path.name.lower() != "ldconsole.exe", str(path).lower()),
        )
        console = candidates[0] if candidates else None
        if console is None:
            continue
        _ensure_ldplayer_configs(console.parent)

        output, command_succeeded = _run_with_status([str(console), "list2"])
        if command_succeeded:
            scanned_console_paths.add(str(console.resolve()).lower())

        listed: dict[int, dict[str, Any]] = {}
        adb_path = console.parent / "adb.exe"
        for record in parse_ldconsole_list2(output, str(console)):
            index = int(record["emulator_index"])
            # A list2 row is real only while its matching VM disk directory exists.
            vm_directory = console.parent / "vms" / f"leidian{index}"
            if not vm_directory.is_dir():
                continue
            try:
                ensure_ldplayer_instance_adb_debug(console, index)
            except OSError:
                pass
            serial = None
            if record.get("emulator_state") == "running" and adb_path.is_file():
                try:
                    serial = resolve_ldplayer_adb_serial(
                        str(console), index, adb_path=str(adb_path), timeout=0
                    )
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    serial = None
            port = _adb_port_from_serial(serial)
            record["adb_port"] = port
            record["adb_serial"] = serial
            record["endpoint"] = serial
            record["console_path"] = str(console)
            listed[index] = record
            if port:
                ports.add(port)

        version_match = re.search(r"ldplayer(\d+)", str(install["root"]), flags=re.IGNORECASE)
        install_label = f"ldplayer{version_match.group(1)}" if version_match else f"ldplayer-install{install_number}"
        for index, record in sorted(listed.items()):
            version_prefix = f"[LD{version_match.group(1)}]" if version_match else f"[LD{install_number}]"
            record["name"] = f"{version_prefix} {record['name']}"
            record["discovery_key"] = f"{install_label}-{index}"
            record["ldconsole_path"] = str(console)
            records.append(record)
    return records, ports, scanned_console_paths


def _ldplayer_installation_records(
    consoles: list[Path], config_groups: dict[str, list[Path]] | None = None
) -> tuple[list[dict[str, Any]], set[int]]:
    """Compatibility wrapper; config files deliberately do not create instance rows."""
    records, ports, _scanned = _ldplayer_installation_records_with_status(consoles)
    return records, ports


def scan_host_emulators_with_status() -> tuple[list[dict[str, Any]], set[str]]:
    """Scan host emulators and report which LDPlayer consoles returned list2 successfully."""
    if not WINDOWS_ONLY:
        return [], set()

    filesystem_consoles, _unused_config_groups = _scan_ldplayer_filesystem()
    console_map = {
        str(path.resolve()).lower(): path for path in
        [*_find_executables(("ldconsole.exe", "dnconsole.exe")), *filesystem_consoles]
    }
    ldplayer_records, ld_ports, scanned_console_paths = _ldplayer_installation_records_with_status(
        list(console_map.values())
    )
    discovered: list[dict[str, Any]] = list(ldplayer_records)

    ldplayer_serials = {
        str(record.get("endpoint")) for record in ldplayer_records
        if record.get("endpoint")
    }
    adb_paths = _find_executables(("adb.exe", "HD-Adb.exe"))
    for adb in adb_paths:
        for record in parse_adb_devices(_run([str(adb), "devices", "-l"]), str(adb)):
            if record.get("endpoint") in ldplayer_serials or record["adb_port"] in ld_ports:
                continue
            discovered.append(record)

    unique: dict[str, dict[str, Any]] = {}
    for record in discovered:
        unique[record["discovery_key"]] = record
    return list(unique.values()), scanned_console_paths


def scan_host_emulators() -> list[dict[str, Any]]:
    """Backward-compatible scanner entry point returning validated device rows only."""
    return scan_host_emulators_with_status()[0]


def launch_ldplayer_instance(console_path: str, index: int) -> None:
    """Launch one existing LDPlayer instance without a shell command interpreter."""
    console = Path(console_path)
    if console.name.lower() not in {"ldconsole.exe", "dnconsole.exe"}:
        raise ValueError("The selected executable is not an LDPlayer console.")
    if not console.is_file():
        raise FileNotFoundError("The discovered LDPlayer console executable is no longer available.")
    ensure_ldplayer_instance_adb_debug(console, int(index), require_existing=True)
    popen_hidden(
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

    # Check the instance config even when the VM was already running before
    # this app-launch request; the setting is required for the local ADB bridge.
    if console_path and emulator_index is not None:
        ensure_ldplayer_instance_adb_debug(
            console_path, int(emulator_index), require_existing=True
        )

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
    if adb.name.lower() not in {"adb.exe", "adb"} or not adb.is_file():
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


def find_adb_for_console(console_path: str) -> str:
    """Find ADB bundled with the owning LDPlayer install before considering PATH."""
    console = Path(console_path)
    candidates = [
        console.parent / "adb.exe",
        console.parent / "adb" / "adb.exe",
        console.parent.parent / "adb.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    path_adb = shutil.which("adb.exe") or shutil.which("adb")
    if path_adb:
        return str(Path(path_adb).resolve())
    for candidate in _find_executables(("adb.exe",)):
        if "ldplayer" in str(candidate).lower():
            return str(candidate.resolve())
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
    adb_path: str, adb_serial: str | int, max_width: int = 480, timeout: int = 15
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

    try:
        result = run_hidden(
            [str(adb), "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("ADB screen capture timed out.") from exc
    except OSError as exc:
        raise RuntimeError("ADB could not execute the screen capture command.") from exc

    png_bytes = result.stdout or b""
    if result.returncode != 0 or not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raw_error = result.stderr or b""
        detail = (
            raw_error.decode("utf-8", errors="replace")
            if isinstance(raw_error, bytes) else str(raw_error)
        ).strip()
        raise RuntimeError(detail[:300] or "ADB did not return a valid PNG screen frame.")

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
