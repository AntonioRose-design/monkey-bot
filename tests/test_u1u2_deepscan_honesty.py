"""U1 MonkeyBot + U2 MultiPlayer deep-scan honesty pins (2026-12-25).

Universe order 1 MonkeyBot, 2 Monkey MultiPlayer, 3 AccountMaster,
4 Ant META everywhere; no static Connected pill; catalog-true routine
count (49 catalog + Deep Tally = 50 runnable, app/licensing.py); every
button wired; whole-scene images (contain, never cover-crop); one
Create Instance; SCAN ALL PAGES reserves space instead of overlapping.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app/static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
MULTI = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
SCAN = (STATIC / "scan-all.js").read_text(encoding="utf-8")
LOGOS = (STATIC / "logos-whatsnew.js").read_text(encoding="utf-8")


class UniverseOrderTests(unittest.TestCase):
    def test_orbit_nav_order_and_names(self):
        nav = INDEX.split('class="universe-orbitnav"', 1)[1].split("</div>", 1)[0]
        labels = re.findall(r"</i>([^<]+)</a>", nav)
        self.assertEqual(
            labels,
            ["1 · MonkeyBot", "2 · Monkey MultiPlayer",
             "3 · AccountMaster", "4 · Ant META"],
        )

    def test_quick_action_switch_order_both_pages(self):
        for page in (INDEX, MULTI):
            order = re.findall(r'data-quick-action="(switch-[^"]+)"', page)
            self.assertEqual(
                order,
                ["switch-monkeybot", "switch-multiplayer",
                 "switch-accountmaster", "switch-ant-meta"],
            )
            self.assertNotIn("Switch Universe · Monkey Emulator", page)


class HonestStatusTests(unittest.TestCase):
    def test_no_static_connected_pill(self):
        self.assertNotIn("Connected · localhost:8000", INDEX)
        self.assertIn('id="orbitConnection"', INDEX)
        self.assertIn("Local engine · checking", INDEX)

    def test_routine_count_catalog_true(self):
        for page in (INDEX,):
            self.assertNotIn("44+ Routines", page)
            self.assertNotIn("45 ROUTINES", page)
        self.assertIn("50 routines in catalog", INDEX)
        self.assertIn("50 ROUTINES IN CATALOG", INDEX)


class WiredControlsTests(unittest.TestCase):
    def test_refresh_prerequisites_wired_with_feedback(self):
        self.assertIn("byId('refreshMonkeyEmu').addEventListener('click'", INDEX)
        self.assertIn("Refreshing prerequisites", INDEX)

    def test_single_create_instance_button(self):
        self.assertEqual(MULTI.count("＋ Create Instance"), 1)


class WholeSceneImageTests(unittest.TestCase):
    def test_no_cover_crop_in_u1_u2_surfaces(self):
        for name, text in (("index", INDEX), ("multiplayer", MULTI),
                           ("logos", LOGOS)):
            self.assertNotIn("object-fit:cover", text, name)
            self.assertNotIn("object-fit: cover", text, name)


class ScanAllOverlapTests(unittest.TestCase):
    def test_scan_button_reserves_space(self):
        self.assertIn("SCAN ALL PAGES", SCAN)
        self.assertIn("paddingBottom", SCAN)
        self.assertNotIn("z-index:9999", SCAN)
        self.assertIn("z-index:900", SCAN)


if __name__ == "__main__":
    unittest.main()
