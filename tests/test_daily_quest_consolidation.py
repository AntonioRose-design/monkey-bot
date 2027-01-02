"""One Daily Quest routine (Beard, 2026-12-25).

Beard found two Daily Quest cards: "Daily Quest (Go & Milestone
Claim)" and a gold-claim-only duplicate.  The single remaining routine
does all of it -- Go tasks, gold Claim buttons, and the unlocked
30/60/90/120/150 pt milestone chests -- and stored selections / queued
tasks naming the retired ``daily_quests`` key migrate to it.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from app.automation import (
    CATALOG, canonical_routine_key, profile_data, safe_options,
    safe_routine_order)
from app.database import connect, consolidate_daily_quest_routine, initialize_database
from app.runtime_worker import DirectADBExecutor

INDEX = (Path(__file__).resolve().parents[1]
         / "app" / "static" / "index.html").read_text(encoding="utf-8")


def region(label, left=100, top=100, width=220, height=44, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def frame(text, scene, regions=(), fingerprint="fp"):
    return {
        "text": text,
        "regions": list(regions),
        "image": Image.new("RGB", (1080, 1920), (20, 20, 20)),
        "vision_intelligence_v4": {"scene": scene, "confidence": 0.92},
        "fingerprint": fingerprint,
    }


def dq_page(fingerprint, *, milestone=False, gold=False, go=True,
            completed=False):
    regions = [region("Daily Quest", left=60, top=80),
               region("Back", left=40, top=1750, width=120)]
    text = "Daily Quest 90/150 Activity Points"
    if milestone:
        regions += [region("30 pts", left=760, top=300, width=140),
                    region("Claim", left=850, top=300, width=150)]
        text += " 30 pts Claim"
    if go:
        regions += [region("Help Ally 10x", left=80, top=500, width=360),
                    region("Go", left=880, top=500, width=120)]
        text += " Help Ally 10x Go"
    if gold:
        regions += [region("Claim", left=850, top=700, width=150)]
        text += " Claim"
    if completed:
        regions += [region("Help Ally 10x", left=80, top=500, width=360),
                    region("Completed", left=820, top=500, width=180)]
        text += " Help Ally 10x Completed 150/150"
    return frame(text, "daily_quest", regions, fingerprint)


def make_executor():
    executor = DirectADBExecutor.__new__(DirectADBExecutor)
    executor._resource_guardian_context = {}
    executor._popup_budgets = {}
    executor._popup_capture_guard = set()
    executor._last_inspections = {}
    executor._sleep = lambda _s: None
    clock = {"t": 0.0}

    def _now():
        clock["t"] += 0.2
        return clock["t"]

    executor._now = _now
    executor.resource_guardian = Mock()
    executor.resource_guardian.evaluate_action.return_value = {"allowed": True}
    executor.vision_intelligence_v4 = Mock()
    executor.vision_intelligence_v4.safe_tap_point.return_value = {
        "safe": True, "x": 1010, "y": 90}
    executor.vision_intelligence_v4.choose_match_method.return_value = {
        "method": "OCR", "reliability": 0.9, "score": 0.9}
    executor._tap = Mock()
    executor._invalidate_perception = Mock()
    executor._record_popup_telemetry = Mock()
    return executor


def run_daily_quest(executor, **overrides):
    from app.auto_explorer import DAILY_QUEST_TASKS
    options = {task["key"]: task["key"] == "help_ally"
               for task in DAILY_QUEST_TASKS}
    options.update({"claim_gold_only": True, "claim_milestone_chests": True,
                    "block_diamond_spend": True, "skip_buy_box": True})
    options.update(overrides)
    with patch("app.runtime_worker.record_execution_log"):
        return executor._execute_daily_quest(
            {"id": "t1", "routine_key": "daily_quest"},
            {"id": "slot-1"}, options, None, "adb", "serial")


class SingleDailyQuestRegistryTests(unittest.TestCase):
    def test_one_daily_quest_in_registry_and_ui(self):
        self.assertNotIn("daily_quests", CATALOG)
        daily = [key for key, entry in CATALOG.items()
                 if entry[0].startswith("Daily Quest")]
        self.assertEqual(daily, ["daily_quest"])
        label, _group, defaults = CATALOG["daily_quest"][:3]
        self.assertEqual(label, "Daily Quest")
        # Go tasks + gold Claim buttons + milestone chests, one card.
        self.assertTrue(defaults["help_ally"])
        self.assertTrue(defaults["claim_gold_only"])
        self.assertTrue(defaults["claim_milestone_chests"])
        self.assertEqual(len(CATALOG), 49)
        # Single source: Matrix = catalog cards, runnable = Matrix + Deep.
        from app.automation import (
            MATRIX_PROFILE_COUNT, ON_DEMAND_ROUTINES,
            RUNNABLE_ROUTINE_COUNT, routine_count_summary,
        )
        from app.licensing import (
            CATALOG_ROUTINE_COUNT,
            RUNNABLE_ROUTINE_COUNT as LICENSING_RUNNABLE_COUNT,
        )
        self.assertEqual(MATRIX_PROFILE_COUNT, len(CATALOG))
        self.assertEqual(list(ON_DEMAND_ROUTINES), ["deep_tally_scan"])
        self.assertEqual(RUNNABLE_ROUTINE_COUNT, 50)
        self.assertEqual(CATALOG_ROUTINE_COUNT, MATRIX_PROFILE_COUNT)
        self.assertEqual(LICENSING_RUNNABLE_COUNT, RUNNABLE_ROUTINE_COUNT)
        self.assertEqual(routine_count_summary(), {
            "matrix_profile_count": 49,
            "on_demand_routine_count": 1,
            "runnable_routine_count": 50,
        })
        # UI is catalog-driven: no duplicate card key, both locked
        # claim options labelled on the single card.
        self.assertNotIn("daily_quests", INDEX)
        self.assertIn("Gold Claim buttons only", INDEX)
        self.assertIn("Claim unlocked 30/60/90/120/150 pt chests", INDEX)
        self.assertIn("matrixCount+' MATRIX PROFILES \u00b7 '"
                      "+(matrixCount+1)+' RUNNABLE'", INDEX)

    def test_licensing_and_deadline_have_no_duplicate(self):
        from app.licensing import ROUTINE_ENTITLEMENTS, ROUTINE_TIERS
        from app.routine_deadlines import ROUTINE_DEADLINE_OVERRIDES
        self.assertNotIn("daily_quests", ROUTINE_TIERS)
        self.assertNotIn("daily_quests", ROUTINE_ENTITLEMENTS)
        self.assertNotIn("daily_quests", ROUTINE_DEADLINE_OVERRIDES)
        self.assertEqual(ROUTINE_TIERS["daily_quest"], "STANDARD")

    def test_legacy_key_aliases_to_single_routine(self):
        self.assertEqual(canonical_routine_key("daily_quests"), "daily_quest")
        options = safe_options("daily_quests",
                               {"claim_gold_only": True,
                                "claim_milestone_chests": True})
        self.assertTrue(options["claim_gold_only"])
        self.assertTrue(options["help_ally"])
        order = safe_routine_order(["daily_quests", "daily_quest"]
                                   + [k for k in CATALOG
                                      if k != "daily_quest"])
        self.assertEqual(len(order), 49)
        self.assertEqual(order.count("daily_quest"), 1)
        with self.assertRaises(Exception):
            safe_options("daily_quest", {"claim_gold_only": False})


class LegacySelectionMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "dq.sqlite3")
        initialize_database(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def _profile(self, nest, key, enabled, cooldown, last_run=None):
        with connect(self.db_path) as db:
            db.execute(
                "INSERT INTO nest_routine_profiles (nest_id,routine_key,"
                "enabled,sub_options_json,cooldown_hours,last_run_at,"
                "last_status,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (nest, key, enabled, "{}", cooldown, last_run,
                 "completed" if last_run else None,
                 "2026-12-25T00:00:00+00:00"))

    def test_stored_legacy_selection_folds_into_daily_quest(self):
        self._profile("nest-a", "daily_quests", 1, 12,
                      "2026-12-25T10:00:00+00:00")
        self._profile("nest-a", "daily_quest", 0, 24,
                      "2026-12-24T10:00:00+00:00")
        self._profile("nest-b", "daily_quests", 1, 6)
        with connect(self.db_path) as db:
            db.execute(
                "INSERT INTO automation_tasks (id,nest_id,routine_key,"
                "status,payload_json,created_at,updated_at,available_at) "
                "VALUES ('task-1','nest-a','daily_quests','queued','{}',"
                "'2026-12-25T00:00:00+00:00','2026-12-25T00:00:00+00:00',"
                "'2026-12-25T00:00:00+00:00')")
            db.execute(
                "INSERT INTO nest_routine_orders VALUES ('nest-a',?,?)",
                (json.dumps(["daily_quests", "daily_quest", "mail"]),
                 "2026-12-25T00:00:00+00:00"))
            consolidate_daily_quest_routine(db)
            consolidate_daily_quest_routine(db)  # idempotent
            rows = {r["nest_id"]: dict(r) for r in db.execute(
                "SELECT * FROM nest_routine_profiles "
                "WHERE routine_key LIKE 'daily_quest%'")}
            task = db.execute(
                "SELECT routine_key FROM automation_tasks "
                "WHERE id='task-1'").fetchone()
            order = json.loads(db.execute(
                "SELECT routine_order_json FROM nest_routine_orders "
                "WHERE nest_id='nest-a'").fetchone()[0])
        self.assertEqual(set(rows), {"nest-a", "nest-b"})
        # Enabled if either card was on; legacy cooldown kept when the
        # legacy card was the enabled one; latest last-run wins.
        self.assertEqual(rows["nest-a"]["enabled"], 1)
        self.assertEqual(rows["nest-a"]["cooldown_hours"], 12)
        self.assertEqual(rows["nest-a"]["last_run_at"],
                         "2026-12-25T10:00:00+00:00")
        self.assertEqual(rows["nest-b"]["routine_key"], "daily_quest")
        self.assertEqual(rows["nest-b"]["cooldown_hours"], 6)
        self.assertEqual(task["routine_key"], "daily_quest")
        self.assertEqual(order, ["daily_quest", "mail"])

    def test_profile_data_shows_one_card_and_universal_badge(self):
        self._profile("nest-a", "daily_quests", 1, 12)
        with connect(self.db_path) as db:
            profile_a = profile_data(db, "nest-a", {"label": "A"})
            profile_b = profile_data(db, "nest-b", {"label": "B"})
        for profile in (profile_a, profile_b):
            keys = [item["routine_key"] for item in profile["routines"]]
            self.assertEqual(profile["routine_count"], 49)
            self.assertNotIn("daily_quests", keys)
            self.assertEqual(keys.count("daily_quest"), 1)
        daily_a = next(item for item in profile_a["routines"]
                       if item["routine_key"] == "daily_quest")
        daily_b = next(item for item in profile_b["routines"]
                       if item["routine_key"] == "daily_quest")
        self.assertTrue(daily_a["enabled"])  # legacy selection preserved
        self.assertEqual(daily_a["cooldown_hours"], 12)
        self.assertTrue(daily_a["sub_options"]["claim_gold_only"])
        self.assertTrue(daily_a["sub_options"]["claim_milestone_chests"])
        # One universal verified badge per routine, not per-profile:
        # the same badge object renders in every profile matrix.
        self.assertEqual(daily_a["dev_verified"], daily_b["dev_verified"])


class CombinedDailyQuestFlowTests(unittest.TestCase):
    def test_go_plus_milestone_chest_plus_gold_claim_one_run(self):
        executor = make_executor()
        executor._capture_inspection = Mock(
            return_value=dq_page("dq-1", milestone=True, gold=True))
        taps = []
        claim_taps = {"count": 0}

        def tap_verified(_id, _label, _adb, _serial, inspection, region_,
                         taps_, *_a, **_k):
            taps.append(region_["label"])
            taps_.append({"label": region_["label"]})
            if region_["label"] == "Claim":
                claim_taps["count"] += 1
                if claim_taps["count"] == 1:
                    # 30 pt milestone chest claimed; gold Claim remains.
                    return dq_page("dq-2", gold=True)
                return dq_page("dq-3")
            if region_["label"] == "Go":
                return frame("Alliance Help All", "alliance",
                             [region("Alliance"),
                              region("Back", top=1750)], "alliance-1")
            if region_["label"] == "Back":
                if inspection["fingerprint"] == "alliance-1":
                    return frame(
                        "Quests Daily Quest Advanced Quest Reward",
                        "quest_menu",
                        [region("Daily Quest", left=80, top=220),
                         region("Advanced Quest", left=420, top=220,
                                width=260)], "quests-2")
                return frame("Queen Power Mail Alliance Quests Bag More",
                             "nest_overview",
                             [region("Quests", left=700, top=1750)],
                             "nest-final")
            if region_["label"] == "Daily Quest":
                return dq_page("dq-4", go=False, completed=True)
            raise AssertionError(region_["label"])

        executor._tap_verified_region = tap_verified
        with patch("app.template_matcher.button_is_gold_active",
                   return_value=True):
            result = run_daily_quest(executor)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["milestones_claimed"], [30])
        self.assertEqual(result["gold_claims"], 1)
        self.assertEqual(result["visited_tasks"], ["help_ally"])
        self.assertIn("milestone:30", result["outcome_evidence"])
        self.assertIn("gold_claims:1", result["outcome_evidence"])
        self.assertIn("visited:help_ally", result["outcome_evidence"])
        self.assertEqual(taps[:3], ["Claim", "Claim", "Go"])

    def test_locked_chest_and_grey_claim_are_never_tapped(self):
        executor = make_executor()
        page = dq_page("dq-locked", go=False, completed=True)
        # Locked 30 pt chest (label only, no Claim) + a grey Claim.
        page["regions"] += [region("30 pts", left=760, top=300, width=140),
                            region("Claim", left=850, top=700, width=150)]
        page["text"] += " 30 pts Claim"
        executor._capture_inspection = Mock(return_value=page)
        executor._safe_swipe_page = Mock(return_value=None)
        taps = []

        def tap_verified(_id, _label, _adb, _serial, inspection, region_,
                         taps_, *_a, **_k):
            taps.append(region_["label"])
            return frame("Queen Power Mail Alliance Quests Bag More",
                         "nest_overview",
                         [region("Quests", left=700, top=1750)],
                         "nest-final")

        executor._tap_verified_region = tap_verified
        with patch("app.template_matcher.button_is_gold_active",
                   return_value=False):
            result = run_daily_quest(executor)
        self.assertTrue(result["success"], result)
        self.assertTrue(result["already_done"], result)
        self.assertEqual(result["milestones_claimed"], [])
        self.assertEqual(result["gold_claims"], 0)
        self.assertNotIn("Claim", taps)


    def test_locked_claim_options_off_never_tap_milestone_or_gold(self):
        # Locked options gate EVERY pass, including the pre-scroll
        # milestone pass: an unlocked 30 pt Claim sits on the page but
        # both claim options are off, so zero Claim taps.
        executor = make_executor()
        page = dq_page("dq-options-off", milestone=True, gold=True,
                       go=False, completed=True)
        executor._capture_inspection = Mock(return_value=page)
        executor._safe_swipe_page = Mock(return_value=None)
        taps = []

        def tap_verified(_id, _label, _adb, _serial, inspection, region_,
                         taps_, *_a, **_k):
            taps.append(region_["label"])
            return frame("Queen Power Mail Alliance Quests Bag More",
                         "nest_overview",
                         [region("Quests", left=700, top=1750)],
                         "nest-final")

        executor._tap_verified_region = tap_verified
        with patch("app.template_matcher.button_is_gold_active",
                   return_value=True):
            result = run_daily_quest(
                executor, claim_gold_only=False,
                claim_milestone_chests=False)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["milestones_claimed"], [])
        self.assertEqual(result["gold_claims"], 0)
        self.assertNotIn("Claim", taps)



    def test_terminal_verdict_label_for_daily_quest(self):
        # #278 verdict watchdog: every Daily Quest run ends with one
        # terminal verdict carrying its named label.
        from app.run_verdict import build_verdict, verdict_line
        ok = build_verdict(run_id="r1", routine_key="daily_quest",
                           instance_id="slot-1", outcome="success",
                           label="ok", duration_ms=42000,
                           result={"tap_count": 3, "claims": 1,
                                   "timing": {"first_action_ms": 600,
                                              "total_ms": 42000,
                                              "steps": [{"name": "tap:Quests",
                                                         "kind": "tap",
                                                         "duration_ms": 700}]}})
        self.assertEqual(ok["verdict"], "pass")
        self.assertEqual(ok["routine_key"], "daily_quest")
        self.assertIn("VERDICT PASS [ok] daily_quest", verdict_line(ok))
        bad = build_verdict(
            run_id="r2", routine_key="daily_quest", instance_id="slot-1",
            outcome="failure", label="daily_quest_outcome_unverified",
            duration_ms=9000, result={})
        self.assertEqual(bad["verdict"], "fail")
        self.assertEqual(bad["label"], "daily_quest_outcome_unverified")
        self.assertEqual(bad["streak_after"], 0)



if __name__ == "__main__":
    unittest.main()
