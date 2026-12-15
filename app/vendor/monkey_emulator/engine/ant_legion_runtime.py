"""Verified single-purpose Ant Legion QEMU guest lifecycle.

Only user-supplied, SHA-256-verified Android x86_64 images and licensed APKs
are used. Runtime readiness is earned by live ADB, Android package-manager,
and foreground-package checks; host prerequisites alone never mark it ready.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from engine.guest_image import GuestImage

PACKAGE = "com.global.antgame"
WIDTH, HEIGHT, DPI = 540, 960, 160
MEMORY_MB, VCPUS = 1024, 1


def runtime_root() -> Path:
    return Path(os.environ.get("MONKEY_EMULATOR_HOME", Path.home() / ".monkey-emulator")).expanduser()


def base_image() -> Path:
    return Path(os.environ.get("MONKEY_EMULATOR_BASE_IMAGE", runtime_root() / "base" / "base-android-antlegion.qcow2")).expanduser()


def base_sha256() -> str:
    configured = os.environ.get("MONKEY_EMULATOR_BASE_SHA256", "").strip()
    if configured:
        return configured
    checksum = runtime_root() / "base" / "base-android-antlegion.qcow2.sha256"
    return checksum.read_text(encoding="ascii").strip() if checksum.is_file() else ""


def qemu_binary() -> str:
    configured = os.environ.get("MONKEY_EMULATOR_QEMU")
    if configured:
        return configured
    candidates = [Path("/usr/bin/qemu-system-x86_64")]
    if platform.system() == "Windows":
        candidates = [Path("C:/Program Files/qemu/qemu-system-x86_64.exe"), Path("C:/Program Files/QEMU/qemu-system-x86_64.exe")]
    return next((str(path) for path in candidates if path.is_file()), None) or shutil.which("qemu-system-x86_64") or "qemu-system-x86_64"


def qemu_img_binary() -> str:
    configured = os.environ.get("MONKEY_EMULATOR_QEMU_IMG")
    if configured:
        return configured
    candidates = [Path("C:/Program Files/qemu/qemu-img.exe"), Path("C:/Program Files/QEMU/qemu-img.exe")] if platform.system() == "Windows" else []
    return next((str(path) for path in candidates if path.is_file()), None) or shutil.which("qemu-img") or "qemu-img"


def adb_binary() -> str:
    return os.environ.get("MONKEY_EMULATOR_ADB") or shutil.which("adb") or "adb"


def host_accelerator() -> tuple[str, bool]:
    system = platform.system().lower()
    if system == "windows":
        try:
            probe = subprocess.run([qemu_binary(), "-accel", "help"], capture_output=True, text=True, timeout=8, check=False)
            if "whpx" in (probe.stdout + probe.stderr).lower():
                return "whpx", True
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif system == "linux" and Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "kvm", True
    return "tcg", False


def verify_base() -> Path:
    path, digest = base_image(), base_sha256()
    if not path.exists():
        raise FileNotFoundError(f"Trusted Ant Legion base image missing: {path}")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("Set MONKEY_EMULATOR_BASE_SHA256 to the trusted base image SHA-256")
    return GuestImage(path, digest, "x86_64", "qcow2").verify()


def _run(args: list[str], timeout: int = 90, check: bool = True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout)


def _write_record(item: dict) -> None:
    folder = Path(item["disk"]).parent
    temporary = folder / "instance.json.tmp"
    temporary.write_text(json.dumps(item, indent=2), encoding="utf-8")
    temporary.replace(folder / "instance.json")


def create(name: str, adb_port: int = 5555, vnc_port: int | None = None,
           display_mode: str | None = None) -> dict:
    if not name.strip() or len(name) > 48:
        raise ValueError("Instance name must be 1–48 characters")
    _validate_port(adb_port, "ADB")
    if vnc_port is not None:
        _validate_port(vnc_port, "VNC", minimum=5900)
        if vnc_port == adb_port:
            raise ValueError("ADB and VNC ports must be different")
    _ensure_unique_ports(adb_port, vnc_port)
    if display_mode not in (None, "auto", "gtk", "sdl", "vnc", "none"):
        raise ValueError("Display mode must be auto, gtk, sdl, vnc or none")
    base = verify_base()
    root = runtime_root() / "instances"
    root.mkdir(parents=True, exist_ok=True)
    slug = "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")[:36] or uuid.uuid4().hex[:8]
    folder = root / (slug + "-" + uuid.uuid4().hex[:8])
    folder.mkdir(mode=0o700)
    overlay = folder / "ant-legion.qcow2"
    try:
        _run([qemu_img_binary(), "create", "-f", "qcow2", "-F", "qcow2", "-b", str(base), str(overlay)])
        record = {
            "id": folder.name, "name": name.strip(), "disk": str(overlay),
            "adb_port": adb_port, "vnc_port": vnc_port,
            "display_mode": display_mode or "auto", "created_at": int(time.time()),
            "boot_verified": False, "game_foreground_verified": False,
            "runtime_verified": False,
        }
        _write_record(record)
        return record
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def clone(instance_id: str, name: str, adb_port: int = 5556,
          vnc_port: int | None = None, display_mode: str | None = None) -> dict:
    source = _find(instance_id)
    if name and len(name.strip()) > 48:
        raise ValueError("Instance name must be 1–48 characters")
    _validate_port(adb_port, "ADB")
    if vnc_port is not None:
        _validate_port(vnc_port, "VNC", minimum=5900)
        if vnc_port == adb_port:
            raise ValueError("ADB and VNC ports must be different")
    _ensure_unique_ports(adb_port, vnc_port)
    root = runtime_root() / "instances"
    folder = root / (source["id"] + "-clone-" + uuid.uuid4().hex[:8])
    folder.mkdir(mode=0o700)
    overlay = folder / "ant-legion.qcow2"
    try:
        _run([qemu_img_binary(), "create", "-f", "qcow2", "-F", "qcow2", "-b", source["disk"], str(overlay)])
        record = {
            "id": folder.name, "name": name.strip() or source["name"] + " clone",
            "disk": str(overlay), "adb_port": adb_port, "vnc_port": vnc_port,
            "display_mode": display_mode or source.get("display_mode", "auto"),
            "created_at": int(time.time()), "parent": source["id"],
            "boot_verified": False, "game_foreground_verified": False,
            "runtime_verified": False,
        }
        _write_record(record)
        return record
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _validate_port(port: int, label: str, minimum: int = 1024) -> None:
    if type(port) is not int or not minimum <= port <= 65535:
        raise ValueError(f"{label} port must be {minimum}–65535")


def _ensure_unique_ports(adb_port: int, vnc_port: int | None) -> None:
    requested = {adb_port}
    if vnc_port is not None:
        requested.add(vnc_port)
    for existing in list_instances():
        occupied = {existing.get("adb_port"), existing.get("vnc_port")} - {None}
        if requested.intersection(occupied):
            raise ValueError("ADB/VNC port is already assigned to another Monkey Emulator instance")


def _find(instance_id: str) -> dict:
    if not instance_id or "/" in instance_id or "\\" in instance_id:
        raise ValueError("Invalid instance id")
    for meta in (runtime_root() / "instances").glob("*/instance.json"):
        data = json.loads(meta.read_text(encoding="utf-8"))
        if data.get("id") == instance_id:
            return data
    raise KeyError("Unknown Ant Legion instance")


def list_instances() -> list[dict]:
    result = []
    for meta in (runtime_root() / "instances").glob("*/instance.json"):
        try:
            item = json.loads(meta.read_text(encoding="utf-8"))
            pidfile = meta.parent / "qemu.pid"
            pid = int(pidfile.read_text()) if pidfile.exists() else None
            running = False
            if pid:
                try:
                    os.kill(pid, 0)
                    running = True
                except OSError:
                    pass
            item.update(running=running, pid=pid if running else None)
            result.append(item)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(result, key=lambda x: x.get("created_at", 0))


def _display_mode(instance: dict) -> str:
    mode = str(instance.get("display_mode") or os.environ.get("MONKEY_EMULATOR_DISPLAY", "auto")).lower()
    if mode == "auto":
        if platform.system().lower() == "windows":
            return "sdl"
        if platform.system().lower() == "linux" and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return "gtk"
        return "vnc" if instance.get("vnc_port") else "none"
    if mode == "vnc" and not instance.get("vnc_port"):
        raise ValueError("VNC display mode requires an instance vnc_port")
    return mode


def launch_args(instance: dict) -> list[str]:
    accel, _accelerated = host_accelerator()
    qemu = qemu_binary()
    if shutil.which(qemu) is None and not Path(qemu).is_file():
        raise FileNotFoundError("qemu-system-x86_64 not found")
    mode = _display_mode(instance)
    args = [
        qemu, "-machine", "q35", "-accel", accel,
        "-m", str(MEMORY_MB), "-smp", str(VCPUS),
        "-audiodev", "none,id=noaudio",
        "-monitor", "none",
        "-serial", "file:" + str(Path(instance["disk"]).with_suffix(".serial.log")),
        "-drive", f"file={instance['disk']},format=qcow2,if=virtio",
        "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{instance['adb_port']}-:5555",
        "-device", "virtio-net-pci,netdev=net0",
        "-device", "qemu-xhci", "-device", "usb-tablet", "-device", "usb-kbd",
        "-vga", "virtio",
    ]
    if mode in ("gtk", "sdl"):
        args.extend(["-display", mode])
    else:
        args.extend(["-display", "none"])
    if instance.get("vnc_port") is not None:
        _validate_port(instance["vnc_port"], "VNC", minimum=5900)
        args.extend(["-vnc", f"127.0.0.1:{instance['vnc_port'] - 5900}"])
    return args


def _adb(serial: str, *args: str, timeout: int = 8):
    return subprocess.run(
        [adb_binary(), "-s", serial, *args], capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )


def wait_for_boot(instance_id: str, timeout: int | None = None, interval: float = 2.0) -> dict:
    item = _find(instance_id)
    serial = f"127.0.0.1:{item['adb_port']}"
    timeout = timeout if timeout is not None else int(os.environ.get("MONKEY_EMULATOR_BOOT_TIMEOUT", "240"))
    deadline = time.monotonic() + max(1, min(int(timeout), 900))
    last_reason = "adb_connect_pending"
    while time.monotonic() < deadline:
        try:
            subprocess.run([adb_binary(), "connect", serial], capture_output=True, text=True, timeout=8, check=False)
            state = _adb(serial, "get-state")
            if state.returncode or (state.stdout or "").strip() != "device":
                last_reason = "adb_device_unavailable"
            else:
                boot = _adb(serial, "shell", "getprop", "sys.boot_completed")
                if boot.returncode or (boot.stdout or "").strip() != "1":
                    last_reason = "android_boot_pending"
                else:
                    package = _adb(serial, "shell", "service", "check", "package")
                    if package.returncode or (package.stdout or "").strip() != "Service package: found":
                        last_reason = "package_manager_pending"
                    else:
                        _adb(serial, "shell", "wm", "size", f"{WIDTH}x{HEIGHT}")
                        _adb(serial, "shell", "wm", "density", str(DPI))
                        item.update(boot_verified=True, adb_serial=serial, boot_reason="ready")
                        _write_record(item)
                        return {"id": instance_id, "serial": serial, "boot_verified": True, "reason": "ready"}
        except (OSError, subprocess.TimeoutExpired):
            last_reason = "adb_probe_failed"
        time.sleep(max(0.25, min(interval, 10)))
    item.update(boot_verified=False, game_foreground_verified=False, runtime_verified=False, boot_reason=last_reason)
    _write_record(item)
    return {"id": instance_id, "serial": serial, "boot_verified": False, "reason": last_reason}


def _package_installed(serial: str) -> bool:
    result = _adb(serial, "shell", "pm", "path", PACKAGE)
    return result.returncode == 0 and "package:" in (result.stdout or "")


def verify_game_foreground(serial: str) -> bool:
    result = _adb(serial, "shell", "dumpsys", "window", "windows", timeout=15)
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    focus_lines = [line for line in text.splitlines() if re.search(r"mCurrentFocus|mFocusedApp", line)]
    if any(PACKAGE in line for line in focus_lines):
        return True
    activity = _adb(serial, "shell", "dumpsys", "activity", "activities", timeout=15)
    activity_text = (activity.stdout or "") + "\n" + (activity.stderr or "")
    resumed_lines = [line for line in activity_text.splitlines() if re.search(r"mResumedActivity|topResumedActivity|Resumed:", line)]
    return any(PACKAGE in line for line in resumed_lines)


def launch_ant_legion(instance_id: str, timeout: int = 60) -> dict:
    item = _find(instance_id)
    serial = f"127.0.0.1:{item['adb_port']}"
    if not item.get("boot_verified"):
        boot = wait_for_boot(instance_id)
        if not boot["boot_verified"]:
            raise RuntimeError(f"Android guest boot is not verified: {boot['reason']}")
        item = _find(instance_id)
    if not _package_installed(serial):
        item.update(game_foreground_verified=False, runtime_verified=False, game_launch_error=f"{PACKAGE} is not installed")
        _write_record(item)
        return {"id": instance_id, "launched": False, "verified": False, "reason": "package_not_installed"}
    launched = _adb(serial, "shell", "monkey", "-p", PACKAGE, "-c", "android.intent.category.LAUNCHER", "1", timeout=25)
    output = (launched.stdout or "") + (launched.stderr or "")
    if launched.returncode != 0 or "No activities found" in output or "monkey aborted" in output.lower():
        raise RuntimeError("Android could not launch the Ant Legion launcher activity: " + output[:300])
    deadline = time.monotonic() + max(1, min(int(timeout), 180))
    while time.monotonic() < deadline:
        if verify_game_foreground(serial):
            item.update(game_foreground_verified=True, runtime_verified=True, game_launch_error=None, verified_at=int(time.time()))
            _write_record(item)
            return {"id": instance_id, "package": PACKAGE, "launched": True, "verified": True, "foreground": True}
        time.sleep(2)
    item.update(game_foreground_verified=False, runtime_verified=False, game_launch_error="Ant Legion was not confirmed in the foreground")
    _write_record(item)
    return {"id": instance_id, "package": PACKAGE, "launched": True, "verified": False, "reason": "foreground_not_confirmed"}


def start(instance_id: str, boot_timeout: int | None = None, launch_game: bool = True) -> dict:
    item = _find(instance_id)
    if not Path(item["disk"]).is_file():
        raise FileNotFoundError("Instance overlay is missing")
    pidfile = Path(item["disk"]).parent / "qemu.pid"
    if pidfile.exists():
        try:
            os.kill(int(pidfile.read_text()), 0)
            raise RuntimeError("Instance already running")
        except ProcessLookupError:
            pidfile.unlink(missing_ok=True)
    log_path = Path(item["disk"]).with_suffix(".qemu.log")
    with log_path.open("ab") as log:
        proc = subprocess.Popen(launch_args(item), stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=(os.name != "nt"))
    pidfile.write_text(str(proc.pid), encoding="ascii")
    item.update(running=True, pid=proc.pid, boot_verified=False,
                game_foreground_verified=False, runtime_verified=False,
                started_at=int(time.time()), boot_reason="waiting")
    _write_record(item)
    boot = wait_for_boot(instance_id, timeout=boot_timeout)
    result = {"id": instance_id, "pid": proc.pid, "accelerator": host_accelerator()[0], **boot}
    if not boot["boot_verified"]:
        return {**result, "runtime_verified": False, "instance_controls_enabled": False}
    if launch_game:
        result["game"] = launch_ant_legion(instance_id)
    else:
        result["game"] = {"launched": False, "verified": False, "reason": "launch_skipped"}
    current = _find(instance_id)
    result.update(runtime_verified=bool(current.get("runtime_verified")),
                  instance_controls_enabled=bool(current.get("runtime_verified")))
    return result


def stop(instance_id: str) -> dict:
    item = _find(instance_id)
    pidfile = Path(item["disk"]).parent / "qemu.pid"
    if not pidfile.exists():
        return {"id": instance_id, "stopped": True}
    pid = int(pidfile.read_text())
    try:
        os.kill(pid, 15)
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(.1)
        else:
            raise TimeoutError("QEMU did not stop gracefully; process was not force-killed")
    except ProcessLookupError:
        pass
    pidfile.unlink(missing_ok=True)
    item.update(running=False, pid=None, boot_verified=False,
                game_foreground_verified=False, runtime_verified=False)
    _write_record(item)
    return {"id": instance_id, "stopped": True}


def install_apk(instance_id: str, apk: str) -> dict:
    item = _find(instance_id)
    path = Path(apk).resolve(strict=True)
    if path.suffix.lower() != ".apk" or not path.is_file():
        raise ValueError("Select a valid APK")
    serial = f"127.0.0.1:{item['adb_port']}"
    subprocess.run([adb_binary(), "connect", serial], check=False, capture_output=True, text=True, timeout=15)
    _run([adb_binary(), "-s", serial, "install", "-r", str(path)], 180)
    package_check = _adb(serial, "shell", "pm", "path", PACKAGE, timeout=20)
    if package_check.returncode != 0 or "package:" not in (package_check.stdout or ""):
        raise RuntimeError(f"APK installed but required package {PACKAGE} was not found on the Android guest.")
    item.update(ant_legion_installed=True, ant_legion_package=PACKAGE,
                game_foreground_verified=False, runtime_verified=False)
    _write_record(item)
    return {"id": instance_id, "installed": path.name, "package": PACKAGE}


def status() -> dict:
    qemu = shutil.which(qemu_binary()) or (qemu_binary() if Path(qemu_binary()).is_file() else None)
    qimg = shutil.which(qemu_img_binary()) or (qemu_img_binary() if Path(qemu_img_binary()).is_file() else None)
    adb = shutil.which(adb_binary()) or (adb_binary() if Path(adb_binary()).is_file() else None)
    try:
        base = verify_base()
        base_ok, reason = True, None
    except Exception as exc:
        base, base_ok, reason = None, False, str(exc)
    instances = []
    for item in list_instances():
        if not item.get("running"):
            # Package installation persists in the qcow2 overlay after QEMU
            # exits. Preserve the last successful package check so the UI can
            # offer Launch again; boot/foreground remain live-only signals.
            item.update(boot_verified=False,
                        ant_legion_installed=bool(item.get("ant_legion_installed")),
                        game_foreground_verified=False, runtime_verified=False)
        else:
            serial = f"127.0.0.1:{item['adb_port']}"
            try:
                boot = _adb(serial, "shell", "getprop", "sys.boot_completed")
                package = _adb(serial, "shell", "service", "check", "package")
                boot_ok = boot.returncode == 0 and (boot.stdout or "").strip() == "1" and package.returncode == 0 and (package.stdout or "").strip() == "Service package: found"
                ant_legion_installed = boot_ok and _package_installed(serial)
                foreground = boot_ok and verify_game_foreground(serial)
                item.update(boot_verified=boot_ok, ant_legion_installed=ant_legion_installed,
                            game_foreground_verified=foreground,
                            runtime_verified=bool(foreground and boot_ok and ant_legion_installed))
                if not boot_ok:
                    item["runtime_verified"] = False
            except (OSError, subprocess.TimeoutExpired):
                item.update(boot_verified=False, ant_legion_installed=False,
                            game_foreground_verified=False, runtime_verified=False)
        instances.append(item)
    runtime_verified = any(x.get("running") and x.get("boot_verified") and x.get("ant_legion_installed") and x.get("game_foreground_verified") and x.get("runtime_verified") for x in instances)
    ant_legion_installed = any(x.get("ant_legion_installed") for x in instances)
    prerequisites = bool(qemu and qimg and adb and base_ok)
    return {
        "product": "Monkey Emulator / Ant Legion", "package": PACKAGE,
        "resolution": [WIDTH, HEIGHT], "density_dpi": DPI, "memory_mb": MEMORY_MB,
        "vcpus": VCPUS, "qemu": qemu, "qemu_img": qimg, "adb": adb,
        "base_image_verified": base_ok, "base_image": str(base) if base else None,
        "base_image_error": reason, "accelerator": host_accelerator()[0],
        "display_modes": ["gtk", "sdl", "vnc", "none"], "instances": instances,
        "guest_boot_verified": any(x.get("running") and x.get("boot_verified") for x in instances),
        "ant_legion_installed": ant_legion_installed,
        "ant_legion_foreground_verified": runtime_verified,
        "runtime_verified": runtime_verified,
        "instance_controls_enabled": prerequisites,
        "browser_bridge_ready": False,
        "browser_bridge_note": "The emulator CLI does not expose an authenticated browser bridge; MonkeyBot Local Agent supplies that HTTP bridge.",
        "note": "Runtime verification requires a running guest, ADB boot completion, package-manager readiness and com.global.antgame confirmed in the foreground."
    }
