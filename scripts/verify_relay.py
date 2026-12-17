#!/usr/bin/env python3
"""Non-destructively verify the configured remote relay's HTTPS login endpoint."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def main() -> int:
    base = os.getenv("MONKEY_BOT_REMOTE_GATEWAY_URL", "").strip().rstrip("/")
    token = os.getenv("MONKEY_BOT_REMOTE_OPERATOR_TOKEN", "")
    pin = os.getenv("MONKEY_BOT_REMOTE_OPERATOR_PIN", "")
    if not base or not token or not pin:
        print(json.dumps({
            "ok": False,
            "configured": False,
            "message": "Set MONKEY_BOT_REMOTE_GATEWAY_URL, MONKEY_BOT_REMOTE_OPERATOR_TOKEN and MONKEY_BOT_REMOTE_OPERATOR_PIN in the current shell.",
        }, indent=2), file=sys.stderr)
        return 2

    try:
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("Relay URL must be an absolute HTTPS URL.")
        loopback = parsed.hostname.lower() in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "https" and not loopback:
            raise ValueError("Non-loopback relay URLs must use HTTPS.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Relay URL must not embed credentials, query strings or fragments.")
        payload = json.dumps({"token": token, "pin": pin}).encode("utf-8")
        request = urllib.request.Request(
            base + "/api/remote/session",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read(64 * 1024 + 1)
            if len(body) > 64 * 1024:
                raise RuntimeError("Relay response exceeded the 64 KiB safety limit.")
            result = json.loads(body.decode("utf-8"))
            status = int(response.status)
        access_token = result.get("access_token") if isinstance(result, dict) else None
        hosts = result.get("hosts") if isinstance(result, dict) else None
        if status != 200 or not isinstance(access_token, str) or not access_token:
            raise RuntimeError("Relay did not issue an authenticated operator session.")
        print(json.dumps({
            "ok": True,
            "configured": True,
            "transport": "HTTPS" if parsed.scheme == "https" else "loopback HTTP",
            "authenticated": True,
            "session_ttl_seconds": int(result.get("expires_in") or 0),
            "enrolled_host_count": len(hosts) if isinstance(hosts, list) else 0,
            "session_token_printed": False,
            "message": "Relay login endpoint and operator token/PIN authentication passed. This check does not claim a host is online.",
        }, indent=2))
        return 0
    except urllib.error.HTTPError as exc:
        message = "Relay authentication failed (HTTP " + str(exc.code) + ")."
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        message = str(exc)[:500]
    print(json.dumps({"ok": False, "configured": True, "error": message}, indent=2), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
