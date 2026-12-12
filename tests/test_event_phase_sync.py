import unittest
from types import SimpleNamespace

from fastapi import HTTPException

from app.automation import safe_execution_rules
from app.event_phase_sync import (
    COLONY_ACTION_PHASES, phase_for_routine, parse_colony_action_banner,
    phase_sync_decision, select_phase_eligible_tasks,
)


class ColonyActionPhaseSyncTests(unittest.TestCase):
    def make_inspection(self, title, timer="00:45:00", left=900, top=18):
        return {
            "text": "Colony Action " + title + " " + timer,
            "image": SimpleNamespace(size=(1280, 720)),
            "regions": [{
                "label": "Colony Action " + title + " " + timer,
                "left": left, "top": top, "width": 340, "height": 46, "confidence": 94,
            }],
        }

    def test_supported_phase_catalog_and_routine_mapping(self):
        self.assertEqual(len(COLONY_ACTION_PHASES), 5)
        self.assertEqual(phase_for_routine("building_upgrading"), "Building Power")
        self.assertEqual(phase_for_routine("research"), "Evolution / Research")
        self.assertEqual(phase_for_routine("train_ants"), "Troop Training")
        self.assertEqual(phase_for_routine("hatch_special_ants"), "Hatch Specialized Ants")
        self.assertEqual(phase_for_routine("insect_farm"), "Hatch Specialized Ants")
        self.assertEqual(phase_for_routine("gather_resources"), "Gather Resources")
        self.assertEqual(phase_for_routine("resource_output_boost"), "Gather Resources")
        self.assertEqual(phase_for_routine("collect_resources"), "Gather Resources")
        self.assertIsNone(phase_for_routine("daily_quest"))

    def test_each_supported_top_right_banner_is_parsed(self):
        for phase in COLONY_ACTION_PHASES:
            with self.subTest(phase=phase):
                banner = parse_colony_action_banner(self.make_inspection(phase))
                self.assertIsNotNone(banner)
                self.assertEqual(banner["phase"], phase)
                self.assertEqual(banner["countdown_seconds"], 2700)
                self.assertEqual(banner["poll_seconds"], 15)

    def test_separate_colony_action_words_are_accepted_in_top_right(self):
        inspection = self.make_inspection("Building Power")
        inspection["regions"] = [
            {"label":"Colony", "left":930, "top":18, "width":70, "height":30, "confidence":90},
            {"label":"Action", "left":1000, "top":18, "width":75, "height":30, "confidence":90},
            {"label":"Building Power", "left":1080, "top":18, "width":150, "height":30, "confidence":90},
        ]
        self.assertEqual(parse_colony_action_banner(inspection)["phase"], "Building Power")

    def test_raw_tesseract_word_regions_are_used_for_informational_banner(self):
        inspection = self.make_inspection("Gather Resources")
        inspection.pop("regions")
        inspection["raw_regions"] = [
            {"text":"Colony", "left":930, "top":18, "width":70, "height":30, "confidence":92},
            {"text":"Action", "left":1000, "top":18, "width":75, "height":30, "confidence":92},
            {"text":"Gather", "left":1080, "top":18, "width":70, "height":30, "confidence":92},
            {"text":"Resources", "left":1150, "top":18, "width":90, "height":30, "confidence":92},
            {"text":"00:45:00", "left":1120, "top":52, "width":100, "height":26, "confidence":92},
        ]
        banner = parse_colony_action_banner(inspection)
        self.assertEqual(banner["phase"], "Gather Resources")
        self.assertEqual(banner["countdown_seconds"], 2700)

    def test_raw_banner_words_still_require_top_right_spatial_evidence(self):
        inspection = self.make_inspection("Troop Training")
        inspection.pop("regions")
        inspection["raw_regions"] = [
            {"text":"Colony Action Troop Training", "left":120, "top":20,
             "width":320, "height":40, "confidence":95},
        ]
        self.assertIsNone(parse_colony_action_banner(inspection))

    def test_banner_missing_or_not_top_right_fails_closed(self):
        missing = self.make_inspection("Building Power")
        missing["regions"][0]["left"] = 120
        self.assertIsNone(parse_colony_action_banner(missing))
        self.assertIsNone(parse_colony_action_banner({
            "text":"Building Power", "regions":[], "image":SimpleNamespace(size=(1280,720)),
        }))

    def test_ambiguous_multiple_phase_text_fails_closed(self):
        self.assertIsNone(parse_colony_action_banner("Colony Action Building Power Troop Training"))

    def test_phase_decision_blocks_mismatch_and_unreadable_banner(self):
        matching = phase_sync_decision("building_upgrading", parse_colony_action_banner(self.make_inspection("Building Power")))
        mismatch = phase_sync_decision("building_upgrading", parse_colony_action_banner(self.make_inspection("Troop Training")))
        unknown = phase_sync_decision("building_upgrading", None)
        self.assertTrue(matching["allowed"])
        self.assertFalse(mismatch["allowed"])
        self.assertFalse(unknown["allowed"])
        self.assertEqual(unknown["reason"], "colony_action_banner_unavailable")

    def test_scheduler_keeps_mismatched_phase_tasks_queued_but_allows_other_work(self):
        tasks = [
            {"id":"1","routine_key":"building_upgrading"},
            {"id":"2","routine_key":"daily_quest"},
            {"id":"3","routine_key":"train_ants"},
        ]
        runnable = select_phase_eligible_tasks(tasks, {"phase":"Troop Training"})
        self.assertEqual([item["id"] for item in runnable], ["2","3"])
        self.assertEqual(len(tasks), 3)

    def test_phase_sync_rule_is_opt_in_and_validated_as_boolean(self):
        self.assertFalse(safe_execution_rules({})["sync_colony_action_phase"])
        self.assertTrue(safe_execution_rules({"sync_colony_action_phase":True})["sync_colony_action_phase"])
        with self.assertRaises(HTTPException):
            safe_execution_rules({"sync_colony_action_phase":"true"})


if __name__ == "__main__":
    unittest.main()
