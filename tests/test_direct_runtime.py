import os
import tempfile
import threading
import time
import unittest
from queue import Queue
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, patch

from app.adb_stability import clear_registry, register_identity
from app.auto_harvester import AutoHarvester, canonical_button_label
from app.runtime_worker import (
    DirectADBExecutor,
    has_diamond_purchase_prompt,
    next_sleep_start,
    quiz_question_confidence_ok,
    routine_action_plan,
    shield_timer_seconds,
    tile_is_verified_empty,
    target_has_monetization_hazard,
    routine_talent_tree,
    parse_compact_amount,
    parse_upgrade_resource_requirements,
    building_upgrade_precheck,
    routine_commander_gear_set,
    parse_bazaar_transport_terms,
    allocate_bazaar_transport,
    honor_level_requirements_met,
)
from app.rotation_scheduler import RotationScheduler
from app.database import connect, initialize_database
from app.runtime_worker import _claim_direct_task, DirectRuntimeManager


class BazaarAndHonorRequirementTests(unittest.TestCase):
    def test_bazaar_transport_terms_require_explicit_cap_and_fee(self):
        self.assertEqual(
            parse_bazaar_transport_terms("Transport Cap: 2.5M\nTransport Fee: 5%"),
            {"transport_cap": 2500000, "transport_fee_percent": 5.0},
        )
        self.assertEqual(
            parse_bazaar_transport_terms("Transport Cap: 2.5M\nTransport Fee %: 5"),
            {"transport_cap": 2500000, "transport_fee_percent": 5.0},
        )
        self.assertIsNone(parse_bazaar_transport_terms("Cap 2.5M\nFee 5%"))
        self.assertIsNone(parse_bazaar_transport_terms("Transport Cap: 0\nTransport Fee: 5%"))
        self.assertIsNone(parse_bazaar_transport_terms("Transport Cap: 2M\nTransport Fee: 105%"))

    def test_bazaar_allocation_obeys_total_cap_and_fee_adjusted_reserve_floors(self):
        balances = {"food": 1000, "leaf": 900, "water": 800, "fungus": 700}
        floors = {"food": 500, "leaf": 500, "water": 600, "fungus": 600}
        allocations = allocate_bazaar_transport(balances, floors, 600, 10)
        self.assertEqual(allocations, {"food": 454, "leaf": 146, "water": 0, "fungus": 0})
        self.assertLessEqual(sum(allocations.values()), 600)
        for resource, amount in allocations.items():
            self.assertGreaterEqual(balances[resource] - amount - int((amount * 10 + 99) // 100), floors[resource])
        with self.assertRaises(ValueError):
            allocate_bazaar_transport({**balances, "water": None}, floors, 600, 10)

    def test_honor_level_requires_both_green_met_building_and_mark_of_honor_rows(self):
        from PIL import Image
        image = Image.new("RGB", (120, 100), (0, 0, 0))
        image.putpixel((20, 20), (30, 180, 40))
        image.putpixel((80, 20), (30, 180, 40))
        inspection = {
            "text": "Building Level 20/20\nMark of Honor 200/200",
            "image": image,
            "regions": [
                {"label": "20/20", "left": 10, "top": 10, "width": 20, "height": 20},
                {"label": "200/200", "left": 70, "top": 10, "width": 20, "height": 20},
            ],
        }
        # Match the OCR value labels while keeping separate positions for the two requirements.
        inspection["regions"][0]["label"] = "20/20"
        inspection["regions"][1]["label"] = "200/200"
        self.assertTrue(honor_level_requirements_met(inspection))
        self.assertFalse(honor_level_requirements_met({**inspection, "text": "Building Level 2/20\nMark of Honor 200/200"}))
        self.assertFalse(honor_level_requirements_met({**inspection, "text": "Building Level 20/20 (Not reached)\nMark of Honor 200/200"}))
        red_image = Image.new("RGB", (120, 100), (0, 0, 0))
        red_image.putpixel((20, 20), (200, 20, 20))
        red_image.putpixel((80, 20), (30, 180, 40))
        self.assertFalse(honor_level_requirements_met({**inspection, "image": red_image}))


class DirectRuntimeSafetyTests(unittest.TestCase):

    def test_queued_routine_claim_converts_real_sqlite_rows_before_dict_access(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            os.environ, {"MONKEY_BOT_DB": str(Path(folder) / "runtime.sqlite3")},
        ):
            initialize_database()
            now = datetime.now(timezone.utc).isoformat()
            with connect() as db:
                db.execute(
                    """INSERT INTO android_instances
                    (id,name,status,endpoint,created_at,updated_at,emulator_engine,adb_port,bot_enabled)
                    VALUES('slot-row','SQLite Row Slot','online','127.0.0.1:5555',?,?, 'monkeyemu',5555,1)""",
                    (now, now),
                )
                db.execute(
                    """INSERT INTO network_guard_states
                    (instance_id,connected,checked_at,updated_at)
                    VALUES('slot-row',1,?,?)""", (now, now),
                )
                db.execute(
                    """INSERT INTO nest_routine_profiles
                    (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at)
                    VALUES('nest-row','talents',1,'{}',0,?)""", (now,),
                )
                db.execute(
                    """INSERT INTO automation_tasks
                    (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,
                     created_at,updated_at,available_at)
                    VALUES('task-row','nest-row','talents','slot-row','queued','{}',0,3,?,?,?)""",
                    (now, now, now),
                )
            context = _claim_direct_task("task-row", "test-agent")
            self.assertIsInstance(context["task"], dict)
            self.assertIsInstance(context["instance"], dict)
            self.assertEqual(context["task"].get("id"), "task-row")
            self.assertEqual(context["instance"].get("id"), "slot-row")
            executor = DirectADBExecutor(harvester=object())
            with patch("app.runtime_worker._resolve_direct_adb_target", return_value=("adb", "127.0.0.1:5555")), \
                 patch.object(executor, "_brain_preflight"), \
                 patch.object(executor, "_routine_isolation_recover",
                              return_value={"recovered": True,
                                            "screen": "nest_hud",
                                            "code": "nest_hud_verified",
                                            "actions": [],
                                            "captures": 1}), \
                 patch.object(executor, "_prepare_task_talent_tree", return_value=[]), \
                 patch.object(executor, "_prepare_task_commander_gear", return_value=[]):
                result = executor.execute(
                    context["task"], context["instance"], context["options"],
                    threading.Event(), context.get("rules"),
                )
            # Zero talent taps = no proven change: neutral skip, never
            # verified on zero actions (no proof/streak credit).
            self.assertFalse(result["verified"])
            self.assertTrue(result["skipped"])
            self.assertTrue(result["verified_skip"])
            self.assertEqual(result["reason"],
                             "talent_preset_no_verified_change")
            self.assertEqual(result["taps"], [])
            self.assertEqual(result["executor"], "windows_adb_talent_preset")

    def test_three_consecutive_slot_errors_pause_bounded_with_auto_resume(self):
        # Queue-stall policy: three non-transient errors pause the slot
        # for a bounded period with auto-resume; the bot is never
        # permanently disabled and the worker is not stopped.
        manager = DirectRuntimeManager(executor=DirectADBExecutor(harvester=object()))
        event = threading.Event()
        with patch("app.runtime_worker.record_execution_log") as record:
            self.assertFalse(manager._record_slot_error(
                "slot-cb", RuntimeError("hard block one"), event))
            self.assertFalse(manager._record_slot_error(
                "slot-cb", RuntimeError("hard block two"), event))
            self.assertTrue(manager._record_slot_error(
                "slot-cb", RuntimeError("hard block three"), event))
            self.assertFalse(event.is_set())
            self.assertGreater(manager._slot_pause_remaining("slot-cb"), 0)
            self.assertTrue(any("SLOT PAUSED" in str(call.args[3])
                                and "slot_paused" in str(call.args[3])
                                for call in record.call_args_list))
            # Auto-resume once the bounded pause elapses.
            manager._slot_pause_until["slot-cb"] = 0.0
            self.assertEqual(manager._slot_pause_remaining("slot-cb"), 0.0)
            self.assertTrue(any("slot_resumed" in str(call.args[3])
                                for call in record.call_args_list))

    def test_windows_subprocess_helpers_return_create_no_window_flag(self):
        import subprocess
        import app.auto_harvester as auto_harvester
        import app.emulator_scanner as emulator_scanner
        from app.runtime_worker import DirectADBExecutor

        with patch.object(os, "name", "nt"), patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(auto_harvester.AutoHarvester._quiet_flags(), 0x08000000)
            self.assertEqual(emulator_scanner._quiet_flags(), 0x08000000)
            self.assertEqual(DirectADBExecutor._quiet_flags(), 0x08000000)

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

    def test_exact_nest_building_arena_and_daily_quest_labels_are_canonical(self):
        from app.auto_explorer import BUILDING_EXPLORATION_TARGETS, DAILY_QUEST_TASKS, ARENA_MODES

        for label in BUILDING_EXPLORATION_TARGETS:
            with self.subTest(building=label):
                self.assertEqual(canonical_button_label(label), label)
        for label in (*ARENA_MODES, "Exchange Shop", "Daily Quest"):
            with self.subTest(label=label):
                self.assertEqual(canonical_button_label(label), label)
        for task in DAILY_QUEST_TASKS:
            for alias in task["aliases"]:
                with self.subTest(task=alias):
                    expected = alias if alias == "Alliance Shop" else task["label"]
                    self.assertEqual(canonical_button_label(alias), expected)
        self.assertEqual(canonical_button_label("120 pts"), "Milestone 120")
        self.assertEqual(canonical_button_label("Buy box x1"), "Buy Box")

    def test_diamond_prompt_is_hard_blocked_and_empty_tile_proof_is_required(self):
        self.assertTrue(has_diamond_purchase_prompt("Confirm spend 500 Diamonds"))
        self.assertTrue(has_diamond_purchase_prompt("Buy pack with 💎"))
        self.assertFalse(has_diamond_purchase_prompt("Diamonds: 500"))
        self.assertFalse(has_diamond_purchase_prompt("Use • Diamond 9,999 • Events • Mail"))
        self.assertFalse(has_diamond_purchase_prompt("Buy box x1"))
        self.assertFalse(has_diamond_purchase_prompt("Buy box x1 • Diamonds: 500"))
        self.assertTrue(has_diamond_purchase_prompt("Top Up • Diamond Pack"))
        self.assertTrue(has_diamond_purchase_prompt("Purchase Confirmation • 500 Diamonds"))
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
        # Training is routed through the dedicated four-barracks OCR executor.
        self.assertIsNone(routine_action_plan("train_ants", {
            "melee_barracks_enabled": True,
            "melee_barracks_tier": "Highest Unlocked (Auto)",
        }))
        self.assertEqual(
            routine_action_plan("gather_resources", {"preferred_tile_level": 7, "collection_tile_guard": True}),
            [("Level 7",), ("Gather", "March")],
        )

    def test_talent_task_mapping_matches_economy_balance_and_combat_categories(self):
        self.assertEqual(routine_talent_tree("building_upgrading"), "Economy")
        self.assertEqual(routine_talent_tree("research"), "Economy")
        self.assertEqual(routine_talent_tree("gather_resources"), "Economy")
        self.assertEqual(routine_talent_tree("train_ants"), "Balance")
        self.assertEqual(routine_talent_tree("heal_wounded"), "Balance")
        for key in ("hunt_predator", "host_rally", "join_rally", "arena", "dark_cavern"):
            with self.subTest(routine=key):
                self.assertEqual(routine_talent_tree(key), "Combat")
        self.assertIsNone(routine_talent_tree("daily_login_rewards"))

    def test_commander_gear_set_mapping_matches_four_requested_activity_groups(self):
        self.assertEqual(routine_commander_gear_set("building_upgrading"), "Builder")
        self.assertEqual(routine_commander_gear_set("research"), "Researcher")
        self.assertEqual(routine_commander_gear_set("train_ants"), "Trainer")
        for key in ("hunt_predator", "host_rally", "join_rally", "arena", "dark_cavern"):
            self.assertEqual(routine_commander_gear_set(key), "Combat")
        self.assertIsNone(routine_commander_gear_set("daily_login_rewards"))

    def test_world_map_builtin_search_selects_target_level_and_green_search_before_fallback(self):
        from PIL import Image
        from app.runtime_worker import DirectADBExecutor

        image = Image.new("RGB", (100, 100), (20, 20, 20))

        class FakeSearchExecutor:
            _search_world_map_target = DirectADBExecutor._search_world_map_target

            def __init__(self):
                self.index = 0
                self.actions = []
                self.screens = [
                    {"text": "World Map", "regions": [{"label": "Magnifying Glass"}]},
                    {"text": "Search Resource Level 1", "regions": [{"label": "Food"}]},
                    {"text": "Food Level 1", "regions": [
                        {"label": "Food"}, {"label": "+"}, {"label": "Search"},
                    ]},
                    {"text": "Food Level 2", "regions": [
                        {"label": "Food"}, {"label": "+"}, {"label": "Search"},
                    ]},
                    {"text": "Empty Unoccupied Food Tile Level 2", "regions": [{"label": "Gather"}]},
                ]

            def _capture_inspection(self, *_args):
                screen = self.screens[self.index]
                return {**screen, "image": image, "fingerprint": str(self.index)}

            def _best_region(self, inspection, labels):
                for label in labels:
                    for region in inspection.get("regions", []):
                        if region.get("label") == label:
                            return region
                return None

            def _tap_verified_region(self, _instance, _routine, _adb, _serial, _inspection, region, taps, _stop):
                self.actions.append(region["label"])
                taps.append({"label": region["label"]})
                self.index += 1
                return self._capture_inspection()

            def _green_button_region(self, _inspection, _region):
                return True

        executor = FakeSearchExecutor()
        taps = []
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._search_world_map_target(
                "test", "gather_resources",
                {"resource_food_enabled": True, "preferred_tile_level": 2},
                "adb", "emulator-5554", taps,
            )
        self.assertIsNotNone(result)
        self.assertEqual(executor.actions, ["Magnifying Glass", "Food", "+", "Search"])
        self.assertEqual(result["text"], "Empty Unoccupied Food Tile Level 2")

    def test_compact_upgrade_amount_parser_handles_kmb_and_rejects_ambiguous_values(self):
        self.assertEqual(parse_compact_amount("1.2K"), 1200)
        self.assertEqual(parse_compact_amount("3.4M"), 3_400_000)
        self.assertEqual(parse_compact_amount("2B"), 2_000_000_000)
        self.assertEqual(parse_compact_amount("12,345"), 12345)
        self.assertIsNone(parse_compact_amount("1.2M gold"))
        self.assertIsNone(parse_compact_amount("—"))

    def test_building_upgrade_precheck_requires_all_base_resources_and_visible_special_materials(self):
        text = (
            "Food: 1.2M/1M Leaf: 600K/500K Water: 400K/300K Fungus: 12K/10K "
            "Queen Blueprint: 3/2 Battle Badge: 2/1 Mutant Spore: 5/3"
        )
        parsed = parse_upgrade_resource_requirements(text)
        self.assertTrue(parsed["complete"])
        self.assertEqual(parsed["requirements"]["Queen Blueprint"], {"have": 3, "need": 2})
        self.assertEqual(parsed["requirements"]["Battle Badge"], {"have": 2, "need": 1})
        self.assertEqual(parsed["requirements"]["Mutant Spore"], {"have": 5, "need": 3})
        self.assertEqual(
            parse_upgrade_resource_requirements(
                "Food: 500K/1M Leaf: 600K/500K Water: 400K/300K Fungus: 12K/10K"
            )["shortages"],
            ["Food"],
        )
        self.assertIn(
            "Queen Blueprint",
            parse_upgrade_resource_requirements(
                "Food: 1M/1M Leaf: 1M/1M Water: 1M/1M Fungus: 1M/1M Queen Blueprint"
            )["missing"],
        )

    def test_building_upgrade_precheck_fails_closed_when_color_is_red_or_unverified(self):
        from PIL import Image
        resources = ("Food", "Leaf", "Water", "Fungus", "Queen Blueprint")
        text = (
            "Food: 1.2M/1M Leaf: 600K/500K Water: 400K/300K Fungus: 12K/10K "
            "Queen Blueprint: 3/2"
        )
        regions = [
            {"label": label, "left": 0, "top": index * 32, "width": 60, "height": 16, "confidence": 99}
            for index, label in enumerate(resources)
        ]
        image = Image.new("RGB", (240, 180), "black")
        clean = building_upgrade_precheck(text, image, regions)
        self.assertTrue(clean["ok"], clean)
        for x in range(8, 32):
            for y in range(66, 70):
                image.putpixel((x, y), (255, 0, 0))
        red = building_upgrade_precheck(text, image, regions)
        self.assertFalse(red["ok"])
        self.assertIn("Water", red["red_shortages"])
        unverified = building_upgrade_precheck(text, image, regions[:-1])
        self.assertFalse(unverified["ok"])
        self.assertIn("Queen Blueprint", unverified["unverified_color"])

    def test_train_ants_auto_tier_selects_highest_visible_unlocked_tier(self):
        executor=DirectADBExecutor(harvester=object())
        inspection={"regions":[
            {"label":"T14","left":100,"top":100,"width":50,"height":30,"confidence":99},
            {"label":"T13","left":100,"top":160,"width":50,"height":30,"confidence":99},
            {"label":"T12","left":100,"top":220,"width":50,"height":30,"confidence":99},
        ]}
        tier,region=executor._training_tier_region(inspection,"Highest Unlocked (Auto)")
        self.assertEqual(tier,"T14")
        self.assertEqual(region["label"],"T14")

    def test_train_ants_auto_tier_skips_explicitly_locked_rows(self):
        executor=DirectADBExecutor(harvester=object())
        inspection={"regions":[
            {"label":"T14","left":100,"top":100,"width":50,"height":30,"confidence":99},
            {"label":"Locked","left":160,"top":108,"width":45,"height":20,"confidence":99},
            {"label":"T13","left":100,"top":160,"width":50,"height":30,"confidence":99},
        ]}
        tier,region=executor._training_tier_region(inspection,"Highest Unlocked (Auto)")
        self.assertEqual(tier,"T13")
        self.assertEqual(region["label"],"T13")
        self.assertIsNone(executor._training_tier_region(inspection,"T14"))

    def test_next_sleep_start_handles_after_midnight_windows(self):
        from datetime import datetime, timezone
        before_midnight=datetime(2026,12,11,23,58,tzinfo=timezone.utc)
        self.assertEqual(
            next_sleep_start(before_midnight,"00:02"),
            datetime(2026,12,12,0,2,tzinfo=timezone.utc),
        )
        just_after_midnight=datetime(2026,12,12,0,0,tzinfo=timezone.utc)
        self.assertEqual(
            next_sleep_start(just_after_midnight,"00:02"),
            datetime(2026,12,12,0,2,tzinfo=timezone.utc),
        )
        after_start=datetime(2026,12,12,0,5,tzinfo=timezone.utc)
        self.assertEqual(
            next_sleep_start(after_start,"00:02"),
            datetime(2026,12,13,0,2,tzinfo=timezone.utc),
        )

    def test_pre_sleep_shield_check_is_read_only_and_never_spends(self):
        from unittest.mock import patch
        executor=DirectADBExecutor(harvester=object())
        executor._capture_inspection=lambda *_args: {"text":"Peace Shield expires in 2h"}
        with patch("app.runtime_worker.record_execution_log") as log:
            result=executor._execute_pre_sleep_shield_check(
                {"routine_key":"shield"},{"id":"slot-1"},{},
                "adb.exe","127.0.0.1:5555",
            )
        self.assertTrue(result["verified"])
        self.assertEqual(result["tap_count"],0)
        self.assertEqual(result["shield_seconds_remaining"],7200)
        log.assert_called_once()
        self.assertIn("no control was tapped",log.call_args.args[-1].lower())

    def test_kill_event_shield_watch_only_taps_a_visible_free_bubble_and_verifies_timer(self):
        from unittest.mock import patch
        executor=DirectADBExecutor(harvester=object())
        region={"label":"Free","left":10,"top":10,"width":60,"height":20,"confidence":99}
        executor._capture_inspection=lambda *_args: {
            "text":"Peace Shield expires in 10m • Free Peace Shield",
            "regions":[region],
        }
        executor._best_region=lambda *_args: region
        def tap_free(_instance_id,_routine,_adb_path,_adb_serial,_inspection,_region,taps,_stop_event):
            taps.append({"label":"Free"})
            return {"text":"Peace Shield expires in 8h","regions":[]}
        executor._tap_verified_region=tap_free
        stop_event=threading.Event()
        rules={"under_attack_override":{
            "enabled":True,"auto_bubble":True,"pause_outbound_marches":True,
            "shield_threshold_minutes":15,
        }}
        with patch("app.runtime_worker._pause_outbound_for_emergency") as pause, \
             patch("app.runtime_worker.record_execution_log") as log:
            result=executor._execute_pre_sleep_shield_check(
                {"routine_key":"shield"},{"id":"slot-1"},{},
                "adb.exe","127.0.0.1:5555",routine_label="Shield Watch",
                rules=rules,stop_event=stop_event,
            )
        self.assertTrue(result["verified"])
        self.assertTrue(result["free_bubble_verified"])
        self.assertEqual(result["tap_count"],1)
        self.assertEqual(result["shield_seconds_remaining"],8*3600)
        pause.assert_called_once()
        log.assert_called_once()

    def test_kill_event_shield_watch_pauses_when_no_verified_free_bubble_exists(self):
        from unittest.mock import patch
        executor=DirectADBExecutor(harvester=object())
        executor._capture_inspection=lambda *_args: {
            "text":"Peace Shield expires in 10m",
            "regions":[],
        }
        rules={"under_attack_override":{
            "enabled":True,"auto_bubble":True,"pause_outbound_marches":True,
            "shield_threshold_minutes":15,
        }}
        with patch("app.runtime_worker._pause_outbound_for_emergency") as pause, \
             patch("app.runtime_worker.record_execution_log") as log:
            with self.assertRaisesRegex(RuntimeError,"No Diamonds were spent"):
                executor._execute_pre_sleep_shield_check(
                    {"routine_key":"shield"},{"id":"slot-1"},{},
                    "adb.exe","127.0.0.1:5555",routine_label="Shield Watch",
                    rules=rules,stop_event=threading.Event(),
                )
        pause.assert_called_once()

    def test_quiz_question_ocr_confidence_uses_configured_floor(self):
        question="Which ant produces water"
        regions=[
            {"label":"Which ant","confidence":91},
            {"label":"produces","confidence":84},
            {"label":"water","confidence":80},
        ]
        self.assertTrue(quiz_question_confidence_ok(regions,question,80))
        self.assertFalse(quiz_question_confidence_ok(regions,question,81))
        self.assertFalse(quiz_question_confidence_ok(regions[:2],question,80))

    def test_adb_tap_uses_the_selected_loopback_port_and_exact_coordinates(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        completed = CompletedProcess(
            ["adb.exe"], 0, stdout=b"", stderr=b""
        )
        # Input identity guard: tap only a resolved/registered instance,
        # through the central transport (canonical serial + reconnect).
        clear_registry()
        register_identity("C:/LDPlayer/adb.exe", "127.0.0.1:5555", index=0)
        try:
            with patch("app.adb_transport.run_adb_command",
                       return_value=completed) as run:
                executor._tap("C:/LDPlayer/adb.exe", 5555, 410, 286)
        finally:
            clear_registry()
        self.assertEqual(run.call_args.args[0], "C:/LDPlayer/adb.exe")
        self.assertEqual(run.call_args.args[1], "127.0.0.1:5555")
        self.assertEqual(
            run.call_args.args[2],
            ["shell", "input", "tap", "410", "286"],
        )

    def test_named_tap_targets_individual_settings_word_bounds(self):
        from PIL import Image
        executor = DirectADBExecutor(harvester=object())
        image = Image.new("RGB", (480, 720), "black")
        inspection = {
            "image": image,
            "regions": [{"label": "Guide | Rank | Settings", "left": 80, "top": 620,
                         "width": 230, "height": 24, "confidence": 98}],
            "raw_regions": [
                {"text": "Guide", "left": 80, "top": 620, "width": 50, "height": 24, "confidence": 98},
                {"text": "|", "left": 135, "top": 620, "width": 8, "height": 24, "confidence": 98},
                {"text": "Rank", "left": 150, "top": 620, "width": 45, "height": 24, "confidence": 98},
                {"text": "|", "left": 200, "top": 620, "width": 8, "height": 24, "confidence": 98},
                {"text": "Settings", "left": 215, "top": 620, "width": 75, "height": 24, "confidence": 98},
            ],
        }
        with patch.object(executor, "_tap_verified_region", return_value={"verified": True}) as tap:
            result = executor._tap_named(
                "slot", "Character Scan", "adb", "127.0.0.1:5555",
                inspection, ("Settings",), [], threading.Event(),
            )
        self.assertTrue(result["verified"])
        self.assertEqual(tap.call_args.args[5]["left"], 215)
        self.assertEqual(tap.call_args.args[5]["width"], 75)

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

    def test_extended_spend_guard_blocks_topup_pass_rebate_price_and_gem_spend(self):
        for screen in (
            "First Top-up", "Timed Top-Up", "1st Top-up Rebate",
            "Gene Weekly Pass $4.99", "Spend 100 Diamonds 💎",
        ):
            with self.subTest(screen=screen):
                self.assertTrue(has_diamond_purchase_prompt(screen))
        self.assertFalse(has_diamond_purchase_prompt("Alliance Coin 5,000"))
        self.assertFalse(has_diamond_purchase_prompt("Buy box x1"))

    def test_daily_login_requires_the_dedicated_gift_center_state_machine(self):
        self.assertIsNone(
            routine_action_plan("daily_login_rewards", {}, "Daily Sign-In"),
        )

    def test_arena_and_daily_quest_use_stateful_dedicated_executors(self):
        self.assertIsNone(routine_action_plan("arena", {}, "Arena"))
        self.assertIsNone(routine_action_plan("daily_quest", {}, "Daily Quest"))

    def test_rotation_rejects_non_positive_concurrency(self):
        scheduler = RotationScheduler(slot_runner=lambda *_args: {"state": "completed"})
        for invalid in (0, -1, True):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "positive whole number"):
                    scheduler.start(["slot"], invalid)

    def test_rotation_pool_never_exceeds_configured_concurrency(self):
        scheduler = RotationScheduler()
        ids = [f"slot-{index}" for index in range(6)]
        gate = threading.Event()
        entered = Queue()
        lock = threading.Lock()
        active = 0
        maximum_active = 0

        def run_slot(instance_id, _stop_event, _pause_event, _slot, _set_state):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
            entered.put(instance_id)
            gate.wait(3)
            with lock:
                active -= 1
            return {"state": "completed", "message": "test slot complete"}

        scheduler._slot_runner = run_slot
        scheduler._instance_ids = ids
        scheduler._max_slots = 3
        scheduler._slots = {
            instance_id: {"instance_id": instance_id, "state": "queued"}
            for instance_id in ids
        }
        scheduler._prioritized_order = lambda: list(ids)
        scheduler._seconds_until_next_due = lambda: 0
        scheduler._thread = threading.Thread(target=scheduler._run, daemon=True)
        capacity = {
            "requested_concurrency": 3,
            "effective_concurrency": 3,
            "logical_cpus": 16,
            "available_memory_mb": 32768,
            "reserved_memory_mb": 2048,
            "estimated_memory_per_slot_mb": 1536,
            "cpu_divisor": 2,
            "cpu_capacity": 8,
            "memory_capacity": 20,
            "limited_by": [],
            "admitted": True,
        }
        with patch("app.rotation_scheduler.plan_rotation_capacity", return_value=capacity), patch("app.rotation_scheduler.record_execution_log"):
            scheduler._thread.start()

            first_wave = [entered.get(timeout=2) for _ in range(3)]
            with lock:
                self.assertEqual(active, 3)
                self.assertLessEqual(maximum_active, 3)
            gate.set()
            second_wave = [entered.get(timeout=2) for _ in range(3)]
            self.assertEqual(set(first_wave + second_wave), set(ids))
            with lock:
                self.assertLessEqual(maximum_active, 3)
            scheduler._stop_event.set()
            scheduler._thread.join(timeout=3)
            self.assertFalse(scheduler._thread.is_alive())

    def test_rotation_status_defaults_to_idle_with_three_slots(self):
        status = RotationScheduler().status()
        self.assertFalse(status["active"])
        self.assertEqual(status["max_concurrent_slots"], 3)
        self.assertEqual(status["active_count"], 0)



class RoutineHudSafetyRegressionTests(unittest.TestCase):
    # Regression coverage for icon-only Daily Login navigation and reward popups.
    def test_hud_diamond_counter_does_not_block_unrelated_world_map_tap(self):
        from PIL import Image
        image = Image.new("RGB", (800, 600), "black")
        target = {"label": "Search", "left": 180, "top": 220, "width": 90, "height": 42}
        blocked = target_has_monetization_hazard(
            "world_map", "Diamonds 9,999 • Events • Search", image, [], target,
        )
        self.assertFalse(blocked)

    def test_reward_popup_title_does_not_block_free_gold_action_buttons(self):
        from PIL import Image
        image = Image.new("RGB", (800, 600), "black")
        regions = [
            {"label": "Notice on Streamlining Pack Purchase Process",
             "left": 210, "top": 130, "width": 380, "height": 42},
            {"label": "Diamond x50", "left": 260, "top": 210, "width": 100, "height": 24},
        ]
        for label in ("OK", "Claim", "Collect", "Confirm"):
            target = {"label": label, "left": 320, "top": 420, "width": 160, "height": 52}
            self.assertFalse(target_has_monetization_hazard(
                "modal_dialog", "Notice on Streamlining Pack Purchase Process • Diamond x50",
                image, regions, target,
            ), label)

    def test_paid_button_label_or_attached_price_tag_is_blocked(self):
        from PIL import Image
        image = Image.new("RGB", (800, 600), "black")
        for label in ("Buy", "Top-up", "Recharge", "$4.99", "€4.99", "₹99", "50", "Claim 50"):
            with self.subTest(label=label):
                target = {"label": label, "left": 300, "top": 400, "width": 140, "height": 48}
                self.assertTrue(target_has_monetization_hazard(
                    "modal_dialog", "Free rewards available", image, [], target,
                ))
        target = {"label": "OK", "left": 300, "top": 400, "width": 140, "height": 48}
        attached_price = {"label": "100 Diamonds", "left": 315, "top": 405, "width": 70, "height": 20}
        self.assertTrue(target_has_monetization_hazard(
            "modal_dialog", "", image, [attached_price], target,
        ))

    def test_modal_heading_alone_does_not_block_free_confirm_button(self):
        from PIL import Image
        image = Image.new("RGB", (800, 600), "black")
        self.assertFalse(target_has_monetization_hazard(
            "modal_dialog", "Confirm purchase with 100 diamonds",
            image, [], {"label": "Confirm", "left": 300, "top": 250, "width": 100, "height": 40},
        ))

    def test_popup_safety_ignores_permanent_hud_diamond_balance(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        inspection = {
            "text": "Queen • Diamonds 9,999 • Events • Mail • Quests",
            "regions": [{"label": "Diamond", "left": 760, "top": 8, "width": 32, "height": 20}],
            "vision_intelligence_v4": {"scene": "nest_overview"},
            "vision_intelligence": {"screen_state": "nest_hud", "overlay": {"blocked": False}},
        }
        with patch("app.runtime_worker.record_execution_log") as log:
            self.assertFalse(executor._dismiss_safety_popup("adb", "serial", "slot", inspection))
        log.assert_not_called()

    def test_routine_entry_uses_first_visible_safe_hud_alias(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        region = {"label": "Welfare", "left": 20, "top": 30, "width": 80, "height": 35}
        after = {"text": "Daily Sign-In"}
        executor._best_region = Mock(side_effect=[None, region])
        executor._tap_verified_region = Mock(return_value=after)
        result = executor._navigate_first_available(
            "slot", "Daily Login Rewards", "adb", "serial",
            {"text": "Events"}, ("Sign-In", "Welfare"), [], None,
        )
        self.assertEqual(result, after)
        executor._tap_verified_region.assert_called_once()



if __name__ == "__main__":
    unittest.main()


def test_daily_login_state_machine_delegates_to_dedicated_executor():
    from app.runtime_worker import DailyLoginStateMachine

    class Executor:
        def _execute_daily_login_rewards(self, *args):
            return {"verified": True, "state_flow": DailyLoginStateMachine.STATES}

    result = DailyLoginStateMachine(Executor()).run(
        {"id": "task"}, {"id": "instance"}, {}, None, "adb", "serial",
    )
    assert result["verified"] is True
    assert result["state_flow"] == (
        "nest_hud", "login_gift", "ant_growth_supply", "login_box", "complete",
    )
