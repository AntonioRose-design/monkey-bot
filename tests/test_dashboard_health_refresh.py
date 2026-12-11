import unittest
from pathlib import Path


class DashboardHealthRefreshTests(unittest.TestCase):
    def test_desktop_screen_and_log_refresh_are_manual_and_periodic(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="refreshAll"', html)
        self.assertIn("async function refreshScreen()", html)
        self.assertIn("setInterval(function(){refreshScreen()},1500)", html)
        self.assertIn("setInterval(function(){refreshLogs();updateHarvesterStatus()},2000)", html)
        self.assertIn("fleetTimer=setInterval(function(){refreshFleet().catch(function(){});refreshRotationStatus()},6000)", html)
        self.assertIn("rotationTimer=setInterval(function(){refreshRotationStatus()},2000)", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)

    def test_desktop_polling_requires_session_token_and_visible_window(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("async function unlock(value)", html)
        self.assertIn("sessionStorage.setItem('monkeyBotApiToken',token)", html)
        self.assertIn("if(document.hidden)return;", html)
        self.assertIn("if(logBusy||!token||document.hidden)return;", html)
        self.assertIn("if(galleryBusy||document.hidden)return;", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)


if __name__ == "__main__":
    unittest.main()
