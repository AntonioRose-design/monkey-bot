"""Authenticated outbound WebSocket relay for remote fleet operations.

This module is both the relay-side FastAPI router and the host-side outbound
agent. The host agent opens WSS to a separately reachable relay; no inbound
router port is opened on the operator's PC. Commands are a strict allowlist
and are validated again on the host before execution.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import ipaddress
from pathlib import Path
from urllib.parse import urlunparse
from urllib.error import HTTPError, URLError
from urllib.request import Request as URLRequest, urlopen
import secrets
import time
from collections import defaultdict
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse


router = APIRouter(tags=["remote-gateway"])
_HOST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_INSTANCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_COMMANDS = {"start_all", "stop_all", "restart_frozen_nests"}
_MAX_MESSAGE_BYTES = 256 * 1024
_MAX_THUMBNAIL_BYTES = 96 * 1024
_SESSION_TTL_SECONDS = 15 * 60
_PIN_ITERATIONS = 310_000
_LOGIN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)
_LOGIN_RATE_LOCK = asyncio.Lock()
_LOGIN_FAILURE_LIMIT = 5
_LOGIN_WINDOW_SECONDS = 300
_CONFIG_AGENT: "RemoteGatewayAgent | None" = None
_CONFIG_AGENT_TASK: asyncio.Task | None = None


def _saved_config() -> dict[str, Any]:
    path = Path(os.getenv("MONKEY_BOT_REMOTE_CONFIG_PATH", str(Path.home() / ".monkeybot" / "remote_relay.json")))
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _config_value(key: str, env_name: str, default: str = "") -> str:
    return str(os.getenv(env_name) or _saved_config().get(key) or default).strip()


def _is_local_request(request: Request) -> bool:
    host = str(getattr(getattr(request, "client", None), "host", "") or "")
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.casefold() == "localhost"


def _write_saved_config(config: dict[str, Any]) -> None:
    path = Path(os.getenv("MONKEY_BOT_REMOTE_CONFIG_PATH", str(Path.home() / ".monkeybot" / "remote_relay.json")))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _is_loopback_hostname(hostname: str | None) -> bool:
    host = str(hostname or "").strip().casefold()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _normalize_relay_url(raw: str) -> str:
    """Normalize a user-pasted relay address to a credential-free ws(s) URL.

    HTTPS/WSS is required for any reachable relay. Plain HTTP/WS is accepted
    only for a loopback relay on this same PC (local proof / development),
    where the traffic never leaves the machine.
    """
    value = str(raw or "").strip().rstrip("/")
    if not value:
        raise ValueError("Paste the relay address first — it is the one manual input. Everything else is generated for you.")
    if "://" not in value:
        value = "wss://" + value
    parsed = urlparse(value)
    scheme = {"https": "wss", "http": "ws"}.get(parsed.scheme, parsed.scheme)
    if scheme == "ws" and not _is_loopback_hostname(parsed.hostname):
        raise ValueError("Relay address must use https:// or wss://. Plain http:// or ws:// is allowed only for a loopback relay on this PC.")
    if scheme not in {"wss", "ws"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Relay address must be a credential-free HTTPS/WSS endpoint without query or fragment components.")
    return urlunparse((scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def _generated_host_id() -> str:
    """Unique-per-install host ID; the old shared default collided across PCs."""
    return "monkeybot-" + secrets.token_hex(4)


_ENV_KEYS = (
    ("MONKEY_BOT_REMOTE_AGENT_ENABLED", "enabled"),
    ("MONKEY_BOT_REMOTE_GATEWAY_URL", "relay_url"),
    ("MONKEY_BOT_REMOTE_HOST_ID", "host_id"),
    ("MONKEY_BOT_REMOTE_HOST_TOKEN", "host_token"),
    ("MONKEY_BOT_REMOTE_OPERATOR_TOKEN", "operator_login"),
    ("MONKEY_BOT_REMOTE_PIN_SALT", "operator_pin_salt"),
    ("MONKEY_BOT_REMOTE_PIN_HASH", "operator_pin_hash"),
    ("MONKEY_BOT_REMOTE_SESSION_SECRET", "session_secret"),
)


def _persist_config(updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into the saved config, preserving unrelated keys.

    The previous save replaced the whole file, which wiped the relay-side
    host registry when the same machine acted as relay and rotated the
    session secret on every save, invalidating live operator sessions.
    """
    saved = _saved_config()
    saved.update(updates)
    _write_saved_config(saved)
    for env_name, key in _ENV_KEYS:
        if key in saved and saved[key] is not None:
            os.environ[env_name] = str(saved[key]).lower() if key == "enabled" else str(saved[key])
    return saved


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _constant_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(str(left).encode("utf-8"), str(right).encode("utf-8"))


def _derive_pin(pin: str, salt: str) -> str:
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{6,12}", pin):
        raise ValueError("The remote access PIN must contain 6–12 digits.")
    try:
        salt_bytes = base64.b64decode(salt, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("Remote PIN salt is not valid base64.") from exc
    if len(salt_bytes) < 16:
        raise ValueError("Remote PIN salt must contain at least 16 random bytes.")
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt_bytes, _PIN_ITERATIONS)
    return digest.hex()


def make_pin_hash(pin: str, salt: str) -> str:
    """Provisioning helper; store only the returned PBKDF2 digest in secrets."""
    return _derive_pin(pin, salt)


def _session_secret() -> bytes:
    value = _config_value("session_secret", "MONKEY_BOT_REMOTE_SESSION_SECRET")
    if len(value) < 32:
        raise RuntimeError("MONKEY_BOT_REMOTE_SESSION_SECRET must be at least 32 characters.")
    return value.encode("utf-8")


def _issue_session(subject: str) -> str:
    now = int(time.time())
    payload = {"sub": subject, "scope": "remote:operator", "iat": now, "exp": now + _SESSION_TTL_SECONDS}
    encoded = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(_session_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return encoded + "." + _b64url(signature)


def verify_session(token: str) -> dict[str, Any] | None:
    try:
        encoded, signature = str(token).split(".", 1)
        expected = hmac.new(_session_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64url(signature)):
            return None
        payload = json.loads(_unb64url(encoded).decode("utf-8"))
        if payload.get("scope") != "remote:operator" or int(payload.get("exp", 0)) <= int(time.time()):
            return None
        if not isinstance(payload.get("sub"), str) or not payload["sub"]:
            return None
        return payload
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, RuntimeError):
        return None


def _verify_operator_credentials(token: str, pin: str) -> bool:
    configured_token = _config_value("operator_login", "MONKEY_BOT_REMOTE_OPERATOR_TOKEN")
    salt = _config_value("operator_pin_salt", "MONKEY_BOT_REMOTE_PIN_SALT")
    pin_hash = _config_value("operator_pin_hash", "MONKEY_BOT_REMOTE_PIN_HASH")
    if len(configured_token) < 32 or not _constant_equal(token, configured_token):
        return False
    try:
        supplied = _derive_pin(pin, salt)
    except ValueError:
        return False
    return _constant_equal(supplied, pin_hash)


