"""Native Linux and ChromeOS Crostini launcher for MonkeyBot Desktop."""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
import socket

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://localhost:8000"
PORT = 8000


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


def _wait_for_api(base_url: str = BASE_URL, timeout: float = 45.0,
                  server: subprocess.Popen | None = None) -> None:
    """Require a real HTTP 200 from the public health endpoint."""
    deadline = time.monotonic() + timeout
    health_url = f"{base_url}/api/health"
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if server is not None and server.poll() is not None:
            raise RuntimeError(
                f"Uvicorn exited with code {server.returncode}; inspect "
                "~/.local/share/MonkeyBot/linux-launcher.log"
            )
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as response:
                if response.status == 200:
                    return
                last_error = RuntimeError(f"health endpoint returned HTTP {response.status}")
        except urllib.error.HTTPError as exc:
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise RuntimeError(f"MonkeyBot API did not return HTTP 200: {last_error or 'startup timeout'}")


def _show_api_error(window, message: str) -> None:
    safe = str(message).replace("\\", "\\\\").replace("'", "\\'")[:500]
    try:
        window.evaluate_js(
            "(()=>{const p=document.querySelector('.shell p');"
            "if(p){p.textContent='LOCAL API FAILED • SEE LINUX-LAUNCHER.LOG';"
            "p.style.color='#fca5a5';}"
            "const h=document.querySelector('h1');if(h)h.title='" + safe + "';})()"
        )
    except Exception:
        logging.exception("Could not display the API startup failure in the splash window.")


def run_desktop() -> int:
    os.chdir(ROOT)
    from .desktop_launcher import (
        _load_dotenv_environment, _SPLASH_HTML, _start_background_auto_update,
    )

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

        commit_hash = os.environ.get("MONKEY_BOT_DESKTOP_COMMIT", "unknown")
        try:
            import webview

            window = webview.create_window(
                "MonkeyBot Desktop", html=_SPLASH_HTML, width=1360, height=840,
                min_size=(960, 640), resizable=True, background_color="#07090e",
            )

            def _on_window_shown(*_args):
                def _ready_then_load():
                    try:
                        _wait_for_api(BASE_URL, timeout=45.0, server=server)
                        logging.info("Local API returned HTTP 200; loading %s/", BASE_URL)
                        window.load_url(f"{BASE_URL}/")
                    except Exception as exc:
                        logging.exception("Linux local API readiness failed.")
                        _show_api_error(window, exc)

                threading.Thread(
                    target=_ready_then_load, name="monkeybot-linux-api-readiness",
                    daemon=True,
                ).start()
                _start_background_auto_update(ROOT, window, "linux")

            window.events.shown += _on_window_shown
            webview.start(debug=False)
        except Exception:
            logging.exception("pywebview unavailable or failed; trying Chrome/Chromium app mode.")
            _wait_for_api(BASE_URL, timeout=45.0, server=server)
            browser = next((shutil.which(name) for name in (
                "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"
            ) if shutil.which(name)), None)
            if not browser:
                raise RuntimeError("Install pywebview with GTK/WebKit or install Chrome/Chromium.")
            subprocess.run(
                [browser, f"--app={BASE_URL}/", "--no-first-run"],
                cwd=str(ROOT), check=False,
            )
        return 0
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
