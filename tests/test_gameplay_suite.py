import unittest

from PIL import Image

from fastapi import HTTPException

from app.automation import PEACE_SHIELD_DURATIONS, safe_options
from app.runtime_worker import has_diamond_purchase_prompt
from app.gameplay_suite import (
    explicit_owned_egg_count,
    has_outbound_combat_or_scout,
    loot_requirements_verified,
    parse_march_queue,
    parse_reserve_bars,
    parse_shard_inventory,
    parse_shield_inventory,
    execute_hatchery,
    execute_insect_farm,
    execute_evolution_cave_legacy,
    execute_evolution_cave_odyssey,
    parse_resin_amount,
    parse_odyssey_stamina,
    _resource_boost_guard_inspection,
    _merchant_offer_guard_inspection,
    parse_merchant_resource_price,
    parse_owned_boost_item_count,
    parse_honey_jar_diamonds,
    parse_honey_jar_amount,
    parse_owned_vip_points,
    _equipment_materials_are_sufficient,
    reserve_floor_violations,
    select_owned_shield,
    parse_pet_food_counter,
    parse_society_simulation_energy,
    plan_adjacent_society_merges,
)


class GameplaySuiteParsingTests(unittest.TestCase):
    def test_beast_den_pet_food_parser_requires_explicit_affordable_counter(self):
        self.assertEqual(
            parse_pet_food_counter("Pet Food 8,070/2,250"),
            {"available": 8070, "required": 2250, "enough": 1},
        )
        self.assertEqual(
            parse_pet_food_counter("Pet Food 1,000/2,250"),
            {"available": 1000, "required": 2250, "enough": 0},
        )
        self.assertIsNone(parse_pet_food_counter("Food 8,070/2,250"))
        self.assertIsNone(parse_pet_food_counter("Pet Food amount unknown"))
        self.assertIsNone(parse_pet_food_counter("Pet Food 2,000/0"))

    def test_society_simulation_energy_parser_reads_counter_not_plus_control(self):
        self.assertEqual(parse_society_simulation_energy("Energy 21/100   ⚡"), 21)
        self.assertEqual(parse_society_simulation_energy("⚡ 48/80"), 48)
        self.assertEqual(parse_society_simulation_energy("Energy +"), None)
        self.assertEqual(parse_society_simulation_energy("Tap + to buy Energy"), None)
        self.assertIsNone(parse_society_simulation_energy("No energy counter visible"))

    def test_society_simulation_merge_planner_only_pairs_identical_edge_adjacent_tiles(self):
        cells = [
            {"row": 0, "column": 0, "occupied": True, "signature": "aaa:111"},
            {"row": 0, "column": 1, "occupied": True, "signature": "aaa:111"},
            {"row": 0, "column": 2, "occupied": True, "signature": "bbb:222"},
            {"row": 1, "column": 0, "occupied": True, "signature": "ccc:333"},
            {"row": 1, "column": 1, "occupied": True, "signature": "ccc:333"},
            {"row": 2, "column": 2, "occupied": True, "signature": "blank"},
            {"row": 2, "column": 3, "occupied": False, "signature": None},
        ]
        pairs = plan_adjacent_society_merges(cells)
        self.assertEqual(len(pairs), 2)
        positions = [
            ((pair[0]["row"], pair[0]["column"]), (pair[1]["row"], pair[1]["column"]))
            for pair in pairs
        ]
        self.assertEqual(positions, [((0, 0), (0, 1)), ((1, 0), (1, 1))])
        self.assertTrue(all(pair[0]["signature"] == pair[1]["signature"] for pair in pairs))

    def test_society_simulation_merge_planner_rejects_diagonal_and_non_matching_tiles(self):
        cells = [
            {"row": 0, "column": 0, "occupied": True, "signature": "same"},
            {"row": 1, "column": 1, "occupied": True, "signature": "same"},
            {"row": 0, "column": 2, "occupied": True, "signature": "different"},
            {"row": 0, "column": 3, "occupied": True, "signature": "different-2"},
        ]
        self.assertEqual(plan_adjacent_society_merges(cells), [])

    def test_owned_vip_points_require_explicit_count_and_equipment_materials_fail_closed(self):
        self.assertEqual(parse_owned_vip_points("VIP Points: 4"), 4)
        self.assertEqual(parse_owned_vip_points("Owned VIP Points: 12"), 12)
        self.assertIsNone(parse_owned_vip_points("VIP Points unavailable"))
        image = Image.new("RGB", (100, 100), (0, 0, 0))
        self.assertTrue(_equipment_materials_are_sufficient({
            "text": "Gear materials 200/200", "image": image, "regions": [],
        }))
        self.assertFalse(_equipment_materials_are_sufficient({
            "text": "Gear materials 2/200", "image": image, "regions": [],
        }))
        self.assertFalse(_equipment_materials_are_sufficient({
            "text": "Gene materials not reached", "image": image, "regions": [],
        }))
        self.assertFalse(_equipment_materials_are_sufficient({
            "text": "Upgrade", "image": image, "regions": [],
        }))

    def test_merchant_prices_reject_diamond_or_mixed_currency_rows(self):
        self.assertEqual(parse_merchant_resource_price("1,200 Food"), ("Food", 1200))
        self.assertEqual(parse_merchant_resource_price("Leaf 2K"), ("Leaf", 2000))
        self.assertEqual(parse_merchant_resource_price("500 Fungus"), ("Fungus", 500))
        self.assertIsNone(parse_merchant_resource_price("💎 80"))
        self.assertIsNone(parse_merchant_resource_price("1,200 Food + 💎 10"))
        self.assertIsNone(parse_merchant_resource_price("Diamond 1,200 Food"))
        self.assertIsNone(parse_merchant_resource_price("100 Gems / 1,200 Leaf"))

    def test_live_resource_screens_ignore_only_the_known_paid_offer_row(self):
        boost = {
            "text": "Owned boost items: 1\n💎 80 Boost output (1-day)\nBuy Diamonds 500",
            "image": Image.new("RGB", (100, 100), (0, 0, 0)),
            "regions": [],
        }
        safe_boost = _resource_boost_guard_inspection(boost)
        self.assertNotIn("80 Boost output", safe_boost["text"])
        self.assertIn("Owned boost items: 1", safe_boost["text"])
        self.assertIn("Buy Diamonds 500", safe_boost["text"])
        from app.runtime_worker import has_diamond_purchase_prompt as blocked_prompt
        self.assertTrue(blocked_prompt(safe_boost["text"]))

        merchant = {
            "text": "Diamond 80 Speed Up\nFood 1,200 Speed Up\nBuy Diamonds bundle",
            "image": Image.new("RGB", (100, 100), (0, 0, 0)),
            "regions": [],
        }
        safe_merchant = _merchant_offer_guard_inspection(merchant)
        self.assertNotIn("Diamond 80 Speed Up", safe_merchant["text"])
        self.assertIn("Food 1,200 Speed Up", safe_merchant["text"])
        self.assertIn("Buy Diamonds bundle", safe_merchant["text"])
        self.assertTrue(blocked_prompt(safe_merchant["text"]))

    def test_resource_boost_and_honey_jar_counters_require_explicit_ocr(self):
        self.assertEqual(parse_owned_boost_item_count("Boost output item: 1/1"), 1)
        self.assertEqual(parse_owned_boost_item_count("Resource boost owned: 2"), 2)
        self.assertEqual(parse_owned_boost_item_count("Boost output item: 0/1"), 0)
        self.assertIsNone(parse_owned_boost_item_count("No inventory amount visible"))
        self.assertEqual(parse_honey_jar_diamonds("Diamond balance: 4,500"), 4500)
        self.assertEqual(parse_honey_jar_diamonds("2K Diamonds"), 2000)
        self.assertIsNone(parse_honey_jar_diamonds("Diamond balance unavailable"))
        self.assertEqual(parse_honey_jar_amount("Deposit amount: 1,250"), 1250)
        self.assertEqual(parse_honey_jar_amount("Selected amount 1,000"), 1000)
        self.assertIsNone(parse_honey_jar_amount("Amount not selected"))

    def test_evolution_cave_counters_require_explicit_resin_and_26_stamina_values(self):
        self.assertEqual(parse_resin_amount("Resin: 125"), 125)
        self.assertEqual(parse_resin_amount("99 Resin available"), 99)
        self.assertEqual(parse_resin_amount("Resin 1,250 / 2,000"), 1250)
        self.assertIsNone(parse_resin_amount("No resin counter shown"))
        self.assertEqual(parse_odyssey_stamina("Stamina 8/26"), 8)
        self.assertEqual(parse_odyssey_stamina("Odyssey stamina 0/26"), 0)
        self.assertEqual(parse_odyssey_stamina("Stamina 26/26"), 26)
        self.assertIsNone(parse_odyssey_stamina("Stamina unknown"))
        self.assertIsNone(parse_odyssey_stamina("Stamina 27/26"))
        self.assertIsNone(parse_odyssey_stamina("Unrelated counter 18/26"))

    def test_peace_shields_are_the_six_verified_durations_with_charged_eight_hour_first(self):
        self.assertEqual(
            PEACE_SHIELD_DURATIONS,
            (
                "8-Hour Charged Peace Shield",
                "2-Hour Peace Shield",
                "8-Hour Peace Shield",
                "10-Hour Peace Shield",
                "24-Hour Peace Shield",
                "3-Day Peace Shield",
            ),
        )
        self.assertFalse(any("12-Hour" in value for value in PEACE_SHIELD_DURATIONS))

    def test_shield_inventory_reads_only_explicit_owned_counts(self):
        inventory = parse_shield_inventory(
            "8-Hour Charged Peace Shield x 1\n"
            "2-Hour Peace Shield x 2\n"
            "24-Hour Peace Shield qty: 3\n"
            "12-Hour Peace Shield x 99"
        )
        self.assertEqual(inventory["8-Hour Charged Peace Shield"], 1)
        self.assertEqual(inventory["2-Hour Peace Shield"], 2)
        self.assertEqual(inventory["24-Hour Peace Shield"], 3)
        self.assertNotIn("12-Hour Peace Shield", inventory)
        self.assertEqual(inventory["10-Hour Peace Shield"], 0)

    def test_shield_selection_uses_priority_and_falls_back_to_owned_items(self):
        inventory = {name: 0 for name in PEACE_SHIELD_DURATIONS}
        inventory["2-Hour Peace Shield"] = 1
        inventory["8-Hour Peace Shield"] = 1
        self.assertEqual(select_owned_shield(PEACE_SHIELD_DURATIONS, inventory), "2-Hour Peace Shield")
        inventory["8-Hour Charged Peace Shield"] = 1
        self.assertEqual(select_owned_shield(PEACE_SHIELD_DURATIONS, inventory), "8-Hour Charged Peace Shield")
        self.assertIsNone(select_owned_shield(PEACE_SHIELD_DURATIONS, {name: 0 for name in PEACE_SHIELD_DURATIONS}))

    def test_invalid_shield_priority_and_12_hour_shield_are_rejected(self):
        with self.assertRaises(HTTPException):
            safe_options("shield", {"shield_priority": ["12-Hour Peace Shield"]})
        with self.assertRaises(HTTPException):
            safe_options("shield", {"shield_priority": ["2-Hour Peace Shield", "2-Hour Peace Shield"]})

    def test_live_march_counter_is_only_accepted_for_one_to_five_slots(self):
        self.assertEqual(
            parse_march_queue("Marches 3/5"),
            {"active_marches": 3, "max_marches": 5, "available_marches": 2},
        )
        self.assertEqual(
            parse_march_queue("2/3 active marches"),
            {"active_marches": 2, "max_marches": 3, "available_marches": 1},
        )
        self.assertIsNone(parse_march_queue("Marches 6/6"))
        self.assertIsNone(parse_march_queue("2/5"))
        self.assertIsNone(parse_march_queue("Marches 5/4"))

    def test_stamina_and_ap_bars_preserve_current_and_maximum(self):
        self.assertEqual(
            parse_reserve_bars("Stamina 120/120   AP: 18/30"),
            {
                "stamina": {"current": 120, "maximum": 120},
                "ap": {"current": 18, "maximum": 30},
            },
        )
        self.assertIsNone(parse_reserve_bars("Stamina unknown AP unknown")["stamina"])
        self.assertIsNone(parse_reserve_bars("Stamina unknown AP unknown")["ap"])

    def test_treasure_requires_all_seven_map_shards(self):
        complete = "M1 x1 M2 x1 M3 x1 M4 x2 M5 x1 M6 x3 M7 x1"
        parsed = parse_shard_inventory(complete)
        self.assertTrue(all(parsed[f"M{i}"] >= 1 for i in range(1, 8)))
        missing = parse_shard_inventory("M1 x1 M2 x1 M3 x1 M4 x2 M6 x3 M7 x1")
        self.assertFalse(all(missing[f"M{i}"] >= 1 for i in range(1, 8)))

    def test_owned_egg_count_requires_supported_duration_and_explicit_quantity(self):
        self.assertEqual(explicit_owned_egg_count("2h Egg x 4", "2h"), 4)
        self.assertEqual(explicit_owned_egg_count("4h owned 2", "4h"), 2)
        self.assertEqual(explicit_owned_egg_count("8h Egg x 0", "8h"), 0)
        self.assertEqual(explicit_owned_egg_count("24h Egg x 10", "24h"), 0)


    def test_loot_requirements_must_be_explicitly_all_checked(self):
        self.assertTrue(loot_requirements_verified("Loot Requirements\n✓ Power\n✓ Troop level\n✓ Dispatch key"))
        self.assertTrue(loot_requirements_verified("Loot Requirements: 3/3 requirements met"))
        self.assertFalse(loot_requirements_verified("Loot Requirements\n✓ Power\n☐ Troop level"))
        self.assertFalse(loot_requirements_verified("Loot Requirements\n✓ Power\nTroop level"))
        self.assertFalse(loot_requirements_verified("No requirements shown"))

    def test_loot_requirements_accept_escaped_line_breaks_but_fail_closed_on_unchecked_rows(self):
        self.assertTrue(loot_requirements_verified(r"Loot Requirements\n✓ Power\n✓ Troop level"))
        self.assertFalse(loot_requirements_verified(r"Loot Requirements\n✓ Power\nTroop level"))

    def test_mantis_reserve_preflight_requires_visible_stamina_and_ap_above_floors(self):
        below = reserve_floor_violations("Stamina 29/120 AP: 20/30")
        self.assertEqual(len(below), 1)
        self.assertIn("Stamina 29", below[0])
        self.assertEqual(reserve_floor_violations("Stamina 30/120 AP: 20/30"), [])
        missing = reserve_floor_violations("Stamina unknown AP unknown")
        self.assertEqual(len(missing), 2)
        self.assertEqual(reserve_floor_violations("Stamina unknown AP unknown", {"enabled": False}), [])

    def test_outbound_combat_or_scout_detection_requires_explicit_context(self):
        self.assertTrue(has_outbound_combat_or_scout("Scout march outbound"))
        self.assertTrue(has_outbound_combat_or_scout("Attack is marching to target"))
        self.assertFalse(has_outbound_combat_or_scout("Gathering resources 2/5"))


