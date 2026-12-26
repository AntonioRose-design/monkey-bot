import json
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from types import SimpleNamespace

from PIL import Image, ImageDraw

from app.adb_stability import clear_registry, register_identity
from app.auto_harvester import (
    AutoHarvester, SCREEN_DEDUP_HAMMING_DISTANCE, OCR_TRIGGER_HAMMING_DISTANCE, SCREEN_DEDUP_OCR_WINDOW_SECONDS,
    _Worker, _fingerprint, _hamming_distance, canonical_button_label,
)


def png_bytes(size=(960, 540), color=(30, 40, 55)):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def patterned_png(reverse=False):
    image = Image.new("RGB", (960, 540), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    for index, left in enumerate(range(0, 960, 120)):
        value = 255 if bool(index % 2) != reverse else 0
        draw.rectangle((left, 0, left + 119, 539), fill=(value, value, value))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class AutoHarvesterTests(unittest.TestCase):
    def setUp(self):
        # Input identity guard: exploration taps need a resolved identity.
        clear_registry()
        register_identity("adb.exe", "emulator-5554", index=0)

    def tearDown(self):
        clear_registry()
    def test_harvester_imports_the_global_process_hook_after_future_annotations(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "auto_harvester.py").read_text(encoding="utf-8")
        self.assertLess(source.index("from __future__ import annotations"), source.index("import app.process_utils"))

    def test_colony_screen_deduplication_uses_requested_thresholds(self):
        self.assertEqual(SCREEN_DEDUP_HAMMING_DISTANCE, 24)
        self.assertEqual(SCREEN_DEDUP_OCR_WINDOW_SECONDS, 20.0)

    def test_ocr_is_only_retriggered_for_hash_shift_over_12_or_forced_active_work(self):
        self.assertEqual(OCR_TRIGGER_HAMMING_DISTANCE,12)
        with tempfile.TemporaryDirectory() as folder:
            harvester=AutoHarvester(Path(folder))
            worker=_Worker("instance-active","adb.exe",5555,2.0)
            harvester._workers[worker.instance_id]=worker
            labels=["Claim"]
            def regions(_image):
                return ([{"label":labels[0],"left":300,"top":180,"width":70,"height":30,"confidence":95.0}],"available")
            harvester._ocr_regions=regions
            first=harvester._process_frame(worker.instance_id,png_bytes(),force_ocr=True)
            self.assertIsNotNone(first)
            labels[0]="Close X"
            second=harvester._process_frame(worker.instance_id,png_bytes(),force_ocr=True)
            self.assertIsNotNone(second)
            self.assertEqual(second["buttons"][0]["label"],"Close X")

    def test_canonical_button_labels_match_only_supported_game_actions(self):
        expected = {
            "Free": "Free",
            "CLAIM!": "Claim",
            "Hatch": "Hatch",
            "Train": "Train",
            "Gather": "Gather",
            "Search": "Search",
            "March": "March",
            "Shield": "Shield",
            "Heal": "Heal",
            "Help": "Help",
            "Close X": "Close X",
            "X": "Close X",
        }
        for raw, label in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(canonical_button_label(raw), label)
        self.assertEqual(canonical_button_label("Building"), "Building")
        self.assertEqual(canonical_button_label("Go"), "Go")

    def test_manage_char_and_build_drawer_labels_are_harvestable(self):
        for label in ("Manage Char.", "Manage Char", "Manage Characters", "Build", "Construct"):
            with self.subTest(label=label):
                self.assertEqual(canonical_button_label(label), label)

    def test_ocr_allowlist_contains_exact_hud_monetization_alliance_and_event_labels(self):
        expected = (
            "Specialized Ant", "Quests", "More", "Build (0/1)", "Research (0/1)",
            "Mantis Cave", "Repel Invaders", "Daily Quest", "Alliance Territory",
            "Gift Level", "Alliance War", "Alliance Tech", "Alliance Treasury",
            "Alliance Member", "Alliance Shop", "Alliance Mail", "Alliance Help",
            "Weekly Discount", "Speed ↑", "Stock", "Rank Reward",
            "Daily Challenge", "Daily Reward", "Regular Events", "Holiday Events",
            "Upcoming Events", "Event Center", "Specialized Ant Operation",
            "Global Ace Ant", "Elite Tournament", "Break Through", "Garden Mayhem",
            "Jester's Showtime", "Advent Calendar Gift Box", "Lucky Carnival",
            "Aggression", "Gala Shop", "Hostile", "Irrelevant", "Symbiotic", "OK",
        )
        for label in expected:
            with self.subTest(label=label):
                self.assertEqual(canonical_button_label(label), label)
        for label in ("First Top-up", "Timed Top-Up", "1st Top-up Rebate", "Gene Weekly Pass", "$4.99"):
            with self.subTest(blocked=label):
                self.assertEqual(canonical_button_label(label), "Spend Block")
        self.assertEqual(canonical_button_label("Buy box x1"), "Buy Box")
        for label in (
            "Quick Complete", "Speed Up Now", "500 💎 Speed Up Now",
            "200 💎 Speed Up Now", "SVIP Privilege Card", "30-Day SVIP Card",
            "90-Day SVIP Card", "Permanent SVIP Card",
        ):
            with self.subTest(blocked=label):
                self.assertEqual(canonical_button_label(label), "Spend Block")

    def test_commander_gift_vip_heal_and_relocation_ocr_labels_are_supported(self):
        for label in (
            "Commander Info", "Gear", "Gene", "Cell", "Totem", "Organ", "Builder",
            "Researcher", "Trainer", "Combat", "Specialized Ant", "Bag", "Aid",
            "Gift Center", "Login Box", "Login Gift", "VIP Level", "Obtain Points",
            "VIP Points", "Use", "Queen's Cavern", "Select All", "Auto Use", "Q",
            "Resource Boxes are automatically used during Auto Use", "Magnifying Glass",
            "Predator Nest", "Search", "Level", "Bazaar",
            "Transport Resources", "Transport Cap", "Transport Fee",
            "Alliance Member", "Transport", "Transport Successful",
            "Transported", "Amount", "Collect Larvae", "Honor Level",
            "Mark of Honor", "Not reached",
        ):
            with self.subTest(label=label):
                self.assertEqual(canonical_button_label(label), label)
        for label in (
            "Growth Weekly Pass", "Ant Growth Supply", "Gardener", "Cell Weekly Pass",
            "Supply Monthly Card", "Golden Monthly Pass", "Subscribe", "Silver Weekly Pass",
            "Global Relocate", "State List", "Relocation Rules", "Nest Defense",
            "Reset", "Replace", "Unequip", "Get Materials",
        ):
            with self.subTest(blocked=label):
                self.assertEqual(canonical_button_label(label), "Spend Block")

    def test_ocr_allowlist_contains_exact_alliance_coin_items_and_prices(self):
        self.assertEqual(canonical_button_label("T1 Gear Upgrade Material"), "T1 Gear Upgrade Material")
        self.assertEqual(canonical_button_label("5-min Speed ↑"), "5-min Speed ↑")
        self.assertEqual(canonical_button_label("Plus"), "+")
        self.assertEqual(canonical_button_label("Minus"), "-")
        self.assertEqual(canonical_button_label("1,000"), "1,000")
        self.assertEqual(canonical_button_label("2,400"), "2,400")

    def test_ocr_allowlist_contains_all_nest_buildings_arena_modes_and_daily_quest_rows(self):
        from app.auto_explorer import BUILDING_EXPLORATION_TARGETS, DAILY_QUEST_TASKS, ARENA_MODES

        for label in BUILDING_EXPLORATION_TARGETS:
            with self.subTest(building=label):
                self.assertEqual(canonical_button_label(label), label)
        for label in (
            "Legacy", "Odyssey", "Common", "Exclusively", "Make",
            "Resin Production", "Legacy Storage", "Auto", "Start",
            "Produce", "Start Production", "Odyssey Reward",
        ):
            with self.subTest(evolution_label=label):
                self.assertEqual(canonical_button_label(label), label)
        for label in (*ARENA_MODES, "Exchange Shop", "Daily Quest"):
            with self.subTest(label=label):
                self.assertEqual(canonical_button_label(label), label)
        for task in DAILY_QUEST_TASKS:
            with self.subTest(task=task["label"]):
                self.assertEqual(canonical_button_label(task["label"]), task["label"])
        self.assertEqual(canonical_button_label("30"), "Milestone 30")
        self.assertEqual(canonical_button_label("Buy box x1"), "Buy Box")

    def test_live_inspection_preserves_spatial_raw_ocr_words(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            raw_words = [
                {"text":"Colony", "left":900, "top":18, "width":60, "height":24, "confidence":91.0},
                {"text":"Action", "left":965, "top":18, "width":68, "height":24, "confidence":92.0},
            ]
            with patch.object(
                harvester, "_ocr_scan",
                return_value=([], "Colony Action", "available", raw_words),
            ) as scan:
                result = harvester.inspect_live_frame("instance-raw-ocr", png_bytes())
            scan.assert_called_once()
            self.assertEqual(result["raw_regions"], raw_words)
            self.assertEqual(result["text"], "Colony Action")

    def test_changed_screen_is_saved_and_ocr_button_is_cropped_once(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker(
                instance_id="instance-123",
                adb_path="adb.exe",
                adb_port=5555,
                interval_seconds=2.0,
            )
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: (
                [{
                    "label": "Claim",
                    "left": 400,
                    "top": 200,
                    "width": 70,
                    "height": 32,
                    "confidence": 96.5,
                }],
                "available",
            )

            metadata = harvester._process_frame(worker.instance_id, png_bytes())

            self.assertIsNotNone(metadata)
            self.assertEqual(metadata["button_count"], 1)
            self.assertEqual(metadata["ocr_status"], "available")
            self.assertTrue((harvester.screens_dir / metadata["screen_file"]).is_file())
            button_file = metadata["buttons"][0]["file"]
            button_path = harvester.buttons_dir / button_file
            self.assertTrue(button_path.is_file())
            self.assertEqual(worker.screens_harvested, 1)
            self.assertEqual(worker.buttons_harvested, 1)

            duplicate = harvester._process_frame(worker.instance_id, png_bytes())
            self.assertIsNone(duplicate)
            self.assertEqual(worker.screens_harvested, 1)

            gallery = harvester.gallery()
            self.assertEqual(gallery["screen_count"], 1)
            self.assertEqual(gallery["button_count"], 1)
            self.assertEqual(gallery["buttons"][0]["label"], "Claim")
            self.assertIsNotNone(harvester.media_path("screens", metadata["screen_file"]))
            self.assertIsNotNone(harvester.media_path("buttons", button_file))
            self.assertIsNone(harvester.media_path("screens", "../outside.png"))

    def test_changed_frame_fingerprint_detects_different_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("instance-abc", "adb.exe", 5555, 2.0)
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: ([], "pytesseract_not_installed")
            first = harvester._process_frame(worker.instance_id, patterned_png())
            second = harvester._process_frame(worker.instance_id, patterned_png(reverse=True))
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertNotEqual(first["fingerprint"], second["fingerprint"])
            self.assertEqual(worker.screens_harvested, 2)


    def test_dhash_tolerance_deduplicates_near_identical_frames_across_restarts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first_image = Image.new("RGB", (960, 540), (30, 40, 55))
            second_image = Image.new("RGB", (960, 540), (31, 40, 55))
            first_hash = _fingerprint(first_image)
            second_hash = _fingerprint(second_image)
            self.assertLessEqual(_hamming_distance(first_hash, second_hash), 10)

            first_harvester = AutoHarvester(root)
            first = first_harvester._process_frame("instance-one", png_bytes(color=(30, 40, 55)))
            self.assertIsNotNone(first)

            restarted_harvester = AutoHarvester(root)
            duplicate = restarted_harvester._process_frame(
                "instance-two", png_bytes(color=(31, 40, 55)),
            )
            self.assertIsNone(duplicate)
            self.assertEqual(len(list(restarted_harvester.screens_dir.glob("*.png"))), 1)

    def test_fingerprint_ignores_animated_particles_and_event_timer_borders(self):
        base = Image.new("RGB", (960, 540), (25, 32, 40))
        ImageDraw.Draw(base).rectangle((260, 170, 700, 380), fill=(130, 145, 155))
        changed = base.copy()
        draw = ImageDraw.Draw(changed)
        draw.rectangle((0, 0, 140, 90), fill=(250, 210, 30))
        draw.rectangle((820, 0, 959, 110), fill=(240, 50, 50))
        draw.ellipse((420, 240, 454, 274), fill=(255, 255, 255))
        self.assertLessEqual(
            _hamming_distance(_fingerprint(base), _fingerprint(changed)), 24,
        )

    def test_runtime_dedup_uses_twenty_four_bit_hamming_tolerance(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            with patch("app.auto_harvester._fingerprint", side_effect=[
                "0000000000000000", "00000000000fffff",
            ]), patch.object(harvester, "_ocr_regions", return_value=([], "available")):
                first = harvester._process_frame("slot", png_bytes())
                second = harvester._process_frame("slot", png_bytes(color=(40, 50, 60)))
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            self.assertEqual(harvester.gallery()["screen_count"], 1)

    def test_identical_ocr_label_sets_deduplicate_frames_within_twenty_seconds(self):
        region = {
            "label": "Food", "left": 100, "top": 80,
            "width": 48, "height": 24, "confidence": 95.0,
        }
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            with patch("app.auto_harvester._fingerprint", side_effect=[
                "0000000000000000", "ffffffffffffffff",
            ]), patch.object(harvester, "_ocr_regions",
                             return_value=([region], "available")), patch(
                "app.auto_harvester.time.time", side_effect=[100.0, 119.9],
            ):
                first = harvester._process_frame("slot", png_bytes())
                second = harvester._process_frame("slot", png_bytes(color=(70, 80, 90)))
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            self.assertEqual(harvester.gallery()["screen_count"], 1)

    def test_identical_ocr_label_sets_are_allowed_after_twenty_seconds(self):
        region = {
            "label": "Food", "left": 100, "top": 80,
            "width": 48, "height": 24, "confidence": 95.0,
        }
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            with patch("app.auto_harvester._fingerprint", side_effect=[
                "0000000000000000", "ffffffffffffffff",
            ]), patch.object(harvester, "_ocr_regions",
                             return_value=([region], "available")), patch(
                "app.auto_harvester.time.time", side_effect=[100.0, 120.1],
            ):
                first = harvester._process_frame("slot", png_bytes())
                second = harvester._process_frame("slot", png_bytes(color=(70, 80, 90)))
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertEqual(harvester.gallery()["screen_count"], 2)

    def test_startup_cleanup_deduplicates_same_ocr_labels_within_twenty_seconds(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            screens = root / "screens"
            buttons = root / "buttons"
            screens.mkdir(parents=True)
            buttons.mkdir(parents=True)
            first_bytes = patterned_png()
            second_bytes = patterned_png(reverse=True)
            with Image.open(BytesIO(first_bytes)) as image:
                first_hash = _fingerprint(image)
            with Image.open(BytesIO(second_bytes)) as image:
                second_hash = _fingerprint(image)
            self.assertGreater(_hamming_distance(first_hash, second_hash), 24)

            for name, data, captured in (
                ("older", first_bytes, "2026-12-11T10:00:00+00:00"),
                ("newer", second_bytes, "2026-12-11T10:00:19+00:00"),
            ):
                (screens / (name + ".png")).write_bytes(data)
                (screens / (name + ".json")).write_text(json.dumps({
                    "instance_id": name,
                    "captured_at": captured,
                    "screen_file": name + ".png",
                    "ocr_label_set": ["food", "help"],
                    "buttons": [],
                }), encoding="utf-8")

            harvester = AutoHarvester(root)
            self.assertEqual([path.name for path in screens.glob("*.png")], ["newer.png"])
            self.assertEqual(harvester.gallery()["screen_count"], 1)

    def test_button_templates_are_unique_by_normalized_label_and_screen_bucket(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            regions = [
                {"label": "Food", "left": 100, "top": 80, "width": 48, "height": 24, "confidence": 92.0},
                {"label": "FOOD", "left": 300, "top": 80, "width": 48, "height": 24, "confidence": 91.0},
            ]
            saved = harvester._process_frame(
                "instance-food", png_bytes(), regions_override=regions,
                ocr_status_override="available",
            )
            self.assertIsNotNone(saved)
            self.assertEqual(saved["button_count"], 1)
            self.assertEqual(saved["buttons"][0]["screen_bucket"], saved["screen_bucket"])
            self.assertEqual(harvester.gallery()["button_count"], 1)
            image = Image.new("RGB", (960, 540), (30, 40, 55))
            score = harvester._template_score(
                "a-different-emulator", image, regions[0],
            )
            self.assertIsNotNone(score)
            self.assertEqual(regions[0]["template_method"], "CLAHE edge pyramid")
            self.assertTrue(regions[0]["template_file"])
            self.assertIn(regions[0]["template_scale"], (0.75, 0.85, 0.95, 1.0, 1.1, 1.2, 1.35))

    def test_exploration_never_taps_a_target_overlapping_diamond_or_purchase_controls(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (960, 540), (20, 20, 20))
            regions = [
                {"label": "Snail", "left": 400, "top": 220, "width": 60, "height": 30, "confidence": 95.0},
                {"label": "Diamond", "left": 450, "top": 215, "width": 70, "height": 35, "confidence": 98.0},
            ]
            with patch("app.auto_harvester.run_hidden") as run:
                tapped = harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Snail",
                )
            self.assertFalse(tapped)
            run.assert_not_called()

    def test_exploration_can_tap_safe_target_despite_remote_hud_diamond_and_event_badges(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (960, 540), (20, 20, 20))
            regions = [
                {"label": "Snail", "left": 100, "top": 220, "width": 60, "height": 30, "confidence": 95.0},
                {"label": "Go", "left": 700, "top": 220, "width": 60, "height": 30, "confidence": 95.0},
                {"label": "Diamond", "left": 820, "top": 12, "width": 62, "height": 22, "confidence": 98.0},
                {"label": "Top-up", "left": 870, "top": 120, "width": 65, "height": 24, "confidence": 95.0},
            ]
            completed = CompletedProcess(["adb"], 0, stdout="", stderr="")
            with patch("app.auto_harvester.random.randint", return_value=0), patch(
                "app.adb_transport.run_adb_command", return_value=completed,
            ) as run, patch.object(
                harvester, "_capture_png", return_value=png_bytes(),
            ), patch.object(
                harvester, "_ocr_scan", return_value=(regions, "Snail Go Diamond Top-up", "available"),
            ):
                tapped = harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Snail",
                )
            self.assertTrue(tapped)
            run.assert_called_once()

    def test_ocr_scan_upscales_grayscales_autocontrasts_sharpens_and_restores_coordinates(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (200, 100), (90, 100, 110))
            fake = type(sys)("pytesseract")
            fake.pytesseract = type("TesseractConfig", (), {"tesseract_cmd": None})()
            fake.Output = type("Output", (), {"DICT": "dict"})()
            observed = {}

            def image_to_data(processed, **kwargs):
                observed["mode"] = processed.mode
                observed["size"] = processed.size
                observed["config"] = kwargs.get("config")
                return {
                    "text": ["Alliance"],
                    "conf": ["96"],
                    "left": [100], "top": [80], "width": [50], "height": [36],
                    "block_num": [1], "par_num": [1], "line_num": [1],
                }

            fake.image_to_data = image_to_data
            with patch.dict(sys.modules, {"pytesseract": fake}), patch(
                "app.screen_inspector.rapidocr_words", return_value=None,
            ), patch.object(
                harvester, "_tesseract_command", return_value="tesseract",
            ):
                regions, full_text, status = harvester._ocr_scan(image)

            self.assertEqual(status, "available")
            self.assertEqual(full_text, "Alliance")
            self.assertEqual(observed, {
                "mode": "L", "size": (400, 200), "config": "--psm 11",
            })
            self.assertEqual(
                regions,
                [{"label": "Alliance", "left": 50, "top": 40,
                  "width": 25, "height": 18, "confidence": 96.0}],
            )

    def test_auto_explore_opens_left_build_or_construct_drawer_before_building_ocr(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        building_list = [
            {"label": "Melee Soldier Habitat", "left": 90, "top": 205,
             "width": 220, "height": 28, "confidence": 96},
            {"label": "Go", "left": 760, "top": 207,
             "width": 60, "height": 24, "confidence": 97},
        ]
        worker = SimpleNamespace(
            instance_id="slot-build-drawer", adb_path="adb.exe",
            adb_serial="127.0.0.1:5555",
        )
        for opener_label in ("Build", "Construct"):
            with self.subTest(opener=opener_label), tempfile.TemporaryDirectory() as folder:
                harvester = AutoHarvester(Path(folder))
                opener_regions = [{
                    "label": opener_label, "left": 18, "top": 245,
                    "width": 66, "height": 28, "confidence": 98,
                }]
                with patch.object(
                    harvester, "_capture_exploration_frame",
                    side_effect=[
                        (image, opener_regions, None),
                        (image, building_list, None),
                    ],
                ), patch.object(harvester, "_send_adb_input") as tap, patch(
                    "app.auto_harvester.time.sleep",
                ):
                    self.assertTrue(harvester._open_building_drawer(worker))
                tap.assert_called_once()
                args = tap.call_args.args
                self.assertEqual(args[:3], ("adb.exe", "127.0.0.1:5555", "tap"))
                self.assertGreater(int(args[4]), 0)

    def test_building_go_exploration_uses_safe_interior_and_verifies_expected_scene(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        regions = [
            {"label": "Build", "left": 18, "top": 160, "width": 65, "height": 26, "confidence": 97},
            {"label": "Melee Soldier Habitat", "left": 80, "top": 220, "width": 210, "height": 28, "confidence": 96},
            {"label": "Go", "left": 780, "top": 220, "width": 60, "height": 28, "confidence": 98},
        ]
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            with patch.object(harvester, "_capture_png", return_value=png_bytes()), patch.object(
                harvester, "_ocr_scan", return_value=(regions, "Build Melee Soldier Habitat Go", "available"),
            ), patch.object(harvester, "_send_adb_input") as tap:
                self.assertTrue(harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Melee Soldier Habitat",
                ))
            tap.assert_called_once()
            call = tap.call_args.args
            self.assertEqual(call[:3], ("adb.exe", "127.0.0.1:5555", "tap"))
            x, y = int(call[3]), int(call[4])
            self.assertGreaterEqual(x, 792)
            self.assertLessEqual(x, 828)
            self.assertGreaterEqual(y, 226)
            self.assertLessEqual(y, 242)

    def test_standard_alliance_shop_navigation_ignores_remote_hud_monetization_terms(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        worker = SimpleNamespace(
            instance_id="slot-shop-tabs", adb_path="adb.exe",
            adb_serial="127.0.0.1:5555",
        )
        background = [
            {"label": "Pass", "left": 440, "top": 12, "width": 50, "height": 20, "confidence": 95},
            {"label": "Diamond", "left": 885, "top": 10, "width": 60, "height": 20, "confidence": 95},
            {"label": "Top-up", "left": 878, "top": 110, "width": 70, "height": 22, "confidence": 95},
        ]
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            # "Alliance" excluded: tech-audit P2 made it a strict destination
            # scene (no longer same_scene), so an unchanged nest frame after
            # tapping it is correctly not a proven transition. Covered by
            # test_destination_proof_scene_arbiter replay fixtures.
            for index, label in enumerate(("War", "Speed ↑", "Resource", "Shop", "Quests", "More")):
                regions = [
                    {"label": label, "left": 180 + index * 8, "top": 250,
                     "width": 80, "height": 26, "confidence": 96},
                    *background,
                ]
                with self.subTest(label=label), patch.object(
                    harvester, "_capture_exploration_frame",
                    return_value=(image, regions, None),
                ), patch.object(harvester, "_send_adb_input") as tap, patch(
                    "app.auto_harvester.time.sleep",
                ):
                    self.assertTrue(harvester._tap_exploration_region(
                        worker, image, regions, label, require_transition=False,
                    ))
                tap.assert_called_once()

    def test_exploration_skips_low_confidence_ocr_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (960, 540), (20, 20, 20))
            regions = [
                {"label": "Snail", "left": 400, "top": 220, "width": 60, "height": 30, "confidence": 45.0},
            ]
            with patch("app.auto_harvester.run_hidden") as run:
                tapped = harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Snail",
                )
            self.assertFalse(tapped)
            run.assert_not_called()

    def test_exploration_taps_only_allowlisted_ocr_targets_with_safe_interior_targeting(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (960, 540), (20, 20, 20))
            regions = [
                {"label": "Snail", "left": 400, "top": 220, "width": 60, "height": 30, "confidence": 95.0},
                {"label": "Go", "left": 700, "top": 220, "width": 60, "height": 30, "confidence": 95.0},
                {"label": "Diamond", "left": 820, "top": 20, "width": 60, "height": 24, "confidence": 98.0},
            ]
            completed = CompletedProcess(["adb"], 0, stdout="", stderr="")
            with patch(
                "app.adb_transport.run_adb_command", return_value=completed,
            ) as run, patch.object(
                harvester, "_capture_png", return_value=png_bytes(),
            ), patch.object(
                harvester, "_ocr_scan", return_value=(regions, "Snail Go Diamond", "available"),
            ):
                tapped = harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Snail",
                )
                rejected = harvester._tap_explore_target(
                    "adb.exe", "127.0.0.1:5555", image, regions, "Diamond",
                )
            self.assertTrue(tapped)
            self.assertFalse(rejected)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], "adb.exe")
            # Alias is handed to the central transport, which rewrites it
            # to the registered canonical serial (test_adb_stability).
            self.assertEqual(run.call_args.args[1], "127.0.0.1:5555")
            tap_command = run.call_args.args[2]
            self.assertEqual(tap_command[:3], ["shell", "input", "tap"])
            tap_x, tap_y = int(tap_command[3]), int(tap_command[4])
            go_region = regions[1]
            # A building exploration target must press its associated Go control,
            # not the OCR label naming the building. The chosen point stays in the
            # Go hitbox's 20% inset and safely clear of the nearby Diamond region.
            self.assertGreaterEqual(tap_x, go_region["left"] + go_region["width"] * 0.20)
            self.assertLessEqual(tap_x, go_region["left"] + go_region["width"] * 0.80)
            self.assertGreaterEqual(tap_y, go_region["top"] + go_region["height"] * 0.20)
            self.assertLessEqual(tap_y, go_region["top"] + go_region["height"] * 0.80)
            diamond = regions[2]
            dx = max(
                diamond["left"] - (go_region["left"] + go_region["width"]),
                go_region["left"] - (diamond["left"] + diamond["width"]),
                0,
            )
            dy = max(
                diamond["top"] - (go_region["top"] + go_region["height"]),
                go_region["top"] - (diamond["top"] + diamond["height"]),
                0,
            )
            self.assertGreaterEqual((dx * dx + dy * dy) ** 0.5, 30)
            self.assertGreater(tap_x, regions[0]["left"] + regions[0]["width"])

    def test_exploration_swipe_refuses_a_paid_action_corridor(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            image = Image.new("RGB", (960, 540), (20, 20, 20))
            hazards = [
                {"label": "Purchase", "left": 460, "top": 270, "width": 80, "height": 40},
            ]
            with patch("app.auto_harvester.run_hidden") as run:
                allowed = harvester._safe_exploration_swipe(
                    "adb.exe", "127.0.0.1:5555", image, hazards,
                )
            self.assertFalse(allowed)
            run.assert_not_called()

    def test_startup_cleanup_purges_duplicate_layouts_buttons_and_orphan_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            screens = root / "screens"
            buttons = root / "buttons"
            screens.mkdir(parents=True)
            buttons.mkdir(parents=True)
            screen_data = png_bytes()
            crop_data = png_bytes(size=(80, 40), color=(80, 90, 100))
            with Image.open(BytesIO(screen_data)) as image:
                bucket = _fingerprint(image)

            (screens / "older.png").write_bytes(screen_data)
            (buttons / "older-food.png").write_bytes(crop_data)
            (screens / "older.json").write_text(json.dumps({
                "instance_id": "old-slot",
                "captured_at": "2026-12-10T10:00:00+00:00",
                "screen_file": "older.png",
                "buttons": [{
                    "label": "Food", "file": "older-food.png",
                    "confidence": 80, "screen_bucket": bucket,
                }],
            }), encoding="utf-8")

            (screens / "newer.png").write_bytes(screen_data)
            (buttons / "newer-food.png").write_bytes(crop_data)
            (screens / "newer.json").write_text(json.dumps({
                "instance_id": "new-slot",
                "captured_at": "2026-12-11T10:00:00+00:00",
                "screen_file": "newer.png",
                "buttons": [{
                    "label": "FOOD", "file": "newer-food.png",
                    "confidence": 95, "screen_bucket": bucket,
                }],
            }), encoding="utf-8")
            (buttons / "orphan.png").write_bytes(crop_data)

            harvester = AutoHarvester(root)

            self.assertEqual([path.name for path in screens.glob("*.png")], ["newer.png"])
            self.assertEqual([path.name for path in buttons.glob("*.png")], ["newer-food.png"])
            retained = json.loads((screens / "newer.json").read_text(encoding="utf-8"))
            self.assertEqual(retained["button_count"], 1)
            self.assertEqual(retained["buttons"][0]["label"], "FOOD")
            self.assertEqual(harvester.gallery()["screen_count"], 1)
            self.assertEqual(harvester.gallery()["button_count"], 1)
            self.assertEqual(len(harvester._known_screen_hashes), 1)
            self.assertEqual(len(harvester._button_keys), 1)

    def test_cleanup_enforces_screen_and_button_count_caps(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch("app.auto_harvester.MAX_SCREEN_LAYOUTS", 1), \
             patch("app.auto_harvester.MAX_BUTTON_TEMPLATES", 1):
            root = Path(folder)
            screens = root / "screens"
            buttons = root / "buttons"
            screens.mkdir(parents=True)
            buttons.mkdir(parents=True)

            first_bytes = patterned_png()
            second_bytes = patterned_png(reverse=True)
            (screens / "first.png").write_bytes(first_bytes)
            (screens / "first.json").write_text(json.dumps({
                "instance_id": "first", "captured_at": "2026-12-10T10:00:00+00:00",
                "screen_file": "first.png", "buttons": [],
            }), encoding="utf-8")

            (screens / "second.png").write_bytes(second_bytes)
            (buttons / "food.png").write_bytes(png_bytes(size=(40, 20)))
            (buttons / "snail.png").write_bytes(png_bytes(size=(40, 20), color=(90, 80, 70)))
            # Ensure the newest layout is deterministic on Windows filesystems, where
            # adjacent writes may receive identical timestamp resolution.
            os.utime(screens / "first.png", (100, 100))
            os.utime(screens / "second.png", (200, 200))

            (screens / "second.json").write_text(json.dumps({
                "instance_id": "second", "captured_at": "2026-12-11T10:00:00+00:00",
                "screen_file": "second.png",
                "buttons": [
                    {"label": "Food", "file": "food.png", "confidence": 99},
                    {"label": "Snail", "file": "snail.png", "confidence": 70},
                ],
            }), encoding="utf-8")

            harvester = AutoHarvester(root)
            self.assertEqual(len(list(screens.glob("*.png"))), 1)
            self.assertEqual(len(list(buttons.glob("*.png"))), 1)
            self.assertEqual(harvester.gallery()["screen_count"], 1)
            self.assertEqual(harvester.gallery()["button_count"], 1)

    def test_cleanup_enforces_total_byte_cap(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch("app.auto_harvester.MAX_HARVEST_LIBRARY_BYTES", 1):
            root = Path(folder)
            screens = root / "screens"
            buttons = root / "buttons"
            screens.mkdir(parents=True)
            buttons.mkdir(parents=True)
            (screens / "oversized.png").write_bytes(png_bytes())
            (screens / "oversized.json").write_text(json.dumps({
                "instance_id": "oversized",
                "captured_at": "2026-12-11T10:00:00+00:00",
                "screen_file": "oversized.png",
                "buttons": [],
            }), encoding="utf-8")

            harvester = AutoHarvester(root)
            self.assertEqual(list(screens.glob("*.png")), [])
            self.assertEqual(harvester.gallery()["screen_count"], 0)
            self.assertLessEqual(harvester._library_bytes, 1)

    def test_verified_image_path_accepts_only_confined_pngs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            harvester = AutoHarvester(root)
            screen = harvester.screens_dir / "screen.png"
            button = harvester.buttons_dir / "button.png"
            screen.write_bytes(png_bytes())
            button.write_bytes(png_bytes(size=(80, 40)))
            outside = root.parent / (Path(folder).name + "-outside.png")
            outside.write_bytes(png_bytes())
            try:
                self.assertEqual(harvester.image_path("screens/screen.png"), screen.resolve())
                self.assertEqual(harvester.image_path("buttons/button.png"), button.resolve())
                for value in (
                    "../outside.png",
                    "screens/../../outside.png",
                    "screens\\..\\outside.png",
                    str(outside),
                    "screens/not-an-image.txt",
                    "other/screen.png",
                ):
                    with self.subTest(path=value):
                        self.assertIsNone(harvester.image_path(value))

                link = harvester.buttons_dir / "outside-link.png"
                try:
                    link.symlink_to(outside)
                except (OSError, NotImplementedError):
                    return
                self.assertIsNone(harvester.image_path("buttons/outside-link.png"))
            finally:
                outside.unlink(missing_ok=True)

    def test_worker_pauses_without_emulator_and_does_not_spam_adb_offline_warnings(self):
        class StopAfterOneWait:
            def __init__(self):
                self.stopped = False
            def is_set(self):
                return self.stopped
            def wait(self, _seconds):
                self.stopped = True
                return True

        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("instance-offline", "adb.exe", 5620, 2.0)
            worker.stop_event = StopAfterOneWait()
            harvester._workers[worker.instance_id] = worker
            with patch.object(harvester, "_device_is_running", return_value=False), patch.object(harvester, "_capture_png") as capture, patch("app.auto_harvester.record_execution_log") as log:
                harvester._run(worker)

        capture.assert_not_called()
        self.assertEqual(worker.state, "stopped")
        messages = [call.args[3] for call in log.call_args_list if len(call.args) > 3]
        self.assertTrue(any("paused" in message.lower() for message in messages))
        self.assertFalse(any(call.args[2] == "WARN" for call in log.call_args_list if len(call.args) > 2))

    def test_capture_uses_resolved_adb_serial_without_connecting_to_a_guessed_port(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            capture = CompletedProcess(
                ["adb", "-s", "emulator-5554", "exec-out", "screencap", "-p"],
                0, stdout=png_bytes(), stderr=b"",
            )
            with patch("app.auto_harvester.run_hidden", return_value=capture) as run:
                data = harvester._capture_png("adb.exe", "emulator-5554")
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[0],
                ["adb.exe", "-s", "127.0.0.1:5555", "exec-out", "screencap", "-p"],
            )

    def test_device_probe_checks_the_resolved_serial_without_a_connect_guess(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            result = CompletedProcess(
                ["adb.exe", "devices", "-l"], 0,
                stdout="List of devices attached\n127.0.0.1:5555 device product:test\n",
                stderr="",
            )
            with patch("app.auto_harvester.run_hidden", return_value=result) as run:
                self.assertTrue(harvester._device_is_running("adb.exe", "emulator-5554"))
            run.assert_called_once_with(
                ["adb.exe", "devices", "-l"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=3, check=False,
            )

    def test_invalid_adb_image_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            capture = CompletedProcess(["adb"], 1, stdout=b"not a png", stderr=b"offline")
            with patch("app.auto_harvester.run_hidden", return_value=capture):
                with self.assertRaisesRegex(RuntimeError, "offline"):
                    harvester._capture_png("adb.exe", "127.0.0.1:5555")


if __name__ == "__main__":
    unittest.main()
