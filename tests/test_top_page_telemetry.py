"""Execution-path tests for the approved MonkeyBot top page.

The preview Antonio approved (2026-12-24) was a standalone page: command
deck strip on top, then compact KPI cards, pure-SVG donut, per-routine
mini bars best-first, health chips, details collapsed, human labels.
Live regression (2026-12-24 screenshots): #180 inserted that whole page
expanded above the real deck, burying Fleet/Matrix/Vision. Contract now:
one-line summary chip by default (proof/health visible), approved top
page on expand, nested Details for the full table. The panel module is
executed in Node the way the browser loads it; index.html structure is
parsed, not just grep-matched, so collapsed-by-default is real.
"""
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL_JS = ROOT / "app/static/telemetry-panel.js"
COMPANION_JS = ROOT / "app/static/companion.js"
INDEX = ROOT / "app/static/index.html"

# Antonio's real numbers from the approved preview: 8 routines, 14 runs
# in 7 days, 2 successful (Scan Characters 1/1, Daily Quest 1/2).
SAMPLE_JS = """
const p = require(process.argv[1]);
const R = (k, runs, ok) => ({routine_key: k, runs_7d: runs,
  success_rate_7d: runs ? ok / runs : null,
  windows: {'7d': {runs: runs, successes: ok,
    success_rate: runs ? ok / runs : null}}});
// Deliberately unsorted: bars must come back best-first.
const routines = [R('train_ants', 2, 0), R('scan_characters', 1, 1),
  R('daily_quest', 2, 1), R('base_rewards', 2, 0),
  R('collect_resources', 1, 0), R('daily_login_rewards', 3, 0),
  R('deep_tally_scan', 2, 0), R('quest_rewards', 1, 0)];
const health = {checks: [
  {id: 'database', label: 'Local database', status: 'ok',
   detail: 'monkey-bot.sqlite3 reachable (20 tables).'},
  {id: 'adb', label: 'ADB', status: 'ok', detail: 'Found on PATH (adb.exe).'},
  {id: 'emulator', label: 'Emulator', status: 'ok',
   detail: '1 of 46 registered emulator(s) running.'},
  {id: 'ocr', label: 'OCR (screen reading)', status: 'ok',
   detail: 'Tesseract OCR is ready.'},
  {id: 'ram', label: 'Memory headroom', status: 'warn',
   detail: 'Only 3122 MB available; the queue needs about 3584 MB free ' +
     'to admit one guest, so slots will wait instead of starting.',
   action: 'Close heavy apps or stop other emulators, then check again.'}]};
console.log('STATS:' + JSON.stringify(p.topPageStats(routines, health)));
console.log('TOP:' + p.topPageHtml(routines, health));
console.log('EMPTY:' + p.topPageHtml([], null));
console.log('RATE_ONLY:' + p.topPageStats(
  [{routine_key: 'daily_quest', runs_7d: 4, success_rate_7d: 0.5}], null
).successes7d);
"""


