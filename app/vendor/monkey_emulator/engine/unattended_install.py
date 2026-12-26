"""Storage-isolated Android-x86 9.0-r2 unattended installer."""
from __future__ import annotations
import hashlib, json, os, platform, re, shutil, socket, struct, subprocess, sys, time
from pathlib import Path
from engine.iso_candidate import verify_iso
from engine.qemu_launch import CPU_MODEL, cpu_args

DISK_NAME = "base-android-antlegion.qcow2"
# Lean base disk: 8 GiB sparse QCOW2 (keep in sync with LEAN_PROFILE).
INSTALL_BYTES = 8 * 1024**3
MARKER = ".installed"
PENDING = ".installing"
# A finished Android-x86 install allocates far more than this; an empty
# freshly-created QCOW2 is ~197120 bytes. Anything smaller with a pending
# marker is a dead installer attempt, never a resumable install.
MIN_RESUMABLE_DISK_BYTES = 256 * 1024**2


class InstallerEarlyExit(RuntimeError):
    """QEMU died before the installer wrote anything; safe to retry on TCG."""

    def __init__(self, message, *, accelerator, stderr_tail=""):
        super().__init__(message)
        self.accelerator = accelerator
        self.stderr_tail = stderr_tail


def _hidden():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def run_hidden(args, **kwargs):
    kwargs.setdefault("creationflags", _hidden().get("creationflags")) if os.name == "nt" else None
    return subprocess.run(args, **kwargs)


def popen_hidden(args, **kwargs):
    kwargs.setdefault("creationflags", _hidden().get("creationflags")) if os.name == "nt" else None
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

def write_disk_sha256_sidecar(disk):
    """Atomically persist the managed base image digest used by runtime verification."""
    disk = Path(disk)
    validate_managed_disk(disk.parent, disk)
    if disk.is_symlink() or not disk.is_file():
        raise ValueError("The managed base image must be a regular, non-symlink file.")
    digest = sha256(disk)
    sidecar = Path(str(disk) + ".sha256")
    temporary = Path(str(sidecar) + ".tmp")
    try:
        temporary.write_text(digest + "\n", encoding="ascii")
        os.replace(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)
    return digest


def marker_path(disk):
    return Path(str(disk) + MARKER)


def installed_marker_path(disk):
    """Compatibility-named helper used by the bootstrapper and UI status."""
    return marker_path(disk)


def marker_is_valid(disk, marker=None):
    disk = Path(disk)
    marker = Path(marker) if marker is not None else marker_path(disk)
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


def qcow2_virtual_size(disk):
    """Virtual size from the QCOW2 header (big-endian u64 at offset 24)."""
    try:
        with Path(disk).open("rb") as stream:
            header = stream.read(32)
    except OSError:
        return 0
    if len(header) < 32 or header[:4] != b"QFI\xfb":
        return 0
    return struct.unpack(">Q", header[24:32])[0]


def pending_disk_is_resumable(disk):
    """True only when a pending disk plausibly contains a finished install."""
    disk = Path(disk)
    try:
        return (disk.is_file() and not disk.is_symlink()
                and disk.stat().st_size >= MIN_RESUMABLE_DISK_BYTES
                and qcow2_virtual_size(disk) >= INSTALL_BYTES
                and bool(pending_iso_digest(disk)))
    except OSError:
        return False


def quarantine_incomplete_disk(disk):
    """Move a dead pending disk aside (never delete); return backup paths."""
    disk = Path(disk)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    moved = []
    for suffix in ("", PENDING, ".sha256"):
        source = Path(str(disk) + suffix)
        if source.exists():
            target = Path(str(disk) + f".incomplete-{stamp}" + suffix)
            os.replace(source, target)
            moved.append(str(target))
    return moved


def write_installed_marker(disk, iso_digest, *, verified_boot=False):
    disk = Path(disk)
    validate_managed_disk(disk.parent, disk)
    if verified_boot is not True:
        raise ValueError("The .installed marker may only be written after live Android/ADB boot verification.")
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


