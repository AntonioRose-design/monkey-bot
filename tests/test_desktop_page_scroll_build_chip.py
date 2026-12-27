"""Desktop page-scroll + build-chip parity (Beard, 2026-12-26).

Defects: index main was fixed-height/overflow-hidden, trapping the
Fleet/Matrix/Vision deck below the hero in clipped columns; the
MultiPlayer build chip came from the engine boot build (stale
d43604b6) while Home read the checkout build.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class DesktopPageScrollBuildChipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.mp = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
        cls.hero = (STATIC / "t-hero.css").read_text(encoding="utf-8")
        cls.pwa = (STATIC / "pwa.js").read_text(encoding="utf-8")

    def test_main_scrolls_with_page_not_fixed_trap(self):
        main = re.search(r"\nmain\{[^}]*\}", self.index).group(0)
        self.assertIn("height:auto", main)
        self.assertIn("overflow:visible", main)
        self.assertNotIn(";height:calc(100dvh - 118px)", main)
        self.assertNotIn("overflow:hidden", main)

    def test_deck_columns_natural_height_reachable(self):
        deck = re.search(r"\.deck\{[^}]*\}", self.index).group(0)
        self.assertIn("flex:none", deck)
        self.assertIn("align-items:start", deck)
        column = re.search(r"\.column\{[^}]*\}", self.index).group(0)
        self.assertIn("overflow:visible", column)
        self.assertNotIn("overflow-y:auto", column)
        # <=1330px two-row deck must not squeeze rows to minmax(0,1fr)
        self.assertNotIn("grid-template-rows:minmax(0,1fr)", self.index)
        for anchor in ('class="column left"', 'class="column center"',
                       'class="column right"'):
            self.assertEqual(self.index.count(anchor), 1, anchor)

    def test_hero_width_not_100vw_under_scrollbar(self):
        self.assertIn("width:min(100%,1920px,92dvh)", self.hero)
        self.assertNotIn("100vw", self.hero)
        self.assertIn("center/contain", self.hero)  # whole scene kept

    def test_multiplayer_chip_same_build_source_as_home(self):
        self.assertEqual(self.mp.count('id="buildHash"'), 1)
        self.assertEqual(self.index.count('id="buildHash"'), 1)
        for page in (self.index, self.mp):
            self.assertIn("fetch('/api/desktop/build'", page)
            self.assertIn(".slice(0,8)", page)
        # No hard-coded stale boot build anywhere on either surface.
        self.assertNotIn("d43604", self.mp)
        self.assertNotIn("d43604", self.index)
        # pwa.js floating chip stays suppressed where #buildHash exists,
        # so MultiPlayer gets exactly one build label, not two.
        self.assertIn("getElementById('buildHash')", self.pwa)


if __name__ == "__main__":
    unittest.main()
