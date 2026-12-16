"""Storage-isolated Android-x86 9.0-r2 unattended installer."""
from __future__ import annotations
import hashlib, json, os, platform, re, shutil, socket, subprocess, time
from pathlib import Path
from engine.iso_candidate import verify_iso

DISK_NAME = "base-android-antlegion.qcow2"
INSTALL_BYTES = 16 * 1024**3
MARKER = ".installed"
PENDING = ".installing"


def _hidden():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if platform.system() == "Windows" else {}


def run_hidden(args, **kwargs):
    kwargs.setdefault("creationflags", _hidden().get("creationflags")) if platform.system() == "Windows" else None
    return subprocess.run(args, **kwargs)


def popen_hidden(args, **kwargs):
    kwargs.setdefault("creationflags", _hidden().get("creationflags")) if platform.system() == "Windows" else None
    return subprocess.Popen(args, **kwargs)


def validate_managed_disk(base_dir, disk):
    raw = str(disk)
    if re.search(r"(?i)(?:\\\\\.\\physicaldrive|(?:^|[\\/])dev[\\/](?:sd[a-z]+\d*|nvme\d+n\d+(?:p\d+)?|mmcblk\d+(?:p\d+)?|vd[a-z]+\d*|xvd[a-z]+\d*|mapper[\\/][^\\/]+|loop\d+))", raw):
        raise ValueError("Host block devices are forbidden; only the managed QCOW2 path may be attached.")
    root = Path(base_dir).expanduser().resolve()
    candidate = Path(disk).expanduser()
    if candidate.is_symlink():
        raise ValueError("The managed QCOW2 path cannot be a symlink.")
    target = candidate.resolve()
    if target != (root / DISK_NAME).resolve() or target.parent != root or target.name != DISK_NAME:
        raise ValueError("Installer disk rejected: expected exactly BASE_DIR/" + DISK_NAME + ".")
    return target


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def marker_path(disk):
    return Path(str(disk) + MARKER)


def marker_is_valid(disk):
    disk = Path(disk)
    marker = marker_path(disk)
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return (
            not disk.is_symlink() and not marker.is_symlink()
            and disk.is_file() and disk.stat().st_size >= 1024 * 1024
            and data.get("schema") == 1 and data.get("disk") == DISK_NAME
            and data.get("verified_boot") is True
            and re.fullmatch(r"[a-fA-F0-9]{64}", str(data.get("disk_sha256") or "")) is not None
            and re.fullmatch(r"[a-fA-F0-9]{64}", str(data.get("iso_sha256") or "")) is not None
            and data["disk_sha256"].lower() == sha256(disk)
            and int(data.get("virtual_size_bytes", 0)) >= INSTALL_BYTES
        )
    except (OSError, ValueError, TypeError, KeyError):
        return False


def pending_iso_digest(disk):
    try:
        data = json.loads(Path(str(disk) + PENDING).read_text(encoding="utf-8"))
        digest = str(data.get("iso_sha256") or "")
        if data.get("schema") == 1 and data.get("disk") == DISK_NAME and re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            return digest
    except (OSError, ValueError, TypeError):
        pass
    return ""


def write_installed_marker(disk, iso_digest):
    disk = Path(disk)
    validate_managed_disk(disk.parent, disk)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", str(iso_digest or "")):
        raise ValueError("A verified Android-x86 ISO SHA-256 is required.")
    record = {
        "schema": 1, "disk": DISK_NAME, "disk_sha256": sha256(disk),
        "iso_sha256": iso_digest.lower(), "virtual_size_bytes": INSTALL_BYTES,
        "verified_boot": True, "installed_at": int(time.time()),
    }
    path = marker_path(disk)
    temp = Path(str(path) + ".tmp")
    temp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)
    Path(str(disk) + PENDING).unlink(missing_ok=True)
    return record


def extract_boot_files(iso, destination):
    iso = Path(iso).resolve(strict=True)
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    extractor = next((shutil.which(x) for x in ("7zz", "7z", "7za") if shutil.which(x)), None)
    if extractor:
        run_hidden([extractor, "e", "-y", f"-o{destination}", str(iso), "kernel", "initrd.img"],
                   capture_output=True, text=True, timeout=180, check=True)
    else:
        xorriso = shutil.which("xorriso")
        if not xorriso:
            raise FileNotFoundError("Install 7-Zip (Windows), p7zip or xorriso (Linux) to extract the verified ISO.")
        run_hidden([xorriso, "-osirrox", "on", "-indev", str(iso),
                    "-extract", "/kernel", str(destination / "kernel"),
                    "-extract", "/initrd.img", str(destination / "initrd.img")],
                   capture_output=True, text=True, timeout=180, check=True)
    kernel, initrd = destination / "kernel", destination / "initrd.img"
    if not kernel.is_file() or not initrd.is_file() or min(kernel.stat().st_size, initrd.stat().st_size) < 1024:
        raise RuntimeError("The verified ISO did not contain a usable kernel and initrd.img at its root.")
    return kernel, initrd


