"""Daily Login Gift Center recovery fixtures.

Live failure (2026-12-21 Run Now): Ladybug tap sent, then "did not
reach the verified Gift Center surface after three animation checks",
telemetry failure_code=unknown, daily_login_rewards 0% (unknown x2).
Also detect_close_x IndexError crashing brain preflight.
"""
import unittest

from PIL import Image, ImageDraw

from app.telemetry import failure_code_for
from app.vision_detectors import detect_close_x
from app.vision_verifier import (
    classify_daily_login_scene,
    daily_login_already_claimed_evidence,
    gift_center_context_evidence,
    nest_hud_gift_center_ladybug_anchor,
)


def _ladybug_at(cx, cy, scene="nest_hud", size=(1000, 1000)):
    image = Image.new("RGB", size, "black")
    draw = ImageDraw.Draw(image)
    draw.ellipse((cx - 17, cy - 8, cx - 2, cy + 7), fill=(225, 35, 45))
    draw.ellipse((cx, cy - 10, cx + 17, cy + 10), fill=(235, 165, 35))
    return {"image": image, "vision_intelligence_v4": {"scene": scene}, "regions": []}


class LadybugAnchorTests(unittest.TestCase):
    def test_tap_lands_on_detected_badge_at_verified_position(self):
        anchor = nest_hud_gift_center_ladybug_anchor(_ladybug_at(847, 328))
        self.assertIsNotNone(anchor)
        self.assertAlmostEqual((anchor["left"] + anchor["width"] / 2) / 1000, 0.85, delta=0.01)
        self.assertAlmostEqual((anchor["top"] + anchor["height"] / 2) / 1000, 0.328, delta=0.01)

    def test_tap_lands_on_detected_badge_at_top_right_rail(self):
        # Regression: detection crop was top-right but the tap box was
        # fixed at (.85, .34); the tap must follow the detected badge.
        anchor = nest_hud_gift_center_ladybug_anchor(_ladybug_at(915, 175))
        self.assertIsNotNone(anchor)
        self.assertAlmostEqual((anchor["left"] + anchor["width"] / 2) / 1000, 0.915, delta=0.02)
        self.assertAlmostEqual((anchor["top"] + anchor["height"] / 2) / 1000, 0.175, delta=0.02)

    def test_refuses_non_nest_scene_even_with_badge_visible(self):
        self.assertIsNone(
            nest_hud_gift_center_ladybug_anchor(_ladybug_at(847, 328, scene="gift_center")))

    def test_refuses_paid_marker_overlapping_badge(self):
        frame = _ladybug_at(847, 328)
        frame["regions"] = [{"label": "1st Top-up Rebate", "left": 840, "top": 325,
                             "width": 45, "height": 25, "confidence": 98}]
        self.assertIsNone(nest_hud_gift_center_ladybug_anchor(frame))


class GiftCenterSceneTests(unittest.TestCase):
    def test_drawer_over_nest_hud_is_not_nest_overview(self):
        # Resource strip stays visible behind the slide-in drawer.
        text = "Food 1.2M Leaf Water Power 9,999 Gift Center Login Gift Claim"
        self.assertEqual(classify_daily_login_scene(text), "login_gift")

    def test_ocr_spacing_variants(self):
        for text in ("LoginGift", "Login\nGift", "GiftCenter", "Gift  Center",
                     "Logln Gift", "Gift Centre"):
            with self.subTest(text=text):
                self.assertTrue(gift_center_context_evidence(text))

    def test_partial_evidence_when_header_misread(self):
        self.assertTrue(gift_center_context_evidence("Gift Claim Supply Weekly Pass"))
        self.assertFalse(gift_center_context_evidence("Food Leaf Water Power"))

    def test_drawer_alias_scenes_accepted(self):
        for scene in ("left_drawer_open", "popup_dialog", "modal_open", "gift_center"):
            self.assertTrue(gift_center_context_evidence("", scene))

    def test_plain_nest_still_nest(self):
        self.assertEqual(
            classify_daily_login_scene("Main Nest Power Food Leaf Water Fungi"),
            "nest_overview")

    def test_already_claimed_evidence(self):
        self.assertTrue(daily_login_already_claimed_evidence("Already Claimed"))
        self.assertTrue(daily_login_already_claimed_evidence("Thank you for logging in daily"))
        self.assertFalse(daily_login_already_claimed_evidence("Claim All"))


class FailureCodeTests(unittest.TestCase):
    def test_daily_login_failures_are_not_unknown(self):
        cases = {
            "Daily Login Rewards blocked [gift_center_not_reached]: tapped the Ladybug":
                "gift_center_not_reached",
            "Daily Login Rewards did not reach the verified Gift Center surface "
            "after three animation checks.": "gift_center_not_reached",
            "Daily Login Rewards paused [ladybug_not_found]: not verified":
                "ladybug_not_found",
            "Daily Login Rewards blocked [login_gift_banner_not_found]":
                "login_gift_not_found",
            "Daily Login Rewards blocked [gift_center_return_failed]":
                "gift_center_return_failed",
        }
        for message, code in cases.items():
            with self.subTest(message=message):
                self.assertEqual(failure_code_for(message), code)


class CloseXBoundsTests(unittest.TestCase):
    def test_bright_pixels_at_edges_do_not_crash(self):
        # Regression: centers sampled to width-6/height-6 with radius-8
        # probes indexed outside the image (vision_detectors IndexError).
        for size in ((640, 360), (1280, 720), (320, 180), (64, 64), (17, 17), (8, 8)):
            with self.subTest(size=size):
                image = Image.new("RGB", size, (255, 255, 255))
                self.assertIsInstance(detect_close_x(image), list)

    def test_close_glyph_still_detected(self):
        image = Image.new("RGB", (640, 360), (25, 30, 40))
        draw = ImageDraw.Draw(image)
        draw.line((580, 28, 612, 60), fill=(240, 240, 240), width=5)
        draw.line((612, 28, 580, 60), fill=(240, 240, 240), width=5)
        self.assertTrue(any(d["kind"] == "close_x" for d in detect_close_x(image)))


if __name__ == "__main__":
    unittest.main()
