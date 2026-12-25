"""Verified single-purpose Ant Legion QEMU guest lifecycle.

Only user-supplied, SHA-256-verified Android x86_64 images and licensed APKs
are used. Runtime readiness is earned by live ADB, Android package-manager,
and foreground-package checks; host prerequisites alone never mark it ready.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from contextlib import contextmanager
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse


def _host_system() -> str:
    if os.name == "nt":
        return "Windows"
    if sys.platform == "darwin":
        return "Darwin"
    return "Linux"


def _run_hidden(*args, **kwargs):
    """Run helper processes without flashing a console window on Windows."""
    if os.name == "nt":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.run(*args, **kwargs)


def _popen_hidden(*args, **kwargs):
    """Start helper processes without flashing a console window on Windows."""
    if os.name == "nt":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.Popen(*args, **kwargs)


def _popen_visible(*args, **kwargs):
    """Start QEMU with its SDL/GTK window visible on Windows.

    CREATE_NO_WINDOW/SW_HIDE on a GUI guest can leave the emulator
    window hidden, so the nest looks like it never opened.
    """
    if os.name == "nt":
        kwargs.pop("creationflags", None)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        startupinfo.wShowWindow = getattr(subprocess, "SW_SHOWNORMAL", 1)
        kwargs["startupinfo"] = startupinfo
    return subprocess.Popen(*args, **kwargs)


from engine.guest_image import GuestImage

PACKAGE = "com.global.antgame"
# Managed QEMU guests must never squat on the LDPlayer/BlueStacks ADB range
# (5555-5643 for a 45-slot fleet). New and migrated managed ports live here.
MANAGED_ADB_PORT_START = 16555
AUTO_SETUP_NEXT_STEP = "Run Auto-Setup first, then create the nest again."
WIDTH, HEIGHT, DPI = 540, 960, 160
# Lean guest profile (single source of truth): at most 1.5 GiB RAM, 2 vCPUs,
# 30 FPS cap, 8 GiB sparse base disk. Eco mode may go lower, never higher.
MEMORY_MB, VCPUS, TARGET_FPS, BASE_DISK_GIB = 1536, 2, 30, 8
LEAN_PROFILE = {"memory_mb": MEMORY_MB, "vcpus": VCPUS,
                "target_fps": TARGET_FPS, "base_disk_gib": BASE_DISK_GIB}


def runtime_root() -> Path:
    return Path(os.environ.get("MONKEY_EMULATOR_HOME", Path.home() / ".monkey-emulator")).expanduser()


def base_image() -> Path:
    return Path(os.environ.get("MONKEY_EMULATOR_BASE_IMAGE", runtime_root() / "base" / "base-android-antlegion.qcow2")).expanduser()


def base_sha256() -> str:
    # A transactional game update writes a new sidecar digest beside the
    # shared image. Prefer that committed digest over a stale shell variable.
    checksum = runtime_root() / "base" / "base-android-antlegion.qcow2.sha256"
    if checksum.is_file():
        return checksum.read_text(encoding="ascii").strip()
    return os.environ.get("MONKEY_EMULATOR_BASE_SHA256", "").strip()


def qemu_binary() -> str:
    configured = os.environ.get("MONKEY_EMULATOR_QEMU")
    if configured:
        return configured
    candidates = [Path("/usr/bin/qemu-system-x86_64")]
    if _host_system() == "Windows":
        candidates = [Path("C:/Program Files/qemu/qemu-system-x86_64.exe"), Path("C:/Program Files/QEMU/qemu-system-x86_64.exe")]
    return next((str(path) for path in candidates if path.is_file()), None) or shutil.which("qemu-system-x86_64") or "qemu-system-x86_64"


def qemu_img_binary() -> str:
    configured = os.environ.get("MONKEY_EMULATOR_QEMU_IMG")
    if configured:
        return configured
    candidates = [Path("C:/Program Files/qemu/qemu-img.exe"), Path("C:/Program Files/QEMU/qemu-img.exe")] if _host_system() == "Windows" else []
    return next((str(path) for path in candidates if path.is_file()), None) or shutil.which("qemu-img") or "qemu-img"


def adb_binary() -> str:
    return os.environ.get("MONKEY_EMULATOR_ADB") or shutil.which("adb") or "adb"


def host_accelerator() -> tuple[str, bool]:
    system = _host_system().lower()
    if system == "windows":
        try:
            probe = _run_hidden([qemu_binary(), "-accel", "help"], capture_output=True, text=True, timeout=8, check=False)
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
        raise FileNotFoundError(
            "Monkey MultiPlayer isn't set up yet: the verified Android base "
            "image is missing. " + AUTO_SETUP_NEXT_STEP
        )
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError(
            "Monkey MultiPlayer isn't set up yet: the Android base image "
            "hasn't been verified. " + AUTO_SETUP_NEXT_STEP
        )
    return GuestImage(path, digest, "x86_64", "qcow2").verify()


def _run(args: list[str], timeout: int = 90, check: bool = True):
    return _run_hidden(args, check=check, capture_output=True, text=True, timeout=timeout)


def _write_record(item: dict) -> None:
    folder = Path(item["disk"]).parent
    temporary = folder / "instance.json.tmp"
    temporary.write_text(json.dumps(item, indent=2), encoding="utf-8")
    temporary.replace(folder / "instance.json")


def create(name: str, adb_port: int | None = None, vnc_port: int | None = None,
           display_mode: str | None = None) -> dict:
    if not name.strip() or len(name) > 48:
        raise ValueError("Instance name must be 1–48 characters")
    adb_port = allocate_managed_adb_port(adb_port)
    if vnc_port is not None:
        _validate_port(vnc_port, "VNC", minimum=5900)
        if vnc_port == adb_port:
            raise ValueError("ADB and VNC ports must be different")
        vnc_port = _allocate_free_port(vnc_port, reserved={adb_port})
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
            "display_mode": display_mode or "auto", "group": "Mains", "created_at": int(time.time()),
            "boot_verified": False, "game_foreground_verified": False,
            "runtime_verified": False, "profile": dict(LEAN_PROFILE),
        }
        _write_record(record)
        return record
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def clone(instance_id: str, name: str, adb_port: int | None = None,
          vnc_port: int | None = None, display_mode: str | None = None) -> dict:
    source = _find(instance_id)
    if name and len(name.strip()) > 48:
        raise ValueError("Instance name must be 1–48 characters")
    adb_port = allocate_managed_adb_port(adb_port)
    if vnc_port is not None:
        _validate_port(vnc_port, "VNC", minimum=5900)
        if vnc_port == adb_port:
            raise ValueError("ADB and VNC ports must be different")
        vnc_port = _allocate_free_port(vnc_port, reserved={adb_port})
    root = runtime_root() / "instances"
    folder = root / (source["id"] + "-clone-" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True, mode=0o700)
    overlay = folder / "ant-legion.qcow2"
    try:
        if source.get("running"):
            raise RuntimeError("Stop the source instance before cloning so the new nest receives a consistent independent disk copy.")
        # A QCOW2 backing overlay is an independent writable CoW layer.
        # The source guest must be stopped so the backing file is consistent.
        _run([qemu_img_binary(), "create", "-f", "qcow2", "-F", "qcow2",
              "-b", str(Path(source["disk"]).resolve(strict=True)), str(overlay)], 1800)
        _run([qemu_img_binary(), "check", str(overlay)], 900)
        record = {
            "id": folder.name, "name": name.strip() or source["name"] + " clone",
            "disk": str(overlay), "adb_port": adb_port, "vnc_port": vnc_port,
            "display_mode": display_mode or source.get("display_mode", "auto"),
            "group": source.get("group", "Mains"), "created_at": int(time.time()), "parent": source["id"],
            "boot_verified": False, "game_foreground_verified": False,
            "runtime_verified": False, "profile": dict(LEAN_PROFILE),
        }
        _write_record(record)
        return record
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _port_listening(port: int) -> bool:
    """True when something already accepts/binds loopback TCP on ``port``."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", int(port)))
    except OSError:
        return True
    return False


def _assigned_ports(exclude_id: str | None = None) -> set[int]:
    ports: set[int] = set()
    for existing in list_instances():
        if exclude_id and str(existing.get("id")) == str(exclude_id):
            continue
        for key in ("adb_port", "vnc_port", "qmp_port"):
            value = existing.get(key)
            if value is not None:
                try:
                    ports.add(int(value))
                except (TypeError, ValueError):
                    pass
    return ports


def _allocate_free_port(start: int, *, reserved: set[int] | None = None,
                        exclude_id: str | None = None) -> int:
    taken = _assigned_ports(exclude_id) | set(reserved or ())
    for port in range(max(1024, int(start)), 65536):
        if port not in taken and not _port_listening(port):
            return port
    raise RuntimeError("No free local port is available for this nest.")


def allocate_managed_adb_port(requested: int | None = None, *,
                              exclude_id: str | None = None,
                              reserved: set[int] | None = None) -> int:
    """Allocate a managed ADB port at/above 16555.

    Requests inside the external-emulator range (LDPlayer 5555-5643 and
    friends) are remapped instead of colliding; assigned and already
    listening ports are skipped.
    """
    if requested is not None:
        _validate_port(int(requested), "ADB")
    start = max(MANAGED_ADB_PORT_START, int(requested or MANAGED_ADB_PORT_START))
    return _allocate_free_port(start, reserved=reserved, exclude_id=exclude_id)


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
            pidfile = meta.parent / "qemu.pid"
            pid = int(pidfile.read_text()) if pidfile.exists() else None
            running = False
            if pid:
                try:
                    os.kill(pid, 0)
                    running = True
                except OSError:
                    pass
            data.update(running=running, pid=pid if running else None)
            return data
    raise KeyError("Unknown Ant Legion instance")


