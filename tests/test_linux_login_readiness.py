import subprocess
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
            linux._wait_for_api("http://127.0.0.1:8000")
        self.assertEqual(open_url.call_args.args[0], "http://127.0.0.1:8000/api/health")

    def test_linux_readiness_probe_treats_http_401_as_live_api(self):
        unauthorized = urllib.error.HTTPError(
            "http://127.0.0.1:8000/api/health", 401, "Unauthorized", {}, None
        )
        with patch.object(linux.urllib.request, "urlopen", side_effect=unauthorized) as open_url:
            linux._wait_for_api("http://127.0.0.1:8000", timeout=0.5)
        self.assertEqual(open_url.call_args.args[0], "http://127.0.0.1:8000/api/health")

    def test_linux_readiness_probe_treats_http_401_and_403_as_live_api(self):
        for status in (401, 403):
            response = urllib.error.HTTPError(
                "http://127.0.0.1:8000/api/health", status, "Auth required", {}, None
            )
            with self.subTest(status=status), patch.object(
                linux.urllib.request, "urlopen", side_effect=response
            ) as open_url:
                linux._wait_for_api("http://127.0.0.1:8000", timeout=0.5)
                self.assertEqual(open_url.call_args.args[0], "http://127.0.0.1:8000/api/health")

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
                with patch.object(windows.urllib.request, "urlopen", side_effect=probe) as open_url:
                    windows._wait_for_api(timeout_seconds=0.5)
                    self.assertEqual(open_url.call_args.args[0], "http://localhost:8000/api/health")

    def test_linux_readiness_probe_accepts_http_403_response(self):
        response = MagicMock()
        response.status = 403
        response.__enter__.return_value = response
        with patch.object(linux.urllib.request, "urlopen", return_value=response):
            linux._wait_for_api("http://127.0.0.1:8000", timeout=0.5)

    def test_api_health_alias_is_registered(self):
        from app.main import app
        paths = {getattr(route, 'path', None) for route in app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/api/health", paths)

    def test_login_auth_actions_wait_for_api_and_show_visible_status(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("async function ensureLocalApiReady()", html)
        self.assertIn("fetch('/api/health'", html)
        self.assertIn("Your sign-in request is queued and will retry automatically", html)
        self.assertIn("await ensureLocalApiReady()", html)
        self.assertIn("byId('discordLogin').addEventListener('click',startDiscordSignIn)", html)
        launcher = (Path(__file__).resolve().parents[1] / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("run_linux_desktop()", launcher)
        linux_launcher = (Path(__file__).resolve().parents[1] / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('"git", "pull", "--ff-only", "origin", "main"', linux_launcher)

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
