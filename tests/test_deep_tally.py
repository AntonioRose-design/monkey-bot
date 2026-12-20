import unittest

from app.deep_tally import DeepTallyStateMachine, parse_speed_durations, parse_tally_amount_rows, parse_deep_tally


class DeepTallyParsingTests(unittest.TestCase):
    def test_resource_quantity_total_and_box_columns(self):
        parsed = parse_tally_amount_rows(
            "Food 12,345 67,890 1.2M\nLeaf 2K 3K 4K\n"
            "Water 10 20 30\nFungus 1M 2M 3M"
        )
        self.assertEqual(parsed["food"], {
            "item_quantity": 12345, "total_resources": 67890, "total_resource_box": 1200000,
        })
        self.assertEqual(parsed["leaf"]["total_resource_box"], 4000)

    def test_speed_durations_are_normalized_to_seconds(self):
        parsed = parse_speed_durations(
            "Generic Speed ↑ 2d 3hrs 4mins\n"
            "Building Speed ↑ 1d 2hr 5min\n"
            "Research Speed ↑ 8hrs\nTraining Speed ↑ 45mins\nHeal Speed ↑ 30min"
        )
        self.assertEqual(parsed["generic speed ↑"], 183840)
        self.assertEqual(parsed["building speed ↑"], 93900)
        self.assertEqual(parsed["research speed ↑"], 28800)
        self.assertEqual(parsed["training speed ↑"], 2700)
        self.assertEqual(parsed["heal speed ↑"], 1800)

    def test_missing_rows_remain_explicitly_unknown(self):
        parsed = parse_deep_tally("Food 10 20 30", "Generic Speed ↑ 1h")
        self.assertEqual(parsed["resources"]["stamina"]["item_quantity"], None)
        self.assertEqual(parsed["speed_seconds"]["generic speed ↑"], 3600)


if __name__ == "__main__":
    unittest.main()


class DeepTallyStateMachineTests(unittest.TestCase):
    def test_scans_bag_chart_resource_and_speed_tabs_then_closes_to_nest(self):
        frames = iter([
            {"text": "Nest HUD Food Leaf Water Fungus", "image": object(), "scene": "nest_overview"},
            {"text": "Bag", "image": object(), "scene": "bag"},
            {"text": "Resource and Speed ↑ Tally Item Quantity Total Resources Total Resource Box\\nFood 1 2 3", "image": object(), "scene": "resource_tally"},
            {"text": "Resource and Speed ↑ Tally Generic Speed ↑ 1d 2hrs 3mins", "image": object(), "scene": "speed_tally"},
            {"text": "Nest HUD Queen Food Leaf", "screen_state": "nest_overview", "image": object()},
        ])
        taps = []
        sleeps = []
        result = DeepTallyStateMachine(
            lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=sleeps.append
        ).run()
        self.assertEqual(taps, [
            (0.545, 0.945), (0.835, 0.045), (0.72, 0.15),
            (0.92, 0.045), (0.92, 0.045),
        ])
        self.assertEqual(sleeps, [0.45, 0.45, 0.35, 0.35])
        self.assertTrue(result["verified"])
        self.assertTrue(result["returned_to_nest"])
        self.assertEqual(result["resources"]["food"]["total_resource_box"], 3)
        self.assertEqual(result["speed_seconds"]["generic speed ↑"], 93780)

    def test_clears_entrance_before_opening_bag(self):
        frames = iter([
            {"text": "Entrance", "image": object(), "scene": "entrance"},
            {"text": "Nest HUD Food Leaf Water", "image": object(), "scene": "nest_hud"},
            {"text": "Bag", "image": object(), "scene": "bag"},
            {"text": "Resource and Speed ↑ Tally Item Quantity Total Resources", "image": object()},
            {"text": "Speed ↑ Generic Speed ↑ 1h", "image": object()},
            {"text": "Nest HUD Food Leaf", "image": object(), "scene": "nest_hud"},
        ])
        taps = []
        DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps[0], (0.075, 0.042))
        self.assertEqual(taps[1], (0.545, 0.945))

    def test_stops_when_bag_header_is_not_verified(self):
        frames = iter([
            {"text": "Nest HUD Food Leaf", "image": object(), "scene": "nest_hud"},
            {"text": "Unexpected popup", "image": object(), "scene": "popup"},
        ])
        with self.assertRaisesRegex(RuntimeError, "Bag header was not OCR-verified"):
            DeepTallyStateMachine(lambda: next(frames), lambda *_: None, sleep=lambda _: None).run()

    def test_unknown_non_nest_screen_never_receives_top_left_tap(self):
        frames = iter([{"text": "Unknown", "image": object(), "scene": "unknown"}])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "refused a back tap"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps, [])

    def test_operator_stop_is_honored_before_any_tap(self):
        taps = []
        with self.assertRaisesRegex(RuntimeError, "stopped by operator"):
            DeepTallyStateMachine(lambda: {}, lambda *xy: taps.append(xy), lambda: True).run()
        self.assertEqual(taps, [])
