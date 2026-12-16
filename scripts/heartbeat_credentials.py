"""OS-backed credential storage for MonkeyBot heartbeat agents.

Preferred backend: the platform keyring (Windows Credential Locker, macOS
Keychain, or Linux Secret Service). Windows also has a DPAPI-encrypted,
per-user fallback. Linux uses a machine/user-bound AES-GCM encrypted file when
Secret Service is absent or unavailable. The Linux fallback is local encrypted
storage, not hardware-backed key protection. No token is written to an
environment file or plaintext configuration file.
"""
from __future__ import annotations

import secrets
import ctypes
import json
import os
import platform
from pathlib import Path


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
        self._linux_path: Path | None = None
        try:
            import keyring  # type: ignore
            backend = keyring.get_keyring()
            backend_module = type(backend).__module__.casefold()
            platform_backends = {
                "Windows": ("keyring.backends.windows", "keyring.backends.winvault"),
                "Darwin": ("keyring.backends.macos",),
                "Linux": ("keyring.backends.secretservice", "keyring.backends.kwallet"),
            }.get(platform.system(), ())
            is_platform_vault = any(
                backend_module.startswith(prefix) for prefix in platform_backends
            )
            if float(getattr(backend, "priority", 0) or 0) > 0 and is_platform_vault:
                self._keyring = keyring
        except Exception:
            self._keyring = None

        if platform.system() == "Windows":
            root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            directory = root / "MonkeyBot"
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
            self._dpapi_path = directory / "heartbeat-credentials.dpapi"

        if platform.system() == "Linux":
            root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
            directory = root / "MonkeyBot"
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
            self._linux_path = directory / "heartbeat-credentials.enc"

        if self._keyring is None and self._dpapi_path is None and self._linux_path is None:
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

    def _linux_key(self, salt: bytes) -> bytes:
        """Derive a machine/user-bound encryption key for the Linux fallback."""
        if platform.system() != "Linux":
            raise CredentialStoreError("The encrypted file fallback is Linux-only.")
        identity_path = Path("/etc/machine-id")
        try:
            machine_id = identity_path.read_text(encoding="ascii").strip()
        except OSError as exc:
            raise CredentialStoreError(
                "Linux Secret Service is unavailable and /etc/machine-id could not be read; "
                "no insecure plaintext credential fallback will be used."
            ) from exc
        if len(machine_id) < 16:
            raise CredentialStoreError("Linux machine identity is missing or malformed.")
        try:
            import pwd
            account = pwd.getpwuid(os.getuid()).pw_name
            uid = str(os.getuid())
        except Exception:
            account, uid = "user", "unknown"
        password = (machine_id + "|" + uid + "|" + account + "|" + self.service).encode("utf-8")
        try:
            from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
            from cryptography.hazmat.primitives import hashes
            kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=310000)
            return kdf.derive(password)
        except Exception as exc:
            raise CredentialStoreError(
                "Install the cryptography package to enable the encrypted Linux credential fallback."
            ) from exc

    def _read_linux_encrypted(self) -> dict[str, str]:
        assert self._linux_path is not None
        try:
            blob = self._linux_path.read_bytes()
        except FileNotFoundError:
            return {}
        if len(blob) < 4 + 16 + 12 + 16 or blob[:4] != b"MBH1":
            raise CredentialStoreError("The Linux encrypted credential store is malformed.")
        salt, nonce, encrypted = blob[4:20], blob[20:32], blob[32:]
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            raw = AESGCM(self._linux_key(salt)).decrypt(nonce, encrypted, b"MonkeyBotHeartbeatV1")
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CredentialStoreError(
                "The Linux encrypted credential store could not be decrypted on this host/user."
            ) from exc
        if not isinstance(decoded, dict):
            raise CredentialStoreError("The Linux encrypted credential store is malformed.")
        return {str(key): str(value) for key, value in decoded.items()}

    def _write_linux_encrypted(self, values: dict[str, str]) -> None:
        assert self._linux_path is not None
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
            raw = json.dumps(values, separators=(",", ":"), sort_keys=True).encode("utf-8")
            encrypted = AESGCM(self._linux_key(salt)).encrypt(
                nonce, raw, b"MonkeyBotHeartbeatV1"
            )
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError("Could not encrypt the Linux heartbeat credential store.") from exc
        temporary = self._linux_path.with_suffix(".tmp")
        temporary.write_bytes(b"MBH1" + salt + nonce + encrypted)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, self._linux_path)
        try:
            os.chmod(self._linux_path, 0o600)
        except OSError:
            pass

    def get_secret(self, name: str) -> str | None:
        key = str(name).strip()
        if not key:
            raise ValueError("Credential name cannot be blank.")
        if self._keyring is not None:
            try:
                return self._keyring.get_password(self.service, key)
            except Exception as exc:
                if self._linux_path is not None or self._dpapi_path is not None:
                    self._keyring = None
                else:
                    raise CredentialStoreError("The OS keyring could not read the heartbeat credential.") from exc
        if self._dpapi_path is not None:
            return self._read_dpapi().get(key)
        if self._linux_path is not None:
            return self._read_linux_encrypted().get(key)
        raise CredentialStoreError("No secure credential backend is available.")

    def set_secret(self, name: str, value: str) -> None:
        key, secret = str(name).strip(), str(value)
        if not key or not secret:
            raise ValueError("Credential name and value cannot be blank.")
        if self._keyring is not None:
            try:
                self._keyring.set_password(self.service, key, secret)
                return
            except Exception as exc:
                if self._linux_path is not None or self._dpapi_path is not None:
                    self._keyring = None
                else:
                    raise CredentialStoreError("The OS keyring could not save the heartbeat credential.") from exc
        if self._dpapi_path is not None:
            values = self._read_dpapi()
            values[key] = secret
            self._write_dpapi(values)
        else:
            values = self._read_linux_encrypted()
            values[key] = secret
            self._write_linux_encrypted(values)

    def delete_secret(self, name: str) -> None:
        key = str(name).strip()
        if self._keyring is not None:
            try:
                self._keyring.delete_password(self.service, key)
                return
            except Exception:
                if self._linux_path is not None or self._dpapi_path is not None:
                    self._keyring = None
                else:
                    return
        if self._dpapi_path is not None:
            values = self._read_dpapi()
            values.pop(key, None)
            self._write_dpapi(values)
        else:
            values = self._read_linux_encrypted()
            values.pop(key, None)
            self._write_linux_encrypted(values)


def secure_store() -> CredentialStore:
    return CredentialStore()