def _host_tokens() -> dict[str, str]:
    try:
        value = json.loads(os.getenv("MONKEY_BOT_REMOTE_HOST_TOKENS", "{}"))
    except json.JSONDecodeError:
        value = {}
    if not isinstance(value, dict):
        value = {}
    saved = _saved_config()
    registry = saved.get("host_registry") if isinstance(saved.get("host_registry"), dict) else {}
    value.update(registry)
    host_id, host_token = str(saved.get("host_id") or ""), str(saved.get("host_token") or "")
    if _HOST_ID.fullmatch(host_id) and len(host_token) >= 32:
        value[host_id] = host_token
    return {
        str(host_id): str(token)
        for host_id, token in value.items()
        if _HOST_ID.fullmatch(str(host_id)) and isinstance(token, str) and len(token) >= 32
    }


async def issue_operator_session(request: Request):
    client_ip = str(getattr(getattr(request, 'client', None), 'host', '') or 'unknown')[:80]
    now = time.monotonic()
    async with _LOGIN_RATE_LOCK:
        recent = [stamp for stamp in _LOGIN_ATTEMPTS.get(client_ip, []) if now - stamp < _LOGIN_WINDOW_SECONDS]
        if len(recent) >= _LOGIN_FAILURE_LIMIT:
            _LOGIN_ATTEMPTS[client_ip] = recent
            return JSONResponse({'error': 'Remote authentication is temporarily rate-limited.'}, status_code=429)
        _LOGIN_ATTEMPTS[client_ip] = recent
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Expected a JSON login body."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected a JSON login body."}, status_code=400)
    token, pin = payload.get("token"), payload.get("pin")
    if not isinstance(token, str) or not isinstance(pin, str):
        return JSONResponse({"error": "Token and PIN are required."}, status_code=400)
    if not _verify_operator_credentials(token, pin):
        # Keep credential failure messages identical to avoid account discovery.
        async with _LOGIN_RATE_LOCK:
            _LOGIN_ATTEMPTS.setdefault(client_ip, []).append(time.monotonic())
        return JSONResponse({"error": "Remote authentication failed."}, status_code=401)
    async with _LOGIN_RATE_LOCK:
        _LOGIN_ATTEMPTS.pop(client_ip, None)
    try:
        session = _issue_session("operator")
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({"access_token": session, "token_type": "bearer",
                         "expires_in": _SESSION_TTL_SECONDS,
                         "hosts": sorted(_host_tokens().keys())})


router.add_api_route("/api/remote/session", issue_operator_session, methods=["POST"])