@unittest.skipUnless(shutil.which("node"), "node required for panel JS")
class TopPageRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ["node", "-e", SAMPLE_JS, str(PANEL_JS)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT))
        assert result.returncode == 0, result.stderr
        cls.out = result.stdout
        cls.top = cls.out.split("TOP:", 1)[1].split("\nEMPTY:", 1)[0]

    def test_kpi_cards_match_preview(self):
        for marker in ('>8</div><div class="tp-kpi-l">Routines tracked',
                       '>14</div><div class="tp-kpi-l">Runs · last 7 days',
                       '>2</div><div class="tp-kpi-l">Successful runs',
                       'tp-kpi tp-warn', '>1 ⚠</div>',
                       'Health warning · memory'):
            self.assertIn(marker, self.top)

    def test_donut_math_two_of_fourteen_is_14_percent(self):
        self.assertIn('"successPct":14', self.out)
        self.assertIn('stroke-dasharray="14 86"', self.top)
        self.assertIn('pathLength="100"', self.top)
        self.assertIn('aria-label="14 percent success"', self.top)
        self.assertIn('>14%</div>', self.top)
        self.assertIn("2 of 14 runs finished", self.top)
        self.assertIn("Too early to judge most routines", self.top)

    def test_mini_bars_sorted_best_first_with_human_labels(self):
        labels = re.findall(r'tp-routine"><div>([^<]+)</div>', self.top)
        self.assertEqual(labels[:2], ["Scan Characters", "Daily Quest"])
        self.assertEqual(set(labels), {
            "Scan Characters", "Daily Quest", "Base Rewards",
            "Collect Resources", "Daily Login Rewards", "Deep Tally Scan",
            "Quest Rewards", "Train Ants"})
        pcts = [int(v) for v in re.findall(r'tp-pct">(\d+)%', self.top)]
        self.assertEqual(pcts, sorted(pcts, reverse=True))
        self.assertIn('style="width:100%"', self.top)
        self.assertIn('style="width:50%"', self.top)

    def test_no_snake_case_in_default_view(self):
        # Raw keys/codes belong in collapsed Details tooltips only.
        self.assertIsNone(re.search(r"[a-z]+_[a-z]+", self.top), self.top)

    def test_health_chips_and_memory_warning_guidance(self):
        for chip in ("✓ Database", "✓ ADB", "✓ Emulator 1/46",
                     "✓ OCR ready", "⚠ Memory 3,122 / 3,584 MB"):
            self.assertIn(chip, self.top)
        self.assertIn("tp-chip-warn", self.top)
        self.assertIn("Close heavy apps or stop other emulators", self.top)
        self.assertIn("Shield protection is never gated", self.top)

    def test_empty_state_and_rate_only_fallback(self):
        empty = self.out.split("EMPTY:", 1)[1]
        self.assertIn("No runs recorded yet", empty)
        self.assertIn("Health check has not run yet", empty)
        self.assertIn('stroke-dasharray="0 100"', empty)
        # Payloads without windows.successes still count successes.
        self.assertIn("RATE_ONLY:2", self.out)

    def test_routine_bars_capped_at_preview_eight(self):
        # Live can track far more than the preview's 8 routines; bars cap
        # at 8 with an overflow note (full table stays in Details).
        script = """
const p = require(process.argv[1]);
const rows = Array.from({length: 12}, (_, i) => ({
  routine_key: 'routine_' + i, runs_7d: 1, success_rate_7d: i / 12,
  windows: {'7d': {runs: 1, successes: 0, success_rate: i / 12}}}));
console.log(p.routineBarsHtml(rows));
"""
        result = subprocess.run(
            ["node", "-e", script, str(PANEL_JS)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('class="tp-routine"'), 8)
        self.assertIn("+ 4 more routines in Details below.", result.stdout)


class _Structure(HTMLParser):
    """Record element order + details/summary nesting for index.html."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.order = []
        self.details = {}
        self._open_details = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        key = attr.get("id") or attr.get("class") or tag
        self.order.append((tag, key))
        if tag == "details":
            entry = {"open": "open" in attr, "summary": False,
                     "children": []}
            self.details[attr.get("id", "")] = entry
            self._open_details.append(entry)
        elif self._open_details:
            self._open_details[-1]["children"].append(key)
            if tag == "summary":
                self._open_details[-1]["summary"] = True

    def handle_endtag(self, tag):
        if tag == "details" and self._open_details:
            self._open_details.pop()


class TopPageStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.doc = _Structure()
        cls.doc.feed(cls.html)

    def _pos(self, key):
        return next(i for i, (_, k) in enumerate(self.doc.order)
                    if k == key)

    def test_controls_on_top_telemetry_open_then_deck_grid(self):
        # T hero (runtime deck) first, KPI/donut top page open like the
        # Antonio-approved preview, Simple Mode, then the deck grid.
        # Nested Details (raw table/codes) stays collapsed.
        self.assertLess(self._pos("runtime-control-strip"),
                        self._pos("telemetryPanel"))
        self.assertLess(self._pos("telemetryPanel"),
                        self._pos("simpleModePanel"))
        self.assertLess(self._pos("simpleModePanel"), self._pos("deck"))
        panel = self.doc.details["telemetryPanel"]
        self.assertFalse(panel["open"])  # Antonio 2026-12-24: no % wall front door
        self.assertTrue(panel["summary"])  # expandable by the user
        # One-line proof/health summary is in the always-visible chip.
        self.assertIn("telemetrySummary", panel["children"])

    def test_details_collapsed_by_default_and_expandable(self):
        details = self.doc.details["telemetryDetails"]
        self.assertFalse(details["open"])  # collapsed by default
        # Native <details>/<summary>: summary present = user can expand.
        self.assertTrue(details["summary"])
        for child in ("firstRunHealthList", "telemetryRows",
                      "telemetryRefresh", "exportDiagnostics"):
            self.assertIn(child, details["children"])
        self.assertIn("Details — what went wrong, durations, diagnostics",
                      self.html)
        # Top page expands with the panel, not with nested Details.
        self.assertNotIn("telemetryTopPage", details["children"])
        self.assertIn("telemetryTopPage",
                      self.doc.details["telemetryPanel"]["children"])
        self.assertIn('id="telemetryTopPage"', self.html)

    def test_responsive_and_reduced_motion(self):
        self.assertIn("@media(max-width:900px){.tp-grid", self.html)
        self.assertIn("@media(max-width:640px){.tp-routine", self.html)
        self.assertIn("prefers-reduced-motion:reduce", self.html)

    def test_pet_removed_entirely_no_pet_dom_in_index(self):
        # Antonio 2026-12-21: pet default-off incl. existing installs, or
        # remove completely. It is removed: no toggle, no script, no DOM.
        self.assertNotIn("Companion Pet", self.html)
        self.assertNotIn("data-companion-toggle", self.html)
        self.assertNotIn("companion.js", self.html)
        self.assertNotIn("universe-companion", self.html)
        self.assertFalse(COMPANION_JS.exists())

    def test_endpoints_preserved_exactly(self):
        js = PANEL_JS.read_text(encoding="utf-8")
        for endpoint in ("/api/telemetry/routines",
                         "/api/health/first-run",
                         "/api/diagnostics/export"):
            self.assertIn(endpoint, js)
        self.assertIn(
            '<script src="/static/telemetry-panel.js" defer></script>',
            self.html)
        # Exactly one inline script stays true (CI guard from #155).
        self.assertEqual(self.html.count("<script>"), 1)


if __name__ == "__main__":
    unittest.main()
