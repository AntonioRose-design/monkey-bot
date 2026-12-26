import json
import os
import tempfile
import urllib.error
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from app import linux_desktop_launcher as linux
from app import desktop_launcher as windows


class LinuxDesktopReadinessTests(unittest.TestCase):
    def test_linux_launcher_auto_pulls_clean_fast_forward_by_default(self):
        from app.update_check import UpdateStatus

        available = UpdateStatus(
            state="update_available", current_commit="abc123", behind=1, source="main")
        applied = UpdateStatus(state="applied", current_commit="def456")
        with patch("app.auto_update.check_for_update", return_value=available), \
                patch("app.auto_update.apply_update", return_value=applied) as apply:
            commit, status = linux._auto_update_repository(Path("/tmp/monkeybot"))
        self.assertEqual(status, "Update Installed")
        apply.assert_called_once_with(Path("/tmp/monkeybot"), confirmed=True)

    def test_linux_launcher_falls_back_to_cached_checkout_when_offline(self):
        from app.update_check import UpdateStatus

        offline = UpdateStatus(state="offline", current_commit="abc123")
        with patch("app.auto_update.check_for_update", return_value=offline):
            commit, status = linux._auto_update_repository(Path("/tmp/monkeybot"))
        self.assertEqual(commit, "abc123")
        self.assertEqual(status, "Offline \u2022 Cached")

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
        self.assertIn("http://localhost:8000", html)
        self.assertIn("if(isLocalHttp)add(window.location.origin)", html)
        self.assertLess(html.index("if(isLocalHttp)add(window.location.origin)"), html.index("add('http://localhost:8000')"))
        self.assertIn("function apiUrl(path)", html)
        self.assertIn("Date.now()+(Number(timeoutMs)||6000)", html)
        self.assertIn("Finding MonkeyBot’s local API and waiting for startup", html)
        self.assertIn("await ensureLocalApiReady()", html)
        self.assertIn("byId('discordLogin').addEventListener('click',function(){authInteractionStarted=true;startDiscordSignIn()})", html)
        launcher = (Path(__file__).resolve().parents[1] / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("use app.linux_desktop_launcher on Linux", launcher)
        self.assertNotIn("from .linux_desktop_launcher import run_desktop", launcher)
        linux_launcher = (Path(__file__).resolve().parents[1] / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        # Auto-update by default (2026-12-25) via the shared
        # fast-forward-only path; dirty/diverged still block.
        self.assertIn("from .auto_update import", linux_launcher)
        self.assertIn("run_auto_update", linux_launcher)
        self.assertNotIn('"pull"', linux_launcher)

    def test_local_api_cors_allows_loopback_aliases_and_supported_hosted_origins(self):
        from app.main import app
        cors = next(item for item in app.user_middleware if item.cls.__name__ == "CORSMiddleware")
        pattern = cors.kwargs.get("allow_origin_regex", "")
        self.assertIn("localhost", pattern)
        self.assertIn("127\\.0\\.0\\.1", pattern)
        self.assertRegex("http://127.0.0.1:8000", pattern)
        self.assertRegex("http://localhost:8000", pattern)
        self.assertIn("pages", pattern)

    def test_discord_callback_default_remains_stable_localhost(self):
        from app import main
        self.assertEqual(
            main.DEFAULT_DISCORD_REDIRECT_URI,
            "http://localhost:8000/api/auth/discord/callback",
        )

    def test_startup_bootstraps_persistent_generated_auth_credentials(self):
        from app import main
        with tempfile.TemporaryDirectory() as directory:
            auth_file = Path(directory) / "data" / "desktop_auth.json"
            with patch.object(main, "_DESKTOP_AUTH_FILE", auth_file), patch.dict(
                os.environ,
                {"MONKEY_BOT_SESSION_SECRET": "", "MONKEY_BOT_BETA_ACCESS_KEY": ""},
            ):
                credentials = main._bootstrap_desktop_auth()
            persisted = json.loads(auth_file.read_text(encoding="utf-8"))
        self.assertTrue(credentials["MONKEY_BOT_SESSION_SECRET"])
        self.assertGreaterEqual(len(credentials["MONKEY_BOT_BETA_ACCESS_KEY"]), 40)
        self.assertEqual(persisted["MONKEY_BOT_SESSION_SECRET"], credentials["MONKEY_BOT_SESSION_SECRET"])
        self.assertEqual(persisted["MONKEY_BOT_BETA_ACCESS_KEY"], credentials["MONKEY_BOT_BETA_ACCESS_KEY"])

    def test_linux_desktop_uses_native_pyqt6_chromium_after_http_readiness(self):
        launcher = (Path(__file__).resolve().parents[1] / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('BASE_URL = "http://127.0.0.1:8000"', launcher)
        self.assertIn('HEALTH_URL = "http://127.0.0.1:8000/api/health"', launcher)
        self.assertIn('from PyQt6.QtWebEngineWidgets import QWebEngineView', launcher)
        self.assertIn("persistent_qt_view(QWebEngineView, QWebEnginePage, QWebEngineProfile, 'monkeybot', window)", launcher)
        self.assertIn('view.setUrl(QUrl(url))', launcher)
        self.assertIn('return app.exec()', launcher)
        self.assertNotIn('import webview', launcher.lower())
        self.assertNotIn('xdg-open', launcher)
        self.assertNotIn('file://', launcher)
        self.assertIn('_launch_qt_window(f"{BASE_URL}/?v={commit}")', launcher)
        self.assertLess(launcher.index('_wait_for_api(timeout=STARTUP_TIMEOUT_SECONDS, server=server)'), launcher.index('_launch_qt_window(f"{BASE_URL}/?v={commit}")'))
        script = (Path(__file__).resolve().parents[1] / "scripts" / "launch_monkeybot_linux.sh").read_text(encoding="utf-8")
        self.assertIn("-m app.linux_desktop_launcher", script)


    def test_linux_icon_installer_uses_named_hicolor_png_and_refreshes_desktop_database(self):
        root = Path(__file__).resolve().parents[1]
        installer = (root / "install_linux.sh").read_text(encoding="utf-8")
        desktop = (root / "Create-MonkeyBot-Desktop.sh").read_text(encoding="utf-8")
        self.assertIn('ICON_ROOT="$ROOT/assets/icons"', installer)
        self.assertIn("monkeybot_desktop", installer)
        self.assertIn('test -s "$ICON_ROOT/$name.png"', installer)
        self.assertIn('install -m 0644 "$ICON_ROOT/$name.png"', installer)
        # Icon is a hicolor theme name installed by the loop above, not
        # an absolute path into the checkout.
        self.assertIn("Icon=$icon", installer)
        self.assertNotIn("Icon=$ICON_ROOT", installer)
        self.assertIn("gtk-update-icon-cache", installer)
        self.assertIn("update-desktop-database", installer)
        # The standalone shortcut script installs its theme icon too;
        # Icon=monkeybot only resolves because of that install.
        self.assertIn('"$ICON_THEME/512x512/apps/monkeybot.png"', desktop)
        self.assertIn("Icon=monkeybot", desktop)
        self.assertIn("StartupWMClass=MonkeyBot Desktop", desktop)


if __name__ == "__main__":
    unittest.main()
