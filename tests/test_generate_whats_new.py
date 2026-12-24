"""Tests for auto-generated What's New (scripts/generate_whats_new.py).

Fixture commits only -- no git history, no network. The honesty contract:
merged is never claimed live or live-proven, stale "Coming" for merged
work is converted, curated human copy wins, and generation is idempotent.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "generate_whats_new", ROOT / "scripts" / "generate_whats_new.py")
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

FIXTURE_COMMITS = [
    {"sha": "aaa1111", "date": "2026-12-24",
     "subject": "Fix MultiPlayer stuck CONNECTING screen (#210)"},
    {"sha": "bbb2222", "date": "2026-12-24",
     "subject": "Add one-button Remote Relay connect (#209)"},
    {"sha": "ccc3333", "date": "2026-12-24",
     "subject": "Vision speed: cache template signatures (#208)"},
    {"sha": "ddd4444", "date": "2026-12-24",
     "subject": "Docs: slim README (#207)"},
    {"sha": "eee5555", "date": "2026-12-24",
     "subject": "Merge branch 'main' into feat/x"},
    {"sha": "fff6666", "date": "2026-12-23",
     "subject": "Turn companion pet off by default, opt-in only (#206)"},
    {"sha": "ggg7777", "date": "2026-12-23",
     "subject": "Direct main commit without a PR"},
]


def existing_with_stale_coming() -> dict:
    return {
        "monkeybot": [
            {"badge": "Coming", "body": "Human summary of the relay.",
             "curated": True, "date": "2026-12-20", "pr": 209,
             "title": "One-button Remote Relay"},
            {"badge": "New", "body": "Proven on a real setup.",
             "curated": True, "date": "2026-12-19", "pr": 200,
             "proof": "live run 2026-12-19, diagnostics bundle attached",
             "status": "live-proven", "title": "Scan Characters"},
            {"badge": "Coming", "body": "Not merged yet, honestly.",
             "curated": True, "date": "2026-12-24", "pr": 999,
             "title": "Future thing"},
        ],
        "monkey-emulator": [],
    }


class GenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.generated = gen.generated_entries(FIXTURE_COMMITS)
        self.by_pr = {e["pr"]: e for e in self.generated}

    def test_only_merged_pr_commits_generate_entries(self) -> None:
        self.assertEqual(sorted(self.by_pr), [206, 208, 209, 210])

    def test_categorization_is_honest(self) -> None:
        self.assertEqual(self.by_pr[210]["badge"], "Fixed")
        self.assertEqual(self.by_pr[209]["badge"], "New")
        self.assertEqual(self.by_pr[208]["badge"], "Improved")
        # Pet default-off is an improvement to existing behavior, not "New".
        self.assertEqual(self.by_pr[206]["badge"], "Improved")

    def test_universe_routing_never_mixes(self) -> None:
        self.assertEqual(self.by_pr[210]["universe"], "monkey-emulator")
        self.assertEqual(self.by_pr[209]["universe"], "monkeybot")

    def test_generated_entries_never_claim_live(self) -> None:
        for entry in self.generated:
            self.assertEqual(entry["status"], "merged-not-live-proven")
            self.assertNotIn("live-proven on", entry["body"].replace(
                "not live proof", ""))
            self.assertNotIn(f"#{entry['pr']}", entry["title"])
            self.assertNotIn(f"#{entry['pr']}", entry["body"])


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.generated = gen.generated_entries(FIXTURE_COMMITS)
        self.built = gen.build_whats_new(existing_with_stale_coming(), self.generated)

    def test_stale_coming_for_merged_work_is_converted(self) -> None:
        relay = next(e for e in self.built["monkeybot"] if e.get("pr") == 209)
        self.assertEqual(relay["badge"], "New")
        self.assertEqual(relay["status"], "merged-not-live-proven")
        self.assertEqual(relay["date"], "2026-12-24")

    def test_curated_human_copy_wins_over_generated(self) -> None:
        relay = next(e for e in self.built["monkeybot"] if e.get("pr") == 209)
        self.assertEqual(relay["title"], "One-button Remote Relay")
        self.assertEqual(relay["body"], "Human summary of the relay.")
        titles = [e["title"] for e in self.built["monkeybot"]]
        self.assertNotIn("Add one-button Remote Relay connect", titles)

    def test_unmerged_coming_stays_coming(self) -> None:
        future = next(e for e in self.built["monkeybot"] if e.get("pr") == 999)
        self.assertEqual(future["badge"], "Coming")

    def test_live_proven_is_never_auto_upgraded_or_downgraded(self) -> None:
        proven = next(e for e in self.built["monkeybot"] if e.get("pr") == 200)
        self.assertEqual(proven["status"], "live-proven")
        for entries in self.built.values():
            for entry in entries:
                if entry.get("pr") != 200:
                    self.assertNotEqual(entry.get("status"), "live-proven")

    def test_generation_is_idempotent(self) -> None:
        rebuilt = gen.build_whats_new(self.built, self.generated)
        self.assertEqual(
            json.dumps(rebuilt, sort_keys=True),
            json.dumps(self.built, sort_keys=True),
        )

    def test_release_notes_preserve_curated_cards(self) -> None:
        existing = {"version": 2, "cards": [{"title": "Curated card"}]}
        out = gen.build_release_notes(existing, self.generated)
        self.assertEqual(out["cards"], [{"title": "Curated card"}])
        self.assertEqual(out["auto_generated"]["latest_pr"], 210)
        self.assertTrue(all(
            e["status"] == "merged-not-live-proven" for e in out["auto_entries"]))


class ShippedDataTests(unittest.TestCase):
    def test_shipped_whats_new_has_no_stale_coming_for_merged_prs(self) -> None:
        data = json.loads(
            (ROOT / "app" / "static" / "whats-new.json").read_text(encoding="utf-8"))
        for entries in data.values():
            for entry in entries:
                if entry.get("status") == "merged-not-live-proven":
                    self.assertNotEqual(entry["badge"], "Coming", entry)
                if entry.get("status") == "live-proven":
                    self.assertTrue(entry.get("proof"), entry)

    def test_shipped_release_notes_carry_auto_entries(self) -> None:
        data = json.loads(
            (ROOT / "data" / "release_notes.json").read_text(encoding="utf-8"))
        self.assertTrue(data["cards"])
        self.assertTrue(data["auto_entries"])
        self.assertIn("merged-not-live-proven", data["auto_generated"]["status_rule"])


if __name__ == "__main__":
    unittest.main()
