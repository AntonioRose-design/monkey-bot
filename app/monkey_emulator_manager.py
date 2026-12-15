"""Safe host-side setup and lifecycle helpers for the bundled Monkey Emulator CLI."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from .emulator_scanner import find_monkeybot_adb, probe_monkey_emulator
from .process_utils import run_hidden

MONKEY_EMULATOR_ENGINE_COMMIT = "1efcd03c2731d0da9cc4781c4208dde15880c84b"
BUNDLED_ENGINE_ROOT = Path(__file__).resolve().parent / "vendor" / "monkey_emulator"
BUNDLED_ENGINE_RUNNER = BUNDLED_ENGINE_ROOT / "runner.py"
MAX_DISK_UPLOAD = 16 * 1024**3
MAX_APK_UPLOAD = 2 * 1024**3
_DISK_SUFFIXES = {".qcow2", ".img", ".raw", ".vmdk"}
_UPLOAD_ROOT = Path(os.environ.get("MONKEY_EMULATOR_UPLOAD_DIR", Path.home() / ".monkey-emulator" / "uploads")).expanduser()


def _cli_path() -> str:
    probe = probe_monkey_emulator()
    path = str(probe.get("cli_path") or "").strip()
    if not path:
        raise FileNotFoundError("Monkey Emulator CLI is not installed or discoverable on this host.")
    return path


def run_cli(command: str, *args: str, timeout: int = 240) -> dict[str, Any]:
    cli = _cli_path()
    cli_command = [sys.executable, cli] if Path(cli).suffix.lower() == ".py" else [cli]
    try:
        completed = run_hidden(
            [*cli_command, command, *[str(value) for value in args]],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(5, min(int(timeout), 1800)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Monkey Emulator {command} timed out.") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not start Monkey Emulator CLI: {exc}") from exc
    output = (completed.stdout or "").strip()
    if completed.returncode:
        detail = (completed.stderr or output or f"CLI exited with {completed.returncode}").strip()
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error", detail) if isinstance(parsed, dict) else detail
        except ValueError:
            pass
        raise RuntimeError(str(detail)[:700])
    try:
        result = json.loads(output) if output else {}
    except ValueError as exc:
        raise RuntimeError("Monkey Emulator CLI returned invalid JSON.") from exc
    return result if isinstance(result, dict) else {"result": result}


def _add_path_directory(directory: Path) -> None:
    """Add an existing tool directory to this process PATH once."""
    try:
        if not directory.is_dir():
            return
        resolved = str(directory.resolve())
    except OSError:
        return
    entries = os.environ.get("PATH", "").split(os.pathsep)
    normalized = {os.path.normcase(os.path.abspath(item)) for item in entries if item}
    if os.path.normcase(os.path.abspath(resolved)) not in normalized:
        os.environ["PATH"] = resolved + (os.pathsep + os.environ["PATH"] if os.environ.get("PATH") else "")


def _qemu_paths() -> tuple[str | None, str | None]:
    if platform.system() == "Windows":
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        directories = [program_files / "qemu", program_files / "QEMU", Path(r"C:\Program Files\qemu")]
        for directory in directories:
            _add_path_directory(directory)
        qemu = next((str(p / "qemu-system-x86_64.exe") for p in directories if (p / "qemu-system-x86_64.exe").is_file()), None)
        qemu_img = next((str(p / "qemu-img.exe") for p in directories if (p / "qemu-img.exe").is_file()), None)
        return (qemu or shutil.which("qemu-system-x86_64.exe") or shutil.which("qemu-system-x86_64"),
                qemu_img or shutil.which("qemu-img.exe") or shutil.which("qemu-img"))
    qemu = next((str(p) for p in (Path("/usr/bin/qemu-system-x86_64"), Path("/usr/local/bin/qemu-system-x86_64")) if p.is_file()), None) or shutil.which("qemu-system-x86_64")
    qemu_img = next((str(p) for p in (Path("/usr/bin/qemu-img"), Path("/usr/local/bin/qemu-img")) if p.is_file()), None) or shutil.which("qemu-img")
    return qemu, qemu_img


def install_engine() -> dict[str, Any]:
    """Expose the vendored Monkey Emulator CLI without network or pip installation."""
    if not BUNDLED_ENGINE_RUNNER.is_file():
        raise RuntimeError("The bundled Monkey Emulator runtime is missing from this MonkeyBot installation.")
    return {"installed": True, "already_present": True, "bundled": True,
            "cli": str(BUNDLED_ENGINE_RUNNER), "source_commit": MONKEY_EMULATOR_ENGINE_COMMIT}


def _adb_path() -> str | None:
    """Reuse MonkeyBot's shared platform-tools / LDPlayer ADB discovery."""
    found = find_monkeybot_adb()
    if not found:
        return None
    _add_path_directory(Path(found).resolve().parent)
    return str(Path(found).resolve())


