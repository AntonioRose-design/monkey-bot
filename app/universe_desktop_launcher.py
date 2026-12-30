"""Native Ant Legion Multiverse desktop shell for Windows and Linux/ChromeOS."""
from __future__ import annotations

import base64
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8000
BASE_URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{BASE_URL}/api/health"
_LEGACY_PORTAL = "https://accountmaster" + ".pages.dev"
_portal_override = (os.getenv("ANT_LEGION_MULTIVERSE_URL") or os.getenv("ANT_LEGION_UNIVERSE_URL") or "").strip()
# Installed machines may still carry the pre-rename portal in env; the exact
# legacy value migrates to the Multiverse portal instead of pinning the old one.
UNIVERSE_URL = ("https://ant-legion-multiverse.pages.dev"
                if _portal_override.rstrip("/") == _LEGACY_PORTAL
                else _portal_override or "https://ant-legion-multiverse.pages.dev")
TITLE = "Ant Legion Multiverse"
ICON_PNG = ROOT / "assets" / "icons" / "ant_legion_multiverse.png"
LOG_DIR = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share" / "AntLegionUniverse")
LOG_PATH = LOG_DIR / "universe-desktop.log"
_server: subprocess.Popen | None = None

LOADING_ART = ROOT / "assets" / "multiverse-loading.webp"


def _splash_html() -> str:
    """Approved nine-planet loading art, whole scene, synced live bar.

    The art carries the ANT LEGION MULTIVERSE title, so no duplicate
    visible heading is layered over it. No localhost jargon on screen.
    """
    try:
        art = "data:image/webp;base64," + base64.b64encode(LOADING_ART.read_bytes()).decode()
    except OSError:
        art = ""
    img = f'<img class="art" alt="Ant Legion Multiverse" src="{art}">' if art else ""
    return """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#090b10;color:#f8fafc;font-family:Segoe UI,Arial,sans-serif}
body{display:grid;place-items:center;background:#090b10}
.shell{width:min(1100px,96vw);text-align:center;padding:18px}
.eyebrow{font:800 10px ui-monospace,monospace;letter-spacing:.28em;color:#fbbf24;margin-bottom:10px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.stage{position:relative;width:100%}.art{display:block;width:100%;height:auto;max-height:62vh;object-fit:contain;margin:auto}
.sub{font:800 10px ui-monospace,monospace;letter-spacing:.22em;color:#9ca3af;margin:12px 0 14px}
.track{height:12px;border-radius:20px;background:#242a34;border:1px solid rgba(245,197,66,.35);overflow:hidden}
.fill{height:100%;width:0;background:linear-gradient(90deg,#b7791f,#facc15,#fff0a6);transition:width .22s ease}
.percent{display:flex;justify-content:space-between;margin:10px 0 16px;font:800 11px ui-monospace,monospace;color:#fcd34d}
.steps{display:grid;gap:9px;text-align:left;max-width:510px;margin:auto}.step{display:flex;align-items:center;gap:11px;color:#687386;font:700 11px ui-monospace,monospace}.dot{width:8px;height:8px;border-radius:50%;background:#374151}.step.active{color:#fef3c7}.step.active .dot{background:#facc15;box-shadow:0 0 14px #facc15}.step.done{color:#d6a83d}.step.done .dot{background:#d6a83d}
</style></head><body><main class="shell"><div class="eyebrow">CO-FOUNDERS BEARD / MONKEY PRESENT</div><h1 class="sr">ANT LEGION MULTIVERSE</h1><div class="stage">""" + img + """</div><div class="track"><div class="fill" id="fill"></div></div><p class="sub">ALL UNIVERSES • ONE LEGION</p><div class="percent"><span id="status">INITIALIZING</span><b id="pct">0%</b></div><div class="steps"><div class="step active" id="s1"><i class="dot"></i>Initializing Local Execution Engine...</div><div class="step" id="s2"><i class="dot"></i>Connecting Multiverse Bridge...</div><div class="step" id="s3"><i class="dot"></i>Loading Ant Legion Multiverse...</div></div></main>
<script>window.setProgress=(n,label)=>{n=Math.max(0,Math.min(100,Number(n)||0));document.getElementById('fill').style.width=n+'%';document.getElementById('pct').textContent=Math.round(n)+'%';if(label)document.getElementById('status').textContent=label.toUpperCase();['s1','s2','s3'].forEach((id,i)=>{let e=document.getElementById(id);e.classList.toggle('active',n<(i+1)*34&&n>=i*34);e.classList.toggle('done',n>=(i+1)*34)})};</script></body></html>"""


SPLASH_HTML = _splash_html()


def _log_setup() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    from .log_files import configure_file_logging
    configure_file_logging(LOG_DIR, filename=LOG_PATH.name)


