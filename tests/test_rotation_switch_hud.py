"""Execution tests for the 2026-12-26 rotation switch/HUD bundle.

Bundle shape (Beard of Oz, rotation top-to-bottom, 6 characters): every
switch failed character_switch_failed -- five "did not return to a
verified Nest HUD", OzBeardfarm4 "did not open a recognizable roster".
These tests drive CharacterSwitcher through mocked captures/taps in
exactly those shapes: grouped bottom-bar OCR, exit prompt, unknown
loading frame, delayed drawer/roster/dialog, and a sequential
current->next switch that must not reopen (jump around) the roster.
"""
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.character_switcher import CharacterSwitcher


def ocr_data(lines):
    data = {key: [] for key in (
        "text", "conf", "left", "top", "width", "height",
        "block_num", "par_num", "line_num")}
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


def frame(lines, active_tops=()):
    """Inspection dict in the shape _capture returns."""
    image = Image.new("RGB", (480, 720), (15, 18, 24))
    draw = ImageDraw.Draw(image)
    for top in active_tops:
        draw.rectangle((7, top + 5, 10, top + 8), fill=(40, 220, 90))
    return {
        "image": image,
        "lines": [{"text": text, "confidence": 96, "left": 80, "top": top,
                   "width": max(40, len(text) * 8), "height": 18}
                  for text, top in lines],
        "text": " ".join(text for text, _top in lines),
        "ocr_data": ocr_data(lines),
        "fingerprint": hash(tuple(text for text, _top in lines)),
    }


HUD = lambda: frame([("Quests Bag Mail Alliance More", 650)])  # grouped OCR line
EXIT = lambda: frame([("Would you like to exit game?", 300),
                      ("Cancel", 380), ("OK", 380)])
UNKNOWN = lambda: frame([("Loading", 300)])
ROSTER_LINES = [("S374 State", 100), ("Alpha", 125), ("Queen Level 41", 150),
                ("S374 State", 240), ("Beta", 265), ("Queen Level 10", 290),
                ("New Character", 370)]


class HudRecognitionTests(unittest.TestCase):
    def setUp(self):
        self.switcher = CharacterSwitcher(sleeper=lambda _s: None)

    def test_grouped_bottom_bar_line_is_a_verified_hud(self):
        self.assertTrue(self.switcher._looks_like_hud(HUD()))

    def test_drawer_roster_and_exit_prompt_are_not_hud(self):
        drawer = frame([("Guide Rank Settings", 600),
                        ("Quests Bag Mail Alliance More", 650)])
        self.assertFalse(self.switcher._looks_like_hud(drawer))
        self.assertFalse(self.switcher._looks_like_hud(frame(ROSTER_LINES)))
        self.assertFalse(self.switcher._looks_like_hud(EXIT()))

    def test_grouped_queen_level_line_is_a_recognizable_roster(self):
        self.assertTrue(self.switcher._looks_like_roster(
            frame([("Queen Level 42", 210)])))
        self.assertTrue(self.switcher._looks_like_roster(
            frame([("New Character", 640)])))
        self.assertFalse(self.switcher._looks_like_roster(UNKNOWN()))


class ReturnToHudTests(unittest.TestCase):
    def setUp(self):
        self.switcher = CharacterSwitcher(sleeper=lambda _s: None)

    def test_already_on_hud_presses_no_back(self):
        with patch.object(self.switcher, "_capture", return_value=HUD()), \
                patch.object(self.switcher, "_adb") as adb:
            result = self.switcher._return_to_hud("adb", "emulator-5558")
        self.assertTrue(self.switcher._looks_like_hud(result))
        adb.assert_not_called()

    def test_exit_prompt_taps_exact_cancel_only_never_ok_or_back(self):
        taps = []

        def tap(_adb, _serial, _insp, line, action, settle_seconds=0.65):
            taps.append((line["text"], action))
            return HUD()

        with patch.object(self.switcher, "_capture",
                          side_effect=[EXIT(), HUD()]), \
                patch.object(self.switcher, "_tap_line", side_effect=tap), \
                patch.object(self.switcher, "_adb") as adb:
            self.switcher._return_to_hud("adb", "emulator-5558")
        self.assertEqual(taps, [("Cancel", "Exit prompt Cancel")])
        adb.assert_not_called()

    def test_unknown_screen_fails_named_with_zero_back(self):
        with patch.object(self.switcher, "_capture", return_value=UNKNOWN()), \
                patch.object(self.switcher, "_adb") as adb:
            with self.assertRaisesRegex(
                    RuntimeError, "character_return_unknown_no_back"):
                self.switcher._return_to_hud("adb", "emulator-5558")
        adb.assert_not_called()

    def test_roster_backs_once_then_verifies_hud(self):
        with patch.object(self.switcher, "_capture",
                          side_effect=[frame(ROSTER_LINES), HUD()]), \
                patch.object(self.switcher, "_adb") as adb:
            self.switcher._return_to_hud("adb", "emulator-5558")
        adb.assert_called_once()
        self.assertIn("keyevent", adb.call_args.args)


