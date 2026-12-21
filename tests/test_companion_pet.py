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


if __name__ == "__main__":
    unittest.main()
