"""Tech-audit wiring execution-path tests (destination proof + Teach + X-Ray).

The six 2026-12-24 bundle failures must not report SUCCESS through the
real routine paths (agent_loop.run_ooda, deep_tally, gameplay/runtime tap
filters), not only through evaluate_routine directly.  Not live proof:
Antonio's PC run is the verdict.
"""
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.agent_loop import goal_for, rank_candidates, run_ooda
from app.deep_tally import DeepTallyStateMachine
from app.destination_proof import prove_deep_scan_speed

ROOT = Path(__file__).resolve().parents[1]


def region(label, x, y, **extra):
    return {"label": label, "left": x, "top": y, "width": 60, "height": 40,
            "confidence": 96, **extra}


NEST = {"text": "Nest Quests Specialized Ant Queen More", "fingerprint": "n",
        "scene": "nest_overview", "screen_state": "nest_hud",
        "regions": [region("Quests", 100, 900),
                    region("Specialized Ant", 200, 900),
                    region("Queen", 300, 400), region("More", 500, 900)]}


def run_frames(goal_key, frames, **kwargs):
    state = {"frame": frames[0]}
    queue = list(frames[1:])

    def advance(_before, _candidate):
        if queue:
            state["frame"] = queue.pop(0)
        return state["frame"]

    return run_ooda(goal_for(goal_key), observe=lambda: state["frame"],
                    act=advance, scroll=lambda _f: None, back=advance,
                    **kwargs)


class SixFixturesThroughRealPathsTests(unittest.TestCase):
    def test_1_alliance_single_tab_not_success(self):
        alliance = {"text": "Alliance", "fingerprint": "a",
                    "regions": [region("Alliance", 300, 10),
                                region("X", 500, 10)]}
        result = run_frames("alliance_tasks", [alliance, NEST])
        self.assertFalse(result.success)
        self.assertEqual(result.reason,
                         "destination_proof:destination_not_proven")

    def test_2_deep_scan_speed_title_only_not_success(self):
        self.assertFalse(prove_deep_scan_speed(
            {"text": "Speed", "regions": [region("Speed", 600, 100)]})["proven"])
        # Through the state machine: tally frame with only a Speed title.
        def nest_frame():
            regions = [region("Queen", 60, 1500), region("Quests", 270, 1500),
                       region("Bag", 500, 1500), region("Mail", 680, 1500)]
            return {"text": "Queen Quests Bag Mail Food Leaf",
                    "image": SimpleNamespace(width=900, height=1600),
                    "scene": "unknown", "regions": regions}

        def tally(text):
            return {"text": text,
                    "image": SimpleNamespace(width=900, height=1600),
                    "scene": "unknown",
                    "regions": [region("Resource", 270, 240),
                                region("Speed", 630, 240)]}

        bag = {"text": "Bag", "image": SimpleNamespace(width=900, height=1600),
               "scene": "unknown", "regions": [region("Bag", 450, 60)]}
        frames = iter([nest_frame(), bag,
                       tally("Resource and Speed Tally Item Quantity"),
                       tally("Resource and Speed Tally Speed"),
                       tally("Resource and Speed Tally Speed")])
        with self.assertRaisesRegex(RuntimeError, "deep_scan_speed_not_proven"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: None,
                                  sleep=lambda _: None).run()

    def test_3_mail_drawer_exit_not_success(self):
        mail = {"text": "Mail System Mail Claimed", "fingerprint": "m",
                "regions": [region("Mail", 300, 10),
                            region("System Mail", 300, 60),
                            region("X", 500, 10)]}
        drawer = {"text": "Manage Characters Construction Settings",
                  "fingerprint": "d",
                  "regions": [region("Manage Characters", 300, 10)]}
        result = run_frames("base_rewards", [mail, drawer, drawer, drawer])
        self.assertFalse(result.success)

    def test_4_badge_and_train_now_never_tapped(self):
        observation = {"text": "Mail System Mail", "width": 900,
                       "height": 1600, "regions": [
                           region("Claim", 300, 100,
                                  source="notification_badge"),
                           region("Train Now", 300, 200),
                           region("Commander", 30, 30)]}
        ranked = rank_candidates(observation, goal_for("base_rewards"), set())
        self.assertEqual(ranked, [])
        # Step-limit exhaustion is failure even back on the nest.
        frames = [{"text": "Mail System Mail Claim", "fingerprint": str(i),
                   "regions": [region("Claim", 300 + i, 100)]}
                  for i in range(20)]
        it = iter(frames)
        result = run_ooda(goal_for("base_rewards"),
                          observe=lambda: next(it),
                          act=lambda _b, _c: next(it),
                          scroll=lambda _f: None,
                          back=lambda _b, _c: next(it))
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "step_limit_reached")

    def test_5_snail_peanut_daisy_noop_on_nest_not_success(self):
        for routine in ("snail", "peanut", "daisy"):
            with self.subTest(routine=routine):
                result = run_frames(routine, [dict(NEST)])
                self.assertFalse(result.success)

    def test_6_building_upgrade_commander_loop_not_success(self):
        commander = {"text": "Commander Info Talent Achievement",
                     "fingerprint": "c",
                     "regions": [region("Commander Info", 300, 10),
                                 region("Talent", 300, 60)]}
        result = run_frames("building_upgrade",
                            [commander, commander, commander])
        self.assertFalse(result.success)