def _iso9660_entries(stream, extent, size):
    """Yield (name, extent, size, is_dir) from one ISO9660 directory extent."""
    stream.seek(extent * 2048)
    data = stream.read(size)
    offset = 0
    while offset < len(data):
        record_len = data[offset]
        if record_len == 0:  # padding to the next 2048-byte sector
            offset = (offset // 2048 + 1) * 2048
            continue
        record = data[offset:offset + record_len]
        if len(record) < 34:
            break
        file_extent = struct.unpack("<I", record[2:6])[0]
        file_size = struct.unpack("<I", record[10:14])[0]
        is_dir = bool(record[25] & 0x02)
        name_len = record[32]
        raw_name = record[33:33 + name_len]
        if raw_name not in (b"\x00", b"\x01"):
            name = raw_name.decode("ascii", errors="replace")
            name = re.sub(r";\d+$", "", name).rstrip(".").upper()
            yield name, file_extent, file_size, is_dir
        offset += record_len


def extract_boot_files(iso, destination):
    """Extract kernel + initrd.img with a pure-Python ISO9660 reader.

    No 7-Zip/xorriso/PATH dependency: the verified Android-x86 ISO is parsed
    directly (primary volume descriptor -> root directory -> file extents).
    """
    iso = Path(iso).resolve(strict=True)
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    wanted = {"KERNEL": "kernel", "INITRD.IMG": "initrd.img"}
    found = {}
    with iso.open("rb") as stream:
        stream.seek(16 * 2048)
        pvd = stream.read(2048)
        if len(pvd) < 190 or pvd[0] != 1 or pvd[1:6] != b"CD001":
            raise RuntimeError("Installer ISO has no ISO9660 primary volume descriptor.")
        root = pvd[156:190]
        root_extent = struct.unpack("<I", root[2:6])[0]
        root_size = struct.unpack("<I", root[10:14])[0]
        queue = [(root_extent, root_size, 0)]
        while queue and len(found) < len(wanted):
            extent, size, depth = queue.pop(0)
            for name, file_extent, file_size, is_dir in _iso9660_entries(stream, extent, size):
                if is_dir and depth < 2:
                    queue.append((file_extent, file_size, depth + 1))
                elif name in wanted and name not in found:
                    found[name] = (file_extent, file_size)
        missing = [wanted[name] for name in wanted if name not in found]
        if missing:
            raise RuntimeError(
                "Verified ISO is missing boot file(s): " + ", ".join(missing))
        for name, output_name in wanted.items():
            extent, size = found[name]
            if size < 1024:
                raise RuntimeError(f"ISO boot file {output_name} is unexpectedly small.")
            stream.seek(extent * 2048)
            remaining = size
            with (destination / output_name).open("wb") as output:
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise RuntimeError(f"ISO boot file {output_name} is truncated.")
                    output.write(chunk)
                    remaining -= len(chunk)
    kernel, initrd = destination / "kernel", destination / "initrd.img"
    if not kernel.is_file() or not initrd.is_file() or min(kernel.stat().st_size, initrd.stat().st_size) < 1024:
        raise RuntimeError("The verified ISO did not contain a usable kernel and initrd.img at its root.")
    return kernel, initrd


def select_accelerator(qemu):
    if os.name == "nt":
        try:
            r = run_hidden([qemu, "-accel", "help"], capture_output=True, text=True, timeout=8, check=False)
            if "whpx" in (r.stdout + r.stderr).lower():
                return "whpx"
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif sys.platform.startswith("linux") and Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "kvm"
    return "tcg"


def probe_accelerator(qemu, accelerator, timeout=4):
    """Actually launch QEMU paused; `-accel help` only proves compile-time
    support (WHPX feature may be off). Returns (ok, stderr_tail)."""
    if accelerator == "tcg":
        return True, ""
    try:
        proc = popen_hidden(
            [qemu, "-nodefaults", "-no-user-config", "-machine", "q35",
             "-accel", accelerator, *cpu_args(),
             "-m", "64", "-S", "-display", "none",
             "-monitor", "none", "-serial", "none"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        return False, str(exc)
    try:
        _out, err = proc.communicate(timeout=timeout)
        return False, (err or "").strip()[-500:] or f"QEMU exited {proc.returncode}"
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return True, ""


def select_accelerator_with_fallback(qemu):
    """Preferred accelerator verified by a real launch, else TCG + reason."""
    preferred = select_accelerator(qemu)
    if preferred == "tcg":
        return "tcg", ""
    ok, detail = probe_accelerator(qemu, preferred)
    if ok:
        return preferred, ""
    return "tcg", (f"{preferred.upper()} is compiled into QEMU but not usable "
                   f"on this PC ({detail}); falling back to TCG software "
                   "emulation, which is slower but works.")


def build_installer_command(qemu, iso, disk, kernel, initrd, serial_log, qmp_port, accelerator):
    iso = Path(iso).resolve(strict=True)
    disk_input = Path(disk)
    validate_managed_disk(disk_input.parent, disk_input)
    disk = disk_input.resolve(strict=True)
    kernel, initrd = Path(kernel).resolve(strict=True), Path(initrd).resolve(strict=True)
    if disk.is_symlink():
        raise ValueError("The managed QCOW2 path cannot be a symlink.")
    verified_iso = Path(verify_iso(iso)).resolve(strict=True)
    if verified_iso != iso:
        raise ValueError("Installer ISO verification did not resolve to the selected media.")
    if not kernel.is_file() or not initrd.is_file():
        raise ValueError("The extracted Android-x86 kernel and initrd are required.")
    if accelerator not in {"whpx", "kvm", "tcg"} or not 1024 <= qmp_port <= 65535:
        raise ValueError("Invalid QEMU accelerator or QMP port.")
    return [
        qemu, "-nodefaults", "-no-user-config", "-no-reboot", "-machine", "q35", "-accel", accelerator,
        # qemu64,pmu=off on every accelerator (see qemu_launch.CPU_MODEL):
        # no -cpu let WHPX expose host PMU counters and the 4.19 guest
        # kernel panicked in intel_pmu_init (live 2026-12-26); host/max
        # would break WHPX/TCG. clearcpuid=107 (ARCH_PERFMON, 3*32+11)
        # is the second belt if a WHPX build still exposes CPUID 0xA:
        # the installer kernel then never initialises intel PMU at all.
        *cpu_args(),
        "-m", "1536", "-smp", "2", "-kernel", str(kernel), "-initrd", str(initrd),
        "-append", "root=/dev/ram0 androidboot.selinux=permissive quiet INSTALL=1 AUTO_INSTALL=0 DEBUG= console=ttyS0,115200n8 clearcpuid=107",
        "-device", "ich9-ahci,id=installer_ahci",
        # cache=writeback, never cache=none: on Windows cache=none maps to
        # FILE_FLAG_NO_BUFFERING, whose alignment rules make QEMU misread a
        # freshly created (~197120-byte, non-4K-aligned) QCOW2 header and die
        # with "Image is not in qcow2 format" (live 2026-12-26, TCG fallback).
        # Every other MonkeyEmu launch path already uses the default cache.
        "-drive", f"file={disk},format=qcow2,if=none,id=managed_disk,cache=writeback",
        "-device", "ide-hd,drive=managed_disk,bus=installer_ahci.0,bootindex=1",
        "-drive", f"file={iso},format=raw,media=cdrom,readonly=on,if=none,id=installer_media",
        "-device", "ide-cd,drive=installer_media,bus=installer_ahci.1",
        "-vga", "std", "-device", "qemu-xhci,id=installer_usb",
        "-device", "usb-kbd,bus=installer_usb.0",
        # Keep the installer console duplex: stdout is captured to serial_log
        # and stdin is wired to the guest's ttyS0. QMP send-key targets the
        # graphical virtual keyboard, not the serial TTY used by Android-x86's
        # ncurses installer, so confirmation must be sent over this console.
        "-nic", "none", "-display", "none", "-serial", "stdio",
        "-monitor", "none", "-qmp", f"tcp:127.0.0.1:{qmp_port},server=on,wait=off",
    ]


def verify_fresh_disk(qemu_img, disk):
    """Prove a just-created QCOW2 is readable before QEMU ever opens it.

    Header magic/virtual-size (pure Python) plus `qemu-img check` from the
    same toolchain that created it. Returns (ok, detail)."""
    if qcow2_virtual_size(disk) < INSTALL_BYTES:
        return False, "fresh QCOW2 header missing or virtual size below 8 GiB"
    try:
        checked = run_hidden([qemu_img, "check", str(disk)],
                             capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"qemu-img check could not run: {exc}"
    if checked.returncode:
        return False, (checked.stderr or checked.stdout or "qemu-img check failed").strip()[-500:]
    return True, ""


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
            events = []
            def execute(name, arguments=None):
                payload = {"execute": name}
                if arguments:
                    payload["arguments"] = arguments
                sock.sendall((json.dumps(payload) + "\n").encode())
                while True:
                    reply = json.loads(reader.readline())
                    if "event" in reply:
                        events.append(reply)
                        continue
                    if "return" in reply:
                        return reply["return"]
                    if "error" in reply:
                        raise RuntimeError(str(reply["error"]))
            execute("qmp_capabilities")
            return sock, reader, execute, events
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(.25)
    raise RuntimeError("QEMU QMP was not ready: " + str(last))


# --- Installer confirmation (confirm_install) ---------------------------
# Live 2026-12-26 (TCG): one blind ESC[D+CR never confirmed the dialog and
# setup hung at 55% until the 1800s timeout. Confirmation is therefore a
# bounded, verified state machine, never a single blind send:
#   prompt seen -> settle (dialog finishes drawing) -> send attempt ->
#   verify serial/disk progress -> only then confirmed. No progress
#   inside the verify window resends the next alternate sequence, capped;
#   exhausting the cap is the named [confirm_install_unverified] failure,
#   not a hang. Resends only happen while the dialog is still the latest
#   serial content, so a keystroke is never fired into a later screen.
CONFIRM_PROMPT_RE = re.compile(
    r"(are you sure|confirm.{0,80}install|erase.{0,80}(disk|hard)|"
    r"all data.{0,80}(erase|lost)|yes\s*/\s*no|\[y/n\])")
# Every retry is a Left+Enter variant only. Tab cycles focus and plain
# Enter activates whatever is focused, so either can select < No > if a
# first Left already landed; Left is idempotent (focus clamps on the
# leftmost < Yes >), so re-sending it can never move selection to No.
CONFIRM_SEQUENCES = (
    (b"\x1b[D", b"\r"),              # Left to < Yes >, Enter (primary)
    (b"\x1b[D", b"\x1b[D", b"\r"),   # double Left (clamped), Enter
    (b"\x1bOD", b"\r"),              # application-cursor Left, Enter
    (b"\x1b[D", b"\n"),              # Left, LF instead of CR
)
CONFIRM_SETTLE_SECONDS = 2.0
CONFIRM_VERIFY_SECONDS = 30.0
CONFIRM_DISK_GROWTH_BYTES = 1024 * 1024
# Progress evidence must be work that only starts after Yes. Bare words
# like install/creating/complete also appear in the dialog itself and in
# late/full repaints of it, so they false-verified a still-open dialog;
# only specific post-confirmation work tokens count.
_CONFIRM_PROGRESS_RE = re.compile(
    r"(formatting|mkfs|copying|extracting|partitioning|unpacking|"
    r"decompressing|installing grub|\d+(?:\.\d+)?\s*%)")
# Lines that are part of the confirmation dialog (or its repaint) are
# stripped before the progress check, so a repaint can never verify.
_CONFIRM_DIALOG_LINE_RE = re.compile(
    r"(are you sure|installer will erase|erase the whole|"
    r"confirm.{0,80}install|all data.{0,80}(erase|lost)|"
    r"<\s*(yes|no)\s*>|yes\s*/\s*no|\[y/n\])")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1bO[A-Za-z]")


def _send_confirm_sequence(serial_stdin, attempt, *, sleep=time.sleep):
    """Send one confirmation sequence as separate flushed writes.

    QMP send-key feeds QEMU's graphical keyboard path; the Android-x86
    installer prompt is on ttyS0, so keys go to the duplex serial console.
    Each key is its own write+flush with a pause between, so the ncurses
    dialog parses Left and Enter as distinct keystrokes instead of
    one coalesced byte stream it may drop."""
    if serial_stdin is None or getattr(serial_stdin, "closed", False):
        raise RuntimeError("The Android-x86 serial console is not writable; refusing to confirm installation.")
    sequence = CONFIRM_SEQUENCES[min(attempt, len(CONFIRM_SEQUENCES) - 1)]
    for index, key in enumerate(sequence):
        if index:
            sleep(0.35)
        serial_stdin.write(key)
        serial_stdin.flush()
    return sequence


def _confirm_yes_in_installer_dialog(serial_stdin):
    """Primary confirmation sequence (kept for existing callers/tests)."""
    return _send_confirm_sequence(serial_stdin, 0)


def _installer_dialog_progressed(baseline_text, current_text,
                                 baseline_disk_bytes, current_disk_bytes):
    """True only on evidence the dialog was accepted and work started.

    A dialog redraw/repaint (< Yes > < No >, installer/erase wording)
    after an arrow key is not progress; specific post-confirmation work
    tokens (formatting/mkfs/copying/extracting/partitioning/%) in NEW
    serial output, or real disk growth, is. A non-prefix current log
    (truncated/rotated) proves nothing from text -- the old whole-log
    fallback matched words written before the dialog. Disk growth only
    counts from a real baseline: 0 means the stat failed, and
    current - 0 would false-verify any existing disk."""
    if (baseline_disk_bytes > 0
            and current_disk_bytes - baseline_disk_bytes
            >= CONFIRM_DISK_GROWTH_BYTES):
        return True
    if not current_text.startswith(baseline_text):
        return False
    new = _ANSI_RE.sub(" ", current_text[len(baseline_text):].lower())
    kept = [line for line in new.splitlines()
            if not _CONFIRM_DIALOG_LINE_RE.search(line)]
    return bool(_CONFIRM_PROGRESS_RE.search("\n".join(kept)))


def _installer_dialog_is_latest(output):
    """True while the confirmation dialog is still the latest content.

    Resend gate: keystrokes are only (re)sent while nothing substantive
    has been written after the dialog. If the installer already moved
    to a later screen, a Left+Enter fired into it could answer some
    other prompt; instead the state machine waits for progress/disk
    evidence and then fails named, never blind."""
    text = _ANSI_RE.sub(" ", output.lower())
    matches = list(CONFIRM_PROMPT_RE.finditer(text))
    if not matches:
        return False
    tail = text[matches[-1].end():]
    # Remainder of the prompt sentence itself ("...to do so?").
    tail = re.sub(r"to do so\??|do you want to (continue|proceed)\??",
                  " ", tail)
    kept = [line for line in tail.splitlines()
            if not _CONFIRM_DIALOG_LINE_RE.search(line)]
    # Buttons/box-drawing/whitespace after the prompt are the dialog
    # itself; any real words or progress tokens mean it moved on.
    residue = re.sub(r"[^a-z0-9%]+", " ", "\n".join(kept)).strip()
    return not residue


class _InstallerConfirmState:
    """Bounded confirm_install state machine (see block comment above)."""

    def __init__(self, *, settle_seconds=CONFIRM_SETTLE_SECONDS,
                 verify_seconds=CONFIRM_VERIFY_SECONDS,
                 sequences=CONFIRM_SEQUENCES):
        self.settle_seconds = settle_seconds
        self.verify_seconds = verify_seconds
        self.sequences = sequences
        self.prompt_seen_at = None
        self.attempts = 0
        self.last_sent_at = None
        self.verified = False
        self._baseline_text = ""
        self._baseline_disk = 0

    def observe(self, now, output, disk_bytes, send):
        """Advance one poll. ``send(attempt)`` performs the keystrokes.

        Returns waiting_prompt / settling / sent / verifying / verified /
        blocked_not_latest / failed. Never sends before the prompt,
        never marks verified without serial/disk progress, never
        exceeds the sequence cap, and never (re)sends unless the dialog
        is still the latest serial content."""
        if self.verified:
            return "verified"
        if self.prompt_seen_at is None:
            if not CONFIRM_PROMPT_RE.search(output.lower()):
                return "waiting_prompt"
            self.prompt_seen_at = now
            self._baseline_text, self._baseline_disk = output, disk_bytes
            return "settling"
        if self.attempts == 0 and now - self.prompt_seen_at < self.settle_seconds:
            # Track the baseline while the dialog finishes drawing.
            self._baseline_text, self._baseline_disk = output, disk_bytes
            return "settling"
        if self._baseline_disk == 0 and disk_bytes > 0:
            # 0 meant stat failed; establish a real baseline instead of
            # letting current - 0 count as growth.
            self._baseline_disk = disk_bytes
        if _installer_dialog_progressed(
                self._baseline_text, output,
                self._baseline_disk, disk_bytes):
            self.verified = True
            return "verified"
        if self.attempts > 0 and now - self.last_sent_at < self.verify_seconds:
            return "verifying"
        if self.attempts >= len(self.sequences):
            return "failed"
        if not _installer_dialog_is_latest(output):
            # Installer moved past the dialog (or a later screen painted)
            # without progress evidence: firing Left+Enter into that
            # screen could answer another prompt. Wait one extra verify
            # window for progress/disk evidence, then fail named.
            anchor = (self.last_sent_at if self.attempts
                      else self.prompt_seen_at + self.settle_seconds)
            if now - anchor >= 2 * self.verify_seconds:
                return "failed"
            return "blocked_not_latest"
        self._baseline_text, self._baseline_disk = output, disk_bytes
        send(self.attempts)
        self.attempts += 1
        self.last_sent_at = now
        return "sent"


def qemu_version(qemu):
    """First --version line for failure reports (plan-B diagnosis)."""
    try:
        result = run_hidden([qemu, "--version"], capture_output=True,
                            text=True, timeout=8, check=False)
        line = (result.stdout or result.stderr or "").strip().splitlines()
        return line[0].strip()[:200] if line else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def _close_qemu(process, qmp):
    sock, reader, execute = qmp[:3] if qmp else (None, None, None)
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


def _install_android_x86_once(*, qemu, qemu_img, base_dir, iso, progress=None, timeout=1800, accelerator_override=None):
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
        if pending_disk_is_resumable(disk):
            raise RuntimeError("A completed Android install is awaiting live boot verification; run Auto-Setup to boot-verify it instead of reinstalling.")
        if pending_iso_digest(disk):
            moved = quarantine_incomplete_disk(disk)
            report("resume_rejected", 10,
                   "The previous installer attempt left an empty/incomplete disk; "
                   "it was moved aside (not deleted) and installation restarts clean. "
                   + ("Backup: " + ", ".join(moved) if moved else ""))
        else:
            raise RuntimeError("The managed base QCOW2 exists without a valid .installed marker. It will not be overwritten; inspect or remove the incomplete image before retrying.")

    report("extract_kernel", 12, "Extracting boot kernel and initrd.img from the verified Android-x86 ISO.")
    kernel, initrd = extract_boot_files(iso, base_dir / "android-x86-9.0-r2-boot")
    report("format_disk", 28, "Formatting a new 8 GiB managed QCOW2 virtual disk.")
    for attempt in (1, 2):
        created = run_hidden([qemu_img, "create", "-f", "qcow2", str(disk), f"{INSTALL_BYTES // 1024**3}G"],
                             capture_output=True, text=True, timeout=120, check=False)
        if created.returncode:
            disk.unlink(missing_ok=True)
            raise RuntimeError((created.stderr or created.stdout or "Could not create the managed QCOW2.")[-900:])
        ok, detail = verify_fresh_disk(qemu_img, disk)
        if ok:
            break
        # A header QEMU/qem-img cannot read back (partial flush, AV/lock race
        # on Windows) must never reach the installer launch: recreate once.
        disk.unlink(missing_ok=True)
        if attempt == 2:
            raise RuntimeError("[qcow2_create_unverified] Freshly created managed "
                               f"QCOW2 failed verification twice: {detail}")
    Path(str(disk) + PENDING).write_text(json.dumps({
        "schema": 1, "disk": DISK_NAME, "iso_sha256": iso_digest,
        "created_at": int(time.time()),
    }, indent=2) + "\n", encoding="utf-8")

    port, log = _qmp_port(), base_dir / "android-x86-installer.serial.log"
    log.unlink(missing_ok=True)
    stderr_log = base_dir / "android-x86-installer.stderr.log"
    stderr_log.unlink(missing_ok=True)
    if accelerator_override:
        accelerator, fallback_reason = accelerator_override, ""
    else:
        accelerator, fallback_reason = select_accelerator_with_fallback(qemu)
        if fallback_reason:
            report("accelerator_fallback", 40, fallback_reason)
    command = build_installer_command(qemu, iso, disk, kernel, initrd, log, port, accelerator)
    version = qemu_version(qemu)
    report("write_system", 48, "Installing Android-x86 with AUTO_INSTALL=0 targeting QEMU disk index 0; only the isolated managed QCOW2 is writable. "
           f"(accelerator={accelerator}, cpu={CPU_MODEL}, {version})")
    proc, qmp, completed = None, None, False
    confirm = _InstallerConfirmState()
    serial_output = log.open("wb", buffering=0)
    stderr_output = stderr_log.open("wb", buffering=0)
    try:
        proc = popen_hidden(command, stdin=subprocess.PIPE, stdout=serial_output,
                            stderr=stderr_output, close_fds=os.name != "nt")
        try:
            qmp = _qmp_connect(port, proc)
        except RuntimeError as exc:
            if proc.poll() is not None:
                stderr_tail = ""
                try:
                    stderr_tail = stderr_log.read_text(
                        encoding="utf-8", errors="replace").strip()[-1500:]
                except OSError:
                    pass
                raise InstallerEarlyExit(
                    f"QEMU exited immediately (accelerator={accelerator}, "
                    f"exit={proc.returncode}) before the installer monitor "
                    f"was ready. QEMU stderr: {stderr_tail or '(empty)'}",
                    accelerator=accelerator, stderr_tail=stderr_tail) from exc
            raise
        sock, reader, execute, events = qmp
        deadline = time.monotonic() + max(60, int(timeout))
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                output = log.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                output = ""
            if "kernel panic" in output:
                # WHPX PMU panic (live 2026-12-26) must fail named and
                # fast, not sit at write_system until timeout. On a
                # hardware accelerator it is an early exit, so the caller
                # retries once on TCG; the detail carries cpu/version so
                # a repeat panic is diagnosable without another hang.
                panic_detail = (
                    f"[guest_kernel_panic] Android-x86 guest kernel panicked "
                    f"(accelerator={accelerator}, cpu={CPU_MODEL}, {version}). "
                    "No .installed marker was written. Serial log: "
                    + str(log) + ". Last output: " + output[-2000:])
                if accelerator != "tcg":
                    raise InstallerEarlyExit(
                        panic_detail, accelerator=accelerator,
                        stderr_tail=output[-1500:])
                raise RuntimeError(panic_detail)
            if not confirm.verified:
                try:
                    disk_bytes = disk.stat().st_size
                except OSError:
                    disk_bytes = 0
                status = confirm.observe(
                    time.monotonic(), output, disk_bytes,
                    lambda attempt: _send_confirm_sequence(proc.stdin, attempt))
                if status == "sent":
                    report("confirm_install", 55,
                           "Responding to an explicit installer confirmation "
                           f"over ttyS0 (attempt {confirm.attempts}/"
                           f"{len(confirm.sequences)}); only the isolated "
                           "managed QCOW2 is attached. Waiting to verify "
                           "the installer actually starts.")
                elif status == "verified":
                    report("confirm_install", 58,
                           "Installer confirmation verified: serial/disk "
                           "progress shows Android-x86 is installing.")
                elif status == "failed":
                    raise RuntimeError(
                        "[confirm_install_unverified] The installer "
                        "confirmation dialog never accepted Yes after "
                        f"{confirm.attempts} bounded attempts "
                        "(bounded Left+Enter variants only; resends "
                        "gated on the dialog still being latest) with "
                        "no serial or disk progress. Setup stopped instead "
                        "of hanging; no .installed marker was written. "
                        f"(accelerator={accelerator}, cpu={CPU_MODEL}, "
                        f"{version}) Serial log: {log}")
            if re.search(r"(installation (is )?complete|installation completed successfully|all done.*reboot|finished installing)", output):
                completed = True
                break
            try:
                execute("query-status")
            except (OSError, RuntimeError, ValueError, json.JSONDecodeError):
                pass
            guest_shutdown = any(
                event.get("event") == "SHUTDOWN"
                and (event.get("data") or {}).get("reason") in {
                    "guest-shutdown", "guest-reset", "host-qmp-quit"
                }
                for event in events
            )
            if guest_shutdown:
                completed = True
                break
            time.sleep(2)
        if not completed:
            try:
                tail = log.read_text(encoding="utf-8", errors="replace")[-4000:]
            except OSError:
                tail = "(no serial output)"
            try:
                stderr_tail = stderr_log.read_text(encoding="utf-8", errors="replace").strip()[-1500:]
            except OSError:
                stderr_tail = ""
            serial_bytes = log.stat().st_size if log.exists() else 0
            detail = (f"Installer completion was not verified (accelerator={accelerator}, "
                      f"QEMU exit={proc.poll()}, serial_bytes={serial_bytes}). "
                      "No .installed marker was written. "
                      + (f"QEMU stderr: {stderr_tail} " if stderr_tail else "")
                      + "Serial log: " + str(log) + ". Last output: " + tail)
            if confirm.attempts == 0 and proc.poll() is not None and serial_bytes == 0:
                raise InstallerEarlyExit(detail, accelerator=accelerator,
                                         stderr_tail=stderr_tail)
            raise RuntimeError(detail)
        report("finalize_disk", 88, "Finalizing Android-x86 filesystem and closing the isolated installer VM.")
    finally:
        _close_qemu(proc, qmp)
        if proc is not None and getattr(proc, "stdin", None) is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        serial_output.close()
        stderr_output.close()

    checked = run_hidden([qemu_img, "check", str(disk)], capture_output=True,
                         text=True, timeout=900, check=False)
    if checked.returncode:
        raise RuntimeError((checked.stderr or checked.stdout or "The installed QCOW2 failed qemu-img check.")[-900:])
    if disk.stat().st_size < 1024 * 1024:
        raise RuntimeError("Installed QCOW2 is unexpectedly small; refusing to mark it installed.")
    digest = write_disk_sha256_sidecar(disk)
    return {"installed": True, "already_installed": False, "path": str(disk),
            "sha256": digest, "iso_sha256": iso_digest, "accelerator": accelerator,
            "serial_log": str(log), "stderr_log": str(stderr_log),
            "accelerator_fallback_reason": fallback_reason, "qemu_command": command,
            "cpu_model": CPU_MODEL, "qemu_version": version,
            "confirm_attempts": confirm.attempts,
            "marker_pending_boot_verification": True}


def install_android_x86(*, qemu, qemu_img, base_dir, iso, progress=None, timeout=1800):
    """Install with bounded retries for pre-write QEMU deaths only.

    - WHPX/KVM early death -> one TCG retry (existing behaviour).
    - "Image is not in qcow2 format" early death (any accelerator, incl.
      TCG after WHPX fallback, live 2026-12-26) -> quarantine the still-
      empty pending disk (never delete) and retry once on a fresh disk.
      A disk with real install bytes is never quarantined by this path.
    """
    override, disk_retried, accel_retried = None, False, False
    while True:
        try:
            result = _install_android_x86_once(
                qemu=qemu, qemu_img=qemu_img, base_dir=base_dir, iso=iso,
                progress=progress, timeout=timeout, accelerator_override=override)
            if accel_retried or disk_retried:
                result["accelerator_fallback"] = True
            return result
        except InstallerEarlyExit as exc:
            qcow2_format = "not in qcow2 format" in (
                (exc.stderr_tail or "") + str(exc)).lower()
            if qcow2_format and not disk_retried:
                disk = Path(base_dir) / DISK_NAME
                if disk.is_file() and not pending_disk_is_resumable(disk):
                    quarantine_incomplete_disk(disk)
                disk_retried = True
                if exc.accelerator != "tcg":
                    override, accel_retried = "tcg", True
                if callable(progress):
                    progress("qcow2_recreate", 40,
                             "QEMU could not read the freshly created disk "
                             "image; it was moved aside (not deleted) and "
                             "setup retries once on a fresh verified disk.")
                continue
            if exc.accelerator != "tcg" and not accel_retried:
                accel_retried, override = True, "tcg"
                if callable(progress):
                    progress("accelerator_fallback", 40,
                             f"QEMU died immediately on {exc.accelerator.upper()} "
                             f"({exc.stderr_tail or 'no stderr'}); retrying the "
                             "installer once on TCG software emulation.")
                continue
            raise
