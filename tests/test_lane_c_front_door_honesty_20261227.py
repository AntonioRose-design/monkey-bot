"""Lane C front-door honesty (Beard, 2026-12-27).

Audit defects at main d7b9d2d2, disjoint from #315/#311 files:
1. Simple Mode CSS hid #buildHash, so the build chip vanished in the
   default front door (same-build parity must be visible everywhere).
2. "Extract From Local Emulator" + the Sync Ant Legion APK quick action
   still shipped in index.html while What's New claims the Extract Local
   button is gone and Ant Legion installs only from the official store.

Execution-path check: parse the actual <style> rules the page loads and
resolve which selectors hide #buildHash under body.simple-mode, and scan
the shipped markup/handlers for the extract controls.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
T_HERO = (ROOT / "app/static/t-hero.css").read_text(encoding="utf-8")


def simple_mode_hidden_selectors(html):
    hidden = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", html):
        if "display:none" not in body.replace(" ", ""):
            continue
        for selector in selectors.split(","):
            selector = selector.strip()
            if "body.simple-mode" in selector:
                hidden.append(selector)
    return hidden


class FrontDoorHonestyTests(unittest.TestCase):
    def test_build_chip_visible_in_simple_mode(self):
        self.assertIn('id="buildHash"', INDEX)
        hidden = simple_mode_hidden_selectors(INDEX)
        self.assertTrue(hidden, "simple-mode hide rules should exist")
        offenders = [s for s in hidden if "#buildHash" in s]
        self.assertEqual(offenders, [], "Simple Mode must not hide the build chip")

    def test_extract_local_controls_removed_from_index(self):
        for token in (
            'id="extractLocalAntLegion"',
            "Extract From Local Emulator",
            'data-quick-action="sync-ant-legion-apk"',
            "extract-local-apk",
            "extractLocalAntLegion",
        ):
            self.assertNotIn(token, INDEX, f"stale extract control shipped: {token}")

    def test_mobile_topbar_wraps_no_overlap(self):
        # Recut onto b5a155aa: the <=1500px rule forces .top-actions
        # nowrap; at phone widths that overflowed/overlapped the top bar
        # once the build chip became visible in Simple Mode. The <=600px
        # rule must clean-replace it with a wrapping top bar + actions.
        match = re.search(r"@media\(max-width:600px\)\{main\{padding:7px[^\n]*", INDEX)
        self.assertIsNotNone(match, "mobile 600px rule missing")
        rule = match.group(0)
        self.assertIn(".topbar{padding:8px 10px;flex-wrap:wrap", rule)
        self.assertIn(".top-actions{flex:1 1 100%;flex-wrap:wrap", rule)
        self.assertNotIn("flex-wrap:nowrap", rule)

    def test_official_install_paths_remain(self):
        # Clean replacement, not amputation: setup drawer + launch stay.
        for token in ('id="monkeyEmulatorDrawer"', 'id="launchMonkeyEmu"',
                      'id="checkAntLegionUpdate"', 'id="simpleModePanel"'):
            self.assertIn(token, INDEX)

    def test_chip_badge_activate_never_hidden_by_css(self):
        # Lane B 2026-12-30: t-hero.css mobile blocks + the <=1500px
        # inline rule hid #buildHash/#membershipBadge/
        # #activateMembershipButton, so same-build parity and license
        # activation vanished on phones (and the badge at desktop
        # widths too). No shipped rule may display:none them.
        for css in (INDEX, T_HERO):
            for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
                if "display:none" not in body.replace(" ", ""):
                    continue
                for token in ("#buildHash", "#membershipBadge",
                              "#activateMembershipButton"):
                    self.assertNotIn(
                        token, selectors,
                        f"{token} hidden by rule: {selectors.strip()[:120]}")


if __name__ == "__main__":
    unittest.main()
