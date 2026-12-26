"""Lean x86-64 guest launch configuration (1.5 GiB, 2 vCPU, WHPX/KVM)."""
import os
import sys
from pathlib import Path

MEMORY_MB, CORES = 1536, 2

# Single CPU model for every MonkeyEmu QEMU argv (installer, guest, probe).
#
# Live 2026-12-26: with no -cpu flag, WHPX exposed the host Intel PMU/perf
# counters to the Android-x86 4.19 kernel, which panicked in
# intel_pmu_init (invalid opcode) before the installer dialog. TCG reached
# the dialog, so the model must stay TCG-safe too.
#
# - ``qemu64`` is the WHPX-compatible named model: upstream QEMU on Windows
#   does not offer ``host``/host-passthrough under WHPX, and ``host`` is
#   invalid under TCG, so host/max would break one path or the other.
# - ``pmu=off`` keeps the architectural PMU out of the guest CPUID on
#   accelerators that honour it. WHPX may still expose CPUID leaf 0xA on
#   some QEMU builds, so the installer kernel cmdline also carries
#   clearcpuid=107 (X86_FEATURE_ARCH_PERFMON, 3*32+11) as a second belt;
#   see unattended_install.build_installer_command.
CPU_MODEL = "qemu64,pmu=off"


def cpu_args() -> list[str]:
    """Exactly one ``-cpu`` pair, identical for WHPX, KVM and TCG."""
    return ["-cpu", CPU_MODEL]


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
    return [qemu, "-machine", "q35", "-accel", accel, *cpu_args(),
            "-m", str(memory_mb), "-smp", str(cores),
            "-drive", f"file={path},format=qcow2,if=virtio",
            "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{adb_port}-:5555",
            "-device", "virtio-net-pci,netdev=net0", "-display", "none",
            "-monitor", "none", "-serial", "stdio"]

# Requires a bootable x86-64 guest disk with compatible firmware, drivers,
# and guest-side TCP ADB configured. Port forwarding alone does not enable ADB.