class ProvenSuccessTests(unittest.TestCase):
    def test_mail_claim_proven_success_and_verified_noop(self):
        mail = {"text": "Mail System Mail Reports", "fingerprint": "m1",
                "regions": [region("Mail", 300, 10),
                            region("System Mail", 300, 60),
                            region("Claim", 300, 110)]}
        claimed = {"text": "Mail System Mail Claimed", "fingerprint": "m2",
                   "regions": [region("X", 500, 10)]}
        result = run_frames("base_rewards", [mail, claimed, NEST])
        self.assertTrue(result.success, result)
        self.assertTrue(result.destination_proof["success"])

        empty = {"text": "Mail System Mail No Unread", "fingerprint": "m3",
                 "regions": [region("Mail", 300, 10),
                             region("System Mail", 300, 60),
                             region("X", 500, 10)]}
        noop = run_frames("base_rewards", [empty, NEST])
        self.assertTrue(noop.success, noop)
        self.assertEqual(noop.destination_proof["code"], "verified_noop")

    def test_shield_target_always_passes_filter(self):
        from app.gameplay_suite import _filtered_region

        shield = {"label": "Shield", "x_pct": 0.5, "y_pct": 0.5}
        self.assertIs(_filtered_region("Shield", shield), shield)
        with self.assertRaisesRegex(RuntimeError, "destination_proof refused"):
            _filtered_region("Train Ants", {"label": "Train Now"})
        with self.assertRaisesRegex(RuntimeError, "destination_proof refused"):
            _filtered_region("Base Rewards",
                             {"label": "Claim", "source": "notification_badge"})

    def test_runtime_tap_filter_refuses_train_now_before_tap(self):
        from app.runtime_worker import DirectADBExecutor

        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        with self.assertRaisesRegex(RuntimeError, "destination_proof refused"):
            executor._tap_verified_region(
                "inst", "Train Ants", "adb", "serial", {"text": ""},
                {"label": "Train Now"}, [])
        # Shield passes the destination filter (fails later, not here).
        with self.assertRaises(Exception) as ctx:
            executor._tap_verified_region(
                "inst", "Shield", "adb", "serial", {"text": ""},
                {"label": "Shield", "x_pct": 0.5, "y_pct": 0.5}, [])
        self.assertNotIn("destination_proof refused", str(ctx.exception))


class TeachAdvisoryNavigationTests(unittest.TestCase):
    ADVISORY = {"candidates": [{"label": "Claim", "x_pct": 0.5, "y_pct": 0.8,
                                "advisory_only": True,
                                "tap_authority": False}],
                "advisory_only": True, "tap_authority": False}

    def test_teach_boost_reorders_only_corroborated_candidates(self):
        observation = {"text": "Mail", "regions": [
            region("Free", 300, 100), region("Claim", 300, 200)]}
        plain = rank_candidates(observation, goal_for("base_rewards"), set())
        boosted = rank_candidates(observation, goal_for("base_rewards"),
                                  set(), teach_advisory=self.ADVISORY)
        self.assertEqual([c["label"] for c in boosted][0], "Claim")
        self.assertGreater(boosted[0]["_score"],
                           [c for c in plain if c["label"] == "Claim"][0]["_score"])
        # Advisory alone creates no candidate on an empty frame.
        self.assertEqual(rank_candidates(
            {"text": "Mail", "regions": []}, goal_for("base_rewards"),
            set(), teach_advisory=self.ADVISORY), [])

    def test_run_ooda_queries_teach_advisory(self):
        calls = []

        def teach_query(label, ocr_labels):
            calls.append((label, ocr_labels))
            return self.ADVISORY

        mail = {"text": "Mail System Mail No Unread", "fingerprint": "m",
                "regions": [region("Mail", 300, 10),
                            region("System Mail", 300, 60),
                            region("X", 500, 10)]}
        result = run_frames("base_rewards", [mail, NEST],
                            teach_query=teach_query)
        self.assertTrue(calls)
        self.assertFalse(result.teach_advisory["tap_authority"])

    def test_gameplay_navigation_miss_hints_without_blind_tap(self):
        from app import gameplay_suite

        taps = []
        executor = SimpleNamespace(
            _capture_inspection=lambda *a: {"text": "Nest", "regions": []},
            _best_region=lambda inspection, labels: None,
            _tap_verified_region=lambda *a, **k: taps.append(a),
            _teach_advisory_query=lambda label, ocr: self.ADVISORY)
        with self.assertRaisesRegex(RuntimeError, "Teach advisory"):
            gameplay_suite._navigate_to_hud_menu(
                executor, "inst", "Snail", ("Claim",), "adb", "serial",
                [], None, r"\bsnail\b")
        self.assertEqual(taps, [])  # hint only; zero blind taps

    def test_runtime_navigation_miss_hints_without_blind_tap(self):
        from app.runtime_worker import DirectADBExecutor

        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._capture_inspection = lambda *a, **k: {
            "text": "Nest", "regions": [], "fingerprint": "f"}
        executor._navigation_state = lambda inspection: "Main Nest"
        executor._best_region = lambda inspection, labels: None
        executor._teach_advisory_query = lambda label, ocr=None: self.ADVISORY
        with self.assertRaisesRegex(RuntimeError, "Teach advisory"):
            executor.navigate_to_screen(
                "inst", "Daily Quests", "adb", "serial", "Daily Quests", [])


class XrayPolicyFrontendTests(unittest.TestCase):
    def test_index_wires_policy_and_failure_labeling_link(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(
            encoding="utf-8")
        self.assertIn("/api/ui-brain/xray-polling-policy", html)
        self.assertIn("routineRunningForXray", html)
        self.assertIn("PAUSED · ROUTINE RUNNING", html)
        self.assertIn('href="/static/failure-labeling.html"', html)
        self.assertIn('id="failureLabelingLink"', html)
        # Existing polling cadence + quick actions surface preserved.
        self.assertIn("visionXrayTimer=setInterval(refreshVisionXray,1500)",
                      html)
        self.assertIn("data-quick-action", html)


if __name__ == "__main__":
    unittest.main()
