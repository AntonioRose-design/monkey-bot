import json
import os
import subprocess
import tempfile
import urllib.error
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from app import linux_desktop_launcher as linux
from app import desktop_launcher as windows


class LinuxDesktopReadinessTests(unittest.TestCase):
    def test_linux_launcher_auto_updates_main_with_fast_forward_only(self):
        results = [
            subprocess.CompletedProcess(["git"], 0, "abc123\n", ""),
            subprocess.CompletedProcess(["git"], 0, "Already up to date.\n", ""),
            subprocess.CompletedProcess(["git"], 0, "def456\n", ""),
        ]
        with patch.object(linux.subprocess, "run", side_effect=results) as run:
            commit, status = linux._auto_update_repository(Path("/tmp/monkeybot"))
        self.assertEqual(commit, "def456")
        self.assertEqual(status, "Up to Date")
        pull = run.call_args_list[1].args[0]
        self.assertEqual(pull, ["git", "pull", "--ff-only", "origin", "main"])
        self.assertEqual(run.call_args_list[1].kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_linux_launcher_falls_back_to_cached_checkout_when_offline(self):
        with patch.object(linux.subprocess, "run", side_effect=OSError("offline")):
            commit, status = linux._auto_update_repository(Path("/tmp/monkeybot"))
        self.assertEqual(commit, "unknown")
        self.assertEqual(status, "Offline • Cached")

    def test_linux_readiness_probe_uses_api_health_route(self):
        response = MagicMock()
        response.status = 200
        response.__enter__.return_value = response
        with patch.object(linux.urllib.request, "urlopen", return_value=response) as open_url:
            linux._wait_for_api()
        self.assertEqual(open_url.call_args.args[0], linux.HEALTH_URL)

    def test_linux_readiness_probe_rejects_http_401_until_health_is_200(self):
        unauthorized = urllib.error.HTTPError(
            "http://127.0.0.1:8000/api/health", 401, "Unauthorized", {}, None
        )
        with patch.object(linux.urllib.request, "urlopen", side_effect=unauthorized) as open_url:
            with self.assertRaises(RuntimeError):
                linux._wait_for_api(timeout=0.12)
        self.assertEqual(open_url.call_args.args[0], linux.HEALTH_URL)

    def test_linux_readiness_probe_rejects_auth_responses_as_not_ready(self):
        for status in (401, 403):
            response = urllib.error.HTTPError(
                "http://127.0.0.1:8000/api/health", status, "Auth required", {}, None
            )
            with self.subTest(status=status), patch.object(
                linux.urllib.request, "urlopen", side_effect=response
            ) as open_url:
                with self.assertRaises(RuntimeError):
                    linux._wait_for_api(timeout=0.12)
                self.assertEqual(open_url.call_args.args[0], linux.HEALTH_URL)

    def test_windows_readiness_probe_accepts_200_401_and_403(self):
        for status in (200, 401, 403):
            with self.subTest(status=status):
                if status == 200:
                    response = MagicMock()
                    response.status = status
                    response.__enter__.return_value = response
                    probe = response
                else:
                    probe = urllib.error.HTTPError(
                        "http://localhost:8000/api/health", status, "Auth required", {}, None
                    )
                with patch.object(
                    windows.urllib.request, "urlopen",
                    return_value=probe if status == 200 else None,
                    side_effect=None if status == 200 else probe,
                ) as open_url:
                    windows._wait_for_api(timeout_seconds=0.5)
                    self.assertEqual(open_url.call_args.args[0], "http://localhost:8000/api/health")

    def test_linux_readiness_probe_rejects_http_403_response(self):
        response = urllib.error.HTTPError(
            "http://127.0.0.1:8000/api/health", 403, "Forbidden", {}, None
        )
        with patch.object(linux.urllib.request, "urlopen", side_effect=response):
            with self.assertRaises(RuntimeError):
                linux._wait_for_api(timeout=0.12)

    def test_api_health_alias_is_registered(self):
        from app.main import app
        paths = {getattr(route, 'path', None) for route in app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/api/health", paths)

    def test_login_auth_actions_wait_for_api_and_show_visible_status(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("async function ensureLocalApiReady(timeoutMs)", html)
        self.assertIn("http://127.0.0.1:8000", html)
        self.assertNotIn("http://localhost:8000", html)
        self.assertIn("function apiUrl(path)", html)
        self.assertIn("Date.now()+(Number(timeoutMs)||6000)", html)
        self.assertIn("Finding MonkeyBot’s local API and waiting for startup", html)
        self.assertIn("await ensureLocalApiReady()", html)
        self.assertIn("byId('discordLogin').addEventListener('click',startDiscordSignIn)", html)
        launcher = (Path(__file__).resolve().parents[1] / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("run_linux_desktop()", launcher)
        linux_launcher = (Path(__file__).resolve().parents[1] / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('"git", "pull", "--ff-only", "origin", "main"', linux_launcher)

    def test_local_api_cors_allows_loopback_aliases_and_supported_hosted_origins(self):
        from app.main import app
        cors = next(item for item in app.user_middleware if item.cls.__name__ == "CORSMiddleware")
        pattern = cors.kwargs.get("allow_origin_regex", "")
        self.assertIn("localhost", pattern)
        self.assertIn("127\\.0\\.0\\.1", pattern)
        self.assertRegex("http://127.0.0.1:8000", pattern)
        self.assertRegex("http://localhost:8000", pattern)
        self.assertIn("pages", pattern)

    def test_discord_callback_default_uses_ipv4_loopback(self):
        from app import main
        self.assertEqual(
            main.DEFAULT_DISCORD_REDIRECT_URI,
            "http://127.0.0.1:8000/api/auth/discord/callback",
        )

    def test_startup_bootstraps_persistent_default_auth_credentials(self):
        from app import main
        from app.beta_auth import DEFAULT_BETA_ACCESS_KEY
        with tempfile.TemporaryDirectory() as directory:
            auth_file = Path(directory) / "data" / "desktop_auth.json"
            with patch.object(main, "_DESKTOP_AUTH_FILE", auth_file), patch.dict(
                os.environ,
                {"MONKEY_BOT_SESSION_SECRET": "", "MONKEY_BOT_BETA_ACCESS_KEY": ""},
            ):
                credentials = main._bootstrap_desktop_auth()
            persisted = json.loads(auth_file.read_text(encoding="utf-8"))
        self.assertTrue(credentials["MONKEY_BOT_SESSION_SECRET"])
        self.assertEqual(credentials["MONKEY_BOT_BETA_ACCESS_KEY"], DEFAULT_BETA_ACCESS_KEY)
        self.assertEqual(persisted["MONKEY_BOT_SESSION_SECRET"], credentials["MONKEY_BOT_SESSION_SECRET"])
        self.assertEqual(persisted["MONKEY_BOT_BETA_ACCESS_KEY"], DEFAULT_BETA_ACCESS_KEY)

    def test_linux_desktop_uses_crostini_safe_webview_after_http_readiness(self):
        launcher = (Path(__file__).resolve().parents[1] / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('BASE_URL = "http://127.0.0.1:8000"', launcher)
        self.assertIn('HEALTH_URL = "http://127.0.0.1:8000/api/health"', launcher)
        self.assertIn('http://127.0.0.1:8000/api/auth/discord/callback', launcher)
        self.assertNotIn('http://localhost:8000', launcher)
        self.assertNotIn('xdg-open', launcher)
        self.assertIn('os.environ["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"', launcher)
        self.assertIn('os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"', launcher)
        self.assertIn('import webview', launcher)
        self.assertIn('webview.create_window("MonkeyBot Desktop", url)', launcher)
        self.assertIn('webview.start()', launcher)
        self.assertIn('_launch_webview(BASE_URL)', launcher)
        self.assertIn('STARTUP_TIMEOUT_SECONDS = 5.0', launcher)
        self.assertNotIn("file://", launcher)
        self.assertLess(launcher.index('_wait_for_api(timeout=STARTUP_TIMEOUT_SECONDS, server=server)'), launcher.index('_launch_webview(BASE_URL)'))
        self.assertIn('webview.create_window("MonkeyBot Desktop", url)', launcher)
        self.assertNotIn('shutil.which("xdg-open")', launcher)
        self.assertIn('.local" / "share" / "MonkeyBot" / "linux-launcher.log', launcher)
        script = (Path(__file__).resolve().parents[1] / "scripts" / "launch_monkeybot_linux.sh").read_text(encoding="utf-8")
        self.assertIn("export WEBKIT_DISABLE_COMPOSITING_MODE=1", script)
        self.assertIn("export WEBKIT_DISABLE_DMABUF_RENDERER=1", script)
        self.assertIn("-m app.linux_desktop_launcher", script)


    def test_linux_icon_installer_uses_named_hicolor_png_and_refreshes_desktop_database(self):
        root = Path(__file__).resolve().parents[1]
        installer = (root / "install_linux.sh").read_text(encoding="utf-8")
        desktop = (root / "Create-MonkeyBot-Desktop.sh").read_text(encoding="utf-8")
        self.assertIn("assets/monkeybot_icon.png", installer)
        self.assertIn("hicolor/256x256/apps/monkeybot.png", installer)
        self.assertIn("gtk-update-icon-cache", installer)
        self.assertIn("update-desktop-database", installer)
        self.assertIn('ICON="monkeybot"', desktop)
        self.assertIn("Icon=$ICON", desktop)
        self.assertIn("StartupWMClass=MonkeyBot Desktop", desktop)


if __name__ == "__main__":
    unittest.main()
