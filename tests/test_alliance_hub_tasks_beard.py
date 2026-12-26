"""Alliance Hub + Alliance Tasks proof regressions (Beard).

Oz proof 0/4, 2026-12-25: Alliance Hub tapped Alliance, expected
alliance, observed nest_overview, recovered HUD, no retry; the hub
also read as Member Log because "Member Log" is a hub tile. Alliance
Tasks ran the generic OODA loop, repeated the still-gold Help All
tap to the 12-step limit in 125.7s, and never donated. Manual
capture (beard-direct steps 09-17) ground truth: hub tiles incl.
"Gift Level: N" + Member Log, Alliance Help -> Speed Help -> Help
All (stays gold under "no pending help requests"), Alliance Tech
tree with HOT node -> detail modal, green diamond Donate LEFT /
gold resource Donate RIGHT, "Donation Attempts: 20/20" remaining.
"""
import inspect
import unittest

from PIL import Image

from app.agent_loop import goal_for, run_ooda
from app.auto_explorer import (
    alliance_help_outcome,
    alliance_hub_proof,
    alliance_tech_already_done,
    alliance_tech_attempts,
    alliance_tech_donate_region,
    alliance_tech_donation_outcome,
    alliance_tech_screen_proof,
)
from app.routine_isolation import classify_recovery


