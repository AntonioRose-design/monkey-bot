import unittest

from PIL import Image, ImageDraw

from app.vision_detectors import (
    detect_green_actions, detect_incoming_attack_border, detect_occupied_tiles,
    detect_pheromone_map_pins, detect_event_card_grid, detect_event_tile_regions,
    detect_red_dots, region_is_in_centered_modal_zone, tile_is_unoccupied,
    detect_pet_food_bag_badges, detect_society_simulation_cells,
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
        image = Image.new("RGB", (640, 700), (20, 25, 35))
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

    def test_pet_food_badge_detector_finds_only_lower_strip_owned_pet_badges(self):
        image = Image.new("RGB", (640, 720), (18, 24, 34))
        draw = ImageDraw.Draw(image)
        draw.ellipse((90, 620, 120, 646), fill=(18, 82, 240))
        draw.ellipse((260, 620, 290, 646), fill=(18, 82, 240))
        draw.ellipse((590, 620, 620, 646), fill=(18, 82, 240))  # locked far-right slot
        draw.ellipse((400, 90, 430, 120), fill=(18, 82, 240))   # non-pet HUD icon
        badges = detect_pet_food_bag_badges(image)
        self.assertEqual(len(badges), 2)
        self.assertTrue(all(item["kind"] == "pet_food_bag_badge" for item in badges))
        self.assertTrue(all(item["label"] == "Pet Food Bag Badge" for item in badges))
        self.assertTrue(all(item["center_y"] > 500 for item in badges))
        self.assertTrue(all(item["center_x"] < 565 for item in badges))

    def test_society_simulation_detector_returns_exact_7_by_9_cells_and_tile_signatures(self):
        image = Image.new("RGB", (900, 700), (22, 28, 35))
        draw = ImageDraw.Draw(image)
        bounds = {"left": 20, "top": 35, "width": 855, "height": 630}
        cell_w = bounds["width"] / 9
        cell_h = bounds["height"] / 7
        pattern = [
            (235, 80, 45), (32, 185, 210), (210, 190, 42),
            (80, 200, 90), (180, 70, 210), (34, 120, 230),
        ]
        for row, column in ((0, 0), (0, 1)):
            left = bounds["left"] + round(column * cell_w)
            top = bounds["top"] + round(row * cell_h)
            right = bounds["left"] + round((column + 1) * cell_w)
            bottom = bounds["top"] + round((row + 1) * cell_h)
            draw.rectangle((left + 8, top + 8, right - 8, bottom - 8), fill=(28, 34, 43))
            for index, color in enumerate(pattern):
                x1 = left + 15 + index * 11
                draw.rectangle((x1, top + 18, x1 + 7, bottom - 18), fill=color)
        cells = detect_society_simulation_cells(image, bounds)
        self.assertEqual(len(cells), 63)
        occupied = [cell for cell in cells if cell["occupied"]]
        self.assertEqual({(cell["row"], cell["column"]) for cell in occupied},
                         {(0, 0), (0, 1)})
        self.assertEqual(occupied[0]["signature"], occupied[1]["signature"])
        self.assertIsNone(next(cell for cell in cells if cell["row"] == 3 and cell["column"] == 4)["signature"])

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

    def test_close_x_detector_bright_edge_frame_does_not_index_out_of_bounds(self):
        # Regression: sampling margin was 5px but probes reach radius 8, so
        # bright pixels near a border-touching zone raised IndexError.
        detect_close_x = __import__("app.vision_detectors", fromlist=["detect_close_x"]).detect_close_x
        for size in [(900, 1600), (641, 361), (320, 240), (64, 64), (20, 20)]:
            with self.subTest(size=size):
                detections = detect_close_x(Image.new("RGB", size, (255, 255, 255)))
                self.assertIsInstance(detections, list)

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