def select_accelerator(qemu):
    if platform.system() == "Windows":
        try:
            r = run_hidden([qemu, "-accel", "help"], capture_output=True, text=True, timeout=8, check=False)
            if "whpx" in (r.stdout + r.stderr).lower():
                return "whpx"
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif platform.system() == "Linux" and Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "kvm"
    return "tcg"


def build_installer_command(qemu, iso, disk, kernel, initrd, serial_log, qmp_port, accelerator):
    iso, disk = Path(iso).resolve(strict=True), Path(disk).resolve(strict=True)
    kernel, initrd = Path(kernel).resolve(strict=True), Path(initrd).resolve(strict=True)
    validate_managed_disk(disk.parent, disk)
    if disk.is_symlink():
        raise ValueError("The managed QCOW2 path cannot be a symlink.")
    if verify_iso(iso) != iso:
        raise ValueError("Installer ISO verification did not resolve to the selected media.")
    if not kernel.is_file() or not initrd.is_file():
        raise ValueError("The extracted Android-x86 kernel and initrd are required.")
    if accelerator not in {"whpx", "kvm", "tcg"} or not 1024 <= qmp_port <= 65535:
        raise ValueError("Invalid QEMU accelerator or QMP port.")
    return [
        qemu, "-nodefaults", "-no-user-config", "-machine", "q35", "-accel", accelerator,
        "-m", "2048", "-smp", "2", "-kernel", str(kernel), "-initrd", str(initrd),
        "-append", "root=/dev/ram0 androidboot.selinux=permissive quiet INSTALL=1 AUTO_INSTALL=0 DEBUG= console=ttyS0,115200n8",
        "-device", "ich9-ahci,id=installer_ahci",
        "-drive", f"file={disk},format=qcow2,if=none,id=managed_disk,cache=none",
        "-device", "ide-hd,drive=managed_disk,bus=installer_ahci.0,bootindex=1",
        "-drive", f"file={iso},format=raw,media=cdrom,readonly=on,if=none,id=installer_media",
        "-device", "ide-cd,drive=installer_media,bus=installer_ahci.1",
        "-vga", "std", "-device", "qemu-xhci,id=installer_usb",
        "-device", "usb-kbd,bus=installer_usb.0",
        "-nic", "none", "-display", "none", "-serial", "file:" + str(Path(serial_log).resolve()),
        "-monitor", "none", "-qmp", f"tcp:127.0.0.1:{qmp_port},server=on,wait=off",
    ]


def _qmp_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _qmp_connect(port, process, timeout=60):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("QEMU exited before the installer monitor became ready.")
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=2)
            reader = sock.makefile("r", encoding="utf-8")
            greeting = json.loads(reader.readline())
            if "QMP" not in greeting:
                raise RuntimeError("Invalid QEMU monitor greeting.")
            def execute(name, arguments=None):
                payload = {"execute": name}
                if arguments:
                    payload["arguments"] = arguments
                sock.sendall((json.dumps(payload) + "\n").encode())
                while True:
                    reply = json.loads(reader.readline())
                    if "return" in reply:
                        return reply["return"]
                    if "error" in reply:
                        raise RuntimeError(str(reply["error"]))
            execute("qmp_capabilities")
            return sock, reader, execute
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(.25)
    raise RuntimeError("QEMU QMP was not ready: " + str(last))


def _close_qemu(process, qmp):
    sock, reader, execute = qmp if qmp else (None, None, None)
    try:
        if process is None or process.poll() is not None:
            return
        if execute:
            try:
                execute("system_powerdown")
            except Exception:
                pass
        try:
            process.wait(timeout=20)
            return
        except (subprocess.TimeoutExpired, AttributeError):
            pass
        if execute:
            try:
                execute("quit")
            except Exception:
                pass
        try:
            process.wait(timeout=15)
        except (subprocess.TimeoutExpired, AttributeError):
            try:
                process.terminate()
                process.wait(timeout=10)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=5)
                except Exception:
                    pass
    finally:
        if reader:
            try:
                reader.close()
            except OSError:
                pass
        if sock:
            try:
                sock.close()
            except OSError:
                pass


