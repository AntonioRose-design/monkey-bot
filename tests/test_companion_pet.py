"""Companion pet removal regression (Antonio, 2026-12-21 / 2026-12-24).

Standing rule: the pet stays off by default including existing installs;
if it cannot honestly be fixed, remove it completely. The AccountMaster
overlay still rendered in Antonio's 2026-12-24 screenshot, so the pet is
removed entirely from MonkeyBot too: no companion.js, no toggle in the
top bar or Quick Actions, no script tag on either page. A saved
localStorage opt-in from an old install must have nothing left to enable.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class CompanionPetRemovedTests(unittest.TestCase):
    def test_companion_script_is_gone(self):
        self.assertFalse((STATIC / "companion.js").exists())

    def test_no_pet_controls_or_script_on_either_page(self):
        for page in ("index.html", "multiplayer.html"):
            html = (STATIC / page).read_text(encoding="utf-8")
            for needle in ("data-companion-toggle", "Companion Pet",
                           "companion.js", "universe-companion",
                           "Tuck / Hide", "uc-customize"):
                self.assertNotIn(needle, html, f"{needle} in {page}")


if __name__ == "__main__":
    unittest.main()