def _prod_universe_url() -> str:
    """Hosted Universe URL keyed by the live prod build.

    Fetches the Multiverse /build-info.json (no-store) so the persistent
    webview profile can never pin an old Multiverse build: a new
    deploy changes ?v= and the shell loads the new build. Offline or
    unknown build falls back to the bare URL and says so in the log —
    parity unproven, never claimed.
    """
    import json as _json
    from urllib.parse import quote as _quote
    try:
        request = urllib.request.Request(
            f"{UNIVERSE_URL.rstrip('/')}/build-info.json",
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(request, timeout=4.0) as response:
            info = _json.loads(response.read().decode("utf-8"))
        build = str(info.get("buildId") or info.get("commit") or "").strip()
        if build and build != "unknown":
            logging.info("Universe prod build %s (embed %s, monkey-bot pin %s)",
                         build, str(info.get("antMetaEmbedSha", ""))[:8],
                         str(info.get("monkeyBotPinnedSha", ""))[:8])
            return f"{UNIVERSE_URL.rstrip('/')}/?v={_quote(build, safe='')}"
        logging.warning("Universe prod build unknown; loading bare URL (parity unproven).")
    except Exception as exc:
        logging.warning("Universe prod build check failed (%s); loading bare URL.", exc)
    return UNIVERSE_URL


def _auto_update_local_clone() -> None:
    """Pull a clean fast-forward before the local engine starts."""
    try:
        from .auto_update import publish_build_env, run_auto_update
        status = run_auto_update(ROOT, platform="universe-desktop")
        info = publish_build_env(ROOT, status, "universe-desktop")
        logging.info("Universe shell auto-update: %s • %s", info["buildId"], status.message)
    except Exception:
        logging.exception("Universe shell auto-update failed; running installed build.")


def _start_local_engine() -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("MONKEY_BOT_DB", str(ROOT / "data" / "monkey-bot.sqlite3"))
    env["MONKEY_BOT_DESKTOP"] = "1"
    env.setdefault("MONKEY_BOT_DIRECT_RUNTIME", "1")
    env.setdefault("MONKEY_BOT_AUTOMATION_SCHEDULER", "1")
    env["MONKEY_BOT_API_TOKEN"] = env.get("MONKEY_BOT_API_TOKEN") or os.urandom(32).hex()
    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(PORT), "--log-level", "warning", "--no-access-log"]
    logging.info("Universe shell root=%s python=%s", ROOT, sys.executable)
    logging.info("Starting local engine: %s", command)
    return subprocess.Popen(
        command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=(os.name != "nt"),
        **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
    )


def _health_ready(timeout: float = 18.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _server is not None and _server.poll() is not None:
            logging.error("Local execution engine exited with code %s", _server.returncode)
            return False
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=.6) as response:
                if response.status == 200:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(.12)
    logging.error("Local execution engine did not become healthy before timeout.")
    return False


def _shutdown_engine() -> None:
    global _server
    if _server is not None and _server.poll() is None:
        _server.terminate()
        try:
            _server.wait(timeout=6)
        except subprocess.TimeoutExpired:
            _server.kill()
            _server.wait(timeout=3)
    _server = None


def _repair_desktop_shortcuts() -> None:
    """Regenerate approved icons, then repair all three shortcuts.

    A shortcut created from an older/stale clone keeps launching that
    clone's code forever: pulling the canonical clone then changes
    nothing the user sees (outdated desktop apps, Remember me still
    broken after the fix merged). Repairing on every launch makes the
    shortcut follow whichever checkout was most recently run from.

    Icons first, shortcuts second: the old repair never set
    IconLocation and never touched Monkey MultiPlayer, so Ant Legion
    Universe / Monkey MultiPlayer kept the old cartoon art and
    Explorer cached it (Antonio, 2026-12-24, reported 5-6 times).
    scripts/create_desktop_shortcut.ps1 now repairs all three apps on
    Desktop + Start Menu + existing taskbar pins, verifies each save
    by reading it back, and busts the Explorer icon cache.
    Best-effort: never blocks startup.
    """
    if os.name != "nt":
        return
    pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    script = ROOT / "scripts" / "create_desktop_shortcut.ps1"
    if not pythonw.is_file() or not script.is_file():
        return
    try:
        from .desktop_icon import ensure_desktop_icons
        ensure_desktop_icons(ROOT)
    except Exception:
        logging.exception("Desktop icon regeneration failed.")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
             "-File", str(script), "-PythonwPath", str(pythonw)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            logging.warning(
                "Desktop shortcut repair returned %s: %s",
                result.returncode, (result.stderr or result.stdout or "")[:500],
            )
            return
        logging.info("Desktop shortcuts + icons repaired from %s", ROOT)
    except Exception:
        logging.exception("Desktop shortcut repair failed.")

