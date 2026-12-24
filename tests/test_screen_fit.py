"""Screen-fit contracts: phone/tablet/landscape/desktop viewport matrix.

Static checks pin the shared CSS layer; the Playwright matrix (Ubuntu CI,
where Chromium is installed) loads both real pages at every width Antonio
uses, screenshots each one, and fails on horizontal overflow, clipped
chrome, sub-44px touch targets, or inputs small enough to trigger iOS
focus zoom. Screenshots land in $SCREEN_FIT_SHOTS or /tmp.
"""
from __future__ import annotations

import json
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - CI installs Playwright
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"

# (label, width, height): phones, tablet, landscape phone, windowed
# desktop, and full desktop Windows/Linux widths.
VIEWPORTS = [
    ("phone-320", 320, 568),
    ("phone-360", 360, 800),
    ("phone-390", 390, 844),
    ("phone-430", 430, 932),
    ("tablet-834", 834, 1112),
    ("landscape-844x390", 844, 390),
    ("windowed-900x600", 900, 600),
    ("windowed-1024x640", 1024, 640),
    ("desktop-1280", 1280, 800),
    ("desktop-1440", 1440, 900),
    ("desktop-1920", 1920, 1080),
]
PAGES = [("monkeybot", "/static/index.html"), ("multiplayer", "/static/multiplayer.html")]


