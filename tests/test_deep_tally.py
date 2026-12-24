import unittest
from types import SimpleNamespace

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


def _region(label, cx, cy, confidence=92):
    """Synthetic OCR region on a 900x1600 frame, centered at (cx, cy)."""
    return {"label": label, "left": int(cx * 900) - 30, "top": int(cy * 1600) - 20,
            "width": 60, "height": 40, "confidence": confidence}


def _nest_frame(bag_cx=0.56, scene="unknown"):
    """Nest HUD as live OCR sees it: bottom anchors + clipped Entrance launcher.

    Scene is deliberately "unknown" (the diagnostic bundle's confidence-0
    frame): bottom anchors alone must carry nest verification, and the
    Entrance launcher must not disqualify it.
    """
    regions = [
        _region("Queen", 0.10, 0.96), _region("Quests", 0.30, 0.96),
        _region("Bag", bag_cx, 0.96), _region("Mail", 0.76, 0.96),
        _region("Entra...", 0.73, 0.10),
    ]
    return {"text": "Queen Quests Bag Mail Entra... Commander Power Food Leaf Water",
            "image": SimpleNamespace(width=900, height=1600),
            "scene": scene, "regions": regions}


def _bag_frame():
    return {"text": "Bag", "image": SimpleNamespace(width=900, height=1600),
            "scene": "unknown", "regions": [_region("Bag", 0.50, 0.04)]}


def _tally_frame(text):
    return {"text": text, "image": SimpleNamespace(width=900, height=1600),
            "scene": "unknown",
            "regions": [_region("Resource", 0.30, 0.15), _region("Speed", 0.70, 0.15)]}


class DeepTallyStateMachineTests(unittest.TestCase):
    def test_scans_bag_chart_resource_and_speed_tabs_then_closes_to_nest(self):
        frames = iter([
            _nest_frame(),
            _bag_frame(),
            _tally_frame("Resource and Speed \u2191 Tally Item Quantity Total Resources Total Resource Box\nFood 1 2 3"),
            _tally_frame("Resource and Speed \u2191 Tally Generic Speed \u2191 1d 2hrs 3mins Building Speed \u2191 1d"),
            _bag_frame(),
            _nest_frame(),
        ])
        taps = []
        sleeps = []
        result = DeepTallyStateMachine(
            lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=sleeps.append
        ).run()
        # Bag tap x is the OCR-located anchor (0.56), not the old blind
        # 0.545; Speed tap is the OCR-located tab (0.70, 0.15).
        self.assertEqual(taps, [
            (0.56, 0.935), (0.835, 0.045), (0.70, 0.15),
            (0.92, 0.045), (0.92, 0.045),
        ])
        self.assertEqual(sleeps, [0.45, 0.45, 0.35, 0.35, 0.35])
        self.assertTrue(result["verified"])
        self.assertTrue(result["returned_to_nest"])
        self.assertEqual(result["resources"]["food"]["total_resource_box"], 3)
        self.assertEqual(result["speed_seconds"]["generic speed \u2191"], 93780)

    def test_clears_entrance_screen_before_opening_bag(self):
        # Entrance *screen*: Entrance text, no bottom nav.
        entrance = {"text": "Entrance", "image": SimpleNamespace(width=900, height=1600),
                    "scene": "entrance", "regions": [_region("Entrance", 0.50, 0.08)]}
        frames = iter([
            entrance,
            _nest_frame(),
            _bag_frame(),
            _tally_frame("Resource and Speed \u2191 Tally Item Quantity Total Resources"),
            _tally_frame("Speed \u2191 Generic Speed \u2191 1h Building Speed \u2191 2h"),
            _bag_frame(),
            _nest_frame(),
        ])
        taps = []
        DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps[0], (0.075, 0.042))
        self.assertEqual(taps[1], (0.56, 0.935))

    def test_missed_bag_tap_makes_zero_top_right_taps(self):
        # Regression: the tap misses, the frame is still the nest HUD whose
        # bottom label reads "Bag" and whose Entrance launcher sits at
        # ~(0.73, 0.10). The old \\bbag\\b check passed and the chart/Speed
        # taps landed on Entrance. Now: raise, with no top-right tap at all.
        frames = iter([_nest_frame(), _nest_frame()])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "Bag tap missed.*still on nest HUD"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps, [(0.56, 0.935)])
        self.assertTrue(all(y >= 0.85 for _, y in taps), f"top-right tap leaked: {taps}")

    def test_bag_not_ocr_located_fails_closed_with_zero_taps(self):
        frame = _nest_frame()
        frame["regions"] = [r for r in frame["regions"] if r["label"] != "Bag"]
        frame["text"] = "Queen Quests Mail Entra... Food Leaf"
        taps = []
        with self.assertRaisesRegex(RuntimeError, "refused a blind Bag tap"):
            DeepTallyStateMachine(lambda: frame, lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps, [])

    def test_entrance_visible_on_bag_frame_blocks_chart_tap(self):
        bag = _bag_frame()
        bag["text"] = "Bag Entrance"
        bag["regions"].append(_region("Entrance", 0.73, 0.10))
        frames = iter([_nest_frame(), bag])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "Bag tap missed"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertTrue(all(y >= 0.85 for _, y in taps), f"top-right tap leaked: {taps}")

    def test_bag_anchor_outside_nav_order_is_refused(self):
        # Bag OCR'd left of Quests is a misread, not the nav control.
        frames = iter([_nest_frame(bag_cx=0.20)])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "not right of Quests|outside the bottom-nav"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps, [])

    def test_stops_when_bag_header_is_not_verified(self):
        popup = {"text": "Unexpected popup", "image": SimpleNamespace(width=900, height=1600),
                 "scene": "popup", "regions": []}
        frames = iter([_nest_frame(), popup])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "Bag tap missed"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertTrue(all(y >= 0.85 for _, y in taps))

    def test_unknown_non_nest_screen_never_receives_top_left_tap(self):
        frames = iter([{"text": "Unknown", "image": SimpleNamespace(width=900, height=1600),
                        "scene": "unknown", "regions": []}])
        taps = []
        with self.assertRaisesRegex(RuntimeError, "refused a back tap"):
            DeepTallyStateMachine(lambda: next(frames), lambda x, y: taps.append((x, y)), sleep=lambda _: None).run()
        self.assertEqual(taps, [])

    def test_operator_stop_is_honored_before_any_tap(self):
        taps = []
        with self.assertRaisesRegex(RuntimeError, "stopped by operator"):
            DeepTallyStateMachine(lambda: {}, lambda *xy: taps.append(xy), lambda: True).run()
        self.assertEqual(taps, [])