def missing_disk_count() -> int:
    """Records whose overlay disk is gone: not nests, never counted."""
    count = 0
    for meta in (runtime_root() / "instances").glob("*/instance.json"):
        try:
            item = json.loads(meta.read_text(encoding="utf-8"))
            if not Path(str(item.get("disk") or "")).is_file():
                count += 1
        except (OSError, ValueError, TypeError):
            count += 1
    return count


def list_instances() -> list[dict]:
    result = []
    for meta in (runtime_root() / "instances").glob("*/instance.json"):
        try:
            item = json.loads(meta.read_text(encoding="utf-8"))
            # Count truth is disk-derived: a record without its overlay
            # QCOW2 on disk is not a nest and must not inflate any total.
            if not Path(str(item.get("disk") or "")).is_file():
                continue
            item["disk_exists"] = True
            item.setdefault("profile", dict(LEAN_PROFILE))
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
            item.setdefault("group", "Mains")
            item.setdefault("eco_mode", False)
            item.setdefault("eco_fps", 15)
            item.setdefault("mute_android_system", True)
            snapshots = meta.parent / ".snapshots"
            item["snapshot_count"] = sum(1 for p in snapshots.glob("*.qcow2")) if snapshots.is_dir() else 0
            # list_instances() does no live ADB check, so it must not claim
            # boot/game state from stale persisted flags. status() refines
            # this label after live verification.
            item["state_label"] = "Running — not verified" if running else "Stopped"
            item["can_launch"] = True
            item["launch_reason"] = (
                "Already running — Open brings Ant Legion forward."
                if running else "Ready to start this managed nest."
            )
            item["can_delete"] = not running
            item["delete_reason"] = (
                "Stop this nest before deleting it." if running
                else "Stopped managed nest can be deleted."
            )
            item.update(_process_metrics(pid, item.get("started_at")) if running and pid else {"ram_mb": None, "cpu_percent": None})
            result.append(item)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(result, key=lambda x: x.get("created_at", 0))


def _display_mode(instance: dict) -> str:
    mode = str(instance.get("display_mode") or os.environ.get("MONKEY_EMULATOR_DISPLAY", "auto")).lower()
    if mode == "auto":
        if _host_system().lower() == "windows":
            return "sdl"
        if _host_system().lower() == "linux" and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return "gtk"
        return "vnc" if instance.get("vnc_port") else "none"
    if mode == "vnc" and not instance.get("vnc_port"):
        raise ValueError("VNC display mode requires an instance vnc_port")
    return mode


def launch_args(instance: dict, accel_override: str | None = None) -> list[str]:
    accel = accel_override or host_accelerator()[0]
    qemu = qemu_binary()
    if shutil.which(qemu) is None and not Path(qemu).is_file():
        raise FileNotFoundError("qemu-system-x86_64 not found")
    mode = _display_mode(instance)
    network_namespace = instance.get("network_namespace")
    network_ip = str(instance.get("network_ip") or "")
    bind_host = "127.0.0.1"
    qmp_host = "127.0.0.1"
    prefix: list[str] = []
    if network_namespace:
        network_namespace, network_ip = _validate_vpn_namespace(str(network_namespace), network_ip)
        bind_host = network_ip
        qmp_host = network_ip
        ip = shutil.which("ip")
        if not ip:
            raise FileNotFoundError("iproute2 is required to launch QEMU inside the bound VPN namespace.")
        prefix = [ip, "netns", "exec", network_namespace]
    args = [
        *prefix, qemu, "-machine", "q35", "-accel", accel,
        "-m", str(MEMORY_MB), "-smp", str(VCPUS),
        "-audiodev", "none,id=noaudio",
        "-monitor", "none",
        "-serial", "file:" + str(Path(instance["disk"]).with_suffix(".serial.log")),
        "-drive", f"file={instance['disk']},format=qcow2,if=virtio",
        "-netdev", f"user,id=net0,hostfwd=tcp:{bind_host}:{instance['adb_port']}-:5555",
        "-device", "virtio-net-pci,netdev=net0",
        "-device", "qemu-xhci", "-device", "usb-tablet", "-device", "usb-kbd",
        "-vga", "virtio",
    ]
    if mode in ("gtk", "sdl"):
        args.extend(["-display", mode])
    else:
        args.extend(["-display", "none"])
    qmp_port = instance.get("qmp_port")
    if qmp_port is not None:
        _validate_port(int(qmp_port), "QMP")
        args.extend(["-qmp", f"tcp:{qmp_host}:{int(qmp_port)},server=on,wait=off"])
    if instance.get("vnc_port") is not None:
        _validate_port(instance["vnc_port"], "VNC", minimum=5900)
        args.extend(["-vnc", f"{bind_host}:{instance['vnc_port'] - 5900}"])
    return args


def _adb(serial: str, *args: str, timeout: int = 8):
    return _run_hidden(
        [adb_binary(), "-s", serial, *args], capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )


def wait_for_boot(instance_id: str, timeout: int | None = None, interval: float = 2.0, proc=None) -> dict:
    item = _find(instance_id)
    serial = _adb_serial(item)
    timeout = timeout if timeout is not None else int(os.environ.get("MONKEY_EMULATOR_BOOT_TIMEOUT", "240"))
    deadline = time.monotonic() + max(1, min(int(timeout), 900))
    last_reason = "adb_connect_pending"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return {"id": instance_id, "serial": serial, "boot_verified": False,
                    "reason": "qemu_exited_early", "qemu_exited_early": True,
                    "exit_code": proc.returncode}
        try:
            _run_hidden([adb_binary(), "connect", serial], capture_output=True, text=True, timeout=8, check=False)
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
    serial = _adb_serial(item)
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


def _apply_instance_android_settings(item: dict) -> None:
    if not item.get("running") or not item.get("boot_verified"):
        return
    serial = _adb_serial(item)
    fps = min(TARGET_FPS, int(item.get("eco_fps", 15))) if item.get("eco_mode") else TARGET_FPS
    for setting in ("peak_refresh_rate", "min_refresh_rate"):
        _adb(serial, "shell", "settings", "put", "system", setting, str(fps), timeout=8)
    volume_settings = ("volume_music", "volume_system", "volume_ring", "volume_notification", "volume_alarm")
    if item.get("mute_android_system", True):
        saved = item.get("pre_mute_system_volumes")
        if not isinstance(saved, dict):
            saved = {}
            for setting in volume_settings:
                current = _adb(serial, "shell", "settings", "get", "system", setting, timeout=8)
                raw = (current.stdout or "").strip()
                saved[setting] = raw if raw.isdigit() else "5"
            item["pre_mute_system_volumes"] = saved
            _write_record(item)
        for setting in volume_settings:
            _adb(serial, "shell", "settings", "put", "system", setting, "0", timeout=8)
    else:
        saved = item.pop("pre_mute_system_volumes", {})
        for setting in volume_settings:
            value = str(saved.get(setting, "5")) if isinstance(saved, dict) else "5"
            _adb(serial, "shell", "settings", "put", "system", setting, value, timeout=8)
        if saved:
            _write_record(item)


