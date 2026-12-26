import random
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from app.adb_stability import clear_registry, register_identity
from app.world_navigator import (
    DIRECTIONS, SPIRAL_ORDER, pan_world_map, reverse_pan_path,
    scroll_menu_until_target, spiral_search_world_map,
)


class WorldNavigatorTests(unittest.TestCase):
    def setUp(self):
        # Input identity guard: the pan target must be a resolved instance.
        clear_registry()
        register_identity("adb", "127.0.0.1:5555", index=0)

    def tearDown(self):
        clear_registry()
    def test_all_eight_directions_are_supported(self):
        self.assertEqual(set(DIRECTIONS), {"N", "NE", "E", "SE", "S", "SW", "W", "NW"})

    def test_pan_command_is_bounded_and_uses_requested_timing(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return CompletedProcess(command, 0, "", "")
        result = pan_world_map("adb", "127.0.0.1:5555", "NE", 1600, 900,
                               rng=random.Random(4), runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:6], ["adb", "-s", "127.0.0.1:5555", "shell", "input", "swipe"])
        self.assertGreaterEqual(result["duration_ms"], 380)
        self.assertLessEqual(result["duration_ms"], 620)
        self.assertEqual(result["jitter_px"], 12)
        coords = [int(value) for value in calls[0][6:10]]
        self.assertTrue(all(0 <= value <= 1600 for value in coords[::2]))
        self.assertTrue(all(0 <= value <= 900 for value in coords[1::2]))

    def test_expanding_spiral_increases_swipe_magnitude_by_ring(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return CompletedProcess(command, 0, "", "")
        with patch("app.world_navigator.time.sleep"):
            result = spiral_search_world_map(
                "adb", "serial", 1280, 720, max_rings=2,
                rng=random.Random(9), runner=runner, pause_seconds=0,
            )
        self.assertEqual(len(result["visited"]), 16)
        ring_one = result["visited"][0]
        ring_two = result["visited"][8]
        self.assertGreater(ring_two["magnitude"], ring_one["magnitude"])
        self.assertGreater(
            abs(ring_two["end"][1] - ring_two["start"][1]),
            abs(ring_one["end"][1] - ring_one["start"][1]),
        )

    def test_spiral_search_only_accepts_explicit_unoccupied_candidates(self):
        runner_calls = []
        def runner(command, **kwargs):
            runner_calls.append(command)
            return CompletedProcess(command, 0, "", "")
        with patch("app.world_navigator.time.sleep"):
            result = spiral_search_world_map(
                "adb", "serial", 1280, 720,
                capture=lambda: "frame",
                inspect=lambda _frame: [
                    {"label": "Food Lv.3", "occupied": False},
                    {"label": "Leaf Lv.2", "occupied": False, "unoccupied": True},
                ],
                max_rings=2, rng=random.Random(3), runner=runner, pause_seconds=0,
            )
        self.assertEqual(len(result["visited"]), 1)
        self.assertEqual(result["candidates"][0]["label"], "Leaf Lv.2")

    def test_spiral_never_marks_ambiguous_candidates_as_gather_ready(self):
        with patch("app.world_navigator.time.sleep"):
            result = spiral_search_world_map(
                "adb", "serial", 1280, 720, capture=lambda: None,
                inspect=lambda _frame: [{"label": "Food Lv.5", "occupied": False}],
                max_rings=1, rng=random.Random(1), runner=lambda *args, **kwargs: CompletedProcess([], 0, "", ""),
                pause_seconds=0,
            )
        self.assertEqual(result["candidates"], [])

    def test_menu_scroll_checks_target_before_swiping(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return CompletedProcess(command, 0, "", "")
        result = scroll_menu_until_target(
            "adb", "serial", 1280, 720, ["Alliance Shop"],
            capture=lambda: None, read_labels=lambda _frame: ["Alliance Shop"],
            runner=runner,
        )
        self.assertTrue(result["found"])
        self.assertEqual(result["swipes"], 0)
        self.assertEqual(calls, [])

    def test_reverse_pan_uses_inverse_directions_in_reverse_order(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return CompletedProcess(command, 0, "", "")
        result = reverse_pan_path(
            "adb", "serial", 1280, 720,
            [{"direction": "N"}, {"direction": "SE"}],
            rng=random.Random(2), runner=runner,
        )
        self.assertEqual([item["direction"] for item in result], ["NW", "S"])


if __name__ == "__main__":
    unittest.main()
