import unittest

from app.auto_explorer import (
    BUILDING_EXPLORATION_TARGETS, EXPLORE_TARGETS, anchor_to_pixel,
    building_drawer_visible, building_go_region, has_spend_hazard,
    normalized_anchor, safe_ocr_region,
)


def region(label, left, top, width=50, height=24, confidence=96):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


class AutoExplorerTests(unittest.TestCase):
    def test_exploration_catalog_includes_all_named_buildings(self):
        self.assertEqual(len(BUILDING_EXPLORATION_TARGETS), 13)
        self.assertEqual(len(EXPLORE_TARGETS), 20)
        self.assertIn("Melee Barracks", BUILDING_EXPLORATION_TARGETS)
        self.assertIn("Resource Silos", BUILDING_EXPLORATION_TARGETS)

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


if __name__ == "__main__":
    unittest.main()
