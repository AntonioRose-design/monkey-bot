"""Host bootstrap and SHA-256 verified Android guest image provisioning."""
from __future__ import annotations
import hashlib, os, platform, re, shutil, subprocess, sys, urllib.request
from pathlib import Path
from urllib.parse import urlparse

RUNTIME_HOME = Path(os.environ.get("MONKEY_EMULATOR_HOME", Path.home() / ".monkey-emulator")).expanduser()
BASE_DIR = RUNTIME_HOME / "base"
BASE_IMAGE = BASE_DIR / "base-android-antlegion.qcow2"


def _host_system() -> str:
    if os.name == "nt":
        return "Windows"
    if sys.platform == "darwin":
        return "Darwin"
    return "Linux"
ANDROID_X86_9R2_ISO_URL = "https://sourceforge.net/projects/android-x86/files/Release%209.0/android-x86_64-9.0-r2.iso/download"
ANDROID_X86_9R2_ISO_SHA256 = "f7eb8fc56f29ad5432335dc054183acf086c539f3990f0b6e9ff58bd6df4604e"
INSTALLER_ISO = BASE_DIR / "android-x86_64-9.0-r2.iso"


def _run_hidden(*args, **kwargs):
    """Run a host utility without flashing a console window on Windows."""
    if _host_system() == "Windows":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.run(*args, **kwargs)


def _popen_hidden(*args, **kwargs):
    """Start a host utility without flashing a console window on Windows."""
    if _host_system() == "Windows":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.Popen(*args, **kwargs)


def locate_qemu():
    candidates = []
    if os.environ.get("MONKEY_EMULATOR_QEMU"):
        candidates.append(Path(os.environ["MONKEY_EMULATOR_QEMU"]).expanduser())
    if _host_system() == "Windows":
        candidates += [Path(r"C:\Program Files\qemu\qemu-system-x86_64.exe"), Path(r"C:\Program Files\QEMU\qemu-system-x86_64.exe")]
    else:
        candidates.append(Path("/usr/bin/qemu-system-x86_64"))
    return next((str(p) for p in candidates if p.is_file()), None) or shutil.which("qemu-system-x86_64")


def locate_qemu_img():
    candidates = [Path(r"C:\Program Files\qemu\qemu-img.exe"), Path(r"C:\Program Files\QEMU\qemu-img.exe")] if _host_system() == "Windows" else []
    return next((str(p) for p in candidates if p.is_file()), None) or shutil.which("qemu-img")


def install_qemu():
    existing_qemu, existing_qemu_img = locate_qemu(), locate_qemu_img()
    if existing_qemu and existing_qemu_img:
        return {"installed": True, "already_present": True, "qemu": existing_qemu, "qemu_img": existing_qemu_img, "command": []}
    if _host_system() == "Windows":
        if not shutil.which("winget"):
            raise RuntimeError("winget is required. Install App Installer and retry.")
        command = ["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU", "--accept-package-agreements", "--accept-source-agreements"]
    elif _host_system() == "Linux":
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


def launch_android_x86_installer(progress_callback=None) -> dict:
    """Run the verified ISO installer in a storage-isolated QEMU device graph."""
    from engine import unattended_install

    host = install_qemu()
    iso = download_official_android_x86_iso()
    result = unattended_install.install_android_x86(
        qemu=host["qemu"],
        qemu_img=host["qemu_img"],
        base_dir=BASE_DIR,
        iso=iso["path"],
        progress=progress_callback,
    )
    return {
        "stage": "android_install_complete",
        "host": host,
        "installer_iso": iso["path"],
        "installer_iso_sha256": iso["sha256"],
        "image": result,
        "message": "Android-x86 installation finished on the managed QCOW2 only. The base image still needs a live Android/ADB boot verification before it is marked installed.",
    }


def finalize_android_x86_installer_disk() -> dict:
    """Retained only to give older callers a clear migration diagnostic."""
    raise RuntimeError(
        "The interactive installer/finalize flow has been removed. Run Auto-Setup again; "
        "Android-x86 is now installed unattended into the managed base QCOW2."
    )


