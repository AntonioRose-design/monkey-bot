import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.automation import safe_options
from app.runtime_worker import DirectADBExecutor


def _screen(text, regions=(), pin=False):
    image = Image.new("RGB", (640, 360), (20, 25, 35))
    if pin:
        ImageDraw.Draw(image).ellipse((280, 175, 310, 205), fill=(40, 110, 230))
    return {"text": text, "regions": list(regions), "image": image, "fingerprint": text}


class PheromoneSweepTests(unittest.TestCase):
    @staticmethod
    def _options(**overrides):
        return {
            "claim_free_rewards_only": True,
            "respect_daily_cap": True,
            "sweep_purple_blue_event_pins": True,
            "complete_combat_tent_flag_encounters": True,
            "respect_stamina_reserve_floor": True,
            "block_diamond_spend": True,
            **overrides,
        }

    def _executor(self, screens):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        executor._navigate_to_building = lambda *_args: {
            "text": "Scout Post",
            "regions": [{"label": "Pheromone", "left": 20, "top": 20, "width": 60, "height": 20, "confidence": 99}],
            "image": Image.new("RGB", (640, 360), (20, 25, 35)),
            "fingerprint": "scout",
        }
        executor._best_region = lambda inspection, labels: next(
            (region for region in inspection.get("regions", []) if region.get("label") in labels),
            None,
        )
        actions = []

        def tap(_instance_id, _routine, _adb, _serial, _inspection, region, taps, _stop):
            actions.append(region["label"])
            taps.append({"label": region["label"]})
            label = region["label"]
            if label == "Pheromone":
                return screens["map"]
            if label == "Pheromone Event Pin":
                return screens["detail"]
            if label in {"Explore", "Attack", "March"}:
                return screens["reward"]
            if label == "Claim":
                return screens["cleared"]
            if label in {"Back","Close X","X"}:
                return screens["cleared"]
            raise AssertionError("Unexpected tap target: " + label)

        executor._tap_verified_region = tap
        return executor, actions

    def test_sweeps_pin_then_claims_reward_and_stops_when_current_map_is_clear(self):
        screens = {
            "map": _screen("Pheromone Lv.1", pin=True),
            "detail": _screen("Pheromone Encounter Stamina 45/120", [
                {"label": "Attack", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "reward": _screen("Pheromone Reward Claim", [
                {"label": "Claim", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "cleared": _screen("Pheromone Lv.1"),
        }
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_pheromone(
                {"id": "task"}, {"id": "nest"},
                self._options(),
                None, "adb", "emulator-5554",
                {"stamina_ap_reserve": {"min_stamina": 30}},
            )
        self.assertEqual(actions, ["Pheromone", "Pheromone Event Pin", "Attack", "Claim"])
        self.assertEqual(result["pins_completed"], 1)
        self.assertEqual(result["diamond_spend"], 0)
        self.assertEqual(result["completed_pins"][0]["actions"], ["Attack", "Claim"])

    def test_stamina_reserve_floor_blocks_attack_before_tapping_it(self):
        screens = {
            "map": _screen("Pheromone Lv.1", pin=True),
            "detail": _screen("Pheromone Encounter Stamina 30/120", [
                {"label": "Attack", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "reward": _screen("Pheromone Reward Claim", [
                {"label": "Claim", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "cleared": _screen("Pheromone Lv.1"),
        }
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            with self.assertRaisesRegex(RuntimeError, "reserve floor 30"):
                executor._execute_pheromone(
                    {"id": "task"}, {"id": "nest"},
                    self._options(),
                    None, "adb", "emulator-5554",
                    {"stamina_ap_reserve": {"min_stamina": 30}},
                )
        self.assertNotIn("Attack", actions)
        self.assertNotIn("Claim", actions)

    def test_unreadable_stamina_and_diamond_prompt_fail_closed(self):
        fixtures = (
            ("Pheromone Encounter", "not OCR-confirmed"),
            ("Pheromone Encounter Buy & Use 10 Diamonds Stamina 80/120", "purchase prompt"),
        )
        for text, expected in fixtures:
            screens = {
                "map": _screen("Pheromone Lv.1", pin=True),
                "detail": _screen(text, [
                    {"label": "Explore", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
                ]),
                "reward": _screen("Pheromone Reward Claim", [
                    {"label": "Claim", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
                ]),
                "cleared": _screen("Pheromone Lv.1"),
            }
            executor, actions = self._executor(screens)
            with patch("app.runtime_worker.record_execution_log"):
                with self.subTest(text=text), self.assertRaisesRegex(RuntimeError, expected):
                    executor._execute_pheromone(
                        {"id": "task"}, {"id": "nest"},
                        self._options(),
                        None, "adb", "emulator-5554",
                        {"stamina_ap_reserve": {"min_stamina": 30}},
                    )
            self.assertNotIn("Explore", actions)

    def test_encounter_completion_toggle_exits_to_map_without_attacking(self):
        screens = {
            "map": _screen("Pheromone Lv.1", pin=True),
            "detail": _screen("Pheromone Combat Encounter Stamina 80/120", [
                {"label": "Attack", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
                {"label": "Back", "left": 20, "top": 20, "width": 60, "height": 30, "confidence": 99},
            ]),
            "reward": _screen("Pheromone Reward Claim", [
                {"label": "Claim", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "cleared": _screen("Pheromone Lv.1"),
        }
        executor, actions = self._executor(screens)
        options = self._options(complete_combat_tent_flag_encounters=False)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_pheromone(
                {"id": "task"}, {"id": "nest"}, options, None, "adb", "emulator-5554",
                {"stamina_ap_reserve": {"min_stamina": 30}},
            )
        self.assertEqual(actions, ["Pheromone", "Pheromone Event Pin", "Back"])
        self.assertNotIn("Attack", actions)
        self.assertEqual(result["pins_completed"], 1)
        self.assertEqual(result["diamond_spend"], 0)

    def test_sweep_toggle_off_does_not_open_scout_post_or_pins(self):
        screens = {
            "map": _screen("Pheromone Lv.1"),
            "detail": _screen("Pheromone Encounter Stamina 80/120"),
            "reward": _screen("Pheromone Reward Claim"),
            "cleared": _screen("Pheromone Lv.1"),
        }
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_pheromone(
                {"id": "task"}, {"id": "nest"},
                self._options(sweep_purple_blue_event_pins=False),
                None, "adb", "emulator-5554",
                {"stamina_ap_reserve": {"min_stamina": 30}},
            )
        self.assertEqual(actions, [])
        self.assertEqual(result["pins_completed"], 0)
        self.assertEqual(result["tap_count"], 0)

    def test_diamond_spend_lock_is_mandatory(self):
        executor, actions = self._executor({"map": _screen("Pheromone Lv.1")})
        with self.assertRaisesRegex(RuntimeError, "zero-Diamond"):
            executor._execute_pheromone(
                {"id": "task"}, {"id": "nest"},
                self._options(block_diamond_spend=False),
                None, "adb", "emulator-5554",
                {"stamina_ap_reserve": {"min_stamina": 30}},
            )
        self.assertEqual(actions, [])

    def test_stamina_reserve_toggle_can_be_disabled_but_stamina_must_still_be_positive(self):
        screens = {
            "map": _screen("Pheromone Lv.1", pin=True),
            "detail": _screen("Pheromone Encounter Stamina 20/120", [
                {"label": "Attack", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "reward": _screen("Pheromone Reward Claim", [
                {"label": "Claim", "left": 260, "top": 270, "width": 120, "height": 40, "confidence": 99},
            ]),
            "cleared": _screen("Pheromone Lv.1"),
        }
        executor, actions = self._executor(screens)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_pheromone(
                {"id": "task"}, {"id": "nest"},
                self._options(respect_stamina_reserve_floor=False),
                None, "adb", "emulator-5554",
                {"stamina_ap_reserve": {"min_stamina": 30}},
            )
        self.assertIn("Attack", actions)
        self.assertEqual(result["pins_completed"], 1)

    def test_commander_info_gear_switch_is_enabled_by_default(self):
        options = safe_options("commander_info", {})
        self.assertIs(options["auto_switch_commander_gear"], True)


if __name__ == "__main__":
    unittest.main()
