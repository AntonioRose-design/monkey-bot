import unittest
from unittest.mock import patch

from app import window_arranger


class WindowArrangerTests(unittest.TestCase):
    def test_grid_produces_portrait_tiles_that_fit_the_screen(self):
        placements = window_arranger._grid(5, 1920, 1080)
        self.assertEqual(len(placements), 5)
        self.assertTrue(all(width >= 160 and height >= 200 for _, _, width, height in placements))
        for x, y, width, height in placements:
            self.assertAlmostEqual(width / height, 0.75, delta=0.01)
            self.assertLessEqual(x + width, 1920)
            self.assertLessEqual(y + height, 1080)
        single = window_arranger._grid(1, 1920, 1080)[0]
        self.assertLessEqual(single[2], 720)
        self.assertLess(single[2], single[3])

    def test_wmctrl_desktop_geometry_is_parsed(self):
        self.assertEqual(window_arranger._parse_desktop_size("0 * DG: 2560x1440 VP: 0,0 WA: 0,0 2560x1400"), (2560, 1440))
        self.assertEqual(window_arranger._parse_desktop_size("no geometry"), (1920, 1080))

    def test_arranger_fails_closed_when_linux_window_tools_are_missing(self):
        with patch.object(window_arranger.platform, "system", return_value="Linux"), \
             patch.object(window_arranger.shutil, "which", return_value=None):
            result = window_arranger.arrange_windows()
        self.assertFalse(result["supported"])
        self.assertEqual(result["arranged"], 0)

    def test_linux_arranger_does_not_select_unrelated_windows(self):
        listing = type("Result", (), {"returncode": 0, "stdout": "0x01000001 0 host Monkey Emulator · Farm 1\n0x01000002 0 host Browser\n"})()
        desktop = type("Result", (), {"returncode": 0, "stdout": "0 * DG: 1920x1080 VP: 0,0 WA: 0,0 1920x1040\n"})()
        moved = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with patch.object(window_arranger.platform, "system", return_value="Linux"), \
             patch.object(window_arranger.shutil, "which", side_effect=lambda name: "/usr/bin/wmctrl" if name == "wmctrl" else None), \
             patch.object(window_arranger.subprocess, "run", side_effect=[listing, desktop, moved]) as run:
            result = window_arranger.arrange_windows()
        self.assertEqual(result["arranged"], 1)
        self.assertEqual(run.call_args_list[2].args[0][2], "0x01000001")


if __name__ == "__main__":
    unittest.main()