class EvolutionCaveFakeExecutor:
    def __init__(self, screens):
        self.screens = screens
        self.index = 0
        self.actions = []
        self.building_targets = []

    def _inspection(self):
        return self.screens[self.index]

    def _navigate_to_building(self, *_args):
        if len(_args) >= 5:
            self.building_targets.append(_args[4])
        return self._inspection()

    def _best_region(self, inspection, labels):
        for label in labels:
            found = next((item for item in inspection.get("regions", [])
                          if item.get("label") == label), None)
            if found is not None:
                return found
        return None

    def _find_same_row_action(self, inspection, row_labels, action_labels):
        return None

    def _tap_verified_region(self, *_args):
        # Signature: instance, routine, adb, serial, inspection, region, taps, stop_event
        region = _args[5]
        taps = _args[6]
        self.actions.append(region["label"])
        taps.append({"label": region["label"]})
        self.index = min(self.index + 1, len(self.screens) - 1)
        return self._inspection()


def _evolution_screen(text, regions=(), colors=None):
    image = Image.new("RGB", (100, 100), (0, 0, 0))
    for point, color in (colors or {}).items():
        image.putpixel(point, color)
    return {"text": text, "image": image, "regions": list(regions)}


class EvolutionCaveRoutineTests(unittest.TestCase):
    @staticmethod
    def _green_make(left=24):
        return {"label": "Make", "left": left, "top": 4, "width": 8, "height": 8}

    @staticmethod
    def _purple_claim():
        return {"label": "Claim", "left": 4, "top": 4, "width": 8, "height": 8}

    def test_legacy_claims_purple_completed_item_and_makes_only_with_100_resin(self):
        colors = {(8, 8): (150, 40, 190), (28, 8): (20, 200, 30)}
        screens = [
            _evolution_screen("Evolution Cave", [{"label": "Legacy", "left": 5, "top": 70, "width": 20, "height": 10}]),
            _evolution_screen("Common Exclusively Resin: 120", [self._purple_claim(), self._green_make()], colors),
            _evolution_screen("Common Exclusively Resin: 120", [self._green_make()], colors),
            _evolution_screen("Common Exclusively Resin: 20"),
        ]
        executor = EvolutionCaveFakeExecutor(screens)
        result = execute_evolution_cave_legacy(
            executor, {"id": "test"}, safe_options("evolution_cave_legacy", {}), "adb", "emulator-5554",
            None, lambda text: False,
        )
        self.assertEqual(executor.actions, ["Legacy", "Claim", "Make"])
        self.assertEqual(result["completed_actions"], [
            "Claim completed Legacy", "Make Legacy (120 Resin available)",
        ])
        self.assertNotIn("Speed Up Now", executor.actions)

    def test_legacy_never_makes_when_resin_is_below_100(self):
        screens = [
            _evolution_screen("Evolution Cave", [{"label": "Legacy", "left": 5, "top": 70, "width": 20, "height": 10}]),
            _evolution_screen("Common Exclusively Resin: 99", [self._green_make()], {(28, 8): (20, 200, 30)}),
            _evolution_screen("Resin: 99"),
        ]
        executor = EvolutionCaveFakeExecutor(screens)
        result = execute_evolution_cave_legacy(
            executor, {"id": "test"}, safe_options("evolution_cave_legacy", {}), "adb", "emulator-5554",
            None, lambda text: False,
        )
        self.assertEqual(executor.actions, ["Legacy"])
        self.assertEqual(result["completed_actions"], [])

    def test_odyssey_requires_stamina_enables_auto_claims_chest_and_never_uses_paid_controls(self):
        paid_regions = [
            {"label": "Quick Complete", "left": 70, "top": 2, "width": 20, "height": 8},
            {"label": "500 💎 Speed Up Now", "left": 70, "top": 12, "width": 25, "height": 8},
        ]
        screens = [
            _evolution_screen("Odyssey", [{"label": "Start", "left": 40, "top": 75, "width": 20, "height": 10}]),
            _evolution_screen("Stamina 1/26", [
                {"label": "Auto", "left": 82, "top": 10, "width": 10, "height": 8},
                {"label": "Odyssey", "left": 40, "top": 75, "width": 20, "height": 10},
            ]),
            _evolution_screen("Auto mode enabled Stamina 1/26 500 💎 Speed Up Now Quick Complete", [
                {"label": "Auto", "left": 82, "top": 10, "width": 10, "height": 8},
                {"label": "Odyssey", "left": 40, "top": 75, "width": 20, "height": 10},
                *paid_regions,
            ]),
            _evolution_screen("Auto mode enabled Stamina 0/26 20/20 500 💎 Speed Up Now Quick Complete", [
                {"label": "Odyssey Reward", "left": 42, "top": 42, "width": 16, "height": 16},
                *paid_regions,
            ]),
            _evolution_screen("Odyssey Reward Claim", [{"label": "Claim", "left": 42, "top": 75, "width": 16, "height": 10}]),
            _evolution_screen("Odyssey reward claimed"),
        ]
        executor = EvolutionCaveFakeExecutor(screens)
        result = execute_evolution_cave_odyssey(
            executor, {"id": "test"}, safe_options("evolution_cave_odyssey", {}), "adb", "emulator-5554",
            None, has_diamond_purchase_prompt,
        )
        self.assertEqual(executor.building_targets, ["Odyssey"])
        self.assertEqual(executor.actions, [
            "Start", "Auto", "Odyssey", "Odyssey Reward", "Claim",
        ])
        self.assertNotIn("Quick Complete", executor.actions)
        self.assertNotIn("500 💎 Speed Up Now", executor.actions)
        self.assertFalse(result["quick_complete_used"])
        self.assertIn("Open Odyssey Reward chest", result["completed_actions"])