def _run_windows() -> int:
    try:
        import webview
    except ImportError as exc:
        raise RuntimeError("Install pywebview and the Microsoft Edge WebView2 Runtime.") from exc
    window = webview.create_window(TITLE, html=SPLASH_HTML, width=1440, height=940,
                                   min_size=(980, 680), resizable=True, fullscreen=False, frameless=False,
                                   background_color="#090b10", text_select=True)
    def progress_worker():
        start = time.monotonic()
        # Animate immediately; health probing must never hold the splash at 0%.
        # Keep the shell on a deterministic ~2.5 second schedule. The API health
        # check never blocks the visual transition or leaves progress at 0%.
        for value, label, delay in (
            (35, "INITIALIZING LOCAL ENGINE", .35),
            (70, "CONNECTING MULTIVERSE BRIDGE", .55),
            (100, "LOADING ANT LEGION MULTIVERSE", .60),
        ):
            try:
                window.evaluate_js(f"window.setProgress({value},{label!r})")
            except Exception:
                logging.exception("Could not update the Windows splash progress.")
                return
            time.sleep(delay)
        ready = _health_ready(timeout=.10)
        final_label = "MULTIVERSE ONLINE" if ready else "PORTAL AVAILABLE — LOCAL ENGINE STARTING"
        try:
            window.evaluate_js(f"window.setProgress(100,{final_label!r})")
            time.sleep(max(0, 2.4 - (time.monotonic() - start)))
            window.load_url(_prod_universe_url())
        except Exception:
            logging.exception("Could not complete the Windows splash transition.")
    def on_shown():
        try:
            from .desktop_launcher import _apply_windows_window_icon
            _apply_windows_window_icon(ROOT / "assets" / "icons" / "ant_legion_multiverse.ico")
        except Exception:
            logging.exception("Could not apply the native Universe icon.")
        threading.Thread(target=progress_worker, name="universe-startup", daemon=True).start()
        threading.Thread(target=_repair_desktop_shortcuts, name="shortcut-repair", daemon=True).start()
    window.events.shown += on_shown
    try:
        from .webview_storage import start_webview
        start_webview(webview, 'universe', gui='edgechromium', debug=False, http_server=False)
    finally:
        _shutdown_engine()
    return 0


def _run_linux() -> int:
    try:
        from PyQt6.QtCore import QTimer, QUrl
        from PyQt6.QtWidgets import QApplication, QMainWindow
        from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
        from PyQt6.QtWebEngineWidgets import QWebEngineView
    except ImportError as exc:
        raise RuntimeError("Install PyQt6-WebEngine with ./install_linux.sh.") from exc
    app = QApplication(sys.argv[:1])
    window = QMainWindow()
    window.setWindowTitle(TITLE)
    window.resize(1440, 940)
    if ICON_PNG.is_file():
        from PyQt6.QtGui import QIcon
        window.setWindowIcon(QIcon(str(ICON_PNG)))
    from .webview_storage import persistent_qt_view
    view = persistent_qt_view(QWebEngineView, QWebEnginePage, QWebEngineProfile, 'universe', window)
    view.setHtml(SPLASH_HTML)
    window.setCentralWidget(view)
    window.show()
    started = time.monotonic()
    progress = 0
    def tick():
        nonlocal progress
        elapsed = time.monotonic() - started
        if elapsed < .45:
            progress = max(progress, 35)
            view.page().runJavaScript("window.setProgress(35,'INITIALIZING LOCAL ENGINE')")
        elif elapsed < .95:
            progress = max(progress, 70)
            view.page().runJavaScript("window.setProgress(70,'CONNECTING MULTIVERSE BRIDGE')")
        else:
            ready = _health_ready(timeout=.01)
            progress = 100
            label = "MULTIVERSE ONLINE" if ready else "PORTAL AVAILABLE — LOCAL ENGINE STARTING"
            view.page().runJavaScript(f"window.setProgress(100,{label!r})")
        # Always leave the splash on a bounded schedule. The localhost engine
        # continues independently if it is slower than the portal transition.
        if elapsed >= 2.4:
            timer.stop()
            view.setUrl(QUrl(_prod_universe_url()))
    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(100)
    result = app.exec()
    _shutdown_engine()
    return result


def main() -> int:
    global _server
    os.chdir(ROOT)
    _log_setup()
    if os.name == "nt":
        if not (ROOT / ".venv" / "Scripts" / "python.exe").is_file():
            logging.warning("Launching with current interpreter; local environment may need setup.")
    global _server
    # The AccountMaster portal may request a desktop window while MonkeyBot's
    # local API is already running. Reuse that engine rather than binding port 8000 twice.
    _auto_update_local_clone()
    engine_already_running = _health_ready(timeout=0.15)
    if engine_already_running:
        try:
            from .auto_update import engine_parity
            _matches, _running, _checkout = engine_parity(BASE_URL, ROOT)
            if _matches is False:
                logging.warning(
                    "Running engine build %s != checkout %s — restart the "
                    "engine to finish the auto-update.",
                    (_running or {}).get("runningBuildId"), _checkout["buildId"])
        except Exception:
            logging.exception("Engine parity check failed.")
    if not engine_already_running:
        _server = _start_local_engine()
    try:
        return _run_windows() if os.name == "nt" else _run_linux()
    except Exception:
        logging.exception("Ant Legion Multiverse Desktop failed to launch.")
        _shutdown_engine()
        raise
    finally:
        if engine_already_running:
            _server = None


if __name__ == "__main__":
    raise SystemExit(main())