def _r(label, left=100, top=100, width=220, height=50, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def _frame(regions, scene="alliance", text=None):
    label_text = " ".join(r["label"] for r in regions)
    return {
        "image": Image.new("RGB", (900, 1600), (10, 10, 10)),
        "regions": regions,
        "text": text if text is not None else label_text,
        "fingerprint": label_text + scene,
        "vision_intelligence_v4": {"scene": scene, "confidence": 0.9},
        "vision_intelligence": {
            "screen_state": scene, "screen_confidence": 0.9,
            "blocked": False, "ambiguous": False,
            "overlay": {"blocked": False}},
    }


HUD = lambda: _frame(  # noqa: E731
    [_r("Queen", 400, 800), _r("Quests", 300, 1520),
     _r("Bag", 450, 1520), _r("Mail", 580, 1520),
     _r("Alliance", 680, 1520, 120), _r("More", 810, 1520, 80)],
    scene="nest_overview")
HUB = lambda: _frame([  # noqa: E731
    _r("Alliance", 380, 20), _r("Alliance Territory", 60, 650),
    _r("Gift Level: 1", 500, 650), _r("26", 850, 620, 40, 40),
    _r("Alliance War", 60, 770), _r("Alliance Tech", 500, 770),
    _r("Alliance Treasury", 60, 890), _r("Rank", 500, 890),
    _r("Alliance Event", 60, 1010), _r("Alliance Member", 500, 1010),
    _r("Applications", 60, 1130), _r("Member Log", 500, 1130),
    _r("Alliance Shop", 60, 1490), _r("Alliance Mail", 300, 1490),
    _r("Alliance Help", 540, 1490), _r("Options", 760, 1490)])
GIFT = lambda: _frame([  # noqa: E731
    _r("Alliance Gift", 350, 20), _r("Delete All", 300, 1500),
    _r("Claim All", 600, 1500)])
GIFT_CLAIMED = lambda: _frame([  # noqa: E731
    _r("Alliance Gift", 350, 20), _r("Delete All", 300, 1500)],
    text="Alliance Gift Rewards claimed Delete All")
HELP_LIST = lambda: _frame([  # noqa: E731
    _r("Alliance Help", 350, 20), _r("Speed Help", 380, 160)])
SPEED_HELP = lambda: _frame([  # noqa: E731
    _r("Speed Help", 350, 20), _r("Daily Alliance Points", 200, 200),
    _r("Help All", 380, 1500)])
HELP_DONE = lambda: _frame(  # noqa: E731
    [_r("Speed Help", 350, 20), _r("Help All", 380, 1500)],
    text="Speed Help You successfully provided help. "
         "There are no pending help requests. Help All")
TECH_TREE = lambda: _frame([  # noqa: E731
    _r("Alliance Tech", 350, 20), _r("Today's Donation: 0", 100, 130),
    _r("Civil", 100, 220), _r("War", 400, 220),
    _r("Alliance Skill", 650, 220), _r("HOT", 420, 480, 90),
    _r("Alliance Expansion", 360, 580)])
DETAIL = lambda attempts: _frame(  # noqa: E731
    [_r("Alliance Tech", 350, 20), _r("Alliance Expansion", 300, 500),
     _r("Donate to get", 380, 760),
     _r(f"Donation Attempts: {attempts}/20", 460, 880, 320),
     _r("10", 230, 920, 60), _r("Donate", 160, 960, 200),
     _r("5,000", 620, 920, 90), _r("Donate", 540, 960, 200)],
    text=f"Alliance Tech Alliance Expansion Donate to get "
         f"Donation Attempts: {attempts}/20 10 Donate 5,000 Donate")
MEMBER_LOG = lambda: _frame(  # noqa: E731
    [_r("Member Log", 380, 20), _r("No Logs", 400, 700)],
    scene="unknown")


class _Harness:
    """DirectADBExecutor alliance path with scripted frames/taps."""

    def __init__(self, frames, tap_failures=()):
        from app.runtime_worker import DirectADBExecutor
        self.executor = DirectADBExecutor.__new__(DirectADBExecutor)
        self.frames = list(frames)
        self.taps = []
        self.tap_failures = list(tap_failures)
        ex = self.executor
        ex._capture_inspection = lambda *a, **k: self.frames.pop(0)

        def best(inspection, labels):
            for label in labels:
                for region in inspection["regions"]:
                    if region["label"] == label:
                        return region
            return None
        ex._best_region = best

        def tap(instance_id, routine, adb_path, adb_serial, inspection,
                region, taps, stop_event=None, **kwargs):
            self.taps.append((region["label"], region.get("left")))
            taps.append({"label": region["label"]})
            if self.tap_failures:
                raise RuntimeError(self.tap_failures.pop(0))
            return self.frames.pop(0)
        ex._tap_verified_region = tap
        ex._navigate_sequence = lambda *a, **k: self.frames.pop(0)
        ex._routine_isolation_recover = lambda *a, **k: {"recovered": True}

        def back(instance_id, routine, adb_path, adb_serial, taps,
                 stop_event=None):
            self.taps.append(("Android Back", None))
            taps.append({"label": "Android Back"})
            return self.frames.pop(0)
        ex._alliance_android_back = back

    def run(self, routine_key, options=None):
        return self.executor._execute_alliance_hub(
            {"routine_key": routine_key}, {"id": "1"}, options or {},
            None, "adb", "serial")


class HelperProofTests(unittest.TestCase):
    def test_hub_with_member_log_tile_is_hub_not_member_login(self):
        hub = HUB()
        self.assertTrue(alliance_hub_proof(
            hub["text"], hub["regions"])["proven"])
        self.assertNotEqual(
            classify_recovery(hub)["screen"], "alliance_member_login")
        self.assertEqual(
            classify_recovery(MEMBER_LOG())["screen"],
            "alliance_member_login")

    def test_tech_tree_and_detail_proof_hub_tile_alone_never(self):
        tree = TECH_TREE()
        self.assertTrue(alliance_tech_screen_proof(
            tree["text"], tree["regions"])["proven"])
        detail = DETAIL(20)
        self.assertTrue(alliance_tech_screen_proof(
            detail["text"], detail["regions"])["proven"])
        hub = HUB()
        self.assertFalse(alliance_tech_screen_proof(
            hub["text"], hub["regions"])["proven"])

    def test_attempts_remaining_is_not_already_done(self):
        self.assertEqual(alliance_tech_attempts(
            "Donation Attempts: 20/20"), (20, 20))
        self.assertFalse(alliance_tech_already_done(
            "Donation Attempts: 20/20 Donate"))
        self.assertTrue(alliance_tech_already_done(
            "Donation Attempts: 0/20 Donate"))
        self.assertTrue(alliance_tech_already_done("Contribution 7/7"))

    def test_donation_outcome_attempts_decrease(self):
        outcome = alliance_tech_donation_outcome(
            "Donation Attempts: 20/20",
            "Donation Attempts: 19/20", DETAIL(19)["regions"])
        self.assertTrue(outcome["proven"])
        self.assertFalse(alliance_tech_donation_outcome(
            "Donation Attempts: 20/20",
            "Donation Attempts: 20/20", DETAIL(20)["regions"])["proven"])

    def test_paired_donate_picks_gold_right_never_diamond_left(self):
        region = alliance_tech_donate_region(DETAIL(20)["regions"])
        self.assertIsNotNone(region)
        self.assertEqual(region["left"], 540)
        # Diamond marker column-aligned with the left control.
        marked = DETAIL(20)["regions"] + [_r("💎", 220, 900, 40, 40)]
        self.assertEqual(
            alliance_tech_donate_region(marked)["left"], 540)
        # Lone Donate beside a diamond marker fails closed.
        lone = [_r("Donate", 160, 960, 200), _r("💎 10", 220, 960, 80)]
        self.assertIsNone(alliance_tech_donate_region(lone))

    def test_help_outcome_nothing_pending(self):
        outcome = alliance_help_outcome(HELP_DONE()["text"])
        self.assertTrue(outcome["proven"])
        self.assertTrue(outcome["nothing_pending"])


class ExecutorPathTests(unittest.TestCase):
    def test_alliance_hub_gift_claim_all_and_help_once(self):
        harness = _Harness([
            HUD(), HUB(), GIFT(), GIFT_CLAIMED(), HUB(),
            HELP_LIST(), SPEED_HELP(), HELP_DONE(), HUB(), HUD()])
        result = harness.run("alliance_hub")
        self.assertTrue(result["verified"])
        self.assertEqual(result["gift_level_claims"], 1)
        self.assertTrue(result["gift_outcome_evidence"])
        self.assertTrue(result["help_proven"])
        self.assertTrue(result["help_all_sent"])
        labels = [label for label, _ in harness.taps]
        self.assertEqual(labels.count("Help All"), 1)
        self.assertNotIn("Delete All", labels)
        self.assertIn("Claim All", labels)

    def test_alliance_tasks_help_once_then_tech_donations(self):
        harness = _Harness([
            HUD(), HUB(), SPEED_HELP(), HELP_DONE(), HUB(),
            TECH_TREE(), DETAIL(2), DETAIL(1), DETAIL(0),
            TECH_TREE(), HUB(), HUD()])
        result = harness.run("alliance_tasks", {"max_donations": 5})
        self.assertTrue(result["verified"])
        self.assertEqual(result["tech_donations"], 2)
        labels = [label for label, _ in harness.taps]
        self.assertEqual(labels.count("Help All"), 1)
        donate_lefts = [left for label, left in harness.taps
                        if label == "Donate"]
        self.assertEqual(donate_lefts, [540, 540])

    def test_entry_missed_tap_on_hud_retries_once(self):
        hub = HUB()
        hub["regions"] = [r for r in hub["regions"]
                          if r["label"] != "26"]
        hub["text"] = " ".join(r["label"] for r in hub["regions"])
        harness = _Harness(
            [HUD(), HUD(), hub, SPEED_HELP(), HELP_DONE(), HUB(), HUD()],
            tap_failures=[
                "Vision Intelligence 4.0: unexpected destination scene "
                "after Alliance; expected=alliance, "
                "actual=nest_overview."])
        result = harness.run(
            "alliance_hub", {"claim_gift_level_red_dot_only": True})
        self.assertTrue(result["verified"])
        self.assertEqual(result["gift_level_claims"], 0)
        labels = [label for label, _ in harness.taps]
        self.assertEqual(labels.count("Alliance"), 2)
        self.assertEqual(labels.count("Help All"), 1)

    def test_member_log_landing_recovers_and_retries(self):
        harness = _Harness([
            MEMBER_LOG(), HUD(), HUB(), SPEED_HELP(), HELP_DONE(),
            HUB(), TECH_TREE(), DETAIL(1), DETAIL(0),
            TECH_TREE(), HUB(), HUD()])
        result = harness.run("alliance_tasks", {"max_donations": 3})
        self.assertTrue(result["verified"])
        self.assertEqual(result["tech_donations"], 1)

    def test_gift_claim_is_exact_claim_all_no_universal_fallback(self):
        # "Claim" in the label tuple arms _best_region's universal
        # gold-button fallback, which could tap Delete All. The gift
        # claim must ask for exact "Claim All" and nothing else.
        from app.runtime_worker import DirectADBExecutor
        source = inspect.getsource(
            DirectADBExecutor._alliance_gift_claim)
        self.assertIn('_best_region(inspection, ("Claim All",))', source)
        self.assertNotIn('"Claim All", "Claim"', source)

    def test_tasks_dispatch_is_dedicated_not_ooda(self):
        from app.runtime_worker import DirectADBExecutor
        source = inspect.getsource(DirectADBExecutor._execute_unwrapped)
        ooda_block = source.split("_execute_ooda_goal")[0].rsplit(
            "if routine_key in", 1)[-1]
        self.assertNotIn("alliance_tasks", ooda_block)
        self.assertIn(
            'if routine_key in {"alliance_hub", "alliance_tasks"}:',
            source)


class OodaHelpAllRepeatTests(unittest.TestCase):
    def test_help_all_never_repeats_when_nothing_pending(self):
        frames = [
            {"text": "Alliance Help Speed Help Help All",
             "scene": "alliance", "fingerprint": "a",
             "regions": [_r("Help All", 380, 1500)]},
            {"text": "Alliance Help no pending help requests Help All",
             "scene": "alliance", "fingerprint": "b",
             "regions": [_r("Help All", 380, 1500)]},
        ]
        state = {"index": 0, "taps": []}

        def observe():
            return frames[min(state["index"], len(frames) - 1)]

        def act(current, candidate):
            state["taps"].append(candidate.get("label"))
            state["index"] += 1
            return observe()

        def back(current, candidate):
            return {"text": "Queen Quests Bag Mail Alliance More",
                    "scene": "nest_overview", "fingerprint": "hud",
                    "regions": [_r("Alliance", 680, 1520),
                                _r("Quests", 300, 1520),
                                _r("Mail", 580, 1520),
                                _r("Bag", 450, 1520)]}

        result = run_ooda(
            goal_for("alliance_tasks"), observe=observe, act=act,
            scroll=lambda current: None, back=back)
        self.assertEqual(state["taps"].count("Help All"), 1)
        self.assertNotEqual(result.reason, "step_limit_reached")


if __name__ == "__main__":
    unittest.main()
