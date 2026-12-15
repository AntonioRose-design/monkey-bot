"""Experimental boot candidate only; not approved for account credentials."""
import hashlib
import hmac
from pathlib import Path

FILENAME = "android-x86_64-9.0-r2.iso"
SOURCE = "https://sourceforge.net/projects/android-x86/files/Release%209.0/android-x86_64-9.0-r2.iso/download"
SHA256 = "f7eb8fc56f29ad5432335dc054183acf086c539f3990f0b6e9ff58bd6df4604e"


def verify_iso(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Expected ISO file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if not hmac.compare_digest(digest.hexdigest(), SHA256):
        raise ValueError("ISO checksum mismatch")
    return path
