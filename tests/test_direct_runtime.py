import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from app.auto_harvester import AutoHarvester, canonical_button_label
from app.runtime_worker import (
    DirectADBExecutor,
    has_diamond_purchase_prompt,
    routine_action_plan,
    shield_timer_seconds,
    tile_is_verified_empty,
)
from app.rotation_scheduler import RotationScheduler


class DirectRuntimeSafetyTests(unittest.TestCase):
    def test_tesseract_is_discovered_under_program_files_without_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            program_files = root / "Program Files"
            executable = program_files / "Tesseract-OCR" / "tesseract.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"test executable")
            with patch.dict(os.environ, {
                "TESSERACT_CMD": "",
                "ProgramFiles": str(program_files),
                "ProgramFiles(x86)": str(root / "Program Files (x86)"),
            }, clear=False), patch("app.auto_harvester.shutil.which", return_value=None):
                self.assertEqual(AutoHarvester._tesseract_command(), str(executable))

    def test_tesseract_is_discovered_under_program_files_x86_without_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            program_files = root / "Program Files"
            program_files_x86 = root / "Program Files (x86)"
            executable = program_files_x86 / "Tesseract-OCR" / "tesseract.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"test executable")
            with patch.dict(os.environ, {
                "TESSERACT_CMD": "",
                "ProgramFiles": str(program_files),
                "ProgramFiles(x86)": str(program_files_x86),
            }, clear=False), patch("app.auto_harvester.shutil.which", return_value=None):
                self.assertEqual(AutoHarvester._tesseract_command(), str(executable))

    def test_canonical_labels_include_game_controls_and_safety_markers(self):
        expected = {
            "Daisy": "Daisy", "Food": "Food", "Leaf": "Leaf",
            "Water": "Water", "Fungi": "Fungi", "Snail": "Snail",
            "Peanut": "Peanut", "Pheromone": "Pheromone",
            "Dark Cavern": "Dark Cavern", "T14": "T14",
            "Lv7": "Level 7", "Back": "Back", "Diamond": "Diamond",
            "Purchase": "Purchase",
        }
        for text, label in expected.items():
            with self.subTest(text=text):
                self.assertEqual(canonical_button_label(text), label)

    def test_diamond_prompt_is_hard_blocked_and_empty_tile_proof_is_required(self):
        self.assertTrue(has_diamond_purchase_prompt("Confirm spend 500 Diamonds"))
        self.assertTrue(has_diamond_purchase_prompt("Buy pack with 💎"))
        self.assertFalse(has_diamond_purchase_prompt("Diamonds: 500"))
        self.assertTrue(tile_is_verified_empty("Tile is Unoccupied"))
        self.assertTrue(tile_is_verified_empty("Empty tile"))
        self.assertFalse(tile_is_verified_empty("Tile Occupied"))
        self.assertFalse(tile_is_verified_empty("Not occupied"))

    def test_auto_bubble_only_runs_when_visible_timer_is_inside_configured_threshold(self):
        self.assertEqual(shield_timer_seconds("Shield expires in 18m"), 18 * 60)
        self.assertEqual(shield_timer_seconds("Shield expires in 1h 5m"), 65 * 60)
        self.assertEqual(shield_timer_seconds("Shield 12:30"), 12 * 60 + 30)
        self.assertIsNone(shield_timer_seconds("Shield is active"))
        options = {"auto_shield": True, "auto_shield_below_minutes": 30}
        self.assertEqual(routine_action_plan("shield", options, "Shield expires in 20m"), [("Shield",)])
        self.assertIsNone(routine_action_plan("shield", options, "Shield expires in 45m"))
        self.assertIsNone(routine_action_plan("shield", options, "Shield is active"))

    def test_human_confirmation_routines_have_no_autonomous_tap_plan(self):
        self.assertIsNone(routine_action_plan("dark_cavern", {}, "Dark Cavern"))
        self.assertIsNone(routine_action_plan("in_game_quiz", {}, "Question"))
        self.assertIsNone(routine_action_plan("host_rally", {}, "Rally"))
        self.assertEqual(
            routine_action_plan("train_ants", {"troop_tier": "T14", "troop_type": "Mover"}),
            [("Train",), ("T14",), ("Mover",), ("Train",)],
        )
        self.assertEqual(
            routine_action_plan("gather_resources", {"preferred_tile_level": 7, "collection_tile_guard": True}),
            [("Level 7",), ("Gather", "March")],
        )

    def test_adb_tap_uses_the_selected_loopback_port_and_exact_coordinates(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        completed = CompletedProcess(
            ["adb.exe"], 0, stdout="", stderr=""
        )
        with patch("app.runtime_worker.subprocess.run", return_value=completed) as run:
            executor._tap("C:/LDPlayer/adb.exe", 5555, 410, 286)
        self.assertEqual(
            run.call_args.args[0],
            ["C:/LDPlayer/adb.exe", "-s", "127.0.0.1:5555",
             "shell", "input", "tap", "410", "286"],
        )

    def test_best_region_requires_confident_ocr_or_a_matching_harvested_template(self):
        executor = DirectADBExecutor(harvester=object())
        regions = {"regions": [
            {"label": "Claim", "confidence": 40, "template_score": None},
            {"label": "Claim", "confidence": 20, "template_score": 0.75},
        ]}
        self.assertEqual(executor._best_region(regions, ("Claim",))["template_score"], 0.75)
        self.assertIsNone(executor._best_region(
            {"regions": [{"label": "Claim", "confidence": 40, "template_score": 0.2}]},
            ("Claim",),
        ))

    def test_rotation_rejects_concurrency_outside_one_to_six(self):
        scheduler = RotationScheduler(slot_runner=lambda *_args: {"state": "completed"})
        for invalid in (0, 7, -1):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "between 1 and 6"):
                    scheduler.start(["slot"], invalid)

    def test_rotation_status_defaults_to_idle_with_three_slots(self):
        status = RotationScheduler().status()
        self.assertFalse(status["active"])
        self.assertEqual(status["max_concurrent_slots"], 3)
        self.assertEqual(status["active_count"], 0)


if __name__ == "__main__":
    unittest.main()
