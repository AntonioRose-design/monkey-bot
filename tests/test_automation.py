import base64
import os
import tempfile
import unittest
import json
from datetime import datetime, timezone
from unittest.mock import patch
from pathlib import Path
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.main import app
from app.runtime_worker import enqueue_due_tasks, parse_reserve_readings
from app.database import connect
from app.automation import CATALOG, BUILDING_UPGRADE_TARGETS, safe_options, safe_execution_rules, _fast_screen_jpeg, train_ants_barracks
from io import BytesIO
from PIL import Image

class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old={k:os.environ.get(k) for k in ("MONKEY_BOT_DB","MONKEY_BOT_API_TOKEN","MONKEY_BOT_AUTOMATION_SCHEDULER","DISCORD_WEBHOOK_URL")}
        os.environ["MONKEY_BOT_DB"]=str(Path(self.tmp.name)/"automation.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"]="test-automation-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"]="0"
        os.environ["DISCORD_WEBHOOK_URL"]=""
        self.ctx=TestClient(app);self.client=self.ctx.__enter__()
        self.headers={"Authorization":"Bearer test-automation-token"}
        self.account=self.client.post("/api/accounts",headers=self.headers,json={"label":"Nest 1","account_reference":"nest-1"}).json()
    def tearDown(self):
        self.ctx.__exit__(None,None,None)
        for k,v in self.old.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v
        self.tmp.cleanup()
    def online(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"emu"}).json()
        self.client.patch("/api/instances/"+inst["id"]+"/status",headers=self.headers,json={"status":"online"})
        self.client.post("/api/assignments",headers=self.headers,json={"account_id":self.account["id"],"instance_id":inst["id"]})
        with connect() as db: db.execute("UPDATE android_instances SET bot_enabled=1,emulator_engine='LDPlayer' WHERE id=?",(inst["id"],))
        token=self.client.post("/api/instances/"+inst["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        report=self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+token},json={"connected":True})
        self.assertEqual(report.status_code,200)
        inst["heartbeat_token"]=token
        return inst
    def set_rule(self,key,opts=None,cooldown=12):
        return self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"routines":[{"routine_key":key,"enabled":True,"cooldown_hours":cooldown,"sub_options":opts or {}}]})
    def test_routine_order_persists_per_nest_and_uses_global_fallback(self):
        original=self.client.get("/api/routines/order-defaults",headers=self.headers)
        self.assertEqual(original.status_code,200)
        default_order=original.json()["routine_order"]
        custom_order=list(reversed(default_order))
        saved_global=self.client.put("/api/routines/order-defaults",headers=self.headers,json={"routine_order":custom_order})
        self.assertEqual(saved_global.status_code,200,saved_global.text)
        created=self.client.post("/api/accounts",headers=self.headers,json={"label":"Global Defaults","account_reference":"nest-global-default"}).json()
        inherited=self.client.get("/api/nests/nest-global-default/routines",headers=self.headers)
        self.assertEqual(inherited.status_code,200,inherited.text)
        self.assertEqual(inherited.json()["routine_order"],custom_order)
        local_order=custom_order[1:]+custom_order[:1]
        saved_local=self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"routines":[],"routine_order":local_order})
        self.assertEqual(saved_local.status_code,200,saved_local.text)
        loaded=self.client.get("/api/nests/nest-1/routines",headers=self.headers).json()
        self.assertEqual(loaded["routine_order"],local_order)
        with connect() as db:
            rows=db.execute("SELECT nest_id,routine_order_json FROM nest_routine_orders WHERE nest_id IN ('__global__','nest-1')").fetchall()
        self.assertEqual({row["nest_id"] for row in rows},{"__global__","nest-1"})

    def test_execution_rule_defaults_persist_globally_with_validated_limits(self):
        defaults=self.client.get("/api/rules/execution-defaults",headers=self.headers)
        self.assertEqual(defaults.status_code,200)
        rules=defaults.json()["execution_rules"]
        self.assertEqual(rules["under_attack_override"]["shield_threshold_minutes"],15)
        self.assertEqual(rules["stamina_ap_reserve"]["min_stamina"],30)
        self.assertEqual(rules["rotation_limits"]["max_minutes"],30)
        saved=self.client.put("/api/rules/execution-defaults",headers=self.headers,json={"execution_rules":{"rotation_limits":{"max_minutes":35}}})
        self.assertEqual(saved.status_code,200,saved.text)
        self.client.post("/api/accounts",headers=self.headers,json={"label":"Global Rule Defaults","account_reference":"nest-global-rules"})
        inherited_response=self.client.get("/api/nests/nest-global-rules/routines",headers=self.headers)
        self.assertEqual(inherited_response.status_code,200,inherited_response.text)
        inherited=inherited_response.json()
        self.assertEqual(inherited["execution_rules"]["rotation_limits"]["max_minutes"],35)
        with self.assertRaises(Exception) as caught:
            safe_execution_rules({"rotation_limits":{"max_minutes":46}})
        self.assertEqual(getattr(caught.exception,"status_code",None),422)
        with self.assertRaises(Exception):
            safe_execution_rules({"fatigue_micro_breaks":{"min_active_minutes":76}})

    def test_reserve_parser_requires_explicit_stamina_and_ap_ocr_values(self):
        self.assertEqual(
            parse_reserve_readings("Stamina: 34/100   AP: 21/50"),
            {"stamina": 34, "ap": 21},
        )
        self.assertEqual(
            parse_reserve_readings("Stamina 19"),
            {"stamina": 19, "ap": None},
        )
        self.assertEqual(
            parse_reserve_readings("No reserve values visible"),
            {"stamina": None, "ap": None},
        )

    def test_fast_screen_preview_resizes_to_640px_and_emits_jpeg(self):
        source=Image.new("RGB",(1280,720),(22,33,44))
        buffer=BytesIO();source.save(buffer,format="PNG")
        jpeg,width,height=_fast_screen_jpeg(buffer.getvalue())
        self.assertEqual((width,height),(640,360))
        self.assertTrue(jpeg.startswith(bytes((255,216))))
        with Image.open(BytesIO(jpeg)) as preview:
            self.assertEqual(preview.format,"JPEG")
            self.assertEqual(preview.size,(640,360))

    def test_catalog_contains_all_44_routine_defaults(self):
        result=self.client.get("/api/nests/nest-1/routines",headers=self.headers)
        self.assertEqual(result.status_code,200);self.assertEqual(result.json()["routine_count"],50)
        by_key={x["routine_key"]:x for x in result.json()["routines"]}
        self.assertTrue(by_key["gather_resources"]["sub_options"]["collection_tile_guard"])
        self.assertEqual(by_key["snail"]["group"],"Ants & Troops")
        self.assertEqual(by_key["peanut"]["group"],"Ants & Troops")
        self.assertEqual(by_key["pheromone"]["group"],"Ants & Troops")
        self.assertEqual(by_key["dark_cavern"]["group"],"World Map & Combat")
        self.assertTrue(by_key["in_game_quiz"]["sub_options"]["verified_answer_lookup_only"])
    def test_beast_den_is_the_44th_selectable_matrix_routine_with_locked_safety_options(self):
        response = self.client.get("/api/nests/nest-1/routines", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        profile = response.json()
        self.assertEqual(profile["routine_count"], 50)
        self.assertIn("beast_den", profile["routine_order"])
        self.assertEqual(profile["routine_order"].count("beast_den"), 1)
        beast = next(item for item in profile["routines"] if item["routine_key"] == "beast_den")
        self.assertEqual(beast["label"], "Beast Den")
        self.assertEqual(beast["group"], "Ants & Troops")
        self.assertFalse(beast["enabled"])
        options = safe_options("beast_den", {})
        self.assertTrue(options["pets_feed_hungry_pets"])
        self.assertTrue(options["beasts_execute_quest"])
        self.assertTrue(options["assist_exploration_record"])
        self.assertTrue(options["contain_free_daily"])
        self.assertFalse(options["society_simulation_enabled"])
        for key in (
            "pets_blue_badge_only", "pets_food_balance_required", "skip_locked_pet_slot",
            "contain_red_dot_only", "skip_executing_quests", "skip_insufficient_attempts",
            "never_cancel_quest", "block_diamond_spend", "never_tap_energy_plus",
        ):
            self.assertTrue(options[key], key)
            with self.subTest(guard=key), self.assertRaises(HTTPException):
                safe_options("beast_den", {key: False})
        for key, value in (
            ("max_pet_feeds_per_run", 0),
            ("max_beast_quests_per_run", 11),
            ("max_society_generator_spawns", 31),
            ("max_society_merges_per_run", 51),
        ):
            with self.subTest(limit=key), self.assertRaises(HTTPException):
                safe_options("beast_den", {key: value})

    def test_beast_den_matrix_card_has_controls_and_release_notes_are_catalogued(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        notes = json.loads((root / "data" / "release_notes.json").read_text(encoding="utf-8"))
        for text in (
            "pets_feed_hungry_pets", "beasts_execute_quest", "assist_exploration_record",
            "contain_free_daily", "society_simulation_enabled", "max_pet_feeds_per_run",
            "max_beast_quests_per_run", "max_society_generator_spawns", "max_society_merges_per_run",
            "pets_blue_badge_only", "skip_locked_pet_slot", "never_cancel_quest",
            "never_tap_energy_plus", "data-order-top", "data-drag-handle", "data-cooldown",
        ):
            self.assertIn(text, html)
        card = next(item for item in notes["cards"] if item["category"] == "BEAST DEN")
        self.assertIn("Society Simulation", card["description"])
        self.assertIn("off by default", card["description"])

    def test_commander_specialized_ant_gift_center_and_vip_profiles_keep_safety_locks(self):
        self.assertEqual(len(CATALOG), 50)
        talents = safe_options("talents", {})
        self.assertTrue(talents["auto_switch_commander_gear"])
        commander = safe_options("commander_info", {})
        self.assertTrue(commander["safe_red_dot_upgrades_only"])
        self.assertEqual(commander["upgrade_tabs"], ["Gear", "Gene", "Cell", "Totem", "Organ"])
        self.assertEqual(commander["max_red_dot_upgrades_per_run"], 1)
        with self.assertRaises(HTTPException):
            safe_options("commander_info", {"block_paid_equipment_actions": False})
        with self.assertRaises(HTTPException):
            safe_options("commander_info", {"upgrade_tabs": ["Gear", "Reset"]})
        specialized = safe_options("specialized_ant", {})
        self.assertTrue(specialized["bag_red_dot_only"])
        self.assertTrue(specialized["aid_red_dot_only"])
        self.assertTrue(specialized["owned_materials_only"])
        self.assertEqual(specialized["max_owned_upgrades_per_run"], 3)
        with self.assertRaises(HTTPException):
            safe_options("specialized_ant", {"block_diamond_spend": False})
        gift = safe_options("gift_center", {})
        self.assertTrue(gift["claim_login_box"])
        self.assertTrue(gift["claim_login_gift"])
        self.assertTrue(gift["block_paid_passes"])
        with self.assertRaises(HTTPException):
            safe_options("gift_center", {"block_paid_passes": False})
        vip = safe_options("vip_points", {})
        self.assertTrue(vip["claim_owned_vip_points"])
        self.assertTrue(vip["block_diamond_spend"])
        heal = safe_options("heal_wounded", {})
        self.assertTrue(heal["auto_use_bag_resource_boxes"])
        self.assertTrue(heal["queen_cavern_enabled"])
        with self.assertRaises(HTTPException):
            safe_options("heal_wounded", {"auto_use_bag_resource_boxes": False})

    def test_ant_legion_exact_building_catalog_and_zero_diamond_guards(self):
        self.assertEqual(len(BUILDING_UPGRADE_TARGETS), 36)
        self.assertEqual(len(set(BUILDING_UPGRADE_TARGETS)), 36)
        self.assertIn("Vault", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Bazaar", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Odyssey", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Insect Farm", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Mechanical Scorpion", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Beast Den", BUILDING_UPGRADE_TARGETS)
        building = safe_options("building_upgrading", {})
        self.assertEqual(building["building_priority"], list(BUILDING_UPGRADE_TARGETS))
        self.assertTrue(building["auto_follow_queen_prerequisites"])
        self.assertTrue(building["require_resource_precheck"])
        self.assertTrue(building["block_diamond_instant_upgrade"])
        self.assertFalse(building["upgrade_building_honor_level"])
        with self.assertRaises(HTTPException):
            safe_options("building_upgrading", {"building_priority": ["Queen", "Not a Nest Building"]})
        with self.assertRaises(HTTPException):
            safe_options("building_upgrading", {"building_priority": ["Queen", "Queen"]})
        with self.assertRaises(HTTPException):
            safe_options("building_upgrading", {"block_diamond_instant_upgrade": False})
        with self.assertRaises(HTTPException):
            safe_options("building_upgrading", {"auto_follow_queen_prerequisites": False})

    def test_optional_honor_level_toggle_is_available_but_disabled_by_default(self):
        building = safe_options("building_upgrading", {})
        self.assertFalse(building["upgrade_building_honor_level"])
        self.assertTrue(safe_options("building_upgrading", {"upgrade_building_honor_level": True})["upgrade_building_honor_level"])

    def test_building_priority_grid_covers_all_canonical_buildings_and_keeps_guardrails_locked(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function renderBuildingPrioritySelector", html)
        for category in (
            "Core & Tech", "Troop Habitats & Healing", "Hatchery & Companions",
            "Resource Depots & Farms", "Combat & Exploration",
        ):
            self.assertIn(category, html)
        for building in BUILDING_UPGRADE_TARGETS:
            self.assertIn("'" + building + "'", html)
        for action in ("all", "clear", "essentials", "toggle", "up", "down", "remove"):
            self.assertIn("data-building-action", html)
            self.assertIn("'" + action + "'", html)
        self.assertIn("Auto-Follow Queen Prerequisites • LOCKED", html)
        self.assertIn("Pre-Check RSS & Special Materials (Blueprint / Battle Badge / Mutant Spore) • LOCKED", html)
        self.assertIn("Never use Diamond instant-upgrade • LOCKED", html)
        self.assertIn("Upgrade Building Honor Level when both requirements are green", html)

    def test_talent_task_switching_is_opt_in_to_unlocked_preset_path_and_locked_no_spend(self):
        talents = safe_options("talents", {})
        self.assertTrue(talents["auto_switch_by_task"])
        self.assertFalse(talents["manual_override_enabled"])
        self.assertTrue(safe_options("talents", {"manual_override_enabled": True})["manual_override_enabled"])
        self.assertTrue(talents["use_free_actions_only"])
        self.assertTrue(talents["unlocked_preset_only"])
        self.assertEqual(talents["talent_path"], "Economy")
        self.assertEqual(safe_options("talents", {"talent_path": "Combat"})["talent_path"], "Combat")
        with self.assertRaises(HTTPException):
            safe_options("talents", {"talent_path": "Diamonds"})
        with self.assertRaises(HTTPException):
            safe_options("talents", {"unlocked_preset_only": False})

    def test_peanut_and_snail_defaults_expose_exact_free_daily_care_actions(self):
        peanut = safe_options("peanut", {})
        self.assertTrue(peanut["water_back_visitors_daily"])
        self.assertTrue(peanut["free_water_harvest_enabled"])
        snail = safe_options("snail", {})
        self.assertTrue(snail["feed_food"])
        self.assertTrue(snail["give_water"])
        self.assertTrue(snail["sun_bask"])
        self.assertTrue(snail["claim_available_only"])
        self.assertTrue(snail["avoid_premium_purchases"])

    def test_world_map_controls_validate_resource_selection_levels_and_march_limits(self):
        gather = safe_options("gather_resources", {})
        self.assertEqual(gather["preferred_tile_level"], 1)
        self.assertEqual(gather["max_marches"], 1)
        self.assertTrue(all(gather[key] for key in (
            "resource_food_enabled", "resource_leaf_enabled",
            "resource_water_enabled", "resource_fungus_enabled",
        )))
        self.assertEqual(safe_options("gather_resources", {"preferred_tile_level": 7, "max_marches": 5})["max_marches"], 5)
        with self.assertRaises(HTTPException):
            safe_options("gather_resources", {"max_marches": 6})
        with self.assertRaises(HTTPException):
            safe_options("gather_resources", {"resource_food_enabled": False, "resource_leaf_enabled": False,
                                             "resource_water_enabled": False, "resource_fungus_enabled": False})
        mantis = safe_options("mantis_gathering", {"min_mantis_level": 3, "max_mantis_level": 8, "max_marches": 4})
        self.assertEqual((mantis["min_mantis_level"], mantis["max_mantis_level"], mantis["max_marches"]), (3, 8, 4))
        with self.assertRaises(HTTPException):
            safe_options("mantis_gathering", {"min_mantis_level": 9, "max_mantis_level": 8})
        with self.assertRaises(HTTPException):
            safe_options("mantis_gathering", {"max_marches": 0})
        with self.assertRaises(HTTPException):
            safe_options("mantis_gathering", {"prefer_empty_tiles": False})
        hunt = safe_options("hunt_predator", {"predator_level": 50, "max_marches": 5, "stamina_reserve_floor": 100})
        self.assertEqual((hunt["predator_level"], hunt["max_marches"], hunt["stamina_reserve_floor"]), (50, 5, 100))
        with self.assertRaises(HTTPException):
            safe_options("hunt_predator", {"predator_level": 51})
        rally = safe_options("host_rally", {"predator_nest_level": 60, "rally_timer": "1 hr"})
        self.assertEqual((rally["predator_nest_level"], rally["rally_timer"]), (60, "1 hr"))
        with self.assertRaises(HTTPException):
            safe_options("host_rally", {"rally_timer": "2 hr"})

    def test_alliance_hub_event_sweep_and_shop_defaults_are_safe_and_optional(self):
        self.assertEqual(len(CATALOG), 50)
        self.assertEqual(list(CATALOG).index("mechanical_workshop") + 1, 34)
        self.assertEqual(list(CATALOG).index("insect_farm") + 1, 35)
        self.assertEqual(list(CATALOG).index("evolution_cave_legacy") + 1, 36)
        self.assertEqual(list(CATALOG).index("evolution_cave_odyssey") + 1, 37)
        self.assertEqual(list(CATALOG).index("honey_jar") + 1, 38)
        self.assertEqual(list(CATALOG).index("merchant") + 1, 39)
        self.assertEqual(list(CATALOG).index("resource_output_boost") + 1, 40)
        self.assertIn("alliance_hub", CATALOG)
        self.assertIn("alliance_shop", CATALOG)
        self.assertIn("event_center_sweep", CATALOG)
        shop = safe_options("alliance_shop", {})
        self.assertFalse(shop["coin_purchase_enabled"])
        self.assertEqual(shop["max_daily_coin_spend"], 0)
        self.assertTrue(shop["free_claims_enabled"])
        selected = safe_options("alliance_shop", {
            "coin_purchase_enabled": True,
            "coin_purchase_item": "T1 Gear Upgrade Material",
            "max_daily_coin_spend": 1000,
        })
        self.assertTrue(selected["coin_purchase_enabled"])
        self.assertEqual(selected["max_daily_coin_spend"], 1000)
        with self.assertRaises(HTTPException):
            safe_options("alliance_shop", {"coin_purchase_item": "Diamond Bundle"})
        with self.assertRaises(HTTPException):
            safe_options("alliance_shop", {"max_daily_coin_spend": -1})

    def test_event_center_exposes_seven_independent_matrix_toggles_and_keeps_beast_den(self):
        profile = self.client.get("/api/nests/nest-1/routines", headers=self.headers).json()
        event = next(item for item in profile["routines"] if item["routine_key"] == "event_center_sweep")
        self.assertEqual(event["label"], "Regular & Holiday Events (Event Center)")
        self.assertEqual(event["group"], "Regular & Holiday Events")
        defaults = safe_options("event_center_sweep", {})
        toggles = (
            "specialized_ant_operation_enabled", "bug_flipper_enabled",
            "food_tussle_enabled", "strike_first_enabled", "dream_manor_enabled",
            "lucky_gold_egg_pass_enabled", "aggression_enabled",
        )
        self.assertTrue(all(defaults[key] is True for key in toggles))
        for key in toggles:
            self.assertFalse(safe_options("event_center_sweep", {key: False})[key])
            with self.subTest(option=key):
                response = self.client.put("/api/nests/nest-1/routines", headers=self.headers, json={
                    "routines": [{"routine_key": "event_center_sweep", "enabled": True,
                                  "cooldown_hours": 24, "sub_options": {key: False}}],
                })
                self.assertEqual(response.status_code, 200, response.text)
                stored = next(item for item in response.json()["routines"]
                              if item["routine_key"] == "event_center_sweep")
                self.assertIs(stored["sub_options"][key], False)
        notes = json.loads((Path(__file__).resolve().parents[1] / "data" / "release_notes.json").read_text(encoding="utf-8"))
        beast = next(card for card in notes["cards"] if card["category"] == "BEAST DEN")
        self.assertIn("Matrix routine", beast["description"])
        self.assertIn("Beast Den", beast["title"])

    def test_evolution_cave_routines_have_locked_f2p_defaults_and_verified_limits(self):
        self.assertEqual(len(CATALOG), 50)
        legacy = safe_options("evolution_cave_legacy", {})
        self.assertTrue(legacy["claim_completed_legacy"])
        self.assertEqual(legacy["make_minimum_resin"], 100)
        self.assertTrue(legacy["resin_production_red_dot_only"])
        self.assertTrue(legacy["legacy_storage_red_dot_only"])
        self.assertTrue(legacy["block_diamond_spend"])
        with self.assertRaises(HTTPException):
            safe_options("evolution_cave_legacy", {"make_minimum_resin": 99})
        with self.assertRaises(HTTPException):
            safe_options("evolution_cave_legacy", {"block_diamond_spend": False})

        odyssey = safe_options("evolution_cave_odyssey", {})
        self.assertTrue(odyssey["auto_mode"])
        self.assertEqual(odyssey["odyssey_stamina_cap"], 26)
        self.assertTrue(odyssey["claim_odyssey_reward_chest"])
        self.assertTrue(odyssey["never_quick_complete"])
        self.assertTrue(odyssey["block_svip_card"])
        for unsafe in (
            {"auto_mode": False},
            {"claim_odyssey_reward_chest": False},
            {"never_quick_complete": False},
            {"block_svip_card": False},
            {"odyssey_stamina_cap": 25},
        ):
            with self.subTest(unsafe=unsafe), self.assertRaises(HTTPException):
                safe_options("evolution_cave_odyssey", unsafe)

    def test_honey_jar_merchant_and_resource_boost_defaults_are_safe(self):
        honey = safe_options("honey_jar", {})
        self.assertFalse(honey["deposit_enabled"])
        self.assertEqual(honey["deposit_term"], "1-day (7%)")
        self.assertEqual(honey["deposit_amount"], 1000)
        self.assertEqual(honey["min_diamond_safety_reserve"], 2000)
        self.assertTrue(honey["claim_matured_deposit"])
        self.assertTrue(honey["block_svip_card"])
        with self.assertRaises(HTTPException):
            safe_options("honey_jar", {"deposit_amount": 999})
        with self.assertRaises(HTTPException):
            safe_options("honey_jar", {"block_svip_card": False})

        merchant = safe_options("merchant", {})
        self.assertTrue(merchant["buy_all_resource_priced_speedups"])
        self.assertTrue(merchant["buy_resource_for_resource_trades"])
        self.assertEqual(merchant["min_resource_reserve_floor"], 100000)
        self.assertTrue(merchant["block_diamond_spend"])
        with self.assertRaises(HTTPException):
            safe_options("merchant", {"block_diamond_spend": False})

        boost = safe_options("resource_output_boost", {})
        self.assertTrue(boost["boost_item_only"])
        self.assertEqual(boost["min_owned_boost_items"], 1)
        self.assertTrue(boost["block_diamond_spend"])
        with self.assertRaises(HTTPException):
            safe_options("resource_output_boost", {"min_owned_boost_items": 0})
        with self.assertRaises(HTTPException):
            safe_options("resource_output_boost", {"block_diamond_spend": False})

    def test_arena_and_daily_quest_defaults_and_locked_spend_guards(self):
        self.assertEqual(len(CATALOG), 50)
        arena = safe_options("arena", {})
        self.assertTrue(arena["queen_legion_war_enabled"])
        self.assertTrue(arena["specialized_duel_enabled"])
        self.assertFalse(arena["queen_legion_combat_enabled"])
        self.assertTrue(arena["exchange_shop_free_token_only"])
        daily = safe_options("daily_quest", {})
        self.assertTrue(daily["claim_milestone_chests"])
        self.assertTrue(daily["block_diamond_spend"])
        self.assertTrue(daily["skip_buy_box"])
        with self.assertRaises(HTTPException):
            safe_options("arena", {"exchange_shop_free_token_only": False})
        with self.assertRaises(HTTPException):
            safe_options("daily_quest", {"block_diamond_spend": False})
        with self.assertRaises(HTTPException):
            safe_options("daily_quest", {"skip_buy_box": False})

    def test_four_barracks_options_and_quiz_ocr_confidence_are_validated(self):
        self.assertEqual(len(CATALOG), 50)
        train_defaults = safe_options("train_ants", {})
        self.assertEqual(
            train_ants_barracks(train_defaults),
            [
                ("Melee Barracks", "Melee Soldier Habitat", "Highest Unlocked (Auto)"),
                ("Ranged Barracks", "Ranged Soldier Habitat", "Highest Unlocked (Auto)"),
                ("Haste Barracks", "Haste Soldier Habitat", "Highest Unlocked (Auto)"),
                ("Mover Barracks", "Mover Habitat", "Highest Unlocked (Auto)"),
            ],
        )
        custom = safe_options("train_ants", {
            "melee_barracks_enabled": False,
            "ranged_barracks_enabled": True,
            "ranged_barracks_tier": "T14",
            "haste_barracks_enabled": True,
            "haste_barracks_tier": "T8",
            "mover_barracks_enabled": False,
        })
        self.assertEqual(
            train_ants_barracks(custom),
            [
                ("Ranged Barracks", "Ranged Soldier Habitat", "T14"),
                ("Haste Barracks", "Haste Soldier Habitat", "T8"),
            ],
        )

        # Existing saved profiles using troop_type/troop_tier retain their selection.
        legacy = safe_options("train_ants", {"troop_type": "Mover", "troop_tier": "T14"})
        self.assertEqual(
            train_ants_barracks(legacy),
            [("Mover Barracks", "Mover Habitat", "T14")],
        )

        hatch = safe_options("hatch_special_ants", {"hatch_tier": "Superior"})
        self.assertEqual(hatch["hatch_tier"], "Superior")
        daisy = safe_options("daisy", {"daisy_resource": "Fungi"})
        self.assertEqual(daisy["daisy_resource"], "Fungi")
        talents = safe_options("talents", {"talent_path": "Combat"})
        self.assertEqual(talents["talent_path"], "Combat")
        gather = safe_options("gather_resources", {"preferred_tile_level": 7})
        self.assertEqual(gather["preferred_tile_level"], 7)

        quiz_default = safe_options("in_game_quiz", {})
        self.assertEqual(quiz_default["minimum_ocr_confidence"], 0.80)
        quiz = safe_options("in_game_quiz", {"minimum_ocr_confidence": 0.9})
        self.assertEqual(quiz["minimum_ocr_confidence"], 0.9)

        invalid = [
            ("train_ants", {"melee_barracks_tier": "T15"}),
            ("train_ants", {"ranged_barracks_tier": "T0"}),
            ("train_ants", {"haste_barracks_enabled": "yes"}),
            ("train_ants", {"troop_type": "Magic"}),
            ("hatch_special_ants", {"hatch_tier": "Elite"}),
            ("daisy", {"daisy_resource": "Gold"}),
            ("talents", {"talent_path": "Premium"}),
            ("gather_resources", {"preferred_tile_level": 8}),
            ("in_game_quiz", {"minimum_ocr_confidence": 0.79}),
        ]
        for key, options in invalid:
            with self.subTest(key=key, options=options):
                with self.assertRaises(Exception) as caught:
                    safe_options(key, options)
                self.assertEqual(getattr(caught.exception, "status_code", None), 422)

    def test_unassigned_ldplayer_can_load_and_save_its_own_44_routine_profile(self):
        instance=self.client.post("/api/instances",headers=self.headers,json={"name":"[LD9] Ants052026"}).json()
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',
                emulator_index=9,emulator_state='stopped',console_path='C:/LDPlayer/ldconsole.exe'
                WHERE id=?""",(instance["id"],))
        url="/api/instances/"+instance["id"]+"/routines"
        initial=self.client.get(url,headers=self.headers)
        self.assertEqual(initial.status_code,200,initial.text)
        self.assertEqual(initial.json()["routine_count"],50)
        self.assertEqual(initial.json()["nest_id"],"instance:"+instance["id"])
        with connect() as db:
            persisted=db.execute("SELECT COUNT(*) AS total FROM nest_routine_profiles WHERE nest_id=?",
                                  ("instance:"+instance["id"],)).fetchone()["total"]
            rules=db.execute("SELECT COUNT(*) AS total FROM nest_execution_rules WHERE nest_id=?",
                             ("instance:"+instance["id"],)).fetchone()["total"]
        self.assertEqual(persisted,50)
        self.assertEqual(rules,1)
        saved=self.client.put(url,headers=self.headers,json={"routines":[{
            "routine_key":"daily_login_rewards","enabled":True,"cooldown_hours":6,"sub_options":{}
        }]})
        self.assertEqual(saved.status_code,200,saved.text)
        profile=self.client.get(url,headers=self.headers).json()
        routine=next(item for item in profile["routines"] if item["routine_key"]=="daily_login_rewards")
        self.assertTrue(routine["enabled"])
        self.assertEqual(routine["cooldown_hours"],6)

    def test_non_ldplayer_instance_can_load_and_save_its_own_44_routine_profile(self):
        instance = self.client.post(
            "/api/instances", headers=self.headers, json={"name": "SM-G973N"},
        ).json()
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET emulator_engine='Android Device',emulator_index=NULL WHERE id=?",
                (instance["id"],),
            )

        url = "/api/instances/" + instance["id"] + "/routines"
        initial = self.client.get(url, headers=self.headers)
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertEqual(initial.json()["routine_count"], 50)
        self.assertEqual(initial.json()["nest_id"], "instance:" + instance["id"])

        saved = self.client.put(url, headers=self.headers, json={"routines": [{
            "routine_key": "daily_login_rewards",
            "enabled": True,
            "cooldown_hours": 6,
            "sub_options": {},
        }]})
        self.assertEqual(saved.status_code, 200, saved.text)
        profile = self.client.get(url, headers=self.headers).json()
        routine = next(item for item in profile["routines"]
                       if item["routine_key"] == "daily_login_rewards")
        self.assertTrue(routine["enabled"])
        self.assertEqual(routine["cooldown_hours"], 6)

    def test_non_ldplayer_routine_profile_editing_does_not_enable_bot_execution(self):
        instance = self.client.post(
            "/api/instances", headers=self.headers, json={"name": "SM-G973N"},
        ).json()
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET emulator_engine='Android Device',status='online' WHERE id=?",
                (instance["id"],),
            )
        started = self.client.post(
            "/api/instances/" + instance["id"] + "/start-bot",
            headers=self.headers,
        )
        self.assertEqual(started.status_code, 409)
        self.assertIn("Direct routine automation", started.json()["detail"])

    def test_start_bot_works_without_nest_assignment_when_instance_profile_exists(self):
        instance=self.client.post("/api/instances",headers=self.headers,json={"name":"[LD9] Standalone"}).json()
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',
                emulator_index=9,emulator_state='running',console_path='C:/LDPlayer/ldconsole.exe',
                status='online',discovery_key='ldplayer-test-9' WHERE id=?""",(instance["id"],))
            db.execute("""INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
                VALUES(?,1,'test verified',?,?)""",(instance["id"],datetime.now(timezone.utc).isoformat(),datetime.now(timezone.utc).isoformat()))
        saved=self.client.put("/api/instances/"+instance["id"]+"/routines",headers=self.headers,json={"routines":[{
            "routine_key":"daily_login_rewards","enabled":True,"cooldown_hours":6,"sub_options":{}
        }]})
        self.assertEqual(saved.status_code,200,saved.text)
        started=self.client.post("/api/instances/"+instance["id"]+"/start-bot",headers=self.headers)
        self.assertEqual(started.status_code,200,started.text)
        self.assertEqual(started.json()["profile_scope"],"instance")
        self.assertEqual(started.json()["nest_id"],"instance:"+instance["id"])
        self.assertEqual(started.json()["queued_count"],1)
        task=self.client.get("/api/tasks?status=queued",headers=self.headers).json()[0]
        self.assertEqual(task["nest_id"],"instance:"+instance["id"])

    def test_due_task_scheduler_queues_standalone_ldplayer_profiles(self):
        instance=self.client.post("/api/instances",headers=self.headers,json={"name":"[LD9] Queue Profile"}).json()
        now=datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',emulator_index=9,
                status='online',emulator_state='running',bot_enabled=1,discovery_key='ldplayer-test-queue',
                console_path='C:/LDPlayer/ldconsole.exe' WHERE id=?""",(instance["id"],))
            db.execute("""INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
                VALUES(?,1,'test verified',?,?)""",(instance["id"],now,now))
        saved=self.client.put("/api/instances/"+instance["id"]+"/routines",headers=self.headers,json={"routines":[{
            "routine_key":"daily_login_rewards","enabled":True,"cooldown_hours":6,"sub_options":{}
        }]})
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(enqueue_due_tasks(),1)
        tasks=self.client.get("/api/tasks?status=queued",headers=self.headers).json()
        self.assertEqual(len(tasks),1)
        self.assertEqual(tasks[0]["instance_id"],instance["id"])
        self.assertEqual(tasks[0]["nest_id"],"instance:"+instance["id"])

    def test_execution_rules_are_returned_with_safe_defaults(self):
        result=self.client.get("/api/nests/nest-1/routines",headers=self.headers)
        self.assertEqual(result.status_code,200)
        rules=result.json()["execution_rules"]
        self.assertTrue(rules["always_wake_for_shield"])
        self.assertTrue(rules["block_all_diamond_confirmation_prompts"])
        self.assertTrue(rules["strict_occupied_tile_guard"])
        self.assertEqual(rules["action_pacing"],{"min_seconds":0.5,"max_seconds":1.5})

    def test_execution_rules_save_and_round_trip_through_routines_endpoint(self):
        rules={
            "daily_sleep_window":{"enabled":True,"start_time":"22:30","end_time":"07:15"},
            "periodic_rest_break":{"enabled":True,"rest_minutes":20,"every_hours":3},
            "always_wake_for_shield":True,
            "action_pacing":{"min_seconds":0.8,"max_seconds":2.4},
            "auto_dismiss_popups_and_reconnect":True,
            "block_all_diamond_confirmation_prompts":True,
            "strict_occupied_tile_guard":True
        }
        expected=safe_execution_rules(rules)
        saved=self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"execution_rules":rules})
        self.assertEqual(saved.status_code,200)
        self.assertEqual(saved.json()["execution_rules"],expected)
        fetched=self.client.get("/api/nests/nest-1/routines",headers=self.headers).json()
        self.assertEqual(fetched["execution_rules"],expected)

    def test_execution_rules_cannot_disable_hard_safety_locks(self):
        for key in ("block_all_diamond_confirmation_prompts","strict_occupied_tile_guard"):
            result=self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={
                "execution_rules":{key:False}
            })
            self.assertEqual(result.status_code,422,key)

    def test_execution_rules_reject_invalid_sleep_times_and_pacing(self):
        invalid=[
            {"daily_sleep_window":{"start_time":"25:90"}},
            {"action_pacing":{"min_seconds":3.0,"max_seconds":1.0}},
            {"periodic_rest_break":{"rest_minutes":2}},
            {"action_pacing":{"max_seconds":12.0}}
        ]
        for rules in invalid:
            result=self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"execution_rules":rules})
            self.assertEqual(result.status_code,422,rules)

    def test_new_routine_guardrails_cannot_be_disabled(self):
        for key,opts in (("snail",{"avoid_premium_purchases":False}),("peanut",{"block_paid_actions":False}),("pheromone",{"block_diamond_spend":False}),("dark_cavern",{"skip_checkbox_required":False}),("in_game_quiz",{"verified_answer_lookup_only":False})):
            result=self.set_rule(key,opts)
            self.assertEqual(result.status_code,422,key)
    def test_tile_guard_cannot_be_disabled(self):
        result=self.set_rule("gather_resources",{"collection_tile_guard":False})
        self.assertEqual(result.status_code,422)
    def test_enabled_routine_enqueues_for_assigned_online_instance(self):
        inst=self.online();self.set_rule("daily_login_rewards")
        self.assertEqual(enqueue_due_tasks(),1)
        tasks=self.client.get("/api/tasks",headers=self.headers).json()
        self.assertEqual(tasks[0]["instance_id"],inst["id"])
    def test_occupied_tile_is_persistently_blocked(self):
        inst=self.online();self.set_rule("gather_resources");enqueue_due_tasks()
        task=self.client.get("/api/tasks",headers=self.headers).json()[0]
        result=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={
            "agent_id":"agent-1","instance_id":inst["id"],"target_tile_id":"tile-1","target_tile_occupied":True})
        self.assertEqual(result.status_code,409)
        self.assertEqual(self.client.get("/api/tasks?status=blocked",headers=self.headers).json()[0]["status"],"blocked")
    def test_showdown_requires_ocr_preflight(self):
        inst=self.online();self.set_rule("showdown_sweep");enqueue_due_tasks()
        task=self.client.get("/api/tasks",headers=self.headers).json()[0]
        result=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={"agent_id":"agent-1","instance_id":inst["id"]})
        self.assertEqual(result.status_code,409)
    def test_completion_sets_last_run_and_cooldown(self):
        inst=self.online();self.set_rule("daily_login_rewards");enqueue_due_tasks()
        task=self.client.get("/api/tasks",headers=self.headers).json()[0]
        claim=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={"agent_id":"agent-1","instance_id":inst["id"]})
        self.assertEqual(claim.status_code,200)
        done=self.client.post("/api/tasks/"+task["id"]+"/complete",headers=self.headers,json={"agent_id":"agent-1","result":{"verified":True}})
        self.assertEqual(done.status_code,200)
        profile=self.client.get("/api/nests/nest-1/routines",headers=self.headers).json()
        item=next(x for x in profile["routines"] if x["routine_key"]=="daily_login_rewards")
        self.assertEqual(item["cooldown_state"],"Cooldown")
    def test_quiz_lookup_does_not_guess_when_question_is_not_in_verified_bank(self):
        result=self.client.post("/api/quiz/lookup",headers=self.headers,json={"question":"Which ant species is known for cutting leaves?"})
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json()["matched"])
        self.assertEqual(result.json()["status"],"no_match")
        self.assertIsNone(result.json()["answer"])
    def test_quiz_lookup_only_returns_exact_verified_entry(self):
        bank=Path(self.tmp.name)/"quiz_answers.json"
        bank.write_text(json.dumps({"bank_status":"verified","entries":[{"question":"Which ant is known for cutting leaves?","answer":"Leafcutter ant","verified":True,"source":"Ant META Knowledge Arena"}]}),encoding="utf-8")
        with patch("app.automation.QUIZ_ANSWER_BANK",bank):
            result=self.client.post("/api/quiz/lookup",headers=self.headers,json={"question":"WHICH ANT is known for cutting leaves??"})
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json()["matched"])
        self.assertEqual(result.json()["answer"],"Leafcutter ant")
        self.assertFalse(result.json()["require_human_confirmation"])
    def test_network_guard_pauses_slot_and_scheduler(self):
        inst=self.online();self.set_rule("daily_login_rewards")
        token=inst["heartbeat_token"]
        result=self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+token},json={"connected":False,"details":"test outage"})
        self.assertEqual(result.status_code,200);self.assertTrue(result.json()["task_execution_paused"])
        self.assertEqual(enqueue_due_tasks(),0)
        status=self.client.get("/api/network/status",headers=self.headers).json()
        self.assertEqual(status["summary"]["paused"],1)
        self.assertTrue(status["slots"][0]["task_execution_paused"])
    def test_network_drop_blocks_claimed_task_and_revokes_lease(self):
        inst=self.online();self.set_rule("daily_login_rewards");enqueue_due_tasks()
        task=self.client.get("/api/tasks",headers=self.headers).json()[0]
        claim=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={"agent_id":"agent-1","instance_id":inst["id"]})
        self.assertEqual(claim.status_code,200)
        down=self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+inst["heartbeat_token"]},json={"connected":False,"details":"link down"})
        self.assertEqual(down.status_code,200)
        blocked=self.client.get("/api/tasks?status=blocked",headers=self.headers).json()
        self.assertEqual(blocked[0]["id"],task["id"])
        heartbeat=self.client.post("/api/tasks/"+task["id"]+"/heartbeat",headers=self.headers,json={"agent_id":"agent-1"})
        self.assertEqual(heartbeat.status_code,409)
    def test_scheduler_skips_slots_without_network_verification(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"unverified"}).json()
        self.client.patch("/api/instances/"+inst["id"]+"/status",headers=self.headers,json={"status":"online"})
        self.client.post("/api/assignments",headers=self.headers,json={"account_id":self.account["id"],"instance_id":inst["id"]})
        self.set_rule("daily_login_rewards")
        self.assertEqual(enqueue_due_tasks(),0)
    def test_stale_network_report_is_shown_as_unverified_and_not_scheduled(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"stale"}).json()
        self.client.patch("/api/instances/"+inst["id"]+"/status",headers=self.headers,json={"status":"online"})
        self.client.post("/api/assignments",headers=self.headers,json={"account_id":self.account["id"],"instance_id":inst["id"]})
        token=self.client.post("/api/instances/"+inst["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+token},json={"connected":True})
        with connect() as db:
            db.execute("UPDATE network_guard_states SET checked_at=? WHERE instance_id=?",("2000-01-01T00:00:00+00:00",inst["id"]))
        self.set_rule("daily_login_rewards")
        self.assertEqual(enqueue_due_tasks(),0)
        status=self.client.get("/api/network/status",headers=self.headers).json()
        self.assertEqual(status["slots"][0]["guard_status"],"unknown")
        self.assertTrue(status["slots"][0]["task_execution_paused"])
    def test_discord_test_endpoint_is_nonfatal_when_not_configured(self):
        result=self.client.post("/api/alerts/test",headers=self.headers)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["delivery"]["reason"],"not_configured")
    def test_metrics_use_host_specific_token(self):
        host=self.client.post("/api/hosts",headers=self.headers,json={"name":"host-1"}).json()
        token=self.client.post("/api/hosts/"+host["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        report=self.client.post("/api/hosts/"+host["id"]+"/metrics",headers={"Authorization":"Bearer "+token},
            json={"cpu_percent":35.0,"ram_total_mb":8000,"ram_used_mb":4000,"active_ldplayer_slots":1,"max_ldplayer_slots":2})
        self.assertEqual(report.status_code,200)
        capacity=self.client.get("/api/host/capacity",headers=self.headers).json()
        self.assertEqual(capacity["summary"]["cpu_percent_avg"],35.0)
    def test_screen_frame_requires_instance_token_and_round_trips(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"screen"}).json()
        token=self.client.post("/api/instances/"+inst["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        frame=base64.b64encode(b"\xff\xd8\xff\x00\xff\xd9").decode()
        result=self.client.post("/api/instances/"+inst["id"]+"/screen",headers={"Authorization":"Bearer "+token},
            json={"frame_base64":frame,"mime_type":"image/jpeg","screen_state":"world_map"})
        self.assertEqual(result.status_code,200)
        fetched=self.client.get("/api/instances/"+inst["id"]+"/screen",headers=self.headers)
        self.assertEqual(fetched.json()["frame_base64"],frame)
    def test_routine_routes_require_admin_token(self):
        self.assertEqual(self.client.get("/api/nests/nest-1/routines").status_code,401)
    def test_start_claim_and_complete_routine_are_logged(self):
        inst=self.online()
        self.set_rule("daily_login_rewards")
        started=self.client.post("/api/instances/"+inst["id"]+"/start-bot",headers=self.headers)
        self.assertEqual(started.status_code,200,started.text)
        task=self.client.get("/api/tasks?status=queued",headers=self.headers).json()[0]
        claimed=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={
            "agent_id":"test-agent","instance_id":inst["id"]
        })
        self.assertEqual(claimed.status_code,200,claimed.text)
        completed=self.client.post("/api/tasks/"+task["id"]+"/complete",headers=self.headers,json={
            "agent_id":"test-agent","result":{"steps":["rewards checked"]}
        })
        self.assertEqual(completed.status_code,200,completed.text)
        logs_response=self.client.get("/api/logs?instance_id="+inst["id"],headers=self.headers)
        self.assertEqual(logs_response.status_code,200,logs_response.text)
        logs=logs_response.json()
        self.assertIsInstance(logs,list,logs)
        self.assertTrue(any(row["routine"]=="Bot Control" and row["level"]=="SUCCESS" for row in logs))
        self.assertTrue(any(row["routine"]=="Daily Login Rewards" and row["level"]=="INFO" for row in logs))
        self.assertTrue(any(row["routine"]=="Daily Login Rewards" and row["level"]=="SUCCESS" for row in logs))

    def test_start_bot_queues_enabled_routines_and_stop_cancels_them(self):
        inst=self.online()
        self.set_rule("daily_login_rewards")
        started=self.client.post("/api/instances/"+inst["id"]+"/start-bot",headers=self.headers)
        self.assertEqual(started.status_code,200,started.text)
        self.assertEqual(started.json()["queued_count"],1)
        self.assertFalse(started.json()["execution_started"])
        slot=self.client.get("/api/instances",headers=self.headers).json()[0]
        self.assertTrue(slot["bot_enabled"])
        task=self.client.get("/api/tasks",headers=self.headers).json()[0]
        self.assertEqual(task["status"],"queued")
        stopped=self.client.post("/api/instances/"+inst["id"]+"/stop-bot",headers=self.headers)
        self.assertEqual(stopped.status_code,200,stopped.text)
        self.assertEqual(stopped.json()["cancelled_queued"],1)
        slot=self.client.get("/api/instances",headers=self.headers).json()[0]
        self.assertFalse(slot["bot_enabled"])
        task=self.client.get("/api/tasks?status=cancelled",headers=self.headers).json()[0]
        self.assertEqual(task["status"],"cancelled")
        self.assertEqual(enqueue_due_tasks(),0)
        self.assertEqual(self.client.get("/api/tasks?status=queued",headers=self.headers).json(),[])

    def test_new_emulator_bot_defaults_to_stopped(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"Fresh slot"}).json()
        listed=self.client.get("/api/instances",headers=self.headers).json()
        slot=next(row for row in listed if row["id"]==inst["id"])
        self.assertFalse(slot["bot_enabled"])


    def test_daily_login_routine_is_developer_verified(self):
        self.assertTrue(CATALOG["daily_login_rewards"][3])


if __name__=="__main__":unittest.main()
