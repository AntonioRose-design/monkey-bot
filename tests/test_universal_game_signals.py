import unittest

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

from app.universal_game_signals import (
    button_cost_safe, detect_action_buttons, detect_notification_badges,
)


@unittest.skipIf(cv2 is None or np is None, "OpenCV and NumPy are required")
class UniversalGameSignalTests(unittest.TestCase):
    def test_button_cost_safety_is_scoped_to_button_text(self):
        self.assertTrue(button_cost_safe("Claim"))
        self.assertTrue(button_cost_safe("Collect"))
        for text in ("$4.99", "USD 5", "Buy", "Top-up", "💎 50"):
            with self.subTest(text=text):
                self.assertFalse(button_cost_safe(text))

    def test_badge_detector_finds_red_dot_and_excludes_avatar_corner(self):
        image = np.zeros((400, 700, 3), dtype=np.uint8)
        cv2.circle(image, (30, 30), 9, (0, 0, 255), -1)
        cv2.circle(image, (350, 100), 9, (0, 0, 255), -1)
        rows = detect_notification_badges(image)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "red_dot")
        self.assertEqual(rows[0]["center_x"], 350)

    def test_action_detector_ocr_is_limited_to_button_crop_and_rejects_price(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        cv2.rectangle(image, (230, 260), (410, 310), (0, 190, 0), -1)
        seen = []

        def ocr(crop):
            seen.append(crop.shape[:2])
            return "Claim $4.99"

        buttons = detect_action_buttons(image, ocr=ocr)
        self.assertTrue(buttons)
        self.assertTrue(seen)
        self.assertTrue(all(button["tap_approved"] is False for button in buttons))

    def test_action_detector_fails_closed_when_button_ocr_is_unavailable(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        cv2.rectangle(image, (230, 260), (410, 310), (0, 190, 0), -1)
        buttons = detect_action_buttons(image)
        self.assertTrue(buttons)
        self.assertTrue(all(button["tap_approved"] is False for button in buttons))


if __name__ == "__main__":
    unittest.main()
