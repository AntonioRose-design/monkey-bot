import unittest

from app.agent_loop import GoalSpec, PAID_RE, goal_for, rank_candidates, run_ooda


def region(label, x, y, **extra):
    return {"label": label, "left": x, "top": y, "width": 40, "height": 30,
            "confidence": 96, **extra}


class AgentLoopTests(unittest.TestCase):
    def test_goal_specs_are_bounded_and_declarative(self):
        for key in ("daily_login_rewards", "base_rewards", "quest_rewards",
                    "rank_rewards", "alliance_tasks"):
            goal = goal_for(key)
            self.assertTrue(goal.goal_description)
            self.assertTrue(goal.target_signals)
            self.assertTrue(goal.success_criteria)
            self.assertEqual(goal.max_steps, 12)

    def test_paid_candidate_is_never_ranked(self):
        observation = {"text": "Mail", "regions": [
            region("Claim", 10, 10), region("Buy Diamonds", 80, 10),
            region("$4.99 Claim Pack", 150, 10),
        ]}
        ranked = rank_candidates(observation, goal_for("base_rewards"), set())
        labels = [item["label"] for item in ranked]
        self.assertIn("Claim", labels)
        self.assertNotIn("Buy Diamonds", labels)
        self.assertNotIn("$4.99 Claim Pack", labels)
        self.assertIsNotNone(PAID_RE.search("$4.99"))

    def test_tried_coordinates_are_excluded(self):
        observation = {"text": "Mail", "regions": [region("Claim", 10, 10)]}
        ranked = rank_candidates(observation, goal_for("base_rewards"), {(30, 25)})
        self.assertEqual(ranked, [])

    def test_ooda_verifies_progress_and_returns_to_nest(self):
        # Destination-proof wiring: entry (Mail + System Mail), outcome
        # (Claimed on the destination frame) and exit (nest anchors)
        # must all be proven on current-run frames for SUCCESS.
        frames = [
            {"text": "Mail System Mail Reports", "fingerprint": "a",
             "regions": [region("Mail", 300, 10), region("System Mail", 300, 60),
                         region("Claim", 300, 110)]},
            {"text": "Mail System Mail Claimed", "fingerprint": "b",
             "regions": [region("Mail", 300, 10), region("System Mail", 300, 60),
                         region("Claimed", 300, 110), region("X", 500, 10)]},
            {"text": "Nest Quests Specialized Ant Queen More", "fingerprint": "c",
             "scene": "nest_overview", "screen_state": "nest_hud",
             "regions": [region("Quests", 100, 900),
                         region("Specialized Ant", 200, 900),
                         region("Queen", 300, 400), region("More", 500, 900)]},
        ]
        index = {"value": 0}
        def observe():
            value = frames[min(index["value"], len(frames) - 1)]
            index["value"] += 1
            return value
        def act(before, candidate):
            return frames[1]
        def back(before, candidate):
            return frames[2]
        result = run_ooda(
            goal_for("base_rewards"), observe=observe, act=act,
            scroll=lambda _frame: None, back=back, max_steps=12,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.final_observation["fingerprint"], "c")

    def test_already_done_quest_menu_is_success_noop(self):
        # Dailies claimed manually: quest menu has no Claim, bot backs out
        # to HUD and must succeed as no-op, not fail/retry or re-enter.
        frames = [
            {"text": "Quests Daily Quest Completed", "fingerprint": "q",
             "regions": [region("X", 100, 10)]},
            {"text": "Nest Quests Mail Alliance", "fingerprint": "h",
             "scene": "nest_overview", "screen_state": "nest_hud",
             "regions": [region("Quests", 10, 200)]},
        ]
        result = run_ooda(
            goal_for("quest_rewards"), observe=lambda: frames[0],
            act=lambda _f, _c: frames[1], scroll=lambda _f: None,
            back=lambda _f, _c: frames[1],
        )
        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_done_no_claimable")

    def test_scroll_occurs_at_most_once(self):
        calls = {"count": 0}
        def scroll(_frame):
            calls["count"] += 1
            return None
        result = run_ooda(
            GoalSpec("collect", ("claim",), ("claim",), 12),
            observe=lambda: {"text": "Mail", "fingerprint": "a", "regions": []},
            act=lambda _frame, _candidate: {},
            scroll=scroll, back=lambda _frame, _candidate: {},
        )
        self.assertLessEqual(calls["count"], 1)
        self.assertFalse(result.success)


if __name__ == "__main__":
    unittest.main()
