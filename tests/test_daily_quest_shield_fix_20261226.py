"""Daily Quest + Shield fix (Beard of Oz 0/4, 2026-12-25).

Manual capture ground truth: Daily Quest destination proven but all
14 subtasks skipped (live row copy differs from aliases, OCR splits
rows, ~4-row/450ms swipe skips rows and fast swipes do not scroll),
stranded on the Quest page with HUD recovery unverified; Shield
safely refused the unknown stranded screen with zero taps.  Locked
Odyssey, shop-purchase rows, Buy Box and gold Claim rows park.
"""
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from app.auto_explorer import (
    DAILY_QUEST_MAX_SCROLLS, DAILY_QUEST_SWIPE_DURATION_MS,
    daily_quest_go_region, daily_quest_row_seen, daily_quest_swipe,
)
from app.gameplay_suite import execute_shield_inventory
from app.routine_isolation import ACTION_BACK, ACTION_WAIT, classify_recovery
from app.runtime_worker import DirectADBExecutor


def region(label, left=80, top=500, width=300, height=44, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def frame(text, scene, regions=(), fingerprint="fp", size=(900, 1600)):
    return {
        "text": text, "regions": list(regions),
        "image": Image.new("RGB", size, (20, 20, 20)),
        "vision_intelligence_v4": {"scene": scene, "confidence": 0.92},
        "fingerprint": fingerprint,
    }


def hud_frame(fingerprint="hud"):
    return frame(
        "Queen Power Quests Bag Mail Alliance More", "nest_overview",
        [region("Quests", left=320, top=1500, width=110),
         region("Bag", left=470, top=1500, width=90),
         region("Mail", left=580, top=1500, width=90),
         region("Alliance", left=680, top=1500, width=120),
         region("More", left=810, top=1500, width=80)],
        fingerprint)


def quest_page(fingerprint="dq"):
    return frame(
        "Main Quest Daily Quest Alliance Quest Daily Quest Pts 0 "
        "Help Ally 10x Go", "daily_quest",
        [region("Daily Quest", left=360, top=100, width=200),
         region("Help Ally 10x", left=80, top=500, width=320),
         region("Go", left=730, top=500, width=90)],
        fingerprint)


class DailyQuestGoSelectionTests(unittest.TestCase):
    def go(self, task_key, regions):
        return daily_quest_go_region(900, 1600, regions, task_key)

    def test_capture_row_copy_and_split_ocr_regions_match(self):
        cases = [
            ("worship_personal_cp_rank",
             [region("Worship 1x", width=200),
              region("Personal CP Rank", left=290, width=280),
              region("(0/1)", left=580, width=80)]),
            ("boost_resource_output",
             [region("Boost resource", width=240),
              region("output 1x", left=330, width=160)]),
            ("upgrade_gear_gene_cell", [region("Upgrade Gear")]),
            ("upgrade_gear_gene_cell", [region("Upgrade Cell")]),
            ("challenge_adventure", [region("Challenge Adventure 1x")]),
            ("donate_alliance_tech", [region("Donate alliance tech 10x")]),
        ]
        for task_key, row in cases:
            go = region("Go", left=730, width=90, confidence=55)
            self.assertIs(self.go(task_key, row + [go]), go, task_key)

    def test_locked_purchase_buybox_and_claim_rows_never_selected(self):
        go = region("Go", left=730, width=90)
        self.assertIsNone(self.go("odyssey", [
            region("Odyssey x10"), region("Lv.31 Queen required",
                                          top=540, width=320), go]))
        # Row-veto geometry: locked copy on the Go row itself.
        self.assertIsNone(self.go("odyssey", [
            region("Odyssey x10 Lv.31 Queen required", width=560), go]))
        self.assertIsNone(self.go("mantis_shop_free_token_items", [
            region("Mantis Shop purchase", width=420), go]))
        self.assertIsNone(self.go("alliance_shop_free_token_items", [
            region("Alliance Shop purchase", width=440), go]))
        self.assertIsNone(self.go("get_supplies", [
            region("Buy box x1 Get supplies 5x", width=520), go]))
        # Gold Claim row: no Go control exists to select.
        self.assertIsNone(self.go("help_ally", [
            region("Help Ally 10x"),
            region("Claim", left=730, width=110)]))
        self.assertTrue(daily_quest_row_seen(
            900, 1600, [region("Mantis Shop purchase", width=420)],
            "mantis_shop_free_token_items"))

    def test_slow_scroll_is_at_most_two_rows(self):
        points = daily_quest_swipe(900, 1600, [])
        self.assertIsNotNone(points)
        _x1, y1, _x2, y2 = points
        self.assertLessEqual(y1 - y2, 1600 * 0.25)
        self.assertEqual(DAILY_QUEST_SWIPE_DURATION_MS, 700)
        self.assertGreaterEqual(DAILY_QUEST_MAX_SCROLLS, 20)


class QuestPageRecoveryTests(unittest.TestCase):
    def test_quest_page_proven_by_ocr_recovers_with_back(self):
        decision = classify_recovery(quest_page())
        self.assertEqual(decision["screen"], "known_quest_menu")
        self.assertEqual(decision["action"], ACTION_BACK)

    def test_daily_quest_copy_alone_is_unknown_zero_taps(self):
        decision = classify_recovery(frame(
            "Daily Quest Special Offer", "unknown",
            [region("Daily Quest")]))
        self.assertEqual(decision["action"], ACTION_WAIT)

    def test_daily_return_to_hud_backs_from_proven_quest_page(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._best_region = Mock(return_value=None)
        executor._daily_quest_android_back = Mock(
            return_value=hud_frame("hud-after"))
        taps = []
        _frame, returned = executor._daily_quest_return_to_hud(
            "slot-1", "adb", "serial", quest_page(), taps)
        self.assertTrue(returned)
        executor._daily_quest_android_back.assert_called_once()

    def test_daily_return_unknown_screen_zero_taps(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._best_region = Mock(return_value=None)
        executor._daily_quest_android_back = Mock(
            side_effect=AssertionError("never Back an unknown screen"))
        executor._tap_verified_region = Mock(
            side_effect=AssertionError("zero taps on unknown"))
        _frame, returned = executor._daily_quest_return_to_hud(
            "slot-1", "adb", "serial",
            frame("???", "unknown", []), [])
        self.assertFalse(returned)


class ShieldTests(unittest.TestCase):
    def make_executor(self, frames_by_label, start):
        executor = Mock()
        executor._capture_inspection = Mock(return_value=start)
        executor._best_region = Mock(side_effect=lambda inspection, labels:
            next((r for r in inspection["regions"]
                  if r["label"] in labels), None))
        taps = []

        def tap_verified(_id, _label, _adb, _serial, _inspection,
                         region_, taps_, *_a, **_k):
            taps.append(region_["label"])
            taps_.append({"label": region_["label"]})
            return frames_by_label[region_["label"]]

        executor._tap_verified_region = tap_verified
        executor._find_same_row_action = Mock(
            return_value=region("Use", left=700, top=900, width=110))
        executor._routine_isolation_recover = Mock(
            return_value={"recovered": True})
        return executor, taps

    def test_unshielded_verified_hud_bag_war_use_outcome_no_spend(self):
        bag = frame("Bag War Misc", "bag",
                    [region("War", left=240, top=220, width=100)], "bag")
        war = frame("8-Hour Peace Shield x17 Use", "bag",
                    [region("8-Hour Peace Shield x17", top=900, width=420),
                     region("Use", left=700, top=900, width=110)], "war")
        war["image"] = Image.new("RGB", (900, 1600), (0, 200, 0))
        after = frame("8-Hour Peace Shield x16 Shield activated", "bag",
                      [], "after")
        executor, taps = self.make_executor(
            {"Bag": bag, "War": war, "Use": after}, hud_frame())
        with patch("app.gameplay_suite.record_execution_log"):
            result = execute_shield_inventory(
                executor, {"id": "slot-1"}, {"auto_shield": True},
                "adb", "serial", None, lambda _text: False)
        self.assertTrue(result["success"], result)
        self.assertEqual(taps, ["Bag", "War", "Use"])
        self.assertEqual(result["diamond_spend"], 0)
        self.assertIn("owned_shield_count_decreased",
                      result["outcome_evidence"])
        self.assertTrue(result["returned_to_nest"])
        self.assertEqual(result["shield_seconds_before"], 0)
        self.assertIn("shield_seconds_after", result)
        self.assertEqual(result["owned_shield_count_before"], 17)
        self.assertEqual(result["owned_shield_count_after"], 16)

    def test_stranded_quest_screen_refused_zero_taps(self):
        executor, taps = self.make_executor({}, quest_page())
        with patch("app.gameplay_suite.record_execution_log"):
            with self.assertRaises(RuntimeError) as caught:
                execute_shield_inventory(
                    executor, {"id": "slot-1"}, {"auto_shield": True},
                    "adb", "serial", None, lambda _text: False)
        self.assertIn("shield_hud_unverified", str(caught.exception))
        self.assertEqual(taps, [])

    def test_outcome_unverified_never_taps_use_twice(self):
        bag = frame("Bag War Misc", "bag",
                    [region("War", left=240, top=220, width=100)], "bag")
        war = frame("8-Hour Peace Shield x17 Use", "bag",
                    [region("8-Hour Peace Shield x17", top=900, width=420),
                     region("Use", left=700, top=900, width=110)], "war")
        war["image"] = Image.new("RGB", (900, 1600), (0, 200, 0))
        after = frame("8-Hour Peace Shield x17 Use", "bag", [], "after")
        executor, taps = self.make_executor(
            {"Bag": bag, "War": war, "Use": after}, hud_frame())
        executor._capture_inspection = Mock(
            side_effect=[hud_frame(), after])
        with patch("app.gameplay_suite.record_execution_log"):
            with self.assertRaises(RuntimeError) as caught:
                execute_shield_inventory(
                    executor, {"id": "slot-1"}, {"auto_shield": True},
                    "adb", "serial", None, lambda _text: False)
        self.assertIn("shield_outcome_unverified", str(caught.exception))
        self.assertEqual(taps.count("Use"), 1)


if __name__ == "__main__":
    unittest.main()
