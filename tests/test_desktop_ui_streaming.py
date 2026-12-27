import json
import unittest
from pathlib import Path


class DesktopStreamingUiTests(unittest.TestCase):
    def test_logs_are_appended_without_polling_inner_html_replacement(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        start = source.index("async function refreshLogs()")
        end = source.index("async function updateHarvesterStatus()", start)
        renderer = source[start:end]
        self.assertIn("appendLogEntry(panel,item)", renderer)
        self.assertNotIn("byId('logs').innerHTML", renderer)
        self.assertIn("renderedLogKeys.has(logEntryKey(item))", renderer)

    def test_matrix_order_controls_and_fast_vision_polling_are_present(self):
        source=(Path(__file__).resolve().parents[1]/"app"/"static"/"index.html").read_text(encoding="utf-8")
        self.assertIn("Sort Enabled to Top",source)
        self.assertIn("Save as Global Default",source)
        self.assertIn("data-order-top",source)
        self.assertIn("data-drag-handle",source)
        self.assertIn("/screen?mode=fast",source)
        self.assertIn("refreshScreen()},400)",source)
        self.assertIn("Save Rules as Global Defaults",source)
        for key in (
            "melee_barracks_enabled", "melee_barracks_tier",
            "ranged_barracks_enabled", "ranged_barracks_tier",
            "haste_barracks_enabled", "haste_barracks_tier",
            "mover_barracks_enabled", "mover_barracks_tier",
        ):
            self.assertIn(key,source)
        self.assertIn("Highest Unlocked (Auto)",source)
        self.assertIn("routine.routine_key==='in_game_quiz'?0.8:0.5",source)

    def test_farm_command_suite_controls_and_drawer_are_present(self):
        source=(Path(__file__).resolve().parents[1]/"app"/"static"/"index.html").read_text(encoding="utf-8")
        for value in (
            "Clone Settings to Selected Nests",
            "cloneSettingsToSelectedNests",
            "farmPresetSelect",
            "refreshFarmPresets",
            "applyFarmPreset",
            "saveCustomFarmPreset",
            "Farm Ledger & Shield Watch",
            "readingAge",
            "shieldRemaining",
            "shield-critical",
            "shield-warn",
            "Export CSV",
            "Sync to Swarm Hub",
            "/api/routines/clone",
            "/api/farm-ledger",
            "target_main_nest_coords",
        ):
            self.assertIn(value,source)

    def test_commander_gear_switch_checkbox_is_only_exposed_in_commander_info(self):
        source=(Path(__file__).resolve().parents[1]/"app"/"static"/"index.html").read_text(encoding="utf-8")
        self.assertIn("auto_switch_commander_gear", source)
        self.assertIn("Auto-Switch Commander Gear Set by Task", source)
        self.assertIn("routine.routine_key==='talents'&&key==='auto_switch_commander_gear')return ''", source)

    def test_locked_option_suffix_is_normalized_to_exactly_one_badge(self):
        source=(Path(__file__).resolve().parents[1]/"app"/"static"/"index.html").read_text(encoding="utf-8")
        self.assertIn("rawLabel.replace(/(?:\\s*•\\s*LOCKED)+\\s*$/i,'')+' • LOCKED'", source)
        self.assertIn("const locked=(lockedOptions.has(key)&&routine.routine_key!=='train_ants')", source)

    def test_whats_new_lists_all_seven_rotating_event_modules_from_release_feed(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        notes = json.loads((root / "data" / "release_notes.json").read_text(encoding="utf-8"))
        event_card = next(
            card for card in notes["cards"]
            if card["title"] == "Regular & Holiday Event Center Suite"
        )
        self.assertIn('id="whatsNewGrid"', source)
        self.assertIn("api('/api/release-notes'", source)
        self.assertIn("function renderWhatsNew(feed)", source)
        self.assertNotIn("ROTATING EVENT CENTER", source)
        for name in (
            "Bug Flipper", "Dream Manor", "Lucky Gold Egg", "Aggression",
            "Food Tussle", "Specialized Ant Operation", "Strike First",
        ):
            self.assertIn(name, event_card["description"])

    def test_matrix_event_center_checkbox_labels_are_all_visible_and_individually_configurable(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        notes = json.loads((root / "data" / "release_notes.json").read_text(encoding="utf-8"))
        for key, label in (
            ("specialized_ant_operation_enabled", "Specialized Ant Operation (Free 5/5 Boss + Personal)"),
            ("bug_flipper_enabled", "Bug Flipper (Stages 1–4 Auto-Solver)"),
            ("food_tussle_enabled", "Food Tussle (Cookie Steal 5x — MELEE Preset)"),
            ("strike_first_enabled", "Strike First (Alliance Pts Reward Phases 1–10)"),
            ("dream_manor_enabled", "Dream Manor (Free 5/5 Triple-Match Solver)"),
            ("lucky_gold_egg_pass_enabled", "Lucky Gold Egg + Pass (Free Hammers & Claims)"),
            ("aggression_enabled", "Aggression (Quest + Reward Claim All & Free Keys)"),
        ):
            self.assertIn(key, source)
            self.assertIn(label, source)
        catalog = (root / "app" / "automation.py").read_text(encoding="utf-8")
        self.assertIn('"Regular & Holiday Events"', catalog)
        self.assertIn('"Regular & Holiday Events (Event Center — 8 scan-only)"', catalog)
        event_card = next(card for card in notes["cards"] if card["title"] == "Regular & Holiday Event Center Suite")
        self.assertIn("individually selectable Matrix checkboxes", event_card["description"])
        beast_card = next(card for card in notes["cards"] if card["category"] == "BEAST DEN")
        self.assertIn("Matrix routine", beast_card["description"])

    def test_manual_scroll_pauses_auto_scroll_and_bottom_reenables_it(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("distance>32&&autoScrollEnabled", source)
        self.assertIn("distance<=32&&!autoScrollEnabled", source)
        self.assertIn("max-height:min(44vh,440px)", source)


if __name__ == "__main__":
    unittest.main()