def install_android_x86(*, qemu, qemu_img, base_dir, iso, progress=None, timeout=1800):
    """Create and install only the managed disk; marker is deferred until ADB boot passes."""
    from engine.iso_candidate import verify_iso
    base_dir = Path(base_dir).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    disk = validate_managed_disk(base_dir, base_dir / DISK_NAME)
    iso = verify_iso(Path(iso).resolve(strict=True))
    iso_digest = sha256(iso)

    def report(stage, pct, msg):
        if callable(progress):
            progress(stage, pct, msg)

    if marker_is_valid(disk):
        return {"installed": True, "already_installed": True, "path": str(disk),
                "sha256": sha256(disk), "iso_sha256": iso_digest}
    if disk.exists():
        raise RuntimeError("The managed base QCOW2 exists without a valid .installed marker. It will not be overwritten; inspect or remove the incomplete image before retrying.")

    report("extract_kernel", 12, "Extracting boot kernel and initrd.img from the verified Android-x86 ISO.")
    kernel, initrd = extract_boot_files(iso, base_dir / "android-x86-9.0-r2-boot")
    report("format_disk", 28, "Formatting a new 16 GiB managed QCOW2 virtual disk.")
    created = run_hidden([qemu_img, "create", "-f", "qcow2", str(disk), "16G"],
                         capture_output=True, text=True, timeout=120, check=False)
    if created.returncode:
        disk.unlink(missing_ok=True)
        raise RuntimeError((created.stderr or created.stdout or "Could not create the managed QCOW2.")[-900:])
    Path(str(disk) + PENDING).write_text(json.dumps({
        "schema": 1, "disk": DISK_NAME, "iso_sha256": iso_digest,
        "created_at": int(time.time()),
    }, indent=2) + "\n", encoding="utf-8")

    port, log = _qmp_port(), base_dir / "android-x86-installer.serial.log"
    log.unlink(missing_ok=True)
    accelerator = select_accelerator(qemu)
    command = build_installer_command(qemu, iso, disk, kernel, initrd, log, port, accelerator)
    report("write_system", 48, "Writing Android-x86 system to the isolated QCOW2; confirming the single-disk installer.")
    proc, qmp, completed, confirmed = None, None, False, False
    try:
        proc = popen_hidden(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=platform.system() != "Windows")
        qmp = _qmp_connect(port, proc)
        sock, reader, execute = qmp
        deadline = time.monotonic() + max(60, int(timeout))
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                output = log.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                output = ""
            if not confirmed and re.search(r"(are you sure|confirm.*install|erase.*(disk|hard)|all data.*(erase|lost)|yes\s*/\s*no|\[y/n\])", output):
                execute("send-key", {"keys": [{"type": "qcode", "data": "y"}], "hold-time": 150})
                execute("send-key", {"keys": [{"type": "qcode", "data": "ret"}], "hold-time": 150})
                confirmed = True
            if re.search(r"(installation (is )?complete|installation completed successfully|all done.*reboot|finished installing)", output):
                completed = True
                break
            time.sleep(2)
        if not completed:
            try:
                tail = log.read_text(encoding="utf-8", errors="replace")[-900:]
            except OSError:
                tail = "(no serial output)"
            raise RuntimeError("Installer completion was not verified. No .installed marker was written. Serial log: " + str(log) + ". Last output: " + tail)
        report("finalize_disk", 88, "Finalizing Android-x86 filesystem and closing the isolated installer VM.")
    finally:
        _close_qemu(proc, qmp)

    checked = run_hidden([qemu_img, "check", str(disk)], capture_output=True,
                         text=True, timeout=900, check=False)
    if checked.returncode:
        raise RuntimeError((checked.stderr or checked.stdout or "The installed QCOW2 failed qemu-img check.")[-900:])
    if disk.stat().st_size < 1024 * 1024:
        raise RuntimeError("Installed QCOW2 is unexpectedly small; refusing to mark it installed.")
    digest = sha256(disk)
    (base_dir / (DISK_NAME + ".sha256")).write_text(digest + "\n", encoding="ascii")
    return {"installed": True, "already_installed": False, "path": str(disk),
            "sha256": digest, "iso_sha256": iso_digest, "accelerator": accelerator,
            "serial_log": str(log), "qemu_command": command,
            "marker_pending_boot_verification": True}
