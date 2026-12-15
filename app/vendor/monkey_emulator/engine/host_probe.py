"""Detect prerequisites without installing software or modifying the host."""
import json
import os
import platform
import shutil


def probe():
    machine = platform.machine().lower()
    qemu_name = {'x86_64': 'qemu-system-x86_64', 'amd64': 'qemu-system-x86_64', 'aarch64': 'qemu-system-aarch64', 'arm64': 'qemu-system-aarch64'}.get(machine)
    return {
        'system': platform.system(),
        'architecture': machine,
        'qemu': shutil.which(qemu_name) if qemu_name else None,
        'adb': shutil.which('adb'),
        'kvm_accessible': os.path.exists('/dev/kvm') and os.access('/dev/kvm', os.R_OK | os.W_OK),
        'guest_boot_verified': False,
    }


if __name__ == '__main__':
    print(json.dumps(probe(), indent=2))
