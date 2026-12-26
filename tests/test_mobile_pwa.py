"""Mobile / PWA contracts for the MonkeyBot and MultiPlayer web surfaces."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class MobilePwaTest(unittest.TestCase):
    def test_manifest_is_installable_and_points_at_real_files(self):
        manifest = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["theme_color"], manifest["background_color"])
        svg_icons = [i for i in manifest["icons"] if i["type"] == "image/svg+xml"]
        self.assertTrue(svg_icons)
        for icon in svg_icons:
            self.assertTrue((STATIC / Path(icon["src"]).name).is_file(), icon["src"])
        self.assertEqual(manifest["shortcuts"][0]["url"], "/?view=multiplayer")
        # Android Chrome install requires real 192/512 PNG icons; they are
        # generated next to the favicon by app.desktop_icon on launcher runs.
        png_sizes = {i["sizes"] for i in manifest["icons"] if i["type"] == "image/png"}
        self.assertTrue({"192x192", "512x512"} <= png_sizes)
        generator = (ROOT / "app" / "desktop_icon.py").read_text(encoding="utf-8")
        self.assertIn("monkeybot-icon-192.png", generator)
        self.assertIn("monkeybot-icon-512.png", generator)

    def test_pages_carry_android_and_ios_install_meta(self):
        for page in ("index.html", "multiplayer.html"):
            html = (STATIC / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertIn("width=device-width,initial-scale=1,viewport-fit=cover", html)
                self.assertIn('name="mobile-web-app-capable" content="yes"', html)
                self.assertIn('name="apple-mobile-web-app-capable" content="yes"', html)
                self.assertIn('name="apple-mobile-web-app-status-bar-style" content="black-translucent"', html)
                self.assertIn('rel="manifest" href="/manifest.webmanifest"', html)
                self.assertIn('rel="apple-touch-icon" href="/favicon.png"', html)
                self.assertIn('src="/static/pwa.js"', html)
                # Mobile layer must load after the inline styles to win the cascade.
                self.assertGreater(html.find("/static/mobile.css"), html.find("</style>"))
                # CI contract: exactly one inline script per page.
                inline = [
                    body for attrs, body in re.findall(
                        r"<script\b([^>]*)>(.*?)</script>", html, flags=re.IGNORECASE | re.DOTALL
                    ) if not re.search(r"\bsrc\s*=", attrs, flags=re.IGNORECASE)
                ]
                self.assertEqual(len(inline), 1)

    def test_service_worker_never_caches_the_live_api(self):
        sw = (STATIC / "sw.js").read_text(encoding="utf-8")
        self.assertIn("url.pathname.startsWith('/api/')", sw)
        self.assertIn("request.mode === 'navigate'", sw)
        self.assertIn("key.startsWith(CACHE_PREFIX)", sw)
        self.assertNotIn("cache.addAll(['/api", sw)

    def test_pwa_registrar_and_mobile_css(self):
        registrar = (STATIC / "pwa.js").read_text(encoding="utf-8")
        self.assertIn("navigator.serviceWorker.register('/sw.js'", registrar)
        self.assertIn("beforeinstallprompt", registrar)
        css = (STATIC / "mobile.css").read_text(encoding="utf-8")
        for inset in ("top", "right", "bottom", "left"):
            self.assertIn(f"env(safe-area-inset-{inset})", css)
        self.assertIn("min-height:44px", css)
        self.assertIn("font-size:16px", css)
        self.assertIn("100dvh", css)


if __name__ == "__main__":
    unittest.main()
