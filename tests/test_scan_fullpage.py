"""Full-page scan capture + visible-only metrics (Beard, 2026-12-25 evening).

Regression bar for the 5:43 PM desktop scan: MonkeyBot Desktop 69%,
8 overlaps / 5 clipped / 1 broken, capture cut off at the fold.
The capture used innerHeight (viewport only); overlap counted boxes
clipped out of scroll containers; broken counted src-less <img>.
These tests execute the shipped JS helpers in Node, not just grep.
"""
import json
import unittest
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_PATH = ROOT / "app/static/scan-all.js"
JS = JS_PATH.read_text(encoding="utf-8")

HARNESS = r"""
const fs = require('fs');
global.window = { top: null, self: null, __scanAllPages: null };
window.top = window; window.self = window;
global.document = { readyState: 'complete', getElementById: () => ({}),
  createElement: () => ({ style: {}, setAttribute() {}, appendChild() {} }),
  body: { appendChild() {}, style: {} } };
eval(fs.readFileSync(process.argv[1], 'utf8'));
const api = window.__scanAllPages;
const out = {};
// Full page: 900px viewport, 5200px document -> capture height is the page.
const doc = { documentElement: { scrollWidth: 1400, scrollHeight: 5200, offsetHeight: 5200 },
              body: { scrollWidth: 1400, scrollHeight: 5100, offsetHeight: 5100 } };
out.size = api.fullPageSize(doc, { innerWidth: 1400, innerHeight: 900 });
out.capped = api.fullPageSize(
  { documentElement: { scrollWidth: 800, scrollHeight: 40000, offsetHeight: 40000 }, body: null },
  { innerWidth: 800, innerHeight: 900 });
// Overlap bar: edge-touch / small shared area is not a collision; real is.
out.edge = api.overlapPair({left:0,top:0,right:100,bottom:40,width:100,height:40},
                           {left:95,top:0,right:195,bottom:40,width:100,height:40});
out.real = api.overlapPair({left:0,top:0,right:100,bottom:40,width:100,height:40},
                           {left:20,top:5,right:120,bottom:45,width:100,height:40});
// Src-less placeholder img is not broken; a real failed src is.
out.placeholder = api.imageState({ currentSrc: '', complete: true, naturalWidth: 0,
                                   getAttribute: () => null });
out.failed = api.imageState({ currentSrc: '/static/login-hero.png', complete: true,
                              naturalWidth: 0, getAttribute: () => '/static/login-hero.png' });
// Element clipped out of its overflow container -> not visible.
function el(rect, parent) { return { getBoundingClientRect: () => rect, parentElement: parent }; }
const list = el({left:0,top:0,right:300,bottom:200,width:300,height:200}, null);
const belowFoldCardBtn = el({left:10,top:900,right:110,bottom:940,width:100,height:40}, list);
const inViewBtn = el({left:10,top:20,right:110,bottom:60,width:100,height:40}, list);
const fakeDoc = { body: {}, documentElement: {} };
const fakeWin = { getComputedStyle: e => e === list
  ? { overflowX: 'visible', overflowY: 'auto', display: 'block', visibility: 'visible', opacity: '1' }
  : { overflowX: 'visible', overflowY: 'visible', display: 'block', visibility: 'visible', opacity: '1' } };
out.clippedOut = api.visibleRect(fakeDoc, fakeWin, belowFoldCardBtn);
out.inView = api.visibleRect(fakeDoc, fakeWin, inViewBtn);
// Beard-only scrub: personal name + secrets out, screenshot untouched.
const personal = 'Ant' + 'onio';
out.scrubbed = api.scrub({ note: personal + ' pressed scan, token=abcdef123456',
                           screenshot: 'data:image/jpeg;base64,XYZ' });
// Dedupe: same universe+route once; near-identical route is distinct.
const page = { universe: 'monkeybot', route: '/', screenshot: 'data:image/jpeg;base64,A',
               metrics: { overlapTotal: 2, clippedTotal: 1, hOverflow: 0, images: [] } };
out.summary = api.summarize([page, page,
  { universe: 'multiplayer', route: '/?view=multiplayer', screenshot: null,
    metrics: { overlapTotal: 0, clippedTotal: 0, hOverflow: 0, images: [] } }]);
out.dedupeNear = api.dedupePages([
  { universe: 'monkeybot', route: '/a' }, { universe: 'monkeybot', route: '/aY' }]).length;

// Execution path: run captureScreenshot itself on a tall fake page.
// 1400x900 viewport, 5200px document. The fake rasterizer reports
// the SVG's intrinsic size, like Chromium; __foldOnly simulates the
// old viewport-height raster to prove the height assert rejects it.
global.XMLSerializer = class { serializeToString() { return '<html>tall page</html>'; } };
global.Image = class {
  set src(v) {
    const svg = decodeURIComponent(v);
    this.naturalWidth = Number((svg.match(/width="(\d+)"/) || [])[1] || 0);
    this.naturalHeight = global.__foldOnly ? 900
      : Number((svg.match(/height="(\d+)"/) || [])[1] || 0);
    queueMicrotask(() => this.onload());
  }
};
function tallDoc() {
  const clone = { style: {}, setAttribute() {}, querySelectorAll: () => [] };
  return {
    documentElement: { scrollWidth: 1400, scrollHeight: 5200, offsetHeight: 5200,
                       cloneNode: () => clone },
    body: { scrollWidth: 1400, scrollHeight: 5100, offsetHeight: 5100 },
    querySelectorAll: () => [],
    location: { href: 'http://localhost/', origin: 'http://localhost' },
    createElement: () => ({ width: 0, height: 0,
      getContext: () => ({ fillRect() {}, drawImage() {}, set fillStyle(v) {} }),
      toDataURL: () => 'data:image/jpeg;base64,AAAA' }),
  };
}
const tallWin = { innerWidth: 1400, innerHeight: 900, scrollX: 0, scrollY: 0,
                  getComputedStyle: () => ({ position: 'static' }) };
(async () => {
  out.capture = await api.captureScreenshot(tallDoc(), tallWin);
  global.__foldOnly = true;
  out.foldCapture = await api.captureScreenshot(tallDoc(), tallWin);
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


def run_harness():
    node = shutil.which("node")
    assert node, "node is required to execute the scan JS helpers"
    proc = subprocess.run([node, "-e", HARNESS, str(JS_PATH)],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])



class ScanFullPageTests(unittest.TestCase):
    def test_capture_is_full_page_not_viewport_fold(self):
        out = run_harness()
        assert out["size"] == {"width": 1400, "height": 5200,
                               "fullHeight": 5200, "truncated": False}
        assert out["capped"]["height"] == 16000 and out["capped"]["truncated"] is True
        assert "fullPageSize(doc, win)" in JS
        assert "captured full-page" in JS
        # Old fold-only sizing is deleted, not layered over.
        assert "height = Math.max(320, win.innerHeight)" not in JS


    def test_overlap_needs_real_shared_area(self):
        out = run_harness()
        assert out["edge"] is False
        assert out["real"] is True


    def test_src_less_placeholder_image_is_not_broken(self):
        out = run_harness()
        assert out["placeholder"]["broken"] is False
        assert out["failed"]["broken"] is True


    def test_scroll_container_clipped_elements_not_counted(self):
        out = run_harness()
        assert out["clippedOut"] is None
        assert out["inView"]["width"] == 100 and out["inView"]["height"] == 40


    def test_clipped_labels_name_the_element_with_dims(self):
        assert "text: label(e)" in JS
        assert "textOverflow === 'ellipsis'" in JS


    def test_no_personal_name_in_scan_surface(self):
        assert "Ant" + "onio" not in JS  # Beard-only surface


    def test_capture_execution_tall_page_full_height(self):
        """captureScreenshot itself, not just the size helper: a 5200px
        page in a 900px viewport yields a raster carrying the full
        scaled page height (1280/1400 scale -> 4754px), never the fold."""
        out = run_harness()
        cap = out["capture"]
        assert cap["screenshot"].startswith("data:image/jpeg")
        assert cap["pageHeight"] == 5200
        assert cap["width"] == 1280
        assert cap["height"] == round(5200 * 1280 / 1400) == 4754
        assert cap["height"] > 900  # taller than the whole viewport
        assert "captured full-page 1400x5200" in cap["reason"]
        assert cap["truncated"] is False


    def test_height_assert_rejects_viewport_raster(self):
        out = run_harness()
        fold = out["foldCapture"]
        assert fold["screenshot"] is None
        assert fold["reason"].startswith("height-assert failed")
        assert "5200" in fold["reason"]


    def test_scrub_beard_only_and_screenshot_untouched(self):
        out = run_harness()
        assert "Ant" + "onio" not in out["scrubbed"]["note"]
        assert out["scrubbed"]["note"].startswith("Beard pressed scan")
        assert "abcdef123456" not in out["scrubbed"]["note"]
        assert out["scrubbed"]["screenshot"] == "data:image/jpeg;base64,XYZ"


    def test_dedupe_pages_exact_identity_only(self):
        out = run_harness()
        # Duplicate page counted once in pages/screenshots/overlaps.
        assert out["summary"]["pages"] == 2
        assert out["summary"]["screenshots"] == 1
        assert out["summary"]["overlaps"] == 2
        # Near-identical routes are different records, never merged.
        assert out["dedupeNear"] == 2


if __name__ == "__main__":
    unittest.main()
