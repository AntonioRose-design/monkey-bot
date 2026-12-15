"""Host bootstrap and SHA-256 verified Android guest image provisioning."""
from __future__ import annotations
import hashlib, os, platform, re, shutil, subprocess, urllib.request
from pathlib import Path
from urllib.parse import urlparse

RUNTIME_HOME = Path(os.environ.get("MONKEY_EMULATOR_HOME", Path.home() / ".monkey-emulator")).expanduser()
BASE_DIR = RUNTIME_HOME / "base"
BASE_IMAGE = BASE_DIR / "base-android-antlegion.qcow2"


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
    done = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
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
        subprocess.run([binary, "convert", "-p", "-f", fmt, "-O", "qcow2", str(source), str(tmp)], check=True, timeout=3600)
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


def status():
    return {"qemu": locate_qemu(), "qemu_img": locate_qemu_img(),
            "base_image": str(BASE_IMAGE) if BASE_IMAGE.is_file() else None,
            "base_image_sha256": sha256(BASE_IMAGE) if BASE_IMAGE.is_file() else None}
