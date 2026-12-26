"""Experimental installer for a separately obtained Android-x86 ISO."""
from pathlib import Path
import subprocess


def prepare_disk(qemu_img, disk, size_gib=8):
    disk = Path(disk).resolve()
    if not 4 <= size_gib <= 8:
        raise ValueError("Invalid virtual disk capacity")
    disk.parent.mkdir(parents=True, exist_ok=True)
    with disk.open("xb"):
        pass
    try:
        subprocess.run([qemu_img, "create", "-f", "qcow2", str(disk),
                        f"{size_gib}G"], check=True, timeout=60)
    except BaseException:
        disk.unlink(missing_ok=True)
        raise
    return disk


def installer_command(qemu, iso, disk, memory_mb=1536, accelerated=True, accelerator=None):
    iso = Path(iso).resolve(strict=True)
    disk = Path(disk).resolve(strict=True)
    if not iso.is_file() or iso.suffix.lower() != ".iso":
        raise ValueError("Expected an Android installation ISO")
    if not disk.is_file() or disk == iso or "," in str(disk):
        raise ValueError("Expected a separate virtual disk")
    if not 1024 <= memory_mb <= 1536:
        raise ValueError("Lean installer range is 1024–1536 MB")
    from engine.qemu_launch import cpu_args, select_accelerator
    accel = accelerator or select_accelerator(accelerated)
    if accel not in {"whpx", "kvm", "tcg"}:
        raise ValueError("Invalid QEMU accelerator")
    return [qemu, "-machine", "q35", "-accel", accel, *cpu_args(),
            "-m", str(memory_mb), "-smp", "2", "-cdrom", str(iso),
            "-drive", f"file={disk},format=qcow2,if=virtio",
            "-boot", "order=d", "-device", "virtio-vga",
            "-display", "gtk", "-nic", "user,model=virtio-net-pci"]
