"""Native Linux and ChromeOS Crostini launcher for MonkeyBot Desktop."""
from __future__ import annotations

import logging
import os
import subprocess
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def _auto_update_repository(root: Path, timeout: float = 5.0) -> tuple[str, str]:
    """Fast-forward the Linux desktop checkout from origin/main when online."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        before = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, env=env, capture_output=True, text=True, timeout=1.5, check=False)
        commit = before.stdout.strip()[:16] if before.returncode == 0 else "unknown"
        pull = subprocess.run(["git", "pull", "--ff-only", "origin", "main"], cwd=root, env=env, capture_output=True, text=True, timeout=timeout, check=False)
        if pull.returncode != 0:
            logging.info("Linux desktop auto-update skipped: %s", (pull.stderr or pull.stdout).strip()[:500])
            return commit or "unknown", "Update Skipped • Cached"
        after = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, env=env, capture_output=True, text=True, timeout=1.5, check=False)
        if after.returncode == 0 and after.stdout.strip(): commit = after.stdout.strip()[:16]
        return commit or "unknown", "Up to Date"
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.info("Linux desktop auto-update unavailable; using cached checkout: %s", exc)
        return "unknown", "Offline • Cached"

def _wait_for_api(base_url: str, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=1.5) as response:
                if response.status in (200, 401):
                    return
        except urllib.error.HTTPError as exc:
            # The local API can require auth even on health probes in some
            # configurations. A 401 proves the server is reachable and ready
            # to serve the login screen; it is not a startup failure.
            if exc.code == 401:
                return
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"MonkeyBot API did not become ready: {last_error or 'startup timeout'}")


def run_desktop() -> int:
    os.chdir(ROOT)
    commit_hash, update_status = _auto_update_repository(ROOT)
    os.environ["MONKEY_BOT_DESKTOP_COMMIT"] = commit_hash
    os.environ["MONKEY_BOT_DESKTOP_UPDATE_STATUS"] = update_status
    from .desktop_launcher import _load_dotenv_environment
    _load_dotenv_environment(ROOT)
    os.environ.setdefault("MONKEY_BOT_DB", str(ROOT / "data" / "monkey-bot.sqlite3"))
    os.environ.setdefault("MONKEY_BOT_DESKTOP", "1")
    os.environ.setdefault("MONKEY_BOT_DIRECT_RUNTIME", "1")
    os.environ.setdefault("MONKEY_BOT_AUTOMATION_SCHEDULER", "1")
    os.environ.setdefault("DISCORD_REDIRECT_URI", "http://127.0.0.1:8000/api/auth/discord/callback")
    os.environ["MONKEY_BOT_API_TOKEN"] = secrets.token_urlsafe(36)

    state_root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    log_dir = state_root / "monkeybot"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log_dir / "desktop-launcher.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    listener = None
    server = None
    thread = None
    try:
        import uvicorn
        redirect = urlparse(os.environ["DISCORD_REDIRECT_URI"])
        required_port = redirect.port if redirect.hostname in {"127.0.0.1", "localhost"} else None
        candidates = [required_port] if required_port else list(range(8000, 8011))
        for candidate_port in candidates:
            candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                candidate.bind(("127.0.0.1", int(candidate_port)))
                candidate.listen(128)
                candidate.setblocking(False)
                listener = candidate
                break
            except OSError:
                candidate.close()
        if listener is None:
            raise RuntimeError("No available localhost port. Close the other MonkeyBot Desktop session.")
        port = int(listener.getsockname()[1])
        base_url = f"http://127.0.0.1:{port}"
        os.environ["MONKEY_BOT_PORT"] = str(port)

        config = uvicorn.Config("app.main:app", host="127.0.0.1", port=port,
                                log_level="warning", access_log=False, reload=False, log_config=None)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]},
                                  name="monkeybot-linux-api", daemon=True)
        thread.start()
        _wait_for_api(base_url)

        try:
            import webview
            webview.create_window("MonkeyBot Desktop", base_url + "/?v=" + commit_hash, width=1360, height=840,
                                  min_size=(960, 640), resizable=True, background_color="#07090e")
            webview.start(debug=False)
        except Exception:
            logging.exception("pywebview unavailable; trying Chrome/Chromium app mode.")
            browser = next((shutil.which(name) for name in (
                "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"
            ) if shutil.which(name)), None)
            if not browser:
                raise RuntimeError("Install pywebview with GTK/WebKit or install Chrome/Chromium.")
            subprocess.run([browser, f"--app={base_url}/?v={commit_hash}", "--no-first-run"], check=False)
        return 0
    except Exception:
        logging.exception("MonkeyBot Linux Desktop failed to start.")
        raise
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=8)
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(run_desktop())
