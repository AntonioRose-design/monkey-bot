"""Matrix/Vision slot sync, Auto-Explore target, health detail (Beard).

Live 2026-12-25: Matrix was editing a STOPPED slot while Vision showed
Beard of Oz LIVE, so Save/Start would have acted on the wrong slot with
no warning; Auto-Explore stayed disabled with stale "select a running
slot" text despite Oz LIVE; the one health warning showed a count with
no detail until Details was opened.

Contract: Vision follows the selected/Matrix slot when it is running;
when Matrix (stopped) and Vision (live) differ, a named guard blocks
Save Matrix / Start Selected Nest / Run Now; Auto-Explore targets and
names the Vision slot; routine count is derived from the loaded profile
(49 Matrix + Deep Tally = clean 50 once the duplicate Daily Quest card
is consolidated, truthful before that); health summary/guidance name
the failing check, its detail, and its action.
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
PANEL = ROOT / "app/static/telemetry-panel.js"


class MatrixVisionGuardTests(unittest.TestCase):
    def test_guard_element_and_helpers_exist(self):
        self.assertIn('id="matrixVisionGuard"', INDEX)
        for fn in ("visionInstance", "matrixVisionMismatch",
                   "syncMatrixVisionGuard", "blockedByMatrixVisionMismatch"):
            self.assertIn(f"function {fn}(", INDEX)

    def test_guard_names_both_slots_and_blocks_controls(self):
        self.assertIn("Matrix is editing '+mismatch.matrix.name", INDEX)
        self.assertIn("Vision is showing '+mismatch.vision.name+' LIVE", INDEX)
        self.assertIn("['saveProfile','queueSelected']", INDEX)
        self.assertIn("document.querySelectorAll('[data-run-now]')", INDEX)

    def test_save_start_run_now_all_check_guard_first(self):
        for action in ("Save Matrix", "Start Selected Nest", "Run Now"):
            self.assertIn(f"blockedByMatrixVisionMismatch('{action}')", INDEX)

    def test_vision_follows_running_selected_slot(self):
        body = INDEX.split("function renderScreenSelect(){", 1)[1]
        body = body.split("\n}", 1)[0]
        # Selected slot wins over the previous Vision value.
        self.assertLess(body.index("item.id===selectedInstanceId"),
                        body.index("item.id===previous"))
        self.assertIn("syncMatrixVisionGuard();", body)


class AutoExploreTargetTests(unittest.TestCase):
    def test_explore_targets_and_names_vision_slot(self):
        self.assertIn("function exploreTarget(){", INDEX)
        self.assertIn("const vision=visionInstance();", INDEX)
        self.assertIn("'Auto-Explore on '+targetName", INDEX)
        self.assertIn("Ready on '+targetName+' (Vision slot)", INDEX)

    def test_no_stale_disabled_text_when_vision_live(self):
        # The old unconditional stale line is gone; the disabled text now
        # names the Matrix slot and its state.
        self.assertNotIn(
            "'Select a running LDPlayer slot. Exploration never uses "
            "guessed screen coordinates.'", INDEX)
        self.assertIn("no Vision slot is LIVE", INDEX)

    def test_toggle_uses_target_not_matrix_slot(self):
        body = INDEX.split("async function toggleAutoExplore(){", 1)[1]
        body = body.split("\nasync function", 1)[0]
        self.assertIn("exploreTarget()", body)
        self.assertNotIn("selectedInstanceId", body)


class RoutineCountTests(unittest.TestCase):
    def test_count_derived_from_loaded_profile(self):
        self.assertIn("const matrixCount=(profile.routines||[]).length",
                      INDEX)
        self.assertIn("matrixCount+' MATRIX PROFILES · '+(matrixCount+1)",
                      INDEX)
        self.assertIn('id="routineCountPill"', INDEX)

    def test_no_hardcoded_matrix_count_in_matrix_panel(self):
        panel = INDEX.split("02 • MonkeyBot Matrix", 1)[1]
        panel = panel.split("Queue Status", 1)[0]
        self.assertNotRegex(panel, r"\b5[01] (MATRIX|Matrix|runnable)")


@unittest.skipUnless(shutil.which("node"), "node required for panel JS")
class HealthDetailTests(unittest.TestCase):
    def test_summary_and_guidance_name_the_warning(self):
        script = """
const p = require(process.argv[1]);
const health = {checks: [
  {id: 'database', label: 'Local database', status: 'ok',
   detail: 'reachable.'},
  {id: 'ram', label: 'Memory headroom', status: 'warn',
   detail: 'Only 3122 MB available; slots will wait.',
   action: 'Close heavy apps, then check again.'}]};
console.log('SUMMARY:' + p.summaryText([], health));
console.log('GUIDANCE:' + p.healthGuidanceHtml(health));
console.log('TOP:' + p.topPageHtml([], health));
"""
        result = subprocess.run(
            ["node", "-e", script, str(PANEL)],
            capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("1 health warning — Memory headroom: "
                      "Only 3122 MB available", out)
        self.assertIn("Close heavy apps, then check again.", out)
        guidance = out.split("GUIDANCE:", 1)[1].split("\nTOP:", 1)[0]
        self.assertIn("<strong>Memory headroom:</strong>", guidance)
        self.assertIn("Only 3122 MB available", guidance)


if __name__ == "__main__":
    unittest.main()
