"""Exactly one What's New entry per universe surface (Beard 2026-12-25).

The floating left-side "Build" chip was a button that opened What's
New -- a duplicate old-style entry beside MonkeyBot's top-bar What's
New pill (and a third copy sat in Quick Actions). Clean replacement:
the chip markup/handler is deleted, Quick Actions on MonkeyBot no
longer duplicates What's New, and MultiPlayer keeps its single
What's New entry. pwa.js is executed in Node against a fake DOM so
the shipped behaviour, not just its text, is asserted.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
MULTIPLAYER = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
PWA = STATIC / "pwa.js"


class SingleEntryWiringTests(unittest.TestCase):
    def test_monkeybot_one_whats_new_entry(self):
        self.assertEqual(INDEX.count('id="whatsNewButton"'), 1)
        self.assertNotIn('data-quick-action="open-whats-new"', INDEX)
        self.assertNotIn("open-whats-new", INDEX)

    def test_multiplayer_one_whats_new_entry_own_universe(self):
        self.assertEqual(
            MULTIPLAYER.count('data-quick-action="open-whats-new"'), 1)
        self.assertIn("Monkey MultiPlayer updates", MULTIPLAYER)
        # The dead branch that opened MonkeyBot Desktop is deleted;
        # logos-whatsnew.js overlay is this entry's handler.
        self.assertNotIn("Use its What’s New control", MULTIPLAYER)
        logos = (STATIC / "logos-whatsnew.js").read_text(encoding="utf-8")
        self.assertIn('[data-quick-action="open-whats-new"]', logos)

    def test_no_guide_duplicate_in_either_surface(self):
        # Audit 2026-12-25: no Guide nav/button exists in this repo's
        # two universe surfaces, so none can be duplicated.
        self.assertNotIn(">Guide<", INDEX)
        self.assertNotIn(">Guide<", MULTIPLAYER)


@unittest.skipUnless(shutil.which("node"), "node is required")
class BuildChipExecutionTests(unittest.TestCase):
    def _run_pwa(self, with_build_hash: bool) -> dict:
        script = """
const fs = require('fs');
const withBuildHash = process.argv[2] === '1';
const appended = [];
const listeners = {};
function makeEl(tag) {
  return { tagName: tag.toUpperCase(), style: {}, dataset: {},
    children: [], _listeners: {},
    setAttribute(k, v) { this[k] = v; },
    addEventListener(name, fn) { this._listeners[name] = fn; },
    appendChild(c) { this.children.push(c); appended.push(c); } };
}
const byId = {};
if (withBuildHash) byId['buildHash'] = makeEl('span');
global.window = global;
global.navigator = {};
global.localStorage = { getItem: () => null, setItem: () => {} };
global.sessionStorage = { getItem: () => null, setItem: () => {} };
global.fetch = async () => ({ ok: true, json: async () => ({
  buildId: 'abc1234', runningBuildId: 'abc1234', version: '1.0' }) });
global.setInterval = () => 0;
window.setInterval = () => 0;
window.addEventListener = (name, fn) => { listeners[name] = fn; };
global.document = {
  body: makeEl('body'),
  getElementById: (id) => byId[id] || appended.find(e => e.id === id) || null,
  createElement: (tag) => makeEl(tag),
  addEventListener: () => {},
};
eval(fs.readFileSync(process.argv[1], 'utf8'));
(async () => {
  await window.__monkeybotCheckBuild();
  const chip = appended.find(e => e.id === 'monkeybot-build-chip') || null;
  console.log(JSON.stringify({
    chipTag: chip ? chip.tagName : null,
    chipText: chip ? chip.textContent : null,
    chipTitle: chip ? (chip.title || null) : null,
    chipClick: chip ? typeof chip._listeners.click : null,
  }));
})();
"""
        result = subprocess.run(
            ["node", "-e", script, str(PWA),
             "1" if with_build_hash else "0"],
            capture_output=True, text=True, encoding="utf-8",
            timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_monkeybot_surface_gets_no_floating_build_label(self):
        # #buildHash already shows the build in the top bar.
        out = self._run_pwa(with_build_hash=True)
        self.assertIsNone(out["chipTag"])

    def test_multiplayer_label_is_passive_span_not_a_button(self):
        out = self._run_pwa(with_build_hash=False)
        self.assertEqual(out["chipTag"], "SPAN")
        self.assertEqual(out["chipText"], "Build abc1234")
        self.assertIsNone(out["chipTitle"])
        self.assertEqual(out["chipClick"], "undefined")


if __name__ == "__main__":
    unittest.main()
