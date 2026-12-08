"""Android-side runtime check-in client for Termux or another Python Android runtime.

This reports that this process is running inside the Android environment. It does
not inspect or control the game, and it is not a native Android APK/service.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen


def is_android_runtime(environ: dict[str, str] | None = None) -> bool:
    """Return whether Android runtime markers are present.

    Termux exposes ANDROID_ROOT/ANDROID_DATA, and Android provides getprop.
    A plain Linux host (including ChromeOS Linux) should fail this check.
    """
    environment = os.environ if environ is None else environ
    if environment.get("ANDROID_ROOT") or environment.get("ANDROID_DATA"):
        return True
    return shutil.which("getprop") is not None


@dataclass(frozen=True)
class Config:
    base_url: str
    instance_id: str
    token: str
    interval_seconds: int = 60
    timeout_seconds: int = 10

    @classmethod
    def from_env(cls) -> "Config":
        base_url = os.environ.get("MONKEY_BOT_URL", "").strip().rstrip("/")
        instance_id = os.environ.get("MONKEY_BOT_INSTANCE_ID", "").strip()
        token = os.environ.get("MONKEY_BOT_HEARTBEAT_TOKEN", "").strip()
        if not base_url or not instance_id or not token:
            raise ValueError(
                "Set MONKEY_BOT_URL, MONKEY_BOT_INSTANCE_ID, and "
                "MONKEY_BOT_HEARTBEAT_TOKEN."
            )
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MONKEY_BOT_URL must be an absolute HTTP(S) URL.")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS except for local loopback testing.")
        try:
            interval = int(os.environ.get("MONKEY_BOT_RUNTIME_INTERVAL", "60"))
            timeout = int(os.environ.get("MONKEY_BOT_RUNTIME_TIMEOUT", "10"))
        except ValueError as exc:
            raise ValueError("Runtime interval and timeout must be integers.") from exc
        if not 15 <= interval <= 3600:
            raise ValueError("Runtime interval must be between 15 and 3600 seconds.")
        if not 1 <= timeout <= 60:
            raise ValueError("Runtime timeout must be between 1 and 60 seconds.")
        return cls(base_url, instance_id, token, interval, timeout)


def send_runtime_heartbeat(config: Config) -> dict:
    url = (
        f"{config.base_url}/api/instances/"
        f"{quote(config.instance_id, safe='')}/runtime-heartbeat"
    )
    request = Request(
        url,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {config.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=config.timeout_seconds) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Runtime heartbeat returned HTTP {response.status}.")
        return json.loads(response.read().decode("utf-8"))


def run(config: Config) -> None:
    while True:
        try:
            result = send_runtime_heartbeat(config)
            print(
                f"Android runtime check-in accepted for {result.get('id', config.instance_id)}.",
                flush=True,
            )
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            status = getattr(exc, "code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            print(f"Runtime check-in failed ({detail}); will retry.", file=sys.stderr, flush=True)
        time.sleep(config.interval_seconds)


def check_once(config: Config) -> int:
    """Send one check-in for guided setup and return a process exit code."""
    try:
        result = send_runtime_heartbeat(config)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        status = getattr(exc, "code", None)
        detail = f"HTTP {status}" if status else type(exc).__name__
        print(f"Runtime check-in failed ({detail}).", file=sys.stderr, flush=True)
        return 1
    print(
        f"Android runtime check-in accepted for {result.get('id', config.instance_id)}.",
        flush=True,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once",
        action="store_true",
        help="send one check-in and exit (useful for validating setup)",
    )
    args = parser.parse_args()
    if not is_android_runtime():
        print(
            "Platform error: this client must run inside Android (for example, in Termux).",
            file=sys.stderr,
        )
        return 2
    try:
        config = Config.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.once:
        return check_once(config)
    run(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