def auto_provision_all(*, finalize: bool = False, progress_callback=None) -> dict:
    """Install and verify Android-x86, then verify official-store Ant Legion.

    The first installation is unattended and exposes only BASE_IMAGE (writable)
    plus the SHA-256-verified ISO (read-only). A .installed marker is created
    only after the new disk passes live ADB boot verification.
    """
    from engine import unattended_install

    if type(finalize) is not bool:
        raise ValueError("finalize must be a boolean.")

    def report(stage: str, progress: int, message: str) -> None:
        if callable(progress_callback):
            progress_callback(stage, progress, message)

    report("qemu", 5, "Checking QEMU and qemu-img host tools.")
    host = install_qemu()
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    marker = unattended_install.installed_marker_path(BASE_IMAGE)
    fresh_install = False
    iso_digest = ""

    if BASE_IMAGE.is_file() and unattended_install.pending_iso_digest(BASE_IMAGE) \
            and not marker.exists() \
            and not unattended_install.pending_disk_is_resumable(BASE_IMAGE):
        moved = unattended_install.quarantine_incomplete_disk(BASE_IMAGE)
        report("resume_rejected", 10,
               "The previous installer attempt left an empty/incomplete disk "
               "(not a finished install); it was moved aside, not deleted, "
               "and installation restarts clean. Backup: " + ", ".join(moved))
    if BASE_IMAGE.is_file():
        if marker.exists():
            if not unattended_install.marker_is_valid(BASE_IMAGE, marker):
                raise RuntimeError(
                    "The Android .installed marker is invalid or the base QCOW2 changed. "
                    "Auto-Setup will not overwrite or trust this disk; inspect the marker and image."
                )
            marker_data = __import__("json").loads(marker.read_text(encoding="utf-8"))
            iso_digest = str(marker_data["iso_sha256"])
            image = {
                "path": str(BASE_IMAGE), "sha256": sha256(BASE_IMAGE),
                "verified": True, "existing": True, "already_installed": True,
                "marker": str(marker),
            }
            report("installed_marker", 18, "Valid .installed marker found; skipping ISO extraction and first-time installation.")
        else:
            pending_digest = unattended_install.pending_iso_digest(BASE_IMAGE)
            if pending_digest:
                iso_digest = pending_digest
                fresh_install = True
                image = {
                    "path": str(BASE_IMAGE), "sha256": sha256(BASE_IMAGE),
                    "verified": True, "existing": True,
                    "marker_pending_boot_verification": True,
                }
                report("resume_install", 18, "A prior isolated installation is awaiting live boot verification; resuming without rewriting the disk.")
            else:
                # Present but unmarked (e.g. imported disk): never claim
                # installed. Boot verification below is the only proof, and
                # no .installed marker is written without a verified ISO
                # digest binding it to the unattended install flow.
                image = {
                    "path": str(BASE_IMAGE), "sha256": sha256(BASE_IMAGE),
                    "verified": False, "existing": True, "already_installed": False,
                    "base_state": "present_unverified",
                }
                report("base_present", 18, "An Android base image exists without an .installed marker; boot-verifying it before trusting it.")
    else:
        report("iso_download", 12, "Downloading and SHA-256 verifying the Android-x86 9.0-r2 ISO.")
        iso = download_official_android_x86_iso()
        iso_digest = iso["sha256"]
        install_result = unattended_install.install_android_x86(
            qemu=host["qemu"],
            qemu_img=host["qemu_img"],
            base_dir=BASE_DIR,
            iso=iso["path"],
            progress=report,
        )
        image = {
            "path": str(BASE_IMAGE), "sha256": install_result["sha256"],
            "verified": True, "existing": False,
            "installer_accelerator": install_result.get("accelerator"),
            "marker_pending_boot_verification": True,
        }
        fresh_install = True

    report("verify_base", 91, "Checking the QCOW2 image and preparing an isolated first Android boot.")
    from engine import ant_legion_runtime as runtime
    if fresh_install:
        # Rebuild this sidecar when resuming an interrupted install: the
        # installer may have been stopped after disk creation but before its
        # normal post-QCOW2-check digest write.
        unattended_install.write_disk_sha256_sidecar(BASE_IMAGE)
    runtime.verify_base()

    instances = runtime.list_instances()
    instance = next((item for item in instances if item.get("name") == "MonkeyEmu-01"), None)
    if instance is None:
        instance = runtime.create("MonkeyEmu-01", None, 5901, "auto")
    instance_id = str(instance.get("id") or "")
    if not instance_id:
        raise RuntimeError("Could not create or locate MonkeyEmu-01.")

    current = runtime._find(instance_id)
    if not current.get("running") or not current.get("boot_verified"):
        report("verify_android_boot", 94, "Booting Android and verifying authenticated ADB TCP connectivity.")
        boot = runtime.start(instance_id, boot_timeout=300, launch_game=False)
        if not boot.get("boot_verified"):
            return {
                "stage": "android_boot_not_verified", "host": host, "image": image,
                "instance_id": instance_id, "boot": boot,
                "message": "Android did not pass live ADB boot verification. No .installed marker was written and Ant Legion was not installed or launched.",
            }

    if fresh_install:
        report("finalize_marker", 96, "Android boot verified. Writing the QCOW2 integrity digest and .installed marker.")
        unattended_install.write_disk_sha256_sidecar(BASE_IMAGE)
        unattended_install.write_installed_marker(
            BASE_IMAGE, iso_digest, verified_boot=True
        )
        image["marker_pending_boot_verification"] = False
        image["marker"] = str(marker)

    guest = runtime._find(instance_id)
    serial = f"127.0.0.1:{int(guest['adb_port'])}"
    store = runtime.official_store_status(serial)
    if not store["ant_legion_installed"]:
        readiness = runtime.status()
        return {
            "stage": "android_base_ready", "host": host, "image": image,
            "instance_id": instance_id, "readiness": readiness,
            "runtime_verified": False,
            "requires_official_store": True,
            "manual_sign_in_required": True,
            "official_store": store,
            "message": ("Android-x86 is installed and boot-verified. "
                        + store["next_step"]),
            "next_step": store["next_step"],
        }
    report("install_ant_legion", 98, "Ant Legion is installed from the official store; launching and verifying it in the guest.")
    game = runtime.launch_ant_legion(instance_id, timeout=90)
    readiness = runtime.status()
    return {
        "stage": "ready" if readiness.get("runtime_verified") else "game_not_verified",
        "host": host, "image": image, "instance_id": instance_id,
        "official_store": store,
        "game": game, "readiness": readiness,
        "runtime_verified": bool(readiness.get("runtime_verified")),
    }

def status():
    from engine import unattended_install

    marker = unattended_install.marker_path(BASE_IMAGE)
    return {
        "qemu": locate_qemu(),
        "qemu_img": locate_qemu_img(),
        "base_image": str(BASE_IMAGE) if BASE_IMAGE.is_file() else None,
        "base_image_sha256": sha256(BASE_IMAGE) if BASE_IMAGE.is_file() else None,
        "installed_marker": str(marker) if marker.is_file() else None,
        "installed_marker_valid": unattended_install.marker_is_valid(BASE_IMAGE),
        "install_pending": bool(unattended_install.pending_iso_digest(BASE_IMAGE)),
    }
