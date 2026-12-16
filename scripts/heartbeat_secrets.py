"""OS-backed storage for MonkeyBot heartbeat credentials.

Secrets are never written to dotenv files or plain JSON.  The preferred backend is
Python keyring; native DPAPI, macOS Keychain, or Linux Secret Service are used when
keyring is unavailable.  The module fails closed when no protected store is present.
"""
from __future__ import annotations

import ctypes
import getpass
import os
import platform
import shutil
import subprocess
from pathlib import Path


_SERVICE = "MonkeyBot.Heartbeat"
_ACCOUNT_PREFIX = "instance:"
_DATA_BLOB = None


def _keyring():
    try:
        import keyring  # type: ignore
        backend = keyring.get_keyring()
        if float(getattr(backend, "priority", 0) or 0) <= 0:
            return None
        return keyring
    except Exception:
        return None


def _windows_protect(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is unavailable.")
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    source = ctypes.create_string_buffer(data)
    input_blob = DATA_BLOB(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_byte)))
    output_blob = DATA_BLOB()
    crypt = ctypes.windll.crypt32
    kernel = ctypes.windll.kernel32
    if decrypt:
        ok = crypt.CryptUnprotectData(ctypes.byref(input_blob), None, None, None, None, 1, ctypes.byref(output_blob))
    else:
        ok = crypt.CryptProtectData(ctypes.byref(input_blob), "MonkeyBot heartbeat", None, None, None, 1, ctypes.byref(output_blob))
    if not ok:
        raise OSError("Windows DPAPI could not protect the heartbeat credential.")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel.LocalFree(output_blob.pbData)


def _windows_path(account: str) -> Path:
    configured_root = (
        os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        or os.environ.get("USERPROFILE") or os.environ.get("HOME")
    )
    if configured_root:
        root = Path(configured_root)
    else:
        try:
            root = Path.home()
        except RuntimeError:
            root = Path(os.environ.get("TEMP") or os.environ.get("TMP") or Path.cwd()) / "MonkeyBotData"
    root = root / "MonkeyBot" / "secrets"
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    safe = "".join(ch for ch in account if ch.isalnum() or ch in "-_")[:100]
    return root / (safe + ".dpapi")


def set_secret(instance_id: str, value: str) -> None:
    account = _ACCOUNT_PREFIX + str(instance_id)
    secret = str(value or "")
    if not secret:
        raise ValueError("Heartbeat credential cannot be empty.")
    kr = _keyring()
    if kr:
        try:
            kr.set_password(_SERVICE, account, secret)
            return
        except Exception:
            pass
    system = platform.system()
    if system == "Windows":
        path = _windows_path(account)
        encrypted = _windows_protect(secret.encode("utf-8"))
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
        return
    if system == "Darwin" and shutil.which("security"):
        result = subprocess.run(
            ["security", "add-generic-password", "-U", "-a", account, "-s", _SERVICE, "-w", secret],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode == 0:
            return
    if system == "Linux" and shutil.which("secret-tool"):
        result = subprocess.run(
            ["secret-tool", "store", "--label=MonkeyBot heartbeat", "service", _SERVICE, "account", account],
            input=secret, capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode == 0:
            return
    raise RuntimeError(
        "No usable OS credential store is available. Install/configure Python keyring, "
        "Windows DPAPI, macOS Keychain, or Linux Secret Service; credentials were not saved."
    )


def get_secret(instance_id: str) -> str:
    account = _ACCOUNT_PREFIX + str(instance_id)
    kr = _keyring()
    if kr:
        try:
            value = kr.get_password(_SERVICE, account)
            if value:
                return value
        except Exception:
            pass
    system = platform.system()
    if system == "Windows":
        path = _windows_path(account)
        if path.is_file():
            return _windows_protect(path.read_bytes(), decrypt=True).decode("utf-8")
    if system == "Darwin" and shutil.which("security"):
        result = subprocess.run(
            ["security", "find-generic-password", "-a", account, "-s", _SERVICE, "-w"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    if system == "Linux" and shutil.which("secret-tool"):
        result = subprocess.run(
            ["secret-tool", "lookup", "service", _SERVICE, "account", account],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise RuntimeError("No heartbeat credential exists in the OS-backed secret store.")


def delete_secret(instance_id: str) -> None:
    account = _ACCOUNT_PREFIX + str(instance_id)
    kr = _keyring()
    if kr:
        try:
            kr.delete_password(_SERVICE, account)
            return
        except Exception:
            pass
    system = platform.system()
    if system == "Windows":
        _windows_path(account).unlink(missing_ok=True)
    elif system == "Darwin" and shutil.which("security"):
        subprocess.run(["security", "delete-generic-password", "-a", account, "-s", _SERVICE],
                       capture_output=True, timeout=15, check=False)
    elif system == "Linux" and shutil.which("secret-tool"):
        subprocess.run(["secret-tool", "clear", "service", _SERVICE, "account", account],
                       capture_output=True, timeout=15, check=False)
