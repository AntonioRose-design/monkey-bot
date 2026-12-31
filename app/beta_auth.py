"""Discord OAuth2 and signed 48-hour beta sessions for MonkeyBot.

All successful authentication grants access to the full test build. This module
has no feature-tier or per-routine entitlement checks.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request as URLRequest, urlopen

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/auth", tags=["authentication"])
logger = logging.getLogger(__name__)
SESSION_TTL_SECONDS = 48 * 60 * 60


def _is_loopback_hostname(hostname: str | None) -> bool:
    """Recognize localhost plus numeric/IP loopback hosts for local desktop OAuth."""
    normalized = str(hostname or "").strip().strip("[]").rstrip(".").casefold()
    if normalized in {"localhost", "127.0.0"}:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False
# SHA-256 of a previously shipped hardcoded default beta access key. That key
# appeared in this public repository, so it is compromised and must never
# authenticate again. Only its hash is kept, as a denylist entry used to
# detect and rotate stored/configured copies during bootstrap.
_COMPROMISED_BETA_ACCESS_KEY_SHA256 = (
    "cc22bb2d2903de1c4c4c9356c057e493b7850b034dd9122977b009824c045526"
)


def is_compromised_beta_access_key(value: object) -> bool:
    """Return True if ``value`` is the compromised former default beta key."""
    candidate = str(value or "").strip()
    if not candidate:
        return False
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, _COMPROMISED_BETA_ACCESS_KEY_SHA256)


def generate_beta_access_key() -> str:
    """Generate a fresh per-install beta access key (256 bits of entropy)."""
    return secrets.token_urlsafe(32)


def resolve_beta_access_key(*candidates: object) -> str:
    """Return the first usable candidate key, otherwise generate a new one.

    Empty candidates and the compromised former default are skipped, so a
    stored or environment-provided copy of the old default is rotated to a
    fresh per-install key instead of remaining valid. Callers persist the
    result (desktop_auth.json) and overwrite the environment, so an operator
    who explicitly configured the old default in the environment must update
    that environment value to the rotated key if they rely on it elsewhere.
    """
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value and not is_compromised_beta_access_key(value):
            return value
    return generate_beta_access_key()

STATE_COOKIE = "monkeybot_oauth_state"
SESSION_COOKIE = "monkeybot_session"


class BetaAccessInput(BaseModel):
    access_key: str = Field(min_length=1, max_length=512)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _session_secret() -> bytes:
    # Fail closed: only a dedicated session secret may sign sessions. The
    # beta access key and Discord client secret are credentials for other
    # purposes and must not double as the signing key. Every supported
    # launch path guarantees MONKEY_BOT_SESSION_SECRET before serving:
    # app startup (_bootstrap_desktop_auth) and the desktop/Linux launchers
    # (_ensure_local_desktop_auth) generate and persist one if unset.
    configured = os.getenv("MONKEY_BOT_SESSION_SECRET", "").strip()
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Authentication is not configured. Set MONKEY_BOT_SESSION_SECRET to a long, private signing secret.",
        )
    return configured.encode("utf-8")


def issue_session_token(subject: str, provider: str, display_name: str = "") -> tuple[str, int]:
    now = int(time.time())
    payload = {
        "iss": "monkey-bot",
        "sub": str(subject)[:128],
        "provider": str(provider)[:24],
        "name": str(display_name)[:100],
        "iat": now,
        "exp": now + SESSION_TTL_SECONDS,
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = "mb1." + encoded
    signature = hmac.new(_session_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return signing_input + "." + _b64encode(signature), payload["exp"]


def verify_session_token(token: str) -> dict | None:
    try:
        prefix, encoded, supplied_signature = str(token or "").split(".", 2)
        if prefix != "mb1":
            return None
        signing_input = prefix + "." + encoded
        expected = hmac.new(_session_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
        actual = _b64decode(supplied_signature)
        if not hmac.compare_digest(expected, actual):
            return None
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
        now = int(time.time())
        if (
            payload.get("iss") != "monkey-bot"
            or not isinstance(payload.get("exp"), int)
            or payload["exp"] <= now
            or not isinstance(payload.get("sub"), str)
            or not payload["sub"]
        ):
            return None
        return payload
    except (ValueError, TypeError, KeyError, UnicodeDecodeError, json.JSONDecodeError, HTTPException):
        return None


def is_authorized_bearer(supplied: str, configured_api_token: str = "") -> bool:
    token = str(supplied or "")
    if not token:
        return False
    if configured_api_token and hmac.compare_digest(token, configured_api_token):
        return True
    return verify_session_token(token) is not None


def _migrate_legacy_portal(raw: str) -> str:
    """Exact legacy portal host -> Multiverse portal (pre-rename enrolled machines)."""
    parsed = urlparse(raw)
    if (parsed.hostname or "").lower() == "accountmaster" + ".pages.dev":
        return urlunparse((parsed.scheme, "ant-legion-multiverse.pages.dev",
                           parsed.path, parsed.params, parsed.query, parsed.fragment))
    return raw


def _validate_return_target(request: Request, candidate: str = "") -> str:
    """Resolve a safe post-OAuth destination; cross-origin redirects require an allowlist."""
    configured_fallback = os.getenv("MONKEY_BOT_AUTH_SUCCESS_REDIRECT", "").strip()
    fallback = configured_fallback or (str(request.base_url).rstrip("/") + "/")
    raw = _migrate_legacy_portal(str(candidate or fallback).strip())
    parsed = urlparse(raw)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="OAuth return URL must be an absolute HTTP(S) URL without credentials.")
    if parsed.scheme != "https" and not _is_loopback_hostname(parsed.hostname):
        raise HTTPException(status_code=400, detail="OAuth return URL must use HTTPS except for localhost.")
    if candidate:
        allowed_origins = {
            value.strip().rstrip("/")
            for value in os.getenv("MONKEY_BOT_AUTH_ALLOWED_REDIRECTS", "").split(",")
            if value.strip()
        }
        # Enrolled machines pre-rename: an allowlist still naming the exact
        # legacy portal origin also allows the Multiverse portal origin.
        if "https://accountmaster" + ".pages.dev" in {item.lower() for item in allowed_origins}:
            allowed_origins.add("https://ant-legion-multiverse.pages.dev")
        origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        local_loopback = _is_loopback_hostname(parsed.hostname)
        if not local_loopback and origin not in {item.lower() for item in allowed_origins}:
            raise HTTPException(status_code=403, detail="This OAuth return origin is not in MONKEY_BOT_AUTH_ALLOWED_REDIRECTS.")
    # Return destinations intentionally drop query and fragment values supplied
    # by the caller; the session fragment is generated only after OAuth succeeds.
    clean_path = parsed.path or "/"
    return urlunparse((parsed.scheme, parsed.netloc, clean_path, "", "", ""))


def _oauth_state_cookie(state: str, return_target: str) -> str:
    payload = state + "." + _b64encode(return_target.encode("utf-8"))
    signature = hmac.new(_session_secret(), payload.encode("ascii"), hashlib.sha256).digest()
    return payload + "." + _b64encode(signature)


def _verify_oauth_state_cookie(cookie_value: str, supplied_state: str) -> str | None:
    try:
        state, encoded_target, supplied_signature = str(cookie_value or "").split(".", 2)
        if not state or not hmac.compare_digest(state, str(supplied_state or "")):
            return None
        payload = state + "." + encoded_target
        expected = hmac.new(_session_secret(), payload.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(supplied_signature)):
            return None
        target = _b64decode(encoded_target).decode("utf-8")
        if not target:
            return None
        return target
    except (ValueError, TypeError, UnicodeDecodeError, HTTPException):
        return None


def _discord_config() -> tuple[str, str, str]:
    client_id = os.getenv("DISCORD_CLIENT_ID", "").strip()
    client_secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
    redirect_uri = os.getenv("DISCORD_REDIRECT_URI", "").strip()
    if not client_id or not client_secret or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail="Discord sign-in is not configured. Set DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, and DISCORD_REDIRECT_URI.",
        )
    parsed = urlparse(redirect_uri)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise HTTPException(status_code=503, detail="DISCORD_REDIRECT_URI must be an absolute HTTP(S) URL.")
    if parsed.scheme != "https" and not _is_loopback_hostname(parsed.hostname):
        raise HTTPException(status_code=503, detail="Discord redirect URI must use HTTPS except for localhost.")
    return client_id, client_secret, redirect_uri


def _discord_json(url: str, data: dict | None = None, bearer: str | None = None) -> dict:
    body = urlencode(data).encode("utf-8") if data is not None else None
    headers = {"Accept": "application/json", "User-Agent": "MonkeyBot-Beta/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    request = URLRequest(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urlopen(request, timeout=12) as response:
            result = json.loads(response.read(1024 * 128).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Discord OAuth request failed; no session was issued.") from exc
    if not isinstance(result, dict):
        raise HTTPException(status_code=502, detail="Discord returned an invalid authentication response.")
    return result


LOCAL_GUEST_ALLOWED_ORIGINS = frozenset({
    "https://ant-legion-multiverse.pages.dev",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
})


def _is_local_guest_request(request: Request) -> bool:
    """Allow guest sessions only to loopback peers and trusted local app origins."""
    client_host = request.client.host if request.client else ""
    normalized_client = client_host.split("%", 1)[0].strip().strip("[]")
    try:
        client_ip = ipaddress.ip_address(normalized_client)
        # Windows may report IPv4 loopback peers as IPv4-mapped IPv6 addresses.
        if isinstance(client_ip, ipaddress.IPv6Address) and client_ip.ipv4_mapped:
            client_ip = client_ip.ipv4_mapped
        is_loopback = client_ip.is_loopback
    except ValueError:
        is_loopback = normalized_client.casefold() == "localhost"
    request_host = str(request.url.hostname or "").strip().strip("[]").rstrip(".").casefold()
    is_local_host = request_host == "localhost" or _is_loopback_hostname(request_host)
    if not is_loopback or not is_local_host:
        return False

    origin = request.headers.get("origin", "").strip()
    if origin:
        parsed_origin = urlparse(origin)
        normalized_origin = f"{parsed_origin.scheme.casefold()}://{parsed_origin.netloc.casefold()}"
        same_origin = (
            parsed_origin.scheme.casefold() == request.url.scheme.casefold()
            and parsed_origin.netloc.casefold() == request.url.netloc.casefold()
            and parsed_origin.path in {"", "/"}
            and not parsed_origin.query
            and not parsed_origin.fragment
            and not parsed_origin.username
            and not parsed_origin.password
        )
        configured_origins = {
            value.strip().rstrip("/").casefold()
            for value in os.getenv("MONKEY_BOT_GUEST_ALLOWED_ORIGINS", "").split(",")
            if value.strip()
        }
        trusted_origin = normalized_origin in LOCAL_GUEST_ALLOWED_ORIGINS or normalized_origin in configured_origins
        if not same_origin and not trusted_origin:
            return False
    return True


@router.get("/options")
def auth_options(request: Request):
    client_id = os.getenv("DISCORD_CLIENT_ID", "").strip()
    client_secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
    redirect_uri = os.getenv("DISCORD_REDIRECT_URI", "").strip()
    return {
        "beta_key_enabled": bool(os.getenv("MONKEY_BOT_BETA_ACCESS_KEY", "").strip())
        and not is_compromised_beta_access_key(os.getenv("MONKEY_BOT_BETA_ACCESS_KEY", "")),
        "discord_enabled": bool(client_id and client_secret and redirect_uri),
        "discord_access_mode": discord_access_mode(),
        "guest_mode_enabled": _is_local_guest_request(request),
        "discord_redirect_uri": os.getenv("DISCORD_REDIRECT_URI", "").strip(),
        "session_hours": 48,
    }


@router.post("/beta-key")
@router.post("/beta")
def beta_access(payload: BetaAccessInput):
    expected = os.getenv("MONKEY_BOT_BETA_ACCESS_KEY", "").strip()
    if not expected or is_compromised_beta_access_key(expected):
        # The former hardcoded default is compromised; never accept it, even
        # if an operator still has it configured in the environment.
        raise HTTPException(status_code=503, detail="Beta Access Key sign-in is disabled until a private MONKEY_BOT_BETA_ACCESS_KEY is configured.")
    if not hmac.compare_digest(payload.access_key, expected):
        raise HTTPException(status_code=401, detail="That Beta Access Key is not valid.")
    token, expires_at = issue_session_token("beta-access", "beta")
    return {
        "session_token": token,
        "expires_at": expires_at,
        "expires_at_iso": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        "expires_in": SESSION_TTL_SECONDS,
        "features_unlocked": "all",
    }


def _discord_error_redirect(request: Request, message: str, return_target: str = "") -> RedirectResponse:
    """Return OAuth failures to the login screen rather than rendering an API JSON page."""
    safe_target = ""
    if return_target:
        try:
            safe_target = _validate_return_target(request, return_target)
        except HTTPException:
            safe_target = ""
    error = str(message or "Discord sign-in failed. Please try again.")[:240]
    if safe_target:
        parsed = urlparse(safe_target)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["auth_error"] = error
        redirect_url = urlunparse(parsed._replace(query=urlencode(query), fragment=""))
    else:
        redirect_url = "/?" + urlencode({"auth_error": error})
    response = RedirectResponse(redirect_url, status_code=302)
    response.delete_cookie(STATE_COOKIE, path="/api/auth/discord")
    return response


@router.get("/discord/login")
@router.get("/discord/start")
def discord_start(request: Request, return_to: str = ""):
    try:
        client_id, _client_secret, redirect_uri = _discord_config()
        if os.getenv("MONKEY_BOT_DESKTOP", "").strip() == "1":
            callback = urlparse(redirect_uri)
            if _is_loopback_hostname(callback.hostname):
                callback_origin = urlunparse((callback.scheme, callback.netloc, "/", "", "", ""))
                # Preserve the origin that opened the login screen. OAuth state
                # cookies must be created on the registered callback host, so
                # bounce a 127.0.0.1 (or alternate loopback) launch to that host
                # before creating state. The signed session returns in the URL
                # fragment to the original origin after Discord completes.
                requested_origin = urlunparse((
                    request.url.scheme, request.url.netloc, "/", "", "", ""
                ))
                return_target = _validate_return_target(
                    request, return_to or requested_origin
                )
                if (
                    request.url.scheme.casefold() != callback.scheme.casefold()
                    or (request.url.netloc or "").casefold() != (callback.netloc or "").casefold()
                ):
                    canonical_login = callback_origin.rstrip("/") + "/api/auth/discord/login"
                    return RedirectResponse(
                        canonical_login + "?" + urlencode({"return_to": return_target}),
                        status_code=302,
                    )
            else:
                return_target = _validate_return_target(request, return_to)
        else:
            return_target = _validate_return_target(request, return_to)
        state = secrets.token_urlsafe(32)
        query = urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "identify",
            "state": state,
            "prompt": "consent",
        })
        response = RedirectResponse("https://discord.com/oauth2/authorize?" + query, status_code=302)
        response.set_cookie(
            STATE_COOKIE, _oauth_state_cookie(state, return_target), max_age=600, httponly=True,
            secure=redirect_uri.startswith("https://"), samesite="lax", path="/api/auth/discord",
        )
        return response
    except HTTPException as exc:
        return _discord_error_redirect(request, str(exc.detail))
    except Exception:
        return _discord_error_redirect(request, "Discord sign-in could not be started. Check the host OAuth configuration.")


def _discord_allowlist() -> set[str]:
    return {
        item.strip()
        for item in os.getenv("DISCORD_ALLOWED_USER_IDS", "").split(",")
        if item.strip()
    }


def _discord_owner_path() -> Path:
    configured = os.getenv("MONKEY_BOT_DISCORD_OWNER_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[1] / "data" / "discord_owner.json"


def _persisted_discord_owner() -> str:
    try:
        value = json.loads(_discord_owner_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    if isinstance(value, dict):
        return str(value.get("discord_user_id") or "").strip()
    return ""


def _claim_discord_owner(discord_id: str) -> bool:
    """Atomically record the first Discord signer as this install's owner.

    Returns True when ``discord_id`` is (now) the recorded owner. The
    exclusive create means two simultaneous first sign-ins cannot both win:
    the loser re-reads the file and is compared against the winner.
    """
    path = _discord_owner_path()
    payload = json.dumps(
        {"discord_user_id": discord_id, "claimed_at": int(time.time())},
        separators=(",", ":"),
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _persisted_discord_owner() == discord_id
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
    except OSError:
        return False
    return True


def discord_access_mode() -> str:
    """Describe who may sign in with Discord, without exposing any user ID."""
    if _discord_allowlist():
        return "allowlist"
    if os.getenv("DISCORD_OWNER_USER_ID", "").strip():
        return "owner"
    if os.getenv("DISCORD_OPEN_BETA", "").strip() == "1":
        return "open_beta"
    if _persisted_discord_owner():
        return "owner_claimed"
    return "owner_bootstrap"


def _authorize_discord_user(discord_id: str) -> None:
    """Fail closed unless this Discord account is explicitly admitted.

    Admission, in order: the ``DISCORD_ALLOWED_USER_IDS`` allowlist, an
    explicit ``DISCORD_OWNER_USER_ID``, an explicitly opted-in open beta
    (``DISCORD_OPEN_BETA=1``), or the persisted owner. When none of those
    is configured, the first successful Discord sign-in claims ownership
    of this install (owner bootstrap) so the operator is never locked
    out, and every later, different account is denied until the operator
    configures an allowlist. An empty allowlist therefore no longer
    admits any Discord account to a full session.
    """
    allowlist = _discord_allowlist()
    owner = os.getenv("DISCORD_OWNER_USER_ID", "").strip()
    if allowlist or owner:
        if discord_id in allowlist or (owner and discord_id == owner):
            return
        raise HTTPException(
            status_code=403,
            detail="This Discord account is not on the beta access allowlist.",
        )
    if os.getenv("DISCORD_OPEN_BETA", "").strip() == "1":
        logger.warning(
            "DISCORD_OPEN_BETA=1: any Discord account can sign in with full "
            "beta access. Set DISCORD_ALLOWED_USER_IDS to restrict sign-in."
        )
        return
    persisted = _persisted_discord_owner()
    if persisted:
        if discord_id == persisted:
            return
        raise HTTPException(
            status_code=403,
            detail=(
                "This MonkeyBot install is already claimed by its owner. "
                "Ask the operator to add your Discord user ID to "
                "DISCORD_ALLOWED_USER_IDS."
            ),
        )
    if _claim_discord_owner(discord_id):
        logger.warning(
            "Discord owner bootstrap: first Discord sign-in claimed this "
            "MonkeyBot install. Set DISCORD_ALLOWED_USER_IDS to admit "
            "additional accounts."
        )
        return
    raise HTTPException(
        status_code=503,
        detail=(
            "Discord sign-in could not record this install's owner. Set "
            "DISCORD_ALLOWED_USER_IDS or DISCORD_OWNER_USER_ID, then retry."
        ),
    )

@router.get("/discord/callback")
def discord_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    return_target = ""
    try:
        if error:
            raise HTTPException(status_code=401, detail="Discord sign-in was cancelled or denied.")
        cookie_state = request.cookies.get(STATE_COOKIE, "")
        return_target = _verify_oauth_state_cookie(cookie_state, state) or ""
        if not state or not return_target:
            raise HTTPException(status_code=400, detail="Discord OAuth state did not match or its return URL was altered; restart sign-in.")
        if not code:
            raise HTTPException(status_code=400, detail="Discord did not return an authorization code.")
        client_id, client_secret, redirect_uri = _discord_config()
        callback = urlparse(redirect_uri)
        if os.getenv("MONKEY_BOT_DESKTOP", "").strip() == "1" and _is_loopback_hostname(callback.hostname):
            request_port = request.url.port or (443 if request.url.scheme == "https" else 80)
            callback_port = callback.port or (443 if callback.scheme == "https" else 80)
            callback_host = str(callback.hostname or "").casefold()
            request_host = str(request.url.hostname or "").casefold()
            # Discord normally returns to the registered callback host. Permit
            # either supported loopback spelling when a valid signed state
            # cookie is present; the signed session still returns only to the
            # origin captured at login initiation.
            same_loopback_host = (
                request_host == callback_host
                or (
                    _is_loopback_hostname(request_host)
                    and _is_loopback_hostname(callback_host)
                )
            )
            if (
                request.url.scheme.casefold() != callback.scheme.casefold()
                or not same_loopback_host
                or request_port != callback_port
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Discord returned to a different local origin; restart sign-in from MonkeyBot Desktop.",
                )
        token_response = _discord_json("https://discord.com/api/oauth2/token", {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        })
        access_token = str(token_response.get("access_token") or "")
        if not access_token:
            raise HTTPException(status_code=502, detail="Discord did not issue an access token.")
        profile = _discord_json("https://discord.com/api/users/@me", bearer=access_token)
        discord_id = str(profile.get("id") or "")
        if not discord_id:
            raise HTTPException(status_code=502, detail="Discord identity could not be verified.")
        _authorize_discord_user(discord_id)
        display_name = str(profile.get("global_name") or profile.get("username") or "Discord user")
        signed_token, expires_at = issue_session_token(discord_id, "discord", display_name)
        target = _validate_return_target(request, return_target)
        parsed_target = urlparse(target)
        fragment = urlencode({"monkey-bot-session": signed_token, "expires": str(expires_at)})
        redirect_url = urlunparse(parsed_target._replace(fragment=fragment))
        response = RedirectResponse(redirect_url, status_code=302)
        # Omitting Domain deliberately creates a host-only cookie on the callback
        # origin (localhost for MonkeyBot Desktop), not a shared 127.0.0.1 cookie.
        response.set_cookie(
            SESSION_COOKIE, signed_token, max_age=SESSION_TTL_SECONDS, httponly=True,
            secure=request.url.scheme == "https", samesite="lax", path="/",
        )
        response.delete_cookie(STATE_COOKIE, path="/api/auth/discord")
        return response
    except HTTPException as exc:
        return _discord_error_redirect(request, str(exc.detail), return_target)
    except Exception:
        return _discord_error_redirect(request, "Discord sign-in failed unexpectedly. No session was issued.", return_target)


@router.post("/guest")
def guest_access(request: Request):
    """Issue a full 48-hour session to a loopback-only local MonkeyBot instance."""
    if not _is_local_guest_request(request):
        raise HTTPException(
            status_code=403,
            detail="Guest Mode is available only through a local MonkeyBot instance using localhost.",
        )
    token, expires_at = issue_session_token("local-desktop-guest", "guest", "Desktop Guest")
    return {
        "session_token": token,
        "expires_at": expires_at,
        "expires_at_iso": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        "expires_in": SESSION_TTL_SECONDS,
        "features_unlocked": "all",
        "provider": "guest",
    }


@router.get("/verify")
def verify_auth(request: Request):
    authorization = request.headers.get("authorization", "")
    supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    supplied = supplied or request.cookies.get(SESSION_COOKIE, "")
    payload = verify_session_token(supplied)
    if payload is None:
        raise HTTPException(status_code=401, detail="Beta session is invalid or expired.")
    return {
        "valid": True,
        "expires_at": payload["exp"],
        "provider": payload.get("provider", ""),
        "features_unlocked": "all",
    }
