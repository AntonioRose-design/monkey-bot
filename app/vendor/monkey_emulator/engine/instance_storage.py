"""Create independent writable disks from verified guest images."""
from pathlib import Path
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
        return disk
    except BaseException:
        shutil.rmtree(directory)
        raise
