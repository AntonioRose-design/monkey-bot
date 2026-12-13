import unittest
from unittest.mock import patch

from PIL import Image

from app.automation import safe_options
from app.runtime_worker import DirectADBExecutor


def _region(label, left, top, width=90, height=24):
    return {
        "label": label, "left": left, "top": top, "width": width, "height": height,
        "confidence": 99.0,
    }


def _screen(text, regions, fingerprint):
    return {
        "text": text,
        "regions": list(regions),
        "image": Image.new("RGB", (640, 360), (20, 25, 35)),
        "fingerprint": fingerprint,
    }


def _idle_research_lab():
    return _screen("Research Lab", [
        _region("Tech Alpha", 35, 80, 150),
        _region("Research", 500, 80),
        _region("Tech Beta", 35, 150, 150),
        _region("Research", 500, 150),
    ], "idle")


class ResearchQueueTests(unittest.TestCase):
    def test_research_queue_option_defaults_to_one_and_accepts_two(self):
        self.assertEqual(safe_options("research", {})["max_research_queues"], 1)
        self.assertEqual(
            safe_options("research", {"max_research_queues": 2})["max_research_queues"],
            2,
        )

    def test_invalid_queue_limits_and_premium_speedup_downgrade_are_rejected(self):
        from fastapi import HTTPException

        for value in (0, 3, True, "2"):
            with self.subTest(value=value), self.assertRaises(HTTPException):
                safe_options("research", {"max_research_queues": value})
        with self.assertRaises(HTTPException):
            safe_options("research", {"avoid_premium_speedups": False})

    def _executor(self, screens):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        executor._navigate_to_building = lambda *_args: screens[0]
        executor._best_region = lambda inspection, labels: next(
            (item for item in inspection.get("regions", []) if item.get("label") in labels),
            None,
        )
        actions = []

        def tap(_instance, _routine, _adb, _serial, _inspection, region, taps, _stop):
            actions.append(region["label"])
            taps.append({"label": region["label"]})
            return screens[min(len(actions), len(screens) - 1)]

        executor._tap_verified_region = tap
        return executor, actions

    def test_two_unlocked_research_queues_start_two_distinct_visible_researches(self):
        screens = [
            _idle_research_lab(),
            _screen("Tech Alpha Researching 2h remaining", [
                _region("Tech Alpha", 35, 80, 150),
                _region("Tech Beta", 35, 150, 150),
                _region("Research", 500, 150),
            ], "alpha-started"),
            _screen("Queue 1: Researching Tech Alpha | Queue 2: Researching Tech Beta", [], "both-started"),
        ]
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_research(
                {"id": "task"}, {"id": "nest"},
                {"avoid_premium_speedups": True, "max_research_queues": 2},
                "adb", "emulator-5554",
            )
        self.assertEqual(actions, ["Research", "Research"])
        self.assertEqual(result["queues_started"], 2)
        self.assertEqual(result["started_research"], [
            {"research": "Tech Alpha", "queue": 1},
            {"research": "Tech Beta", "queue": 2},
        ])
        self.assertFalse(result["premium_speedups_used"])
        self.assertEqual(result["diamond_spend"], 0)

    def test_default_queue_limit_starts_at_most_one_research(self):
        screens = [
            _idle_research_lab(),
            _screen("Tech Alpha Researching 2h remaining", [
                _region("Tech Alpha", 35, 80, 150),
                _region("Tech Beta", 35, 150, 150),
                _region("Research", 500, 150),
            ], "alpha-started"),
        ]
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_research(
                {"id": "task"}, {"id": "nest"},
                {"avoid_premium_speedups": True, "max_research_queues": 1},
                "adb", "emulator-5554",
            )
        self.assertEqual(actions, ["Research"])
        self.assertEqual(result["queues_started"], 1)
        self.assertEqual(result["max_research_queues"], 1)

    def test_empty_research_lab_does_not_guess_or_tap(self):
        screens = [_screen("Research Lab Queue 1 Researching 2h", [], "busy")]
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_research(
                {"id": "task"}, {"id": "nest"},
                {"avoid_premium_speedups": True, "max_research_queues": 2},
                "adb", "emulator-5554",
            )
        self.assertEqual(actions, [])
        self.assertEqual(result["queues_started"], 0)
        self.assertEqual(result["tap_count"], 0)

    def test_diamond_prompt_after_research_start_stops_before_second_queue(self):
        screens = [
            _idle_research_lab(),
            _screen("Tech Alpha completed Buy & Use 20 Diamonds", [
                _region("Tech Beta", 35, 150, 150),
                _region("Research", 500, 150),
            ], "paid-prompt"),
        ]
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            with self.assertRaisesRegex(RuntimeError, "Diamond/premium prompt"):
                executor._execute_research(
                    {"id": "task"}, {"id": "nest"},
                    {"avoid_premium_speedups": True, "max_research_queues": 2},
                    "adb", "emulator-5554",
                )
        self.assertEqual(actions, ["Research"])


if __name__ == "__main__":
    unittest.main()