def install_qemu() -> dict[str, Any]:
    """Install system QEMU directly; the emulator Python runtime is already bundled."""
    engine = install_engine()
    qemu, qemu_img = _qemu_paths()
    system = platform.system()
    commands: list[list[str]] = []
    if not (qemu and qemu_img):
        if system == "Windows":
            if not shutil.which("winget"):
                raise RuntimeError("QEMU is missing and winget is unavailable. Install Windows App Installer, then retry.")
            commands.append(["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU",
                             "--accept-source-agreements", "--accept-package-agreements"])
        elif system == "Linux":
            if not shutil.which("apt-get"):
                raise RuntimeError("Automatic QEMU setup supports Debian/Ubuntu/ChromeOS Linux hosts with apt-get.")
            prefix = [] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo"]
            commands.append(prefix + ["apt-get", "install", "-y", "qemu-system-x86", "qemu-utils"])
        else:
            raise RuntimeError("Automatic QEMU setup supports Windows and Debian-family Linux only.")
    for command in commands:
        completed = run_hidden(command, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=1200, check=False)
        if completed.returncode:
            detail = completed.stderr or completed.stdout or f"Installer exited with {completed.returncode}"
            raise RuntimeError(str(detail)[-900:])
        qemu, qemu_img = _qemu_paths()
    if not qemu or not qemu_img:
        raise RuntimeError("The QEMU installer completed, but qemu-system-x86_64 or qemu-img is not discoverable. Check C:\\Program Files\\qemu and retry.")
    adb = _adb_path()
    return {"installed": True, "already_present": not commands, "engine": engine,
            "qemu": qemu, "qemu_img": qemu_img, "adb": adb, "commands": commands}


def provision_base(*, source_path: str | None = None, url: str | None = None, sha256: str) -> dict[str, Any]:
    if not isinstance(sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256):
        raise ValueError("Provide the expected 64-character SHA-256 digest.")
    if bool(source_path) == bool(url):
        raise ValueError("Provide exactly one local disk path or HTTPS disk URL.")
    if url:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Android disk downloads require a valid HTTPS URL.")
        if Path(parsed.path).suffix.lower() not in _DISK_SUFFIXES:
            raise ValueError("URL must point to a .qcow2, .img, .raw or .vmdk disk. ISO is installer media, not a bootable disk.")
        result = run_cli("fetch-base-image", "--url", url, "--sha256", sha256, timeout=1800)
    else:
        path = Path(str(source_path)).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("Local Android image must be a regular file.")
        if path.suffix.lower() == ".iso":
            raise ValueError("ISO is installer media and requires an initial Android installation onto a virtual disk.")
        if path.suffix.lower() not in _DISK_SUFFIXES:
            raise ValueError("Supported local disk files: .qcow2, .img, .raw and .vmdk.")
        result = run_cli("fetch-base-image", "--import", str(path), "--sha256", sha256, timeout=1800)
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}


