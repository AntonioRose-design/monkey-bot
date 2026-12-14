"""pywebview desktop launcher tuned for Linux and ChromeOS Crostini."""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
import socket

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://localhost:8000"
HEALTH_URL = "http://127.0.0.1:8000/api/health"
PORT = 8000
STARTUP_TIMEOUT_SECONDS = 5.0


def _auto_update_repository(root: Path, timeout: float = 5.0) -> tuple[str, str]:
    """Fast-forward the Linux desktop checkout from origin/main when online."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        before = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, env=env,
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        commit = before.stdout.strip()[:16] if before.returncode == 0 else "unknown"
        pull = subprocess.run(
            ["git", "pull", "--ff-only", "origin", "main"], cwd=root, env=env,
            capture_output=True, text=True, timeout=timeout, check=False,
        )
        if pull.returncode != 0:
            logging.info("Linux desktop auto-update skipped: %s", (pull.stderr or pull.stdout).strip()[:500])
            return commit or "unknown", "Update Skipped • Cached"
        after = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, env=env,
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        if after.returncode == 0 and after.stdout.strip():
            commit = after.stdout.strip()[:16]
        return commit or "unknown", "Up to Date"
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.info("Linux desktop auto-update unavailable; using cached checkout: %s", exc)
        return "unknown", "Offline • Cached"


def _port_is_open(port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.25)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _stop_stale_port_process(port: int = PORT) -> None:
    """Stop a stale listener on the fixed local API port before starting Uvicorn."""
    if not _port_is_open(port):
        return

    fuser = shutil.which("fuser")
    if fuser:
        result = subprocess.run(
            [fuser, "-k", "-TERM", f"{port}/tcp"], capture_output=True, text=True,
            timeout=5, check=False,
        )
        logging.warning("Stopped stale port-%s listener with fuser: %s %s",
                        port, result.stdout.strip(), result.stderr.strip())
    else:
        lsof = shutil.which("lsof")
        if not lsof:
            raise RuntimeError(
                f"Port {port} is occupied and neither fuser nor lsof is installed; "
                "cannot safely clear the stale MonkeyBot API process."
            )
        result = subprocess.run(
            [lsof, "-ti", f"tcp:{port}"], capture_output=True, text=True,
            timeout=5, check=False,
        )
        for raw_pid in result.stdout.split():
            try:
                pid = int(raw_pid)
                if pid != os.getpid():
                    os.kill(pid, signal.SIGTERM)
            except (ValueError, ProcessLookupError, PermissionError):
                logging.exception("Could not terminate stale listener PID %s", raw_pid)

    deadline = time.monotonic() + 4.0
    while _port_is_open(port) and time.monotonic() < deadline:
        time.sleep(0.1)
    if _port_is_open(port):
        raise RuntimeError(f"Port {port} is still occupied after stale-process cleanup.")


def _wait_for_api(timeout: float = STARTUP_TIMEOUT_SECONDS,
                  server: subprocess.Popen | None = None) -> None:
    """Wait at most five seconds for the loopback API health route to return HTTP 200."""
    deadline = time.monotonic() + min(max(float(timeout), 0.0), STARTUP_TIMEOUT_SECONDS)
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if server is not None and server.poll() is not None:
            raise RuntimeError(
                f"Uvicorn exited with code {server.returncode}; inspect "
                "~/.local/share/MonkeyBot/linux-launcher.log"
            )
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=0.5) as response:
                if response.status == 200:
                    return
                last_error = RuntimeError(f"health endpoint returned HTTP {response.status}")
        except urllib.error.HTTPError as exc:
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise RuntimeError(
        f"MonkeyBot API did not return HTTP 200 from {HEALTH_URL} within "
        f"{min(max(float(timeout), 0.0), STARTUP_TIMEOUT_SECONDS):.1f}s: "
        f"{last_error or 'startup timeout'}"
    )


def _launch_webview(url: str = BASE_URL) -> int:
    """Open the dashboard in WebKitGTK after API readiness; use xdg-open only if unavailable."""
    # These must be set before importing webview: Crostini's WebKit GPU compositor
    # can otherwise swallow pointer/click events inside the sandbox.
    os.environ["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"

    try:
        import webview
    except ImportError:
        logging.warning("pywebview is unavailable; falling back to xdg-open.")
        xdg_open = shutil.which("xdg-open")
        if not xdg_open:
            raise RuntimeError(
                "pywebview is unavailable and xdg-open was not found. "
                "Install pywebview or a desktop browser."
            )
        fallback = subprocess.Popen(
            [xdg_open, url], cwd=str(ROOT), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        )
        return fallback.wait()

    logging.info("Launching pywebview directly at ready HTTP origin: %s", url)
    webview.create_window("MonkeyBot Desktop", url)
    webview.start()
    return 0


def run_desktop() -> int:
    os.chdir(ROOT)
    from .desktop_launcher import _load_dotenv_environment

    _load_dotenv_environment(ROOT)
    os.environ.setdefault("MONKEY_BOT_DB", str(ROOT / "data" / "monkey-bot.sqlite3"))
    os.environ["MONKEY_BOT_DESKTOP"] = "1"
    os.environ.setdefault("MONKEY_BOT_DIRECT_RUNTIME", "1")
    os.environ.setdefault("MONKEY_BOT_AUTOMATION_SCHEDULER", "1")
    redirect_uri = os.environ.get("DISCORD_REDIRECT_URI", "").strip()
    if not redirect_uri or ("localhost" in redirect_uri or "127.0.0.1" in redirect_uri):
        os.environ["DISCORD_REDIRECT_URI"] = (
            "http://localhost:8000/api/auth/discord/callback"
        )
    os.environ["MONKEY_BOT_API_TOKEN"] = secrets.token_urlsafe(36)
    os.environ["MONKEY_BOT_PORT"] = str(PORT)

    log_path = Path.home() / ".local" / "share" / "MonkeyBot" / "linux-launcher.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=log_path, level=logging.INFO, force=True,
        format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
    )
    logging.info("Starting MonkeyBot Linux Desktop from %s", ROOT)

    server = None
    server_log = None
    try:
        commit, update_status = _auto_update_repository(ROOT)
        logging.info("Desktop checkout %s • %s", commit, update_status)
        _stop_stale_port_process(PORT)
        server_log = open(log_path, "a", encoding="utf-8", buffering=1)
        command = [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(PORT),
            "--log-level", "info", "--no-access-log",
        ]
        logging.info("Launching Uvicorn: %s", command)
        server = subprocess.Popen(
            command, cwd=str(ROOT), env=os.environ.copy(),
            stdin=subprocess.DEVNULL, stdout=server_log,
            stderr=subprocess.STDOUT, close_fds=True,
        )
        server_log.close()
        server_log = None

        _wait_for_api(timeout=STARTUP_TIMEOUT_SECONDS, server=server)
        logging.info("Local API returned HTTP 200; opening %s", BASE_URL)
        return _launch_webview(BASE_URL)
    except Exception:
        logging.exception("MonkeyBot Linux Desktop failed to start.")
        raise
    finally:
        if server_log is not None:
            server_log.close()
        if server is not None and server.poll() is None:
            logging.info("Stopping local Uvicorn process.")
            server.terminate()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)


if __name__ == "__main__":
    raise SystemExit(run_desktop())