class OpenRosterWaitTests(unittest.TestCase):
    def test_delayed_drawer_and_roster_are_waited_for_not_failed(self):
        """OzBeardfarm4 shape: roster not recognizable on first frame."""
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        drawer_loading = frame([("Guide Rank", 600)])
        drawer = frame([("Guide Rank Settings", 600)])
        settings_page = frame([("Settings", 40), ("Manage Char.", 90)])
        roster_loading = frame([("Manage Char.", 40)])
        roster = frame(ROSTER_LINES)
        taps = []

        def tap(_adb, _serial, _insp, line, action, settle_seconds=0.65):
            taps.append((action, line.get("text"), line.get("match_method")))
            return {"More": drawer_loading, "Settings": settings_page,
                    "Manage Char.": roster_loading}[action]

        captures = iter([HUD(), drawer, roster])
        with patch.object(switcher, "_capture",
                          side_effect=lambda *_a: next(captures)), \
                patch.object(switcher, "_tap_line", side_effect=tap):
            result = switcher._open_manage_characters("adb", "emulator-5558")
        self.assertIs(result, roster)
        # Settings was tapped from its OCR control after the drawer
        # finished animating, not the blind fixed anchor mid-animation.
        self.assertEqual(taps[1][0], "Settings")
        self.assertNotEqual(taps[1][2], "fixed_more_drawer_anchor")


class SequentialSwitchTests(unittest.TestCase):
    def test_current_to_next_down_switches_without_reopening_roster(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        roster = frame(ROSTER_LINES, active_tops=(100,))       # Alpha active
        verified = frame(ROSTER_LINES, active_tops=(240,))     # Beta active
        dialog_loading = frame([("Loading", 300)])
        dialog = frame([("Switch to Beta?", 300), ("Switch", 380),
                        ("Cancel", 380)])
        taps = []

        def tap(_adb, _serial, _insp, line, action, settle_seconds=0.65):
            taps.append(action)
            return dialog_loading if action == "Character card" else HUD()

        captures = iter([dialog, HUD(), HUD()])  # dialog wait, HUD wait, finally
        with patch.object(switcher, "_open_manage_characters",
                          side_effect=[roster, verified]) as open_roster, \
                patch.object(switcher, "_capture",
                             side_effect=lambda *_a: next(captures)), \
                patch.object(switcher, "_tap_line", side_effect=tap):
            result = switcher.switch_to(
                "slot-oz", "adb", "emulator-5558", "S374 State", "Beta")
        self.assertTrue(result["switched"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["proof"]["identity_before"],
                         ["S374 State", "Alpha"])
        self.assertEqual(result["proof"]["identity_after"],
                         ["S374 State", "Beta"])
        # Initial roster + post-switch verification only: no extra
        # leave-and-reopen jump before tapping the next character down.
        self.assertEqual(open_roster.call_count, 2)
        self.assertEqual(taps, ["Character card", "Switch confirmation"])

    def test_primary_switch_failure_is_not_masked_by_return_failure(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        with patch.object(
                switcher, "_open_manage_characters",
                side_effect=RuntimeError(
                    "[character_roster_not_recognized] no roster")), \
                patch.object(
                    switcher, "_return_to_hud",
                    side_effect=RuntimeError(
                        "[character_return_unknown_no_back] no HUD")):
            with self.assertRaisesRegex(
                    RuntimeError, "character_roster_not_recognized") as ctx:
                switcher.switch_to(
                    "slot-oz", "adb", "emulator-5558", "S374 State", "Beta")
        self.assertTrue(any("Return to HUD also failed" in note
                            for note in getattr(ctx.exception, "__notes__", [])))


if __name__ == "__main__":
    unittest.main()
