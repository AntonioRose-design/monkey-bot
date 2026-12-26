"""Front-door contract from Antonio's 2026-12-24 screenshots.

Hero whole-scene/no voids, telemetry collapsed with human labels,
What's New in user language, approved icons embedded, QEMU honest.
"""
import base64
import io
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class FrontDoorHumanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.css = (STATIC / "t-hero.css").read_text(encoding="utf-8")
        cls.panel = (STATIC / "telemetry-panel.js").read_text(encoding="utf-8")
        cls.whats = json.loads((STATIC / "whats-new.json").read_text(encoding="utf-8"))
        cls.logos_js = (STATIC / "logos-whatsnew.js").read_text(encoding="utf-8")

    def test_hero_whole_scene_no_voids(self):
        # Hero box is exactly the art's 16:9 ratio, capped by viewport
        # height, so contain shows the entire scene edge to edge: no
        # zoom crop, no voids, no blurred wings (Antonio 2026-12-24).
        self.assertIn("center/contain", self.css)
        self.assertIn("aspect-ratio:16/9", self.css)
        self.assertIn("width:min(100vw,1920px,156dvh)", self.css)
        self.assertIn("max-width:min(97vw,2400px)", self.css)
        self.assertNotIn("/cover", self.css)  # cover was the zoom crop
        self.assertNotIn("center 38%/cover", self.css)  # old zoom crop

    def test_telemetry_collapsed_human_summary(self):
        self.assertNotIn('<details id="telemetryPanel" class="panel" open', self.html)
        self.assertIn("Show results", self.html)
        self.assertIn("runs')+' this week", self.panel)
        self.assertNotIn("% success (7d", self.panel)

    def test_whats_new_user_language(self):
        self.assertIn("What changed for you, in plain language", self.html)
        self.assertIn("whats-new-dev-details", self.html)
        self.assertLess(self.html.index("whats-new-dev-details"),
                        self.html.index('id="whatsNewCommits"'))
        for entries in self.whats.values():
            for entry in entries[:6]:
                self.assertNotIn("Merged", entry["title"])
                self.assertFalse(entry["body"].startswith("Merged "))
        self.assertIn("not proven on a real setup yet", self.logos_js)
        self.assertNotIn("Merged \\u00b7 not live-proven", self.logos_js)

    def test_approved_icons_embedded_not_drawn_fallback(self):
        gen = (ROOT / "scripts" / "generate_universe_icons.py").read_text(encoding="utf-8")
        self.assertIn("EMBEDDED_APPROVED", gen)
        self.assertIn("embedded_approved_icon(name)", gen)
        for name in ("monkeybot_desktop",
                     "monkey_multiplayer", "monkey_emulator"):
            m = re.search(rf'"{name}":\s*"([A-Za-z0-9+/=]+)"', gen)
            self.assertIsNotNone(m, name)
            raw = base64.b64decode(m.group(1))
            self.assertGreater(len(raw), 4000, name)
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as im:
                self.assertEqual(im.size, (256, 256), name)

    def test_qemu_honest_install_path(self):
        mgr = (ROOT / "app" / "monkey_emulator_manager.py").read_text(encoding="utf-8")
        self.assertIn('"--silent", "--disable-interactivity"', mgr)
        self.assertIn("SoftwareFreedomConservancy.QEMU*", mgr)  # winget dir
        self.assertIn("not ready until QEMU says detected", mgr)
        self.assertIn("Install QEMU (free)", self.html)
        self.assertIn("Nothing here is ready until", self.html)


if __name__ == "__main__":
    unittest.main()
