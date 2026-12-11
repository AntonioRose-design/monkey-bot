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
        self.assertIn("HTTP(?:\\s+status)?", script)
        self.assertIn("npx.cmd", script)
        self.assertIn("'localtunnel','--port','8000'", script)
        self.assertIn(".loca\\.lt", script)
        self.assertIn("ExecutionPolicy Bypass", (ROOT / "Launch-Monkey-Bot.bat").read_text(encoding="utf-8"))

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
