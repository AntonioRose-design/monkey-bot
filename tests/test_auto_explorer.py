import unittest

from app.auto_explorer import (
    ARENA_MODES, BUILDING_CATALOG, BUILDING_EXPLORATION_TARGETS,
    BUILDING_INSTANCE_LIMITS, DAILY_QUEST_MILESTONES, DAILY_QUEST_TASKS,
    EXPLORE_TARGETS, anchor_to_pixel, arena_free_action_region,
    arena_modes_to_run, building_drawer_visible, building_go_region,
    daily_quest_go_region, daily_quest_tasks_to_run, has_buy_box,
    has_spend_hazard, milestone_claim_region, normalized_anchor,
    ROUTINE_BUILDING_ROUTES, safe_ocr_region,
)


def region(label, left, top, width=50, height=24, confidence=96):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


class AutoExplorerTests(unittest.TestCase):
    def test_exploration_catalog_includes_all_named_buildings(self):
        self.assertEqual(len(BUILDING_EXPLORATION_TARGETS), 32)
        self.assertEqual(len(EXPLORE_TARGETS), 39)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Healing Pool"], 4)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Nursery"], 5)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Food Depot"], 6)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Leaf Pile"], 4)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Juicy Root"], 6)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Fungus Farm"], 6)
        self.assertIn("Melee Soldier Habitat", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Mechanical Scorpion", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Arena", BUILDING_EXPLORATION_TARGETS)
        self.assertEqual(len(BUILDING_CATALOG), 32)

    def test_building_navigation_requires_exact_same_row_go_button(self):
        regions = [region("Hatchery", 80, 120, 110), region("Go", 720, 122, 60)]
        self.assertEqual(building_go_region(960, 540, regions, "Hatchery"), regions[1])
        self.assertTrue(building_drawer_visible(960, 540, regions))

    def test_go_button_must_be_to_the_right_and_on_the_same_row(self):
        self.assertIsNone(building_go_region(960, 540, [
            region("Daisy", 300, 120), region("Go", 100, 120),
        ], "Daisy"))
        self.assertIsNone(building_go_region(960, 540, [
            region("Daisy", 300, 120), region("Go", 700, 240),
        ], "Daisy"))

    def test_diamond_purchase_hazard_blocks_exploration(self):
        regions = [region("Diamond", 400, 200), region("Purchase", 500, 200)]
        self.assertTrue(has_spend_hazard("Diamond Purchase", regions))
        self.assertIsNone(safe_ocr_region(960, 540, [region("Quest", 100, 100), *regions], ("Quest",)))

    def test_go_control_overlapping_hazard_is_rejected(self):
        regions = [
            region("Snail", 100, 200, 100),
            region("Go", 700, 200, 60),
            region("Confirm", 690, 190, 90, 44),
        ]
        self.assertIsNone(building_go_region(960, 540, regions, "Snail"))

    def test_normalized_ocr_anchor_round_trips_across_resolutions(self):
        anchor = normalized_anchor(region("Alliance", 450, 900, 100, 40), 1000, 2000)
        self.assertEqual(anchor, {"x_pct": 0.5, "y_pct": 0.46})
        self.assertEqual(anchor_to_pixel(anchor, 2000, 4000), (1000, 1840))

    def test_invalid_or_empty_anchor_is_rejected(self):
        self.assertIsNone(normalized_anchor(region("Bag", 0, 0, 0, 0), 100, 100))
        self.assertIsNone(normalized_anchor(region("Bag", 0, 0), 0, 100))


    def test_buy_box_row_does_not_block_safe_quest_navigation_or_scroll(self):
        from app.auto_explorer import safe_content_swipe

        regions = [
            region("Buy Box", 80, 100, 150, 25),
            region("Quest", 100, 300, 65, 24),
        ]
        self.assertFalse(has_spend_hazard("Buy box x1", regions))
        self.assertIsNotNone(safe_ocr_region(960, 540, regions, ("Quest",)))
        self.assertIsNotNone(safe_content_swipe(960, 540, regions))

    def test_routine_building_routes_use_exact_catalog_names(self):
        self.assertEqual(ROUTINE_BUILDING_ROUTES["research"], ("Research Lab",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["hatch_special_ants"], ("Hatchery",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["heal_wounded"], ("Healing Pool",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["daisy"], ("Daisy",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["snail"], ("Snail",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["peanut"], ("Peanut",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["arena"], ("Arena",))
        for route in ROUTINE_BUILDING_ROUTES.values():
            for name in route:
                self.assertIn(name, BUILDING_EXPLORATION_TARGETS)

    def test_daily_quest_go_requires_task_and_same_row_go(self):
        task = next(item for item in DAILY_QUEST_TASKS if item["key"] == "get_supplies")
        regions = [
            region("Get supplies 5x", 80, 180, 360, 30),
            region("Go", 760, 181, 54, 28),
        ]
        self.assertEqual(daily_quest_go_region(960, 540, regions, task), regions[1])
        self.assertIsNone(daily_quest_go_region(960, 540, [
            region("Get supplies 5x", 80, 180, 360, 30),
            region("Go", 760, 250, 54, 28),
        ], task))

    def test_buy_box_is_skipped_without_blocking_other_quest_rows(self):
        regions = [
            region("Buy Box", 80, 100, 150, 25),
            region("Get supplies 5x", 80, 180, 360, 30),
            region("Go", 760, 181, 54, 28),
        ]
        self.assertTrue(has_buy_box("Buy box x1"))
        self.assertFalse(has_spend_hazard("Buy box x1", regions))
        task = next(item for item in DAILY_QUEST_TASKS if item["key"] == "get_supplies")
        self.assertEqual(daily_quest_go_region(960, 540, regions, task), regions[2])

    def test_milestone_chest_requires_matching_threshold_and_nearby_claim(self):
        regions = [
            region("30 pts", 120, 150, 60, 24),
            region("Claim", 125, 185, 65, 24),
            region("Claim", 760, 420, 65, 24),
        ]
        self.assertEqual(milestone_claim_region(960, 540, regions, 30), regions[1])
        self.assertIsNone(milestone_claim_region(960, 540, regions, 60))
        self.assertEqual(DAILY_QUEST_MILESTONES, (30, 60, 90, 120, 150))

    def test_arena_free_attempt_requires_free_marker_on_same_row(self):
        regions = [
            region("Free", 180, 210, 45, 24),
            region("Challenge", 720, 211, 90, 26),
        ]
        self.assertEqual(arena_free_action_region(960, 540, regions), regions[1])
        self.assertIsNone(arena_free_action_region(960, 540, [
            region("Free", 180, 210, 45, 24),
            region("Challenge", 720, 280, 90, 26),
        ]))

    def test_arena_defaults_to_first_two_modes_and_combat_is_opt_in(self):
        self.assertEqual(arena_modes_to_run({}), ARENA_MODES[:2])
        self.assertEqual(arena_modes_to_run({
            "queen_legion_war_enabled": True,
            "specialized_duel_enabled": True,
            "queen_legion_combat_enabled": True,
        }), ARENA_MODES)

    def test_daily_quest_default_task_sequence_and_quiz_toggle(self):
        defaults = {item["key"]: item.get("default_enabled", True) for item in DAILY_QUEST_TASKS}
        selected = daily_quest_tasks_to_run(defaults)
        self.assertEqual(len(selected), len(DAILY_QUEST_TASKS))
        defaults["answer_quiz"] = False
        selected = daily_quest_tasks_to_run(defaults)
        self.assertNotIn("answer_quiz", [item["key"] for item in selected])


if __name__ == "__main__":
    unittest.main()
