import base64
import os
import tempfile
import unittest
import json
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
from app.runtime_worker import enqueue_due_tasks
from app.database import connect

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
        token=self.client.post("/api/instances/"+inst["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        report=self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+token},json={"connected":True})
        self.assertEqual(report.status_code,200)
        inst["heartbeat_token"]=token
        return inst
    def set_rule(self,key,opts=None,cooldown=12):
        return self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"routines":[{"routine_key":key,"enabled":True,"cooldown_hours":cooldown,"sub_options":opts or {}}]})
    def test_catalog_contains_all_27_safe_defaults(self):
        result=self.client.get("/api/nests/nest-1/routines",headers=self.headers)
        self.assertEqual(result.status_code,200);self.assertEqual(result.json()["routine_count"],27)
        by_key={x["routine_key"]:x for x in result.json()["routines"]}
        self.assertTrue(by_key["gather_resources"]["sub_options"]["collection_tile_guard"])
        self.assertEqual(by_key["snail"]["group"],"Ants & Troops")
        self.assertEqual(by_key["peanut"]["group"],"Ants & Troops")
        self.assertEqual(by_key["pheromone"]["group"],"Ants & Troops")
        self.assertEqual(by_key["dark_cavern"]["group"],"World Map & Combat")
        self.assertTrue(by_key["in_game_quiz"]["sub_options"]["verified_answer_lookup_only"])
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
        saved=self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"execution_rules":rules})
        self.assertEqual(saved.status_code,200)
        self.assertEqual(saved.json()["execution_rules"],rules)
        fetched=self.client.get("/api/nests/nest-1/routines",headers=self.headers).json()
        self.assertEqual(fetched["execution_rules"],rules)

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
        for key,opts in (("snail",{"avoid_premium_purchases":False}),("peanut",{"block_paid_actions":False}),("pheromone",{"respect_daily_cap":False}),("dark_cavern",{"require_confirmation":False}),("in_game_quiz",{"require_human_confirmation":False})):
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
        self.assertTrue(result.json()["require_human_confirmation"])
    def test_start_bot_queues_enabled_routines_for_assigned_slot(self):
        inst=self.online();self.set_rule("daily_login_rewards")
        result=self.client.post("/api/instances/"+inst["id"]+"/start-bot")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["execution_mode"],"queue_only")
        self.assertEqual(result.json()["queued_tasks"],1)
        listed=self.client.get("/api/instances",headers=self.headers).json()
        self.assertTrue(next(row for row in listed if row["id"]==inst["id"])["bot_enabled"])
        tasks=self.client.get("/api/tasks?status=queued",headers=self.headers).json()
        self.assertEqual(tasks[0]["instance_id"],inst["id"])

    def test_start_bot_requires_an_active_nest_assignment(self):
        inst=self.client.post("/api/instances",headers=self.headers,json={"name":"unassigned"}).json()
        self.client.patch("/api/instances/"+inst["id"]+"/status",headers=self.headers,json={"status":"online"})
        token=self.client.post("/api/instances/"+inst["id"]+"/heartbeat-token",headers=self.headers).json()["heartbeat_token"]
        self.client.post("/api/instances/"+inst["id"]+"/network-health",headers={"Authorization":"Bearer "+token},json={"connected":True})
        result=self.client.post("/api/instances/"+inst["id"]+"/start-bot")
        self.assertEqual(result.status_code,409)

    def test_stop_bot_cancels_queued_tasks_and_disables_the_slot(self):
        inst=self.online();self.set_rule("daily_login_rewards")
        self.assertEqual(enqueue_due_tasks(),1)
        result=self.client.post("/api/instances/"+inst["id"]+"/stop-bot")
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json()["bot_enabled"])
        self.assertEqual(result.json()["cancelled_tasks"],1)
        self.assertEqual(self.client.get("/api/tasks?status=cancelled",headers=self.headers).json()[0]["instance_id"],inst["id"])
        self.assertEqual(enqueue_due_tasks(),0)

    def test_direct_pc_mode_marks_slots_ready_from_verified_host_egress(self):
        inst=self.online()
        with patch("app.automation.host_network_mode",return_value="direct_pc"), \
             patch("app.automation.probe_host_exit_ip",return_value={"status":"healthy","exit_ip":"203.0.113.10","details":"Direct PC host egress verified"}):
            result=self.client.get("/api/network/status",headers=self.headers)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["mode"],"direct_pc")
        self.assertTrue(result.json()["direct_pc_allowed"])
        slot=next(item for item in result.json()["slots"] if item["id"]==inst["id"])
        self.assertEqual(slot["guard_status"],"healthy")
        self.assertFalse(slot["task_execution_paused"])
        self.assertEqual(result.json()["host_exit_ip"],"203.0.113.10")

    def test_sticky_proxy_failure_trips_global_task_kill_switch(self):
        inst=self.online();self.set_rule("daily_login_rewards");enqueue_due_tasks()
        task=self.client.get("/api/tasks?status=queued",headers=self.headers).json()[0]
        claim=self.client.post("/api/tasks/"+task["id"]+"/claim",headers=self.headers,json={"agent_id":"agent-1","instance_id":inst["id"]})
        self.assertEqual(claim.status_code,200)
        with patch("app.automation.host_network_mode",return_value="sticky_proxy"), \
             patch("app.automation.probe_host_exit_ip",return_value={"status":"paused","exit_ip":None,"details":"Sticky proxy host egress probe failed"}):
            result=self.client.get("/api/network/status",headers=self.headers)
        self.assertEqual(result.json()["host_network_status"],"paused")
        self.assertEqual(result.json()["summary"]["paused"],1)
        self.assertEqual(self.client.get("/api/tasks?status=blocked",headers=self.headers).json()[0]["id"],task["id"])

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
if __name__=="__main__":unittest.main()
