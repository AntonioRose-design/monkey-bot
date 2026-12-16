"""Host bootstrap and SHA-256 verified Android guest image provisioning."""
from __future__ import annotations
import hashlib, os, platform, re, shutil, subprocess, urllib.request
from pathlib import Path
from urllib.parse import urlparse

RUNTIME_HOME = Path(os.environ.get("MONKEY_EMULATOR_HOME", Path.home() / ".monkey-emulator")).expanduser()
BASE_DIR = RUNTIME_HOME / "base"
BASE_IMAGE = BASE_DIR / "base-android-antlegion.qcow2"
ANDROID_X86_9R2_ISO_URL = "https://sourceforge.net/projects/android-x86/files/Release%209.0/android-x86_64-9.0-r2.iso/download"
ANDROID_X86_9R2_ISO_SHA256 = "f7eb8fc56f29ad5432335dc054183acf086c539f3990f0b6e9ff58bd6df4604e"
INSTALLER_ISO = BASE_DIR / "android-x86_64-9.0-r2.iso"
INSTALLER_DISK = BASE_DIR / "android-x86-9.0-r2-install.qcow2"
INSTALLER_PID_FILE = BASE_DIR / "android-x86-installer.pid"


def _run_hidden(*args, **kwargs):
    """Run a host utility without flashing a console window on Windows."""
    if platform.system() == "Windows":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.run(*args, **kwargs)


def _popen_hidden(*args, **kwargs):
    """Start a host utility without flashing a console window on Windows."""
    if platform.system() == "Windows":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.Popen(*args, **kwargs)


def locate_qemu():
    candidates = []
    if os.environ.get("MONKEY_EMULATOR_QEMU"):
        candidates.append(Path(os.environ["MONKEY_EMULATOR_QEMU"]).expanduser())
    if platform.system() == "Windows":
        candidates += [Path(r"C:\Program Files\qemu\qemu-system-x86_64.exe"), Path(r"C:\Program Files\QEMU\qemu-system-x86_64.exe")]
    else:
        candidates.append(Path("/usr/bin/qemu-system-x86_64"))
    return next((str(p) for p in candidates if p.is_file()), None) or shutil.which("qemu-system-x86_64")


def locate_qemu_img():
    candidates = [Path(r"C:\Program Files\qemu\qemu-img.exe"), Path(r"C:\Program Files\QEMU\qemu-img.exe")] if platform.system() == "Windows" else []
    return next((str(p) for p in candidates if p.is_file()), None) or shutil.which("qemu-img")


def install_qemu():
    existing_qemu, existing_qemu_img = locate_qemu(), locate_qemu_img()
    if existing_qemu and existing_qemu_img:
        return {"installed": True, "already_present": True, "qemu": existing_qemu, "qemu_img": existing_qemu_img, "command": []}
    if platform.system() == "Windows":
        if not shutil.which("winget"):
            raise RuntimeError("winget is required. Install App Installer and retry.")
        command = ["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU", "--accept-package-agreements", "--accept-source-agreements"]
    elif platform.system() == "Linux":
        if not shutil.which("apt-get"):
            raise RuntimeError("Automatic installation supports Debian/Ubuntu/ChromeOS Linux containers with apt-get.")
        command = ([] if hasattr(os, "geteuid") and os.geteuid() == 0 else ["sudo"]) + ["apt-get", "install", "-y", "qemu-system-x86", "qemu-utils"]
    else:
        raise RuntimeError("Automatic QEMU installation is supported only on Windows and Debian-family Linux.")
    done = _run_hidden(command, capture_output=True, text=True, timeout=900, check=False)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout or "QEMU installation failed")[-1200:])
    qemu, qemu_img = locate_qemu(), locate_qemu_img()
    if not qemu or not qemu_img:
        raise RuntimeError("Installer completed but qemu-system-x86_64 and qemu-img are not both discoverable. Restart the terminal or add the QEMU install folder to PATH, then retry.")
    return {"installed": True, "qemu": qemu, "qemu_img": qemu_img, "command": command}


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def import_base(source, expected_sha256=None, qemu_img=None):
    """Import a local disk and calculate its digest; an expected digest is optional."""
    source = Path(source).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("Android image must be a regular file.")
    actual_source_sha256 = sha256(source)
    provided_digest = expected_sha256 not in (None, "")
    if provided_digest:
        if not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
            raise ValueError("Expected SHA-256 must contain exactly 64 hexadecimal characters.")
        if actual_source_sha256.lower() != expected_sha256.lower():
            raise ValueError("Android image checksum mismatch.")
    expected_sha256 = actual_source_sha256
    ext = source.suffix.lower()
    if ext == ".iso":
        raise ValueError("An ISO is installation media, not a bootable disk. Install it onto a virtual disk before importing.")
    if ext not in (".qcow2", ".vmdk", ".img", ".raw"):
        raise ValueError("Supported import formats: qcow2, vmdk, img, raw.")
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BASE_DIR / "base-android-antlegion.tmp.qcow2"
    tmp.unlink(missing_ok=True)
    if ext == ".qcow2":
        shutil.copyfile(source, tmp)
    else:
        binary = qemu_img or locate_qemu_img()
        if not binary:
            raise FileNotFoundError("Install QEMU/qemu-img before converting this disk.")
        fmt = "vmdk" if ext == ".vmdk" else "raw"
        _run_hidden([binary, "convert", "-p", "-f", fmt, "-O", "qcow2", str(source), str(tmp)], check=True, timeout=3600)
    if not tmp.is_file() or tmp.stat().st_size < 1024 * 1024:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Imported disk is missing or unexpectedly small.")
    os.replace(tmp, BASE_IMAGE)
    digest = sha256(BASE_IMAGE)
    (BASE_DIR / "base-android-antlegion.qcow2.sha256").write_text(digest + "\n", encoding="ascii")
    return {"path": str(BASE_IMAGE), "sha256": digest, "source_sha256": actual_source_sha256, "checksum_source": "computed-local" if not provided_digest else "verified-against-expected", "verified": True}


