"""Universe Companion pet: state-mapping logic + art/structure guards.

The mapping function is pure JS exported via module.exports, so it is
exercised directly with node when available; structural checks always run.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPANION = ROOT / "app" / "static" / "companion.js"


class CompanionStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = COMPANION.read_text(encoding="utf-8")

    def test_all_skins_and_states_present(self):
        for skin in ("cyber-primate", "royal-ant", "ghost-bot",
                     "cloud-terminal", "shellback-tortoise"):
            self.assertIn(skin, self.js)
        for state in ("idle", "working", "success", "concerned",
                      "surprised", "sleeping", "alert"):
            self.assertIn(f'"{state}"', self.js.replace("'", '"'))

    def test_no_pixel_rendering_and_vector_depth(self):
        self.assertNotIn("crispEdges", self.js)
        self.assertIn("linearGradient", self.js)
        self.assertIn("radialGradient", self.js)
        self.assertIn("uc-pupil", self.js)  # eyes with highlights/iris

    def test_accessibility_and_motion_guards(self):
        self.assertIn("prefers-reduced-motion", self.js)
        self.assertIn("aria-live", self.js)
        self.assertIn("document.hidden", self.js)  # pauses when tab hidden

    def test_live_wiring_endpoints(self):
        self.assertIn("/api/fleet/status", self.js)
        self.assertIn("/api/telemetry/runs", self.js)


@unittest.skipUnless(shutil.which("node"), "node not available")
class CompanionMappingTests(unittest.TestCase):
    def map(self, payload):
        script = (
            "const m=require(process.argv[1]);"
            "const input=JSON.parse(process.argv[2]);"
            "console.log(JSON.stringify(m.mapStatusToExpression(input)));"
        )
        out = subprocess.run(
            ["node", "-e", script, str(COMPANION), json.dumps(payload)],
            capture_output=True, text=True, timeout=30, check=True,
        )
        return json.loads(out.stdout)

    NOW = 1_800_000_000_000

    def iso(self, offset_ms):
        import datetime
        dt = datetime.datetime.fromtimestamp(
            (self.NOW + offset_ms) / 1000, datetime.timezone.utc)
        return dt.isoformat()

    def test_alert_wins(self):
        result = self.map({"now": self.NOW, "runs": [], "fleet": {"instances": [
            {"health": "Attention", "health_reason": "incoming threat detected",
             "status": "Running"}]}})
        self.assertEqual(result["state"], "alert")

    def test_working_names_routine(self):
        result = self.map({"now": self.NOW, "fleet": None, "runs": [
            {"outcome": "running", "routine_key": "scan_characters",
             "started_at": self.iso(-5000)}]})
        self.assertEqual(result["state"], "working")
        self.assertIn("Scan Characters", result["line"])

    def test_recent_success_and_popup_surprise(self):
        base = {"outcome": "success", "routine_key": "daily_login_rewards",
                "finished_at": self.iso(-10000), "dismissal_count": 0}
        self.assertEqual(self.map({"now": self.NOW, "fleet": None,
                                   "runs": [base]})["state"], "success")
        base["dismissal_count"] = 2
        result = self.map({"now": self.NOW, "fleet": None, "runs": [base]})
        self.assertEqual(result["state"], "surprised")
        self.assertIn("Popup dismissed", result["line"])

    def test_recent_failure_concerned_old_failure_idle(self):
        run = {"outcome": "transient_failure", "routine_key": "mail",
               "finished_at": self.iso(-30000), "failure_code": "wait_timeout"}
        self.assertEqual(self.map({"now": self.NOW, "fleet": None,
                                   "runs": [run]})["state"], "concerned")
        run["finished_at"] = self.iso(-3600000)
        self.assertEqual(self.map({"now": self.NOW, "fleet": None,
                                   "runs": [run]})["state"], "idle")

    def test_sleeping_when_fleet_off_and_idle_fallback(self):
        fleet = {"instances": [{"emulator_status": "offline",
                                "bot_enabled": False, "status": "Idle"}]}
        self.assertEqual(self.map({"now": self.NOW, "fleet": fleet,
                                   "runs": []})["state"], "sleeping")
        self.assertEqual(self.map({"now": self.NOW, "fleet": None,
                                   "runs": []})["state"], "idle")



@unittest.skipUnless(shutil.which("node"), "node not available")
class CompanionPlacementTests(unittest.TestCase):
    """Pet polish v2: placement, drag threshold, idle scheduler, poke tiers."""

    def call(self, expr):
        script = (
            "const m=require(process.argv[1]);"
            "console.log(JSON.stringify(eval(process.argv[2])));"
        )
        out = subprocess.run(
            ["node", "-e", script, str(COMPANION), expr],
            capture_output=True, text=True, timeout=30, check=True,
        )
        return json.loads(out.stdout)

    def test_default_position_is_bottom_right_with_margin(self):
        pos = self.call("m.defaultPosition(1600, 900, m.SIZES.medium)")
        self.assertEqual(pos["x"], 1600 - 128 - 18)
        self.assertEqual(pos["y"], 900 - 160 - 18)

    def test_sizes_larger_than_v1(self):
        self.assertGreater(self.call("m.SIZES.medium"), 92)
        self.assertGreater(self.call("m.SIZES.small"), 64)
        self.assertGreater(self.call("m.SIZES.large"), 124)

    def test_clamp_keeps_pet_inside_viewport(self):
        pos = self.call("m.clampPosition(-500, 99999, 1600, 900, 128)")
        self.assertEqual(pos["x"], 18)
        self.assertEqual(pos["y"], 900 - 160 - 18)
        tiny = self.call("m.clampPosition(50, 50, 120, 140, 128)")
        self.assertGreaterEqual(tiny["x"], 0)
        self.assertGreaterEqual(tiny["y"], 0)

    def test_snap_to_edges(self):
        pos = self.call("m.snapPosition(30, 700, 1600, 900, 128)")
        self.assertEqual(pos["x"], 18)          # near left edge
        self.assertEqual(pos["y"], 900 - 160 - 18)  # near bottom edge
        mid = self.call("m.snapPosition(700, 400, 1600, 900, 128)")
        self.assertEqual((mid["x"], mid["y"]), (700, 400))  # no snap mid-screen

    def test_migration_legacy_default_adopts_home_corner(self):
        saved = self.call("m.migrateSettings({x:22, y:25, scale:'medium'})")
        self.assertFalse(saved["moved"])
        self.assertIsNone(saved["x"])
        resolved = self.call(
            "m.resolvePosition(m.migrateSettings({x:22,y:25}), 1600, 900, 128)")
        self.assertEqual(resolved["x"], 1600 - 128 - 18)
        self.assertFalse(resolved["moved"])

    def test_migration_legacy_dragged_position_preserved(self):
        saved = self.call("m.migrateSettings({x:400, y:300})")
        self.assertTrue(saved["moved"])
        resolved = self.call(
            "m.resolvePosition(m.migrateSettings({x:400,y:300}), 1600, 900, 128)")
        self.assertEqual((resolved["x"], resolved["y"]), (400, 300))

    def test_unmoved_anchors_on_resize_moved_clamps(self):
        unmoved = self.call(
            "m.resolvePosition({moved:false,x:null,y:null}, 1024, 768, 128)")
        self.assertEqual(unmoved["x"], 1024 - 128 - 18)
        moved = self.call(
            "m.resolvePosition({moved:true,x:1500,y:800}, 1024, 768, 128)")
        self.assertLessEqual(moved["x"], 1024 - 128 - 18)
        self.assertLessEqual(moved["y"], 768 - 160 - 18)

    def test_drag_threshold_distinguishes_click(self):
        self.assertFalse(self.call("m.isDrag(3, 4)"))    # 5px: still a click
        self.assertFalse(self.call("m.isDrag(6, 0)"))    # at threshold: click
        self.assertTrue(self.call("m.isDrag(7, 0)"))     # past: drag
        self.assertTrue(self.call("m.isDrag(0, -40)"))

    def test_idle_scheduler_sparse_and_weighted(self):
        self.assertEqual(self.call("m.idleDelay(0)"), 9000)
        self.assertEqual(self.call("m.idleDelay(1)"), 23000)
        self.assertEqual(self.call("m.pickIdleAction(0.1)"), "look")
        self.assertEqual(self.call("m.pickIdleAction(0.5)"), "stretch")
        self.assertEqual(self.call("m.pickIdleAction(0.65)"), "yawn")
        self.assertEqual(self.call("m.pickIdleAction(0.8)"), "wave")
        self.assertEqual(self.call("m.pickIdleAction(0.95)"), "chatter")

    def test_poke_tiers_escalate(self):
        tiers = self.call("[1,2,3,4,9].map(n => m.pokeTier(n))")
        self.assertEqual(tiers, ["hello", "happy", "excited", "dizzy", "dizzy"])

    def test_mouth_paths_uniform_for_morphing(self):
        shapes = self.call(
            "['idle','working','success','concerned','surprised','sleeping',"
            "'alert','yawn'].map(s => m.mouthPath('royal-ant', s))")
        for d in shapes:
            self.assertRegex(d, r"^M-?[\d.]+ -?[\d.]+Q-?[\d.]+ -?[\d.]+ -?[\d.]+ -?[\d.]+"
                                r"Q-?[\d.]+ -?[\d.]+ -?[\d.]+ -?[\d.]+Z$")


class CompanionPolishStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = COMPANION.read_text(encoding="utf-8")

    def test_grounding_float_and_shadow(self):
        self.assertIn("uc-float", self.js)
        self.assertIn("uc-ground", self.js)
        self.assertIn("drop-shadow", self.js)

    def test_click_poke_hearts_and_reset(self):
        self.assertIn("uc-heart", self.js)
        self.assertIn("resetPosition", self.js)
        self.assertIn('data-action="reset"', self.js)
        self.assertIn("suppressClickUntil", self.js)

    def test_idle_actions_and_morph_present(self):
        for cls_name in ("uc-act-stretch", "uc-act-wave", "uc-act-yawn"):
            self.assertIn(cls_name, self.js)
        self.assertIn("morphMouth", self.js)
        self.assertIn("idleLoop", self.js)

    def test_no_top_left_default_remains(self):
        self.assertNotIn("x: 22, y: 25, tucked", self.js)
        self.assertIn("calc(100vw - 146px)", self.js)  # pre-JS home corner


if __name__ == "__main__":
    unittest.main()
