from pathlib import Path
import json
import unittest
from unittest.mock import patch

from app.multiplayer_launcher import MonkeyMultiPlayer


ROOT = Path(__file__).resolve().parents[1]


class MonkeyMultiPlayerNativeWindowTests(unittest.TestCase):
    def test_native_manager_url_and_decorated_platform_backends_are_configured(self):
        source = (ROOT / "app" / "multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertIn('DEFAULT_MANAGER_URL = "http://localhost:8000/?view=multiplayer"', source)
        self.assertIn('frameless=False', source)
        self.assertIn('webview.start(gui="edgechromium", debug=False)', source)
        self.assertIn('from PyQt6.QtWebEngineWidgets import QWebEngineView', source)
        self.assertIn('window.show()', source)
        self.assertNotIn("FramelessWindowHint", source)

    def test_portrait_player_launch_path_is_preserved(self):
        source = (ROOT / "app" / "multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertIn('parser.add_argument("--instance-id"', source)
        self.assertIn("app.start_instance(args.instance_id)", source)
        self.assertIn('window.protocol("WM_DELETE_WINDOW", self.close)', source)

    def test_open_desktop_manager_endpoint_targets_the_native_web_view(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("@app.post('/api/monkey-emulator/open-multiplayer')", source)
        route = source.split("@app.post('/api/monkey-emulator/open-multiplayer')", 1)[1].split("@app.post", 1)[0]
        self.assertIn('[sys.executable, "-m", "app.multiplayer_launcher", "--url", "http://localhost:8000/?view=multiplayer"]', route)
        self.assertIn("CREATE_NO_WINDOW", route)

    def test_multiplayer_page_uses_guest_auth_and_cyber_violet_cyan_theme(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        for value in ("#8b5cf6", "#06b6d4", "api/auth/guest", "api/monkey-emulator/instances",
                      "api/monkey-emulator/open-player", "api/monkey-emulator/auto-provision-all"):
            self.assertIn(value, page)

    def test_native_manager_automatically_creates_and_protects_local_guest_session(self):
        class Response:
            status = 200
            def __init__(self, payload):
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self):
                return json.dumps(self.payload).encode("utf-8")

        requests = []
        def open_url(request, timeout=4):
            requests.append((request.get_full_url(), request.get_method(), timeout))
            url, method = request.get_full_url(), request.get_method()
            if url.endswith("/api/health"):
                return Response({"status": "ok"})
            if url.endswith("/api/auth/options"):
                return Response({"guest_mode_enabled": True})
            if url.endswith("/api/auth/guest") and method == "POST":
                return Response({"session_token": "generated-local-session"})
            raise AssertionError(f"Unexpected local auth request: {method} {url}")

        window = object.__new__(MonkeyMultiPlayer)
        with patch.dict("os.environ", {"MONKEY_BOT_API_TOKEN": ""}), \
             patch("pathlib.Path.read_text", side_effect=OSError("no desktop token file")), \
             patch("scripts.heartbeat_secrets.get_secret", side_effect=RuntimeError("no saved session")), \
             patch("scripts.heartbeat_secrets.set_secret") as save_secret, \
             patch("app.multiplayer_launcher.urllib.request.urlopen", side_effect=open_url):
            token = window._local_api_token()

        self.assertEqual(token, "generated-local-session")
        save_secret.assert_called_once_with("desktop-session", "generated-local-session")
        self.assertEqual(
            [method for _url, method, _timeout in requests],
            ["GET", "GET", "POST"],
        )
        self.assertTrue(all(url.startswith("http://") for url, _method, _timeout in requests))

    def test_windows_and_linux_installers_already_register_the_manager_shortcut(self):
        windows = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        linux = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        self.assertIn("Monkey MultiPlayer.lnk", windows)
        self.assertIn("app.multiplayer_launcher", windows)
        self.assertIn("monkey-multiplayer.desktop", linux)
        self.assertIn("app.multiplayer_launcher", linux)


if __name__ == "__main__":
    unittest.main()
