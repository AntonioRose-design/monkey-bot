"""Native Linux and ChromeOS Crostini launcher for MonkeyBot Desktop."""
from __future__ import annotations

import logging
import os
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


def _wait_for_api(base_url: str, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/health", timeout=1.5) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"MonkeyBot API did not become ready: {last_error or 'startup timeout'}")


def run_desktop() -> int:
    os.chdir(ROOT)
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
            webview.create_window("MonkeyBot Desktop", base_url, width=1360, height=840,
                                  min_size=(960, 640), resizable=True, background_color="#07090e")
            webview.start(debug=False)
        except Exception:
            logging.exception("pywebview unavailable; trying Chrome/Chromium app mode.")
            browser = next((shutil.which(name) for name in (
                "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"
            ) if shutil.which(name)), None)
            if not browser:
                raise RuntimeError("Install pywebview with GTK/WebKit or install Chrome/Chromium.")
            subprocess.run([browser, f"--app={base_url}", "--no-first-run"], check=False)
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
