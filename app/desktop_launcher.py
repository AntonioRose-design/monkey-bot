"""Native Windows desktop launcher for MonkeyBot Desktop."""
from __future__ import annotations

# pythonw.exe starts without console streams. Restore missing streams before
# importing logging or Uvicorn so their default handlers can be initialized.
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path


def _preferred_pythonw(root: Path) -> Path | None:
    """Return the repository's preferred windowless venv interpreter."""
    candidates = (
        root / ".venv" / "Scripts" / "pythonw.exe",
        root / "venv" / "Scripts" / "pythonw.exe",
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _ensure_desktop_shortcut(root: Path) -> bool:
    """Repair the per-user Desktop shortcut so it launches pythonw directly."""
    pythonw = _preferred_pythonw(root)
    script = root / "scripts" / "create_desktop_shortcut.ps1"
    icon = root / "assets" / "icons" / "monkeybot_desktop.ico"
    if pythonw is None or not script.is_file() or not icon.is_file():
        logging.getLogger(__name__).warning(
            "Desktop shortcut repair skipped: pythonw, shortcut script, or icon is missing."
        )
        return False

    command = [
        "powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
        "-File", str(script),
        "-IconPath", str(icon),
        "-PythonwPath", str(pythonw),
    ]
    try:
        result = run_hidden(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            check=False,
            creationflags=_quiet_flags(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger(__name__).warning("Desktop shortcut repair failed: %s", exc)
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        logging.getLogger(__name__).warning(
            "Desktop shortcut repair returned %s: %s", result.returncode, detail[:500]
        )
        return False
    logging.getLogger(__name__).info("Desktop shortcut repaired to launch %s directly.", pythonw)
    return True


def _relaunch_with_preferred_pythonw(root: Path) -> bool:
    """Re-exec through the local pythonw so imports always use the installed venv."""
    if os.name != "nt":
        return False
    interpreter = _preferred_pythonw(root)
    if interpreter is None:
        return False
    current = os.path.normcase(os.path.abspath(sys.executable))
    preferred = os.path.normcase(str(interpreter.resolve()))
    if current == preferred:
        return False
    subprocess.Popen(
        [str(interpreter), "-m", "app.desktop_launcher"],
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )
    return True

_LOG_DIR = Path(
    os.environ.get("LOCALAPPDATA") or str(Path(__file__).resolve().parents[1])
) / "MonkeyBot"
_LOG_DIR.mkdir(parents=True, exist_ok=True)
_LOG_PATH = _LOG_DIR / "desktop-launcher.log"
_WINDOWLESS_STDIO_LOG = None


def _redirect_windowless_stdio(log_path: Path = _LOG_PATH) -> None:
    """Send any missing windowless stdio streams to the desktop log."""
    global _WINDOWLESS_STDIO_LOG
    if sys.stdout is None or sys.stderr is None:
        try:
            if log_path.is_file() and log_path.stat().st_size > 5 * 1024 * 1024:
                for index in range(4, 0, -1):
                    older = log_path.with_name(f"{log_path.name}.{index}")
                    newer = log_path.with_name(f"{log_path.name}.{index + 1}")
                    if older.is_file():
                        older.replace(newer)
                log_path.replace(log_path.with_name(f"{log_path.name}.1"))
        except OSError:
            pass
        _WINDOWLESS_STDIO_LOG = open(
            log_path, "a", encoding="utf-8", buffering=1
        )
        if sys.stdout is None:
            sys.stdout = _WINDOWLESS_STDIO_LOG
        if sys.stderr is None:
            sys.stderr = _WINDOWLESS_STDIO_LOG


_redirect_windowless_stdio(_LOG_PATH)

import logging
import secrets
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

from .process_utils import popen_hidden, run_hidden
from .beta_auth import is_compromised_beta_access_key, resolve_beta_access_key

HOST = "localhost"
PORT = 8000
# Windows WebView2 must use this exact origin to share OAuth/session host scope.
BASE_URL = "http://localhost:8000"
DEFAULT_DISCORD_REDIRECT_URI = "http://localhost:8000/api/auth/discord/callback"
DISCORD_CALLBACK_PATH = "/api/auth/discord/callback"
_WINDOW_ICON_HANDLE = None


def _quiet_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _git_command(root: Path, *args: str, timeout: float) -> subprocess.CompletedProcess:
    return run_hidden(
        ["git", *args], cwd=str(root), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        creationflags=_quiet_flags(),
    )


def _auto_update_repository(root: Path, timeout_seconds: float = 5.0) -> tuple[str, str]:
    """Auto-update before the engine starts (Beard rule 2026-12-25).

    Default mode ``auto``: a clean fast-forward is pulled now, so the
    engine and window that start next already run the latest build —
    no platform left behind the browser. Dirty/diverged trees still
    block, offline keeps the installed checkout, and
    MONKEYBOT_UPDATE_MODE=prompt|check|off restores the old behavior.
    """
    from .auto_update import publish_build_env, run_auto_update

    status = run_auto_update(root, platform="windows-desktop", timeout=timeout_seconds)
    info = publish_build_env(root, status, "windows-desktop")
    from .auto_update import LABELS
    commit = status.current_commit if status.current_commit != "unknown" else info["commitShort"]
    return commit, LABELS.get(status.state, "Update Skipped • Cached")

def _apply_windows_window_icon(icon_path: Path) -> None:
    """Apply the .ico to both Win32 window icon slots after pywebview shows."""
    global _WINDOW_ICON_HANDLE
    if os.name != "nt" or not icon_path.is_file():
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        icon_handle = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x00000010 | 0x00000040)
        if not icon_handle:
            return
        _WINDOW_ICON_HANDLE = icon_handle
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        current_pid = os.getpid()
        def apply_to_window(hwnd, _lparam):
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            if process_id.value == current_pid:
                user32.SendMessageW(hwnd, 0x0080, 1, icon_handle)
                user32.SendMessageW(hwnd, 0x0080, 0, icon_handle)
                return False
            return True
        callback = enum_proc(apply_to_window)
        user32.EnumWindows(callback, 0)
    except Exception:
        logging.getLogger(__name__).exception("Could not apply the MonkeyBot Desktop window icon.")


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _resolved_commit(commit_hash: str | None = None) -> str:
    """Real build id for cache-busting; never the literal 'unknown'."""
    value = str(commit_hash or os.environ.get("MONKEY_BOT_DESKTOP_COMMIT", "")).strip()
    if value and value != "unknown":
        return value[:16]
    try:
        import subprocess as _sp
        result = _sp.run(["git", "rev-parse", "--short", "HEAD"],
                         cwd=repository_root(), capture_output=True,
                         text=True, timeout=1.5, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()[:16]
    except Exception:
        pass
    try:
        from .version import APP_VERSION
        return "v" + APP_VERSION
    except Exception:
        return "desktop"


def desktop_url(token: str = "", commit_hash: str | None = None) -> str:
    """Open beta sign-in with a commit-keyed URL; never disclose the API token."""
    return f"{BASE_URL}/?v={quote(_resolved_commit(commit_hash), safe='')}"


def _load_dotenv_environment(root: Path) -> None:
    """Load .env values without overriding variables supplied by the process."""
    env_path = root / ".env"
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        logging.getLogger(__name__).warning("Could not read desktop .env file: %s", exc)
        return
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, raw_value = stripped.partition("=")
        key = key.strip()
        if not separator or not key or not (key[0].isalpha() or key[0] == "_"):
            continue
        if not all(char.isalnum() or char == "_" for char in key):
            continue
        if os.environ.get(key, "").strip():
            continue
        try:
            parts = shlex.split(raw_value.strip(), comments=True, posix=True)
            value = " ".join(parts)
        except ValueError:
            value = raw_value.strip().strip("\\\"'")
        if value:
            os.environ[key] = value


def _ensure_local_desktop_auth(root: Path) -> dict[str, str]:
    """Load or create stable local signing and beta-key credentials."""
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    auth_path = data_dir / "desktop_auth.json"
    stored: dict[str, object] = {}
    try:
        loaded = json.loads(auth_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            stored = loaded
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as exc:
        logging.getLogger(__name__).warning("Local desktop auth file could not be read; regenerating local credentials: %s", exc)

    credentials: dict[str, str] = {}
    for name in ("MONKEY_BOT_SESSION_SECRET", "MONKEY_BOT_BETA_ACCESS_KEY", "MONKEY_BOT_API_TOKEN"):
        if name == "MONKEY_BOT_BETA_ACCESS_KEY":
            env_value = os.environ.get(name, "").strip()
            stored_value = str(stored.get(name, "") or "").strip()
            if is_compromised_beta_access_key(env_value) or is_compromised_beta_access_key(
                stored_value
            ):
                logging.getLogger(__name__).warning(
                    "Configured beta access key matches the compromised former "
                    "default; rotating to a fresh per-install key. Update any "
                    "environment or external copy of the old key."
                )
            # No hardcoded default: reuse a configured/stored key, otherwise
            # generate a per-install key and persist it below.
            value = resolve_beta_access_key(env_value, stored_value)
        else:
            value = os.environ.get(name, "").strip()
            if not value:
                value = str(stored.get(name, "") or "").strip()
            if not value:
                value = secrets.token_urlsafe(36 if name == "MONKEY_BOT_API_TOKEN" else 48)
        os.environ[name] = value
        credentials[name] = value

    persisted = {"version": 1, **credentials}
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=data_dir,
            prefix=".desktop-auth-", suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(persisted, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, auth_path)
        try:
            os.chmod(auth_path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise RuntimeError(f"Could not persist local desktop authentication in {auth_path}: {exc}") from exc
    return credentials


def _configure_environment(root: Path) -> str:
    _load_dotenv_environment(root)
    if not os.environ.get("DISCORD_REDIRECT_URI", "").strip():
        os.environ["DISCORD_REDIRECT_URI"] = DEFAULT_DISCORD_REDIRECT_URI
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MONKEY_BOT_DB"] = os.environ.get("MONKEY_BOT_DB", "").strip() or str(data_dir / "monkey-bot.sqlite3")
    _ensure_local_desktop_auth(root)
    os.environ["MONKEY_BOT_DESKTOP"] = "1"
    os.environ["MONKEY_BOT_DIRECT_RUNTIME"] = "1"
    os.environ.setdefault("MONKEY_BOT_AUTOMATION_SCHEDULER", "1")
    return os.environ["MONKEY_BOT_API_TOKEN"]


def _desktop_discord_callback_port(redirect_uri: str) -> int | None:
    """Return the exact local callback port, or None for an externally hosted HTTPS callback."""
    parsed = urlparse(str(redirect_uri or "").strip())
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        return None
    if parsed.path != DISCORD_CALLBACK_PATH:
        raise ValueError("A localhost DISCORD_REDIRECT_URI must end with " + DISCORD_CALLBACK_PATH)
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ValueError("DISCORD_REDIRECT_URI contains an invalid port.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("DISCORD_REDIRECT_URI must use a valid TCP port.")
    return port


def _terminate_stale_monkeybot_pythonw(root: Path, port: int = 8000) -> list[int]:
    """Terminate only a stale MonkeyBot pythonw.exe process listening on the fixed port."""
    if os.name != "nt":
        raise RuntimeError("The Windows desktop launcher can run only on Windows.")
    script = r"""
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($env:MONKEYBOT_ROOT).TrimEnd('\')
$targets = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique)
$stopped = @()
foreach ($processId in $targets) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
    if (-not $proc -or $proc.Name -ine 'pythonw.exe') { continue }
    $commandLine = [string]$proc.CommandLine
    $isMonkeyBot = $commandLine -match '(?i)app\.main:app|app\.desktop_launcher|MonkeyBot|monkey-bot'
    $belongsToRoot = ($proc.ExecutablePath -like "$root*") -or ($commandLine -like "*$root*") -or ($commandLine -match '(?i)MonkeyBot|monkey-bot')
    if ($isMonkeyBot -and $belongsToRoot) {
        Stop-Process -Id $processId -Force -ErrorAction Stop
        $stopped += [int]$processId
    }
}
$stopped -join ','
"""
    result = run_hidden(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=str(root), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=12, check=False,
        env={**os.environ, "MONKEYBOT_ROOT": str(root)},
        creationflags=_quiet_flags(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            "Could not safely inspect stale MonkeyBot listeners on port "
            f"{port}: {(result.stderr or result.stdout).strip()[:400]}"
        )
    stopped = [int(value) for value in result.stdout.replace("\r", "").replace("\n", "").split(",") if value.strip().isdigit()]
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.2)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                break
        finally:
            probe.close()
        time.sleep(0.1)
    return stopped


def _bind_available_local_port(start_port: int = 8000, end_port: int = 8010) -> tuple[int, socket.socket]:
    """Claim the first free loopback port in the requested range."""
    last_error: OSError | None = None
    for candidate in range(start_port, end_port + 1):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # Keep the socket open and pass it directly to Uvicorn, eliminating
            # the race between checking a free port and starting the API server.
            listener.bind((HOST, candidate))
            listener.listen(128)
            listener.setblocking(False)
            return candidate, listener
        except OSError as exc:
            last_error = exc
            listener.close()
    raise RuntimeError(
        f"No available local MonkeyBot port in range {start_port}-{end_port}: "
        f"{last_error or 'no ports available'}"
    )


def _wait_for_api(timeout_seconds: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    health_url = f"{BASE_URL}/api/health"
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as response:
                if response.status in (200, 401, 403):
                    return
        except urllib.error.HTTPError as exc:
            # Authentication responses prove the local API is live; the
            # login UI can load even when the health probe is protected.
            if exc.code in (401, 403):
                return
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"Monkey Bot API did not become ready: {last_error or 'startup timeout'}")


def _browser_commands(url: str) -> list[list[str]]:
    commands: list[list[str]] = []
    candidates = [
        shutil.which("msedge.exe"),
        shutil.which("msedge"),
        str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"),
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe"),
        shutil.which("chrome.exe"),
        shutil.which("chrome"),
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe"),
        str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe"),
    ]
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_file():
            continue
        normalized = str(path.resolve()).casefold()
        if normalized in seen:
            continue
        seen.add(normalized)
        profile_dir = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "monkeybot" / "app_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        commands.append([
            str(path), f"--app={url}", "--no-first-run",
            "--window-size=1360,840",
            "--window-position=100,60",
            f"--user-data-dir={profile_dir}",
        ])
    return commands


def _show_error(message: str, log_path: Path) -> None:
    full = f"{message}\n\nDetails: {log_path}"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, full, "MonkeyBot Desktop", 0x10)
    except Exception:
        print(full, file=sys.stderr)



def _launch_browser_fallback(url: str, root: Path) -> None:
    """Launch an isolated Edge/Chrome app window and wait for its lifetime."""
    browser = None
    for command in _browser_commands(url):
        try:
            browser = popen_hidden(
                command,
                cwd=str(root),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_quiet_flags(),
            )
            break
        except OSError:
            continue
    if browser is None:
        raise RuntimeError(
            "Neither pywebview nor Microsoft Edge/Google Chrome app mode is available."
        )
    browser.wait()



_SPLASH_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MonkeyBot Desktop</title><style>
*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#07090e;color:#f8fafc;font:14px/1.5 'Segoe UI',system-ui,sans-serif}
body{display:grid;place-items:center;background:radial-gradient(ellipse at 50% 42%,rgba(250,204,21,.13),transparent 48%),linear-gradient(145deg,#0b0e14,#07090e 68%)}
.shell{text-align:center;padding:32px}.mark{width:78px;height:78px;margin:0 auto 20px;border:1px solid rgba(250,204,21,.55);border-radius:24px;display:grid;place-items:center;background:linear-gradient(145deg,rgba(250,204,21,.2),rgba(250,204,21,.035));box-shadow:0 0 55px rgba(250,204,21,.12);font-size:40px}
h1{margin:0;font-size:25px;letter-spacing:.06em;font-weight:900;background:linear-gradient(100deg,#fff2b3,#facc15,#d6a51a);-webkit-background-clip:text;background-clip:text;color:transparent}
p{margin:8px 0 23px;color:#8993a4;font-size:10px;letter-spacing:.2em;text-transform:uppercase}.track{width:156px;height:3px;margin:auto;background:#202735;border-radius:9px;overflow:hidden}.track:after{content:'';display:block;width:42%;height:100%;background:linear-gradient(90deg,#eab308,#fff0a6);border-radius:9px;animation:load 1.1s ease-in-out infinite alternate}@keyframes load{from{transform:translateX(-5%)}to{transform:translateX(145%)}}</style></head><body><div class="shell"><div class="mark">M</div><h1>MONKEYBOT</h1><p>Deep Obsidian • Solar Banana</p><div class="track"></div></div></body></html>"""

def _show_update_toast(window) -> None:
    """Show a small in-app update notice without interrupting the active session."""
    script = """(()=>{let n=document.getElementById('monkeybot-update-toast');if(!n){n=document.createElement('div');n.id='monkeybot-update-toast';n.textContent='Update installed — Reload UI';Object.assign(n.style,{position:'fixed',right:'18px',top:'18px',zIndex:'2147483647',padding:'11px 16px',border:'1px solid rgba(250,204,21,.5)',borderRadius:'10px',background:'rgba(12,16,23,.96)',color:'#fde68a',font:'700 12px Segoe UI,system-ui',boxShadow:'0 12px 35px #0009',cursor:'pointer'});n.title='Click to reload the updated interface';n.onclick=()=>window.monkeybotHardReload?window.monkeybotHardReload():location.reload();document.body.appendChild(n)}setTimeout(()=>n&&n.remove(),12000)})()"""
    try:
        window.evaluate_js(script)
    except Exception:
        logging.getLogger(__name__).info("Update installed; reload the desktop UI to use the new version.")

def _prompt_for_update(window, message: str) -> bool:
    """Ask before applying an update; no dialog available means no update."""
    dialog = getattr(window, "create_confirmation_dialog", None)
    if dialog is None:
        logging.info("Update available but no confirmation dialog; not applying: %s", message)
        return False
    try:
        return bool(dialog("MonkeyBot update available", f"{message}\n\nUpdate now? MonkeyBot will need a restart afterwards."))
    except Exception:
        logging.getLogger(__name__).exception("Update confirmation dialog failed; not applying.")
        return False


def _restart_engine_prompt(window, root: Path) -> None:
    """One restart click finishes an auto-update applied mid-session."""
    from .auto_update import engine_parity

    matches, running, checkout = engine_parity(BASE_URL, root)
    if matches is not False:
        _show_update_toast(window)
        return
    message = (
        f"Update installed ({checkout['buildId']}). The running engine is "
        f"still on {running.get('runningBuildId') or running.get('buildId') if running else 'an older build'}."
    )
    if _prompt_for_update(window, message):
        token = os.environ.get("MONKEY_BOT_API_TOKEN", "")
        try:
            request = urllib.request.Request(
                f"{BASE_URL}/api/system/restart-engine", data=b"{}", method="POST",
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"},
            )
            urllib.request.urlopen(request, timeout=3.0).read()
            logging.info("Engine restart requested after auto-update.")
        except Exception:
            logging.exception("Engine restart request failed; restart MonkeyBot manually.")
            _show_update_toast(window)
    else:
        _show_update_toast(window)


def _start_background_auto_update(root: Path, window, platform: str = "desktop") -> None:
    """Check after the window is visible, then keep checking periodically.

    MONKEYBOT_UPDATE_MODE: "auto" (default — clean fast-forward pulls
    itself, then one restart click relaunches the engine), "prompt",
    "check" (log/toast only), or "off". The pull is fast-forward only
    and refuses a dirty or diverged tree (app/update_check.py).
    """
    from .auto_update import resolve_mode, start_periodic_auto_update

    mode = resolve_mode()
    if mode == "off":
        return
    def update() -> None:
        try:
            from .auto_update import publish_build_env, run_auto_update

            status = run_auto_update(
                root, mode=mode, platform=platform,
                confirm=lambda st: _prompt_for_update(window, st.message),
            )
            publish_build_env(root, status, platform)
            if status.state == "applied":
                _restart_engine_prompt(window, root)
            elif status.update_available:
                os.environ["MONKEY_BOT_DESKTOP_UPDATE_STATUS"] = "Update Blocked"
        except Exception:
            logging.getLogger(__name__).exception("%s background auto-update failed.", platform)
    threading.Thread(target=update, name=f"monkeybot-{platform}-auto-update", daemon=True).start()
    start_periodic_auto_update(
        root, platform=platform,
        on_applied=lambda status: _restart_engine_prompt(window, root),
    )

def _watch_api_and_load(window, base_url: str, commit_hash: str, timeout_seconds: float = 25.0) -> None:
    """Poll health every 50ms and swap the splash for the live deck when ready."""
    def wait_and_load() -> None:
        deadline = time.monotonic() + timeout_seconds
        health_url = f"{base_url}/api/health"
        last_error = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=0.35) as response:
                    if response.status in (200, 401, 403):
                        window.load_url(f"{base_url}/?v={quote(_resolved_commit(commit_hash), safe='')}")
                        return
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    window.load_url(f"{base_url}/?v={quote(_resolved_commit(commit_hash), safe='')}")
                    return
                last_error = exc
            except (OSError, urllib.error.URLError) as exc:
                last_error = exc
            time.sleep(0.05)
        logging.error("Local MonkeyBot API did not become ready: %s", last_error or "startup timeout")
        try:
            window.load_html(_SPLASH_HTML.replace("MONKEYBOT</h1>", "MONKEYBOT</h1><p>Still starting — please wait</p>"))
        except Exception:
            pass
    threading.Thread(target=wait_and_load, name="monkeybot-api-readiness", daemon=True).start()


def run_desktop() -> int:
    global PORT, BASE_URL
    root = repository_root()
    root.mkdir(parents=True, exist_ok=True)
    if _relaunch_with_preferred_pythonw(root):
        return 0
    os.chdir(root)
    sys.path.insert(0, str(root))
    log_path = _LOG_PATH
    # Rotating structured JSON log (redacted before writing) instead of
    # the old append-forever plain-text launcher log.
    from .log_files import configure_file_logging
    configure_file_logging(_LOG_DIR, filename=_LOG_PATH.name)
    if os.name != "nt":
        raise RuntimeError("app.desktop_launcher is the Windows launcher; use app.linux_desktop_launcher on Linux.")
    commit_hash = _resolved_commit()

    token = _configure_environment(root)
    listener: socket.socket | None = None
    server = None
    server_thread: threading.Thread | None = None

    try:
        import uvicorn

        configured_redirect_uri = os.environ.get("DISCORD_REDIRECT_URI", "").strip() or DEFAULT_DISCORD_REDIRECT_URI
        callback_port = _desktop_discord_callback_port(configured_redirect_uri)
        if callback_port not in (None, 8000):
            raise RuntimeError("Windows MonkeyBot Desktop is locked to http://localhost:8000; update DISCORD_REDIRECT_URI to use port 8000.")
        BASE_URL = "http://localhost:8000"
        # Auto-update FIRST: pull a clean fast-forward before any engine
        # starts or is attached to, so this launch runs the latest build.
        try:
            commit_hash, _update_status = _auto_update_repository(root)
            logging.info("Auto-update: checkout %s • %s", commit_hash, _update_status)
        except Exception:
            logging.exception("Pre-start auto-update failed; running installed build.")
        # Reuse the already-running engine (Desktop, MultiPlayer, or Universe)
        # instead of trying to bind port 8000 a second time.
        try:
            _wait_for_api(timeout_seconds=0.45)
            api_already_running = True
        except RuntimeError:
            api_already_running = False
        if api_already_running:
            PORT, listener = 8000, None
            logging.info("Attaching to existing MonkeyBot API at %s", BASE_URL)
            try:
                from .auto_update import engine_parity
                _matches, _running, _checkout = engine_parity(BASE_URL, root)
                if _matches is False:
                    logging.warning(
                        "Running engine build %s != checkout %s; background "
                        "auto-update will offer an engine restart.",
                        (_running or {}).get("runningBuildId"), _checkout["buildId"])
                elif _matches is None:
                    logging.warning("Engine build parity unproven (unknown commit).")
            except Exception:
                logging.exception("Engine parity check failed.")
        else:
            PORT, listener = _bind_available_local_port(8000, 8000)
        os.environ["MONKEY_BOT_PORT"] = str(PORT)
        os.environ["DISCORD_REDIRECT_URI"] = configured_redirect_uri
        app_url = desktop_url(token)
        logging.info("Windows MonkeyBot API locked to %s", BASE_URL)

        if listener is not None:
            config = uvicorn.Config(
                "app.main:app",
                host=HOST,
                port=PORT,
                log_level="warning",
                access_log=False,
                reload=False,
                log_config=None,
            )
            server = uvicorn.Server(config)
            server_thread = threading.Thread(
                target=server.run,
                kwargs={"sockets": [listener]},
                name="monkey-bot-api",
                daemon=True,
            )
            server_thread.start()

        try:
            import webview
        except Exception as exc:
            logging.info("pywebview could not be initialized (%s); trying Edge/Chrome app mode.", exc)
            webview = None

        if webview is not None:
            try:
                logging.info("Starting native pywebview desktop window.")
                icon_path = root / "assets" / "icons" / "monkeybot_desktop.ico"
                window = webview.create_window(
                    "MonkeyBot Desktop",
                    html=_SPLASH_HTML,
                    width=1360,
                    height=840,
                    min_size=(960, 640),
                    maximized=False,
                    resizable=True,
                    fullscreen=False,
                    background_color="#090b10",
                    text_select=True,
                    frameless=False,
                )
                if os.name == "nt":
                    window.events.shown += lambda: _apply_windows_window_icon(icon_path)
                def _on_window_shown(*_args):
                    _watch_api_and_load(window, BASE_URL, commit_hash)
                    def _post_show_maintenance():
                        try:
                            from app.desktop_icon import ensure_desktop_icons
                            ensure_desktop_icons(root)
                            _ensure_desktop_shortcut(root)
                        except Exception:
                            logging.getLogger(__name__).exception("Post-launch desktop maintenance failed.")
                    threading.Thread(target=_post_show_maintenance, name="monkeybot-desktop-maintenance", daemon=True).start()
                    _start_background_auto_update(root, window, "windows")
                window.events.shown += _on_window_shown
                from app.webview_storage import start_webview
                start_webview(webview, 'monkeybot', debug=False)
            except Exception:
                logging.exception("pywebview failed; falling back to Edge/Chrome app mode.")
                _launch_browser_fallback(app_url, root)
        else:
            logging.info("pywebview is unavailable; trying Microsoft Edge/Chrome app mode.")
            _launch_browser_fallback(app_url, root)

        if server is not None:
            server.should_exit = True
        if server_thread is not None:
            server_thread.join(timeout=8)
        logging.info("MonkeyBot Desktop closed.")
        return 0
    except Exception as exc:
        logging.exception("MonkeyBot Desktop failed to start.")
        _show_error(str(exc), log_path)
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if server_thread is not None and server_thread.is_alive():
            server_thread.join(timeout=8)
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(run_desktop())
