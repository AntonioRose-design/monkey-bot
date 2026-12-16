"""Detect prerequisites without installing software or modifying the host."""
import json
import os
import platform
import shutil
import sys


def _host_info():
    if os.name == "nt":
        machine = (os.environ.get("PROCESSOR_ARCHITEW6432")
                   or os.environ.get("PROCESSOR_ARCHITECTURE") or "AMD64").lower()
        system = "Windows"
    elif sys.platform == "darwin":
        machine = os.uname().machine.lower()
        system = "Darwin"
    else:
        machine = os.uname().machine.lower()
        system = "Linux"
    return system, machine


def probe():
    system, machine = _host_info()
    qemu_name = {
        "x86_64": "qemu-system-x86_64",
        "amd64": "qemu-system-x86_64",
        "aarch64": "qemu-system-aarch64",
        "arm64": "qemu-system-aarch64",
    }.get(machine)
    return {
        "system": system,
        "architecture": machine,
        "qemu": shutil.which(qemu_name) if qemu_name else None,
        "adb": shutil.which("adb"),
        "kvm_accessible": system == "Linux" and os.path.exists("/dev/kvm")
        and os.access("/dev/kvm", os.R_OK | os.W_OK),
        "guest_boot_verified": False,
    }


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