class ScreenFitCssTest(unittest.TestCase):
    def test_shared_layer_covers_tablet_landscape_and_desktop(self):
        css = (STATIC / "mobile.css").read_text(encoding="utf-8")
        # Tablet/landscape/windowed band the old 767px layer missed.
        self.assertIn("@media (max-width: 1180px)", css)
        self.assertIn("(pointer: coarse)", css)
        self.assertIn("@media (max-height: 500px)", css)
        self.assertIn("overflow-x:clip", css)
        self.assertIn("100dvh", css)
        for inset in ("top", "right", "bottom", "left"):
            self.assertIn(f"env(safe-area-inset-{inset})", css)
        self.assertIn("min-height:44px", css)
        self.assertIn("font-size:16px", css)
        # Wide tables scroll inside their wrapper; they must not widen
        # the page via display:block + min-width.
        self.assertIn("html body table { display:table;", css)
        # Login card must not clip in short landscape windows.
        self.assertIn("body.login-mode .login-card", css)

    def test_both_pages_load_the_shared_layer(self):
        for page in ("index.html", "multiplayer.html"):
            html = (STATIC / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertIn("/static/mobile.css", html)
                self.assertIn("viewport-fit=cover", html)


@unittest.skipIf(os.name == "nt", "Chromium UI tests run on the Ubuntu CI job.")
@unittest.skipIf(sync_playwright is None, "Install Playwright to run screen-fit tests.")
class ScreenFitViewportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Serve app/ so /static/mobile.css resolves like production.
        handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / "app"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.shots = Path(os.environ.get("SCREEN_FIT_SHOTS", "/tmp/monkeybot-screen-fit-shots"))
        cls.shots.mkdir(parents=True, exist_ok=True)
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _mock_api(self, route):
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/auth/options"):
            payload = {"guest_mode_enabled": True, "beta_key_enabled": False,
                       "discord_enabled": False}
        elif path.endswith("/api/auth/guest"):
            payload = {"session_token": "screen-fit-session", "expires_in": 3600}
        elif path.endswith("/api/auth/verify"):
            payload = {"valid": True, "session_type": "guest"}
        elif path.endswith("/api/instances"):
            payload = [{"id": "ld14-farm-beard", "name": "[LD14] 3 Farm Beard",
                        "provider": "LDPlayer", "status": "online",
                        "bot_enabled": False, "adb_port": 5555,
                        "endpoint": "127.0.0.1:5555", "group": "Farms"}]
        else:
            payload = {"ok": True, "success": True, "status": "ok",
                       "instances": [], "message": "screen-fit mock"}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload))

    def test_viewport_matrix_no_overflow_clip_or_small_targets(self):
        for label, width, height in VIEWPORTS:
            touch = width <= 1180
            context = self.browser.new_context(
                viewport={"width": width, "height": height},
                has_touch=touch,
                is_mobile=width <= 430 or height <= 430,
            )
            page = context.new_page()
            page.add_init_script(
                "localStorage.setItem('monkeyBotSessionToken','screen-fit-session');"
                "localStorage.setItem('monkeyBotSessionExpiresAt',"
                "String(Date.now()+3600000));"
            )
            page.route("**/api/**", self._mock_api)
            for name, url in PAGES:
                with self.subTest(viewport=label, page=name):
                    page.goto(f"http://127.0.0.1:{self.port}{url}",
                              wait_until="domcontentloaded")
                    page.wait_for_timeout(700)
                    shot = self.shots / f"{name}-{label}.png"
                    page.screenshot(path=str(shot))
                    self.assertGreater(shot.stat().st_size, 0, str(shot))
                    print(f"SCREEN-FIT SHOT {shot}")
                    report = page.evaluate("""() => {
                      const iw = window.innerWidth;
                      const offenders = [];
                      const inScroller = (el) => {
                        for (let n = el.parentElement; n; n = n.parentElement) {
                          const o = getComputedStyle(n).overflowX;
                          if (o === 'auto' || o === 'scroll') return true;
                        }
                        return false;
                      };
                      for (const el of document.querySelectorAll('body *')) {
                        const r = el.getBoundingClientRect();
                        const cs = getComputedStyle(el);
                        if (!r.width || !r.height || cs.display === 'none' ||
                            cs.visibility === 'hidden') continue;
                        if ((r.right > iw + 2 || r.left < -2) && !inScroller(el)) {
                          offenders.push(el.tagName.toLowerCase() +
                            (el.id ? '#' + el.id : '') +
                            (el.className && el.className.baseVal === undefined
                              ? '.' + String(el.className).split(' ').join('.') : '') +
                            ' left=' + Math.round(r.left) +
                            ' right=' + Math.round(r.right));
                          if (offenders.length >= 10) break;
                        }
                      }
                      const small = [];
                      if (window.matchMedia('(pointer: coarse)').matches) {
                        for (const el of document.querySelectorAll('button')) {
                          const r = el.getBoundingClientRect();
                          if (r.width && r.height && r.height < 43.5)
                            small.push((el.id || el.textContent.trim().slice(0, 24)) +
                                       '=' + Math.round(r.height));
                          if (small.length >= 10) break;
                        }
                      }
                      const zoomy = [];
                      if (window.matchMedia('(pointer: coarse)').matches) {
                        for (const el of document.querySelectorAll(
                            'input:not([type=checkbox]):not([type=radio]),select,textarea')) {
                          const r = el.getBoundingClientRect();
                          if (r.width && r.height &&
                              parseFloat(getComputedStyle(el).fontSize) < 16)
                            zoomy.push(el.id || el.type);
                          if (zoomy.length >= 10) break;
                        }
                      }
                      return {
                        innerWidth: iw,
                        docScrollWidth: document.documentElement.scrollWidth,
                        bodyScrollWidth: document.body.scrollWidth,
                        offenders, small, zoomy,
                      };
                    }""")
                    self.assertLessEqual(
                        report["docScrollWidth"], report["innerWidth"] + 1,
                        f"{name} {label}: {report}")
                    self.assertLessEqual(
                        report["bodyScrollWidth"], report["innerWidth"] + 1,
                        f"{name} {label}: {report}")
                    self.assertEqual(report["offenders"], [],
                                     f"{name} {label} clipped/overflow: {report}")
                    if touch:
                        self.assertEqual(report["small"], [],
                                         f"{name} {label} touch targets: {report}")
                        self.assertEqual(report["zoomy"], [],
                                         f"{name} {label} focus-zoom inputs: {report}")
            context.close()


if __name__ == "__main__":
    unittest.main()
