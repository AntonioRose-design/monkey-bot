"""OS-backed credential storage for MonkeyBot heartbeat agents.

Preferred backend: the platform keyring (Windows Credential Locker, macOS
Keychain, or Linux Secret Service). Windows also has a DPAPI-encrypted,
per-user file fallback. No token is written to an environment file or a
plaintext configuration file. On Linux without Secret Service, setup fails
closed instead of silently downgrading storage security.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import platform
from pathlib import Path
from typing import Any


class CredentialStoreError(RuntimeError):
    """Raised when a secure credential backend is unavailable."""


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


class CredentialStore:
    SERVICE = "MonkeyBotHeartbeatAgent"
    ACCOUNT = "default"

    def __init__(self, service: str | None = None) -> None:
        self.service = service or self.SERVICE
        self._keyring = None
        self._dpapi_path: Path | None = None
        try:
            import keyring  # type: ignore
            backend = keyring.get_keyring()
            if float(getattr(backend, "priority", 0) or 0) > 0:
                self._keyring = keyring
        except Exception:
            self._keyring = None

        if self._keyring is None and platform.system() == "Windows":
            root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            directory = root / "MonkeyBot"
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
            self._dpapi_path = directory / "heartbeat-credentials.dpapi"

        if self._keyring is None and self._dpapi_path is None:
            raise CredentialStoreError(
                "A secure OS credential backend is required. Install and unlock "
                "the platform keyring (Linux Secret Service / macOS Keychain), "
                "then restart the heartbeat agent."
            )

    def _dpapi(self, raw: bytes, *, protect: bool) -> bytes:
        if platform.system() != "Windows":
            raise CredentialStoreError("DPAPI is only available on Windows.")
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        source_buffer = ctypes.create_string_buffer(raw)
        source = DATA_BLOB(len(raw), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
        target = DATA_BLOB()
        if protect:
            ok = crypt32.CryptProtectData(
                ctypes.byref(source), "MonkeyBot heartbeat credentials",
                None, None, None, 0x1, ctypes.byref(target)
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(source), None, None, None, None, 0x1,
                ctypes.byref(target)
            )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(target.pbData, target.cbData)
        finally:
            kernel32.LocalFree(target.pbData)

    def _read_dpapi(self) -> dict[str, str]:
        assert self._dpapi_path is not None
        try:
            encrypted = self._dpapi_path.read_bytes()
        except FileNotFoundError:
            return {}
        try:
            decoded = json.loads(self._dpapi(encrypted, protect=False).decode("utf-8"))
        except Exception as exc:
            raise CredentialStoreError("The Windows DPAPI credential store could not be decrypted.") from exc
        if not isinstance(decoded, dict):
            raise CredentialStoreError("The Windows DPAPI credential store is malformed.")
        return {str(key): str(value) for key, value in decoded.items()}

    def _write_dpapi(self, values: dict[str, str]) -> None:
        assert self._dpapi_path is not None
        raw = json.dumps(values, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encrypted = self._dpapi(raw, protect=True)
        temporary = self._dpapi_path.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, self._dpapi_path)

    def get_secret(self, name: str) -> str | None:
        key = str(name).strip()
        if not key:
            raise ValueError("Credential name cannot be blank.")
        if self._keyring is not None:
            try:
                return self._keyring.get_password(self.service, key)
            except Exception as exc:
                raise CredentialStoreError("The OS keyring could not read the heartbeat credential.") from exc
        return self._read_dpapi().get(key)

    def set_secret(self, name: str, value: str) -> None:
        key, secret = str(name).strip(), str(value)
        if not key or not secret:
            raise ValueError("Credential name and value cannot be blank.")
        if self._keyring is not None:
            try:
                self._keyring.set_password(self.service, key, secret)
                return
            except Exception as exc:
                raise CredentialStoreError("The OS keyring could not save the heartbeat credential.") from exc
        values = self._read_dpapi()
        values[key] = secret
        self._write_dpapi(values)

    def delete_secret(self, name: str) -> None:
        key = str(name).strip()
        if self._keyring is not None:
            try:
                self._keyring.delete_password(self.service, key)
            except Exception:
                pass
            return
        values = self._read_dpapi()
        values.pop(key, None)
        self._write_dpapi(values)


def secure_store() -> CredentialStore:
    return CredentialStore()
