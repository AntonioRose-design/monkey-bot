"""Validate locally supplied Android guest images before engine startup."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import re


@dataclass(frozen=True)
class GuestImage:
    path: Path
    sha256: str | None
    architecture: str
    disk_format: str = 'qcow2'

    def verify(self) -> Path:
        if self.architecture not in ('x86_64', 'aarch64'):
            raise ValueError('Unsupported guest architecture')
        if self.disk_format not in ('qcow2', 'raw'):
            raise ValueError('Unsupported disk format')
        if self.sha256 not in (None, '') and not re.fullmatch(r'[0-9a-fA-F]{64}', self.sha256):
            raise ValueError('Expected SHA-256 must contain exactly 64 hexadecimal characters')
        path = Path(self.path).resolve(strict=True)
        if not path.is_file():
            raise ValueError('Guest image must be a regular file')
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        actual = digest.hexdigest()
        if self.sha256 and not hmac.compare_digest(actual, self.sha256.lower()):
            raise ValueError('Guest image checksum mismatch')
        # Keep the computed source digest on this immutable transfer object so
        # provisioning can persist the evidence beside the created disk.
        object.__setattr__(self, 'sha256', actual)
        return path