async def stage_upload(request, allowed_suffixes: set[str], max_bytes: int) -> tuple[Path, str, str]:
    filename = request.query_params.get("filename") or request.headers.get("x-file-name") or "upload.bin"
    filename = Path(str(filename).replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in allowed_suffixes:
        raise ValueError("Unsupported upload type. Expected: " + ", ".join(sorted(allowed_suffixes)))
    _UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="upload-", suffix=suffix, dir=str(_UPLOAD_ROOT))
    path = Path(raw_path)
    digest = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(fd, "wb") as stream:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Upload exceeds the {max_bytes // (1024**3)} GiB limit.")
                digest.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if total < 1024:
            raise ValueError("Uploaded file is empty or too small to be a valid disk/APK.")
        actual = digest.hexdigest()
        expected = request.headers.get("x-content-sha256", "").strip().lower()
        if expected and (not re.fullmatch(r"[a-f0-9]{64}", expected) or expected != actual):
            raise ValueError("Uploaded file SHA-256 does not match X-Content-SHA256.")
        return path, actual, filename
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def ensure_default_instance() -> dict[str, Any]:
    snapshot = run_cli("status", timeout=45)
    instances = snapshot.get("instances") or []
    item = next((entry for entry in instances if entry.get("name") == "MonkeyEmu-01"), None)
    if item is None:
        item = run_cli("create", "MonkeyEmu-01", "--adb-port", "5555", "--vnc-port", "5901", "--display", "auto", timeout=180)
    return item


def install_apk(apk_path: str, instance_id: str | None = None) -> dict[str, Any]:
    item = ensure_default_instance()
    selected = str(instance_id or item.get("id") or "").strip()
    if not selected:
        raise RuntimeError("Could not create or locate MonkeyEmu-01.")
    status = run_cli("status", timeout=45)
    rows = status.get("instances") or []
    current = next((entry for entry in rows if str(entry.get("id")) == selected), None)
    if not current:
        raise RuntimeError("The selected Monkey Emulator instance does not exist.")
    if current.get("running") and not current.get("boot_verified"):
        raise RuntimeError("The Android guest process is running but Android boot is not verified. Restart or verify the guest before installing the APK.")
    if not current.get("running"):
        run_cli("start", selected, "--boot-timeout", "240", "--no-launch", timeout=390)
    result = run_cli("install-apk", selected, str(Path(apk_path).resolve(strict=True)), timeout=300)
    return {"success": True, "instance_id": selected, "result": result, "readiness": probe_monkey_emulator()}



def extract_local_apk(*, serial: str | None = None, install: bool = False) -> dict[str, Any]:
    """Extract all Ant Legion APK splits and optionally apply only a newer verified source."""
    _adb_path()
    args: list[str] = []
    selected = str(serial or "").strip()
    if selected:
        if len(selected) > 160 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", selected):
            raise ValueError("The selected ADB source serial is invalid.")
        args.extend(["--serial", selected])
    if type(install) is not bool:
        raise ValueError("install must be a boolean.")
    extracted = run_cli("extract-apk", *args, timeout=600)
    update: dict[str, Any] = {"applied": False, "reason": "extracted_only"}
    if install:
        report = run_cli("check-update", *args, timeout=240)
        candidate = report.get("source") or {}
        newer_source_matches = (
            bool(report.get("update_available"))
            and candidate.get("serial") == extracted.get("source_serial")
            and int(candidate.get("version_code", -1)) == int(extracted.get("version_code", -2))
        )
        if newer_source_matches:
            update = run_cli("sync-game-update", *args, "--apply", timeout=1800)
        else:
            update = {"applied": False, "reason": "no_newer_verified_local_source", "check": report}
    return {"success": True, "result": {**extracted, "update": update},
            "readiness": probe_monkey_emulator()}


def check_game_update(*, serial: str | None = None) -> dict[str, Any]:
    """Read Ant Legion versionCode from local ADB sources and the Monkey Emulator image."""
    _adb_path()
    args: list[str] = []
    selected = str(serial or "").strip()
    if selected:
        if len(selected) > 160 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", selected):
            raise ValueError("The selected ADB source serial is invalid.")
        args.extend(["--serial", selected])
    return run_cli("check-update", *args, timeout=240)


def sync_game_update(*, auto_update_enabled: bool | None = None,
                     source_serial: str | None = None, update_url: str | None = None,
                     update_sha256: str | None = None, update_version_code: int | None = None,
                     update_version_name: str | None = None, apply: bool = False,
                     vision_update_required: bool = False) -> dict[str, Any]:
    """Persist update settings and optionally apply a verified newer Ant Legion build."""
    _adb_path()
    if auto_update_enabled is not None and type(auto_update_enabled) is not bool:
        raise ValueError("auto_update_enabled must be a boolean.")
    if type(apply) is not bool or type(vision_update_required) is not bool:
        raise ValueError("apply and vision_update_required must be booleans.")
    args: list[str] = []
    selected = str(source_serial or "").strip()
    if selected:
        if len(selected) > 160 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", selected):
            raise ValueError("The selected ADB source serial is invalid.")
        args.extend(["--serial", selected])
    if auto_update_enabled is not None:
        args.extend(["--auto-update-enabled", "true" if auto_update_enabled else "false"])
    for flag, value in (
        ("--update-url", update_url), ("--update-sha256", update_sha256),
        ("--update-version-code", update_version_code), ("--update-version-name", update_version_name),
    ):
        if value is not None:
            args.extend([flag, str(value)])
    if apply:
        args.append("--apply")
    if vision_update_required:
        args.append("--vision-update-required")
    result = run_cli("sync-game-update", *args, timeout=1800)
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}


def launch(name: str = "MonkeyEmu-01", adb_port: int = 5555, vnc_port: int = 5901, display: str = "auto", boot_timeout: int = 300) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]{1,48}", str(name or "")):
        raise ValueError("Instance name must be 1–48 safe characters.")
    if not 1024 <= int(adb_port) <= 65535 or not 5900 <= int(vnc_port) <= 65535:
        raise ValueError("ADB port must be 1024–65535 and VNC port 5900–65535.")
    if display not in {"auto", "gtk", "sdl", "vnc", "none"}:
        raise ValueError("Unsupported QEMU display mode.")
    result = run_cli("launch", "--name", name, "--adb-port", str(adb_port), "--vnc-port", str(vnc_port), "--display", display, "--boot-timeout", str(max(30, min(int(boot_timeout), 900))), timeout=max(240, int(boot_timeout) + 180))
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}