class RemoteGatewayHub:
    """Single-process relay registry. Use one sticky relay instance per host group."""

    def __init__(self):
        self._hosts: dict[str, WebSocket] = {}
        self._viewers: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def attach_host(self, host_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            old = self._hosts.get(host_id)
            self._hosts[host_id] = websocket
        if old is not None and old is not websocket:
            try:
                await old.close(code=1012, reason="Host agent reconnected.")
            except Exception:
                pass

    async def detach_host(self, host_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            if self._hosts.get(host_id) is websocket:
                self._hosts.pop(host_id, None)
            viewers = list(self._viewers.get(host_id, set()))
        for viewer in viewers:
            try:
                await viewer.send_json({"type": "host_status", "online": False})
            except Exception:
                pass

    async def attach_viewer(self, host_id: str, websocket: WebSocket) -> bool:
        async with self._lock:
            self._viewers[host_id].add(websocket)
            host = self._hosts.get(host_id)
        await websocket.send_json({"type": "host_status", "online": host is not None})
        return host is not None

    async def detach_viewer(self, host_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            viewers = self._viewers.get(host_id)
            if viewers:
                viewers.discard(websocket)
                if not viewers:
                    self._viewers.pop(host_id, None)

    async def from_host(self, host_id: str, payload: dict[str, Any]) -> None:
        kind = payload.get("type")
        if kind == "thumbnail":
            instance_id = str(payload.get("instance_id") or "")
            mime = payload.get("mime")
            image_data = payload.get("data")
            if not _INSTANCE_ID.fullmatch(instance_id) or mime not in {"image/jpeg", "image/webp"}:
                raise ValueError("Invalid thumbnail metadata.")
            if not isinstance(image_data, str) or len(image_data) > _MAX_THUMBNAIL_BYTES * 2:
                raise ValueError("Thumbnail payload is too large.")
            try:
                decoded = base64.b64decode(image_data, validate=True)
            except (ValueError, base64.binascii.Error) as exc:
                raise ValueError("Thumbnail must contain base64 image bytes.") from exc
            if not decoded or len(decoded) > _MAX_THUMBNAIL_BYTES:
                raise ValueError("Thumbnail payload is too large.")
        elif kind == "fleet":
            if not isinstance(payload.get("instances"), list) or len(payload["instances"]) > 2000:
                raise ValueError("Fleet snapshot is malformed or exceeds 2,000 instances.")
        elif kind == "command_result":
            if payload.get("command") not in _COMMANDS:
                raise ValueError("Unknown remote command result.")
        elif kind != "heartbeat":
            raise ValueError("Unsupported host message type.")

        async with self._lock:
            viewers = list(self._viewers.get(host_id, set()))
        message = json.dumps(payload, separators=(",", ":"))
        for viewer in viewers:
            try:
                await viewer.send_text(message)
            except Exception:
                await self.detach_viewer(host_id, viewer)

    async def to_host(self, host_id: str, payload: dict[str, Any]) -> bool:
        command = payload.get("command")
        if command not in _COMMANDS:
            raise ValueError("Remote command is not allowlisted.")
        async with self._lock:
            host = self._hosts.get(host_id)
        if host is None:
            return False
        await host.send_json({"type": "command", "command": command,
                              "request_id": secrets.token_urlsafe(12)})
        return True


hub = RemoteGatewayHub()


def public_relay_status() -> dict[str, Any]:
    """Expose relay readiness without returning URLs, host IDs or secret material."""
    saved = _saved_config()
    enabled = str(os.getenv("MONKEY_BOT_REMOTE_AGENT_ENABLED") or saved.get("enabled") or "").strip().lower() in {"1", "true", "yes"}
    relay_url = _config_value("relay_url", "MONKEY_BOT_REMOTE_GATEWAY_URL")
    host_id = _config_value("host_id", "MONKEY_BOT_REMOTE_HOST_ID")
    host_token = _config_value("host_token", "MONKEY_BOT_REMOTE_HOST_TOKEN")
    operator_token = _config_value("operator_login", "MONKEY_BOT_REMOTE_OPERATOR_TOKEN")
    operator_pin_hash = _config_value("operator_pin_hash", "MONKEY_BOT_REMOTE_PIN_HASH")
    host_tokens = _host_tokens()
    return {
        "enabled": enabled,
        "configured": bool(enabled and relay_url and host_id and len(host_token) >= 32),
        "relay_url_configured": bool(relay_url),
        "host_id_configured": bool(host_id),
        "host_token_configured": len(host_token) >= 32,
        "operator_login_configured": len(operator_token) >= 32 and bool(operator_pin_hash),
        "configured_hosts": len(host_tokens),
        "connected_hosts": len(hub._hosts),
        "agent_connected": bool(_CONFIG_AGENT and _CONFIG_AGENT.connected),
        "agent_error": str(getattr(_CONFIG_AGENT, "last_error", "") or "")[:200],
        "enrolled": bool(saved.get("enrolled_relay_url")),
        "transport": "WSS outbound",
        "deployment_note": "No hosted relay is provisioned yet; a reachable HTTPS/WSS relay address is the one manual input. Host/operator credentials are generated by Generate setup."
    }


router.add_api_route("/api/remote/status", public_relay_status, methods=["GET"])


@router.get("/api/remote/config")
async def get_remote_config(request: Request):
    if not _is_local_request(request):
        return JSONResponse({"error": "Remote relay configuration is available only from this desktop."}, status_code=403)
    return {
        "enabled": _config_value("enabled", "MONKEY_BOT_REMOTE_AGENT_ENABLED").lower() in {"1", "true", "yes"},
        "relay_url": _config_value("relay_url", "MONKEY_BOT_REMOTE_GATEWAY_URL"),
        "host_id": _config_value("host_id", "MONKEY_BOT_REMOTE_HOST_ID"),
        "host_token_configured": len(_config_value("host_token", "MONKEY_BOT_REMOTE_HOST_TOKEN")) >= 32,
        "operator_login_configured": len(_config_value("operator_login", "MONKEY_BOT_REMOTE_OPERATOR_TOKEN")) >= 32,
        "operator_passcode_configured": bool(_config_value("operator_pin_hash", "MONKEY_BOT_REMOTE_PIN_HASH")),
        "provisioned": bool(
            len(_config_value("host_token", "MONKEY_BOT_REMOTE_HOST_TOKEN")) >= 32
            and len(_config_value("operator_login", "MONKEY_BOT_REMOTE_OPERATOR_TOKEN")) >= 32
            and _config_value("operator_pin_hash", "MONKEY_BOT_REMOTE_PIN_HASH")
        ),
        "enrolled": bool(_saved_config().get("enrolled_relay_url")),
        "suggested_host_id": _generated_host_id(),
    }


@router.post("/api/remote/hosts")
async def register_remote_host(request: Request):
    authorization = str(request.headers.get("authorization") or "")
    session = verify_session(authorization.removeprefix("Bearer ").strip())
    if not session or session.get("scope") != "remote:operator":
        return JSONResponse({"error": "Operator authentication is required."}, status_code=401)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Expected host registration JSON."}, status_code=400)
    host_id = str(payload.get("host_id") or "").strip() if isinstance(payload, dict) else ""
    host_token = str(payload.get("host_token") or "").strip() if isinstance(payload, dict) else ""
    if not _HOST_ID.fullmatch(host_id) or len(host_token) < 32:
        return JSONResponse({"error": "Valid host ID and 32-character host token are required."}, status_code=400)
    saved = _saved_config()
    registry = saved.get("host_registry") if isinstance(saved.get("host_registry"), dict) else {}
    registry[host_id] = host_token
    saved["host_registry"] = registry
    try:
        _write_saved_config(saved)
    except OSError as exc:
        return JSONResponse({"error": "Host registration could not be persisted: " + str(exc)[:160]}, status_code=500)
    return {"registered": True, "host_id": host_id}


async def _remote_test_handshake(relay_url: str, host_id: str, host_token: str,
                                 operator_login: str = "", operator_passcode: str = "") -> dict[str, Any]:
    """Prove the relay path end to end, with errors a human can act on.

    With operator credentials this is the full first-connect handshake:
    operator login, host enrollment, then host WSS authentication. Without
    them it is the one-button reconnect probe for an already-enrolled host:
    host WSS authentication only. The plaintext passcode is never stored.
    """
    parsed = urlparse(relay_url)
    base_path = parsed.path.rstrip("/")
    http_scheme = "https" if parsed.scheme == "wss" else "http"
    result = {"operator_authenticated": False, "host_enrolled": False, "host_authenticated": False}

    def unreachable() -> RuntimeError:
        return RuntimeError(
            f"Could not reach the relay at {parsed.netloc}. Check the relay address "
            "and that the relay is deployed and running — no hosted relay exists yet, "
            "so this address must point at a relay you deployed."
        )

    if operator_login or operator_passcode:
        if len(operator_login) < 32 or not re.fullmatch(r"[0-9]{6,12}", operator_passcode):
            raise ValueError("Operator login token must be at least 32 characters and passcode must contain 6–12 digits.")
        session_url = urlunparse((http_scheme, parsed.netloc, base_path + "/api/remote/session", "", "", ""))
        body = json.dumps({"token": operator_login, "pin": operator_passcode}).encode("utf-8")

        def operator_probe():
            req = URLRequest(session_url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=8) as response:
                return json.loads(response.read(64 * 1024).decode("utf-8"))

        try:
            operator_result = await asyncio.to_thread(operator_probe)
        except HTTPError as exc:
            if exc.code in {401, 403, 429}:
                raise RuntimeError(
                    f"Relay rejected the operator token/passcode (HTTP {exc.code}). If you used "
                    "Generate setup, deploy the copied relay settings on the relay first, then Connect again."
                ) from exc
            raise RuntimeError(f"Relay operator login failed (HTTP {exc.code}).") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise unreachable() from exc
        if not isinstance(operator_result, dict) or not operator_result.get("access_token"):
            raise RuntimeError("Remote operator authentication did not return a session.")
        result["operator_authenticated"] = True

        registration_url = urlunparse((http_scheme, parsed.netloc, base_path + "/api/remote/hosts", "", "", ""))
        registration_body = json.dumps({"host_id": host_id, "host_token": host_token}).encode("utf-8")

        def register_host():
            req = URLRequest(registration_url, data=registration_body,
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + str(operator_result["access_token"])}, method="POST")
            with urlopen(req, timeout=8) as response:
                return json.loads(response.read(16 * 1024).decode("utf-8"))

        try:
            registration = await asyncio.to_thread(register_host)
        except HTTPError as exc:
            raise RuntimeError(f"Relay refused host enrollment (HTTP {exc.code}).") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise unreachable() from exc
        if not isinstance(registration, dict) or not registration.get("registered"):
            raise RuntimeError("Remote relay did not confirm host-token enrollment.")
        result["host_enrolled"] = True

    try:
        from websockets.asyncio.client import connect
    except ImportError:
        from websockets import connect
    ws_url = relay_url.rstrip("/") + "/ws/remote/host"
    try:
        async with connect(ws_url, open_timeout=8, close_timeout=3, ping_interval=None) as websocket:
            await websocket.send(json.dumps({"type": "authenticate", "host_id": host_id, "token": host_token}))
            reply = json.loads(await asyncio.wait_for(websocket.recv(), timeout=8))
    except Exception as exc:
        if result["host_enrolled"]:
            raise RuntimeError(f"Relay accepted operator sign-in and enrollment, but the host connection failed: {type(exc).__name__}.") from exc
        raise RuntimeError(
            "Host connection to the relay failed. This desktop may not be enrolled on that relay yet — "
            "enter the operator passcode once and Connect to enroll; after that, Connect is one button."
        ) from exc
    if reply.get("type") != "authenticated" or reply.get("host_id") != host_id:
        raise RuntimeError("Remote host WSS authentication did not complete.")
    result["host_authenticated"] = True
    return result


async def _connect_remote(payload: dict[str, Any]):
    """One-button connect: blank secret fields reuse the saved setup.

    The only manual input on a provisioned desktop is the relay address,
    and only until it is saved. First connect additionally needs the
    operator passcode once (enrollment); reconnects probe with the saved
    host token only, so the plaintext passcode is never stored.
    """
    saved = _saved_config()
    relay_raw = str(payload.get("relay_url") or "").strip() or _config_value("relay_url", "MONKEY_BOT_REMOTE_GATEWAY_URL")
    try:
        relay_url = _normalize_relay_url(relay_raw)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "code": "relay_url_required"}, status_code=400)

    supplied_host_id = str(payload.get("host_id") or "").strip()
    host_id = supplied_host_id or _config_value("host_id", "MONKEY_BOT_REMOTE_HOST_ID")
    if not host_id or (host_id == "monkeybot-desktop" and not saved.get("host_id")):
        # Migrate the old shared default to a unique per-install identity.
        host_id = _generated_host_id()
    if not _HOST_ID.fullmatch(host_id):
        return JSONResponse({"error": "Host ID must be 1–64 letters, digits, dots, dashes or underscores."}, status_code=400)

    supplied_host_token = str(payload.get("host_token") or "").strip()
    if supplied_host_token and len(supplied_host_token) < 32:
        return JSONResponse({"error": "Host token must be at least 32 characters — or leave it blank and one is generated."}, status_code=400)
    host_token = supplied_host_token or _config_value("host_token", "MONKEY_BOT_REMOTE_HOST_TOKEN") or secrets.token_urlsafe(48)

    supplied_operator = str(payload.get("operator_login") or "").strip()
    if supplied_operator and len(supplied_operator) < 32:
        return JSONResponse({"error": "Operator login token must be at least 32 characters — or use Generate setup."}, status_code=400)
    operator_login = supplied_operator or _config_value("operator_login", "MONKEY_BOT_REMOTE_OPERATOR_TOKEN")
    operator_passcode = str(payload.get("operator_passcode") or "").strip()

    token_changed = bool(saved.get("host_token")) and host_token != str(saved.get("host_token"))
    enrolled = (
        str(saved.get("enrolled_relay_url") or "") == relay_url
        and str(saved.get("enrolled_host_id") or "") == host_id
        and not token_changed
    )
    if operator_passcode:
        if len(operator_login) < 32:
            return JSONResponse({"error": "No operator login token is saved yet. Click Generate setup, or paste the operator token issued for your relay.", "code": "provision_required"}, status_code=400)
        if not re.fullmatch(r"[0-9]{6,12}", operator_passcode):
            return JSONResponse({"error": "Operator passcode must contain 6–12 digits."}, status_code=400)
    elif not enrolled:
        return JSONResponse({
            "error": "One-time enrollment needed: click Generate setup for a new relay, or enter the operator passcode once, then Connect. After that, Connect is one button.",
            "code": "enrollment_required",
        }, status_code=400)

    try:
        handshake = await _remote_test_handshake(
            relay_url, host_id, host_token,
            operator_login if operator_passcode else "",
            operator_passcode,
        )
    except (RuntimeError, ValueError) as exc:
        return JSONResponse({"error": str(exc)[:400]}, status_code=502)

    updates: dict[str, Any] = {
        "enabled": True, "relay_url": relay_url, "host_id": host_id,
        "host_token": host_token,
        "enrolled_relay_url": relay_url, "enrolled_host_id": host_id,
    }
    if operator_login:
        updates["operator_login"] = operator_login
    if operator_passcode:
        salt_b64 = base64.b64encode(secrets.token_bytes(24)).decode("ascii")
        updates["operator_pin_salt"] = salt_b64
        updates["operator_pin_hash"] = make_pin_hash(operator_passcode, salt_b64)
    if len(str(saved.get("session_secret") or "")) < 32:
        updates["session_secret"] = secrets.token_urlsafe(48)
    try:
        _persist_config(updates)
    except OSError as exc:
        return JSONResponse({"error": "Could not save local relay settings: " + str(exc)[:160]}, status_code=500)
    await restart_configured_agent()
    return {"saved": True, "connected": True, "test": handshake, "host_id": host_id,
            "status": public_relay_status(),
            "secret_storage": "local user profile file with restrictive permissions where supported"}