def _manifest_digest(url, manifest_url=None):
    """Read a SHA-256 sidecar/manifest; never accept an unverified remote disk."""
    candidates = [manifest_url] if manifest_url else [url + ".sha256"]
    for candidate in candidates:
        if not candidate or not str(candidate).lower().startswith("https://"):
            raise ValueError("Disk checksum manifests must use HTTPS.")
        request = urllib.request.Request(str(candidate), headers={"User-Agent": "Monkey-Emulator/0.2"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                final_url = getattr(response, "geturl", lambda: candidate)()
                if not str(final_url).lower().startswith("https://"):
                    raise ValueError("Disk checksum manifest redirected away from HTTPS.")
                raw = response.read(8192).decode("utf-8", errors="replace")
        except ValueError:
            raise
        except Exception:
            if manifest_url:
                raise ValueError("Could not fetch the configured Android disk SHA-256 manifest.")
            continue
        try:
            payload = __import__("json").loads(raw)
            if isinstance(payload, dict):
                digest = payload.get("sha256") or payload.get("checksum") or payload.get("sha-256")
                if not digest and isinstance(payload.get("files"), dict):
                    digest = payload["files"].get(Path(urlparse(url).path).name)
                if isinstance(digest, str) and re.fullmatch(r"[a-fA-F0-9]{64}", digest.strip()):
                    return digest.strip().lower()
        except (ValueError, TypeError):
            pass
        match = re.search(r"(?i)\b([a-f0-9]{64})\b", raw)
        if match:
            return match.group(1).lower()
        raise ValueError("The Android disk manifest did not contain a valid SHA-256 digest.")
    raise ValueError("No SHA-256 was supplied and no HTTPS .sha256 manifest was available. Remote disks remain fail-closed.")


def fetch_base(url, expected_sha256=None, qemu_img=None, manifest_url=None):
    if expected_sha256 not in (None, "") and (
        not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256)
    ):
        raise ValueError("Expected SHA-256 must contain exactly 64 hexadecimal characters.")
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        raise ValueError("Base image downloads require HTTPS.")
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(urlparse(url).path).suffix.lower()
    if ext not in (".qcow2", ".vmdk", ".img", ".raw"):
        raise ValueError("Download URL must end in .qcow2, .vmdk, .img or .raw; ISO installers are not boot disks.")
    staged = BASE_DIR / ("downloaded" + ext)
    request = urllib.request.Request(url, headers={"User-Agent": "Monkey-Emulator/0.1"})
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=45) as response, staged.open("wb") as output:
            if not str(getattr(response, "geturl", lambda: url)()).lower().startswith("https://"):
                raise ValueError("Android disk download redirected away from HTTPS.")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk: break
                total += len(chunk)
                if total > 16 * 1024**3: raise ValueError("Image exceeds the 16 GiB download limit.")
                output.write(chunk)
        return import_base(staged, expected_sha256 or _manifest_digest(url, manifest_url), qemu_img)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise



