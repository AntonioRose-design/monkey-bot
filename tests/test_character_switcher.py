import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.character_switcher import (
    CharacterSwitcher,
    character_key,
    parse_character_cards,
)


def ocr_data(lines):
    """Build Tesseract-style word boxes from (text, y) test lines."""
    data = {
        "text": [],
        "conf": [],
        "left": [],
        "top": [],
        "width": [],
        "height": [],
        "block_num": [],
        "par_num": [],
        "line_num": [],
    }
    for line_number, (phrase, top) in enumerate(lines, start=1):
        x = 80
        for word in phrase.split():
            width = max(12, len(word) * 8)
            data["text"].append(word)
            data["conf"].append("94")
            data["left"].append(str(x))
            data["top"].append(str(top))
            data["width"].append(str(width))
            data["height"].append("18")
            data["block_num"].append("1")
            data["par_num"].append("1")
            data["line_num"].append(str(line_number))
            x += width + 5
    return data


class CharacterOCRTests(unittest.TestCase):
    def test_extracts_multiple_cards_in_top_to_bottom_order_and_active_check(self):
        data = ocr_data([
            ("S374 State", 100),
            ("BeardsFrostyNutSack", 125),
            ("Queen Level 41", 150),
            ("S514 State", 240),
            ("Beard_AI 1", 265),
            ("Queen Level 10", 290),
            ("New Character", 370),
        ])
        image = Image.new("RGB", (480, 420), (15, 18, 24))
        draw = ImageDraw.Draw(image)
        draw.rectangle((7, 105, 10, 108), fill=(40, 220, 90))
        draw.rectangle((450, 245, 453, 248), fill=(40, 220, 90))

        result = parse_character_cards(data, image.width, image.height, image)
        self.assertTrue(result["has_new_character"])
        self.assertEqual(
            [(card["game_state"], card["character_name"], card["queen_level"])
             for card in result["cards"]],
            [
                ("S374 State", "BeardsFrostyNutSack", 41),
                ("S514 State", "Beard_AI 1", 10),
            ],
        )
        self.assertTrue(result["cards"][0]["is_active"])
        self.assertTrue(result["cards"][1]["is_active"])
        self.assertNotIn("New Character", [card["character_name"] for card in result["cards"]])

    def test_state_regex_accepts_dollar_and_s_prefixes_but_not_footer(self):
        data = ocr_data([
            ("$374 State", 100), ("Beard", 125), ("Queen Level 48", 150),
            ("S514 State", 240), ("Monkey", 265), ("Queen Level 12", 290),
            ("each state.", 350), ("New Character", 390),
        ])
        result = parse_character_cards(data, 480, 420)
        self.assertEqual([card["game_state"] for card in result["cards"]], ["S374 State", "S514 State"])
        self.assertEqual([card["server_number"] for card in result["cards"]], [374, 514])

    def test_split_queen_and_level_rows_are_combined_within_eighteen_pixels(self):
        data = ocr_data([
            ("S374 State", 100), ("Beard", 125), ("Queen", 150), ("48", 165),
            ("New Character", 350),
        ])
        result = parse_character_cards(data, 480, 420)
        self.assertEqual(len(result["cards"]), 1)
        self.assertEqual(result["cards"][0]["queen_level"], 48)

    def test_partial_bottom_card_is_skipped_without_losing_valid_cards(self):
        data = ocr_data([
            ("S374 State", 100), ("Beard", 125), ("Queen Level 48", 150),
            ("S515 State", 350), ("New Character", 390),
        ])
        result = parse_character_cards(data, 480, 420)
        self.assertEqual([(card["game_state"], card["character_name"]) for card in result["cards"]],
                         [("S374 State", "Beard")])

    def test_character_identity_is_stable_across_rescans(self):
        first = character_key("slot-7", "S374 State", "Beard O' War")
        second = character_key("slot-7", "S374 State", "Beard O' War")
        other_slot = character_key("slot-8", "S374 State", "Beard O' War")
        case_variant = character_key("slot-7", "S374 State", "beard o' war")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other_slot)
        self.assertNotEqual(first, case_variant)

    def test_manage_char_sentinel_is_not_a_switch_confirmation_control(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        inspection = {
            "lines": [
                {"text": "New Character", "confidence": 99},
                {"text": "Manage Char.", "confidence": 98},
            ]
        }
        with self.assertRaisesRegex(RuntimeError, "expected one unambiguous OCR control"):
            switcher._exact_line(inspection, ("Switch", "Confirm"))

    def test_manage_char_matches_single_line_ocr_variants(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        image = Image.new("RGB", (800, 600), (10, 12, 18))
        for label in ("Manage Char.", "Manage Char", "Manage Character", "Manage Characters"):
            with self.subTest(label=label):
                result = switcher._manage_char_ocr_region({
                    "image": image,
                    "lines": [{"text": label, "confidence": 96, "left": 300,
                               "top": 240, "width": 160, "height": 24}],
                })
                self.assertIsNotNone(result)
                self.assertEqual(result["left"], 300)

    def test_manage_char_matches_partial_manage_and_char_or_character_tokens(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        image = Image.new("RGB", (800, 600), (10, 12, 18))
        for second in ("Char", "Character"):
            with self.subTest(second=second):
                result = switcher._manage_char_ocr_region({
                    "image": image,
                    "lines": [
                        {"text": "Manage", "confidence": 96, "left": 300,
                         "top": 240, "width": 75, "height": 22},
                        {"text": second, "confidence": 94, "left": 379,
                         "top": 241, "width": 70, "height": 22},
                    ],
                })
                self.assertEqual(result["text"], "Manage " + second)
                self.assertEqual(result["left"], 300)
                self.assertGreaterEqual(result["confidence"], 94)

    def test_manage_char_partial_tokens_must_be_spatially_related(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        image = Image.new("RGB", (800, 600), (10, 12, 18))
        result = switcher._manage_char_ocr_region({
            "image": image,
            "lines": [
                {"text": "Manage", "confidence": 96, "left": 50,
                 "top": 100, "width": 75, "height": 22},
                {"text": "Char", "confidence": 96, "left": 620,
                 "top": 460, "width": 50, "height": 22},
            ],
        })
        self.assertIsNone(result)

    def test_harvested_manage_char_template_fallback_uses_settings_header_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            Image.new("RGB", (64, 64), (120, 120, 120)).save(
                template_dir / "screen_manage_char_123456789abc.png",
            )
            image = Image.new("RGB", (600, 900), (18, 22, 30))
            scorer = lambda _image, region, _templates: (
                0.95 if region["width"] == 124 and region["left"] == 38
                and 250 <= region["top"] <= 300 else 0.1
            )
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=template_dir,
                template_scorer=scorer,
            )
            inspection = {
                "image": image,
                "lines": [{"text": "Settings", "confidence": 98, "left": 240,
                           "top": 28, "width": 120, "height": 28}],
            }
            result = switcher._manage_char_template_region(inspection)
            self.assertIsNotNone(result)
            self.assertEqual(result["label"], "Manage Char.")
            self.assertEqual(result["confidence"], 95.0)
            self.assertGreater(result["top"], inspection["lines"][0]["top"])

    def test_harvested_manage_char_template_requires_settings_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            Image.new("RGB", (64, 64), (120, 120, 120)).save(
                template_dir / "screen_manage_char_123456789abc.png",
            )
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=template_dir,
                template_scorer=lambda *_args: 0.99,
            )
            self.assertIsNone(switcher._manage_char_template_region({
                "image": Image.new("RGB", (600, 900), "black"), "lines": [],
            }))

    def test_manage_char_navigation_uses_direct_tile_with_fast_settle(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        image = Image.new("RGB", (480, 720), "black")
        hud = {"image": image, "lines": [
            {"text": "More", "confidence": 98, "left": 400, "top": 600, "width": 40, "height": 20},
            {"text": "Alliance", "confidence": 96, "left": 300, "top": 600, "width": 70, "height": 20},
        ]}
        more_open = {"image": image, "lines": [
            {"text": "Settings", "confidence": 96, "left": 200, "top": 280, "width": 80, "height": 20},
        ]}
        settings_open = {"image": image, "lines": [
            {"text": "Manage Char.", "confidence": 96, "left": 300, "top": 90, "width": 100, "height": 24},
        ]}
        character_list = {"image": image, "lines": [
            {"text": "Queen Level 42", "confidence": 96, "left": 170, "top": 210, "width": 140, "height": 24},
            {"text": "New Character", "confidence": 96, "left": 160, "top": 640, "width": 150, "height": 24},
        ]}
        with patch.object(switcher, "_capture", return_value=hud), patch.object(
            switcher, "_tap_line", side_effect=[more_open, settings_open, character_list],
        ) as tap:
            result = switcher._open_manage_characters("adb", "emulator-5554")
        self.assertIs(result, character_list)
        self.assertEqual(tap.call_count, 3)
        self.assertEqual(tap.call_args_list[0].kwargs["settle_seconds"], 0.4)
        self.assertEqual(tap.call_args_list[1].kwargs["settle_seconds"], 0.4)
        self.assertEqual(tap.call_args_list[2].args[4], "Manage Char.")
        self.assertEqual(tap.call_args_list[2].kwargs["settle_seconds"], 0.45)

    def test_ambiguous_navigation_control_is_rejected(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        inspection = {
            "lines": [
                {"text": "Settings", "confidence": 95},
                {"text": "Settings", "confidence": 91},
            ]
        }
        with self.assertRaisesRegex(RuntimeError, "found 2"):
            switcher._exact_line(inspection, ("Settings",))



    def test_more_icon_uses_harvested_v4_template_when_ocr_label_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            Image.new("RGB", (48, 48), "white").save(
                template_dir / "nest_more_icon_more_123456.png",
            )
            image = Image.new("RGB", (480, 720), "black")
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=template_dir,
                template_scorer=lambda _image, _region, _templates: 0.95,
            )
            control = switcher._more_control({
                "image": image,
                "lines": [
                    {"text": "Alliance", "confidence": 98, "left": 260,
                     "top": 650, "width": 70, "height": 20},
                ],
            })
            self.assertEqual(control["label"], "More")
            self.assertEqual(control["template_score"], 0.95)

    def test_more_icon_falls_back_to_the_fixed_bottom_right_hud_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Image.new("RGB", (640, 960), "black")
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=Path(folder),
            )
            control = switcher._more_control({
                "image": image,
                "lines": [
                    {"text": "Alliance", "confidence": 98, "left": 350,
                     "top": 890, "width": 70, "height": 20},
                ],
            })
            tap_x = control["left"] + control["width"] / 2
            tap_y = control["top"] + control["height"] / 2
            self.assertAlmostEqual(tap_x / image.width, 0.935, delta=0.002)
            self.assertAlmostEqual(tap_y / image.height, 0.955, delta=0.002)

    def test_settings_token_is_targeted_inside_grouped_more_drawer_ocr_line(self):
        switcher = CharacterSwitcher(sleeper=lambda _seconds: None)
        words = ["Guide", "|", "Rank", "|", "Settings"]
        lefts = [80, 145, 165, 220, 245]
        inspection = {
            "image": Image.new("RGB", (480, 720), "black"),
            "lines": [{"text": "Guide | Rank | Settings", "confidence": 98,
                       "left": 80, "top": 620, "width": 230, "height": 24}],
            "ocr_data": {
                "text": words, "conf": [98] * 5,
                "left": lefts, "top": [620] * 5,
                "width": [50, 10, 45, 10, 65], "height": [24] * 5,
                "block_num": [1] * 5, "par_num": [1] * 5, "line_num": [1] * 5,
            },
        }
        control = switcher._settings_control(inspection)
        self.assertEqual(control["label"], "Settings")
        self.assertEqual(control["match_method"], "ocr_word_phrase")
        self.assertEqual(control["left"], 245)
        self.assertEqual(control["width"], 65)

    def test_settings_icon_template_can_verify_more_drawer_without_settings_ocr(self):
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            Image.new("RGB", (48, 48), "white").save(
                template_dir / "more_drawer_settings_settings_123456.png",
            )
            image = Image.new("RGB", (480, 720), "black")

            def score(_image, candidate, _templates):
                return 0.95 if candidate["left"] < 75 and candidate["top"] < 170 else 0.10

            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=template_dir,
                template_scorer=score,
            )
            control = switcher._settings_control({"image": image, "lines": []})
            self.assertEqual(control["label"], "Settings")
            self.assertGreaterEqual(control["template_score"], 0.80)

    def test_settings_control_uses_fixed_more_drawer_anchor_after_ocr_and_template_miss(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Image.new("RGB", (480, 720), "black")
            switcher = CharacterSwitcher(sleeper=lambda _seconds: None, template_dir=Path(folder))
            control = switcher._settings_control({"image": image, "lines": []})
            self.assertEqual(control["match_method"], "fixed_more_drawer_anchor")
            self.assertAlmostEqual((control["left"] + control["width"] / 2) / image.width, 0.90, delta=0.002)
            self.assertAlmostEqual((control["top"] + control["height"] / 2) / image.height, 0.86, delta=0.002)



    def test_manage_characters_uses_unlabeled_more_template_then_verified_settings_ocr(self):
        with tempfile.TemporaryDirectory() as folder:
            template_dir = Path(folder)
            Image.new("RGB", (48, 48), "white").save(
                template_dir / "nest_more_icon_more_123456.png",
            )
            image = Image.new("RGB", (480, 720), "black")
            switcher = CharacterSwitcher(
                sleeper=lambda _seconds: None,
                template_dir=template_dir,
                template_scorer=lambda _image, _region, _templates: 0.95,
            )
            hud = {"image": image, "lines": [
                {"text": "Alliance", "confidence": 96, "left": 300,
                 "top": 640, "width": 70, "height": 20},
                {"text": "Bag", "confidence": 96, "left": 380,
                 "top": 640, "width": 45, "height": 20},
            ]}
            more_open = {"image": image, "lines": [
                {"text": "Settings", "confidence": 96, "left": 200,
                 "top": 280, "width": 80, "height": 20},
            ]}
            settings_open = {"image": image, "lines": [
                {"text": "Manage Char.", "confidence": 95, "left": 300,
                 "top": 90, "width": 100, "height": 24},
            ]}
            character_list = {"image": image, "lines": [
                {"text": "S374 State", "confidence": 96, "left": 170,
                 "top": 210, "width": 140, "height": 24},
            ]}
            with patch.object(switcher, "_capture", return_value=hud), patch.object(
                switcher, "_tap_line",
                side_effect=[more_open, settings_open, character_list],
            ) as tap:
                result = switcher._open_manage_characters("adb", "emulator-5554")
            self.assertIs(result, character_list)
            self.assertEqual(tap.call_args_list[0].args[3]["template_score"], 0.95)
            self.assertEqual(tap.call_count, 3)
            self.assertEqual(tap.call_args_list[0].kwargs["settle_seconds"], 0.4)
            self.assertEqual(tap.call_args_list[1].kwargs["settle_seconds"], 0.4)
            self.assertEqual(tap.call_args_list[2].kwargs["settle_seconds"], 0.45)
            self.assertEqual(tap.call_args_list[2].args[4], "Manage Char.")



class SwitchDialogExactBoundaryTests(unittest.TestCase):
    """Recut of PR 332 onto PR 333: substring proof was the bug.

    Main proved OzBeardfarm10 for target OzBeardfarm1 because the
    name was a substring of the dialog text. Exact boundary only.
    """

    def _frame(self, text):
        return {"text": text,
                "lines": [{"text": text, "confidence": 95}],
                "ocr_data": {"text": text.split()}}

    def test_exact_name_with_switch_prompt_proves(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        self.assertTrue(switcher._dialog_proof(
            self._frame("Switch to OzBeardfarm1 ? Switch Confirm"),
            "OzBeardfarm1"))
        self.assertTrue(switcher._dialog_proof(
            self._frame("Switch to Oz Beard farm1 Confirm"),
            "Oz Beard farm1"))

    def test_near_names_do_not_prove(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        for text, target in (
            ("Switch to OzBeardfarm10 ? Switch", "OzBeardfarm1"),
            ("Switch to OzBeardfarm1Y ? Switch", "OzBeardfarm1"),
            ("Switch to xOzBeardfarm1 ? Switch", "OzBeardfarm1"),
            ("Switch to ozbeardfarm1 ? Switch", "OzBeardfarm1"),
            ("Switch to OzBeardfarm1_2 ? Switch", "OzBeardfarm1"),
            ("Switch to OzBeardfarm1-2 ? Switch", "OzBeardfarm1"),
            ("Switch to OzBeardfarm1\u00e9 ? Switch", "OzBeardfarm1"),
            ("Switch to \u00e9OzBeardfarm1 ? Switch", "OzBeardfarm1"),
            ("Switch to Oz Beard farm10 Confirm", "Oz Beard farm1"),
            ("Switch to Oz Beard farm1x Confirm", "Oz Beard farm1"),
        ):
            with self.subTest(text=text):
                self.assertFalse(switcher._dialog_proof(
                    self._frame(text), target))

    def test_whitespace_target_never_proves(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        for target in ("", "   ", "\t\n"):
            with self.subTest(target=repr(target)):
                self.assertFalse(switcher._dialog_proof(
                    self._frame("Switch Confirm"), target))

    def test_progress_callback_beats_once_not_doubled(self):
        seen = []
        switcher = CharacterSwitcher(
            sleeper=lambda _s: None, progress_callback=seen.append)
        switcher._instance_id = "oz"
        with patch("app.run_verdict.beat") as instance_beat:
            switcher._beat("capture")
        self.assertEqual(seen, ["capture"])
        instance_beat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
