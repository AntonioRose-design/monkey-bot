from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from functools import partial

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
except ImportError:  # pragma: no cover - CI installs requirements-dev.txt
    sync_playwright = None
    PlaywrightTimeoutError = TimeoutError

ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = ROOT / "app" / "static"
ICON_ROOT = ROOT / "assets" / "icons"


@unittest.skipIf(os.name == "nt", "Chromium UI tests run on the Ubuntu CI job.")
@unittest.skipIf(sync_playwright is None, "Install requirements-dev.txt to run Playwright UI tests.")
class MonkeyBotBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = partial(SimpleHTTPRequestHandler, directory=str(STATIC_ROOT))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=5)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 1000})
        self.page = self.context.new_page()
        self.api_calls = []
        self.page.add_init_script("""
          window.__openedUniverseUrls = [];
          const nativeOpen = window.open.bind(window);
          window.open = (url, target, features) => {
            window.__openedUniverseUrls.push(String(url));
            return null;
          };
          localStorage.setItem('monkeyBotSessionToken', 'playwright-local-session');
          localStorage.setItem('monkeyBotSessionExpiresAt', String(Date.now() + 3600000));
        """)
        self.page.route("**/api/**", self._mock_api)

    def tearDown(self):
        self.context.close()

    def _mock_api(self, route):
        request = route.request
        from urllib.parse import urlparse
        path = urlparse(request.url).path
        method = request.method.upper()
        if method != "GET":
            self.api_calls.append((method, path))
        if path == "/api/health":
            payload = {"status": "ok", "version": "playwright"}
        elif path == "/api/auth/options":
            payload = {"guest_mode_enabled": True, "beta_key_enabled": False, "discord_enabled": False}
        elif path == "/api/auth/guest":
            payload = {"session_token": "playwright-local-session", "expires_in": 3600}
        elif path == "/api/auth/verify":
            payload = {"valid": True, "session_type": "guest"}
        elif path == "/api/monkey-emulator/instances":
            payload = {
                "instances": [{
                    "id": "qemu-guest-01", "name": "MonkeyEmu-01", "group": "Mains",
                    "running": False, "game_foreground_verified": False, "adb_port": 5555,
                    "ram_mb": None, "cpu_percent": None
                }],
                "groups": ["Mains"]
            }
        elif path == "/api/monkey-emulator/status":
            payload = {"ant_legion_update_settings": {"auto_update_enabled": False}}
        elif path == "/api/instances":
            payload = [{
                "id": "ld14-farm-beard", "name": "[LD14] 3 Farm Beard",
                "provider": "LDPlayer", "status": "online", "bot_enabled": False,
                "adb_port": 5555, "endpoint": "127.0.0.1:5555", "group": "Farms"
            }]
        elif path == "/api/instances/discover":
            payload = {"discovered": 1, "running": 1, "stopped": 0}
        else:
            payload = {"ok": True, "success": True, "message": "Playwright mock completed."}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    def test_monkeybot_topbar_quick_actions_opens_and_switches_universe(self):
        self.page.goto(self.base_url + "/")
        trigger = self.page.locator("#quickActionsButton")
        trigger.wait_for(state="visible", timeout=15000)
        trigger.click()
        dialog = self.page.locator("#quickActionsModal")
        self.assertTrue(dialog.evaluate("(el) => el.classList.contains('is-open')"))
        self.assertTrue(dialog.get_by_role("button", name="Start All Farms").is_visible())
        # Same-window navigation (no external browser pop-out).
        self.page.route("**ant-legion-multiverse.pages.dev**",
                        lambda route: route.fulfill(status=200, content_type="text/html", body="<title>AccountMaster</title>"))
        dialog.get_by_role("button", name="Switch Universe · 3 · AccountMaster").click(force=True)
        self.page.wait_for_url("https://ant-legion-multiverse.pages.dev/", timeout=15000)

    def test_multiplayer_quick_actions_css_and_local_nest_autodiscovery(self):
        self.page.goto(self.base_url + "/multiplayer.html")
        # Startup account-select prompt is modal: dismiss it like a user
        # who wants the deck without starting anything.
        self.page.locator("#accountSelect.is-open").wait_for(state="visible", timeout=15000)
        self.page.locator("#acctSkip").click()
        self.page.locator("#connection").wait_for(state="visible", timeout=15000)
        self.page.locator('#list article[data-instance-source="host"]').filter(
            has_text="[LD14] 3 Farm Beard"
        ).wait_for(state="visible", timeout=15000)
        self.assertEqual(self.page.locator("#total").inner_text(), "2")

        css = self.page.evaluate("""() => ({
          backgroundToken: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),
          panelToken: getComputedStyle(document.documentElement).getPropertyValue('--panel2').trim(),
          backgroundColor: getComputedStyle(document.body).backgroundColor,
          backgroundImage: getComputedStyle(document.body).backgroundImage,
          font: getComputedStyle(document.body).fontFamily,
          kpis: getComputedStyle(document.querySelector('.kpis')).display,
          fleetControls: getComputedStyle(document.querySelector('.fleet-controls')).display,
          toolbar: getComputedStyle(document.querySelector('.toolbar')).display
        })""")
        # Violet runtime identity (approved redesign 2026-12-24).
        self.assertEqual(css["backgroundToken"], "#0d0618")
        self.assertEqual(css["panelToken"], "#0f131c")
        self.assertEqual(css["backgroundColor"], "rgb(13, 6, 24)")
        self.assertIn("radial-gradient", css["backgroundImage"])
        self.assertIn("Inter", css["font"])
        self.assertEqual(css["kpis"], "grid")
        self.assertEqual(css["fleetControls"], "flex")
        self.assertEqual(css["toolbar"], "grid")

        for selector in ("#startAll", "#stopAll", "#ecoAll"):
            self.assertTrue(self.page.locator(selector).is_visible(), f"Missing visible fleet control: {selector}")
        # Secondary tools live behind one collapsed "More nest tools".
        self.assertFalse(self.page.locator("#arrange").is_visible())
        self.page.locator(".more-nest-tools > summary").evaluate("el => el.click()")
        for selector in ("#arrange", "#syncApk"):
            self.assertTrue(self.page.locator(selector).is_visible(), f"Missing fleet control: {selector}")
        self.assertTrue(self.page.locator("#autoManage").is_visible())
        self.assertTrue(self.page.locator("#autoManage").is_enabled())

        self.page.locator("#quickActions").click(force=True)
        self.assertTrue(self.page.locator("#quickActionsModal").evaluate("(el) => el.classList.contains('is-open')"))
        self.page.locator('[data-quick-action="start-all-farms"]').click(force=True)
        self.page.locator("#glassDialog.is-open").wait_for(state="visible", timeout=5000)
        self.page.locator("#glassDialogConfirm").click()
        self.page.wait_for_function(
            "() => document.querySelector('#notice')?.textContent.includes('Start All Farms') || document.querySelector('#notice')?.textContent.includes('Starting all eligible farms')",
            timeout=15000
        )
        self.page.wait_for_timeout(300)
        paths = [path for method, path in self.api_calls if method == "POST"]
        self.assertIn("/api/monkey-emulator/start", paths)
        self.assertIn("/api/instances/ld14-farm-beard/start-bot", paths)

    def test_universe_splash_dom_has_no_crown_and_progress_reaches_100(self):
        import importlib.util
        launcher = ROOT / "app" / "universe_desktop_launcher.py"
        spec = importlib.util.spec_from_file_location("monkeybot_universe_splash", launcher)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.page.set_content(module.SPLASH_HTML)
        self.page.get_by_text("CO-FOUNDERS BEARD / MONKEY PRESENT").wait_for(state="visible")
        crowns = self.page.locator('svg[aria-label*="crown" i], [class*="crown" i], [id*="crown" i]')
        self.assertEqual(crowns.count(), 0)
        self.page.evaluate("window.setProgress(35, 'INITIALIZING LOCAL ENGINE')")
        self.page.evaluate("window.setProgress(70, 'CONNECTING UNIVERSE BRIDGE')")
        self.page.evaluate("window.setProgress(100, 'UNIVERSE ONLINE')")
        self.assertEqual(self.page.locator("#pct").inner_text(), "100%")
        self.assertEqual(self.page.locator("#fill").evaluate("(el) => el.style.width"), "100%")


if __name__ == "__main__":
    unittest.main()