class InsectFarmLarvaeFakeExecutor:
    def __init__(self):
        self.index = 0
        self.actions = []
        popup_image = Image.new("RGB", (100, 100), (0, 0, 0))
        popup_image.putpixel((50, 45), (190, 130, 35))
        self.screens = [
            {
                "text": "Nest HUD",
                "image": Image.new("RGB", (100, 100), (0, 0, 0)),
                "regions": [{"label": "Insect Farm", "left": 5, "top": 60, "width": 30, "height": 10}],
            },
            {
                "text": "Helped by Ally, larvae have increased by 500",
                "image": popup_image,
                "regions": [{"label": "Collect Larvae", "left": 40, "top": 40, "width": 20, "height": 10}],
            },
            {
                "text": "Insect Farm Collect All",
                "image": Image.new("RGB", (100, 100), (0, 0, 0)),
                "regions": [{"label": "Collect All", "left": 70, "top": 80, "width": 20, "height": 10}],
            },
            {
                "text": "Insect Farm collection complete",
                "image": Image.new("RGB", (100, 100), (0, 0, 0)),
                "regions": [],
            },
        ]

    def _capture_inspection(self, *_args):
        return self.screens[self.index]

    def _best_region(self, inspection, labels):
        return next((region for region in inspection["regions"] if region.get("label") in labels), None)

    def _tap_verified_region(self, _instance_id, _routine, _adb, _serial, _inspection, region, taps, _stop):
        self.actions.append(region["label"])
        taps.append({"label": region["label"]})
        self.index = min(self.index + 1, len(self.screens) - 1)
        return self._capture_inspection()


