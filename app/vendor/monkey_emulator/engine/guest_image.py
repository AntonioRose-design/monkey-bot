"""Validate locally supplied Android guest images before engine startup."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import re


@dataclass(frozen=True)
class GuestImage:
    path: Path
    sha256: str
    architecture: str
    disk_format: str = 'qcow2'

    def verify(self) -> Path:
        if self.architecture not in ('x86_64', 'aarch64'):
            raise ValueError('Unsupported guest architecture')
        if self.disk_format not in ('qcow2', 'raw'):
            raise ValueError('Unsupported disk format')
        if not re.fullmatch(r'[0-9a-fA-F]{64}', self.sha256):
            raise ValueError('Expected SHA-256 digest required')
        path = Path(self.path).resolve(strict=True)
        if not path.is_file():
            raise ValueError('Guest image must be a regular file')
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if not hmac.compare_digest(digest.hexdigest(), self.sha256.lower()):
            raise ValueError('Guest image checksum mismatch')
        return path
