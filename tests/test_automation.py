import base64
import os
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
from app.runtime_worker import enqueue_due_tasks

class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old={k:os.environ.get(k) for k in ("MONKEY_BOT_DB","MONKEY_BOT_API_TOKEN","MONKEY_BOT_AUTOMATION_SCHEDULER")}
        os.environ["MONKEY_BOT_DB"]=str(Path(self.tmp.name)/"automation.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"]="test-automation-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"]="0"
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
        return inst
    def set_rule(self,key,opts=None,cooldown=12):
        return self.client.put("/api/nests/nest-1/routines",headers=self.headers,json={"routines":[{"routine_key":key,"enabled":True,"cooldown_hours":cooldown,"sub_options":opts or {}}]})
    def test_catalog_contains_all_22_safe_defaults(self):
        result=self.client.get("/api/nests/nest-1/routines",headers=self.headers)
        self.assertEqual(result.status_code,200);self.assertEqual(result.json()["routine_count"],22)
        gather=next(x for x in result.json()["routines"] if x["routine_key"]=="gather_resources")
        self.assertTrue(gather["sub_options"]["collection_tile_guard"])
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