def _allocate_qmp_port() -> int:
    """Reserve a loopback-only QMP port for one managed guest."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _validate_vpn_namespace(namespace: str, network_ip: str) -> tuple[str, str]:
    if not re.fullmatch(r"mb-[a-f0-9]{7}", str(namespace or "")):
        raise ValueError("VPN namespace name is not a managed per-nest namespace.")
    try:
        address = ipaddress.IPv4Address(str(network_ip))
    except ValueError as exc:
        raise ValueError("VPN namespace endpoint must be an IPv4 address.") from exc
    if not address.is_link_local:
        raise ValueError("VPN namespace endpoint must use the host-only IPv4 link-local veth range.")
    ip = shutil.which("ip")
    if not ip:
        raise FileNotFoundError("iproute2 is required for a per-nest WireGuard namespace.")
    link = _run_hidden(
        [ip, "netns", "exec", namespace, "ip", "link", "show", "wg0"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    route = _run_hidden(
        [ip, "netns", "exec", namespace, "ip", "route", "show", "default"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    firewall4 = _run_hidden(
        [ip, "netns", "exec", namespace, "iptables", "-S", "OUTPUT"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    firewall6 = _run_hidden(
        [ip, "netns", "exec", namespace, "ip6tables", "-S", "OUTPUT"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if link.returncode or "wg0" not in (link.stdout or ""):
        raise RuntimeError("VPN namespace does not have an active wg0 interface.")
    if route.returncode or not re.search(r"default\s+dev\s+wg0", route.stdout or ""):
        raise RuntimeError("VPN namespace has no default route through wg0.")
    if firewall4.returncode or "-P OUTPUT DROP" not in (firewall4.stdout or ""):
        raise RuntimeError("IPv4 VPN kill-switch policy is not default DROP.")
    if firewall6.returncode or "-P OUTPUT DROP" not in (firewall6.stdout or ""):
        raise RuntimeError("IPv6 VPN kill-switch policy is not default DROP.")
    return namespace, str(address)


def bind_network_namespace(instance_id: str, namespace: str, network_ip: str) -> dict:
    """Bind a stopped managed QEMU instance to an isolated WireGuard namespace."""
    item = _find(instance_id)
    if item.get("running"):
        raise RuntimeError("Stop the managed guest before changing its network namespace.")
    namespace, network_ip = _validate_vpn_namespace(namespace, network_ip)
    item.update(
        network_namespace=namespace,
        network_ip=network_ip,
        adb_endpoint=f"{network_ip}:{int(item['adb_port'])}",
        qmp_host=network_ip,
        qmp_port=item.get("qmp_port") or _allocate_qmp_port(),
        suspended_by_governor=False,
    )
    _write_record(item)
    return {
        "instance_id": instance_id, "network_namespace": namespace,
        "network_ip": network_ip, "adb_endpoint": item["adb_endpoint"],
        "qmp_host": item["qmp_host"], "qmp_port": item["qmp_port"],
        "adb_port": int(item["adb_port"]),
        "bound": True,
    }


def unbind_network_namespace(instance_id: str) -> dict:
    """Remove a VPN binding only while the managed guest is stopped."""
    item = _find(instance_id)
    if item.get("running"):
        raise RuntimeError("Stop the managed guest before removing its network namespace binding.")
    item.update(
        network_namespace=None, network_ip=None, adb_endpoint=None,
        qmp_host=None, qmp_port=None, suspended_by_governor=False,
    )
    _write_record(item)
    return {"instance_id": instance_id, "bound": False, "unbound": True}


def _adb_serial(item: dict) -> str:
    endpoint = str(item.get("adb_endpoint") or "").strip()
    if endpoint:
        return endpoint
    return f"127.0.0.1:{int(item['adb_port'])}"


def _qemu_log_tail(item: dict, limit: int = 400) -> str:
    try:
        text = Path(item["disk"]).with_suffix(".qemu.log").read_bytes()[-4096:]
        tail = text.decode("utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    joined = " ".join(line.strip() for line in tail[-3:] if line.strip())
    # Never leak host paths into API/UI errors.
    joined = re.sub(r"[A-Za-z]:\\[^\s'\"]+", "<path>", joined)
    joined = re.sub(r"/(?:[\w.+-]+/)+[\w.+-]*", "<path>", joined)
    return joined[:limit]


def start(instance_id: str, boot_timeout: int | None = None, launch_game: bool = True) -> dict:
    item = _find(instance_id)
    if not Path(item["disk"]).is_file():
        raise FileNotFoundError("Instance overlay is missing")
    pidfile = Path(item["disk"]).parent / "qemu.pid"
    already_running = False
    if pidfile.exists():
        try:
            pid = int(pidfile.read_text().strip())
            os.kill(pid, 0)
            already_running = True
        except (ProcessLookupError, ValueError, OSError):
            pidfile.unlink(missing_ok=True)
    if already_running:
        # Idempotent Open/Start: reuse the live guest, verify boot, and
        # (re)launch Ant Legion instead of failing "already running".
        boot = wait_for_boot(instance_id, timeout=boot_timeout)
        result = {"id": instance_id, "pid": item.get("pid"),
                  "accelerator": host_accelerator()[0],
                  "already_running": True, "running": True, **boot}
        if not boot["boot_verified"]:
            result.update(runtime_verified=False, instance_controls_enabled=False,
                          message="This nest is already running, but Android boot "
                                  "is not verified yet. Give it a moment, then Open again.")
            return result
        _apply_instance_android_settings(_find(instance_id))
        if launch_game:
            result["game"] = launch_ant_legion(instance_id)
        else:
            result["game"] = {"launched": False, "verified": False, "reason": "launch_skipped"}
        current = _find(instance_id)
        result.update(runtime_verified=bool(current.get("runtime_verified")),
                      instance_controls_enabled=bool(current.get("runtime_verified")),
                      message="Already running — Ant Legion opened in the live nest.")
        return result
    # Migrate legacy managed ports out of the LDPlayer range / off any
    # listening or fleet-assigned port before QEMU tries to bind.
    try:
        current_port = int(item.get("adb_port") or 0)
    except (TypeError, ValueError):
        current_port = 0
    if (current_port < MANAGED_ADB_PORT_START or _port_listening(current_port)
            or current_port in _assigned_ports(exclude_id=instance_id)):
        item["adb_port"] = allocate_managed_adb_port(exclude_id=instance_id)
        if item.get("network_namespace") and item.get("network_ip"):
            item["adb_endpoint"] = f"{item['network_ip']}:{item['adb_port']}"
        elif item.get("adb_endpoint"):
            item["adb_endpoint"] = None
    # QMP is bound to loopback by default, or to the private veth address
    # when this guest is explicitly tied to an isolated WireGuard namespace.
    if item.get("network_namespace"):
        _validate_vpn_namespace(str(item["network_namespace"]), str(item.get("network_ip") or ""))
        item["qmp_host"] = str(item["network_ip"])
    else:
        item["qmp_host"] = "127.0.0.1"
    item["qmp_port"] = item.get("qmp_port") or _allocate_qmp_port()
    item["suspended_by_governor"] = False
    _write_record(item)
    log_path = Path(item["disk"]).with_suffix(".qemu.log")
    # `-accel help` only proves WHPX was compiled in, not that the WHPX
    # Windows feature/hypervisor is enabled (enabling it can also break
    # LDPlayer's own VT). If QEMU exits immediately on the preferred
    # accelerator, retry once on TCG software emulation instead of
    # declaring MultiPlayer broken.
    preferred_accel = host_accelerator()[0]
    attempts = [preferred_accel] if preferred_accel == "tcg" else [preferred_accel, "tcg"]
    proc = None
    boot = {}
    accel_used = preferred_accel
    for attempt_index, accel in enumerate(attempts):
        accel_used = accel
        args = launch_args(item, accel_override=accel)
        visible = any(
            args[i] == "-display" and i + 1 < len(args) and args[i + 1] in ("sdl", "gtk")
            for i in range(len(args))
        )
        popen = _popen_visible if visible else _popen_hidden
        try:
            with log_path.open("ab") as log:
                proc = popen(args, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=(os.name != "nt"))
        except BaseException:
            item["qmp_port"] = None
            _write_record(item)
            raise
        pidfile.write_text(str(proc.pid), encoding="ascii")
        item.update(running=True, pid=proc.pid, boot_verified=False,
                    game_foreground_verified=False, runtime_verified=False,
                    started_at=int(time.time()), boot_reason="waiting")
        _write_record(item)
        boot = wait_for_boot(instance_id, timeout=boot_timeout, proc=proc)
        if not boot.get("qemu_exited_early") or attempt_index == len(attempts) - 1:
            break
        pidfile.unlink(missing_ok=True)
    result = {"id": instance_id, "pid": proc.pid, "accelerator": accel_used,
              "accelerator_fallback": accel_used != preferred_accel,
              "already_running": False, "adb_port": int(item["adb_port"]), **boot}
    if boot.get("qemu_exited_early"):
        pidfile.unlink(missing_ok=True)
        current = _find(instance_id)
        current.update(running=False, pid=None, boot_verified=False,
                       game_foreground_verified=False, runtime_verified=False,
                       boot_reason="qemu_exited_early",
                       qmp_port=(current.get("qmp_port") if current.get("network_namespace") else None))
        _write_record(current)
        detail = _qemu_log_tail(current)
        result.update(
            running=False, runtime_verified=False, instance_controls_enabled=False,
            message=("QEMU exited immediately (code "
                     f"{boot.get('exit_code')}) before Android could boot."
                     + (f" {detail}" if detail else "")),
            next_step="Check the nest's port/display settings, then try Start again. "
                      "If it repeats, run Auto-Setup to repair QEMU.",
        )
        return result
    if not boot["boot_verified"]:
        return {**result, "running": True, "runtime_verified": False, "instance_controls_enabled": False}
    _apply_instance_android_settings(_find(instance_id))
    if launch_game:
        result["game"] = launch_ant_legion(instance_id)
    else:
        result["game"] = {"launched": False, "verified": False, "reason": "launch_skipped"}
    current = _find(instance_id)
    result.update(running=True, runtime_verified=bool(current.get("runtime_verified")),
                  instance_controls_enabled=bool(current.get("runtime_verified")))
    return result


def delete(instance_id: str) -> dict:
    """Delete a stopped managed nest (disk + record). Refuses while running."""
    item = _find(instance_id)
    if item.get("running"):
        raise RuntimeError("Stop this nest before deleting it.")
    folder = Path(item["disk"]).parent.resolve()
    root = (runtime_root() / "instances").resolve()
    if folder.parent != root or folder.name != str(item.get("id")):
        raise RuntimeError("Refusing to delete a nest outside the managed instances folder.")
    shutil.rmtree(folder)
    return {"id": instance_id, "name": item.get("name"), "deleted": True,
            "message": f"Deleted managed nest {item.get('name') or instance_id}."}

def stop(instance_id: str) -> dict:
    item = _find(instance_id)
    pidfile = Path(item["disk"]).parent / "qemu.pid"
    if not pidfile.exists():
        return {"id": instance_id, "stopped": True, "already_stopped": True}
    try:
        pid = int(pidfile.read_text().strip())
    except (OSError, ValueError):
        pidfile.unlink(missing_ok=True)
        return {"id": instance_id, "stopped": True, "already_stopped": True,
                "reason": "stale_pidfile_removed"}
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
    item.update(running=False, pid=None,
                qmp_port=(item.get("qmp_port") if item.get("network_namespace") else None),
                suspended_by_governor=False, boot_verified=False,
                game_foreground_verified=False, runtime_verified=False)
    _write_record(item)
    return {"id": instance_id, "stopped": True}




# ---- Ant Legion local package extraction and version-aware update engine ----

MAX_GAME_ARCHIVE_BYTES = 2 * 1024**3
UPDATE_POLL_DEFAULT_SECONDS = 900
_GAME_UPDATE_LOCK = threading.Lock()


@contextmanager
def _game_update_process_lock():
    """Acquire a non-blocking OS file lock shared by all CLI/API processes."""
    path = game_cache_root() / ".update.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            if not stream.read(1):
                stream.seek(0)
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ImportError) as exc:
        stream.close()
        raise RuntimeError("An Ant Legion game update is already in progress.") from exc
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def game_cache_root() -> Path:
    return runtime_root() / "cache" / "antlegion"


def game_update_settings_path() -> Path:
    return game_cache_root() / "update-settings.json"


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def game_update_settings() -> dict:
    path = game_update_settings_path()
    try:
        stored = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError, TypeError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    update_url = str(stored.get("update_url") or os.environ.get("APK_UPDATE_URL") or "").strip()
    digest = str(stored.get("update_sha256") or os.environ.get("APK_UPDATE_SHA256") or "").strip().lower()
    return {
        "auto_update_enabled": bool(stored.get("auto_update_enabled", True)),
        "source_serial": str(stored.get("source_serial") or "").strip() or None,
        "update_url": update_url or None,
        "update_sha256": digest or None,
        "update_version_code": stored.get("update_version_code") or os.environ.get("APK_UPDATE_VERSION_CODE"),
        "update_version_name": stored.get("update_version_name") or os.environ.get("APK_UPDATE_VERSION_NAME"),
        "last_checked_at": stored.get("last_checked_at"),
        "last_updated_at": stored.get("last_updated_at"),
        "last_update_result": stored.get("last_update_result"),
    }


def save_game_update_settings(*, auto_update_enabled=None, source_serial=None,
                              update_url=None, update_sha256=None,
                              update_version_code=None, update_version_name=None) -> dict:
    current = game_update_settings()
    if auto_update_enabled is not None:
        if type(auto_update_enabled) is not bool:
            raise ValueError("auto_update_enabled must be a boolean.")
        current["auto_update_enabled"] = auto_update_enabled
    if source_serial is not None:
        serial = str(source_serial).strip()
        if len(serial) > 160 or any(ord(char) < 32 for char in serial):
            raise ValueError("ADB source serial is invalid.")
        current["source_serial"] = serial or None
    if update_url is not None:
        url = str(update_url).strip()
        if url:
            parsed = urlparse(url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise ValueError("APK_UPDATE_URL must be a valid HTTPS URL.")
        current["update_url"] = url or None
    if update_sha256 is not None:
        digest = str(update_sha256).strip().lower()
        if digest and not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("APK_UPDATE_SHA256 must be a 64-character SHA-256 digest.")
        current["update_sha256"] = digest or None
    if update_version_code is not None:
        try:
            code = int(update_version_code)
        except (TypeError, ValueError):
            raise ValueError("APK update versionCode must be an integer.") from None
        if code < 0:
            raise ValueError("APK update versionCode must be non-negative.")
        current["update_version_code"] = code
    if update_version_name is not None:
        current["update_version_name"] = str(update_version_name).strip()[:120] or None
    _write_json_atomic(game_update_settings_path(), current)
    return current


def _host_adb(*args: str, timeout: int = 30):
    try:
        return _run_hidden(
            [adb_binary(), *[str(value) for value in args]],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(3, min(int(timeout), 900)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("ADB command timed out.") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not start ADB: {exc}") from exc


def list_local_adb_targets() -> list[dict]:
    result = _host_adb("devices", "-l", timeout=15)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "ADB device scan failed")[:500])
    targets = []
    for line in (result.stdout or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 2 or parts[1] != "device" or parts[0] in {"List", "of"}:
            continue
        details = " ".join(parts[2:])
        lowered = (parts[0] + " " + details).lower()
        provider = (
            "LDPlayer" if "ldplayer" in lowered or "leidian" in lowered else
            "BlueStacks" if "bluestacks" in lowered or "bst" in lowered else
            "Waydroid" if "waydroid" in lowered else
            "ADB"
        )
        targets.append({"serial": parts[0], "state": parts[1],
                        "provider": provider, "details": details})
    return targets


def _parse_package_version(dumpsys_text: str) -> dict | None:
    text = str(dumpsys_text or "")
    code_match = re.search(r"(?:long)?versionCode\s*=\s*(\d+)", text, re.IGNORECASE)
    name_match = re.search(r"\bversionName\s*=\s*([^\s]+)", text, re.IGNORECASE)
    if not code_match:
        return None
    return {
        "package": PACKAGE,
        "version_code": int(code_match.group(1)),
        "version_name": name_match.group(1).strip("'\"") if name_match else None,
    }


def package_version(serial: str) -> dict | None:
    serial = str(serial or "").strip()
    if not serial or len(serial) > 160:
        raise ValueError("A valid ADB serial is required.")
    paths = _host_adb("-s", serial, "shell", "pm", "path", PACKAGE, timeout=20)
    if paths.returncode or "package:" not in (paths.stdout or ""):
        return None
    details = _host_adb("-s", serial, "shell", "dumpsys", "package", PACKAGE, timeout=30)
    if details.returncode:
        return None
    parsed = _parse_package_version(details.stdout)
    if parsed is None:
        return None
    parsed["serial"] = serial
    parsed["apk_paths"] = [
        line.split("package:", 1)[1].strip()
        for line in (paths.stdout or "").splitlines()
        if line.strip().startswith("package:")
    ]
    return parsed


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_archive_member(name: str) -> PurePosixPath:
    relative = PurePosixPath(str(name).replace("\\", "/"))
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("XAPK contains an unsafe archive path.")
    return relative


def _apk_tool_metadata(apk_path: Path) -> dict | None:
    aapt = shutil.which("aapt") or shutil.which("aapt2")
    if aapt:
        result = _run_hidden([aapt, "dump", "badging", str(apk_path)],
                                capture_output=True, text=True, timeout=30, check=False)
        match = re.search(
            r"package:\s+name='([^']+)'\s+versionCode='([^']+)'\s+versionName='([^']*)'",
            result.stdout or "",
        )
        if result.returncode == 0 and match:
            try:
                return {"package": match.group(1), "version_code": int(match.group(2)),
                        "version_name": match.group(3) or None}
            except ValueError:
                return None
    analyzer = shutil.which("apkanalyzer")
    if analyzer:
        try:
            package = _run_hidden([analyzer, "manifest", "application-id", str(apk_path)],
                                     capture_output=True, text=True, timeout=30, check=True).stdout.strip()
            code = _run_hidden([analyzer, "manifest", "version-code", str(apk_path)],
                                  capture_output=True, text=True, timeout=30, check=True).stdout.strip()
            name = _run_hidden([analyzer, "manifest", "version-name", str(apk_path)],
                                  capture_output=True, text=True, timeout=30, check=True).stdout.strip()
            return {"package": package, "version_code": int(code), "version_name": name or None}
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    return None


def _prepare_apk_bundle(source_path: str | Path) -> dict:
    source = Path(source_path).expanduser().resolve(strict=True)
    if not source.is_file() or source.stat().st_size <= 0:
        raise ValueError("APK package must be a non-empty regular file.")
    suffix = source.suffix.lower()
    obb_paths: list[Path] = []
    metadata: dict = {}
    if suffix == ".xapk":
        destination = game_cache_root() / "bundles" / (source.stem + "-" + _sha256_file(source)[:12])
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        apk_paths: list[Path] = []
        total = 0
        try:
            with zipfile.ZipFile(source) as archive:
                manifest_name = next((name for name in archive.namelist()
                                      if PurePosixPath(name).name.lower() == "manifest.json"), None)
                manifest = {}
                if manifest_name:
                    raw = archive.read(manifest_name)
                    if len(raw) > 1024 * 1024:
                        raise ValueError("XAPK manifest is unexpectedly large.")
                    manifest = json.loads(raw.decode("utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("XAPK manifest must be a JSON object.")
                metadata = {
                    "package": manifest.get("package_name") or manifest.get("package"),
                    "version_code": manifest.get("version_code") or manifest.get("versionCode"),
                    "version_name": manifest.get("version_name") or manifest.get("versionName"),
                }
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    relative = _safe_archive_member(info.filename)
                    lowered = str(relative).lower()
                    if not (lowered.endswith(".apk") or lowered.endswith(".obb")):
                        continue
                    total += int(info.file_size)
                    if total > MAX_GAME_ARCHIVE_BYTES:
                        raise ValueError("Expanded XAPK content exceeds the 2 GiB safety limit.")
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        raise ValueError("XAPK symbolic links are not supported.")
                    if lowered.endswith(".apk"):
                        target = destination / "apks" / f"{len(apk_paths):03d}-{relative.name}"
                    else:
                        target = destination / "obb" / f"{len(obb_paths):03d}-{relative.name}"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as incoming, target.open("wb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
                    if target.suffix.lower() == ".apk":
                        apk_paths.append(target)
                    else:
                        obb_paths.append(target)
        except (OSError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError) as exc:
            shutil.rmtree(destination, ignore_errors=True)
            raise ValueError(f"Could not unpack XAPK bundle: {exc}") from exc
        if not apk_paths:
            raise ValueError("XAPK archive contains no APK files.")
        if metadata.get("package") and str(metadata["package"]) != PACKAGE:
            raise ValueError(f"XAPK package must be {PACKAGE}.")
        if metadata.get("version_code") is not None:
            try:
                metadata["version_code"] = int(metadata["version_code"])
            except (TypeError, ValueError):
                metadata["version_code"] = None
        if not metadata.get("version_code"):
            metadata.update(_apk_tool_metadata(next((p for p in apk_paths if p.name.lower() == "base.apk"), apk_paths[0])) or {})
        metadata["cache_dir"] = str(destination)
    elif suffix == ".apk":
        apk_paths = [source]
        metadata = _apk_tool_metadata(source) or {}
    else:
        raise ValueError("Select an .apk file or a supported .xapk bundle.")
    if metadata.get("package") and metadata["package"] != PACKAGE:
        raise ValueError(f"APK package must be {PACKAGE}, not {metadata['package']}.")
    return {
        "package": PACKAGE,
        "version_code": int(metadata["version_code"]) if metadata.get("version_code") is not None else None,
        "version_name": metadata.get("version_name"),
        "apk_paths": [str(path.resolve()) for path in apk_paths],
        "obb_paths": [str(path.resolve()) for path in obb_paths],
        "source_file": str(source),
    }


def _install_multiple(serial: str, apk_paths: list[str], obb_paths: list[str] | None = None,
                      expected_version_code: int | None = None) -> dict:
    files = [str(Path(path).resolve(strict=True)) for path in apk_paths]
    if not files or any(Path(path).suffix.lower() != ".apk" for path in files):
        raise ValueError("At least one valid APK file is required.")
    output = _host_adb("-s", serial, "install-multiple", "-r", *files, timeout=600)
    combined = (output.stdout or "") + "\n" + (output.stderr or "")
    if output.returncode or "Success" not in combined:
        raise RuntimeError("ADB split-package installation failed: " + combined[-700:])
    for obb in obb_paths or []:
        path = Path(obb).resolve(strict=True)
        if path.suffix.lower() != ".obb":
            raise ValueError("XAPK OBB entries must use the .obb extension.")
        _host_adb("-s", serial, "shell", "mkdir", "-p", f"/sdcard/Android/obb/{PACKAGE}", timeout=20)
        pushed = _host_adb("-s", serial, "push", str(path), f"/sdcard/Android/obb/{PACKAGE}/{path.name}", timeout=300)
        if pushed.returncode:
            raise RuntimeError("Could not copy the XAPK OBB data: " + (pushed.stderr or pushed.stdout or "")[-400:])
    installed = package_version(serial)
    if installed is None:
        raise RuntimeError(f"APK installation completed but {PACKAGE} was not found afterward.")
    if expected_version_code is not None and installed["version_code"] != int(expected_version_code):
        raise RuntimeError(
            "Android's installed versionCode does not exactly match the verified update package."
        )
    return installed


def extract_local_apk(serial: str | None = None) -> dict:
    targets = list_local_adb_targets()
    if serial:
        targets = [target for target in targets if target["serial"] == str(serial).strip()]
        if not targets:
            raise ValueError("The selected local ADB target is not connected in the device state.")
    candidates = []
    for target in targets:
        version = package_version(target["serial"])
        if version and version.get("apk_paths"):
            candidates.append({**target, **version})
    if not candidates:
        raise FileNotFoundError(f"No connected ADB target has {PACKAGE} installed.")
    source = max(candidates, key=lambda item: int(item["version_code"]))
    version_name = str(source.get("version_name") or "unknown")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", version_name)[:48].strip("-") or "unknown"
    destination = game_cache_root() / f"{int(source['version_code'])}-{safe_name}"
    destination.mkdir(parents=True, exist_ok=True)
    pulled = []
    try:
        for index, remote_path in enumerate(source["apk_paths"]):
            remote = str(remote_path).strip()
            if not remote.startswith("/") or ".." in PurePosixPath(remote).parts:
                raise RuntimeError("ADB returned an unsafe package path.")
            basename = re.sub(r"[^A-Za-z0-9._-]+", "_", PurePosixPath(remote).name) or f"split-{index}.apk"
            if not basename.lower().endswith(".apk"):
                basename += ".apk"
            local = destination / (f"{index:02d}-" + basename)
            result = _host_adb("-s", source["serial"], "pull", remote, str(local), timeout=300)
            if result.returncode or not local.is_file() or local.stat().st_size <= 0:
                raise RuntimeError("Could not pull Ant Legion package file " + remote + ": " + (result.stderr or result.stdout or "")[-250:])
            pulled.append(local)
    except BaseException:
        for path in pulled:
            path.unlink(missing_ok=True)
        raise
    metadata = {
        "package": PACKAGE,
        "version_code": int(source["version_code"]),
        "version_name": source.get("version_name"),
        "source_serial": source["serial"],
        "source_provider": source.get("provider"),
        "extracted_at": int(time.time()),
        "apk_paths": [str(path.resolve()) for path in pulled],
        "obb_paths": [],
        "files": [{"path": str(path.resolve()), "name": path.name,
                   "size": path.stat().st_size, "sha256": _sha256_file(path)} for path in pulled],
    }
    _write_json_atomic(destination / "manifest.json", metadata)
    settings = game_update_settings()
    settings["last_extracted_source_serial"] = source["serial"]
    settings["last_extracted_version_code"] = metadata["version_code"]
    settings["last_extracted_version_name"] = metadata["version_name"]
    settings["last_extracted_path"] = str(destination.resolve())
    _write_json_atomic(game_update_settings_path(), settings)
    return metadata


def _base_game_metadata() -> dict:
    path = runtime_root() / "base" / "antlegion-version.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _remote_update_metadata(settings: dict) -> dict | None:
    url = str(settings.get("update_url") or "").strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("APK_UPDATE_URL must use HTTPS.")
    # A JSON manifest is recommended. It contains versionCode, versionName,
    # an HTTPS APK/XAPK URL and the exact SHA-256 digest to pin before download.
    if parsed.path.lower().endswith(".json"):
        request = urllib.request.Request(url, headers={"User-Agent": "Monkey-Emulator/0.2"})
        with urllib.request.urlopen(request, timeout=30) as response:
            if not str(response.geturl()).lower().startswith("https://"):
                raise ValueError("APK update manifest redirected away from HTTPS.")
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("APK update manifest exceeds the 1 MiB limit.")
        manifest = json.loads(raw.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("APK update manifest must be a JSON object.")
        apk_url = str(manifest.get("url") or manifest.get("apk_url") or "").strip()
        apk_parsed = urlparse(apk_url)
        if apk_parsed.scheme != "https" or not apk_parsed.hostname:
            raise ValueError("APK update manifest must provide an HTTPS APK URL.")
        digest = str(manifest.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("APK update manifest must include a 64-character SHA-256.")
        try:
            code = int(manifest.get("versionCode", manifest.get("version_code")))
        except (TypeError, ValueError):
            raise ValueError("APK update manifest must include an integer versionCode.") from None
        if code < 0:
            raise ValueError("APK update manifest versionCode must be non-negative.")
        package = str(manifest.get("package") or PACKAGE)
        if package != PACKAGE:
            raise ValueError(f"APK update manifest package must be {PACKAGE}.")
        return {"source": "remote", "url": apk_url, "sha256": digest,
                "version_code": code, "version_name": str(manifest.get("versionName") or manifest.get("version_name") or "") or None,
                "package": PACKAGE, "manifest_url": url}
    digest = str(settings.get("update_sha256") or "").strip().lower()
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Direct APK_UPDATE_URL requires APK_UPDATE_SHA256; a pinned JSON manifest is preferred.")
    try:
        code = int(settings.get("update_version_code"))
    except (TypeError, ValueError):
        raise ValueError("Direct APK_UPDATE_URL requires APK_UPDATE_VERSION_CODE.")
    return {"source": "remote", "url": url, "sha256": digest,
            "version_code": code, "version_name": settings.get("update_version_name"),
            "package": PACKAGE}


def _download_remote_update(metadata: dict) -> dict:
    url = str(metadata["url"])
    if not url.lower().startswith("https://"):
        raise ValueError("APK update downloads require HTTPS.")
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix not in {".apk", ".xapk"}:
        raise ValueError("APK update URL must end in .apk or .xapk.")
    destination = game_cache_root() / "remote" / f"{int(metadata['version_code'])}{suffix}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "Monkey-Emulator/0.2"})
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=45) as response, destination.open("wb") as output:
            if not str(response.geturl()).lower().startswith("https://"):
                raise ValueError("APK update download redirected away from HTTPS.")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_GAME_ARCHIVE_BYTES:
                    raise ValueError("APK update exceeds the 2 GiB safety limit.")
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != str(metadata["sha256"]).lower():
            raise ValueError("APK update SHA-256 does not match the configured manifest.")
        package = _prepare_apk_bundle(destination)
        if package.get("package") != PACKAGE:
            raise ValueError(f"Downloaded package must be {PACKAGE}.")
        if package.get("version_code") is not None and int(package["version_code"]) != int(metadata["version_code"]):
            raise ValueError("Downloaded APK versionCode does not match the update manifest.")
        package.update(version_code=int(metadata["version_code"]),
                       version_name=metadata.get("version_name") or package.get("version_name"),
                       source="remote", sha256=digest.hexdigest())
        return package
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def check_game_update(source_serial: str | None = None) -> dict:
    settings = game_update_settings()
    selected_serial = str(source_serial or settings.get("source_serial") or "").strip() or None
    local_targets = list_local_adb_targets()
    if selected_serial:
        selected = [item for item in local_targets if item["serial"] == selected_serial]
        # A remembered source can be temporarily offline. Fall back to every
        # attached ADB target so a different updated local emulator is not missed.
        if selected:
            local_targets = selected
    local_versions = []
    for target in local_targets:
        version = package_version(target["serial"])
        if version:
            local_versions.append({**target, **version})
    local_candidate = max(local_versions, key=lambda item: int(item["version_code"])) if local_versions else None
    remote_candidate = _remote_update_metadata(settings)
    candidate = local_candidate
    if remote_candidate and (candidate is None or int(remote_candidate["version_code"]) > int(candidate["version_code"])):
        candidate = remote_candidate

    base = _base_game_metadata()
    installed = []
    if base.get("version_code") is not None:
        installed.append({"target": "shared-base-image", "version_code": int(base["version_code"]),
                          "version_name": base.get("version_name"), "running": False})
    for item in list_instances():
        version_code = item.get("ant_legion_version_code")
        version_name = item.get("ant_legion_version_name")
        if item.get("running"):
            live = package_version(_adb_serial(item))
            if live:
                version_code, version_name = live["version_code"], live.get("version_name")
        installed.append({"target": item.get("name") or item["id"], "instance_id": item["id"],
                          "version_code": version_code, "version_name": version_name,
                          "running": bool(item.get("running"))})
    current_codes = [int(item["version_code"]) for item in installed if item.get("version_code") is not None]
    candidate_code = int(candidate["version_code"]) if candidate else None
    update_available = bool(candidate and (not current_codes or candidate_code > max(current_codes)))
    return {
        "package": PACKAGE,
        "auto_update_enabled": bool(settings.get("auto_update_enabled")),
        "source_devices": local_versions,
        "source": ({key: candidate.get(key) for key in ("source", "serial", "provider", "version_code", "version_name", "url", "manifest_url")} if candidate else None),
        "current_version": ({"version_code": max(current_codes), "version_name": next((item.get("version_name") for item in installed if item.get("version_code") == max(current_codes)), None)} if current_codes else None),
        "installed_targets": installed,
        "update_available": update_available,
        "update_status": "UPDATE AVAILABLE" if update_available else ("UP TO DATE" if candidate else "SOURCE NOT FOUND"),
        "checked_at": int(time.time()),
        "message": (
            f"Ant Legion {candidate.get('version_name') or 'version'} (code {candidate_code}) is newer than the newest installed target."
            if update_available else
            "No newer verified Ant Legion package was found. Configure a connected local ADB source or a pinned HTTPS update manifest."
        ),
    }


def _allocate_update_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _create_base_update_instance(temp_base: Path) -> dict:
    root = runtime_root() / "instances"
    root.mkdir(parents=True, exist_ok=True)
    instance_id = "antlegion-base-update-" + uuid.uuid4().hex[:10]
    folder = root / instance_id
    folder.mkdir(mode=0o700)
    overlay = folder / "ant-legion.qcow2"
    adb_port = _allocate_update_port()
    existing_ports = {int(item.get("adb_port")) for item in list_instances() if item.get("adb_port") is not None}
    if adb_port in existing_ports:
        shutil.rmtree(folder, ignore_errors=True)
        return _create_base_update_instance(temp_base)
    try:
        _run([qemu_img_binary(), "create", "-f", "qcow2", "-F", "qcow2", "-b", str(temp_base), str(overlay)], 180)
        item = {
            "id": instance_id, "name": "Ant Legion Shared Base Updater",
            "disk": str(overlay), "adb_port": adb_port, "vnc_port": None,
            "display_mode": "none", "created_at": int(time.time()),
            "boot_verified": False, "game_foreground_verified": False,
            "runtime_verified": False, "temporary_update_guest": True,
        }
        _write_record(item)
        return item
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _install_version_on_instance(item: dict, package: dict, *,
                                restore_running: bool | None = None,
                                restore_foreground: bool | None = None) -> dict:
    instance_id = str(item["id"])
    current = _find(instance_id)
    desired_running = bool(current.get("running")) if restore_running is None else bool(restore_running)
    was_foreground = bool(current.get("game_foreground_verified")) if restore_foreground is None else bool(restore_foreground)

    # apply_game_update stops every guest before the shared base is swapped.
    # Do not infer "should remain running" to mean it is still running now:
    # boot a stopped overlay before installing, then restore its previous state.
    if current.get("running"):
        boot = wait_for_boot(instance_id, timeout=120)
    else:
        boot = start(instance_id, 300, False)
    if not boot.get("boot_verified"):
        raise RuntimeError(f"Android guest {instance_id} could not verify boot before update.")

    serial = _adb_serial(current)
    if package_version(serial):
        _host_adb("-s", serial, "shell", "am", "force-stop", PACKAGE, timeout=20)
    installed = _install_multiple(serial, package["apk_paths"], package.get("obb_paths"),
                                  expected_version_code=package.get("version_code"))
    current = _find(instance_id)
    current.update(
        running=True,
        ant_legion_installed=True,
        ant_legion_package=PACKAGE,
        ant_legion_version_code=installed["version_code"],
        ant_legion_version_name=installed.get("version_name") or package.get("version_name"),
        ant_legion_updated_at=int(time.time()),
        game_foreground_verified=False,
        runtime_verified=False,
    )
    _write_record(current)

    if desired_running:
        game = launch_ant_legion(instance_id) if was_foreground else {
            "launched": False, "reason": "previously_running_in_background"
        }
        return {"instance_id": instance_id, "updated": True, "version_code": installed["version_code"],
                "version_name": installed.get("version_name"), "restored_running": True, "game": game}

    stop(instance_id)
    return {"instance_id": instance_id, "updated": True, "version_code": installed["version_code"],
            "version_name": installed.get("version_name"), "restored_running": False}


def _apply_game_update_unlocked(package: dict) -> dict:
    apk_paths = [str(Path(path).resolve(strict=True)) for path in package.get("apk_paths", [])]
    obb_paths = [str(Path(path).resolve(strict=True)) for path in package.get("obb_paths", [])]
    if not apk_paths:
        raise ValueError("No extracted APK files are available to install.")
    if package.get("package") not in (None, PACKAGE):
        raise ValueError(f"Only {PACKAGE} can be installed by the Ant Legion updater.")
    version_code = int(package["version_code"]) if package.get("version_code") is not None else None
    if version_code is None or version_code < 0:
        raise ValueError("A verified non-negative versionCode is required before applying an update.")
    base = verify_base()
    instances = [item for item in list_instances() if not item.get("temporary_update_guest")]
    original = {item["id"]: {"running": bool(item.get("running")),
                             "foreground": bool(item.get("game_foreground_verified"))} for item in instances}
    stopped = []
    temp_base = base.with_name(base.stem + ".update-tmp.qcow2")
    updater = None
    backup = None
    committed = False
    instance_results = []
    instance_errors = []
    try:
        for item in instances:
            if original[item["id"]]["running"]:
                stop(item["id"])
                stopped.append(item["id"])
        # Each writable instance overlay is backed up before patching the shared
        # base. This is in addition to the transactional shared-base rollback.
        for item in instances:
            snapshot_instance(item["id"], "auto-pre-update")
        temp_base.unlink(missing_ok=True)
        _run([qemu_img_binary(), "convert", "-p", "-O", "qcow2", str(base), str(temp_base)], 3600)
        if not temp_base.is_file() or temp_base.stat().st_size < 1024 * 1024:
            raise RuntimeError("Could not prepare an isolated candidate copy of the shared Android base image.")
        updater = _create_base_update_instance(temp_base)
        boot = start(updater["id"], 360, False)
        if not boot.get("boot_verified"):
            raise RuntimeError("The isolated shared-base updater guest did not pass Android boot verification.")
        serial = _adb_serial(updater)
        installed = _install_multiple(serial, apk_paths, obb_paths, expected_version_code=version_code)
        stop(updater["id"])
        _run([qemu_img_binary(), "commit", "-p", updater["disk"]], 1800)
        _run([qemu_img_binary(), "check", str(temp_base)], 900)
        digest = _sha256_file(temp_base)
        GuestImage(temp_base, digest, "x86_64", "qcow2").verify()
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup = base.with_name(base.stem + ".pre-update-" + stamp + "-" + uuid.uuid4().hex[:6] + base.suffix)
        checksum = runtime_root() / "base" / "base-android-antlegion.qcow2.sha256"
        version_path = runtime_root() / "base" / "antlegion-version.json"
        previous_checksum = checksum.read_bytes() if checksum.is_file() else None
        previous_version = version_path.read_bytes() if version_path.is_file() else None
        previous_env_digest = os.environ.get("MONKEY_EMULATOR_BASE_SHA256")
        os.replace(base, backup)
        try:
            os.replace(temp_base, base)
            _write_json_atomic(version_path, {
                "package": PACKAGE, "version_code": installed["version_code"],
                "version_name": installed.get("version_name") or package.get("version_name"),
                "updated_at": int(time.time()), "source": package.get("source") or "local-adb",
                "base_sha256": digest,
            })
            checksum.parent.mkdir(parents=True, exist_ok=True)
            checksum_tmp = checksum.with_name(checksum.name + ".tmp")
            checksum_tmp.write_text(digest + "\n", encoding="ascii")
            checksum_tmp.replace(checksum)
            os.environ["MONKEY_EMULATOR_BASE_SHA256"] = digest
            committed = True
        except BaseException:
            base.unlink(missing_ok=True)
            if backup.is_file():
                os.replace(backup, base)
            for path, old_content in ((checksum, previous_checksum), (version_path, previous_version)):
                if old_content is None:
                    path.unlink(missing_ok=True)
                else:
                    temporary = path.with_name(path.name + ".rollback.tmp")
                    temporary.write_bytes(old_content)
                    temporary.replace(path)
            if previous_env_digest is None:
                os.environ.pop("MONKEY_EMULATOR_BASE_SHA256", None)
            else:
                os.environ["MONKEY_EMULATOR_BASE_SHA256"] = previous_env_digest
            backup = None
            raise
        # Existing overlays retain their app data. Reinstall -r upgrades the
        # package in-place; no pm clear, uninstall, or factory reset is issued.
        for item in instances:
            try:
                instance_results.append(_install_version_on_instance(item, {
                    **package, "apk_paths": apk_paths, "obb_paths": obb_paths,
                    "version_code": installed["version_code"],
                    "version_name": installed.get("version_name") or package.get("version_name"),
                }, restore_running=original[item["id"]]["running"],
                   restore_foreground=original[item["id"]]["foreground"]))
            except Exception as exc:
                restore_error = None
                try:
                    current = _find(item["id"])
                    desired_running = original[item["id"]]["running"]
                    if desired_running and not current.get("running"):
                        start(item["id"], 300, False)
                        current = _find(item["id"])
                    elif not desired_running and current.get("running"):
                        stop(item["id"])
                        current = _find(item["id"])
                    if desired_running and original[item["id"]]["foreground"] and current.get("running"):
                        launch_ant_legion(item["id"])
                except Exception as restore_exc:
                    restore_error = str(restore_exc)[:240]
                instance_errors.append({
                    "instance_id": item["id"], "error": str(exc)[:400],
                    "restore_error": restore_error,
                })
        return {
            "success": True, "package": PACKAGE,
            "version_code": installed["version_code"],
            "version_name": installed.get("version_name") or package.get("version_name"),
            "shared_base_updated": True, "base_sha256": digest,
            "rollback_backup": str(backup) if backup else None,
            "instances": instance_results, "instance_errors": instance_errors,
            "login_data_policy": "adb install-multiple -r only; no uninstall or pm clear",
        }
    finally:
        if updater is not None:
            try:
                current = _find(updater["id"])
                if current.get("running"):
                    stop(updater["id"])
            except Exception:
                pass
            shutil.rmtree(Path(updater["disk"]).parent, ignore_errors=True)
        temp_base.unlink(missing_ok=True)
        # If the base was not committed, put all guests back into their prior
        # running state. After commit, per-instance upgrade handled this state.
        if not committed:
            for item in instances:
                if original[item["id"]]["running"]:
                    try:
                        current = _find(item["id"])
                        if not current.get("running"):
                            start(item["id"], 300, False)
                            if original[item["id"]]["foreground"]:
                                launch_ant_legion(item["id"])
                    except Exception:
                        pass
                else:
                    try:
                        current = _find(item["id"])
                        if current.get("running"):
                            stop(item["id"])
                    except Exception:
                        pass


def sync_game_update(*, auto_update_enabled=None, source_serial=None, update_url=None,
                     update_sha256=None, update_version_code=None,
                     update_version_name=None, apply=False,
                     vision_update_required=False) -> dict:
    settings = game_update_settings()
    if any(value is not None for value in (
        auto_update_enabled, source_serial, update_url, update_sha256,
        update_version_code, update_version_name,
    )):
        settings = save_game_update_settings(
            auto_update_enabled=auto_update_enabled, source_serial=source_serial,
            update_url=update_url, update_sha256=update_sha256,
            update_version_code=update_version_code, update_version_name=update_version_name,
        )
    enabled = bool(settings.get("auto_update_enabled"))
    if not enabled and not apply and not vision_update_required:
        return {"success": True, "auto_update_enabled": False, "skipped": True,
                "message": "Auto-update is disabled; no package scan or install was run."}
    report = check_game_update(source_serial=source_serial)
    settings = game_update_settings()
    settings["last_checked_at"] = report["checked_at"]
    settings["last_check_report"] = {
        "update_status": report.get("update_status"),
        "update_available": bool(report.get("update_available")),
        "current_version": report.get("current_version"),
        "source": report.get("source"),
        "checked_at": report.get("checked_at"),
    }
    _write_json_atomic(game_update_settings_path(), settings)
    candidate = report.get("source")
    # Vision 5.0 is an additional signal to check the trusted source, never
    # permission to reinstall an equal/older build over the installed game.
    should_apply = bool(apply or enabled or vision_update_required) and bool(candidate) and bool(
        report.get("update_available")
    )
    if not should_apply:
        # The latest check report was persisted above; do not write it twice.
        return {"success": True, **report, "applied": False,
                "vision_update_required": bool(vision_update_required)}
    if candidate.get("source") == "remote":
        package = _download_remote_update(_remote_update_metadata(settings))
    else:
        package = extract_local_apk(candidate.get("serial"))
    applied = apply_game_update(package)
    settings = game_update_settings()
    settings["last_updated_at"] = int(time.time())
    settings["last_update_result"] = {
        "version_code": applied.get("version_code"),
        "version_name": applied.get("version_name"),
        "shared_base_updated": applied.get("shared_base_updated"),
    }
    _write_json_atomic(game_update_settings_path(), settings)
    return {"success": True, **report, "applied": True, "update": applied,
            "vision_update_required": bool(vision_update_required)}


def apply_game_update(package: dict) -> dict:
    """Apply exactly one transactional Ant Legion update at a time in this host process."""
    if not _GAME_UPDATE_LOCK.acquire(blocking=False):
        raise RuntimeError("An Ant Legion game update is already in progress.")
    try:
        with _game_update_process_lock():
            return _apply_game_update_unlocked(package)
    finally:
        _GAME_UPDATE_LOCK.release()


def install_apk(instance_id: str, apk: str) -> dict:
    item = _find(instance_id)
    bundle = _prepare_apk_bundle(apk)
    serial = _adb_serial(item)
    _host_adb("connect", serial, timeout=15)
    installed = _install_multiple(serial, bundle["apk_paths"], bundle.get("obb_paths"),
                                  expected_version_code=bundle.get("version_code"))
    item.update(
        ant_legion_installed=True, ant_legion_package=PACKAGE,
        ant_legion_version_code=installed["version_code"],
        ant_legion_version_name=installed.get("version_name") or bundle.get("version_name"),
        game_foreground_verified=False, runtime_verified=False,
    )
    _write_record(item)
    return {"id": instance_id, "installed": Path(apk).name, "package": PACKAGE,
            "version_code": installed["version_code"], "version_name": installed.get("version_name"),
            "split_apk_count": len(bundle["apk_paths"]), "obb_count": len(bundle.get("obb_paths") or [])}




# ---- Monkey MultiPlayer instance organization, resource policies and backups ----

def _multiplayer_config_path() -> Path:
    return runtime_root() / "multiplayer.json"


def multiplayer_settings() -> dict:
    path = _multiplayer_config_path()
    defaults = {"groups": ["Mains", "New Farms", "Events"], "remember_window": True,
                "window_geometry": "1150x760+80+80", "sort_by": "name"}
    if not path.is_file():
        return defaults
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            groups = saved.get("groups")
            if isinstance(groups, list):
                defaults["groups"] = list(dict.fromkeys(
                    str(x).strip() for x in groups if str(x).strip()
                )) or ["Mains"]
            defaults.update({k: v for k, v in saved.items() if k != "groups"})
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def _save_multiplayer_settings(settings: dict) -> dict:
    path = _multiplayer_config_path()
    _write_json_atomic(path, settings)
    return settings


def create_group(name: str) -> dict:
    value = str(name or "").strip()
    if not value or len(value) > 32 or any(ord(ch) < 32 for ch in value):
        raise ValueError("Group names must contain 1–32 printable characters.")
    settings = multiplayer_settings()
    if value.casefold() not in {x.casefold() for x in settings["groups"]}:
        settings["groups"].append(value)
        _save_multiplayer_settings(settings)
    return {"success": True, "group": value, "groups": settings["groups"]}


def set_instance_group(instance_id: str, group: str) -> dict:
    value = str(group or "").strip()
    settings = multiplayer_settings()
    if value not in settings["groups"]:
        raise ValueError("Create the instance group before assigning it.")
    item = _find(instance_id)
    item["group"] = value
    _write_record(item)
    return {"success": True, "id": instance_id, "group": value}


def _process_metrics(pid: int | None, started_at: int | None = None) -> dict:
    if not pid:
        return {"ram_mb": None, "cpu_percent": None}
    try:
        import psutil
        proc = psutil.Process(pid)
        cpu_times = proc.cpu_times()
        elapsed = max(1.0, time.time() - float(started_at or time.time()))
        cpu_seconds = float(cpu_times.user) + float(cpu_times.system)
        return {"ram_mb": round(proc.memory_info().rss / (1024 * 1024), 1),
                "cpu_percent": round(cpu_seconds / elapsed / max(1, os.cpu_count() or 1) * 100, 1)}
    except Exception:
        pass
    if _host_system() == "Linux":
        ram_mb = None
        cpu_percent = None
        try:
            status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
            match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB$", status)
            if match:
                ram_mb = round(int(match.group(1)) / 1024, 1)
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
            fields = stat[stat.rfind(")") + 2:].split()
            ticks = int(fields[11]) + int(fields[12])
            start_ticks = int(fields[19])
            hz = int(os.sysconf("SC_CLK_TCK"))
            boot_line = next(line for line in Path("/proc/stat").read_text(encoding="ascii").splitlines()
                             if line.startswith("btime "))
            boot_time = int(boot_line.split()[1])
            elapsed = max(1.0, time.time() - (boot_time + start_ticks / hz))
            cpu_seconds = ticks / hz
            cpu_percent = round(cpu_seconds / elapsed / max(1, os.cpu_count() or 1) * 100, 1)
        except (OSError, ValueError, IndexError, StopIteration, AttributeError):
            pass
        return {"ram_mb": ram_mb, "cpu_percent": cpu_percent}
    if _host_system() == "Windows":
        ram_mb = None
        cpu_percent = None
        try:
            result = _run_hidden(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                    capture_output=True, text=True, timeout=5, check=False)
            match = re.search(r'"([\d,]+) K"', result.stdout or "")
            if match:
                ram_mb = round(int(match.group(1).replace(",", "")) / 1024, 1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            started = float(started_at or time.time())
            query = ("$p=Get-Process -Id " + str(int(pid)) +
                     " -ErrorAction Stop; [Console]::Write($p.CPU)")
            result = _run_hidden(["powershell.exe", "-NoProfile", "-Command", query],
                                    capture_output=True, text=True, timeout=5, check=False)
            elapsed = max(1.0, time.time() - started)
            if result.returncode == 0:
                cpu_seconds = float((result.stdout or "").strip())
                cpu_percent = round(cpu_seconds / elapsed / max(1, os.cpu_count() or 1) * 100, 1)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return {"ram_mb": ram_mb, "cpu_percent": cpu_percent}
    return {"ram_mb": None, "cpu_percent": None}


def update_instance_settings(instance_id: str, *, eco_mode=None, eco_fps=None,
                             mute_android_system=None, remember_window=None,
                             window_geometry=None, display_mode=None) -> dict:
    item = _find(instance_id)
    if eco_mode is not None:
        if type(eco_mode) is not bool:
            raise ValueError("eco_mode must be a boolean.")
        item["eco_mode"] = eco_mode
    if eco_fps is not None:
        fps = int(eco_fps)
        if not 10 <= fps <= TARGET_FPS:
            raise ValueError(f"Eco FPS must be between 10 and {TARGET_FPS}.")
        item["eco_fps"] = fps
    if mute_android_system is not None:
        if type(mute_android_system) is not bool:
            raise ValueError("mute_android_system must be a boolean.")
        item["mute_android_system"] = mute_android_system
    if remember_window is not None:
        if type(remember_window) is not bool:
            raise ValueError("remember_window must be a boolean.")
        item["remember_window"] = remember_window
    if window_geometry is not None:
        value = str(window_geometry).strip()
        if len(value) > 64 or not re.fullmatch(r"\d{3,4}x\d{3,4}(?:[+-]\d{1,5}){0,2}", value):
            raise ValueError("Window geometry is invalid.")
        item["window_geometry"] = value
    if display_mode is not None:
        if display_mode not in {"auto", "gtk", "sdl", "vnc", "none"}:
            raise ValueError("Unsupported display mode.")
        item["display_mode"] = display_mode
    _write_record(item)
    applied = bool(item.get("running") and item.get("boot_verified"))
    if applied:
        _apply_instance_android_settings(item)
    return {"success": True, "id": instance_id, "settings": {
        "eco_mode": bool(item.get("eco_mode")), "eco_fps": int(item.get("eco_fps", 15)),
        "mute_android_system": bool(item.get("mute_android_system", True)),
        "remember_window": bool(item.get("remember_window", True)),
        "window_geometry": item.get("window_geometry"), "display_mode": item.get("display_mode", "auto")
    }, "applied_to_running_guest": applied}


def instance_snapshots(instance_id: str) -> list[dict]:
    item = _find(instance_id)
    folder = Path(item["disk"]).parent / ".snapshots"
    result = []
    if folder.is_dir():
        for path in sorted(folder.glob("*.qcow2"), key=lambda p: p.stat().st_mtime, reverse=True):
            result.append({"id": path.stem, "path": str(path), "size_bytes": path.stat().st_size,
                           "created_at": int(path.stat().st_mtime)})
    return result


def snapshot_instance(instance_id: str, label: str = "manual") -> dict:
    item = _find(instance_id)
    if item.get("running"):
        raise RuntimeError("Stop the instance before creating a consistent snapshot backup.")
    disk = Path(item["disk"]).resolve(strict=True)
    if not disk.is_file():
        raise FileNotFoundError("Instance disk is missing.")
    folder = disk.parent / ".snapshots"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "-", str(label or "manual")).strip("-")[:24] or "manual"
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = folder / f"{safe_label}-{stamp}-{uuid.uuid4().hex[:6]}.qcow2"
    try:
        _run([qemu_img_binary(), "convert", "-p", "-O", "qcow2", str(disk), str(backup)], 3600)
        _run([qemu_img_binary(), "check", str(backup)], 900)
        if not backup.is_file() or backup.stat().st_size < 1024 * 1024:
            raise RuntimeError("Snapshot backup is incomplete.")
        return {"success": True, "id": backup.stem, "path": str(backup),
                "size_bytes": backup.stat().st_size, "automatic": safe_label.startswith("auto")}
    except BaseException:
        backup.unlink(missing_ok=True)
        raise


def restore_instance_snapshot(instance_id: str, snapshot_id: str) -> dict:
    item = _find(instance_id)
    if item.get("running"):
        raise RuntimeError("Stop the instance before restoring a snapshot.")
    folder = Path(item["disk"]).parent / ".snapshots"
    candidate = (folder / (str(snapshot_id) + ".qcow2")).resolve()
    if candidate.parent != folder.resolve() or not candidate.is_file():
        raise FileNotFoundError("Snapshot was not found for this instance.")
    safety = snapshot_instance(instance_id, "pre-restore")
    disk = Path(item["disk"])
    temporary = disk.with_name(disk.name + ".restore-tmp.qcow2")
    try:
        _run([qemu_img_binary(), "convert", "-p", "-O", "qcow2", str(candidate), str(temporary)], 3600)
        _run([qemu_img_binary(), "check", str(temporary)], 900)
        os.replace(temporary, disk)
        return {"success": True, "id": instance_id, "restored_snapshot": candidate.stem,
                "safety_backup": safety["path"]}
    finally:
        temporary.unlink(missing_ok=True)


def instance_manager_status() -> dict:
    settings = multiplayer_settings()
    rows = status().get("instances") or []
    return {"groups": settings["groups"], "instances": rows, "settings": settings,
            "counts": {"total": len(rows),
                       "running": sum(bool(x.get("running")) for x in rows),
                       "stopped": sum(not x.get("running") for x in rows),
                       "boot_verified": sum(bool(x.get("running") and x.get("boot_verified")) for x in rows),
                       "active": sum(bool(x.get("running") and x.get("runtime_verified")
                                          and x.get("game_foreground_verified")) for x in rows),
                       "missing_disk": missing_disk_count()}}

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
                        game_foreground_verified=False, runtime_verified=False,
                        state_label="Stopped", can_launch=True,
                        launch_reason="Ready to start this managed nest.",
                        can_delete=True,
                        delete_reason="Stopped managed nest can be deleted.")
        else:
            serial = _adb_serial(item)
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
                item["state_label"] = (
                    "Ant Legion Active" if item.get("runtime_verified")
                    else "Android Ready — game not verified" if boot_ok
                    else "Running — boot not verified"
                )
                item.update(can_launch=True, can_delete=False,
                            launch_reason="Already running — Open brings Ant Legion forward.",
                            delete_reason="Stop this nest before deleting it.")
            except (OSError, subprocess.TimeoutExpired):
                item.update(boot_verified=False, ant_legion_installed=False,
                            game_foreground_verified=False, runtime_verified=False,
                            state_label="Running — boot not verified",
                            can_launch=True, can_delete=False,
                            launch_reason="Already running — Open brings Ant Legion forward.",
                            delete_reason="Stop this nest before deleting it.")
        instances.append(item)
    runtime_verified = any(x.get("running") and x.get("boot_verified") and x.get("ant_legion_installed") and x.get("game_foreground_verified") and x.get("runtime_verified") for x in instances)
    ant_legion_installed = any(x.get("ant_legion_installed") for x in instances)
    prerequisites = bool(qemu and qimg and adb and base_ok)
    return {
        "product": "Monkey Emulator / Ant Legion", "package": PACKAGE,
        "resolution": [WIDTH, HEIGHT], "density_dpi": DPI, "memory_mb": MEMORY_MB,
        "vcpus": VCPUS, "target_fps": TARGET_FPS, "profile": dict(LEAN_PROFILE),
        "counts": {"total": len(instances),
                   "running": sum(bool(x.get("running")) for x in instances),
                   "stopped": sum(not x.get("running") for x in instances),
                   "missing_disk": missing_disk_count()}, "qemu": qemu, "qemu_img": qimg, "adb": adb,
        "base_image_verified": base_ok, "base_image": str(base) if base else None,
        "base_image_error": reason, "accelerator": host_accelerator()[0],
        "accelerator_hardware": host_accelerator()[1],
        "display_modes": ["gtk", "sdl", "vnc", "none"], "instances": instances,
        "guest_boot_verified": any(x.get("running") and x.get("boot_verified") for x in instances),
        "ant_legion_installed": ant_legion_installed,
        "ant_legion_version": _base_game_metadata(),
        "ant_legion_update_settings": game_update_settings(),
        "ant_legion_foreground_verified": runtime_verified,
        "runtime_verified": runtime_verified,
        "instance_controls_enabled": prerequisites,
        "browser_bridge_ready": False,
        "browser_bridge_note": "The emulator CLI does not expose an authenticated browser bridge; MonkeyBot Local Agent supplies that HTTP bridge.",
        "note": "Runtime verification requires a running guest, ADB boot completion, package-manager readiness and com.global.antgame confirmed in the foreground."
    }
