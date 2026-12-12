import unittest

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


if __name__ == "__main__":
    unittest.main()
