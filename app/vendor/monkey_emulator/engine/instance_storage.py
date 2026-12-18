"""Create independent writable disks from verified guest images."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import uuid
from engine.guest_image import GuestImage


def create_instance(root: Path, image: GuestImage, qemu_img: str) -> Path:
    source = image.verify()
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = root / uuid.uuid4().hex
    directory.mkdir(mode=0o700)
    disk = directory / 'android.qcow2'
    try:
        subprocess.run(
            [qemu_img, 'convert', '-f', image.disk_format, '-O', 'qcow2',
             str(source), str(disk)],
            check=True, capture_output=True, timeout=1800,
        )
        if not disk.is_file() or disk.stat().st_size == 0:
            raise RuntimeError('Instance disk was not created')
        # Persist both the original import checksum and the converted,
        # bootable QCOW2 checksum next to every independently provisioned disk.
        target_hash = hashlib.sha256()
        with disk.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                target_hash.update(chunk)
        source_hash = str(image.sha256 or '')
        (directory / 'android.qcow2.sha256').write_text(target_hash.hexdigest() + '\n', encoding='ascii')
        (directory / 'guest-image.json').write_text(json.dumps({
            'architecture': image.architecture,
            'source_disk_format': image.disk_format,
            'source_sha256': source_hash,
            'disk_sha256': target_hash.hexdigest(),
            'verified': True,
        }, indent=2) + '\n', encoding='utf-8')
        return disk
    except BaseException:
        shutil.rmtree(directory)
        raise
