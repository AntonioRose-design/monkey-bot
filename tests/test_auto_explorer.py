import unittest

import app.auto_explorer as explorer
from PIL import Image, ImageDraw

from app.auto_explorer import (
    ARENA_MODES, BUILDING_CATALOG, BUILDING_EXPLORATION_TARGETS,
    BUILDING_INSTANCE_LIMITS, DAILY_QUEST_MILESTONES, DAILY_QUEST_TASKS,
    COLONY_DRAWER_TARGETS, ALLIANCE_HUB_TARGETS, DRAWER_OPENERS,
    EXPLORATION_PATHS, alliance_coin_purchase_region,
    EXPLORE_TARGETS, anchor_to_pixel, arena_free_action_region,
    arena_modes_to_run, building_drawer_opener_region, building_drawer_visible, building_go_region,
    daily_quest_go_region, daily_quest_tasks_to_run, has_buy_box,
    has_centered_monetization_modal, has_local_spend_hazard,
    has_spend_hazard, is_monetization_blocked, milestone_claim_region, normalized_anchor,
    ROUTINE_BUILDING_ROUTES, safe_ocr_region, is_hard_blocked_game_action,
)


def region(label, left, top, width=50, height=24, confidence=96):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


class AutoExplorerTests(unittest.TestCase):
    def test_routine_building_routes_include_evolution_cave_for_building_sweep(self):
        from app.auto_explorer import ROUTINE_BUILDING_ROUTES
        self.assertEqual(ROUTINE_BUILDING_ROUTES["hatch_special_ants"],("Hatchery",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["research"],("Research Lab",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["building_upgrading"],("Evolution Cave",))
        self.assertEqual(ROUTINE_BUILDING_ROUTES["evolution_cave_odyssey"],("Odyssey",))

    def test_exploration_catalog_includes_all_named_buildings(self):
        self.assertEqual(len(BUILDING_EXPLORATION_TARGETS), 37)
        self.assertEqual(len(EXPLORE_TARGETS), len(set(EXPLORE_TARGETS)))
        self.assertTrue(set(COLONY_DRAWER_TARGETS).issubset(set(EXPLORE_TARGETS)))
        self.assertTrue(set(ALLIANCE_HUB_TARGETS).issubset(set(EXPLORE_TARGETS)))
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Healing Pool"], 4)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Nursery"], 5)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Food Depot"], 6)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Leaf Pile"], 4)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Juicy Root"], 6)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Fungus Farm"], 6)
        self.assertIn("Melee Soldier Habitat", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Mechanical Scorpion", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Arena", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Vault", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Bazaar", BUILDING_EXPLORATION_TARGETS)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Bazaar"], 1)
        self.assertIn("Odyssey", BUILDING_EXPLORATION_TARGETS)
        self.assertEqual(BUILDING_INSTANCE_LIMITS["Odyssey"], 1)
        self.assertEqual(len(BUILDING_CATALOG), 37)

    def test_building_navigation_requires_exact_same_row_go_button(self):
        regions = [region("Hatchery", 80, 120, 110), region("Go", 720, 122, 60)]
        self.assertEqual(building_go_region(960, 540, regions, "Hatchery"), regions[1])
        self.assertTrue(building_drawer_visible(960, 540, regions))

    def test_left_build_drawer_opener_recognizes_build_and_construct_labels(self):
        for label in ("Build", "Construct"):
            with self.subTest(label=label):
                regions = [region(label, 18, 240, 62, 30)]
                self.assertIs(
                    building_drawer_opener_region(960, 540, regions),
                    regions[0],
                )
        self.assertIn("Build", DRAWER_OPENERS)
        self.assertIn("Construct", DRAWER_OPENERS)

    def test_target_local_spend_markers_use_twenty_five_pixel_padding(self):
        target = region("War", 400, 230, 64, 28)
        near_buy = region("Buy", 486, 230, 32, 25)
        remote_buy = region("Buy", 760, 420, 32, 25)
        self.assertTrue(has_local_spend_hazard(
            960, 540, [target, near_buy], target, padding=25,
        ))
        self.assertFalse(has_local_spend_hazard(
            960, 540, [target, remote_buy], target, padding=25,
        ))
        for marker_label in ("$", "💎", "Top-up", "Diamond", "Spend Block"):
            with self.subTest(marker=marker_label):
                marker_region = region(marker_label, 475, 228, 45, 26)
                self.assertTrue(has_local_spend_hazard(
                    960, 540, [target, marker_region], target,
                ))

    def test_standard_navigation_labels_ignore_background_hud_monetization_words(self):
        background = [
            region("Pass", 20, 20, 45, 20),
            region("Diamond", 870, 15, 70, 22),
            region("Top-up", 875, 110, 65, 22),
        ]
        for label, x in (
            ("War", 120), ("Speed ↑", 240), ("Resource", 360),
            ("Shop", 480), ("Alliance", 600), ("Quests", 720), ("More", 820),
        ):
            with self.subTest(label=label):
                target = region(label, x, 245, 64, 26)
                self.assertFalse(is_monetization_blocked(label))
                self.assertFalse(has_local_spend_hazard(
                    960, 540, [target, *background], target,
                ))

    def test_centered_purchase_modal_needs_corroborating_purchase_and_payment_evidence(self):
        purchase_modal = [
            region("Purchase", 350, 180, 110, 28),
            region("Diamond", 360, 230, 85, 25),
        ]
        pass_modal = [
            region("Premium Pass", 350, 180, 125, 28),
            region("Confirm", 500, 300, 70, 25),
        ]
        self.assertTrue(has_centered_monetization_modal(960, 540, purchase_modal))
        self.assertTrue(has_centered_monetization_modal(960, 540, pass_modal))
        self.assertFalse(has_centered_monetization_modal(
            960, 540, [region("Pass", 400, 220, 60, 24)],
        ))
        self.assertFalse(has_centered_monetization_modal(
            960, 540, [region("Top-up", 400, 220, 70, 24)],
        ))

    def test_hud_first_topup_banner_is_not_a_centered_purchase_dialog(self):
        # 2026-12-25 bundle: Auto-Explore skipped nearly every building with
        # "centered purchase/top-up dialog detected" on the nest HUD.  HUD
        # offer copy is OCR-canonicalized to "Spend Block"; that banner plus
        # the top-bar diamond balance must not read as a dialog, and exact
        # HUD bottom-bar anchors prove the non-modal frame.
        hud = [
            region("Specialized Ant", 40, 650, 130, 26),
            region("Quests", 300, 650, 90, 26),
            region("Bag", 450, 650, 90, 26),
            region("Mail", 600, 650, 90, 26),
            region("Alliance", 750, 650, 90, 26),
            region("More", 950, 650, 90, 26),
            region("Diamond", 820, 20, 90, 26),
            region("Queen", 560, 300, 90, 26),
        ]
        for banner in (
            [region("Spend Block", 980, 90, 120, 26)],
            [region("First Top-up", 980, 90, 120, 26),
             region("Gene Weekly Pass", 980, 150, 140, 26)],
            [region("1st Top-up Rebate", 60, 90, 150, 26)],
        ):
            with self.subTest(banner=[item["label"] for item in banner]):
                regions = [*hud, *banner]
                self.assertFalse(has_centered_monetization_modal(1280, 720, regions))
                self.assertIs(safe_ocr_region(1280, 720, regions, ("Queen",)), hud[-1])
                self.assertFalse(has_local_spend_hazard(
                    1280, 720, regions, hud[-1],
                ))

    def test_banner_copy_alone_is_never_a_dialog_without_hud_anchors(self):
        # Even when bottom-bar OCR is missed, a lone Spend Block / top-up
        # banner and far-apart aggregated labels are not modal evidence.
        self.assertFalse(has_centered_monetization_modal(1280, 720, [
            region("Spend Block", 980, 90, 120, 26),
            region("Diamond", 820, 20, 90, 26),
        ]))
        self.assertFalse(has_centered_monetization_modal(1280, 720, [
            region("Spend Block", 560, 330, 140, 26),
        ]))
        self.assertFalse(has_centered_monetization_modal(1280, 720, [
            region("Top-up", 200, 100, 90, 26),
            region("Diamond", 1000, 600, 90, 26),
        ]))
        self.assertFalse(has_centered_monetization_modal(1280, 720, [
            region("First Top-up", 520, 60, 180, 26),
            region("Diamond", 820, 20, 90, 26),
        ]))

    def test_real_centered_purchase_dialog_still_blocks_exploration(self):
        modal = [
            region("Premium Pass", 520, 180, 180, 26),
            region("$4.99", 590, 300, 80, 26),
            region("Purchase", 560, 420, 140, 26),
            region("Queen", 560, 300, 90, 26),
        ]
        self.assertTrue(has_centered_monetization_modal(1280, 720, modal))
        self.assertIsNone(safe_ocr_region(1280, 720, modal, ("Queen",)))
        # Price-button + offer title with no readable action word, and a
        # centered offer with its own Cancel, are still dialogs.
        self.assertTrue(has_centered_monetization_modal(1280, 720, modal[:2]))
        self.assertTrue(has_centered_monetization_modal(1280, 720, [
            region("Spend Block", 560, 250, 140, 26),
            region("Cancel", 560, 430, 100, 26),
        ]))
        # A real modal over a still-readable HUD bottom bar still blocks:
        # the exact action + clustered price cluster overrides the veto.
        hud = [
            region("Quests", 300, 650, 90, 26),
            region("Bag", 450, 650, 90, 26),
            region("Mail", 600, 650, 90, 26),
            region("More", 950, 650, 90, 26),
        ]
        self.assertTrue(has_centered_monetization_modal(1280, 720, [*hud, *modal]))

    def test_target_overlapping_a_price_tag_is_never_tapped(self):
        target = region("Queen", 560, 300, 90, 26)
        for marker in ("$4.99", "500 💎", "First Top-up", "Spend Block"):
            with self.subTest(marker=marker):
                self.assertTrue(has_local_spend_hazard(
                    1280, 720,
                    [target, region(marker, 600, 305, 90, 26)],
                    target,
                ))

    def test_training_barracks_building_aliases_match_exact_same_row_go(self):
        for label in (
            "Melee Barracks",
            "Ranged Barracks",
            "Haste Barracks",
            "Mover Barracks",
        ):
            regions=[region(label,80,120,180),region("Go",720,122,60)]
            with self.subTest(label=label):
                self.assertEqual(building_go_region(960,540,regions,label),regions[1])
                self.assertTrue(building_drawer_visible(960,540,regions))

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

    def test_hud_diamond_balance_and_side_event_icons_do_not_block_safe_navigation(self):
        regions = [
            region("Quest", 100, 230, 78, 26),
            region("Diamond", 810, 10, 72, 24),
            region("Top-up", 875, 120, 68, 24),
        ]
        self.assertFalse(has_centered_monetization_modal(960, 540, regions))
        self.assertIs(safe_ocr_region(960, 540, regions, ("Quest",)), regions[0])

    def test_target_padding_blocks_nearby_paid_controls_but_not_remote_hud_controls(self):
        target = region("Quest", 780, 190, 68, 26)
        nearby_purchase = region("Purchase", 872, 186, 74, 28)
        self.assertTrue(has_local_spend_hazard(
            960, 540, [target, nearby_purchase], target, padding=35,
        ))
        remote_diamond = region("Diamond", 810, 10, 72, 24)
        remote_topup = region("Top-up", 875, 120, 68, 24)
        safe_target = region("Quest", 100, 230, 78, 26)
        self.assertFalse(has_local_spend_hazard(
            960, 540, [safe_target, remote_diamond, remote_topup], safe_target,
        ))

    def test_hierarchical_exploration_routes_open_alliance_quests_and_build_drawer_parents(self):
        self.assertEqual(EXPLORATION_PATHS["Alliance Help"], ("Alliance", "Alliance Help"))
        self.assertEqual(EXPLORATION_PATHS["Alliance Shop"], ("Alliance", "Alliance Shop"))
        self.assertEqual(EXPLORATION_PATHS["Daily Quest"], ("Quests", "Daily Quest"))
        self.assertIn("Daily Quest", EXPLORE_TARGETS)
        # Queue indicator ("Build (n/n)" / "Queue") is never a drawer
        # opener tap target (Beard, 2026-12-25).
        self.assertNotIn("Build (0/1)", DRAWER_OPENERS)
        self.assertNotIn("Queue", DRAWER_OPENERS)
        self.assertIn("Build", DRAWER_OPENERS)

    def test_go_control_overlapping_hazard_is_rejected(self):
        regions = [
            region("Snail", 100, 200, 100),
            region("Go", 700, 200, 60),
            region("Buy", 690, 190, 90, 44),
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


    def test_exact_hud_drawer_alliance_arena_and_event_labels_are_catalogued(self):
        self.assertEqual(
            getattr(explorer, 'SAFE_NEST_HUD_TARGETS', None),
            ("Specialized Ant", "Quests", "Bag", "Mail", "Alliance", "More"),
        )
        for label in ("Build (0/1)", "Research (0/1)", "Mantis Cave", "Repel Invaders"):
            self.assertIn(label, getattr(explorer, 'COLONY_DRAWER_TARGETS', ()))
        for label in (
            "Alliance Territory", "Gift Level", "Alliance War", "Alliance Tech",
            "Alliance Treasury", "Rank", "Alliance Event", "Alliance Member",
            "Alliance Shop", "Alliance Mail", "Alliance Help",
        ):
            self.assertIn(label, getattr(explorer, 'ALLIANCE_HUB_TARGETS', ()))
        self.assertEqual(getattr(explorer, 'ALLIANCE_SHOP_TABS', None), (
            "Weekly Discount", "Shop", "Resource", "Speed ↑", "War",
            "Treasure", "Misc", "Stock",
        ))
        self.assertEqual(getattr(explorer, 'ARENA_RANK_TABS', None), ("Rank Reward", "Daily Challenge", "Daily Reward"))
        self.assertEqual(getattr(explorer, 'EVENT_CENTER_TABS', None), ("Regular Events", "Holiday Events", "Upcoming Events"))
        for name in (
            "Specialized Ant Operation", "Global Ace Ant", "Elite Tournament",
            "Break Through", "Garden Mayhem", "Jester's Showtime",
            "Advent Calendar Gift Box", "Lucky Carnival", "Aggression", "Gala Shop",
        ):
            self.assertIn(name, getattr(explorer, 'EVENT_CENTER_NAMES', ()))

    def test_monetization_blocklist_matches_topups_passes_dollar_prices_and_buy_box(self):
        blocked = (
            "First Top-up", "Timed Top-Up", "1st Top-up Rebate",
            "Gene Weekly Pass", "$4.99", "Buy box x1", "Spend 💎 300",
        )
        for label in blocked:
            with self.subTest(label=label):
                self.assertTrue(getattr(explorer, 'is_monetization_blocked', lambda _value: False)(label))
        self.assertFalse(getattr(explorer, 'is_monetization_blocked', lambda _value: True)("Daily Reward"))
        self.assertFalse(getattr(explorer, 'is_monetization_blocked', lambda _value: True)("Alliance Coin 5,000"))

    def test_alliance_relocation_officer_event_and_destructive_controls_are_blocked(self):
        for label in ("Quit", "State List", "Global Relocate", "Relocation Rules",
                      "Nest Defense", "Reset", "Replace", "Unequip", "Get Materials"):
            with self.subTest(label=label):
                self.assertTrue(is_hard_blocked_game_action(label))
        self.assertTrue(is_hard_blocked_game_action("Unlock", "Lure Trap"))
        self.assertTrue(is_hard_blocked_game_action("Start", "Nest Defense available to R5"))
        self.assertFalse(is_hard_blocked_game_action("Join Rally", "Lure Trap rally is active"))
        self.assertFalse(is_hard_blocked_game_action("Unlock", "Research upgrade"))

    def test_gift_center_paid_pass_names_are_globally_blocked(self):
        for label in ("Growth Weekly Pass", "Ant Growth Supply", "Gardener",
                      "Cell Weekly Pass", "Supply Monthly Card", "Golden Monthly Pass",
                      "Subscribe", "Silver Weekly Pass"):
            with self.subTest(label=label):
                self.assertTrue(explorer.is_monetization_blocked(label))

    def test_red_notification_badge_is_required_for_event_tab_sweep(self):
        image = Image.new("RGB", (240, 120), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        region_data = region("Regular Events", 40, 42, 115, 24)
        self.assertFalse(getattr(explorer, 'has_red_notification_badge', lambda *_args: False)(image, region_data))
        draw.ellipse((151, 35, 161, 45), fill=(235, 35, 45))
        self.assertTrue(getattr(explorer, 'has_red_notification_badge', lambda *_args: False)(image, region_data))

    def test_katydid_quiz_selects_checkbox_left_of_exact_answer_row(self):
        from app.auto_explorer import quiz_option_checkbox_region

        regions = [
            region("Hostile", 160, 150, 150, 26),
            region("Checkbox", 110, 151, 22, 22),
            region("Irrelevant", 160, 195, 150, 26),
            region("Checkbox", 110, 196, 22, 22),
            region("Symbiotic", 160, 240, 150, 26),
            region("Checkbox", 110, 241, 22, 22),
            region("Checkbox", 710, 330, 22, 22),
        ]
        self.assertEqual(
            quiz_option_checkbox_region(960, 540, regions, "Symbiotic"),
            regions[5],
        )
        self.assertIsNone(quiz_option_checkbox_region(
            960, 540,
            [regions[0], regions[2], regions[4], regions[6]],
            "Symbiotic",
        ))

    def test_arena_daily_challenge_claims_require_matching_challenge_row(self):
        regions = [
            region("Challenge 1x", 30, 120, 190, 26),
            region("Claim", 720, 121, 65, 25),
            region("Challenge 2x", 30, 180, 190, 26),
            region("Claim", 720, 181, 65, 25),
            region("Challenge 4x", 30, 240, 190, 26),
            region("Claim", 720, 320, 65, 25),
            region("Purchase", 700, 420, 80, 25),
        ]
        claims = getattr(explorer, 'arena_daily_claim_regions', lambda *_args: [])(960, 540, regions, "Daily Challenge")
        self.assertEqual(claims, [regions[1], regions[3]])
        self.assertEqual(getattr(explorer, 'arena_daily_claim_regions', lambda *_args: [])(960, 540, regions, "Daily Reward"), [])

    def test_alliance_coin_purchase_is_explicit_item_budget_balance_and_currency_gated(self):
        regions = [
            region("T1 Gear Upgrade Material", 30, 140, 270, 28),
            region("1,000", 360, 140, 70, 26),
            region("Purchase", 760, 140, 95, 28),
        ]
        text = "Alliance Coin 5,000 • T1 Gear Upgrade Material • 1,000"
        self.assertEqual(getattr(explorer, 'parse_alliance_coin_balance', lambda _text: None)(text), 5000)
        self.assertEqual(getattr(explorer, 'parse_alliance_coin_balance', lambda _text: None)("Alliance Coins: 5,000"), 5000)
        self.assertIsNone(getattr(explorer, 'alliance_coin_purchase_region', lambda *_args, **_kwargs: None)(
            960, 540, regions, "T1 Gear Upgrade Material", text,
            max_daily_coin_spend=1000, enabled=False,
        ))
        self.assertIsNone(getattr(explorer, 'alliance_coin_purchase_region', lambda *_args, **_kwargs: None)(
            960, 540, regions, "T1 Gear Upgrade Material", text,
            max_daily_coin_spend=999, enabled=True,
        ))
        self.assertIsNone(alliance_coin_purchase_region(
            960, 540, regions, "T1 Gear Upgrade Material", "Alliance Coin 999",
            max_daily_coin_spend=1000, enabled=True,
        ))
        self.assertEqual(getattr(explorer, 'alliance_coin_purchase_region', lambda *_args, **_kwargs: None)(
            960, 540, regions, "T1 Gear Upgrade Material", text,
            max_daily_coin_spend=1000, enabled=True,
        ), regions[2])
        self.assertIsNone(alliance_coin_purchase_region(
            960, 540, regions, "Mystery Premium Pack", text,
            max_daily_coin_spend=100000, enabled=True,
        ))


if __name__ == "__main__":
    unittest.main()
