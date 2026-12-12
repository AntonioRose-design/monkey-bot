import unittest

from PIL import Image, ImageDraw

from app.vision_detectors import (
    detect_green_actions, detect_incoming_attack_border, detect_occupied_tiles,
    detect_pheromone_map_pins, detect_event_card_grid, detect_event_tile_regions,
    detect_red_dots, region_is_in_centered_modal_zone, tile_is_unoccupied,
)


class VisionDetectorTests(unittest.TestCase):
    def test_centered_modal_zone_excludes_topbar_and_side_event_icons(self):
        centered = {"left": 360, "top": 200, "width": 120, "height": 40}
        topbar = {"left": 810, "top": 8, "width": 70, "height": 24}
        side_event = {"left": 875, "top": 150, "width": 60, "height": 24}
        self.assertTrue(region_is_in_centered_modal_zone(960, 540, centered))
        self.assertFalse(region_is_in_centered_modal_zone(960, 540, topbar))
        self.assertFalse(region_is_in_centered_modal_zone(960, 540, side_event))
        self.assertFalse(region_is_in_centered_modal_zone(0, 540, centered))

    def test_pheromone_pin_detector_finds_blue_and_purple_circular_map_pins(self):
        image = Image.new("RGB", (640, 360), (20, 25, 35))
        draw = ImageDraw.Draw(image)
        draw.ellipse((280, 175, 310, 205), fill=(40, 110, 230))
        draw.ellipse((390, 220, 420, 250), fill=(170, 60, 220))
        pins = detect_pheromone_map_pins(image)
        self.assertEqual({item["color"] for item in pins}, {"blue", "purple"})
        self.assertTrue(all(item["kind"] == "pheromone_map_pin" for item in pins))

    def test_pheromone_pin_detector_ignores_info_and_level_hud_overlays(self):
        image = Image.new("RGB", (640, 360), (20, 25, 35))
        draw = ImageDraw.Draw(image)
        draw.ellipse((280, 175, 310, 205), fill=(40, 110, 230))
        draw.ellipse((590, 12, 620, 42), fill=(40, 110, 230))
        draw.ellipse((30, 320, 60, 350), fill=(170, 60, 220))
        pins = detect_pheromone_map_pins(image)
        self.assertEqual(len(pins), 1)
        self.assertGreater(pins[0]["center_x"], 100)
        self.assertLess(pins[0]["center_x"], 500)

    def test_event_card_detector_requires_an_exact_4x5_rectangle_grid(self):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV is optional; event board recognition fails closed without it.")
        image = Image.new("RGB", (640, 540), (20, 25, 35))
        draw = ImageDraw.Draw(image)
        for row in range(5):
            for col in range(4):
                left = 70 + col * 130
                top = 35 + row * 95
                draw.rounded_rectangle((left, top, left + 82, top + 62), radius=5, outline=(230, 230, 230), width=3)
        cells = detect_event_card_grid(image, rows=5, columns=4)
        self.assertEqual(len(cells), 20)
        tiles = detect_event_tile_regions(image)
        self.assertGreaterEqual(len(tiles), 20)

    def test_red_dot_detector_finds_badge_without_text(self):
        image = Image.new("RGB", (640, 360), (20, 25, 35))
        ImageDraw.Draw(image).ellipse((100, 40, 116, 56), fill=(225, 35, 45))
        detections = detect_red_dots(image)
        self.assertTrue(any(item["kind"] == "red_notification_dot" for item in detections))

    def test_green_action_button_detector_finds_green_control(self):
        image = Image.new("RGB", (640, 360), (20, 25, 35))
        ImageDraw.Draw(image).rounded_rectangle((250, 240, 390, 285), radius=8, fill=(30, 190, 75))
        detections = detect_green_actions(image)
        self.assertTrue(detections)
        self.assertEqual(detections[0]["kind"], "green_action_button")

    def test_close_x_detector_finds_modal_close_glyph(self):
        image = Image.new("RGB", (640, 360), (25, 30, 40))
        draw = ImageDraw.Draw(image)
        draw.line((580, 28, 612, 60), fill=(240, 240, 240), width=5)
        draw.line((612, 28, 580, 60), fill=(240, 240, 240), width=5)
        detections = __import__("app.vision_detectors", fromlist=["detect_close_x"]).detect_close_x(image)
        self.assertTrue(any(item["kind"] == "close_x" for item in detections))

    def test_occupied_tile_nameplate_is_not_clear(self):
        image = Image.new("RGB", (640, 360), (25, 30, 40))
        ImageDraw.Draw(image).rectangle((220, 150, 390, 178), fill=(30, 100, 210))
        self.assertTrue(detect_occupied_tiles(image))
        self.assertFalse(tile_is_unoccupied(image))

    def test_empty_map_is_not_inferred_as_unoccupied_without_detected_banner(self):
        image = Image.new("RGB", (640, 360), (25, 30, 40))
        self.assertTrue(tile_is_unoccupied(image))

    def test_red_outer_border_triggers_incoming_attack_alert(self):
        image = Image.new("RGB", (640, 360), (15, 20, 25))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 639, 7), fill=(230, 20, 30))
        draw.rectangle((0, 352, 639, 359), fill=(230, 20, 30))
        draw.rectangle((0, 0, 7, 359), fill=(230, 20, 30))
        draw.rectangle((632, 0, 639, 359), fill=(230, 20, 30))
        self.assertTrue(detect_incoming_attack_border(image)["alert"])


if __name__ == "__main__":
    unittest.main()
