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
        self.assertEqual(pos["x"], 1600 - 128 - 36)
        self.assertEqual(pos["y"], 900 - 160 - 36)

    def test_sizes_larger_than_v1(self):
        self.assertGreater(self.call("m.SIZES.medium"), 92)
        self.assertGreater(self.call("m.SIZES.small"), 64)
        self.assertGreater(self.call("m.SIZES.large"), 124)

    def test_clamp_keeps_pet_inside_viewport(self):
        pos = self.call("m.clampPosition(-500, 99999, 1600, 900, 128)")
        self.assertEqual(pos["x"], 36)
        self.assertEqual(pos["y"], 900 - 160 - 36)
        tiny = self.call("m.clampPosition(50, 50, 120, 140, 128)")
        self.assertGreaterEqual(tiny["x"], 0)
        self.assertGreaterEqual(tiny["y"], 0)

    def test_snap_to_edges(self):
        pos = self.call("m.snapPosition(30, 700, 1600, 900, 128)")
        self.assertEqual(pos["x"], 36)          # near left edge
        self.assertEqual(pos["y"], 900 - 160 - 36)  # near bottom edge
        mid = self.call("m.snapPosition(700, 400, 1600, 900, 128)")
        self.assertEqual((mid["x"], mid["y"]), (700, 400))  # no snap mid-screen

    def test_migration_legacy_default_adopts_home_corner(self):
        saved = self.call("m.migrateSettings({x:22, y:25, scale:'medium'})")
        self.assertFalse(saved["moved"])
        self.assertIsNone(saved["x"])
        resolved = self.call(
            "m.resolvePosition(m.migrateSettings({x:22,y:25}), 1600, 900, 128)")
        self.assertEqual(resolved["x"], 1600 - 128 - 36)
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
        self.assertEqual(unmoved["x"], 1024 - 128 - 36)
        moved = self.call(
            "m.resolvePosition({moved:true,x:1500,y:800}, 1024, 768, 128)")
        self.assertLessEqual(moved["x"], 1024 - 128 - 36)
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
        # 100vw/innerWidth include the classic scrollbar and pushed the
        # pet under it; placement now uses the visible viewport.
        self.assertNotIn("calc(100vw", self.js)
        self.assertIn("clientWidth", self.js)
        self.assertIn("right:36px", self.js)  # pre-JS home corner


