"""Gate check 6: fresh per-universe entries, no opt-out (Beard).

Auto-update is the default on every universe/platform with no
option to turn it off, and a stale panel blocks merge. Fixtures
build the forbidden strings and dates dynamically so this file,
which the gate also scans, never trips its own check.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "verification_gate", ROOT / "scripts" / "verification_gate.py")
gate_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate_mod)

STAMP = datetime.date(2026, 12, 26)


def _iso(day: datetime.date) -> str:
    return f"{day.year}-{day.month:02d}-{day.day:02d}"


class WhatsNewFreshGateTests(unittest.TestCase):
    def _run(self, entries: dict, extra_js: str = "") -> list:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app" / "static").mkdir(parents=True)
            (root / "release-train.json").write_text(json.dumps({
                "stamp": f"ALU-{STAMP.year}.{STAMP.month:02d}."
                         f"{STAMP.day:02d}.1"}), encoding="utf-8")
            (root / "app" / "static" / "whats-new.json").write_text(
                json.dumps(entries), encoding="utf-8")
            if extra_js:
                (root / "app" / "static" / "panel.js").write_text(
                    extra_js, encoding="utf-8")
            cfg = dict(gate_mod.DEFAULTS)
            cfg.update(json.loads(
                (ROOT / "verification-gate.json").read_text(
                    encoding="utf-8")))
            gate = gate_mod.Gate(root, cfg)
            gate.check_whats_new_fresh()
            return gate.fails

    def _entries(self, monkeybot_day, emulator_day) -> dict:
        return {
            "monkeybot": [{"date": _iso(monkeybot_day), "title": "a"}],
            "monkey-emulator": [{"date": _iso(emulator_day),
                                 "title": "b"}],
        }

    def test_fresh_both_universes_passes(self):
        fails = self._run(self._entries(STAMP, STAMP))
        self.assertEqual(fails, [])

    def test_one_day_behind_stamp_passes(self):
        day = STAMP - datetime.timedelta(days=1)
        self.assertEqual(self._run(self._entries(day, day)), [])

    def test_stale_sibling_universe_blocks(self):
        stale = STAMP - datetime.timedelta(days=6)
        fails = self._run(self._entries(STAMP, stale))
        self.assertTrue(any("monkey-emulator" in f for f in fails),
                        fails)

    def test_missing_universe_entry_blocks(self):
        fails = self._run({"monkeybot": [{"date": _iso(STAMP)}]})
        self.assertTrue(any("monkey-emulator" in f for f in fails),
                        fails)

    def test_opt_out_control_blocks(self):
        control = "whats" + "New" + "Toggle"
        fails = self._run(self._entries(STAMP, STAMP),
                          extra_js=f"var {control} = true;")
        self.assertTrue(any("opt-out" in f for f in fails), fails)

    def test_prompt_only_channel_blocks(self):
        channel = "update" + "Channel"
        fails = self._run(self._entries(STAMP, STAMP),
                          extra_js=f"{channel}: 'prompt'")
        self.assertTrue(any("opt-out" in f for f in fails), fails)


if __name__ == "__main__":
    unittest.main()
