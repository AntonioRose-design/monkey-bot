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

from .emulator_scanner import probe_monkey_emulator
from .process_utils import run_hidden

MONKEY_EMULATOR_ENGINE_REF = "7f8da4afec5d55f6e03d943082b50e62f09eb3ef"
MONKEY_EMULATOR_ENGINE_URL = f"https://github.com/monkey1923/monkey-emulator/archive/{MONKEY_EMULATOR_ENGINE_REF}.zip"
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
    try:
        completed = run_hidden(
            [cli, command, *[str(value) for value in args]],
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


def _qemu_paths() -> tuple[str | None, str | None]:
    candidates = []
    if platform.system() == "Windows":
        candidates = [
            Path(r"C:\Program Files\qemu\qemu-system-x86_64.exe"),
            Path(r"C:\Program Files\QEMU\qemu-system-x86_64.exe"),
        ]
    else:
        candidates = [Path("/usr/bin/qemu-system-x86_64")]
    qemu = next((str(p) for p in candidates if p.is_file()), None) or shutil.which("qemu-system-x86_64")
    img_candidates = [Path(r"C:\Program Files\qemu\qemu-img.exe"), Path(r"C:\Program Files\QEMU\qemu-img.exe")] if platform.system() == "Windows" else []
    qemu_img = next((str(p) for p in img_candidates if p.is_file()), None) or shutil.which("qemu-img")
    return qemu, qemu_img


def install_engine() -> dict[str, Any]:
    """Install the pinned, dependency-light monkey-emu CLI into a private venv."""
    existing = probe_monkey_emulator().get("cli_path")
    if existing:
        return {"installed": True, "already_present": True, "cli": str(existing)}
    home = Path.home() / ".monkey-emulator" / "venv"
    python = home / ("Scripts/python.exe" if platform.system() == "Windows" else "bin/python")
    if not python.is_file():
        created = run_hidden(
            [sys.executable, "-m", "venv", str(home)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300, check=False,
        )
        if created.returncode:
            detail = (created.stderr or created.stdout or "Could not create the Monkey Emulator virtual environment.")[-800:]
            raise RuntimeError(detail)
    if not python.is_file():
        raise RuntimeError("Python virtual environment was created, but its interpreter is missing.")
    installed = run_hidden(
        [str(python), "-m", "pip", "install", "--no-input", "--disable-pip-version-check", MONKEY_EMULATOR_ENGINE_URL],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=1200, check=False,
    )
    if installed.returncode:
        detail = (installed.stderr or installed.stdout or "Monkey Emulator CLI installation failed.")[-900:]
        raise RuntimeError(detail)
    cli = home / ("Scripts/monkey-emu.exe" if platform.system() == "Windows" else "bin/monkey-emu")
    if not cli.is_file():
        raise RuntimeError("Pinned Monkey Emulator installation completed, but the monkey-emu launcher was not created.")
    return {"installed": True, "already_present": False, "cli": str(cli), "version_ref": MONKEY_EMULATOR_ENGINE_REF}


def _adb_path() -> str | None:
    found = shutil.which("adb") or shutil.which("adb.exe")
    if found:
        return str(Path(found).resolve())
    if platform.system() == "Windows":
        roots = [
            Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Android" / "Sdk" / "platform-tools",
            Path(os.environ.get("ProgramFiles", r"C:\\Program Files")) / "Android" / "platform-tools",
        ]
        winget_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Microsoft" / "WinGet" / "Packages"
        roots.extend(winget_root.glob("Google.PlatformTools_*") if winget_root.is_dir() else [])
        for root in roots:
            candidates = [root / "adb.exe"] if root.name == "platform-tools" else [
                root / "adb.exe",
                root / "platform-tools" / "adb.exe",
            ]
            candidate = next((item for item in candidates if item.is_file()), None)
            if candidate is not None:
                # Make the current MonkeyBot process and subsequent subprocesses
                # able to resolve ADB without requiring a desktop restart.
                os.environ["PATH"] = str(candidate.parent) + os.pathsep + os.environ.get("PATH", "")
                return str(candidate)
    return None


def install_qemu() -> dict[str, Any]:
    engine = install_engine()
    qemu, qemu_img = _qemu_paths()
    adb = _adb_path()
    system = platform.system()
    commands = []
    if not (qemu and qemu_img):
        if system == "Windows":
            if not shutil.which("winget"):
                raise RuntimeError("QEMU is missing and winget is unavailable. Install Windows App Installer, then retry.")
            commands.append(["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU", "--silent", "--accept-package-agreements", "--accept-source-agreements"])
        elif system == "Linux":
            if not shutil.which("apt-get"):
                raise RuntimeError("Automatic setup supports Debian/Ubuntu/ChromeOS Linux containers with apt-get.")
            prefix = [] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo"]
            commands.append(prefix + ["apt-get", "install", "-y", "qemu-system-x86", "qemu-system-gui", "qemu-utils"])
        else:
            raise RuntimeError("Automatic QEMU setup supports Windows and Debian-family Linux only.")
    if not adb:
        if system == "Windows":
            if not shutil.which("winget"):
                raise RuntimeError("Android Platform-Tools (ADB) is missing and winget is unavailable.")
            commands.append(["winget", "install", "-e", "--id", "Google.PlatformTools", "--silent", "--accept-package-agreements", "--accept-source-agreements"])
        elif system == "Linux":
            if not shutil.which("apt-get"):
                raise RuntimeError("ADB is missing and automatic setup requires apt-get on Linux.")
            prefix = [] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo"]
            commands.append(prefix + ["apt-get", "install", "-y", "adb"])
    for command in commands:
        completed = run_hidden(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)
        if completed.returncode:
            detail = completed.stderr or completed.stdout or f"Installer exited with {completed.returncode}"
            raise RuntimeError(str(detail)[-900:])
        # Refresh winget/package-manager PATH changes after each install.
        qemu, qemu_img = _qemu_paths()
        adb = _adb_path()
    if not qemu or not qemu_img:
        raise RuntimeError("Installer completed, but QEMU or qemu-img is not discoverable yet. Restart MonkeyBot Desktop or add the QEMU install folder to PATH.")
    if not adb:
        raise RuntimeError("Android Platform-Tools installation completed, but adb is not discoverable. Add platform-tools to PATH and retry.")
    return {
        "installed": True,
        "already_present": not commands,
        "engine": engine,
        "qemu": qemu,
        "qemu_img": qemu_img,
        "adb": adb,
        "commands": commands,
    }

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


def launch(name: str = "MonkeyEmu-01", adb_port: int = 5555, vnc_port: int = 5901, display: str = "auto", boot_timeout: int = 300) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]{1,48}", str(name or "")):
        raise ValueError("Instance name must be 1–48 safe characters.")
    if not 1024 <= int(adb_port) <= 65535 or not 5900 <= int(vnc_port) <= 65535:
        raise ValueError("ADB port must be 1024–65535 and VNC port 5900–65535.")
    if display not in {"auto", "gtk", "sdl", "vnc", "none"}:
        raise ValueError("Unsupported QEMU display mode.")
    result = run_cli("launch", "--name", name, "--adb-port", str(adb_port), "--vnc-port", str(vnc_port), "--display", display, "--boot-timeout", str(max(30, min(int(boot_timeout), 900))), timeout=max(240, int(boot_timeout) + 180))
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}