class CompanionDefaultOffTests(unittest.TestCase):
    """Pet is OFF by default (it overlapped the Visual Routine Recorder
    and confidence panel and clipped at the right edge). Only explicit
    opt-in via the top-bar / Quick actions toggle turns it on; when off
    the root element is not in the DOM at all."""

    @classmethod
    def setUpClass(cls):
        cls.js = COMPANION.read_text(encoding="utf-8")
        cls.index = (ROOT / "app" / "static" / "index.html").read_text(
            encoding="utf-8")
        cls.multiplayer = (ROOT / "app" / "static" /
                           "multiplayer.html").read_text(encoding="utf-8")

    def test_toggle_present_outside_the_pet_on_both_pages(self):
        # Re-enable must not depend on the (hidden) pet itself.
        self.assertIn("data-companion-toggle", self.index)
        self.assertIn("data-companion-toggle", self.multiplayer)
        self.assertIn('data-setting="enabled"', self.js)  # Customize too

    def test_not_above_modals_or_toast(self):
        self.assertNotIn("2147482000", self.js)
        self.assertIn("z-index:60", self.js)

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_migration_requires_explicit_opt_in(self):
        script = (
            "const m=require(process.argv[1]);"
            "console.log(JSON.stringify(["
            "m.migrateSettings({}).enabled,"
            "m.migrateSettings({tucked:false,x:400,y:300}).enabled,"
            "m.migrateSettings({enabled:'yes'}).enabled,"
            "m.migrateSettings({enabled:true}).enabled]));"
        )
        out = subprocess.run(
            ["node", "-e", script, str(COMPANION)],
            capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(json.loads(out.stdout), [False, False, False, True])

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def run_dom_harness(self, saved):
        """Load companion.js against a stub DOM the way the page does and
        drive the real toggle click handler."""
        harness = r"""
class El {
  constructor(tag) {
    this.tagName = (tag || 'div').toUpperCase();
    this.children = []; this.dataset = {}; this.attrs = {};
    this._cls = new Set(); this._q = {}; this._handlers = {};
    this.parentNode = null; this.textContent = ''; this.innerHTML = '';
    this.style = { setProperty: (k, v) => { this.style[k] = v; } };
    const cls = this._cls;
    this.classList = {
      add: (...c) => c.forEach((x) => cls.add(x)),
      remove: (...c) => c.forEach((x) => cls.delete(x)),
      toggle: (c, f) => { if (f) cls.add(c); else cls.delete(c); },
      contains: (c) => cls.has(c),
    };
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(t, f) { (this._handlers[t] = this._handlers[t] || []).push(f); }
  querySelector(sel) {
    if (sel === 'b') return null;
    return this._q[sel] || (this._q[sel] = new El('div'));
  }
  querySelectorAll() { return []; }
  append(c) { c.parentNode = this; this.children.push(c); }
  remove() {
    if (this.parentNode) {
      this.parentNode.children =
        this.parentNode.children.filter((x) => x !== this);
      this.parentNode = null;
    }
  }
  closest() { return null; }
  focus() {}
}
const toggle = new El('button');
const store = {};
if (process.env.PET_SAVED) store['universe-companion-v1'] = process.env.PET_SAVED;
globalThis.window = globalThis;
globalThis.parent = globalThis;
globalThis.innerWidth = 1600; globalThis.innerHeight = 900;
globalThis.matchMedia = () => ({ matches: false });
globalThis.addEventListener = () => {};
globalThis.fetch = async () => ({ ok: false });
globalThis.requestAnimationFrame = () => 0;
globalThis.cancelAnimationFrame = () => {};
globalThis.localStorage = {
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
};
globalThis.document = {
  createElement: (t) => new El(t),
  body: new El('body'),
  documentElement: { clientWidth: 1583, clientHeight: 883 },
  hidden: false,
  addEventListener: () => {},
  querySelectorAll: (sel) =>
    sel.includes('data-companion-toggle') ? [toggle] : [],
};
require(process.env.COMPANION_JS);
const snap = () => ({
  bodyChildren: document.body.children.length,
  label: toggle.textContent,
  pressed: toggle.attrs['aria-pressed'],
  apiEnabled: window.MonkeyBotCompanion.isEnabled(),
  stored: store['universe-companion-v1']
    ? JSON.parse(store['universe-companion-v1']).enabled : null,
});
(async () => {
  const states = [snap()];
  for (let i = 0; i < 2; i++) {
    toggle._handlers.click.forEach((f) => f());
    await new Promise((r) => setTimeout(r, 20));
    states.push(snap());
  }
  console.log(JSON.stringify(states));
  process.exit(0);
})();
"""
        import os
        env = dict(os.environ, COMPANION_JS=str(COMPANION),
                   PET_SAVED=json.dumps(saved) if saved is not None else "")
        out = subprocess.run(
            ["node", "-"], input=harness.encode("utf-8"),
            capture_output=True, timeout=30, env=env)
        self.assertEqual(out.returncode, 0,
                         out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8"))

    def test_legacy_install_starts_off_and_toggle_round_trips(self):
        # Antonio's existing saved settings: pet visible, never tucked,
        # no `enabled` field -> must come up OFF with nothing in the DOM.
        states = self.run_dom_harness(
            {"skin": "cyber-primate", "scale": "medium", "tucked": False,
             "x": 400, "y": 300, "moved": True, "chatter": True})
        self.assertEqual(states[0]["bodyChildren"], 0)   # no floating pet
        self.assertEqual(states[0]["label"], "Companion Pet: Off")
        self.assertEqual(states[0]["pressed"], "false")
        self.assertFalse(states[0]["apiEnabled"])
        # Opt in from the top-bar toggle.
        self.assertEqual(states[1]["bodyChildren"], 1)
        self.assertEqual(states[1]["label"], "Companion Pet: On")
        self.assertTrue(states[1]["stored"])
        # Turn it back off: removed from the DOM, choice persisted.
        self.assertEqual(states[2]["bodyChildren"], 0)
        self.assertEqual(states[2]["label"], "Companion Pet: Off")
        self.assertFalse(states[2]["stored"])

    def test_fresh_install_starts_off(self):
        states = self.run_dom_harness(None)
        self.assertEqual(states[0]["bodyChildren"], 0)
        self.assertFalse(states[0]["apiEnabled"])

    def test_explicit_opt_in_is_respected_on_load(self):
        states = self.run_dom_harness({"enabled": True, "scale": "medium"})
        self.assertEqual(states[0]["bodyChildren"], 1)
        self.assertEqual(states[0]["label"], "Companion Pet: On")
        self.assertEqual(states[1]["bodyChildren"], 0)  # toggle turns off


if __name__ == "__main__":
    unittest.main()
