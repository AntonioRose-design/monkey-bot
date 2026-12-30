"""U1 MonkeyBot + U2 MultiPlayer deep-scan honesty pins (2026-12-25).

Universe order 1 MonkeyBot, 2 Monkey MultiPlayer, 3 AccountMaster,
4 Ant META everywhere; no static Connected pill; catalog-true routine
count derived from the loaded profile (+ Deep Tally); every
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
        self.assertIn("MonkeyBot on this PC · checking", INDEX)

    def test_routine_count_catalog_true(self):
        for page in (INDEX,):
            self.assertNotIn("44+ Routines", page)
            self.assertNotIn("45 ROUTINES", page)
        # Count is derived from the loaded Matrix profile (+ Deep Tally),
        # so it stays catalog-true across the Daily Quest consolidation
        # (49 Matrix + Deep Tally = clean 50 runnable) instead of a
        # hardcoded 50/51 that goes stale.
        self.assertIn("const matrixCount=(profile.routines||[]).length", INDEX)
        self.assertIn("matrixCount+' MATRIX PROFILES", INDEX)
        self.assertNotIn("50 MATRIX PROFILES · 51 RUNNABLE", INDEX)
        self.assertNotIn("44 routine profiles", INDEX)
        self.assertNotIn("43 routine profiles", INDEX)


class WiredControlsTests(unittest.TestCase):
    def test_refresh_prerequisites_wired_with_feedback(self):
        self.assertIn("byId('refreshMonkeyEmu').addEventListener('click'", INDEX)
        self.assertIn("Checking setup", INDEX)

    def test_single_create_instance_button(self):
        self.assertEqual(MULTI.count("＋ Create Instance"), 1)


class WholeSceneImageTests(unittest.TestCase):
    def test_no_cover_crop_in_u1_u2_surfaces(self):
        for name, text in (("index", INDEX), ("multiplayer", MULTI),
                           ("logos", LOGOS)):
            self.assertNotIn("object-fit:cover", text, name)
            self.assertNotIn("object-fit: cover", text, name)


class ScanAllOverlapTests(unittest.TestCase):
    def test_scan_button_in_topbar_never_floats(self):
        # Clean replacement (2026-12-26 Gemini audit): the button mounts
        # in-flow in the sticky topbar; the old fixed bottom-right float
        # and its body paddingBottom reserve are deleted, not layered.
        self.assertIn("SCAN ALL PAGES", SCAN)
        self.assertIn("document.querySelector('.top-actions')", SCAN)
        self.assertNotIn("paddingBottom", SCAN)
        self.assertNotIn("position:fixed", SCAN.split("function mount()")[1])
        self.assertNotIn("z-index:9999", SCAN)
        self.assertNotIn("z-index:900", SCAN)


if __name__ == "__main__":
    unittest.main()


class ParityContradictionTests(unittest.TestCase):
    """2026-12-25 parity: one source per number, no duplicate entries."""

    def test_multiplayer_visible_universe_nav_order(self):
        nav = MULTI.split('class="universe-orbitnav"', 1)[1].split("</div>", 1)[0]
        labels = re.findall(r"</i>([^<]+)</a>", nav)
        self.assertEqual(labels, ["1 · MonkeyBot", "2 · Monkey MultiPlayer",
                                  "3 · AccountMaster", "4 · Ant META"])
        self.assertIn('aria-current="page"><i class="orbit-dot"></i>2 ·', MULTI)

    def test_single_auto_setup_entry_each_page(self):
        self.assertEqual(INDEX.count('id="ghostRuntimeButton"'), 1)
        self.assertNotIn('data-quick-action="auto-setup-emulator"', INDEX)
        self.assertEqual(MULTI.count('id="autoSetup"'), 1)
        self.assertNotIn('id="ghostSetup"', MULTI)
        self.assertNotIn('data-quick-action="auto-setup-emulator"', MULTI)

    def test_eco_fps_one_default_15(self):
        self.assertIn("Eco Mode (15 FPS)", MULTI)
        self.assertNotIn('id="ecoFps"', MULTI)
        self.assertNotIn('id="setEcoFps"', MULTI)
        self.assertEqual(MULTI.count('id="ecoAll"'), 1)
        runtime = (ROOT / "app/vendor/monkey_emulator/engine/ant_legion_runtime.py").read_text(encoding="utf-8")
        launcher = (ROOT / "app/multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertNotIn('setdefault("eco_fps", 30)', runtime)
        self.assertNotIn('eco_fps", 30', launcher)
        self.assertNotIn("or 25", launcher)

    def test_bot_on_label_and_tag_agree(self):
        self.assertNotIn("<small>Bot active</small>", INDEX)
        self.assertIn("<small>Bots on</small>", INDEX)
        self.assertIn("item.bot_enabled?'BOT ON'", INDEX)
        # Queued-but-not-admitted slots are BOT QUEUED (not counted in
        # Bots on, which counts bot_enabled only) — never BOT ON + OFF.
        self.assertIn("'BOT QUEUED'", INDEX.split("const botTag=")[1].split(";")[0])

    def test_fleet_one_canonical_count(self):
        # One truth in fleet_canonical: Fleet Command serves the same
        # disk-backed canonical fleet as /api/instances and /api/state;
        # index.html has no second client-side fleet definition.
        fleet = (ROOT / "app/fleet_command.py").read_text(encoding="utf-8")
        self.assertIn("canonical_fleet(fleet, linked_ids=linked_ids, disk_truth=True)", fleet)
        self.assertIn('"total": len(fleet)', fleet)
        self.assertIn('"named_ldplayer9":', fleet)
        self.assertIn('"bot_on":', fleet)
        self.assertNotIn("remapInstanceId", INDEX)
        self.assertIn("item.named_ldplayer9", INDEX)
        simple = (STATIC / "simple-mode.js").read_text(encoding="utf-8")
        self.assertIn("fleet.has(e[0])", simple)

    def test_maximized_width_no_void_caps(self):
        # Clean replacement (2026-12-26): no 110px bottom reserve for a
        # floating scan button; main is viewport-height, columns scroll.
        self.assertIn("main{padding:13px;width:100%;max-width:none", INDEX)
        self.assertIn("height:calc(100dvh - 118px)", INDEX)
        self.assertNotIn("padding:13px 13px 110px", INDEX)
        self.assertIn("main{width:100%;max-width:none", MULTI)
        self.assertNotIn("max-width:2100px", INDEX)
        self.assertNotIn("max-width:1700px", MULTI)

class HumanCopyViewportTests(unittest.TestCase):
    def test_no_localhost_jargon_or_dev_wall(self):
        self.assertNotIn("LOCALHOST ONLY", MULTI)
        self.assertNotIn("SESSION TOKEN", MULTI)
        self.assertNotIn("Ghost Runtime / Fleet Services", MULTI)
        self.assertNotIn("Copy AI Repair Bundle", MULTI)
        self.assertIn("More nest tools", MULTI)
        self.assertIn('<details class="more-nest-tools">', MULTI)
        self.assertIn("RUNS ON THIS PC", MULTI)
        self.assertNotIn("Local engine · checking", INDEX)
        self.assertIn("min-height:calc(100dvh", INDEX)
        self.assertIn("min-height:calc(100dvh", MULTI)

class DesktopDupCartoonVersionTests(unittest.TestCase):
    def test_one_start_and_no_cartoon_or_unknown_version(self):
        simple = (STATIC / "simple-mode.js").read_text(encoding="utf-8")
        self.assertNotIn("'Start now'", simple)
        self.assertIn("body.simple-mode .rotation-controls", INDEX)
        self.assertNotIn("🐒", INDEX)
        launcher = (ROOT / "app/desktop_launcher.py").read_text(encoding="utf-8")
        self.assertNotIn("🐒", launcher)
        self.assertNotIn("v={quote(commit_hash or 'unknown'", launcher)
        self.assertIn("_resolved_commit", launcher)
        self.assertEqual(MULTI.count("＋ Create Instance"), 1)
        self.assertIn("110px", MULTI)
        self.assertNotIn('ant-legion-multiverse.pages.dev/" target="_blank"', INDEX)
        self.assertNotIn('ant-legion-multiverse.pages.dev/" target="_blank"', MULTI)
