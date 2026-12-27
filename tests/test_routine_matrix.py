import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app


EXPECTED_ROUTINES = {
    "mail", "alliance_support", "auto_shield_defense",
    "scan_characters", "switch_characters", "daily_login_rewards", "base_rewards", "quest_rewards", "alliance_tasks",
    "building_upgrading", "research", "talents", "shield", "hatch_special_ants",
    "train_ants", "heal_wounded", "daisy", "snail", "peanut", "pheromone",
    "gather_resources", "collect_resources", "mantis_gathering", "hunt_predator",
    "host_rally", "join_rally", "adventure", "arena", "rank_rewards",
    "showdown_sweep", "dark_cavern", "in_game_quiz", "daily_quest",
    "mechanical_workshop", "insect_farm", "evolution_cave_legacy",
    "evolution_cave_odyssey", "honey_jar", "merchant", "resource_output_boost",
    "commander_info", "specialized_ant", "gift_center", "vip_points",
    "alliance_hub", "alliance_shop", "event_center_sweep", "supply_caravan",
    "beast_den",
}


class RoutineMatrixUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous = {
            key: os.environ.get(key)
            for key in ("MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN", "MONKEY_BOT_AUTOMATION_SCHEDULER")
        }
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "routine-matrix.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "routine-matrix-test-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        self.context = TestClient(app, headers={
            "Authorization": "Bearer routine-matrix-test-token",
        })
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def create_online_ldplayer(self, fresh_network=True, emulator_state="running"):
        response = self.client.post("/api/instances", json={"name": "Matrix Test LDPlayer"})
        self.assertEqual(response.status_code, 201, response.text)
        instance_id = response.json()["id"]
        online = self.client.patch(
            "/api/instances/" + instance_id + "/status",
            json={"status": "online"},
        )
        self.assertEqual(online.status_code, 200, online.text)
        checked_at = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute("""UPDATE android_instances
                SET emulator_engine='LDPlayer',emulator_index=7,
                    console_path='C:/LDPlayer/ldconsole.exe',emulator_state=?
                WHERE id=?""", (emulator_state, instance_id))
            if fresh_network:
                db.execute("""INSERT INTO network_guard_states
                    (instance_id,connected,details,checked_at,updated_at)
                    VALUES(?,1,'Unit test network check',?,?)
                    ON CONFLICT(instance_id) DO UPDATE SET
                      connected=1,details=excluded.details,
                      checked_at=excluded.checked_at,updated_at=excluded.updated_at""",
                    (instance_id, checked_at, checked_at))
        return instance_id

    def test_matrix_exposes_all_44_catalog_routines_and_bazaar_configuration(self):
        instance_id = self.create_online_ldplayer()
        response = self.client.get("/api/instances/" + instance_id + "/routines")
        self.assertEqual(response.status_code, 200, response.text)
        profile = response.json()
        self.assertEqual(profile["routine_count"], 49)
        self.assertEqual({item["routine_key"] for item in profile["routines"]}, EXPECTED_ROUTINES)

        bazaar = next(item for item in profile["routines"] if item["routine_key"] == "supply_caravan")
        self.assertEqual(bazaar["label"], "Bazaar — Resource Transport Caravan (set Main Nest first)")
        self.assertEqual(bazaar["sub_options"]["target_main_nest_name"], "")
        self.assertEqual(bazaar["sub_options"]["target_main_nest_coords"], "")
        self.assertTrue(bazaar["sub_options"]["auto_read_bazaar_transport_terms"])
        self.assertTrue(bazaar["sub_options"]["require_idle_march_queue"])
        self.assertTrue(bazaar["sub_options"]["strict_zero_diamond_spend"])
        for resource in ("food", "leaf", "water", "fungus"):
            self.assertIn("keep_" + resource, bazaar["sub_options"])

        building = next(item for item in profile["routines"] if item["routine_key"] == "building_upgrading")
        self.assertEqual(len(building["sub_options"]["building_priority"]), 36)
        self.assertIn("Odyssey", building["sub_options"]["building_priority"])

    def test_scan_characters_is_a_first_class_account_and_fleet_routine(self):
        instance_id = self.create_online_ldplayer()
        response = self.client.get("/api/instances/" + instance_id + "/routines")
        self.assertEqual(response.status_code, 200, response.text)
        routine = next(item for item in response.json()["routines"]
                       if item["routine_key"] == "scan_characters")
        self.assertEqual(routine["label"], "Scan Characters")
        self.assertEqual(routine["group"], "Account & Fleet")
        self.assertEqual(routine["cooldown_hours"], 24)
        self.assertNotIn("scan_all_characters", routine["sub_options"])  # retired dead option

    def test_pheromone_exposes_only_explicit_controls_and_migrates_legacy_placeholders(self):
        from fastapi import HTTPException
        from app.automation import safe_options

        options = safe_options("pheromone", {
            "claim_free_rewards_only": False,
            "respect_daily_cap": False,
        })
        self.assertTrue(options["sweep_purple_blue_event_pins"])
        self.assertTrue(options["complete_combat_tent_flag_encounters"])
        self.assertTrue(options["respect_stamina_reserve_floor"])
        self.assertTrue(options["block_diamond_spend"])
        self.assertNotIn("claim_free_rewards_only", options)
        self.assertNotIn("respect_daily_cap", options)
        with self.assertRaises(HTTPException):
            safe_options("pheromone", {"block_diamond_spend": False})

    def test_research_queue_limit_defaults_to_one_and_allows_second_unlocked_slot(self):
        from fastapi import HTTPException
        from app.automation import safe_options

        self.assertEqual(safe_options("research", {})["max_research_queues"], 1)
        self.assertEqual(safe_options("research", {"max_research_queues": 2})["max_research_queues"], 2)
        for invalid in (0, 3, True, "2"):
            with self.subTest(value=invalid):
                with self.assertRaises(HTTPException):
                    safe_options("research", {"max_research_queues": invalid})
        with self.assertRaises(HTTPException):
            safe_options("research", {"avoid_premium_speedups": False})

    def test_odyssey_is_a_standalone_routine_and_legacy_keeps_its_evolution_cave_label(self):
        from app.automation import CATALOG, BUILDING_UPGRADE_TARGETS

        self.assertEqual(CATALOG["evolution_cave_legacy"][0], "Evolution Cave — Legacy")
        self.assertEqual(CATALOG["evolution_cave_odyssey"][0], "Odyssey")
        self.assertEqual(len(BUILDING_UPGRADE_TARGETS), 36)
        self.assertIn("Odyssey", BUILDING_UPGRADE_TARGETS)
        self.assertIn("Evolution Cave", BUILDING_UPGRADE_TARGETS)

    def test_bazaar_reserve_floors_reject_negative_and_out_of_range_values(self):
        from fastapi import HTTPException
        from app.automation import safe_options

        self.assertEqual(safe_options("supply_caravan", {"keep_food": 0})["keep_food"], 0)
        self.assertEqual(
            safe_options("supply_caravan", {"keep_fungus": 1_000_000_000_000})["keep_fungus"],
            1_000_000_000_000,
        )
        for invalid in (-1, 1_000_000_000_001, True, "100"):
            with self.subTest(value=invalid):
                with self.assertRaises(HTTPException):
                    safe_options("supply_caravan", {"keep_food": invalid})

    def test_run_now_queues_only_selected_routine_and_persists_execution_result(self):
        instance_id = self.create_online_ldplayer()
        # Active runtime with a queued task: a second manual Run Now queues
        # FIFO behind the first (queued_behind_running_routine) instead of
        # being rejected with the old pinned 409.
        with patch("app.runtime_worker.run_direct_routine_once", return_value={
            "instance_id": instance_id, "active": True, "mode": "agent_queue", "queued": True,
        }) as runner:
            response = self.client.post(
                "/api/routines/daisy/run-now",
                json={"instance_id": instance_id},
            )
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["routine_key"], "daisy")
            self.assertEqual(body["status"], "queued")
            self.assertFalse(body["execution_started"])
            self.assertEqual(body["failure_code"], "queued_waiting_dispatch")
            self.assertEqual(body["runtime_mode"], "agent_queue")

            queued_second = self.client.post(
                "/api/routines/beast_den/run-now",
                json={"instance_id": instance_id},
            )
            self.assertEqual(queued_second.status_code, 200, queued_second.text)
            second_body = queued_second.json()
            self.assertEqual(second_body["routine_key"], "beast_den")
            self.assertEqual(second_body["status"], "queued")
            self.assertFalse(second_body["execution_started"])
            self.assertEqual(
                second_body["failure_code"], "queued_behind_running_routine")
            self.assertIn(
                "[queued_behind_running_routine]", second_body["message"])
            self.assertNotEqual(second_body["task_id"], body["task_id"])
            self.assertEqual(
                [call.args for call in runner.call_args_list],
                [(instance_id, body["task_id"]),
                 (instance_id, second_body["task_id"])],
            )

        with connect() as db:
            tasks = db.execute("""SELECT id,routine_key,status,payload_json
                FROM automation_tasks WHERE instance_id=?
                ORDER BY created_at, rowid""", (instance_id,)).fetchall()
            self.assertEqual(len(tasks), 2)
            self.assertEqual(
                [task["routine_key"] for task in tasks], ["daisy", "beast_den"])
            self.assertEqual(
                [task["id"] for task in tasks],
                [body["task_id"], second_body["task_id"]])
            self.assertEqual(
                [task["status"] for task in tasks], ["queued", "queued"])
            for task in tasks:
                self.assertEqual(
                    json.loads(task["payload_json"])["source"], "matrix_run_now")

        # A manual test is allowed to claim its one task even when the ordinary
        # routine toggle and Start Bot are off; live network checks still apply.
        from app.runtime_worker import _claim_direct_task, _finish_direct_task

        context = _claim_direct_task(body["task_id"], "routine-matrix-test-agent")
        self.assertIsNotNone(context)
        self.assertFalse(context["instance"]["bot_enabled"])
        _finish_direct_task(body["task_id"], context, {"verified": True, "reason": "Test completed."})

        status_response = self.client.get(
            "/api/instances/" + instance_id + "/routine-status",
        )
        self.assertEqual(status_response.status_code, 200, status_response.text)
        status = status_response.json()["statuses"]["daisy"]
        self.assertEqual(status["status"], "completed")
        self.assertEqual(status["message"], "Test completed.")
        self.assertIsNotNone(status["finished_at"])
        self.assertIsNotNone(status["cooldown_until"])

    def test_run_now_requires_emulator_state_running(self):
        instance_id = self.create_online_ldplayer(emulator_state="stopped")
        response = self.client.post(
            "/api/routines/beast_den/run-now",
            json={"instance_id": instance_id},
        )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("state is running", response.json()["detail"])

    def test_run_now_requires_fresh_network_guard(self):
        instance_id = self.create_online_ldplayer(fresh_network=False)
        response = self.client.post(
            "/api/routines/beast_den/run-now",
            json={"instance_id": instance_id},
        )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("Network Guard", response.json()["detail"])

    def test_blocked_run_now_result_persists_needs_teach_diagnostic(self):
        instance_id = self.create_online_ldplayer()
        with patch("app.runtime_worker.run_direct_routine_once", return_value={
            "instance_id": instance_id, "active": False, "mode": "agent_queue", "queued": True,
        }):
            response = self.client.post(
                "/api/routines/daisy/run-now",
                json={"instance_id": instance_id},
            )
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["task_id"]

        from app.runtime_worker import _block_direct_task, _claim_direct_task

        context = _claim_direct_task(task_id, "routine-matrix-test-agent")
        self.assertIsNotNone(context)
        _block_direct_task(task_id, "Button Not Found: Collect button region was not visible.", apply_cooldown=False)

        status_response = self.client.get(
            "/api/instances/" + instance_id + "/routine-status",
        )
        self.assertEqual(status_response.status_code, 200, status_response.text)
        status = status_response.json()["statuses"]["daisy"]
        self.assertEqual(status["status"], "blocked")
        self.assertIn("Button Not Found", status["message"])

    def test_whats_new_mentions_bazaar_beast_den_and_matrix_testing(self):
        notes = json.loads(
            (Path(__file__).resolve().parents[1] / "data" / "release_notes.json").read_text(encoding="utf-8")
        )
        titles = {card["title"] for card in notes["cards"]}
        self.assertIn("Bazaar Supply Caravan & Commander Gear Auto-Switcher", titles)
        self.assertIn("Beast Den — Pets, Quests, Assist Records & Free Contain", titles)
        self.assertIn("Run Now ▶ Single-Routine Testing", titles)
        self.assertIn("Per-Instance Live Routine Status Pills", titles)
        bazaar = next(card for card in notes["cards"] if card["category"] == "COLONY LOGISTICS")
        self.assertIn("Bazaar — Resource Transport Caravan", bazaar["description"])

    def test_matrix_markup_has_search_run_now_and_live_status_controls(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(
            encoding="utf-8",
        )
        self.assertIn('id="routineSearch"', html)
        self.assertIn("Filter / Search Routines...", html)
        self.assertIn("data-run-now", html)
        self.assertIn("Run Now ▶", html)
        self.assertIn("data-routine-status", html)
        self.assertIn("refreshRoutineStatuses()", html)
        self.assertIn("Button Not Found — Use Teach Mode", html)
        self.assertIn("Max Research Queues", html)
        self.assertIn("Sweep Purple & Blue Event Pins", html)
        self.assertIn("Complete Combat, Tent & Flag Encounters", html)
        self.assertIn("Respect Stamina Reserve Floor", html)
        self.assertIn("Select from all 36 nest buildings", html)


if __name__ == "__main__":
    unittest.main()
