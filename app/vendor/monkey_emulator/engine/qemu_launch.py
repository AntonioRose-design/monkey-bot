"""Experimental x86-64 guest launch configuration; not a verified Android runtime."""
from pathlib import Path


def launch_command(qemu: str, disk: Path, *, memory_mb: int = 1536,
                   cores: int = 1, adb_port: int = 5555,
                   accelerated: bool = True) -> list[str]:
    if not 512 <= memory_mb <= 65536 or not 1 <= cores <= 64:
        raise ValueError('Invalid guest resource allocation')
    if not 1024 <= adb_port <= 65535:
        raise ValueError('Invalid ADB port')
    path = Path(disk).resolve(strict=True)
    if not path.is_file() or ',' in str(path):
        raise ValueError('Invalid instance disk path')
    return [qemu, '-machine', 'q35', '-accel', 'kvm' if accelerated else 'tcg',
            '-m', str(memory_mb), '-smp', str(cores),
            '-drive', f'file={path},format=qcow2,if=virtio',
            '-netdev', f'user,id=net0,hostfwd=tcp:127.0.0.1:{adb_port}-:5555',
            '-device', 'virtio-net-pci,netdev=net0', '-display', 'none',
            '-monitor', 'none', '-serial', 'stdio']

# Requires a bootable x86-64 guest disk with compatible firmware, drivers,
# and guest-side TCP ADB configured. Port forwarding alone does not enable ADB.