class InsectFarmLarvaePopupTests(unittest.TestCase):
    def test_collect_larvae_gold_popup_is_claimed_before_collect_all(self):
        executor = InsectFarmLarvaeFakeExecutor()
        result = execute_insect_farm(
            executor, {"id": "test-nest"},
            {
                "collect_all_finished_eggs": True,
                "claim_permanent_hatch_card_reward": False,
                "hatch_eggs": False,
                "visit_helps": False,
            },
            "adb", "emulator-5554", None, lambda _text: False,
        )
        self.assertEqual(executor.actions, ["Insect Farm", "Collect Larvae", "Collect All"])
        self.assertEqual(
            result["completed_actions"],
            ["Collect Larvae alliance bonus", "Collect All"],
        )

class HatcheryFakeExecutor:
    def __init__(self):
        self.active_tab = None
        self.visited_tabs = set()
        self.remaining = {"Basic Hatch": 5, "Regal Hatch": 1, "Superior Hatch": 1}
        self.free_taps = {"Basic Hatch": 0, "Regal Hatch": 0, "Superior Hatch": 0}

    def _inspection(self):
        return {"text": "Skip Animation ✓"}

    def _navigate_to_building(self, instance_id, routine, adb_path, adb_serial, building, taps, stop_event):
        return self._inspection()

    def _best_region(self, inspection, labels):
        for label in labels:
            if label in self.remaining and label not in self.visited_tabs:
                return {"label": label}
            if label == "Free Hatch" and self.active_tab and self.remaining[self.active_tab] > 0:
                return {"label": "Free Hatch"}
        return None

    def _tap_verified_region(self, instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event):
        label = region["label"]
        taps.append({"label": label})
        if label in self.remaining:
            self.active_tab = label
            self.visited_tabs.add(label)
        elif label == "Free Hatch":
            self.remaining[self.active_tab] -= 1
            self.free_taps[self.active_tab] += 1
        return self._inspection()


class HatcheryFreeAttemptTests(unittest.TestCase):
    def test_hatchery_uses_each_remaining_free_attempt_up_to_configured_daily_caps(self):
        executor = HatcheryFakeExecutor()
        result = execute_hatchery(
            executor, {"id": "test-nest"},
            {
                "skip_animation": True,
                "basic_free_hatches": 5,
                "regal_free_hatches": 1,
                "superior_free_hatches": 1,
                "hatch_owned_eggs": False,
            },
            adb_path="adb", adb_serial="emulator-5554",
            stop_event=None, diamond_guard=lambda text: False,
        )
        self.assertEqual(executor.free_taps, {"Basic Hatch": 5, "Regal Hatch": 1, "Superior Hatch": 1})
        self.assertEqual(len(result["taps"]), 10)
        self.assertEqual(len(result["free_hatches_completed"]), 3)



if __name__ == "__main__":
    unittest.main()
