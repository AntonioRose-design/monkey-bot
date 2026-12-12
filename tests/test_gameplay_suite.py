import unittest

from fastapi import HTTPException

from app.automation import PEACE_SHIELD_DURATIONS, safe_options
from app.gameplay_suite import (
    explicit_owned_egg_count,
    has_outbound_combat_or_scout,
    loot_requirements_verified,
    parse_march_queue,
    parse_reserve_bars,
    parse_shard_inventory,
    parse_shield_inventory,
    execute_hatchery,
    reserve_floor_violations,
    select_owned_shield,
)


class GameplaySuiteParsingTests(unittest.TestCase):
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
