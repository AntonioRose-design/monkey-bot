import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.commander_intent import (
    GOAL_PRESETS,
    build_execution_plan,
    intent_priority_order,
)


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows or [])

    def fetchone(self):
        return self.rows[0] if self.rows else None


class PlannerDB:
    def __init__(self, stamina="Stamina 150/200", food=250000, events=None, guardian_food_floor=0):
        self.events = events or []
        self.guardian_food_floor = guardian_food_floor
        self.profiles = [
            {"routine_key": "daily_login_rewards", "enabled": 1, "sub_options_json": "{}",
             "cooldown_hours": 0, "last_run_at": None},
            {"routine_key": "building_upgrading", "enabled": 1, "sub_options_json": "{}",
             "cooldown_hours": 0, "last_run_at": None},
            {"routine_key": "hunt_predator", "enabled": 1, "sub_options_json": "{}",
             "cooldown_hours": 0, "last_run_at": None},
            {"routine_key": "event_center_sweep", "enabled": 1, "sub_options_json": "{}",
             "cooldown_hours": 0, "last_run_at": None},
        ]
        self.ledger = {
            "food": food, "leaf": 250000, "water": 250000, "fungus": 250000,
            "raw_ocr": stamina, "captured_at": datetime.now(timezone.utc).isoformat(),
        }

    def execute(self, sql, params=()):
        if "FROM nest_routine_profiles" in sql:
            return Cursor(self.profiles)
        if "FROM nest_execution_rules" in sql:
            if self.guardian_food_floor:
                return Cursor([{"execution_rules_json": json.dumps({
                    "resource_guardian": {"enabled": True, "min_food": self.guardian_food_floor}
                })}])
            return Cursor([])
        if "FROM nest_ledger" in sql:
            return Cursor([self.ledger])
        if "FROM event_intelligence_state" in sql:
            return Cursor(self.events)
        raise AssertionError("Unexpected planner query: " + sql)


class CommanderIntentTests(unittest.TestCase):
    def test_all_requested_goals_are_available(self):
        labels = {item["label"] for item in GOAL_PRESETS.values()}
        self.assertIn("Complete All Daily Objectives", labels)
        self.assertIn("Maximize Colony Action Phase", labels)
        self.assertIn("Keep 100+ Stamina Reserve", labels)
        self.assertIn("Finish Eligible Research", labels)
        self.assertIn("Prioritize Building Upgrades", labels)
        self.assertIn("Complete Active Event Objectives Before Reset", labels)
        self.assertIn("Preserve Resource Reserve", labels)

    def test_goal_order_prioritizes_goal_without_enabling_disabled_routines(self):
        order = intent_priority_order("daily_objectives", ["building_upgrading", "daily_login_rewards"])
        self.assertLess(order.index("daily_login_rewards"), order.index("building_upgrading"))
        self.assertEqual(len(order), len(set(order)))

    def test_explainable_plan_uses_goal_order_and_serial_screen_access(self):
        db = PlannerDB()
        with patch("app.commander_intent.routine_order_for_profile",
                   return_value=["building_upgrading", "daily_login_rewards", "hunt_predator", "event_center_sweep"]):
            plan = build_execution_plan(db, "slot-1", "nest-1", "daily_objectives")
        keys = [item["routine_key"] for item in plan["runnable"]]
        self.assertLess(keys.index("daily_login_rewards"), keys.index("building_upgrading"))
        self.assertTrue(all(item["screen_lock"] == "exclusive" for item in plan["runnable"]))
        self.assertEqual([item["step"] for item in plan["runnable"]],
                         list(range(1, len(plan["runnable"]) + 1)))
        self.assertIn("Running ", plan["preview_text"])
        self.assertIn("Skipping ", plan["preview_text"])

    def test_stamina_goal_fails_closed_below_post_action_100_reserve(self):
        db = PlannerDB(stamina="Stamina 129/200")
        with patch("app.commander_intent.routine_order_for_profile",
                   return_value=["hunt_predator", "daily_login_rewards", "event_center_sweep", "building_upgrading"]):
            plan = build_execution_plan(db, "slot-1", "nest-1", "stamina_reserve")
        skipped = {item["routine_key"]: item["reason"] for item in plan["skipped"]}
        self.assertIn("hunt_predator", skipped)
        self.assertIn("below 100", skipped["hunt_predator"])
        self.assertNotIn("daily_login_rewards", skipped)

    def test_event_reset_under_four_hours_boosts_feasible_event_sweep(self):
        reset_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        db = PlannerDB(events=[{
            "event_name": "Bug Flipper", "status": "In Progress",
            "reset_at": reset_at, "enabled": 1, "reason": "Stage available",
        }])
        with patch("app.commander_intent.routine_order_for_profile",
                   return_value=["daily_login_rewards", "building_upgrading", "event_center_sweep"]):
            plan = build_execution_plan(db, "slot-1", "nest-1", "manual")
        self.assertTrue(plan["event_reset_urgent"])
        self.assertEqual(plan["runnable"][0]["routine_key"], "event_center_sweep")
        self.assertIn("reset", plan["runnable"][0]["reason"].lower())

    def test_resource_reserve_goal_blocks_spending_when_observed_balance_is_below_floor(self):
        db = PlannerDB(food=90000)
        with patch("app.commander_intent.routine_order_for_profile",
                   return_value=["building_upgrading", "daily_login_rewards", "event_center_sweep"]):
            plan = build_execution_plan(db, "slot-1", "nest-1", "resource_reserve")
        skipped = {item["routine_key"]: item["reason"] for item in plan["skipped"]}
        self.assertIn("building_upgrading", skipped)
        self.assertIn("Food", skipped["building_upgrading"])

    def test_resource_guardian_floor_is_preflighted_for_all_goals(self):
        db = PlannerDB(food=90000, guardian_food_floor=100000)
        with patch("app.commander_intent.routine_order_for_profile",
                   return_value=["building_upgrading", "daily_login_rewards", "event_center_sweep"]):
            plan = build_execution_plan(db, "slot-1", "nest-1", "daily_objectives")
        skipped = {item["routine_key"]: item["reason"] for item in plan["skipped"]}
        self.assertIn("building_upgrading", skipped)
        self.assertIn("Resource Guardian", skipped["building_upgrading"])
        self.assertEqual(plan["resources"]["food"], 90000)
        self.assertEqual(plan["resource_reserve_floors"]["food"], 100000)


if __name__ == "__main__":
    unittest.main()
