"""Routine profile, queue, capacity, and screen telemetry routes."""
from __future__ import annotations
import base64
import binascii
import hashlib
import hmac
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from datetime import datetime,timedelta,timezone
from typing import Any,Literal
from uuid import uuid4
from fastapi import APIRouter,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import BaseModel,Field
from .database import connect
from .dev_verified import DECLARED_DEV_VERIFIED, compute_badge, safe_sync_badges
from .alerts_webhook import send_discord_alert
from .network_guard import refresh_direct_pc_states
from .execution_logs import record_execution_log, get_execution_logs, clear_execution_logs
from .emulator_scanner import (
    _adb_port_from_serial, find_adb_for_console,
    resolve_ldplayer_adb_serial, capture_ldplayer_screen,
)

router=APIRouter(tags=["automation"])
NETWORK_REPORT_MAX_AGE_SECONDS=90
def now_dt(): return datetime.now(timezone.utc)
def stamp(): return now_dt().isoformat()
def parse_time(value):
    if not value: return None
    try:
        d=datetime.fromisoformat(value.replace("Z","+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo and d.utcoffset() is not None else None
    except (TypeError,ValueError): return None

PEACE_SHIELD_DURATIONS = (
    "8-Hour Charged Peace Shield",
    "2-Hour Peace Shield",
    "8-Hour Peace Shield",
    "10-Hour Peace Shield",
    "24-Hour Peace Shield",
    "3-Day Peace Shield",
)
INSECT_QUALITIES = ("All", "Common", "Rare", "Epic", "Mythic")
INSECT_UNITS = ("All", "Civil", "Melee", "Ranged", "Haste")
INSECT_EGG_DURATIONS = ("2h", "4h", "8h")

TRAIN_ANT_AUTO_TIER = "Highest Unlocked (Auto)"
TRAIN_ANT_BARRACKS = (
    ("Melee Barracks", "Melee Soldier Habitat", "melee_barracks_enabled", "melee_barracks_tier"),
    ("Ranged Barracks", "Ranged Soldier Habitat", "ranged_barracks_enabled", "ranged_barracks_tier"),
    ("Haste Barracks", "Haste Soldier Habitat", "haste_barracks_enabled", "haste_barracks_tier"),
    ("Mover Barracks", "Mover Habitat", "mover_barracks_enabled", "mover_barracks_tier"),
)


BUILDING_UPGRADE_TARGETS = (
    "Queen", "Research Lab", "Evolution Cave", "Odyssey", "Fortification", "Scout Post",
    "Entrance", "Vault", "Melee Soldier Habitat", "Haste Soldier Habitat", "Mover Habitat",
    "Ranged Soldier Habitat", "Soldier Habitat", "Healing Pool", "Nursery",
    "Rally Ground", "Alliance Hall", "Hatchery", "Daisy", "Snail", "Peanut",
    "Katydid", "Mechanical Scorpion", "Beast Den", "Food Depot", "Leaf Pile",
    "Juicy Root", "Fungus Farm", "Honey Jar", "Stash", "Merchant", "Bazaar",
    "Insect Farm", "Dark Cavern", "Adventure", "Arena",
)

def train_ants_barracks(options: dict) -> list[tuple[str, str, str]]:
    """Return enabled barracks in stable order with their independent tier choices."""
    return [
        (label, building, str(options.get(tier_key, TRAIN_ANT_AUTO_TIER)))
        for label, building, enabled_key, tier_key in TRAIN_ANT_BARRACKS
        if options.get(enabled_key, True) is True
    ]


CATALOG={
"mail":("Mail","Daily & Base",{"claim_system_mail":True,"claim_alliance_mail":True,"claim_battle_reports":True,"return_to_nest":True}),
"alliance_support":("Alliance Help & Tech","Alliance",{"help_all":True}),
"auto_shield_defense":("Auto Shield & Defense","Daily & Base",{"auto_shield":False,"below_minutes":30,"inventory_shields_only":True}),
"scan_characters":("Scan Characters","Account & Fleet",{}),
"switch_characters":("Switch Characters","Account & Fleet",{"target_game_state":"","target_character_name":"","require_identity_proof":True,"scroll_misclick_guard":True,"never_close_or_relaunch_emulator":True}),
"daily_login_rewards":("Daily Login Rewards","Daily & Base",{"claim_available_only":True,"claim_login_gift":True,"claim_growth_free_rewards":True,"claim_login_box":True}),
"base_rewards":("Base Rewards","Daily & Base",{"claim_available_only":True,"claim_system_mail":True,"claim_alliance_mail":True,"claim_battle_reports":False,"claim_gold_only":True,"return_to_nest":True}),
"quest_rewards":("Quest Rewards","Daily & Base",{"claim_available_only":True}),
"alliance_tasks":("Alliance Tasks","Daily & Base",{"respect_daily_cap":True,"max_donations":20}),
"building_upgrading":("Building Upgrading","Daily & Base",{"building_priority":list(BUILDING_UPGRADE_TARGETS),"auto_follow_queen_prerequisites":True,"require_resource_precheck":True,"block_diamond_instant_upgrade":True,"upgrade_building_honor_level":False}),
"research":("Research","Daily & Base",{"avoid_premium_speedups":True,"max_research_queues":1}),
"talents":("Talents","Daily & Base",{"use_free_actions_only":True,"talent_path":"Economy","auto_switch_by_task":True,"auto_switch_commander_gear":True,"manual_override_enabled":False,"unlocked_preset_only":True}),
"shield":("Shield","Daily & Base",{
    "auto_shield":False,"auto_shield_below_minutes":30,
    "shield_priority":list(PEACE_SHIELD_DURATIONS),
    "inventory_shields_only":True,"skip_if_outbound_combat_or_scout":True,
}),
"hatch_special_ants":("Hatch Special Ants","Ants & Troops",{
    "free_hatchery_only":True,"block_diamond_spend":True,
    "skip_animation":True,"basic_free_hatches":5,"regal_free_hatches":1,
    "superior_free_hatches":1,"hatch_owned_eggs":False,
}),
"train_ants":("Train Ants","Ants & Troops",{"avoid_premium_speedups":True,"melee_barracks_enabled":True,"melee_barracks_tier":"Highest Unlocked (Auto)","ranged_barracks_enabled":True,"ranged_barracks_tier":"Highest Unlocked (Auto)","haste_barracks_enabled":True,"haste_barracks_tier":"Highest Unlocked (Auto)","mover_barracks_enabled":True,"mover_barracks_tier":"Highest Unlocked (Auto)","auto_use_bag_resource_boxes":True}),
"heal_wounded":("Heal Wounded","Ants & Troops",{"healing_pool_only":True,"block_diamond_spend":True,"help_alliance_after_heal":True,"auto_use_bag_resource_boxes":True,"queen_cavern_enabled":True}),
"daisy":("Daisy","Ants & Troops",{"claim_free_rewards_only":True,"daisy_resource":"Food"}),
"snail":("Snail","Ants & Troops",{
    "claim_available_only":True,"avoid_premium_purchases":True,
    "feed_food":True,"give_water":True,"sun_bask":True,
    "use_foster_organ":True,"use_foster_fruit":False,"claim_foster_milestones":True,
}),
"peanut":("Peanut","Ants & Troops",{"claim_free_rewards_only":True,"block_paid_actions":True,"water_back_visitors_daily":True,"free_water_harvest_enabled":True}),
"pheromone":("Pheromone","Ants & Troops",{
    "sweep_purple_blue_event_pins":True,
    "complete_combat_tent_flag_encounters":True,
    "respect_stamina_reserve_floor":True,
    "block_diamond_spend":True,
}),
"gather_resources":("Gather Resources","World Map & Combat",{"collection_tile_guard":True,"skip_occupied_tiles":True,"preferred_tile_level":1,"resource_food_enabled":True,"resource_leaf_enabled":True,"resource_water_enabled":True,"resource_fungus_enabled":True,"max_marches":1}),
"collect_resources":("Collect Resources","World Map & Combat",{"claim_available_only":True}),
"mantis_gathering":("Mantis Gathering","World Map & Combat",{"max_marches":1,"mantis_cave_floor":1}),
"hunt_predator":("Hunt Predator","World Map & Combat",{"respect_stamina_budget":True,"predator_level":1,"max_marches":1,"stamina_reserve_floor":30}),
"host_rally":("Host Rally","World Map & Combat",{"respect_stamina_budget":True,"predator_nest_level":1,"rally_timer":"5 min","max_marches":1}),
"join_rally":("Join Rally","World Map & Combat",{"respect_stamina_budget":True,"max_marches":1}),
"adventure":("Adventure","World Map & Combat",{
    "claim_daily_reward_chest":True,"claim_exchange_free_speedup":True,
    "buy_regal_egg_with_wheat":False,"buy_superior_egg_with_wheat":False,
    "challenge_highest_unlocked_stage":True,"avoid_diamond_spend":True,
}),
"arena":("Arena","World Map & Combat",{"queen_legion_war_enabled":True,"specialized_duel_enabled":True,"queen_legion_combat_enabled":False,"exchange_shop_enabled":True,"exchange_shop_free_token_only":True}),
"rank_rewards":("Rank Rewards","World Map & Combat",{"claim_available_only":True}),
"showdown_sweep":("Showdown Sweep","World Map & Combat",{"ocr_quest_preflight":True,"minimum_ocr_confidence":0.85}),
"dark_cavern":("Dark Cavern","World Map & Combat",{
    "avoid_premium_purchases":True,
    "skip_checkbox_required":True,"npc_army_only":True,
    "clear_completed_trials":True,"repeat_victory_floors":True,
    "max_floors_per_trial":25,
}),
"in_game_quiz":("In-Game Quiz","Ants & Troops",{"verified_answer_lookup_only":True,"minimum_ocr_confidence":0.80}),
"daily_quest":("Daily Quest","Daily & Base",{"claim_gold_only":True,"worship_personal_cp_rank":True,"boost_resource_output":True,"get_supplies":True,"odyssey":True,"challenge_dark_cavern":True,"challenge_adventure":True,"answer_quiz":True,"harvest_peanut":True,"donate_alliance_tech":True,"help_ally":True,"upgrade_gear_gene_cell":True,"mantis_shop_free_token_items":True,"alliance_shop_free_token_items":True,"dark_cavern_shop_free_token_items":True,"claim_milestone_chests":True,"block_diamond_spend":True,"skip_buy_box":True}),
"mechanical_workshop":("Mechanical Workshop","Ants & Troops",{
    "claim_test_facility_idle_rewards":True,
    "use_free_test_facility_speedups":False,
    "claim_permanent_privilege_card_reward":False,
    "execute_ready_my_quests":True,
    "allow_super_execute":False,
    "free_refresh_only":True,
    "assist_ally_quests":True,
    "max_ally_assists":5,
    "loot_unoccupied_nodes":True,
    "max_loot_level":4,
    "treasure_excavation":True,
    "skip_treasure_animation":True,
    "require_loot_requirements":True,
    "require_all_seven_map_shards":True,
    "block_diamond_spend":True,
}),
"insect_farm":("Insect Farm","Ants & Troops",{
    "collect_all_finished_eggs":True,
    "claim_permanent_hatch_card_reward":False,
    "hatch_eggs":True,
    "insect_quality":"All",
    "insect_unit":"All",
    "preferred_egg_duration":"2h",
    "visit_helps":True,
    "max_visit_helps":50,
    "skip_animation":True,
    "block_diamond_spend":True,
}),
"evolution_cave_legacy":("Evolution Cave — Legacy","Ants & Troops",{
    "claim_completed_legacy":True,
    "make_minimum_resin":100,
    "resin_production_red_dot_only":True,
    "legacy_storage_red_dot_only":True,
    "block_diamond_spend":True,
}),
"evolution_cave_odyssey":("Odyssey","Ants & Troops",{
    "auto_mode":True,
    "claim_odyssey_reward_chest":True,
    "never_quick_complete":True,
    "block_svip_card":True,
}),
"honey_jar":("Honey Jar","Daily & Base",{
    "deposit_enabled":False,
    "deposit_term":"1-day (7%)",
    "deposit_amount":1000,
    "min_diamond_safety_reserve":2000,
    "claim_matured_deposit":True,
    "block_svip_card":True,
}),
"merchant":("Merchant","Daily & Base",{
    "buy_all_resource_priced_speedups":True,
    "buy_resource_for_resource_trades":True,
    "min_resource_reserve_floor":100000,
    "max_exchanges_per_run":20,
    "block_diamond_spend":True,
}),
"resource_output_boost":("Resource Output Boost","Daily & Base",{
    "food_depot_enabled":True,
    "leaf_pile_enabled":True,
    "juicy_root_enabled":True,
    "fungus_farm_enabled":True,
    "boost_item_only":True,
    "min_owned_boost_items":1,
    "block_diamond_spend":True,
}),
"commander_info":("Commander Info — Safe Red-Dot Upgrades","Ants & Troops",{
    "safe_red_dot_upgrades_only":True,
    "upgrade_tabs":["Gear","Gene","Cell","Totem","Organ"],
    "max_red_dot_upgrades_per_run":1,
    "auto_switch_commander_gear":True,
    "block_paid_equipment_actions":True,
}),
"specialized_ant":("Specialized Ant","Ants & Troops",{
    "bag_red_dot_only":True,
    "aid_red_dot_only":True,
    "owned_materials_only":True,
    "max_owned_upgrades_per_run":3,
    "block_diamond_spend":True,
}),
"gift_center":("Gift Center — Login Box","Daily & Base",{
    "claim_login_box":True,
    "claim_login_gift":True,
    "block_paid_passes":True,
}),
"vip_points":("VIP Points — Owned Items Only","Daily & Base",{
    "claim_owned_vip_points":True,
    "block_diamond_spend":True,
}),
"alliance_hub":("Alliance Hub","World Map & Combat",{"help_all_allies":True,"claim_gift_level_red_dot_only":True}),
"alliance_shop":("Alliance Shop","World Map & Combat",{"free_claims_enabled":True,"coin_purchase_enabled":False,"coin_purchase_item":"T1 Gear Upgrade Material","max_daily_coin_spend":0}),
"event_center_sweep":("Regular & Holiday Events (Event Center — 8 scan-only)","Regular & Holiday Events",{
    "regular_events_enabled":True,
    "holiday_events_enabled":True,
    "specialized_ant_operation_enabled":True,
    "bug_flipper_enabled":True,
    "food_tussle_enabled":True,
    "strike_first_enabled":True,
    "dream_manor_enabled":True,
    "lucky_gold_egg_pass_enabled":True,
    "aggression_enabled":True,
    "alliance_flag_capture_enabled":True,
    "personal_activity_enabled":True,
    "improve_specialized_ant_enabled":True,
    "ant_quiz_enabled":True,
    "rare_hatchery_enabled":True,
    "collect_free_checkins_only":True,
    "block_diamond_spend":True,
}),
"supply_caravan":("Bazaar — Resource Transport Caravan (set Main Nest first)","World Map & Combat",{
    "target_main_nest_name":"",
    "target_main_nest_coords":"",
    "keep_food":100000,
    "keep_leaf":100000,
    "keep_water":100000,
    "keep_fungus":100000,
    "auto_read_bazaar_transport_terms":True,
    "require_idle_march_queue":True,
    "strict_zero_diamond_spend":True,
}),
"beast_den":("Beast Den","Ants & Troops",{
    "pets_feed_hungry_pets":True,
    "beasts_execute_quest":True,
    "assist_exploration_record":True,
    "contain_free_daily":True,
    "society_simulation_enabled":False,
    "pets_blue_badge_only":True,
    "pets_food_balance_required":True,
    "skip_locked_pet_slot":True,
    "contain_red_dot_only":True,
    "skip_executing_quests":True,
    "skip_insufficient_attempts":True,
    "never_cancel_quest":True,
    "block_diamond_spend":True,
    "never_tap_energy_plus":True,
    "max_pet_feeds_per_run":8,
    "max_beast_quests_per_run":5,
    "max_society_generator_spawns":10,
    "max_society_merges_per_run":12,
}),

}

# Every catalog entry carries an explicit developer-verification flag.
# Scan Characters and the operator-live-verified Daily Login flow are verified.
for _routine_key, _routine_entry in tuple(CATALOG.items()):
    if len(_routine_entry) == 3:
        CATALOG[_routine_key] = (
            *_routine_entry,
            _routine_key in DECLARED_DEV_VERIFIED,
        )

# Consolidated 2026-12-25 (Beard): there is ONE Daily Quest routine.  The
# former gold-claim-only "daily_quests" card is gone; its gold Claim
# buttons and the 30/60/90/120/150 pt milestone chests are claimed by
# "daily_quest" alongside the Go tasks.  Stored selections, queued tasks
# and old clients that still name the retired key resolve to the single
# routine instead of breaking (database migration folds stored rows).
ROUTINE_ALIASES = {"daily_quests": "daily_quest"}


def canonical_routine_key(key):
    key = str(key or "")
    return ROUTINE_ALIASES.get(key, key)


# Single source of truth for every routine count the app shows.
# Matrix profiles are exactly the CATALOG cards; Deep Tally is the one
# on-demand routine outside the Matrix. 49 + 1 = 50 runnable. UI/API/
# licensing counts derive from these, never from a second hardcoded
# number that can drift (the 50 Matrix / 51 runnable bug).
ON_DEMAND_ROUTINES = {"deep_tally_scan": ("Deep Tally Scan", {"deep_tally_scan": True})}
MATRIX_PROFILE_COUNT = len(CATALOG)
RUNNABLE_ROUTINE_COUNT = MATRIX_PROFILE_COUNT + len(ON_DEMAND_ROUTINES)


def routine_count_summary() -> dict:
    return {
        "matrix_profile_count": MATRIX_PROFILE_COUNT,
        "on_demand_routine_count": len(ON_DEMAND_ROUTINES),
        "runnable_routine_count": RUNNABLE_ROUTINE_COUNT,
    }


DEFAULT_EXECUTION_RULES={
    "daily_sleep_window":{"enabled":False,"start_time":"23:00","end_time":"07:00"},
    "periodic_rest_break":{"enabled":False,"rest_minutes":15,"every_hours":4},
    "always_wake_for_shield":True,
    "action_pacing":{"min_seconds":0.5,"max_seconds":1.5},
    "auto_dismiss_popups_and_reconnect":True,
    "block_all_diamond_confirmation_prompts":True,
    "strict_occupied_tile_guard":True,
    "under_attack_override":{"enabled":True,"shield_threshold_minutes":15,"auto_bubble":False,"pause_outbound_marches":True},
    "stamina_ap_reserve":{"enabled":True,"min_stamina":30,"min_ap":20},
    "resource_guardian":{
        "enabled":True,"block_diamonds":True,"require_cost_estimates":True,
        "allow_free_speedups":True,"allow_item_speedups":True,"allow_item_healing":True,
        "allow_resource_boxes":True,"max_resource_boxes_per_run":3,
        "max_stamina_per_run":40,"max_ap_per_run":20,
        "routine_allowances":{
            "gather_resources":{"stamina":40,"ap":0},
            "hunt_predator":{"stamina":30,"ap":0},
            "host_rally":{"stamina":20,"ap":0},
            "join_rally":{"stamina":20,"ap":0},
            "dark_cavern":{"stamina":0,"ap":20},
            "pheromone":{"stamina":20,"ap":0},
        },
        "min_food":0,"min_leaf":0,"min_water":0,"min_fungus":0,
    },
    "fatigue_micro_breaks":{"enabled":True,"min_active_minutes":45,"max_active_minutes":75,"min_rest_minutes":3,"max_rest_minutes":8},
    "rotation_limits":{"max_minutes":30,"smart_fast_rotate":True},
    "pre_sleep_sweep":{"enabled":True,"lead_minutes":5},
    "sync_colony_action_phase":False,
    # Per-routine deadline ceilings in seconds, e.g.
    # {"arena": 1800, "default": 600}.  Empty = built-in category
    # defaults (app/routine_deadlines.py).
    "routine_deadlines":{},
}

def safe_execution_rules(supplied):
    if not isinstance(supplied,dict):
        raise HTTPException(422,"execution_rules must be an object")
    unknown=set(supplied)-set(DEFAULT_EXECUTION_RULES)
    if unknown:
        raise HTTPException(422,"Unsupported execution rule(s): "+", ".join(sorted(unknown)))
    merged={key:(dict(value) if isinstance(value,dict) else value) for key,value in DEFAULT_EXECUTION_RULES.items()}
    merged["resource_guardian"]["routine_allowances"]={
        key:dict(value) for key,value in DEFAULT_EXECUTION_RULES["resource_guardian"]["routine_allowances"].items()
    }
    for key,value in supplied.items():
        default=DEFAULT_EXECUTION_RULES[key]
        if isinstance(default,dict):
            if not isinstance(value,dict):
                raise HTTPException(422,key+" must be an object")
            extra=set(value)-set(default) if key!="routine_deadlines" else set()
            if extra:
                raise HTTPException(422,"Unsupported "+key+" option(s): "+", ".join(sorted(extra)))
            if key=="resource_guardian" and "routine_allowances" in value:
                supplied_allowances=value["routine_allowances"]
                if not isinstance(supplied_allowances,dict):
                    raise HTTPException(422,"resource_guardian.routine_allowances must be an object")
                merged[key].update({name:setting for name,setting in value.items() if name!="routine_allowances"})
                for routine,settings in supplied_allowances.items():
                    if routine not in merged[key]["routine_allowances"] or not isinstance(settings,dict):
                        raise HTTPException(422,"Unsupported resource_guardian routine allowance: "+str(routine))
                    extra_allowance_keys=set(settings)-{"stamina","ap"}
                    if extra_allowance_keys:
                        raise HTTPException(422,"Unsupported resource_guardian allowance field(s): "+", ".join(sorted(extra_allowance_keys)))
                    merged[key]["routine_allowances"][routine].update(settings)
            else:
                merged[key].update(value)
        else:
            merged[key]=value
    sleep=merged["daily_sleep_window"]
    if not isinstance(sleep["enabled"],bool):
        raise HTTPException(422,"daily_sleep_window.enabled must be boolean")
    for field in ("start_time","end_time"):
        value=sleep[field]
        if not isinstance(value,str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",value):
            raise HTTPException(422,"daily_sleep_window."+field+" must use HH:MM")
    rest=merged["periodic_rest_break"]
    if not isinstance(rest["enabled"],bool):
        raise HTTPException(422,"periodic_rest_break.enabled must be boolean")
    for field,low,high in (("rest_minutes",5,60),("every_hours",1,12)):
        value=rest[field]
        if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
            raise HTTPException(422,"periodic_rest_break."+field+" is outside its supported range")
    if not isinstance(merged["always_wake_for_shield"],bool):
        raise HTTPException(422,"always_wake_for_shield must be boolean")
    pacing=merged["action_pacing"]
    low,high=pacing["min_seconds"],pacing["max_seconds"]
    for field,value in (("min_seconds",low),("max_seconds",high)):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not 0.1<=float(value)<=10:
            raise HTTPException(422,"action_pacing."+field+" must be between 0.1 and 10 seconds")
        pacing[field]=float(value)
    if pacing["min_seconds"]>pacing["max_seconds"]:
        raise HTTPException(422,"action_pacing.min_seconds cannot exceed max_seconds")
    for key in ("auto_dismiss_popups_and_reconnect","block_all_diamond_confirmation_prompts","strict_occupied_tile_guard","sync_colony_action_phase"):
        if not isinstance(merged[key],bool):
            raise HTTPException(422,key+" must be boolean")
    if merged["block_all_diamond_confirmation_prompts"] is not True:
        raise HTTPException(422,"Diamond confirmation prompts must remain blocked.")
    if merged["strict_occupied_tile_guard"] is not True:
        raise HTTPException(422,"Strict occupied-tile guard must remain enabled.")
    attack=merged["under_attack_override"]
    for field in ("enabled","auto_bubble","pause_outbound_marches"):
        if not isinstance(attack[field],bool): raise HTTPException(422,"under_attack_override."+field+" must be boolean")
    if attack["pause_outbound_marches"] is not True: raise HTTPException(422,"Under-attack override must keep outbound marches paused.")
    if isinstance(attack["shield_threshold_minutes"],bool) or not isinstance(attack["shield_threshold_minutes"],int) or not 1<=attack["shield_threshold_minutes"]<=60:
        raise HTTPException(422,"under_attack_override.shield_threshold_minutes must be between 1 and 60")
    reserve=merged["stamina_ap_reserve"]
    if not isinstance(reserve["enabled"],bool): raise HTTPException(422,"stamina_ap_reserve.enabled must be boolean")
    for field in ("min_stamina","min_ap"):
        value=reserve[field]
        if isinstance(value,bool) or not isinstance(value,int) or not 0<=value<=200: raise HTTPException(422,"stamina_ap_reserve."+field+" must be between 0 and 200")
    fatigue=merged["fatigue_micro_breaks"]
    if not isinstance(fatigue["enabled"],bool): raise HTTPException(422,"fatigue_micro_breaks.enabled must be boolean")
    for field,low,high in (("min_active_minutes",45,75),("max_active_minutes",45,75),("min_rest_minutes",3,8),("max_rest_minutes",3,8)):
        value=fatigue[field]
        if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high: raise HTTPException(422,"fatigue_micro_breaks."+field+" is outside its supported range")
    if fatigue["min_active_minutes"]>fatigue["max_active_minutes"] or fatigue["min_rest_minutes"]>fatigue["max_rest_minutes"]: raise HTTPException(422,"Fatigue break minimums cannot exceed maximums")
    rotation=merged["rotation_limits"]
    if isinstance(rotation["max_minutes"],bool) or not isinstance(rotation["max_minutes"],int) or not 15<=rotation["max_minutes"]<=45: raise HTTPException(422,"rotation_limits.max_minutes must be between 15 and 45")
    if not isinstance(rotation["smart_fast_rotate"],bool): raise HTTPException(422,"rotation_limits.smart_fast_rotate must be boolean")
    bedtime=merged["pre_sleep_sweep"]
    if not isinstance(bedtime["enabled"],bool): raise HTTPException(422,"pre_sleep_sweep.enabled must be boolean")
    if isinstance(bedtime["lead_minutes"],bool) or not isinstance(bedtime["lead_minutes"],int) or not 1<=bedtime["lead_minutes"]<=30: raise HTTPException(422,"pre_sleep_sweep.lead_minutes must be between 1 and 30")
    guardian=merged["resource_guardian"]
    for field in ("enabled","block_diamonds","require_cost_estimates"):
        if guardian[field] is not True: raise HTTPException(422,"resource_guardian."+field+" must remain enabled.")
    for field in ("allow_free_speedups","allow_item_speedups","allow_item_healing","allow_resource_boxes"):
        if not isinstance(guardian[field],bool): raise HTTPException(422,"resource_guardian."+field+" must be boolean")
    for field,low,high in (
        ("max_resource_boxes_per_run",0,20),("max_stamina_per_run",0,500),("max_ap_per_run",0,500),
        ("min_food",0,1_000_000_000_000),("min_leaf",0,1_000_000_000_000),
        ("min_water",0,1_000_000_000_000),("min_fungus",0,1_000_000_000_000),
    ):
        value=guardian[field]
        if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
            raise HTTPException(422,"resource_guardian."+field+" is outside its supported range")
    deadlines=merged["routine_deadlines"]
    if not isinstance(deadlines,dict):
        raise HTTPException(422,"routine_deadlines must be an object")
    for routine,seconds in list(deadlines.items()):
        if routine in ROUTINE_ALIASES:
            deadlines.pop(routine)
            routine = ROUTINE_ALIASES[routine]
            deadlines.setdefault(routine, seconds)
            seconds = deadlines[routine]
        if routine!="default" and routine not in CATALOG and routine!="deep_tally_scan":
            raise HTTPException(422,"routine_deadlines contains an unsupported routine: "+str(routine))
        if isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or not 10<=float(seconds)<=7200:
            raise HTTPException(422,"routine_deadlines."+str(routine)+" must be between 10 and 7200 seconds")
        deadlines[routine]=float(seconds)
    allowed_routines={"gather_resources","hunt_predator","host_rally","join_rally","dark_cavern","pheromone"}
    allowances=guardian["routine_allowances"]
    if not isinstance(allowances,dict) or set(allowances)-allowed_routines:
        raise HTTPException(422,"resource_guardian.routine_allowances contains an unsupported routine")
    for routine,settings in allowances.items():
        if not isinstance(settings,dict) or set(settings)-{"stamina","ap"}:
            raise HTTPException(422,"resource_guardian.routine_allowances."+routine+" is invalid")
        for field,value in settings.items():
            if isinstance(value,bool) or not isinstance(value,int) or not 0<=value<=500:
                raise HTTPException(422,"resource_guardian.routine_allowances."+routine+"."+field+" must be between 0 and 500")
    return merged

class RoutineRule(BaseModel):
    routine_key:str=Field(min_length=1,max_length=60)
    enabled:bool=False
    cooldown_hours:int=Field(default=24,ge=0,le=720)
    sub_options:dict[str,Any]=Field(default_factory=dict)
class RunNowInput(BaseModel):
    instance_id:str=Field(min_length=1,max_length=120)
class RoutineUpdate(BaseModel):
    routines:list[RoutineRule]=Field(default_factory=list,max_length=60)
    execution_rules:dict[str,Any]|None=None
    routine_order:list[str]|None=Field(default=None,max_length=60)
class RoutineOrderUpdate(BaseModel):
    routine_order:list[str]=Field(min_length=1,max_length=60)
class ExecutionRulesUpdate(BaseModel):
    execution_rules:dict[str,Any]
class RoutineCloneInput(BaseModel):
    source_instance_id:str=Field(min_length=1,max_length=120)
    target_instance_ids:list[str]=Field(default_factory=list,max_length=1000)
    source_nest_id:str|None=Field(default=None,max_length=160)
    target_nest_ids:list[str]=Field(default_factory=list,max_length=1000)
    confirmed:bool=False
class PresetApplyInput(BaseModel):
    instance_id:str=Field(min_length=1,max_length=120)
    preset_id:str=Field(min_length=1,max_length=80)
class CustomPresetInput(BaseModel):
    label:str=Field(min_length=2,max_length=60)
    routines:list[RoutineRule]=Field(min_length=1,max_length=60)
    routine_order:list[str]=Field(min_length=1,max_length=60)
    execution_rules:dict[str,Any]
class ClaimInput(BaseModel):
    agent_id:str=Field(min_length=1,max_length=120)
    instance_id:str=Field(min_length=1,max_length=120)
    target_tile_id:str|None=Field(default=None,max_length=120)
    target_tile_occupied:bool|None=None
    preflight:dict[str,Any]=Field(default_factory=dict)
class AgentInput(BaseModel):
    agent_id:str=Field(min_length=1,max_length=120)
class FailInput(AgentInput):
    error:str=Field(min_length=1,max_length=1000)
class CompleteInput(AgentInput):
    result:dict[str,Any]=Field(default_factory=dict)
class HostMetrics(BaseModel):
    cpu_percent:float|None=Field(default=None,ge=0,le=100)
    ram_total_mb:int|None=Field(default=None,ge=0)
    ram_used_mb:int|None=Field(default=None,ge=0)
    active_ldplayer_slots:int=Field(default=0,ge=0,le=100000)
    max_ldplayer_slots:int=Field(default=0,ge=0,le=100000)
    active_avd_slots:int=Field(default=0,ge=0,le=100000)
    max_avd_slots:int=Field(default=0,ge=0,le=100000)
class ScreenFrame(BaseModel):
    frame_base64:str=Field(min_length=8,max_length=700000)
    mime_type:str
    screen_state:str=Field(min_length=1,max_length=80)
    width:int|None=Field(default=None,ge=1,le=4096)
    height:int|None=Field(default=None,ge=1,le=4096)
    captured_at:str|None=Field(default=None,max_length=40)
    recognized_at:str|None=Field(default=None,max_length=40)
class NetworkHealth(BaseModel):
    connected:bool
    details:str|None=Field(default=None,max_length=300)
    checked_at:str|None=Field(default=None,max_length=40)
class HostAlert(BaseModel):
    event_type:Literal['shield_auto_bubble_failed','emulator_slot_crash']
    instance_id:str|None=Field(default=None,max_length=120)
    details:str|None=Field(default=None,max_length=300)
class ExecutionLogInput(BaseModel):
    instance_id:str=Field(min_length=1,max_length=120)
    routine:str=Field(min_length=1,max_length=80)
    level:Literal['INFO','SUCCESS','WARN','ERROR']
    message:str=Field(min_length=1,max_length=1000)
class QuizLookupInput(BaseModel):
    question:str=Field(min_length=3,max_length=500)

QUIZ_ANSWER_BANK=Path(__file__).with_name('quiz_answers.json')

def find_nest(db,nest_id):
    row=db.execute("SELECT id,label,account_reference FROM accounts WHERE account_reference=? OR id=? LIMIT 1",(nest_id,nest_id)).fetchone()
    if row:
        return row
    if str(nest_id).startswith("character:"):
        character_id=str(nest_id).split(":",1)[1]
        character=db.execute("""SELECT id,game_state,character_name FROM instance_characters
            WHERE id=? LIMIT 1""",(character_id,)).fetchone()
        if character:
            return {
                "id": "character:"+character["id"],
                "label": f'{character["character_name"]} • {character["game_state"]}',
                "account_reference": "character:"+character["id"],
            }
    raise HTTPException(404,"Nest profile was not found. Refresh the character roster or mirror the AccountMaster nest first.")

RETIRED_OPTIONS = {
    "alliance_support": ("recommended_free_donations_only", "block_diamond_donations"),
    "auto_shield_defense": ("block_diamond_purchases",),
    "scan_characters": ("scan_all_characters",),
    "switch_characters": ("switch_to_next_character",),
    "hatch_special_ants": ("hatch_tier",),
    "gather_resources": ("march_formation_preset",),
    "mantis_gathering": ("prefer_empty_tiles", "min_mantis_level",
                         "max_mantis_level", "block_occupied_limbs"),
    "hunt_predator": ("march_formation_preset",),
    "host_rally": ("require_confirmation", "march_formation_preset"),
    "join_rally": ("require_confirmation", "march_formation_preset"),
    "dark_cavern": ("require_confirmation",),
    "in_game_quiz": ("require_human_confirmation",),
    "evolution_cave_odyssey": ("odyssey_stamina_cap",),
    "event_center_sweep": ("upcoming_events_enabled",),
}

def safe_options(key,supplied):
    key=canonical_routine_key(key)
    supplied=dict(supplied or {})
    # Retired dead options (2026-12-27 inventory sweep): stored profiles
    # carrying them load cleanly instead of 422ing; the toggles never
    # reached an executor, so dropping them changes no behavior.
    for _retired in RETIRED_OPTIONS.get(key, ()):
        supplied.pop(_retired, None)
    if key == "mail":
        _tabs = supplied.pop("tabs", None)
        supplied.pop("claim_gold_only", None)  # executor is gold-only by design
        if isinstance(_tabs, list):
            supplied.setdefault("claim_system_mail", "System" in _tabs)
            supplied.setdefault("claim_alliance_mail", "Alliance" in _tabs)
            supplied.setdefault("claim_battle_reports", "Reports" in _tabs)
    if key=="pheromone":
        # Drop the two retired generic Matrix placeholders. Their safety
        # behavior is now represented by explicit encounter and paid-action controls.
        supplied.pop("claim_free_rewards_only",None)
        supplied.pop("respect_daily_cap",None)
    if key == "train_ants":
        # Convert the former single troop selector into a one-barracks profile.
        # New per-barracks values always take precedence over legacy values.
        legacy_type=supplied.pop("troop_type",None)
        legacy_tier=supplied.pop("troop_tier",None)
        legacy_prefix={"Melee":"melee","Ranged":"ranged","Haste":"haste","Mover":"mover"}
        if legacy_type is not None and legacy_type not in legacy_prefix:
            raise HTTPException(422,"troop_type has an unsupported value")
        for prefix in ("melee","ranged","haste","mover"):
            if legacy_type is not None:
                supplied.setdefault(prefix+"_barracks_enabled",prefix==legacy_prefix[legacy_type])
            if legacy_tier is not None and (legacy_type is None or prefix==legacy_prefix[legacy_type]):
                supplied.setdefault(prefix+"_barracks_tier",legacy_tier)
    defaults=CATALOG[key][2]
    unknown=set(supplied)-set(defaults)
    if unknown: raise HTTPException(422,"Unsupported sub-option(s): "+", ".join(sorted(unknown)))
    merged=dict(defaults)
    for name,value in supplied.items():
        default=defaults[name]
        if isinstance(default,list):
            if not isinstance(value,list) or any(not isinstance(item,str) for item in value):
                raise HTTPException(422,name+" must be a list of exact text values")
            if key=="building_upgrading" and name=="building_priority":
                if len(value)>len(BUILDING_UPGRADE_TARGETS) or len(set(value))!=len(value) or any(item not in BUILDING_UPGRADE_TARGETS for item in value):
                    raise HTTPException(422,"building_priority must contain unique exact nest building names.")
            if key=="shield" and name=="shield_priority":
                if not value or len(set(value))!=len(value) or any(item not in PEACE_SHIELD_DURATIONS for item in value):
                    raise HTTPException(422,"shield_priority must contain unique verified Peace Shield durations only.")
            value=list(value)
        if isinstance(default,bool) and not isinstance(value,bool): raise HTTPException(422,name+" must be boolean")
        if isinstance(default,int) and not isinstance(default,bool):
            if isinstance(value,bool) or not isinstance(value,int): raise HTTPException(422,name+" must be integer")
            if key=="supply_caravan" and name in {"keep_food","keep_leaf","keep_water","keep_fungus"} and not 0<=value<=1_000_000_000_000:
                raise HTTPException(422,name+" must be between 0 and 1,000,000,000,000")
            if name=="auto_shield_below_minutes" and not 1<=value<=1440: raise HTTPException(422,name+" must be 1–1440")
        if isinstance(default,float):
            if isinstance(value,bool) or not isinstance(value,(float,int)) or not .5<=float(value)<=1: raise HTTPException(422,name+" must be 0.5–1.0")
        if isinstance(default,str):
            if not isinstance(value,str) or len(value)>120: raise HTTPException(422,name+" must be text up to 120 characters")
            value=value.strip()
        merged[name]=value
    train_tier_choices={TRAIN_ANT_AUTO_TIER, *(f"T{level}" for level in range(1,15))}
    enum_options={
        "research": {"max_research_queues": {1, 2}},
        "train_ants": {
            f"{prefix}_barracks_tier": train_tier_choices
            for prefix in ("melee","ranged","haste","mover")
        },
        "daisy": {"daisy_resource": {"Food", "Leaf", "Water", "Fungi"}},
        "talents": {"talent_path": {"Economy", "Combat", "Balance"}},
        "host_rally": {"rally_timer": {"5 min", "15 min", "30 min", "1 hr"}},
        "insect_farm": {
            "insect_quality": set(INSECT_QUALITIES),
            "insect_unit": set(INSECT_UNITS),
            "preferred_egg_duration": set(INSECT_EGG_DURATIONS),
        },
    }
    enum_options.setdefault("alliance_shop", {})["coin_purchase_item"] = {
        "T1 Gear Upgrade Material", "5-min Speed ↑",
    }
    if key == "alliance_shop" and not isinstance(merged["coin_purchase_item"], str):
        raise HTTPException(422, "coin_purchase_item must be a supported Alliance Shop item")
    for option_name, allowed_values in enum_options.get(key, {}).items():
        if merged[option_name] not in allowed_values:
            raise HTTPException(422, option_name+" has an unsupported value")
    if key == "alliance_shop":
        price = 1000 if merged["coin_purchase_item"] == "T1 Gear Upgrade Material" else 2400
        budget = merged["max_daily_coin_spend"]
        if not 0 <= budget <= 100000:
            raise HTTPException(422, "max_daily_coin_spend must be between 0 and 100000")
        if merged["coin_purchase_enabled"] and budget < price:
            raise HTTPException(422, "Daily Alliance Coin budget is below the selected item's coin price")
        if merged["coin_purchase_enabled"] and merged["free_claims_enabled"] is not True:
            raise HTTPException(422, "Free Alliance Shop claims must remain enabled")
    if key=="alliance_tasks":
        if isinstance(merged["max_donations"],bool) or not isinstance(merged["max_donations"],int) or not 1<=merged["max_donations"]<=20:
            raise HTTPException(422,"max_donations must be between 1 and 20")
    if key=="research" and merged["avoid_premium_speedups"] is not True:
        raise HTTPException(422,"Research must keep premium speedups disabled.")
    if key=="building_upgrading":
        if (merged["auto_follow_queen_prerequisites"] is not True
                or merged["require_resource_precheck"] is not True
                or merged["block_diamond_instant_upgrade"] is not True):
            raise HTTPException(422,"Building Upgrades must keep Queen prerequisite-following, RSS/special-material pre-checks, and zero-Diamond instant-upgrade guards locked.")
    if key=="gather_resources":
        if not 1<=merged["preferred_tile_level"]<=7:
            raise HTTPException(422,"preferred_tile_level must be between 1 and 7")
        if not 1<=merged["max_marches"]<=5:
            raise HTTPException(422,"max_marches must be between 1 and 5")
        if not any(merged[field] for field in ("resource_food_enabled","resource_leaf_enabled","resource_water_enabled","resource_fungus_enabled")):
            raise HTTPException(422,"Select at least one resource type for gathering.")
        if merged["collection_tile_guard"] is not True or merged["skip_occupied_tiles"] is not True:
            raise HTTPException(422,"Gather Resources must keep the occupied-tile safety guard enabled.")
    if key=="mantis_gathering":
        if not 1<=merged["mantis_cave_floor"]<=10:
            raise HTTPException(422,"mantis_cave_floor must be between 1 and 10")
        if not 1<=merged["max_marches"]<=5:
            raise HTTPException(422,"max_marches must be between 1 and 5")
    if key=="hunt_predator":
        if not 1<=merged["predator_level"]<=50:
            raise HTTPException(422,"predator_level must be between 1 and 50")
        if not 1<=merged["max_marches"]<=5:
            raise HTTPException(422,"max_marches must be between 1 and 5")
        if not 0<=merged["stamina_reserve_floor"]<=200:
            raise HTTPException(422,"stamina_reserve_floor must be between 0 and 200")
    if key=="host_rally":
        if not 1<=merged["predator_nest_level"]<=60:
            raise HTTPException(422,"predator_nest_level must be between 1 and 60")
        if not 1<=merged["max_marches"]<=5:
            raise HTTPException(422,"max_marches must be between 1 and 5")
    if key=="join_rally" and not 1<=merged["max_marches"]<=5:
        raise HTTPException(422,"max_marches must be between 1 and 5")
    if key=="mechanical_workshop":
        if not 1<=merged["max_ally_assists"]<=5 or not 1<=merged["max_loot_level"]<=4:
            raise HTTPException(422,"Mechanical Workshop assist and loot levels exceed verified caps.")
    if key=="insect_farm":
        if not 1<=merged["max_visit_helps"]<=50:
            raise HTTPException(422,"max_visit_helps must be between 1 and 50")
    if key=="evolution_cave_legacy":
        if not 100<=merged["make_minimum_resin"]<=100000:
            raise HTTPException(422,"make_minimum_resin must be between 100 and 100000")
    if key=="dark_cavern" and not 1<=merged["max_floors_per_trial"]<=50:
        raise HTTPException(422,"max_floors_per_trial must be between 1 and 50.")
    if key=="honey_jar":
        if merged["deposit_term"] not in {"1-day (7%)","7-day (7%)","14-day (20%)","30-day (50%)"}:
            raise HTTPException(422,"deposit_term is not a supported Honey Jar term.")
        if not 1000<=merged["deposit_amount"]<=1500:
            raise HTTPException(422,"Honey Jar deposit_amount must be between 1000 and 1500.")
        if not 0<=merged["min_diamond_safety_reserve"]<=1_000_000_000:
            raise HTTPException(422,"min_diamond_safety_reserve must be between 0 and 1000000000.")
    if key=="merchant":
        if not 0<=merged["min_resource_reserve_floor"]<=1_000_000_000_000:
            raise HTTPException(422,"min_resource_reserve_floor must be a non-negative resource reserve.")
        if not 1<=merged["max_exchanges_per_run"]<=50:
            raise HTTPException(422,"max_exchanges_per_run must be between 1 and 50.")
    if key=="resource_output_boost" and merged["min_owned_boost_items"]!=1:
        raise HTTPException(422,"Resource Output Boost requires at least one owned boost item.")
    if key=="commander_info":
        if not 1<=merged["max_red_dot_upgrades_per_run"]<=5:
            raise HTTPException(422,"Commander Info upgrades per run must be between 1 and 5.")
        if not merged["upgrade_tabs"] or len(set(merged["upgrade_tabs"]))!=len(merged["upgrade_tabs"]) or any(tab not in {"Gear","Gene","Cell","Totem","Organ"} for tab in merged["upgrade_tabs"]):
            raise HTTPException(422,"Commander Info upgrade tabs must be unique verified tabs.")
    if key=="specialized_ant" and not 1<=merged["max_owned_upgrades_per_run"]<=3:
        raise HTTPException(422,"Specialized Ant upgrades per run must be between 1 and 3.")
    if key=="in_game_quiz" and merged["minimum_ocr_confidence"] < 0.8:
        raise HTTPException(422,"In-Game Quiz minimum OCR confidence must be at least 0.80.")
    if key=="gather_resources" and (merged["collection_tile_guard"] is not True or merged["skip_occupied_tiles"] is not True):
        raise HTTPException(422,"Gather Resources must keep the occupied-tile safety guard enabled.")
    if key=="supply_caravan":
        for resource in ("food","leaf","water","fungus"):
            floor=merged["keep_"+resource]
            if isinstance(floor,bool) or not isinstance(floor,int) or not 0<=floor<=1_000_000_000_000:
                raise HTTPException(422,"keep_"+resource+" must be a non-negative reserve floor.")
        coords=merged["target_main_nest_coords"]
        if coords and not re.fullmatch(r"\s*\d{1,3}\s*,\s*\d{1,3}\s*",coords):
            raise HTTPException(422,"target_main_nest_coords must use X,Y coordinates.")
        if merged["require_idle_march_queue"] is not True or merged["strict_zero_diamond_spend"] is not True:
            raise HTTPException(422,"Supply Caravan must require an idle march queue and hard-block Diamond spending.")
    if key=="beast_den":
        for field,low,high in (
            ("max_pet_feeds_per_run",1,12),
            ("max_beast_quests_per_run",1,10),
            ("max_society_generator_spawns",1,30),
            ("max_society_merges_per_run",1,50),
        ):
            value=merged[field]
            if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
                raise HTTPException(422,f"{field} must be between {low} and {high}.")
    if key=="hatch_special_ants" and not all(merged[x] for x in ("free_hatchery_only","block_diamond_spend")):
        raise HTTPException(422,"Hatch Special Ants must remain free-only and block diamond spending.")
    if key=="heal_wounded" and not all(merged[x] for x in ("healing_pool_only","block_diamond_spend","help_alliance_after_heal")):
        raise HTTPException(422,"Heal Wounded must use the Healing Pool, alliance Help, and block diamond spending.")
    if key=="switch_characters":
        if bool(merged["target_game_state"]) != bool(merged["target_character_name"]):
            raise HTTPException(422,"Switch Characters target needs both target_game_state and target_character_name, or neither (next different character).")
    locked_options={
        "switch_characters":("require_identity_proof","scroll_misclick_guard","never_close_or_relaunch_emulator"),
        "shield":("inventory_shields_only","skip_if_outbound_combat_or_scout"),
        "adventure":("avoid_diamond_spend",),
        "hatch_special_ants":("free_hatchery_only","block_diamond_spend","skip_animation"),
        "mechanical_workshop":("free_refresh_only","require_loot_requirements","require_all_seven_map_shards","block_diamond_spend","skip_treasure_animation"),
        "insect_farm":("block_diamond_spend","skip_animation"),
        "snail":("claim_available_only","avoid_premium_purchases","claim_foster_milestones"),
        "heal_wounded":("healing_pool_only","block_diamond_spend","help_alliance_after_heal","auto_use_bag_resource_boxes"),
        "dark_cavern":("avoid_premium_purchases","skip_checkbox_required","npc_army_only","clear_completed_trials","repeat_victory_floors"),
        "honey_jar":("claim_matured_deposit","block_svip_card"),
        "merchant":("block_diamond_spend",),
        "resource_output_boost":("boost_item_only","block_diamond_spend"),
        "commander_info":("safe_red_dot_upgrades_only","block_paid_equipment_actions"),
        "specialized_ant":("bag_red_dot_only","aid_red_dot_only","owned_materials_only","block_diamond_spend"),
        "gift_center":("claim_login_box","claim_login_gift","block_paid_passes"),
        "vip_points":("claim_owned_vip_points","block_diamond_spend"),
        "peanut":("claim_free_rewards_only","block_paid_actions"),
        "building_upgrading":("auto_follow_queen_prerequisites","require_resource_precheck","block_diamond_instant_upgrade"),
        "talents":("use_free_actions_only","unlocked_preset_only"),
        "gather_resources":("collection_tile_guard","skip_occupied_tiles"),
        "research":("avoid_premium_speedups",),
        "pheromone":("block_diamond_spend",),
        "in_game_quiz":("verified_answer_lookup_only",),
        "event_center_sweep":("collect_free_checkins_only","block_diamond_spend"),
        "evolution_cave_legacy":("claim_completed_legacy","resin_production_red_dot_only","legacy_storage_red_dot_only","block_diamond_spend"),
        "evolution_cave_odyssey":("auto_mode","claim_odyssey_reward_chest","never_quick_complete","block_svip_card"),
        "arena":("exchange_shop_free_token_only",),
        "daily_quest":("claim_gold_only","claim_milestone_chests","block_diamond_spend","skip_buy_box"),
        "beast_den":(
            "pets_blue_badge_only","pets_food_balance_required","skip_locked_pet_slot",
            "contain_red_dot_only","skip_executing_quests","skip_insufficient_attempts",
            "never_cancel_quest","block_diamond_spend","never_tap_energy_plus",
        ),
    }
    if key in locked_options and not all(merged[name] is True for name in locked_options[key]):
        raise HTTPException(422,"This routine's free-only and human-confirmation guardrails cannot be disabled.")
    return merged

def safe_routine_order(supplied):
    if isinstance(supplied,list):
        deduped=[]
        for key in supplied:
            key=canonical_routine_key(key)
            if key not in deduped: deduped.append(key)
        supplied=deduped
    expected=list(CATALOG)
    if not isinstance(supplied,list) or len(supplied)!=len(expected) or len(set(supplied))!=len(expected) or set(supplied)!=set(expected):
        raise HTTPException(422,"routine_order must contain every known routine exactly once")
    return [str(key) for key in supplied]

def routine_order_for_profile(db,nest_id):
    for key in (nest_id,"__global__"):
        row=db.execute("SELECT routine_order_json FROM nest_routine_orders WHERE nest_id=?",(key,)).fetchone()
        if row:
            try:
                saved=json.loads(row["routine_order_json"] or "[]")
                if isinstance(saved,list) and len(saved)==len(set(saved)) and set(saved).issubset(set(CATALOG)):
                    merged=[key for key in saved if key in CATALOG]
                    merged.extend(key for key in CATALOG if key not in merged)
                    return merged
            except (ValueError,TypeError): pass
    return list(CATALOG)

def profile_data(db,nest_id,account):
    rows=db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=?",(nest_id,)).fetchall()
    stored={r["routine_key"]:r for r in rows}
    # Pre-migration safety net: a stored legacy daily_quests selection
    # folds into the single Daily Quest (enabled if either was on,
    # latest last-run wins so cooldown is never shortened).
    _legacy=stored.pop("daily_quests",None)
    if _legacy is not None and "daily_quest" not in stored:
        stored["daily_quest"]=_legacy
    elif _legacy is not None:
        _canon=dict(stored["daily_quest"]); _old=dict(_legacy)
        _canon["enabled"]=int(bool(_canon["enabled"]) or bool(_old["enabled"]))
        if (_old["last_run_at"] or "")>(_canon["last_run_at"] or ""):
            _canon["last_run_at"]=_old["last_run_at"]; _canon["last_status"]=_old["last_status"]
        stored["daily_quest"]=_canon
    current=now_dt()
    # Measured Dev Verified badge per routine (best-effort: telemetry or
    # badge-history failure must never break the catalog).
    try:
        from .telemetry import routine_stats as _routine_stats
        _stats={entry["routine_key"]:entry for entry in _routine_stats()}
        _badges=safe_sync_badges(_stats,list(CATALOG))
    except Exception:
        _badges={key:compute_badge(key) for key in CATALOG}
    routines=[]
    for key,entry in CATALOG.items():
        label,group,defaults=entry[:3]
        verified_by_dev=bool(entry[3]) if len(entry)>3 else False
        row=stored.get(key); options=dict(defaults)
        enabled=False; cooldown=24; last=None; last_status=None
        if row:
            enabled=bool(row["enabled"]); cooldown=int(row["cooldown_hours"]); last=row["last_run_at"]; last_status=row["last_status"]
            try: options=safe_options(key,json.loads(row["sub_options_json"] or "{}"))
            except (ValueError,TypeError,HTTPException): pass
        last_dt=parse_time(last); next_dt=last_dt+timedelta(hours=cooldown) if last_dt else None
        remaining=max(0,int((next_dt-current).total_seconds())) if next_dt else 0
        coverage_note=None
        if key=="event_center_sweep":
            from .event_center_suite import SCAN_ONLY_EVENT_NAMES
            coverage_note=("Scan-only (no action handler yet): "
                           + ", ".join(SCAN_ONLY_EVENT_NAMES) + ".")
        elif key=="supply_caravan" and not str(options.get("target_main_nest_name") or "").strip():
            coverage_note="Config required: set the exact Main Nest name before enabling; it cannot run unconfigured."
        routines.append({"routine_key":key,"label":label,"group":group,"enabled":enabled,"sub_options":options,
            "coverage_note":coverage_note,
            "cooldown_hours":cooldown,"last_run_at":last,"next_available_at":next_dt.isoformat() if next_dt else None,
            "remaining_seconds":remaining,"cooldown_state":"Cooldown" if remaining else "Ready","last_status":last_status,"verified_by_dev":verified_by_dev,"dev_verified":_badges.get(key) or compute_badge(key,declared=verified_by_dev)})
    routine_order=routine_order_for_profile(db,nest_id)
    order_index={key:index for index,key in enumerate(routine_order)}
    routines.sort(key=lambda item:order_index.get(item["routine_key"],len(order_index)))
    rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",(nest_id,)).fetchone()
    if not rules_row:rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
    execution_rules={key:(dict(value) if isinstance(value,dict) else value) for key,value in DEFAULT_EXECUTION_RULES.items()}
    if rules_row:
        try:
            saved=json.loads(rules_row["execution_rules_json"] or "{}")
            execution_rules=safe_execution_rules(saved)
        except (ValueError,TypeError,HTTPException):
            pass
    try:
        from .resource_guardian import ResourceGuardian
        resource_guardian_audit=ResourceGuardian().audit_summary(nest_id)
    except Exception:
        resource_guardian_audit={"scope_id":nest_id,"allowed":0,"denied":0,"total":0,
            "last_decision":None,"last_action":None,"last_reason":None,"last_created_at":None}
    return {"nest_id":nest_id,"nest_label":account["label"],"routine_count":len(routines),**routine_count_summary(),
        "routines":routines,"routine_order":routine_order,"execution_rules":execution_rules,
        "resource_guardian_audit":resource_guardian_audit}

def normalize_quiz_text(value:str)->str:
    value=unicodedata.normalize('NFKC',str(value or '')).casefold()
    value=re.sub(r"[^\w\s]"," ",value,flags=re.UNICODE)
    return " ".join(value.split())

def quiz_question_similarity(left: str, right: str) -> float:
    """Conservative normalized OCR similarity in [0, 1]; callers enforce 0.80."""
    a=normalize_quiz_text(left)
    b=normalize_quiz_text(right)
    if not a or not b:
        return 0.0
    if a==b or a in b or b in a:
        return 1.0
    sequence=SequenceMatcher(None,a,b,autojunk=False).ratio()
    left_tokens=set(a.split())
    right_tokens=set(b.split())
    overlap=(2*len(left_tokens & right_tokens)/max(1,len(left_tokens)+len(right_tokens)))
    return max(sequence,overlap)


def _unique_verified_quiz_match(question: str, entries: list[dict], threshold: float=0.80):
    """Pick one unambiguous best entry; never break close scores by file order."""
    ranked=[]
    for entry in entries:
        candidates=[entry.get("question",""),*(entry.get("aliases") or [])]
        score=max(
            (quiz_question_similarity(question,value)
             for value in candidates if isinstance(value,str)),
            default=0.0,
        )
        if score>=threshold:
            ranked.append((score,entry))
    ranked.sort(key=lambda item:item[0],reverse=True)
    if not ranked:
        return None
    if len(ranked)>1 and ranked[0][0]-ranked[1][0]<0.05:
        return None
    return ranked[0]


def load_quiz_bank():
    try:
        data=json.loads(QUIZ_ANSWER_BANK.read_text(encoding='utf-8'))
        return data if isinstance(data,dict) and isinstance(data.get('entries'),list) else {"bank_status":"invalid","entries":[]}
    except (OSError,ValueError,TypeError):
        return {"bank_status":"unavailable","entries":[]}

def lookup_verified_quiz_entry(question: str):
    """Return a unique >=80% verified quiz match with options and a valid answer index."""
    needle=normalize_quiz_text(question)
    if not needle:
        return None
    verified=[
        entry for entry in load_quiz_bank().get("entries",[])
        if isinstance(entry,dict) and entry.get("verified") is True
    ]
    match=_unique_verified_quiz_match(needle,verified,threshold=0.80)
    if match is None:
        return None
    confidence,entry=match
    options = entry.get("options")
    correct_index = entry.get("correct_index")
    if (
        not isinstance(options, list)
        or not options
        or isinstance(correct_index, bool)
        or not isinstance(correct_index, int)
        or not 0 <= correct_index < len(options)
        or options[correct_index] != entry.get("answer")
    ):
        return None
    return {
        **entry,
        "options": [str(option) for option in options],
        "correct_index": correct_index,
        "match_confidence": round(confidence,4),
    }

@router.get("/api/quiz/status")
def quiz_bank_status():
    """Return bank coverage metadata without exposing question content."""
    bank = load_quiz_bank()
    verified_count = sum(
        1 for entry in bank.get('entries', [])
        if isinstance(entry, dict) and entry.get('verified') is True
    )
    return {
        "bank_status": bank.get("bank_status", "unknown"),
        "source": bank.get("source", "unknown"),
        "source_revision": bank.get("source_revision"),
        "verified_count": verified_count,
        "entry_count": len(bank.get("entries", [])),
        "require_human_confirmation": False,
    }


@router.post("/api/quiz/lookup")
def quiz_lookup(payload: QuizLookupInput):
    bank = load_quiz_bank()
    needle = normalize_quiz_text(payload.question)
    verified_entries = [
        entry for entry in bank.get("entries", [])
        if isinstance(entry, dict) and entry.get("verified") is True
    ]
    verified_count = len(verified_entries)
    if not needle or not bank.get("entries"):
        return {
            "matched": False,
            "status": "bank_empty" if not bank.get("entries") else "no_match",
            "answer": None,
            "bank_status": bank.get("bank_status", "unknown"),
            "verified_count": verified_count,
            "require_human_confirmation": False,
        }
    best=_unique_verified_quiz_match(needle,verified_entries,threshold=0.80)
    if best is None:
        return {
            "matched": False,
            "status": "no_match",
            "answer": None,
            "confidence_threshold": 0.80,
            "bank_status": bank.get("bank_status", "unknown"),
            "verified_count": verified_count,
            "require_human_confirmation": False,
        }
    confidence,match=best
    # The public lookup remains useful for older verified bank entries that
    # only store question/answer. The Katydid executor uses the stricter
    # lookup_verified_quiz_entry helper which requires the answer options/index.
    return {
        "matched": True,
        "status": "exact_match" if confidence>=0.999 else "fuzzy_match",
        "match_confidence": round(confidence,4),
        "question": match.get("question"),
        "answer": match.get("answer"),
        "options": match.get("options") if isinstance(match.get("options"), list) else None,
        "correct_index": match.get("correct_index"),
        "verified": True,
        "source": match.get("source"),
        "bank_status": bank.get("bank_status", "unknown"),
        "verified_count": verified_count,
        "require_human_confirmation": False,
    }

@router.get("/api/routines/order-defaults")
def get_routine_order_defaults():
    with connect() as db: return {"routine_order":routine_order_for_profile(db,"__global__")}

@router.put("/api/routines/order-defaults")
def put_routine_order_defaults(payload:RoutineOrderUpdate):
    order=safe_routine_order(payload.routine_order);ts=stamp()
    with connect() as db:
        db.execute("""INSERT INTO nest_routine_orders(nest_id,routine_order_json,updated_at)
            VALUES('__global__',?,?) ON CONFLICT(nest_id) DO UPDATE SET
            routine_order_json=excluded.routine_order_json,updated_at=excluded.updated_at""",
            (json.dumps(order,separators=(",",":")),ts))
    return {"routine_order":order,"updated_at":ts}

@router.get("/api/rules/execution-defaults")
def get_execution_rule_defaults():
    with connect() as db:
        row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
        try:rules=safe_execution_rules(json.loads(row["execution_rules_json"] or "{}")) if row else safe_execution_rules({})
        except (ValueError,TypeError,HTTPException):rules=safe_execution_rules({})
        return {"execution_rules":rules}

@router.put("/api/rules/execution-defaults")
def put_execution_rule_defaults(payload:ExecutionRulesUpdate):
    rules=safe_execution_rules(payload.execution_rules);ts=stamp()
    with connect() as db:
        db.execute("""INSERT INTO nest_execution_rules(nest_id,execution_rules_json,updated_at)
            VALUES('__global__',?,?) ON CONFLICT(nest_id) DO UPDATE SET
            execution_rules_json=excluded.execution_rules_json,updated_at=excluded.updated_at""",
            (json.dumps(rules,separators=(",",":")),ts))
    return {"execution_rules":rules,"updated_at":ts}

@router.get("/api/nests/{nest_id}/routines")
def get_routines(nest_id:str):
    with connect() as db: return profile_data(db,nest_id,find_nest(db,nest_id))

def _persist_routine_profile(db, nest_id: str, account: dict, payload: RoutineUpdate):
    seen=set()
    ts=stamp()
    for rule in payload.routines:
        key=canonical_routine_key(rule.routine_key)
        if key not in CATALOG: raise HTTPException(422,"Unknown routine: "+rule.routine_key)
        if key in seen:
            # Legacy + canonical Daily Quest in one payload: keep the
            # routine enabled if either card was on, never duplicate.
            if rule.enabled:
                db.execute("UPDATE nest_routine_profiles SET enabled=1 WHERE nest_id=? AND routine_key=?",(nest_id,key))
            continue
        seen.add(key); options=safe_options(key,rule.sub_options)
        db.execute("""INSERT INTO nest_routine_profiles
            (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(nest_id,routine_key) DO UPDATE SET enabled=excluded.enabled,
            sub_options_json=excluded.sub_options_json,cooldown_hours=excluded.cooldown_hours,updated_at=excluded.updated_at""",
            (nest_id,key,int(rule.enabled),json.dumps(options,separators=(",",":")),rule.cooldown_hours,ts))
    if payload.execution_rules is not None:
        execution_rules=safe_execution_rules(payload.execution_rules)
        db.execute("""INSERT INTO nest_execution_rules(nest_id,execution_rules_json,updated_at)
            VALUES(?,?,?) ON CONFLICT(nest_id) DO UPDATE SET
            execution_rules_json=excluded.execution_rules_json,updated_at=excluded.updated_at""",
            (nest_id,json.dumps(execution_rules,separators=(",",":")),ts))
    if payload.routine_order is not None:
        routine_order=safe_routine_order(payload.routine_order)
        db.execute("""INSERT INTO nest_routine_orders(nest_id,routine_order_json,updated_at)
            VALUES(?,?,?) ON CONFLICT(nest_id) DO UPDATE SET
            routine_order_json=excluded.routine_order_json,updated_at=excluded.updated_at""",
            (nest_id,json.dumps(routine_order,separators=(",",":")),ts))
    return profile_data(db,nest_id,account)


@router.put("/api/nests/{nest_id}/routines")
def put_routines(nest_id:str,payload:RoutineUpdate):
    with connect() as db:
        account=find_nest(db,nest_id)
        return _persist_routine_profile(db,nest_id,account,payload)


def _ensure_instance_profile(db, instance_id: str, instance_name: str) -> str:
    profile_key = "instance:" + instance_id
    ts = stamp()
    for routine_key, entry in CATALOG.items():
        defaults = entry[2]
        db.execute("""INSERT OR IGNORE INTO nest_routine_profiles
            (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at)
            VALUES(?,?,0,?,24,?)""",
            (profile_key,routine_key,json.dumps(defaults,separators=(",",":")),ts))
    global_rules=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
    initial_rules=global_rules["execution_rules_json"] if global_rules else json.dumps(DEFAULT_EXECUTION_RULES,separators=(",",":"))
    db.execute("""INSERT OR IGNORE INTO nest_execution_rules(nest_id,execution_rules_json,updated_at)
        VALUES(?,?,?)""",(profile_key,initial_rules,ts))
    return profile_key


@router.get("/api/instances/{instance_id}/routines")
def get_instance_routines(instance_id: str):
    with connect() as db:
        instance=db.execute("""SELECT id,name FROM android_instances
            WHERE id=?""",(instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404,"Android emulator instance not found")
        profile_key=_ensure_instance_profile(db,instance_id,instance["name"])
        return profile_data(db,profile_key,{"label":instance["name"]})


@router.put("/api/instances/{instance_id}/routines")
def put_instance_routines(instance_id: str,payload: RoutineUpdate):
    with connect() as db:
        instance=db.execute("""SELECT id,name FROM android_instances
            WHERE id=?""",(instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404,"Android emulator instance not found")
        profile_key=_ensure_instance_profile(db,instance_id,instance["name"])
        return _persist_routine_profile(db,profile_key,{"label":instance["name"]},payload)



@router.get("/api/instances/{instance_id}/routine-status")
def get_instance_routine_status(instance_id: str):
    with connect() as db:
        instance=db.execute("SELECT id,bot_enabled FROM android_instances WHERE id=?",(instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404,"Android emulator instance not found")
        rows=db.execute("""SELECT routine_key,status,message,started_at,finished_at,
            cooldown_until,updated_at FROM instance_routine_status
            WHERE instance_id=? ORDER BY routine_key""",(instance_id,)).fetchall()
        active_rows=db.execute("""SELECT id,routine_key,status,payload_json,updated_at
            FROM automation_tasks WHERE instance_id=? AND status IN ('queued','claimed','running')
            ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'claimed' THEN 1 ELSE 2 END,
                     updated_at DESC""",(instance_id,)).fetchall()
    statuses={row["routine_key"]:{
        "status":row["status"],"message":row["message"],"started_at":row["started_at"],
        "finished_at":row["finished_at"],"cooldown_until":row["cooldown_until"],
        "updated_at":row["updated_at"]} for row in rows}
    active=active_rows[0] if active_rows else None
    active_payload={}
    if active:
        try: active_payload=json.loads(active["payload_json"] or "{}")
        except (ValueError,TypeError): active_payload={}
        manual=active_payload.get("source")=="matrix_run_now"
        if active["status"] in {"claimed","running"}:
            live_status="running"
            live_message=("Live task "+str(active["status"])+" • "+
                str(active_payload.get("step") or active_payload.get("progress") or "Execution in progress"))
            waiting_code=None
        elif not instance["bot_enabled"] and not manual:
            # Queued + BOT OFF is a named wait, not progress.
            live_status="queued"
            waiting_code="bot_off"
            live_message=("[bot_off] Queued but NOT running: BOT is OFF. "
                "Start Bot or wait for rotation admission.")
        elif not instance["bot_enabled"] and manual:
            live_status="queued"
            waiting_code="manual_test_waiting_dispatch"
            live_message=("Queued manual test; BOT is OFF but this explicit "
                "test dispatches on the direct runtime without Start Bot.")
        else:
            live_status="queued"
            waiting_code="queued_waiting_dispatch"
            live_message="Queued; waiting for the slot worker to dispatch it."
        statuses.setdefault(active["routine_key"],{}).update({
            "status":live_status,"message":live_message,
            "waiting_code":waiting_code,"bot_enabled":bool(instance["bot_enabled"])})
    # Every queued routine gets its own honest waiting state -- a queued
    # Arena Run Now behind a running Alliance task must say so by name,
    # not sit generic while logs still show Alliance (2026-12-24 13:26).
    _blocker = next((r for r in active_rows
                     if r["status"] in {"claimed","running"}), None)
    _slot = {}
    try:
        from .runtime_worker import direct_runtime_manager
        _slot = direct_runtime_manager.slot_state(instance_id)
    except Exception:
        _slot = {}
    for row in active_rows:
        if row["status"] != "queued":
            continue
        try:
            _payload = json.loads(row["payload_json"] or "{}")
        except (ValueError,TypeError):
            _payload = {}
        _manual = _payload.get("source") == "matrix_run_now"
        if _slot.get("waiting_code") in {"slot_paused","slot_quarantined"}:
            _code = _slot["waiting_code"]
            _msg = (f"[{_code}] Queued but NOT running: slot is "
                    + ("paused after repeated errors, auto-resumes in "
                       f"{_slot.get('paused_seconds',0)//60} min."
                       if _code == "slot_paused" else
                       "quarantined until the deadline-expired execution "
                       "thread exits."))
        elif _blocker is not None and _blocker["id"] != row["id"]:
            _code = "queued_behind_running_routine"
            _msg = (f"[queued_behind_running_routine] Queued but NOT "
                    f"running yet: {_blocker['routine_key']} is "
                    f"{_blocker['status']} on this slot; this dispatches "
                    "next" + (" (manual Run Now, ahead of ordinary work)."
                               if _manual else "."))
        elif not instance["bot_enabled"] and not _manual:
            _code = "bot_off"
            _msg = ("[bot_off] Queued but NOT running: BOT is OFF. "
                    "Start Bot or wait for rotation admission.")
        elif not _slot.get("worker_alive", True):
            _code = "direct_runtime_unavailable"
            _msg = ("[direct_runtime_unavailable] Queued but NOT running: "
                    "no direct runtime worker is active for this slot.")
        else:
            _code = "queued_waiting_dispatch"
            _msg = "Queued; waiting for the slot worker to dispatch it."
        statuses.setdefault(row["routine_key"],{}).update({
            "status":"queued","message":_msg,"waiting_code":_code,
            "bot_enabled":bool(instance["bot_enabled"])})
    return {"instance_id":instance_id,"statuses":statuses,
        "active_routine_key":active["routine_key"] if active else None,
        "active_routine_step":(active_payload.get("step") or active_payload.get("progress") or
            ("Task "+str(active["status"]) if active else None)),
        "active_task_id":active["id"] if active else None}


@router.post("/api/routines/{routine_key}/run-now")
def run_routine_now(routine_key: str, payload: RunNowInput):
    routine_key=canonical_routine_key(routine_key)
    if routine_key not in CATALOG and routine_key not in ON_DEMAND_ROUTINES:
        raise HTTPException(404,"Unknown routine: "+routine_key)
    current=now_dt()
    ts=current.isoformat()
    instance_id=payload.instance_id
    with connect() as db:
        instance=db.execute("SELECT * FROM android_instances WHERE id=?",(instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404,"Android emulator instance not found")
        if instance["status"]!="online":
            raise HTTPException(409,"Run Now requires an online, running LDPlayer slot.")
        if (instance["emulator_state"]!="running"):
            raise HTTPException(409,"Run Now requires an LDPlayer emulator whose live state is running.")
        if (instance["emulator_engine"]!="LDPlayer" or instance["emulator_index"] is None
                or not instance["console_path"]):
            raise HTTPException(409,"Run Now requires a confirmed LDPlayer slot with local ADB metadata.")
        network=db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
            (instance_id,)).fetchone()
        checked=parse_time(network["checked_at"]) if network else None
        age=(current-checked).total_seconds() if checked else None
        if not network or not network["connected"] or age is None or age<0 or age>NETWORK_REPORT_MAX_AGE_SECONDS:
            raise HTTPException(409,"Network Guard is not freshly verified. Run Now is blocked until a current connected check is available.")

        active_character=db.execute("""SELECT id FROM instance_characters
            WHERE instance_id=? AND is_active=1 AND include_in_rotation=1
            ORDER BY sort_order LIMIT 1""",(instance_id,)).fetchone()
        selected_roster=db.execute("SELECT 1 FROM instance_characters WHERE instance_id=? LIMIT 1",
            (instance_id,)).fetchone()
        assignment=db.execute("""SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
            FROM assignments x JOIN accounts a ON a.id=x.account_id
            WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""",(instance_id,)).fetchone()
        if active_character:
            nest_id="character:"+active_character["id"]
        elif selected_roster:
            raise HTTPException(409,"Choose an active character in the roster before testing a routine.")
        elif assignment:
            nest_id=str(assignment["nest_id"])
        else:
            nest_id=_ensure_instance_profile(db,instance_id,instance["name"])

        if routine_key in CATALOG:
            defaults=CATALOG[routine_key][2]
            db.execute("""INSERT OR IGNORE INTO nest_routine_profiles
                (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at)
                VALUES(?,?,0,?,24,?)""",
                (nest_id,routine_key,json.dumps(defaults,separators=(",",":")),ts))
        else:
            defaults=ON_DEMAND_ROUTINES[routine_key][1]
        # Manual tests queue FIFO behind each other (tier-0): Arena Run
        # Now behind a running Alliance test queues with a named
        # waiting code instead of a silent 409 while logs show Alliance.
        active_test=db.execute("""SELECT id,routine_key,status FROM automation_tasks
            WHERE instance_id=? AND status IN ('queued','claimed','running')
              AND payload_json LIKE '%matrix_run_now%'
            ORDER BY created_at LIMIT 1""",(instance_id,)).fetchone()
        task_id=str(uuid4())
        task_payload={"source":"matrix_run_now","routine_key":routine_key,"dispatch":"single_routine_only"}
        db.execute("""INSERT INTO automation_tasks
            (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,
             created_at,updated_at,available_at)
            VALUES(?,?,?,?,'queued',?,0,1,?,?,?)""",
            (task_id,nest_id,routine_key,instance_id,json.dumps(task_payload,separators=(",",":")),ts,ts,ts))
        db.execute("""INSERT INTO instance_routine_status
            (instance_id,routine_key,nest_id,status,message,started_at,finished_at,cooldown_until,updated_at)
            VALUES(?,?,?,'queued','Manual Matrix test queued.',NULL,NULL,NULL,?)
            ON CONFLICT(instance_id,routine_key) DO UPDATE SET
              nest_id=excluded.nest_id,status='queued',message=excluded.message,
              started_at=NULL,finished_at=NULL,cooldown_until=NULL,updated_at=excluded.updated_at""",
            (instance_id,routine_key,nest_id,ts))

    display_name=CATALOG[routine_key][0] if routine_key in CATALOG else ON_DEMAND_ROUTINES[routine_key][0]
    record_execution_log(instance_id,display_name,"INFO",
        "Run Now queued a single-routine test for the selected LDPlayer slot.")
    try:
        from .runtime_worker import run_direct_routine_once
        runtime=run_direct_routine_once(instance_id,task_id)
    except Exception as exc:
        failure=str(exc)[:900]
        with connect() as db:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                (failure,stamp(),task_id))
            db.execute("""UPDATE instance_routine_status SET status='blocked',message=?,
                finished_at=?,updated_at=? WHERE instance_id=? AND routine_key=?""",
                (failure,stamp(),stamp(),instance_id,routine_key))
        record_execution_log(instance_id,display_name,"ERROR","Run Now could not start: "+failure)
        raise HTTPException(503,"Run Now could not start: "+failure)
    started=runtime.get("mode")=="windows_adb" and not runtime.get("queued")
    waiting_runtime=not runtime.get("active")
    return {
        "task_id":task_id,"instance_id":instance_id,"nest_id":nest_id,
        "routine_key":routine_key,"routine_label":display_name,
        "status":"running" if started else "queued",
        "execution_started":bool(started),
        "failure_code":("direct_runtime_unavailable" if waiting_runtime
                        else None if started
                        else "queued_behind_running_routine" if active_test
                        else "queued_waiting_dispatch"),
        "runtime_mode":runtime.get("mode"),
        "message":("Single-routine test started on the selected LDPlayer slot."
            if started
            else "[direct_runtime_unavailable] Single-routine test is queued "
                 "but NOT running: no direct desktop runtime is active for "
                 "this slot, so it waits for a compatible runtime agent."
            if waiting_runtime
            else "[queued_behind_running_routine] Single-routine test "
                 "queued but NOT running yet: another manual test is "
                 "ahead of it on this slot; it dispatches next, ahead "
                 "of ordinary queued work."
            if active_test and not started
            else "Single-routine test queued for the selected slot's active "
                 "worker; it dispatches next, ahead of ordinary queued work."),
    }


def _instance_profile_key(db, instance_id: str, instance_name: str) -> tuple[str, dict]:
    instance=db.execute("SELECT id,name,emulator_engine FROM android_instances WHERE id=?",(instance_id,)).fetchone()
    if not instance:
        raise HTTPException(404,"Android emulator instance not found: "+instance_id)
    if instance["emulator_engine"]!="LDPlayer":
        raise HTTPException(422,"Farm profile operations currently support LDPlayer slots only.")
    assignment=db.execute("""SELECT a.id,a.label,a.account_reference
        FROM assignments x JOIN accounts a ON a.id=x.account_id
        WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""",(instance_id,)).fetchone()
    if assignment:
        key=str(assignment["account_reference"] or assignment["id"])
        account={"label":assignment["label"]}
    else:
        key=_ensure_instance_profile(db,instance_id,instance["name"])
        account={"label":instance["name"]}
    return key,account


def _resolve_clone_profile(db, profile_id: str) -> tuple[str, dict]:
    value=str(profile_id or "").strip()
    if value.startswith("character:"):
        account=find_nest(db,value)
        return value, {"label":account["label"]}
    return _instance_profile_key(db,value,"")


@router.post("/api/routines/clone")
def clone_routine_settings(payload:RoutineCloneInput):
    source_id=payload.source_nest_id or payload.source_instance_id
    targets=list(dict.fromkeys(
        str(value).strip() for value in
        (payload.target_nest_ids if payload.target_nest_ids else payload.target_instance_ids)
        if str(value).strip()
    ))
    if not source_id or not targets:
        raise HTTPException(422,"Select a source nest profile and at least one destination nest profile.")
    if source_id in targets:
        raise HTTPException(422,"The source nest cannot also be a clone destination.")
    with connect() as db:
        source_key,source_account=_resolve_clone_profile(db,source_id)
        source=profile_data(db,source_key,source_account)
        target_records=[]
        for target_id in targets:
            target_key,target_account=_resolve_clone_profile(db,target_id)
            if target_key==source_key:
                raise HTTPException(422,"The source nest cannot also be a clone destination.")
            target_records.append((target_id,target_key,target_account))
        summary={
            # Keep the original slot-level response keys for existing clients;
            # character-aware clients additionally use the *_nest_id fields.
            "source_instance_id":payload.source_instance_id,
            "source_nest_id":source_id,
            "source_nest":source["nest_label"],
            "routine_count":len(source["routines"]),
            "priority_count":len(source["routine_order"]),
            "execution_rules_included":True,
            "target_count":len(target_records),
            "targets":[{"instance_id":item[0],"nest_id":item[0],"nest_label":item[2]["label"]} for item in target_records],
            "confirmation_required":not payload.confirmed,
        }
        if not payload.confirmed:
            return summary
        update=RoutineUpdate(
            routines=[
                RoutineRule(
                    routine_key=item["routine_key"],
                    enabled=item["enabled"],
                    cooldown_hours=item["cooldown_hours"],
                    sub_options=item["sub_options"],
                )
                for item in source["routines"]
            ],
            routine_order=source["routine_order"],
            execution_rules=source["execution_rules"],
        )
        updated=[]
        for target_id,target_key,target_account in target_records:
            cloned=_persist_routine_profile(db,target_key,target_account,update)
            updated.append({
                "instance_id":target_id,
                "nest_id":target_id,
                "nest_label":cloned["nest_label"],
                "routine_count":cloned["routine_count"],
            })
    return {
        **summary,
        "confirmation_required":False,
        "cloned":True,
        "updated":updated,
        "updated_at":stamp(),
    }


BUILTIN_FARM_PRESETS={
    "standard_daily_farm":{
        "label":"Standard Daily Farm",
        "enabled":["daily_login_rewards","base_rewards","quest_rewards","daily_quest",
                   "train_ants","gather_resources","collect_resources","shield",
                   "alliance_hub","event_center_sweep"],
        "priority":["daily_quest","daily_login_rewards","base_rewards","quest_rewards",
                    "train_ants","gather_resources","collect_resources","shield",
                    "alliance_hub","event_center_sweep"],
        "rules":{},
    },
    "ace_ant_hatch_evolution":{
        "label":"Ace Ant — Hatch & Evolution Day",
        "enabled":["hatch_special_ants","research","building_upgrading","in_game_quiz","event_center_sweep"],
        "priority":["hatch_special_ants","research","building_upgrading","in_game_quiz","event_center_sweep"],
        "rules":{},
    },
    "ace_ant_troop_training":{
        "label":"Ace Ant — Troop Training Day",
        "enabled":["train_ants","alliance_hub","alliance_tasks","daily_quest","shield"],
        "priority":["train_ants","alliance_hub","alliance_tasks","daily_quest","shield"],
        "rules":{},
    },
    "kill_event_lockdown":{
        "label":"Kill Event (KE) — Lockdown & Shield Watch",
        "enabled":["shield","heal_wounded","alliance_hub"],
        "priority":["shield","heal_wounded","alliance_hub"],
        "rules":{
            "under_attack_override":{"enabled":True,"auto_bubble":True,"pause_outbound_marches":True},
        },
    },
}


def _build_builtin_preset(profile:dict,preset_id:str)->RoutineUpdate:
    preset=BUILTIN_FARM_PRESETS.get(preset_id)
    if not preset:
        raise HTTPException(404,"Farm preset not found.")
    enabled=set(preset["enabled"])
    by_key={item["routine_key"]:item for item in profile["routines"]}
    order=[key for key in preset["priority"] if key in by_key]
    order.extend(key for key in profile["routine_order"] if key not in order)
    rules={key:(dict(value) if isinstance(value,dict) else value)
           for key,value in profile["execution_rules"].items()}
    for key,value in preset["rules"].items():
        rules[key].update(value)
    routines=[]
    for key in order:
        current=by_key[key]
        options=dict(current["sub_options"])
        if key=="train_ants":
            for prefix in ("melee","ranged","haste","mover"):
                options[prefix+"_barracks_enabled"]=True
                options[prefix+"_barracks_tier"]=options.get(prefix+"_barracks_tier","Highest Unlocked (Auto)")
        if key=="gather_resources" and preset_id=="kill_event_lockdown":
            current["enabled"]=False
        routines.append(RoutineRule(
            routine_key=key,
            enabled=(key in enabled),
            cooldown_hours=current["cooldown_hours"],
            sub_options=options,
        ))
    return RoutineUpdate(routines=routines,routine_order=order,execution_rules=rules)


@router.get("/api/routines/presets")
def get_farm_presets():
    with connect() as db:
        custom=db.execute("SELECT preset_id,label,created_at,updated_at FROM farm_presets ORDER BY label").fetchall()
    return {
        "built_in":[{"preset_id":key,"label":item["label"],"custom":False}
                    for key,item in BUILTIN_FARM_PRESETS.items()],
        "custom":[{**dict(row),"custom":True} for row in custom],
    }


@router.post("/api/routines/presets")
def save_custom_farm_preset(payload:CustomPresetInput):
    order=safe_routine_order(payload.routine_order)
    execution_rules=safe_execution_rules(payload.execution_rules)
    seen=set()
    normalized=[]
    for item in payload.routines:
        item_key=canonical_routine_key(item.routine_key)
        if item_key not in CATALOG:
            raise HTTPException(422,"Custom preset contains an unknown or duplicate routine.")
        if item_key in seen:
            if item.enabled:
                normalized=[r.model_copy(update={"enabled":True}) if r.routine_key==item_key else r for r in normalized]
            continue
        seen.add(item_key)
        normalized.append(RoutineRule(
            routine_key=item_key,
            enabled=item.enabled,
            cooldown_hours=item.cooldown_hours,
            sub_options=safe_options(item_key,item.sub_options),
        ))
    if seen!=set(CATALOG):
        raise HTTPException(422,"Custom preset must include every routine profile.")
    preset_id="custom_"+uuid4().hex[:16]
    ts=stamp()
    data={
        "routines":[item.model_dump() for item in normalized],
        "routine_order":order,
        "execution_rules":execution_rules,
    }
    with connect() as db:
        db.execute("""INSERT INTO farm_presets(preset_id,label,preset_json,created_at,updated_at)
            VALUES(?,?,?,?,?)""",(preset_id,payload.label.strip(),json.dumps(data,separators=(",",":")),ts,ts))
    return {"preset_id":preset_id,"label":payload.label.strip(),"custom":True,"created_at":ts}


@router.post("/api/routines/presets/apply")
def apply_farm_preset(payload:PresetApplyInput):
    blocked=0
    with connect() as db:
        profile_key,account=_instance_profile_key(db,payload.instance_id,"")
        current=profile_data(db,profile_key,account)
        if payload.preset_id in BUILTIN_FARM_PRESETS:
            update=_build_builtin_preset(current,payload.preset_id)
        else:
            row=db.execute("SELECT preset_json FROM farm_presets WHERE preset_id=?",(payload.preset_id,)).fetchone()
            if not row:
                raise HTTPException(404,"Farm preset not found.")
            try:
                saved=json.loads(row["preset_json"])
                update=RoutineUpdate(**saved)
            except (ValueError,TypeError,Exception) as exc:
                raise HTTPException(422,"Saved custom preset is invalid.") from exc
        saved_profile=_persist_routine_profile(db,profile_key,account,update)
        # Rotation executes character profiles when a roster exists, while
        # presets are applied from the instance deck. Propagate to included
        # characters or the UI shows the preset ON while the executor runs
        # stale character profiles (live 0%-success mismatch).
        for character in db.execute(
            """SELECT id,character_name FROM instance_characters
               WHERE instance_id=? AND include_in_rotation=1""",
            (payload.instance_id,),
        ).fetchall():
            _persist_routine_profile(
                db,"character:"+character["id"],
                {"label":character["character_name"]},update,
            )
        if payload.preset_id=="kill_event_lockdown":
            # Do not let already queued outbound world-map work fire after the
            # lockdown preset is applied. Running marches are left untouched;
            # the executor cannot safely recall an existing field march yet.
            blocked=db.execute("""UPDATE automation_tasks
                SET status='blocked',last_error='Kill Event lockdown: queued outbound march task cancelled.',
                    updated_at=?
                WHERE instance_id=? AND status='queued'
                  AND routine_key IN ('gather_resources','mantis_gathering','hunt_predator',
                                      'host_rally','join_rally','adventure','dark_cavern')""",
                (stamp(),payload.instance_id)).rowcount
    # Log on a fresh connection only after the profile and queued-task
    # transaction commits; this avoids locking SQLite from a second writer.
    if payload.preset_id=="kill_event_lockdown":
        record_execution_log(
            payload.instance_id,"Kill Event Lockdown","WARN",
            f"Disabled outbound routine scheduling and blocked {blocked} queued outbound task(s). "
            "Already deployed field marches must still be recalled manually.",
        )
    return saved_profile


@router.post("/api/instances/{instance_id}/preset")
def assign_instance_preset(instance_id: str, payload: dict[str, Any]):
    """Apply a saved farm preset to one instance through the canonical profile path."""
    preset_id = str(payload.get("preset_id") or "").strip()
    if not preset_id or len(preset_id) > 80:
        raise HTTPException(422, "preset_id is required.")
    return apply_farm_preset(PresetApplyInput(instance_id=instance_id, preset_id=preset_id))


@router.get("/api/farm-ledger")
def get_farm_ledger():
    with connect() as db:
        rows=db.execute("""
            SELECT l.*,i.name AS instance_name,i.emulator_index,i.status AS instance_status,
                   a.label AS account_label
            FROM nest_ledger l
            JOIN android_instances i ON i.id=l.instance_id
            LEFT JOIN assignments x ON x.instance_id=i.id AND x.released_at IS NULL
            LEFT JOIN accounts a ON a.id=x.account_id
            ORDER BY COALESCE(a.label,i.name),i.name
        """).fetchall()
    return {"entries":[dict(row) for row in rows],"count":len(rows),"captured_at":stamp()}


@router.get("/api/farm-ledger/export")
def export_farm_ledger_csv():
    import csv
    import io
    import json
    data=get_farm_ledger()
    resource_keys=("food","leaf","water","fungus","stamina","ap")
    resource_fields=tuple(
        f"{key}_{metric}" for key in resource_keys
        for metric in ("item_quantity","total_resources","total_resource_box")
    )
    speed_keys=("generic speed ↑","building speed ↑","research speed ↑","training speed ↑","heal speed ↑")
    speed_fields=tuple(key.replace(" ","_").replace("↑","up").strip("_")+"_seconds" for key in speed_keys)
    fields=("account_label","instance_name","food","leaf","water","fungus","diamonds",
            "shield_seconds","daily_quest_points","daily_quest_total",
            *resource_fields,*speed_fields,"last_run_at","captured_at")
    stream=io.StringIO()
    writer=csv.DictWriter(stream,fieldnames=fields,extrasaction="ignore")
    writer.writeheader()
    for entry in data["entries"]:
        row={key:entry.get(key) for key in fields}
        try:
            resources=json.loads(entry.get("deep_resources_json") or "{}")
        except (ValueError,TypeError):
            resources={}
        try:
            speeds=json.loads(entry.get("speed_seconds_json") or "{}")
        except (ValueError,TypeError):
            speeds={}
        for key in resource_keys:
            values=resources.get(key,{}) if isinstance(resources,dict) else {}
            if isinstance(values,dict):
                for metric in ("item_quantity","total_resources","total_resource_box"):
                    row[f"{key}_{metric}"]=values.get(metric)
        for key,field in zip(speed_keys,speed_fields):
            row[field]=speeds.get(key) if isinstance(speeds,dict) else None
        writer.writerow(row)
    return Response(
        content=stream.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":'attachment; filename="monkeybot-farm-ledger.csv"'},
    )


@router.post("/api/farm-ledger/sync")
def sync_farm_ledger_to_swarm_hub():
    import os
    import urllib.request
    from urllib.parse import urlparse
    endpoint=os.getenv("SWARM_HUB_SYNC_URL","").strip()
    token=os.getenv("SWARM_HUB_SYNC_TOKEN","").strip()
    if not endpoint or not token:
        return {
            "synced":False,
            "reason":"Swarm Hub sync is not configured on this desktop host. Set SWARM_HUB_SYNC_URL and SWARM_HUB_SYNC_TOKEN first.",
        }
    parsed=urlparse(endpoint)
    if parsed.scheme!="https" or not parsed.hostname:
        raise HTTPException(422,"Swarm Hub sync endpoint must be HTTPS.")
    body=json.dumps(get_farm_ledger(),separators=(",",":")).encode("utf-8")
    request=urllib.request.Request(
        endpoint,data=body,method="POST",
        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"},
    )
    try:
        with urllib.request.urlopen(request,timeout=8) as response:
            status=int(response.status)
            if not 200<=status<300:
                raise HTTPException(502,"Swarm Hub rejected the ledger payload.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502,"Swarm Hub synchronization failed: "+str(exc)[:180]) from exc
    return {"synced":True,"entry_count":get_farm_ledger()["count"],"status_code":status}


@router.get("/api/logs")
def get_logs(
    instance_id:str|None=None,
    level:Literal['INFO','SUCCESS','WARN','ERROR']|None=None,
    limit:int=Query(default=100,ge=1,le=500),
):
    return get_execution_logs(instance_id=instance_id,level=level,limit=limit)


@router.delete("/api/logs")
def delete_logs():
    deleted=clear_execution_logs()
    return {"deleted":deleted,"remaining":0}


@router.post("/api/logs",status_code=201)
def post_instance_log(payload:ExecutionLogInput,request:Request):
    """Accept event telemetry only from the instance whose one-time token is presented."""
    auth=request.headers.get("authorization","")
    if not auth.startswith("Bearer "):
        raise HTTPException(401,"Instance bearer token required")
    supplied=hashlib.sha256(auth[7:].encode()).hexdigest()
    with connect() as db:
        instance=db.execute("SELECT id,heartbeat_token_hash FROM android_instances WHERE id=?",(payload.instance_id,)).fetchone()
    if not instance:
        raise HTTPException(404,"Android emulator instance not found")
    expected=instance["heartbeat_token_hash"]
    if not expected or not hmac.compare_digest(supplied,expected):
        raise HTTPException(401,"Missing or invalid instance bearer token")
    entry=record_execution_log(payload.instance_id,payload.routine,payload.level,payload.message)
    return entry


@router.get("/api/tasks")
def get_tasks(status:str|None=Query(default=None),nest_id:str|None=None,limit:int=Query(default=80,ge=1,le=200)):
    allowed={"queued","claimed","running","completed","failed","blocked","cancelled"}
    if status and status not in allowed: raise HTTPException(422,"Invalid task status")
    sql="""SELECT t.*,a.label AS nest_label FROM automation_tasks t
        LEFT JOIN accounts a ON a.account_reference=t.nest_id OR a.id=t.nest_id"""
    clauses=[]; values=[]
    if status: clauses.append("t.status=?"); values.append(status)
    if nest_id: clauses.append("t.nest_id=?"); values.append(nest_id)
    if clauses: sql+=" WHERE "+" AND ".join(clauses)
    sql+=" ORDER BY t.created_at DESC LIMIT ?"; values.append(limit)
    with connect() as db: rows=db.execute(sql,values).fetchall()
    result=[]
    for row in rows:
        item=dict(row)
        try: item["payload"]=json.loads(item.pop("payload_json") or "{}")
        except (ValueError,TypeError): item["payload"]={}
        result.append(item)
    return result

@router.post("/api/tasks/{task_id}/claim")
def claim_task(task_id:str,payload:ClaimInput):
    current=now_dt(); blocked=None; result=None
    with connect() as db:
        refresh_direct_pc_states(db)
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"]!="queued": raise HTTPException(409,"Task is not queued")
        due=parse_time(task["available_at"])
        if due and due>current: raise HTTPException(409,"Task is waiting for retry window")
        if task["instance_id"]!=payload.instance_id: raise HTTPException(409,"Task belongs to a different emulator instance")
        assigned=db.execute("SELECT status,bot_enabled FROM android_instances WHERE id=?",(payload.instance_id,)).fetchone()
        if not assigned or assigned["status"]!="online": raise HTTPException(409,"Assigned emulator is not online")
        if not assigned["bot_enabled"]: raise HTTPException(409,"Bot is stopped for this emulator slot.")
        network=db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",(payload.instance_id,)).fetchone()
        network_checked=parse_time(network["checked_at"]) if network else None
        network_age=(current-network_checked).total_seconds() if network_checked else None
        if not network or not network["connected"] or network_age is None or network_age < 0 or network_age > NETWORK_REPORT_MAX_AGE_SECONDS:
            raise HTTPException(409,"Network guard is not freshly verified healthy; slot tasks remain paused.")
        rule=db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=? AND routine_key=?",(task["nest_id"],task["routine_key"])).fetchone()
        if not rule or not rule["enabled"]: raise HTTPException(409,"Routine is disabled or missing")
        last=parse_time(rule["last_run_at"])
        if last and current<last+timedelta(hours=int(rule["cooldown_hours"])): raise HTTPException(409,"Routine cooldown has not elapsed")
        opts=dict(CATALOG[task["routine_key"]][2])
        try: opts.update(json.loads(rule["sub_options_json"] or "{}"))
        except (ValueError,TypeError): pass
        rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",(task["nest_id"],)).fetchone()
        if not rules_row:rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'").fetchone()
        try:execution_rules=safe_execution_rules(json.loads(rules_row["execution_rules_json"] or "{}")) if rules_row else safe_execution_rules({})
        except (ValueError,TypeError):execution_rules=safe_execution_rules({})
        reserve=execution_rules.get("stamina_ap_reserve",{})
        if reserve.get("enabled") and task["routine_key"] in {"hunt_predator","host_rally","join_rally"}:
            for field,minimum in (("stamina",int(reserve.get("min_stamina",30))),("ap",int(reserve.get("min_ap",20)))):
                value=payload.preflight.get(field)
                if isinstance(value,bool) or not isinstance(value,(int,float)):
                    blocked=f"Reserve Floor: verified {field.upper()} preflight is required before this stamina/AP routine can start."
                    break
                if float(value)<minimum:
                    blocked=f"Reserve Floor: {field.upper()} is {value}, below the configured minimum of {minimum}; routine paused."
                    break
        override=execution_rules.get("under_attack_override",{})
        preflight=payload.preflight or {}
        if override.get("enabled",True):
            if preflight.get("incoming_attack_border") is True or preflight.get("under_attack") is True:
                blocked="Emergency Override: incoming-attack preflight detected; outbound activity is paused."
            else:
                shield_minutes=preflight.get("peace_shield_minutes")
                if isinstance(shield_minutes,(int,float)) and not isinstance(shield_minutes,bool) and shield_minutes<=int(override.get("shield_threshold_minutes",15)):
                    blocked=f"Emergency Override: Peace Shield has {shield_minutes} minute(s) remaining; outbound activity is paused."
        if not blocked and task["routine_key"]=="gather_resources" and opts.get("collection_tile_guard",True):
            if not payload.target_tile_id or payload.target_tile_occupied is None: raise HTTPException(409,"Tile preflight requires tile ID and verified occupancy")
            if payload.target_tile_occupied: blocked="Occupied tile blocked by collection tile guard."
        if not blocked and task["routine_key"]=="dark_cavern" and opts.get("require_confirmation",True) and payload.preflight.get("operator_confirmed") is not True:
            blocked="Dark Cavern requires explicit operator confirmation before the task can be claimed."
        if not blocked and task["routine_key"]=="showdown_sweep" and opts.get("ocr_quest_preflight",True):
            p=payload.preflight; score=p.get("ocr_confidence")
            if p.get("quest_visible") is not True or p.get("sweep_available") is not True or isinstance(score,bool) or not isinstance(score,(int,float)) or float(score)<float(opts["minimum_ocr_confidence"]):
                blocked="Showdown OCR preflight did not verify quest visibility, sweep availability, and confidence."
        ts=current.isoformat()
        if blocked:
            if blocked.startswith("Emergency Override:"):
                db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",(ts,payload.instance_id))
                db.execute("""UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=?
                    WHERE instance_id=? AND status='queued' AND id<>?""",(blocked,ts,payload.instance_id,task_id))
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",(blocked,ts,task_id))
        else:
            lease=(current+timedelta(minutes=5)).isoformat()
            db.execute("UPDATE automation_tasks SET status='claimed',claimed_by=?,claimed_at=?,lease_expires_at=?,attempt_count=attempt_count+1,updated_at=? WHERE id=?",
                (payload.agent_id,ts,lease,ts,task_id))
            row=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
            result={**dict(row),"claim":payload.dict(),"payload":json.loads(row["payload_json"] or "{}")}
    if blocked:
        record_execution_log(task["instance_id"],CATALOG[task["routine_key"]][0],"WARN",blocked)
        raise HTTPException(409,blocked)
    record_execution_log(result["instance_id"],CATALOG[task["routine_key"]][0],"INFO",
        f"Routine started; task claimed by agent {payload.agent_id}.")
    return result

@router.post("/api/tasks/{task_id}/heartbeat")
def task_heartbeat(task_id:str,payload:AgentInput):
    current=now_dt(); lease=(current+timedelta(minutes=5)).isoformat(); error=None
    with connect() as db:
        refresh_direct_pc_states(db)
        task=db.execute("SELECT instance_id,status,claimed_by FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task or task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id:
            error="Task lease is missing or owned by another agent"
        else:
            bot=db.execute("SELECT bot_enabled FROM android_instances WHERE id=?",(task["instance_id"],)).fetchone()
            if not bot or not bot["bot_enabled"]:
                db.execute("""UPDATE automation_tasks SET status='blocked',last_error='Bot stopped by operator; task lease revoked.',
                    claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",(current.isoformat(),task_id))
                error="Bot stopped by operator; the task lease was revoked."
            else:
                network=db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",(task["instance_id"],)).fetchone()
                checked=parse_time(network["checked_at"]) if network else None
                age=(current-checked).total_seconds() if checked else None
                if not network or not network["connected"] or age is None or age < 0 or age > NETWORK_REPORT_MAX_AGE_SECONDS:
                    db.execute("""UPDATE automation_tasks SET status='blocked',last_error='Network guard is disconnected or stale; task lease revoked.',
                        claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",(current.isoformat(),task_id))
                    error="Network guard is disconnected or stale; the task lease was revoked."
                else:
                    db.execute("UPDATE automation_tasks SET lease_expires_at=?,updated_at=? WHERE id=?",
                        (lease,current.isoformat(),task_id))
    if error:
        if task:
            record_execution_log(task["instance_id"],"Task Heartbeat","WARN",error)
        raise HTTPException(409,error)
    return {"task_id":task_id,"lease_expires_at":lease}

@router.post("/api/tasks/{task_id}/complete")
def task_complete(task_id:str,payload:CompleteInput):
    ts=stamp()
    with connect() as db:
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id: raise HTTPException(409,"Only lease owner can complete this task")
        db.execute("UPDATE automation_tasks SET status='completed',completed_at=?,updated_at=?,lease_expires_at=NULL,payload_json=? WHERE id=?",
            (ts,ts,json.dumps({"source":"routine_scheduler","result":payload.result}),task_id))
        db.execute("UPDATE nest_routine_profiles SET last_run_at=?,last_status='completed',updated_at=? WHERE nest_id=? AND routine_key=?",
            (ts,ts,task["nest_id"],task["routine_key"]))
        updated=dict(db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone())
    record_execution_log(task["instance_id"],CATALOG[task["routine_key"]][0],"SUCCESS",
        "Routine finished successfully and the task was marked completed.")
    return updated

@router.post("/api/tasks/{task_id}/fail")
def task_fail(task_id:str,payload:FailInput):
    ts=now_dt()
    with connect() as db:
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id: raise HTTPException(409,"Only lease owner can fail this task")
        terminal=int(task["attempt_count"])>=int(task["max_attempts"])
        retry=(ts+timedelta(seconds=min(900,30*2**max(0,int(task["attempt_count"])-1)))).isoformat()
        db.execute("UPDATE automation_tasks SET status=?,last_error=?,available_at=?,updated_at=?,claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL WHERE id=?",
            ("failed" if terminal else "queued",payload.error,retry,ts.isoformat(),task_id))
        updated=dict(db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone())
    record_execution_log(task["instance_id"],CATALOG[task["routine_key"]][0],"ERROR",
        f"Routine failed ({'terminal failure' if terminal else 'retry queued'}): {payload.error}")
    return updated

@router.post("/api/instances/{instance_id}/network-health")
def post_network_health(instance_id:str,payload:NetworkHealth,request:Request):
    auth=request.headers.get('authorization','')
    if not auth.startswith('Bearer '): raise HTTPException(401,'Instance bearer token required')
    supplied=hashlib.sha256(auth[7:].encode()).hexdigest(); ts=now_dt()
    checked=ts.isoformat()
    with connect() as db:
        instance=db.execute('SELECT name,heartbeat_token_hash FROM android_instances WHERE id=?',(instance_id,)).fetchone()
        if not instance: raise HTTPException(404,'Instance not found')
        if not instance['heartbeat_token_hash'] or not hmac.compare_digest(supplied,instance['heartbeat_token_hash']):
            raise HTTPException(401,'Invalid instance bearer token')
        previous=db.execute('SELECT connected FROM network_guard_states WHERE instance_id=?',(instance_id,)).fetchone()
        db.execute('''INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET connected=excluded.connected,
            details=excluded.details,checked_at=excluded.checked_at,updated_at=excluded.updated_at''',
            (instance_id,int(payload.connected),payload.details,checked,stamp()))
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',(checked,stamp(),instance_id))
        if not payload.connected:
            db.execute("""UPDATE automation_tasks SET status='blocked',last_error='Network guard disconnected; task lease revoked.',
                claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
                WHERE instance_id=? AND status IN ('claimed','running')""",(checked,instance_id))
    newly_paused=not payload.connected and (not previous or bool(previous['connected']))
    delivery=None
    if newly_paused:
        delivery=send_discord_alert('network_guard_paused',instance_name=instance['name'],details=payload.details or 'The slot reported that its network connection is down. Task claims are paused.')
    return {"instance_id":instance_id,"connected":payload.connected,"status":"healthy" if payload.connected else "paused",
        "task_execution_paused":not payload.connected,"task_execution":"eligible" if payload.connected else "paused",
        "checked_at":checked,"alert":delivery}

@router.get("/api/network/status")
def network_status():
    with connect() as db:
        host_network=refresh_direct_pc_states(db)
        rows=db.execute('''SELECT i.id,i.name,i.host_id,i.status AS instance_status,n.connected,n.details,n.checked_at
            FROM android_instances i LEFT JOIN network_guard_states n ON n.instance_id=i.id ORDER BY i.name''').fetchall()
    slots=[]
    for row in rows:
        data=dict(row); connected=None if data['connected'] is None else bool(data['connected'])
        checked=parse_time(data.get("checked_at")); age=(now_dt()-checked).total_seconds() if checked else None
        stale=age is None or age < 0 or age > NETWORK_REPORT_MAX_AGE_SECONDS
        effective="unknown" if connected is None or stale else ("healthy" if connected else "paused")
        data.update({"connected":connected,"report_age_seconds":int(age) if age is not None and age >= 0 else None,
            "report_stale":stale,"guard_status":effective,"task_execution_paused":effective != "healthy"})
        slots.append(data)
    return {"slots":slots,"host_network":host_network,"summary":{"total":len(slots),"healthy":sum(s["guard_status"]=="healthy" for s in slots),
        "paused":sum(s["guard_status"]=="paused" for s in slots),"unverified":sum(s["guard_status"]=="unknown" for s in slots)}}

@router.post("/api/hosts/{host_id}/alerts")
def host_alert(host_id:str,payload:HostAlert,request:Request):
    with connect() as db:
        verify_host(db,host_id,request)
        host=db.execute('SELECT name FROM compute_hosts WHERE id=?',(host_id,)).fetchone()
        instance=None
        if payload.instance_id:
            instance=db.execute('SELECT name,host_id FROM android_instances WHERE id=?',(payload.instance_id,)).fetchone()
            if not instance or instance['host_id']!=host_id: raise HTTPException(404,'Instance is not attached to this host')
    title='Shield (Auto-Bubble) Failed' if payload.event_type=='shield_auto_bubble_failed' else 'Emulator Slot Crash'
    delivery=send_discord_alert(payload.event_type,host_name=host['name'],instance_name=instance['name'] if instance else None,details=payload.details or '')
    return {"accepted":True,"event_type":payload.event_type,"delivery":delivery}

@router.post("/api/alerts/test")
def test_discord_alert():
    delivery=send_discord_alert('test_alert',details='Test alert from the Swarm Command Monkey Bot console.')
    return {"accepted":True,"delivery":delivery}

@router.get("/api/host/capacity")
def get_capacity():
    with connect() as db:
        rows=db.execute("""SELECT h.id,h.name,h.status,h.capacity_slots,h.active_guests,
            m.cpu_percent,m.ram_total_mb,m.ram_used_mb,m.active_ldplayer_slots,m.max_ldplayer_slots,
            m.active_avd_slots,m.max_avd_slots,m.recorded_at FROM compute_hosts h
            LEFT JOIN host_metrics m ON m.host_id=h.id ORDER BY h.name""").fetchall()
    hosts=[dict(r) for r in rows]
    cpu=[r["cpu_percent"] for r in hosts if r["cpu_percent"] is not None]
    return {"hosts":hosts,"summary":{"host_count":len(hosts),"cpu_percent_avg":round(sum(cpu)/len(cpu),1) if cpu else None,
        "active_slots":sum(r["active_guests"] or 0 for r in hosts),"max_slots":sum(r["capacity_slots"] or 0 for r in hosts),
        "active_ldplayer_slots":sum(r["active_ldplayer_slots"] or 0 for r in hosts),
        "max_ldplayer_slots":sum(r["max_ldplayer_slots"] or 0 for r in hosts),
        "active_avd_slots":sum(r["active_avd_slots"] or 0 for r in hosts),
        "max_avd_slots":sum(r["max_avd_slots"] or 0 for r in hosts)}}

def verify_host(db,host_id,request):
    auth=request.headers.get("authorization","")
    if not auth.startswith("Bearer "): raise HTTPException(401,"Host bearer token required")
    row=db.execute("SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?",(host_id,)).fetchone()
    if not row: raise HTTPException(404,"Host not found")
    supplied=hashlib.sha256(auth[7:].encode()).hexdigest()
    if not row["heartbeat_token_hash"] or not hmac.compare_digest(supplied,row["heartbeat_token_hash"]): raise HTTPException(401,"Invalid host bearer token")

@router.post("/api/hosts/{host_id}/metrics")
def post_metrics(host_id:str,payload:HostMetrics,request:Request):
    if payload.ram_total_mb is not None and payload.ram_used_mb is not None and payload.ram_used_mb>payload.ram_total_mb: raise HTTPException(422,"RAM used cannot exceed total")
    if payload.active_ldplayer_slots>payload.max_ldplayer_slots or payload.active_avd_slots>payload.max_avd_slots: raise HTTPException(422,"Active emulator slots cannot exceed maximum")
    ts=stamp()
    with connect() as db:
        verify_host(db,host_id,request)
        db.execute("""INSERT INTO host_metrics(host_id,cpu_percent,ram_total_mb,ram_used_mb,active_ldplayer_slots,max_ldplayer_slots,active_avd_slots,max_avd_slots,recorded_at)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(host_id) DO UPDATE SET cpu_percent=excluded.cpu_percent,
            ram_total_mb=excluded.ram_total_mb,ram_used_mb=excluded.ram_used_mb,
            active_ldplayer_slots=excluded.active_ldplayer_slots,max_ldplayer_slots=excluded.max_ldplayer_slots,
            active_avd_slots=excluded.active_avd_slots,max_avd_slots=excluded.max_avd_slots,recorded_at=excluded.recorded_at""",
            (host_id,payload.cpu_percent,payload.ram_total_mb,payload.ram_used_mb,payload.active_ldplayer_slots,payload.max_ldplayer_slots,
             payload.active_avd_slots,payload.max_avd_slots,ts))
        db.execute("UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=? WHERE id=?",(ts,ts,host_id))
    return {"host_id":host_id,"recorded_at":ts,"status":"accepted"}

@router.post("/api/instances/{instance_id}/screen")
def post_screen(instance_id:str,payload:ScreenFrame,request:Request):
    if payload.mime_type not in ("image/jpeg","image/webp"): raise HTTPException(415,"Only JPEG and WebP thumbnails are accepted")
    try: frame=base64.b64decode(payload.frame_base64,validate=True)
    except (binascii.Error,ValueError) as exc: raise HTTPException(422,"Invalid frame_base64") from exc
    if not frame or len(frame)>512*1024: raise HTTPException(413,"Frame must be at most 512 KiB")
    valid=frame.startswith(b"\xff\xd8\xff") if payload.mime_type=="image/jpeg" else len(frame)>=12 and frame[:4]==b"RIFF" and frame[8:12]==b"WEBP"
    if not valid: raise HTTPException(415,"Frame signature does not match MIME type")
    auth=request.headers.get("authorization","")
    if not auth.startswith("Bearer "): raise HTTPException(401,"Instance bearer token required")
    token_hash=hashlib.sha256(auth[7:].encode()).hexdigest(); ts=payload.captured_at or stamp()
    with connect() as db:
        inst=db.execute("SELECT heartbeat_token_hash FROM android_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst: raise HTTPException(404,"Instance not found")
        if not inst["heartbeat_token_hash"] or not hmac.compare_digest(token_hash,inst["heartbeat_token_hash"]): raise HTTPException(401,"Invalid instance bearer token")
        db.execute("""INSERT INTO instance_screen_frames(instance_id,frame,mime_type,screen_state,width,height,captured_at,recognized_at)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET frame=excluded.frame,mime_type=excluded.mime_type,
            screen_state=excluded.screen_state,width=excluded.width,height=excluded.height,captured_at=excluded.captured_at,recognized_at=excluded.recognized_at""",
            (instance_id,frame,payload.mime_type,payload.screen_state,payload.width,payload.height,ts,payload.recognized_at))
        db.execute("UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?",(ts,stamp(),instance_id))
    return {"instance_id":instance_id,"captured_at":ts,"screen_state":payload.screen_state}

def _fast_screen_jpeg(frame:bytes)->tuple[bytes,int,int]:
    from io import BytesIO
    from PIL import Image
    try:
        with Image.open(BytesIO(frame)) as opened:
            opened.load();image=opened.convert("RGB");width,height=image.size
            if width>640:image=image.resize((640,max(1,round(height*640/width))),Image.Resampling.LANCZOS)
            width,height=image.size;buffer=BytesIO();image.save(buffer,format="JPEG",quality=72,optimize=True)
            return buffer.getvalue(),width,height
    except Exception as exc:
        raise HTTPException(502,"Live screen frame could not be converted to a fast JPEG preview") from exc

def _preview_paused_jpeg()->tuple[bytes,int,int]:
    """Placeholder shown while preview capture is paused for a routine."""
    from io import BytesIO
    from PIL import Image,ImageDraw
    image=Image.new("RGB",(640,360),(16,20,28));draw=ImageDraw.Draw(image)
    draw.text((32,150),"Routine running",fill=(240,240,240))
    draw.text((32,180),"Live preview paused so routine captures go first.",fill=(180,190,205))
    buffer=BytesIO();image.save(buffer,format="JPEG",quality=80)
    return buffer.getvalue(),640,360

@router.get("/api/instances/{instance_id}/screen")
def get_screen(instance_id:str,mode:Literal["fast","full"]=Query(default="full")):
    """Return a low-bandwidth JPEG preview or the full stored/captured frame.

    Preview pause priority (Beard live 2027-01-02): while a routine is
    claimed/running on this slot, preview never captures on its serial.
    The last stored frame (or a labelled placeholder) stays on screen
    so routine captures never queue behind the 400ms preview refresh.
    """
    with connect() as db:
        row=db.execute("""SELECT i.id,i.name,i.emulator_engine,i.emulator_index,i.adb_port,
                i.endpoint,i.console_path,i.emulator_state,f.frame,f.mime_type,f.screen_state,
                f.width,f.height,f.captured_at,f.recognized_at
            FROM android_instances i
            LEFT JOIN instance_screen_frames f ON f.instance_id=i.id
            WHERE i.id=?""",(instance_id,)).fetchone()
        active=None
        if row:
            try:
                active=db.execute("""SELECT routine_key FROM automation_tasks
                    WHERE instance_id=? AND status IN ('claimed','running')
                    ORDER BY updated_at DESC LIMIT 1""",(instance_id,)).fetchone()
            except Exception:
                active=None
    if not row:
        raise HTTPException(404,"Android emulator instance not found")
    if active is not None:
        if row["frame"] is not None:
            frame=bytes(row["frame"]);mime_type=row["mime_type"];width=row["width"];height=row["height"]
            if mode=="fast":frame,width,height=_fast_screen_jpeg(frame);mime_type="image/jpeg"
        else:
            frame,width,height=_preview_paused_jpeg();mime_type="image/jpeg"
        return {"instance_id":instance_id,"instance_name":row["name"],"mime_type":mime_type,
            "screen_state":"routine_running_preview_paused","width":width,"height":height,
            "captured_at":row["captured_at"],"recognized_at":row["recognized_at"],
            "preview_paused":True,"active_routine_key":active["routine_key"],
            "frame_base64":base64.b64encode(frame).decode("ascii")}
    if row["frame"] is not None:
        frame=bytes(row["frame"]);mime_type=row["mime_type"];width=row["width"];height=row["height"]
        if mode=="fast":frame,width,height=_fast_screen_jpeg(frame);mime_type="image/jpeg"
        return {"instance_id":instance_id,"instance_name":row["name"],"mime_type":mime_type,
            "screen_state":row["screen_state"],"width":width,"height":height,
            "captured_at":row["captured_at"],"recognized_at":row["recognized_at"],
            "frame_base64":base64.b64encode(frame).decode("ascii")}
    if row["emulator_engine"]!="LDPlayer" or row["emulator_index"] is None or not row["console_path"]:
        raise HTTPException(404,"No screen frame has been reported by this agent")
    if row["emulator_state"]!="running":
        raise HTTPException(409,"Launch this emulator and wait until it is running before requesting a screen frame.")
    try:
        adb_path=find_adb_for_console(row["console_path"])
        adb_serial=resolve_ldplayer_adb_serial(
            row["console_path"],int(row["emulator_index"]),adb_path=adb_path,
            known_serial=row["endpoint"],timeout=2,
        )
        frame,width,height=capture_ldplayer_screen(adb_path,adb_serial,priority="preview")
        adb_port=_adb_port_from_serial(adb_serial)
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET endpoint=?,adb_port=?,updated_at=? WHERE id=?",
                (adb_serial,adb_port,stamp(),instance_id),
            )
    except FileNotFoundError as exc:
        raise HTTPException(409,str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504,str(exc)) from exc
    except (RuntimeError,ValueError) as exc:
        raise HTTPException(502,str(exc)) from exc
    if mode=="fast":frame,width,height=_fast_screen_jpeg(frame)
    return {"instance_id":instance_id,"instance_name":row["name"],"name":row["name"],
        "mime_type":"image/jpeg","screen_state":"running","width":width,"height":height,
        "captured_at":stamp(),"recognized_at":None,
        "frame_base64":base64.b64encode(frame).decode("ascii")}
