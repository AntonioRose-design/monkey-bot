from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DesktopLauncherTemplateTests(unittest.TestCase):
    def test_bat_launcher_updates_or_clones_main_and_runs_powershell(self):
        launcher = (ROOT / "Launch-Monkey-Bot.bat").read_text(encoding="utf-8")
        self.assertIn("https://github.com/AntonioRose-design/monkey-bot.git", launcher)
        self.assertIn("%USERPROFILE%\\monkey-bot", launcher)
        self.assertIn('git -C "%BOT_DIR%" pull --ff-only origin main', launcher)
        self.assertIn('git clone "%REPO_URL%" "%BOT_DIR%"', launcher)
        self.assertIn(
            'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%START_SCRIPT%"',
            launcher,
        )
        self.assertIn("start_monkey_tunnel.ps1", launcher)
        self.assertNotIn("monkey_token=", launcher)
        self.assertNotIn("Bearer ", launcher)

    def test_tunnel_script_bootstraps_venv_dependencies_and_cloudflared(self):
        script = (ROOT / "scripts" / "start_monkey_tunnel.ps1").read_text(encoding="utf-8")
        self.assertIn("requirements-dev.txt", script)
        self.assertIn("-m venv", script)
        self.assertIn("Python.Python.3.11", script)
        self.assertIn("Cloudflare.cloudflared", script)
        self.assertIn("$env:Path = @($machinePath, $userPath, $env:Path) -join ';'", script)
        self.assertLess(script.index("$env:Path = @($machinePath, $userPath, $env:Path) -join ';'"),
                        script.index("$cloudflaredCommand = Get-Command cloudflared"))
        self.assertIn("-1978335189", script)
        self.assertIn(r"\b429\b", script)
        self.assertIn("npx.cmd", script)
        self.assertIn("'localtunnel','--port','8000'", script)
        self.assertIn(".loca\\.lt", script)
        self.assertIn("ExecutionPolicy Bypass", (ROOT / "Launch-Monkey-Bot.bat").read_text(encoding="utf-8"))

    def test_native_desktop_launcher_opens_local_loopback_only_and_keeps_token_in_fragment(self):
        from app.desktop_launcher import BASE_URL, HOST, PORT, desktop_url

        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(PORT, 8000)
        self.assertEqual(BASE_URL, "http://127.0.0.1:8000")
        url = desktop_url("test-token+/")
        self.assertTrue(url.startswith(BASE_URL + "/#monkey-bot-token="))
        self.assertNotIn("test-token", url.split("#", 1)[0])
        self.assertIn("test-token%2B%2F", url)

    def test_desktop_installers_and_three_column_solar_banana_ui_are_present(self):
        desktop = (ROOT / "MonkeyBot-Desktop.bat").read_text(encoding="utf-8")
        shortcut = (ROOT / "Create-MonkeyBot-Desktop-Shortcut.bat").read_text(encoding="utf-8")
        shortcut_script = (ROOT / "scripts" / "create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        requirements = (ROOT / "requirements-desktop.txt").read_text(encoding="utf-8")
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        launcher = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("requirements-desktop.txt", desktop)
        self.assertIn("pythonw.exe", desktop)
        self.assertIn("create_desktop_shortcut.ps1", shortcut)
        self.assertIn("MonkeyBot Desktop.lnk", shortcut_script)
        self.assertIn("pywebview", requirements)
        self.assertIn("pytesseract", requirements)
        self.assertIn("frameless=True", launcher)
        self.assertIn("--app=", launcher)
        self.assertIn("grid-template-columns:minmax(260px,310px) minmax(490px,1fr) minmax(330px,410px)", html)
        self.assertIn("#facc15", html)
        self.assertIn("#07090e", html)
        self.assertIn("Auto-Capture & Learn Screens", html)
        self.assertIn("window.setInterval(function(){refreshScreen()},1500)", html)
        self.assertIn("api('/api/logs'", html)
        self.assertNotIn("#00ff00", html.lower())
        self.assertNotIn("#00ff00", html.lower())

    def test_native_desktop_launcher_opens_local_loopback_only_and_keeps_token_in_fragment(self):
        from app.desktop_launcher import BASE_URL, HOST, PORT, desktop_url

        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(PORT, 8000)
        self.assertEqual(BASE_URL, "http://127.0.0.1:8000")
        url = desktop_url("test-token+/")
        self.assertTrue(url.startswith(BASE_URL + "/#monkey-bot-token="))
        self.assertNotIn("test-token", url.split("#", 1)[0])
        self.assertIn("test-token%2B%2F", url)

    def test_desktop_installers_and_three_column_solar_banana_ui_are_present(self):
        desktop = (ROOT / "MonkeyBot-Desktop.bat").read_text(encoding="utf-8")
        shortcut = (ROOT / "Create-MonkeyBot-Desktop-Shortcut.bat").read_text(encoding="utf-8")
        shortcut_script = (ROOT / "scripts" / "create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        requirements = (ROOT / "requirements-desktop.txt").read_text(encoding="utf-8")
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        launcher = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("requirements-desktop.txt", desktop)
        self.assertIn("pythonw.exe", desktop)
        self.assertIn("create_desktop_shortcut.ps1", shortcut)
        self.assertIn("MonkeyBot Desktop.lnk", shortcut_script)
        self.assertIn("pywebview", requirements)
        self.assertIn("pytesseract", requirements)
        self.assertIn("frameless=True", launcher)
        self.assertIn("--app=", launcher)
        self.assertIn("grid-template-columns:minmax(260px,310px) minmax(490px,1fr) minmax(330px,410px)", html)
        self.assertIn("#facc15", html)
        self.assertIn("#07090e", html)
        self.assertIn("Auto-Capture & Learn Screens", html)
        self.assertIn("window.setInterval(function(){refreshScreen()},1500)", html)
        self.assertIn("api('/api/logs'", html)
        self.assertNotIn("#00ff00", html.lower())
        self.assertNotIn("#008000", html.lower())

    def test_log_api_and_event_contract_are_documented(self):
        docs = (ROOT / "docs" / "execution-log-events.md").read_text(encoding="utf-8")
        self.assertIn("GET /api/logs", docs)
        self.assertIn("DELETE /api/logs", docs)
        self.assertIn("POST /api/logs", docs)
        self.assertIn("Popup Dismissal", docs)
        self.assertIn("Template Matching", docs)
        self.assertIn("OCR Preflight", docs)


if __name__ == "__main__":
    unittest.main()