def download_official_android_x86_iso() -> dict:
    """Resolve and SHA-256 verify the official Android-x86 9.0-r2 x86_64 installer."""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    if INSTALLER_ISO.is_file() and sha256(INSTALLER_ISO) == ANDROID_X86_9R2_ISO_SHA256:
        return {"path": str(INSTALLER_ISO), "sha256": ANDROID_X86_9R2_ISO_SHA256, "cached": True}
    temporary = INSTALLER_ISO.with_suffix(".iso.part")
    temporary.unlink(missing_ok=True)
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(
        ANDROID_X86_9R2_ISO_URL,
        headers={"User-Agent": "Monkey-Emulator/0.3 (+https://github.com/monkey1923/monkey-emulator)"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            final_url = getattr(response, "geturl", lambda: ANDROID_X86_9R2_ISO_URL)()
            if not str(final_url).lower().startswith("https://"):
                raise ValueError("The Android-x86 mirror redirected away from HTTPS.")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 2 * 1024**3:
                    raise ValueError("The official Android-x86 ISO exceeds the 2 GiB safety limit.")
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        actual = digest.hexdigest()
        if actual != ANDROID_X86_9R2_ISO_SHA256:
            raise ValueError("The official Android-x86 ISO SHA-256 did not match the pinned release digest.")
        os.replace(temporary, INSTALLER_ISO)
        return {"path": str(INSTALLER_ISO), "sha256": actual, "cached": False, "bytes": total}
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _installer_process_is_running() -> bool:
    try:
        pid = int(INSTALLER_PID_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        INSTALLER_PID_FILE.unlink(missing_ok=True)
        return False
    except PermissionError:
        return True


def launch_android_x86_installer() -> dict:
    """Create a new isolated QCOW2 install target and open the official ISO installer.

    Android-x86 9.0-r2 is distributed as an ISO, not a preinstalled QCOW2.
    The installer must be completed inside this isolated virtual disk before
    it can be promoted to the shared Monkey Emulator base image.
    """
    host = install_qemu()
    iso = download_official_android_x86_iso()
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    if not INSTALLER_DISK.exists():
        create = _run_hidden(
            [host["qemu_img"], "create", "-f", "qcow2", str(INSTALLER_DISK), "16G"],
            capture_output=True, text=True, timeout=120, check=False,
        )
        if create.returncode:
            raise RuntimeError((create.stderr or create.stdout or "Could not create the isolated Android installer disk.")[-900:])
    elif not INSTALLER_DISK.is_file():
        raise ValueError("The Android installer target exists but is not a regular file.")
    if _installer_process_is_running():
        return {
            "stage": "android_installer_open",
            "installer_running": True,
            "requires_interactive_install": True,
            "installer_iso": iso["path"],
            "installer_disk": str(INSTALLER_DISK),
            "message": "The Android-x86 installer window is already open. Finish the installation there; do not create or format another disk.",
        }
    qemu = host["qemu"]
    display = "sdl" if platform.system() == "Windows" else "gtk"
    accelerator = "tcg"
    if platform.system() == "Windows":
        try:
            capabilities = _run_hidden([qemu, "-accel", "help"], capture_output=True, text=True, timeout=8, check=False)
            if "whpx" in (capabilities.stdout + capabilities.stderr).lower():
                accelerator = "whpx"
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif platform.system() == "Linux" and Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK):
        accelerator = "kvm"
    command = [
        qemu, "-machine", "q35", "-accel", accelerator, "-m", "2048", "-smp", "2",
        "-drive", f"file={INSTALLER_DISK},format=qcow2,if=virtio",
        "-cdrom", str(INSTALLER_ISO), "-boot", "order=d,menu=on",
        "-nic", "user,model=virtio-net-pci", "-vga", "std",
        "-display", display, "-serial", "none", "-monitor", "none",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if platform.system() == "Windows" else 0
    process = _popen_hidden(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=(platform.system() != "Windows"),
        creationflags=creationflags,
    )
    INSTALLER_PID_FILE.write_text(str(process.pid), encoding="ascii")
    return {
        "stage": "android_installer_open",
        "installer_running": True,
        "requires_interactive_install": True,
        "installer_iso": iso["path"],
        "installer_iso_sha256": iso["sha256"],
        "installer_disk": str(INSTALLER_DISK),
        "disk_size_gib": 16,
        "qemu_command": command,
        "message": "Complete Android-x86 installation in the QEMU window. The 16 GiB target is a new isolated virtual disk; no host disk is touched. Close the installer window, then run Auto-Setup again to verify Android boot and finish Ant Legion linking.",
    }


def finalize_android_x86_installer_disk() -> dict:
    """Promote the isolated disk only after the installer process has exited."""
    if _installer_process_is_running():
        raise RuntimeError("Finish Android-x86 installation and close its QEMU window before completing Auto-Setup.")
    if not INSTALLER_DISK.is_file() or INSTALLER_DISK.stat().st_size < 1024 * 1024:
        raise FileNotFoundError("The isolated Android installer disk is missing or incomplete.")
    qemu_img = locate_qemu_img()
    if not qemu_img:
        raise FileNotFoundError("qemu-img is unavailable; run Auto-Setup to install QEMU first.")
    checked = _run_hidden([qemu_img, "check", str(INSTALLER_DISK)],
                             capture_output=True, text=True, timeout=900, check=False)
    if checked.returncode:
        raise RuntimeError((checked.stderr or checked.stdout or "The installed Android disk failed qemu-img check.")[-900:])
    return import_base(INSTALLER_DISK, qemu_img=qemu_img)


def auto_provision_all(*, finalize: bool = False) -> dict:
    """Install QEMU, stage the official Android installer, then verify and populate a guest."""
    host = install_qemu()
    image_exists = BASE_IMAGE.is_file()
    if not image_exists and not finalize:
        return {"stage": "host_ready", "host": host, **launch_android_x86_installer()}
    if not image_exists and finalize:
        image = finalize_android_x86_installer_disk()
    else:
        image = {"path": str(BASE_IMAGE), "sha256": sha256(BASE_IMAGE), "verified": True, "existing": True}

    from engine import ant_legion_runtime as runtime
    runtime.verify_base()
    try:
        package = runtime.extract_local_apk()
    except FileNotFoundError as exc:
        return {
            "stage": "android_base_ready",
            "host": host,
            "image": image,
            "requires_local_ant_legion_source": True,
            "message": "Android base is in place. Start or connect LDPlayer/ADB with com.global.antgame installed, then run Auto-Setup again.",
            "source_error": str(exc),
        }

    instances = runtime.list_instances()
    instance = next((item for item in instances if item.get("name") == "MonkeyEmu-01"), None)
    if instance is None:
        instance = runtime.create("MonkeyEmu-01", 5555, 5901, "auto")
    instance_id = str(instance.get("id") or "")
    if not instance_id:
        raise RuntimeError("Could not create or locate MonkeyEmu-01.")
    current = runtime._find(instance_id)
    if not current.get("running") or not current.get("boot_verified"):
        boot = runtime.start(instance_id, boot_timeout=300, launch_game=False)
        if not boot.get("boot_verified"):
            return {
                "stage": "android_boot_not_verified", "host": host, "image": image,
                "instance_id": instance_id, "boot": boot,
                "message": "The Android guest did not pass live ADB boot verification. Ant Legion was not installed or launched.",
            }
    guest = runtime._find(instance_id)
    serial = f"127.0.0.1:{int(guest['adb_port'])}"
    installed = runtime._install_multiple(serial, package["apk_paths"], package.get("obb_paths") or [])
    game = runtime.launch_ant_legion(instance_id, timeout=90)
    readiness = runtime.status()
    return {
        "stage": "ready" if readiness.get("runtime_verified") else "game_not_verified",
        "host": host, "image": image, "instance_id": instance_id,
        "source_serial": package.get("source_serial"),
        "source_version_code": package.get("version_code"),
        "install": installed, "game": game, "readiness": readiness,
        "runtime_verified": bool(readiness.get("runtime_verified")),
    }


def status():
    return {"qemu": locate_qemu(), "qemu_img": locate_qemu_img(),
            "base_image": str(BASE_IMAGE) if BASE_IMAGE.is_file() else None,
            "base_image_sha256": sha256(BASE_IMAGE) if BASE_IMAGE.is_file() else None}
