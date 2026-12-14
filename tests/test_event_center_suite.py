import unittest

from PIL import Image, ImageDraw

from app.event_center_suite import (
    BLOCKED_EVENT_LABELS,
    EVENT_MODULES_BY_TAB,
    EVENT_OPTION_KEYS,
    event_handler_for,
    event_module_enabled,
    event_paid_surface_reason,
    event_safe_context_text,
    parse_attempts_left,
    parse_cookie_coordinates,
    parse_free_attempts,
    parse_hammer_count,
    parse_key_count,
    parse_stage_number,
    parse_tray_count,
    plan_memory_pair,
    choose_matching_triple,
    crop_card64,
    dhash64,
    tile_signature64,
    match_quiz_answer,
)


class EventCenterSuiteTests(unittest.TestCase):
    def test_regular_and_holiday_module_registry_contains_all_requested_events(self):
        self.assertEqual(
            EVENT_MODULES_BY_TAB["Regular Events"],
            ("Specialized Ant Operation", "Bug Flipper", "Food Tussle", "Strike First", "Alliance Flag Capture", "Personal Activity", "Improve Specialized Ant", "Ant Quiz"),
        )
        self.assertEqual(
            EVENT_MODULES_BY_TAB["Holiday Events"],
            ("Dream Manor", "Lucky Gold Egg", "Lucky Gold Egg Pass", "Aggression", "Rare Hatchery"),
        )
        for event in EVENT_MODULES_BY_TAB["Regular Events"] + EVENT_MODULES_BY_TAB["Holiday Events"]:
            self.assertIsNotNone(event_handler_for(event))

    def test_each_event_name_uses_its_own_matrix_option_and_egg_pass_share_one_toggle(self):
        self.assertEqual(len(EVENT_OPTION_KEYS), 13)
        option_names = set(EVENT_OPTION_KEYS.values())
        self.assertEqual(len(option_names), 12)
        defaults = {key: True for key in option_names}
        for event_name in EVENT_MODULES_BY_TAB["Regular Events"] + EVENT_MODULES_BY_TAB["Holiday Events"]:
            self.assertTrue(event_module_enabled(event_name, defaults), event_name)
            option_key = EVENT_OPTION_KEYS[event_name]
            disabled = dict(defaults)
            disabled[option_key] = False
            self.assertFalse(event_module_enabled(event_name, disabled), event_name)
        self.assertEqual(
            EVENT_OPTION_KEYS["Lucky Gold Egg"],
            EVENT_OPTION_KEYS["Lucky Gold Egg Pass"],
        )
        self.assertTrue(event_module_enabled("Legacy Rotating Event", {}))

    def test_ant_quiz_answer_match_requires_exact_bank_question_and_visible_choice(self):
        bank = {"what is the katydid": "leaf mimic"}
        self.assertEqual(match_quiz_answer("What is the Katydid?", ["Leaf Mimic", "Worker Ant"], bank), "Leaf Mimic")
        self.assertIsNone(match_quiz_answer("What is the katydid?", ["Worker Ant"], bank))
        self.assertIsNone(match_quiz_answer("Unknown question", ["Leaf Mimic"], bank))
        self.assertIsNone(match_quiz_answer("What is the katydid?", ["Leaf Mimic"], {}))

    def test_free_attempt_and_stage_parsers_are_explicit_and_bounded(self):
        self.assertEqual(parse_free_attempts("Free 5/5"), {"remaining": 5, "maximum": 5})
        self.assertEqual(parse_free_attempts("Free: 0/5"), {"remaining": 0, "maximum": 5})
        self.assertIsNone(parse_free_attempts("Attempts left: 5"))
        self.assertIsNone(parse_free_attempts("Free 6/5"))
        self.assertIsNone(parse_free_attempts("Free 1/99"))
        self.assertEqual(parse_attempts_left("Cookie • Attempts left: 5"), 5)
        self.assertEqual(parse_attempts_left("Attempts left 0"), 0)
        self.assertIsNone(parse_attempts_left("Attempts left 99"))
        self.assertEqual(parse_stage_number("Bug Flipper • Stage 4"), 4)
        self.assertIsNone(parse_stage_number("Stage 5"))

    def test_cookie_coordinates_and_owned_hammers_and_keys_are_parsed(self):
        self.assertEqual(parse_cookie_coordinates("Cookie Coordinates: (123, 456)"), (123, 456))
        self.assertEqual(parse_cookie_coordinates("Cookie Coordinates: 123,456"), (123, 456))
        self.assertIsNone(parse_cookie_coordinates("Cookie Coordinates: (123, 99999)"))
        self.assertEqual(parse_hammer_count("Hammers: 8"), 8)
        self.assertEqual(parse_hammer_count("🔨 > 3"), 3)
        self.assertEqual(parse_key_count("Keys: 2"), 2)
        self.assertEqual(parse_key_count("🔑 > 1"), 1)
        self.assertIsNone(parse_hammer_count("Hammers unknown"))

    def test_dream_manor_tray_count_is_never_inferred(self):
        self.assertEqual(parse_tray_count("Tray: 5/7"), 5)
        self.assertEqual(parse_tray_count("6/7 slots"), 6)
        self.assertIsNone(parse_tray_count("Tray full"))
        self.assertIsNone(parse_tray_count("8/7 slots"))

    def test_bug_flipper_pair_planner_requires_exactly_twenty_cards_and_ten_pairs(self):
        values = [f"{index:016x}" for index in range(10) for _ in range(2)]
        pairs = plan_memory_pair(values)
        self.assertEqual(len(pairs), 10)
        self.assertTrue(all(len(pair) == 2 for pair in pairs))
        with self.assertRaisesRegex(ValueError, "exactly 20"):
            plan_memory_pair(values[:-1])
        with self.assertRaisesRegex(ValueError, "exactly one pair"):
            plan_memory_pair([f"{index:016x}" for index in range(20)])

    def test_dream_manor_planner_only_returns_a_matching_triple_and_respects_tray_cap(self):
        values = ["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "aaaaaaaaaaaaaaaa", "cccccccccccccccc", "aaaaaaaaaaaaaaaa"]
        self.assertEqual(choose_matching_triple(values, 5), (0, 2, 4))
        self.assertIsNone(choose_matching_triple(values[1:], 5))
        with self.assertRaisesRegex(ValueError, "seven-slot"):
            choose_matching_triple(values, 8)

    def test_64px_crop_hash_and_color_cluster_signature_are_stable(self):
        image = Image.new("RGB", (100, 100), (210, 80, 35))
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 30, 70, 70), fill=(245, 225, 40))
        box = {"left": 20, "top": 20, "width": 60, "height": 60}
        crop = crop_card64(image, box)
        self.assertEqual(crop.size, (64, 64))
        self.assertRegex(dhash64(crop), r"^[0-9a-f]{16}$")
        self.assertRegex(tile_signature64(crop), r"^[0-9a-f]{18}$")
        with self.assertRaises(ValueError):
            crop_card64(image, {"left": 1, "top": 1, "width": 5, "height": 5})

    def test_paid_event_targets_are_blocked_but_safe_claim_text_can_be_normalized(self):
        for label in ("Advance", "Unlock", "Buy Pack", "Go", "+", "Confirm"):
            self.assertIn(label, BLOCKED_EVENT_LABELS)
        self.assertIsNotNone(event_paid_surface_reason("Buy & Use 50 Diamonds"))
        self.assertIsNone(event_paid_surface_reason("Aggression • Quest • Claim All"))
        safe = event_safe_context_text(
            "Lucky Gold Egg Pass\n$9.99 Unlock\nMake a top-up • Go\nClaim All\n"
        )
        self.assertIn("Lucky Gold Egg", safe)
        self.assertIn("Claim All", safe)
        self.assertNotIn("$9.99", safe)
        self.assertNotIn("Make a top-up", safe)


if __name__ == "__main__":
    unittest.main()
