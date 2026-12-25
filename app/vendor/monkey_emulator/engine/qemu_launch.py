"""Lean x86-64 guest launch configuration (1.5 GiB, 2 vCPU, WHPX/KVM)."""
import os
import sys
from pathlib import Path

MEMORY_MB, CORES = 1536, 2


def select_accelerator(accelerated: bool = True) -> str:
    if not accelerated:
        return "tcg"
    if os.name == "nt":
        return "whpx"
    if sys.platform.startswith("linux"):
        return "kvm"
    return "tcg"


def launch_command(qemu: str, disk: Path, *, memory_mb: int = MEMORY_MB,
                   cores: int = CORES, adb_port: int = 16555,
                   accelerated: bool = True,
                   accelerator: str | None = None) -> list[str]:
    if not 512 <= memory_mb <= MEMORY_MB or not 1 <= cores <= CORES:
        raise ValueError("Lean profile caps guests at 1536 MB RAM and 2 vCPUs")
    if not 1024 <= adb_port <= 65535:
        raise ValueError("Invalid ADB port")
    accel = accelerator or select_accelerator(accelerated)
    if accel not in {"whpx", "kvm", "tcg"}:
        raise ValueError("Invalid QEMU accelerator")
    path = Path(disk).resolve(strict=True)
    if not path.is_file() or "," in str(path):
        raise ValueError("Invalid instance disk path")
    return [qemu, "-machine", "q35", "-accel", accel,
            "-m", str(memory_mb), "-smp", str(cores),
            "-drive", f"file={path},format=qcow2,if=virtio",
            "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{adb_port}-:5555",
            "-device", "virtio-net-pci,netdev=net0", "-display", "none",
            "-monitor", "none", "-serial", "stdio"]

# Requires a bootable x86-64 guest disk with compatible firmware, drivers,
# and guest-side TCP ADB configured. Port forwarding alone does not enable ADB.
