import unittest
from pathlib import Path


class DashboardHealthRefreshTests(unittest.TestCase):
    def test_connection_health_refresh_is_manual_and_periodic(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="refresh-health"', html)
        self.assertIn("async function refreshConnectionStatus()", html)
        self.assertIn("setInterval(()=>refreshConnectionStatus()", html)
        self.assertIn(")),60000)", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)

    def test_health_polling_requires_dashboard_token_and_visible_tab(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("if(apiToken&&!document.hidden)", html)
        self.assertIn("if(document.hidden){if(healthRefreshTimer)clearInterval(healthRefreshTimer)", html)
        self.assertIn("refresh().then(()=>{startHealthRefresh();return refreshConnectionStatus()})", html)


if __name__ == "__main__":
    unittest.main()
