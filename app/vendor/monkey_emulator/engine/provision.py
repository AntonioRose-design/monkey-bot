"""Provision an independent x86-64 Android instance from a trusted image."""
from pathlib import Path
from engine.guest_image import GuestImage
from engine.instance_storage import create_instance

def provision(profiles, root, name, source, sha256=None, disk_format='qcow2', qemu_img='qemu-img'):
    if not name.strip():
        raise ValueError('Instance name required')
    image = GuestImage(Path(source), sha256, 'x86_64', disk_format)
    disk = create_instance(Path(root), image, qemu_img)
    try:
        return profiles.add(name, disk)
    except Exception as exc:
        raise RuntimeError(f'Profile registration failed; disk retained at {disk}') from exc