@router.post("/api/remote/connect")
async def connect_remote(request: Request):
    if not _is_local_request(request):
        return JSONResponse({"error": "Remote relay configuration is available only from this desktop."}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected a JSON configuration body."}, status_code=400)
    return await _connect_remote(payload)


@router.post("/api/remote/provision")
async def provision_remote_setup(request: Request):
    """Generate every credential in one click; return the relay env bundle once.

    There is no hosted relay and nothing issues operator credentials, so
    this is the honest maximum automation: MonkeyBot invents the host ID,
    host token, operator token, passcode and session secret, saves the
    desktop half locally, and hands back one copy-paste block for the
    relay deployment. Secrets are returned only here, only to a loopback
    request, and never shown back afterwards.
    """
    if not _is_local_request(request):
        return JSONResponse({"error": "Remote relay configuration is available only from this desktop."}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    saved = _saved_config()
    already = (
        len(str(saved.get("host_token") or "")) >= 32
        and len(str(saved.get("operator_login") or "")) >= 32
        and bool(saved.get("operator_pin_hash"))
    )
    if already and not payload.get("regenerate"):
        return JSONResponse({
            "error": "Setup is already generated on this desktop. Regenerating rotates every credential and requires redeploying the relay settings.",
            "code": "already_provisioned",
        }, status_code=409)
    relay_raw = str(payload.get("relay_url") or "").strip() or str(saved.get("relay_url") or "")
    relay_url = ""
    if relay_raw:
        try:
            relay_url = _normalize_relay_url(relay_raw)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
    host_id = str(payload.get("host_id") or "").strip() or str(saved.get("host_id") or "")
    if not host_id or (host_id == "monkeybot-desktop" and not saved.get("host_id")):
        host_id = _generated_host_id()
    if not _HOST_ID.fullmatch(host_id):
        return JSONResponse({"error": "Host ID must be 1–64 letters, digits, dots, dashes or underscores."}, status_code=400)

    host_token = secrets.token_urlsafe(48)
    operator_login = secrets.token_urlsafe(48)
    operator_passcode = f"{secrets.randbelow(90_000_000) + 10_000_000:08d}"
    salt_b64 = base64.b64encode(secrets.token_bytes(24)).decode("ascii")
    pin_hash = make_pin_hash(operator_passcode, salt_b64)
    session_secret = secrets.token_urlsafe(48)
    updates: dict[str, Any] = {
        "enabled": False, "host_id": host_id, "host_token": host_token,
        "operator_login": operator_login, "operator_pin_salt": salt_b64,
        "operator_pin_hash": pin_hash, "session_secret": session_secret,
        "enrolled_relay_url": "", "enrolled_host_id": "",
    }
    if relay_url:
        updates["relay_url"] = relay_url
    try:
        _persist_config(updates)
    except OSError as exc:
        return JSONResponse({"error": "Could not save local relay settings: " + str(exc)[:160]}, status_code=500)
    await stop_configured_agent()
    relay_env = "\n".join([
        "# MonkeyBot Remote Relay — paste into the relay deployment environment, then redeploy/restart it.",
        f"MONKEY_BOT_REMOTE_OPERATOR_TOKEN={operator_login}",
        f"MONKEY_BOT_REMOTE_PIN_SALT={salt_b64}",
        f"MONKEY_BOT_REMOTE_PIN_HASH={pin_hash}",
        f"MONKEY_BOT_REMOTE_SESSION_SECRET={session_secret}",
        "MONKEY_BOT_REMOTE_HOST_TOKENS=" + json.dumps({host_id: host_token}),
        "# AccountMaster build (Remote Fleet Command): VITE_REMOTE_GATEWAY_URL=https://<your-relay-host>",
    ])
    return JSONResponse({
        "provisioned": True, "host_id": host_id,
        "operator_passcode": operator_passcode,
        "relay_env": relay_env,
        "status": public_relay_status(),
        "next_steps": [
            "Copy the relay settings below into your relay deployment and redeploy/restart it.",
            "Paste the relay address here.",
            "Press Connect — the passcode is already filled in for this first enrollment.",
            "Save the operator token + passcode for signing in to Remote Fleet Command; they are shown only once.",
        ],
    }, headers={"Cache-Control": "no-store"})


@router.post("/api/remote/disconnect")
async def disconnect_remote(request: Request):
    if not _is_local_request(request):
        return JSONResponse({"error": "Remote relay configuration is available only from this desktop."}, status_code=403)
    try:
        _persist_config({"enabled": False})
    except OSError as exc:
        return JSONResponse({"error": "Could not save local relay settings: " + str(exc)[:160]}, status_code=500)
    await stop_configured_agent()
    return {"disconnected": True, "status": public_relay_status()}


@router.post("/api/remote/config")
async def save_remote_config(request: Request):
    """Back-compat wrapper: enabled=false disconnects, otherwise one-button connect."""
    if not _is_local_request(request):
        return JSONResponse({"error": "Remote relay configuration is available only from this desktop."}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Expected a JSON configuration body."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected a JSON configuration body."}, status_code=400)
    if payload.get("enabled") is False:
        return await disconnect_remote(request)
    return await _connect_remote(payload)


def set_active_remote_agent(agent: "RemoteGatewayAgent | None") -> None:
    """Publish the process-owned outbound agent for the non-secret status endpoint."""
    global _CONFIG_AGENT
    _CONFIG_AGENT = agent


async def stop_configured_agent() -> None:
    global _CONFIG_AGENT, _CONFIG_AGENT_TASK
    if _CONFIG_AGENT is not None:
        _CONFIG_AGENT.stop()
    if _CONFIG_AGENT_TASK is not None:
        _CONFIG_AGENT_TASK.cancel()
        try:
            await _CONFIG_AGENT_TASK
        except asyncio.CancelledError:
            pass
    _CONFIG_AGENT = None
    _CONFIG_AGENT_TASK = None


async def restart_configured_agent() -> None:
    global _CONFIG_AGENT, _CONFIG_AGENT_TASK
    if _CONFIG_AGENT is not None:
        _CONFIG_AGENT.stop()
    if _CONFIG_AGENT_TASK is not None:
        _CONFIG_AGENT_TASK.cancel()
        try:
            await _CONFIG_AGENT_TASK
        except asyncio.CancelledError:
            pass
    _CONFIG_AGENT = configured_remote_agent()
    _CONFIG_AGENT_TASK = asyncio.create_task(_CONFIG_AGENT.run_forever(), name="monkeybot-remote-configured-agent") if _CONFIG_AGENT else None


def _host_authenticated(host_id: str, token: str) -> bool:
    expected = _host_tokens().get(host_id)
    return bool(expected and _constant_equal(token, expected))


async def _first_message(websocket: WebSocket, timeout: float = 5.0) -> dict[str, Any]:
    raw = await asyncio.wait_for(websocket.receive_text(), timeout=timeout)
    if len(raw.encode("utf-8")) > _MAX_MESSAGE_BYTES:
        raise ValueError("Remote handshake message is too large.")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Remote handshake must be an object.")
    return payload


@router.websocket("/ws/remote/host")
async def remote_host_socket(websocket: WebSocket):
    await websocket.accept()
    host_id = ""
    try:
        auth = await _first_message(websocket)
        host_id = str(auth.get("host_id") or "")
        if auth.get("type") != "authenticate" or not _HOST_ID.fullmatch(host_id) or not _host_authenticated(host_id, str(auth.get("token") or "")):
            await websocket.close(code=4401, reason="Host authentication failed.")
            return
        await hub.attach_host(host_id, websocket)
        await websocket.send_json({"type": "authenticated", "host_id": host_id})
        while True:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > _MAX_MESSAGE_BYTES:
                await websocket.close(code=4400, reason="Message too large.")
                return
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Host message must be an object.")
            await hub.from_host(host_id, payload)
    except WebSocketDisconnect:
        pass
    except (asyncio.TimeoutError, ValueError, json.JSONDecodeError):
        try:
            await websocket.close(code=4400, reason="Invalid remote host message.")
        except Exception:
            pass
    finally:
        if host_id:
            await hub.detach_host(host_id, websocket)


async def _close_at_session_expiry(websocket: WebSocket, expires_at: int) -> None:
    await asyncio.sleep(max(0, float(expires_at) - time.time()))
    try:
        await websocket.close(code=4401, reason="Operator session expired.")
    except Exception:
        pass


@router.websocket("/ws/remote/operator/{host_id}")
async def remote_operator_socket(websocket: WebSocket, host_id: str):
    await websocket.accept()
    attached = False
    expiry_task: asyncio.Task | None = None
    command_times: list[float] = []
    try:
        if not _HOST_ID.fullmatch(host_id):
            await websocket.close(code=4400, reason="Invalid host ID.")
            return
        auth = await _first_message(websocket)
        session = verify_session(str(auth.get("access_token") or ""))
        if auth.get("type") != "authenticate" or not session:
            await websocket.close(code=4401, reason="Operator session expired.")
            return
        attached = await hub.attach_viewer(host_id, websocket)
        expiry_task = asyncio.create_task(
            _close_at_session_expiry(websocket, int(session.get("exp", 0)))
        )
        while True:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > 4096:
                await websocket.close(code=4400, reason="Command message too large.")
                return
            payload = json.loads(raw)
            session = verify_session(str(auth.get('access_token') or ''))
            if not session or int(session.get('exp', 0)) <= int(time.time()):
                await websocket.close(code=4401, reason='Operator session expired.')
                return
            if not isinstance(payload, dict) or payload.get("type") != "command":
                raise ValueError("Only remote fleet commands are accepted.")
            current = time.monotonic()
            command_times = [stamp for stamp in command_times if current - stamp < 10.0]
            if len(command_times) >= 12:
                await websocket.close(code=4429, reason="Remote command rate limit exceeded.")
                return
            command_times.append(current)
            queued = await hub.to_host(host_id, payload)
            await websocket.send_json({"type": "command_ack", "command": payload.get("command"),
                                       "queued": queued})
    except WebSocketDisconnect:
        pass
    except (asyncio.TimeoutError, ValueError, json.JSONDecodeError):
        try:
            await websocket.close(code=4400, reason="Invalid remote operator message.")
        except Exception:
            pass
    finally:
        if expiry_task is not None:
            expiry_task.cancel()
            try:
                await expiry_task
            except asyncio.CancelledError:
                pass
        if attached:
            await hub.detach_viewer(host_id, websocket)


class RemoteGatewayAgent:
    """Outbound WSS agent running beside the local MonkeyBot host API."""

    def __init__(
        self, relay_url: str, host_id: str, host_token: str,
        command_handler: Callable[[str], Awaitable[dict[str, Any]] | dict[str, Any]],
        fleet_supplier: Callable[[], list[dict[str, Any]]],
        thumbnail_supplier: Callable[[], list[dict[str, Any]]] | None = None,
        *, snapshot_interval: float = 5.0, thumbnail_interval: float = 10.0,
    ):
        # https:// pastes normalize to wss://; plain ws:// is loopback-only.
        self.relay_url = _normalize_relay_url(relay_url) + "/ws/remote/host"
        if not _HOST_ID.fullmatch(str(host_id)) or len(host_token) < 32:
            raise ValueError("A valid host ID and 32-character host token are required.")
        if not 1 <= snapshot_interval <= 60 or not 2 <= thumbnail_interval <= 120:
            raise ValueError("Remote relay intervals are outside the supported range.")
        self.host_id = host_id
        self.host_token = host_token
        self.command_handler = command_handler
        self.fleet_supplier = fleet_supplier
        self.thumbnail_supplier = thumbnail_supplier or (lambda: [])
        self.snapshot_interval = snapshot_interval
        self.thumbnail_interval = thumbnail_interval
        self._stop = asyncio.Event()
        self.connected = False
        self.last_error = ""

    async def _send_periodic(self, websocket) -> None:
        next_snapshot = 0.0
        next_thumbnail = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_snapshot:
                try:
                    instances = await asyncio.to_thread(self.fleet_supplier)
                except Exception:
                    instances = []
                if not isinstance(instances, list):
                    instances = []
                await websocket.send(json.dumps({"type": "fleet", "instances": instances[:2000]}, separators=(",", ":")))
                next_snapshot = now + self.snapshot_interval
            if now >= next_thumbnail:
                try:
                    thumbnails = await asyncio.to_thread(self.thumbnail_supplier)
                except Exception:
                    thumbnails = []
                for item in (thumbnails or [])[:24]:
                    if isinstance(item, dict):
                        payload = {"type": "thumbnail", **item}
                        encoded = json.dumps(payload, separators=(",", ":"))
                        if len(encoded.encode("utf-8")) <= _MAX_MESSAGE_BYTES:
                            await websocket.send(encoded)
                next_thumbnail = now + self.thumbnail_interval
            await asyncio.sleep(0.5)

    async def run_once(self) -> None:
        try:
            from websockets.asyncio.client import connect
        except ImportError:
            try:
                from websockets import connect
            except ImportError as exc:
                raise RuntimeError("Install uvicorn[standard] or the websockets package to use the remote relay agent.") from exc
        async with connect(self.relay_url, max_size=_MAX_MESSAGE_BYTES, ping_interval=20, ping_timeout=20) as websocket:
            await websocket.send(json.dumps({"type": "authenticate", "host_id": self.host_id,
                                             "token": self.host_token}))
            reply = json.loads(await asyncio.wait_for(websocket.recv(), timeout=8))
            if reply.get("type") != "authenticated":
                raise RuntimeError("Remote relay did not authenticate this host.")
            self.connected = True
            self.last_error = ""
            sender = asyncio.create_task(self._send_periodic(websocket))
            try:
                while not self._stop.is_set():
                    if sender.done() and not sender.cancelled() and sender.exception() is not None:
                        raise sender.exception()
                    try:
                        raw = await asyncio.wait_for(websocket.recv(), timeout=2.0)
                    except asyncio.TimeoutError:
                        continue
                    if len(str(raw).encode("utf-8")) > _MAX_MESSAGE_BYTES:
                        continue
                    payload = json.loads(raw)
                    if not isinstance(payload, dict) or payload.get("type") != "command":
                        continue
                    command = payload.get("command")
                    if command not in _COMMANDS:
                        continue
                    try:
                        if asyncio.iscoroutinefunction(self.command_handler):
                            result = await self.command_handler(command)
                        else:
                            # Fleet commands can run for minutes; never block
                            # the socket loop (pings, snapshots) behind them.
                            result = await asyncio.to_thread(self.command_handler, command)
                        if asyncio.iscoroutine(result):
                            result = await result
                        safe_result = result if isinstance(result, dict) else {"success": bool(result)}
                    except Exception as exc:
                        safe_result = {"success": False, "error": type(exc).__name__}
                    await websocket.send(json.dumps({
                        "type": "command_result", "command": command,
                        "request_id": str(payload.get("request_id") or "")[:64],
                        "result": safe_result,
                    }, separators=(",", ":")))
            finally:
                sender.cancel()
                try:
                    await sender
                except asyncio.CancelledError:
                    pass
                self.connected = False

    async def run_forever(self, *, stop_event: asyncio.Event | None = None) -> None:
        """Reconnect with bounded exponential backoff; no inbound host port is opened."""
        stopped = stop_event or self._stop
        delay = 1.0
        while not stopped.is_set():
            run_task = asyncio.create_task(self.run_once())
            stop_task = asyncio.create_task(stopped.wait())
            try:
                done, pending = await asyncio.wait(
                    {run_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
                )
            except asyncio.CancelledError:
                # Cancelling run_forever must not orphan the inner agent
                # task, which would keep reconnecting after Disconnect.
                run_task.cancel()
                stop_task.cancel()
                await asyncio.gather(run_task, stop_task, return_exceptions=True)
                raise
            if stop_task in done:
                run_task.cancel()
                await asyncio.gather(run_task, return_exceptions=True)
                break
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
            try:
                await run_task
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(60.0, delay * 2.0)

    def stop(self) -> None:
        self._stop.set()
        self.connected = False


def default_fleet_snapshot() -> list[dict[str, Any]]:
    """Return small, non-secret fleet metadata for remote dashboards."""
    from .fleet_command import fleet_status
    data = fleet_status()
    allowed = (
        "instance_id", "name", "status", "health", "current_task",
        "last_seen_at", "runtime_seen_at", "network_healthy", "adb_status",
    )
    result = []
    for item in data.get("instances", [])[:2000]:
        if not isinstance(item, dict):
            continue
        result.append({key: item.get(key) for key in allowed})
    return result


def default_thumbnail_snapshot() -> list[dict[str, Any]]:
    """Capture fresh managed-QEMU thumbnails over local QMP; fall back to stored relay frames."""
    import base64
    from pathlib import Path
    items = []
    captured: set[str] = set()

    # New Monkey Emulator guests expose QMP on 127.0.0.1 only. The capture
    # command writes a single compressed JPEG beneath the managed runtime
    # capture directory; never collect raw desktop or unrelated windows.
    try:
        from .monkey_emulator_manager import run_cli
        from .fleet_command import fleet_status
        runtime_rows = run_cli("instance-manager-status", timeout=40).get("instances") or []
        fleet_rows = fleet_status().get("instances") or []
        fleet_by_port = {
            int(row["adb_port"]): row for row in fleet_rows
            if isinstance(row, dict) and row.get("adb_port") is not None
            and str(row.get("adb_port")).isdigit()
        }
        for runtime_item in runtime_rows[:24]:
            if not isinstance(runtime_item, dict) or not runtime_item.get("running"):
                continue
            port = runtime_item.get("adb_port")
            fleet_item = fleet_by_port.get(int(port)) if port is not None and str(port).isdigit() else None
            if not fleet_item:
                continue
            instance_id = str(fleet_item.get("instance_id") or "")
            managed_id = str(runtime_item.get("id") or "")
            if not instance_id or not managed_id:
                continue
            capture_path = None
            try:
                response = run_cli(
                    "capture-frame", managed_id, "--format", "jpeg",
                    "--max-width", "480", timeout=18,
                )
                capture_path = Path(str(response.get("path") or ""))
                if not capture_path.is_file() or capture_path.is_symlink():
                    continue
                frame = capture_path.read_bytes()
                if not frame.startswith(b"\\xff\\xd8") or not frame or len(frame) > _MAX_THUMBNAIL_BYTES:
                    continue
                items.append({
                    "instance_id": instance_id, "mime": "image/jpeg",
                    "data": base64.b64encode(frame).decode("ascii"),
                })
                captured.add(instance_id)
            except Exception:
                # Older QEMU guests may not yet have a QMP port. Stored
                # screen frames remain the fallback for those slots.
                continue
            finally:
                if capture_path is not None:
                    try:
                        capture_path.unlink(missing_ok=True)
                    except OSError:
                        pass
    except Exception:
        pass

    try:
        from .database import connect
        with connect() as db:
            rows = db.execute(
                "SELECT instance_id,frame,mime_type,screen_state,captured_at "
                "FROM instance_screen_frames ORDER BY captured_at DESC LIMIT 24"
            ).fetchall()
            for row in rows:
                instance_id = str(row["instance_id"])
                if instance_id in captured:
                    continue
                frame = bytes(row["frame"])
                if len(frame) > _MAX_THUMBNAIL_BYTES or row["mime_type"] not in {"image/jpeg", "image/webp"}:
                    continue
                items.append({
                    "instance_id": instance_id,
                    "mime": str(row["mime_type"]),
                    "screen_state": str(row["screen_state"] or "")[:80],
                    "captured_at": str(row["captured_at"] or "")[:40],
                    "data": base64.b64encode(frame).decode("ascii"),
                })
                if len(items) >= 24:
                    break
    except Exception:
        pass
    return items[:24]


def _managed_qemu_instances() -> list[dict[str, Any]]:
    """Inventory of Monkey Emulator (managed QEMU) guests with stable IDs.

    Rows without a well-formed ID are dropped: every caller passes the ID
    back into the emulator CLI, so an unvalidated value must never reach it.
    """
    from .monkey_emulator_manager import run_cli

    rows = run_cli("instance-manager-status", timeout=40).get("instances") or []
    return [
        row for row in rows
        if isinstance(row, dict) and _INSTANCE_ID.fullmatch(str(row.get("id") or ""))
    ]


def _restart_managed_qemu(instance_id: str) -> dict[str, Any]:
    """Gracefully stop then restart one managed QEMU guest by validated ID."""
    if not _INSTANCE_ID.fullmatch(str(instance_id or "")):
        raise ValueError("Managed QEMU instance ID is not well-formed.")
    from .monkey_emulator_manager import run_cli

    stopped = run_cli("stop", instance_id, timeout=90)
    started = run_cli("start", instance_id, "--boot-timeout", "300", timeout=480)
    return {"stopped": stopped, "started": started}


def execute_allowlisted_fleet_command(command: str) -> dict[str, Any]:
    """Map remote controls to audited automation controls and managed-QEMU lifecycle."""
    if command not in _COMMANDS:
        raise ValueError("Remote fleet command is not allowlisted.")

    managed_rows: list[dict[str, Any]] = []
    inventory_error = None
    try:
        managed_rows = _managed_qemu_instances()
    except Exception as exc:
        inventory_error = type(exc).__name__

    if command == "stop_all":
        from .fleet_command import emergency_pause_fleet
        paused = emergency_pause_fleet()
        stopped = []
        for item in managed_rows:
            if not item.get("running"):
                continue
            instance_id = str(item["id"])
            try:
                from .monkey_emulator_manager import run_cli
                stopped.append({"instance_id": instance_id, "result": run_cli("stop", instance_id, timeout=90)})
            except Exception as exc:
                stopped.append({"instance_id": instance_id, "error": type(exc).__name__})
        return {
            "success": True, "command": command, "automation_pause": paused,
            "managed_qemu": stopped, "inventory_error": inventory_error,
            "note": "Automation is paused for all registered nests. Monkey Emulator guests are stopped gracefully. LDPlayer/BlueStacks/MEmu/Nox and other external emulator processes are not terminated.",
        }

    if command == "restart_frozen_nests":
        from .fleet_command import fleet_status, recover_slot_after_navigation_failure
        frozen = [
            item for item in fleet_status().get("instances", [])
            if isinstance(item, dict) and (item.get("vision_telemetry") or {}).get("freeze_detected")
        ]
        managed_by_port = {
            int(row["adb_port"]): row for row in managed_rows
            if row.get("adb_port") is not None and str(row.get("adb_port")).isdigit()
        }
        results = []
        for item in frozen:
            instance_id = str(item.get("instance_id") or "")
            port = item.get("adb_port")
            managed = managed_by_port.get(int(port)) if port is not None and str(port).isdigit() else None
            if managed:
                try:
                    results.append({
                        "instance_id": instance_id,
                        "managed_runtime_id": str(managed["id"]),
                        "result": _restart_managed_qemu(str(managed["id"])),
                    })
                except Exception as exc:
                    results.append({
                        "instance_id": instance_id,
                        "managed_runtime_id": str(managed["id"]),
                        "error": type(exc).__name__,
                    })
            else:
                # Third-party emulators are never killed or restarted. Use the
                # existing single-slot, allowlisted navigation/ADB recovery only.
                try:
                    recovery = recover_slot_after_navigation_failure(
                        instance_id, "Vision watchdog verified an emulator freeze."
                    )
                except Exception as exc:
                    recovery = {"attempted": False, "recovered": False,
                                "error": type(exc).__name__}
                results.append({
                    "instance_id": instance_id,
                    "result": recovery,
                    "note": "External emulator ownership is not verified; no process restart was attempted.",
                })
        return {"success": True, "command": command, "results": results,
                "inventory_error": inventory_error}

    results = []
    managed_ids = {str(item["id"]) for item in managed_rows}
    for item in managed_rows:
        if item.get("running"):
            continue
        instance_id = str(item["id"])
        try:
            from .monkey_emulator_manager import run_cli
            started = run_cli("start", instance_id, "--boot-timeout", "300", timeout=480)
            results.append({"managed_runtime_id": instance_id, "result": started})
        except Exception as exc:
            results.append({"managed_runtime_id": instance_id, "error": type(exc).__name__})
    from .resource_capacity import host_resources, plan_rotation_capacity
    from .database import connect
    from .main import start_instance_bot
    running_count = sum(1 for item in managed_rows if item.get("running"))
    candidates = [item for item in managed_rows if not item.get("running")]
    results = []
    started_ids: list[str] = []
    deferred_ids: list[str] = []
    host_snapshot = host_resources()
    if candidates:
        try:
            plan = plan_rotation_capacity(max(1, len(candidates)), host_snapshot)
            safe_to_start = max(0, min(
                int(plan["memory_capacity"]),
                int(plan["cpu_capacity"]) - running_count,
            ))
        except (RuntimeError, ValueError, TypeError):
            safe_to_start = 0
            plan = {"admitted": False, "reason": "CPU/RAM telemetry unavailable"}
        for item in candidates:
            instance_id = str(item["id"])
            if len(started_ids) >= safe_to_start:
                deferred_ids.append(instance_id)
                continue
            try:
                # Re-sample before each launch so a long boot does not cause a
                # stale one-time admission decision to start a whole fleet.
                fresh = host_resources()
                fresh_plan = plan_rotation_capacity(1, fresh)
                if int(fresh_plan["effective_concurrency"]) < 1:
                    deferred_ids.append(instance_id)
                    continue
                from .monkey_emulator_manager import run_cli
                started = run_cli("start", instance_id, "--boot-timeout", "300", timeout=480)
                results.append({"managed_runtime_id": instance_id, "result": started})
                started_ids.append(instance_id)
            except Exception as exc:
                results.append({"managed_runtime_id": instance_id, "error": type(exc).__name__})
                deferred_ids.append(instance_id)
    with connect() as db:
        rows = db.execute(
            "SELECT id FROM android_instances WHERE status='online' "
            "AND (provider IS NULL OR provider NOT LIKE '%(retired)') ORDER BY name"
        ).fetchall()
    # Existing worker schedulers keep their own CPU/RAM admission controls.
    # This endpoint only starts a conservative QEMU batch and reports the rest.
    for row in rows:
        instance_id = str(row["id"])
        try:
            results.append({"instance_id": instance_id, "result": start_instance_bot(instance_id)})
        except Exception as exc:
            results.append({"instance_id": instance_id, "error": type(exc).__name__})
    return {
        "success": True, "command": command, "results": results,
        "managed_runtime_count": len(managed_ids), "inventory_error": inventory_error,
        "managed_qemu_started": started_ids, "managed_qemu_deferred": deferred_ids,
        "host_capacity_snapshot": host_snapshot,
    }


def configured_remote_agent() -> RemoteGatewayAgent | None:
    """Create the outbound agent only when an operator explicitly enables it."""
    if _config_value("enabled", "MONKEY_BOT_REMOTE_AGENT_ENABLED").lower() not in {"1", "true", "yes"}:
        return None
    relay_url = _config_value("relay_url", "MONKEY_BOT_REMOTE_GATEWAY_URL")
    host_id = _config_value("host_id", "MONKEY_BOT_REMOTE_HOST_ID")
    host_token = _config_value("host_token", "MONKEY_BOT_REMOTE_HOST_TOKEN")
    if not relay_url or not host_id or not host_token:
        raise RuntimeError(
            "Remote agent is enabled but MONKEY_BOT_REMOTE_GATEWAY_URL, "
            "MONKEY_BOT_REMOTE_HOST_ID or MONKEY_BOT_REMOTE_HOST_TOKEN is missing."
        )
    return RemoteGatewayAgent(
        relay_url, host_id, host_token, execute_allowlisted_fleet_command,
        default_fleet_snapshot, default_thumbnail_snapshot,
    )
