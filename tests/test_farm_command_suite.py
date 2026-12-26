import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.farm_ledger import parse_farm_ocr, record_nest_ledger
from app.main import app
from app.automation import CATALOG, safe_options


class FarmCommandSuiteTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.old={key:os.environ.get(key) for key in (
            "MONKEY_BOT_DB","MONKEY_BOT_API_TOKEN","MONKEY_BOT_AUTOMATION_SCHEDULER",
            "SWARM_HUB_SYNC_URL","SWARM_HUB_SYNC_TOKEN",
        )}
        os.environ["MONKEY_BOT_DB"]=str(Path(self.temp.name)/"farm-suite.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"]="farm-suite-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"]="0"
        os.environ.pop("SWARM_HUB_SYNC_URL",None)
        os.environ.pop("SWARM_HUB_SYNC_TOKEN",None)
        self.context=TestClient(app)
        self.client=self.context.__enter__()
        self.headers={"Authorization":"Bearer farm-suite-token"}

    def tearDown(self):
        self.context.__exit__(None,None,None)
        for key,value in self.old.items():
            if value is None:
                os.environ.pop(key,None)
            else:
                os.environ[key]=value
        self.temp.cleanup()

    def create_ldplayer(self,name):
        created=self.client.post("/api/instances",headers=self.headers,json={
            "name":name,"provider":"LDPlayer",
        })
        self.assertEqual(created.status_code,201,created.text)
        instance=created.json()
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',
                emulator_index=7,status='online',emulator_state='running' WHERE id=?""",
                (instance["id"],))
        return instance

    def test_farm_ocr_parser_reads_resources_shield_and_quest_progress(self):
        parsed=parse_farm_ocr(
            "Food 1.2M Leaf 850K Water 450K Fungus 72K Diamonds 1,200 "
            "Peace Shield 1h 35m Daily Quest 90/150"
        )
        self.assertEqual(parsed["food"],1_200_000)
        self.assertEqual(parsed["leaf"],850_000)
        self.assertEqual(parsed["water"],450_000)
        self.assertEqual(parsed["fungus"],72_000)
        self.assertEqual(parsed["diamonds"],1_200)
        self.assertEqual(parsed["shield_seconds"],5_700)
        self.assertEqual(parsed["daily_quest_points"],90)
        self.assertEqual(parsed["daily_quest_total"],150)

    def test_ledger_upsert_and_authenticated_list_and_csv_export(self):
        instance=self.create_ldplayer("Farm Nest 01")
        recorded=record_nest_ledger(
            instance["id"],
            "Food 1.2M Leaf 850K Water 450K Fungus 72K Diamonds 1200 "
            "Peace Shield 1h 35m Daily Quest 90/150",
        )
        self.assertEqual(recorded["nest_id"],"instance:"+instance["id"])
        self.assertEqual(recorded["food"],1_200_000)
        listed=self.client.get("/api/farm-ledger",headers=self.headers)
        self.assertEqual(listed.status_code,200,listed.text)
        self.assertEqual(listed.json()["count"],1)
        csv_response=self.client.get("/api/farm-ledger/export",headers=self.headers)
        self.assertEqual(csv_response.status_code,200,csv_response.text)
        self.assertIn("food",csv_response.text)
        self.assertIn("1.2M" if "1.2M" in csv_response.text else "1200000",csv_response.text)

    def test_swarm_hub_sync_reports_missing_host_configuration(self):
        response=self.client.post("/api/farm-ledger/sync",headers=self.headers,json={})
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()["synced"])
        self.assertIn("not configured",response.json()["reason"].lower())

    def test_clone_endpoint_requires_confirmation_and_copies_full_effective_profile(self):
        source=self.create_ldplayer("Farm Source")
        target_one=self.create_ldplayer("Farm Target 01")
        target_two=self.create_ldplayer("Farm Target 02")
        loaded=self.client.get(
            "/api/instances/"+source["id"]+"/routines",headers=self.headers,
        )
        self.assertEqual(loaded.status_code,200,loaded.text)
        profile=loaded.json()
        for item in profile["routines"]:
            if item["routine_key"]=="train_ants":
                item["enabled"]=True
                item["cooldown_hours"]=6
                item["sub_options"]["ranged_barracks_tier"]="T14"
            elif item["routine_key"]=="gather_resources":
                item["enabled"]=True
        profile["routine_order"]=list(reversed(profile["routine_order"]))
        profile["execution_rules"]["rotation_limits"]["max_minutes"]=35
        saved=self.client.put(
            "/api/instances/"+source["id"]+"/routines",
            headers=self.headers,json=profile,
        )
        self.assertEqual(saved.status_code,200,saved.text)

        base={
            "source_instance_id":source["id"],
            "target_instance_ids":[target_one["id"],target_two["id"]],
        }
        preview=self.client.post("/api/routines/clone",headers=self.headers,json=base)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertTrue(preview.json()["confirmation_required"])
        self.assertEqual(preview.json()["routine_count"],len(CATALOG))
        self.assertEqual(preview.json()["target_count"],2)

        copied=self.client.post(
            "/api/routines/clone",headers=self.headers,
            json={**base,"confirmed":True},
        )
        self.assertEqual(copied.status_code,200,copied.text)
        self.assertTrue(copied.json()["cloned"])
        self.assertEqual(len(copied.json()["updated"]),2)
        for target in (target_one,target_two):
            result=self.client.get(
                "/api/instances/"+target["id"]+"/routines",headers=self.headers,
            )
            self.assertEqual(result.status_code,200,result.text)
            data=result.json()
            self.assertEqual(data["routine_order"],profile["routine_order"])
            self.assertEqual(
                data["execution_rules"]["rotation_limits"]["max_minutes"],35,
            )
            train=next(item for item in data["routines"] if item["routine_key"]=="train_ants")
            self.assertTrue(train["enabled"])
            self.assertEqual(train["cooldown_hours"],6)
            self.assertEqual(train["sub_options"]["ranged_barracks_tier"],"T14")

    def test_clone_rejects_source_as_destination_and_non_ldplayer_target(self):
        source=self.create_ldplayer("Clone Source")
        other=self.client.post("/api/instances",headers=self.headers,json={"name":"Other Emulator"}).json()
        same=self.client.post("/api/routines/clone",headers=self.headers,json={
            "source_instance_id":source["id"],
            "target_instance_ids":[source["id"]],
        })
        self.assertEqual(same.status_code,422)
        wrong_engine=self.client.post("/api/routines/clone",headers=self.headers,json={
            "source_instance_id":source["id"],
            "target_instance_ids":[other["id"]],
        })
        self.assertEqual(wrong_engine.status_code,422)

    def test_builtin_preset_apply_and_custom_preset_persistence(self):
        instance=self.create_ldplayer("Preset Nest")
        current=self.client.get(
            "/api/instances/"+instance["id"]+"/routines",headers=self.headers,
        )
        self.assertEqual(current.status_code,200,current.text)
        presets=self.client.get("/api/routines/presets",headers=self.headers)
        self.assertEqual(presets.status_code,200,presets.text)
        self.assertEqual(len(presets.json()["built_in"]),4)

        applied=self.client.post("/api/routines/presets/apply",headers=self.headers,json={
            "instance_id":instance["id"],
            "preset_id":"ace_ant_troop_training",
        })
        self.assertEqual(applied.status_code,200,applied.text)
        by_key={item["routine_key"]:item for item in applied.json()["routines"]}
        self.assertTrue(by_key["train_ants"]["enabled"])
        self.assertTrue(by_key["alliance_hub"]["enabled"])
        self.assertTrue(by_key["daily_quest"]["enabled"])
        self.assertEqual(applied.json()["routine_order"][0],"train_ants")

        saved=self.client.post("/api/routines/presets",headers=self.headers,json={
            "label":"My Test Farm",
            "routines":applied.json()["routines"],
            "routine_order":applied.json()["routine_order"],
            "execution_rules":applied.json()["execution_rules"],
        })
        self.assertEqual(saved.status_code,200,saved.text)
        listing=self.client.get("/api/routines/presets",headers=self.headers)
        self.assertTrue(any(item["preset_id"]==saved.json()["preset_id"] for item in listing.json()["custom"]))

    def test_preset_propagates_to_included_character_profiles(self):
        instance=self.create_ldplayer("Preset Roster Nest")
        with connect() as db:
            db.execute("""INSERT INTO instance_characters
                (id,instance_id,sort_order,game_state,character_name,is_active,
                 include_in_rotation,discovered_at,updated_at)
                VALUES('char-1',?,0,'State 1','Beard',1,1,?,?)""",
                (instance["id"],"2026-12-21T00:00:00+00:00",
                 "2026-12-21T00:00:00+00:00"))
        applied=self.client.post("/api/routines/presets/apply",headers=self.headers,json={
            "instance_id":instance["id"],"preset_id":"standard_daily_farm",
        })
        self.assertEqual(applied.status_code,200,applied.text)
        with connect() as db:
            enabled={row["routine_key"] for row in db.execute(
                """SELECT routine_key FROM nest_routine_profiles
                   WHERE nest_id='character:char-1' AND enabled=1""",
            ).fetchall()}
        self.assertEqual(enabled,{
            "daily_login_rewards","base_rewards","quest_rewards","daily_quest",
            "train_ants","gather_resources","collect_resources","shield",
            "alliance_hub","event_center_sweep",
        })

    def test_kill_event_preset_blocks_queued_outbound_march_tasks(self):
        instance=self.create_ldplayer("KE Lockdown Nest")
        with connect() as db:
            ts="2026-12-11T12:00:00+00:00"
            for key in ("gather_resources","mantis_gathering","hunt_predator","train_ants"):
                db.execute("""INSERT INTO automation_tasks
                    (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,
                     max_attempts,created_at,updated_at,available_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    ("task-"+key,"instance:"+instance["id"],key,instance["id"],
                     "queued","{}",0,3,ts,ts,ts))
        applied=self.client.post("/api/routines/presets/apply",headers=self.headers,json={
            "instance_id":instance["id"],
            "preset_id":"kill_event_lockdown",
        })
        self.assertEqual(applied.status_code,200,applied.text)
        with connect() as db:
            states={row["routine_key"]:row["status"] for row in db.execute(
                "SELECT routine_key,status FROM automation_tasks WHERE instance_id=?",
                (instance["id"],),
            ).fetchall()}
        self.assertEqual(states["gather_resources"],"blocked")
        self.assertEqual(states["mantis_gathering"],"blocked")
        self.assertEqual(states["hunt_predator"],"blocked")
        self.assertEqual(states["train_ants"],"queued")
        by_key={item["routine_key"]:item for item in applied.json()["routines"]}
        self.assertFalse(by_key["gather_resources"]["enabled"])
        self.assertTrue(by_key["shield"]["enabled"])
        self.assertFalse(by_key["shield"]["sub_options"]["auto_shield"])
        self.assertTrue(applied.json()["execution_rules"]["under_attack_override"]["auto_bubble"])
        self.assertTrue(applied.json()["execution_rules"]["under_attack_override"]["pause_outbound_marches"])

    def test_supply_caravan_keeps_zero_spend_and_idle_queue_guards(self):
        options=safe_options("supply_caravan",{
            "target_main_nest_name":"Main Nest",
            "target_main_nest_coords":"123,456",
            "keep_food":200000,
        })
        self.assertTrue(options["strict_zero_diamond_spend"])
        self.assertTrue(options["require_idle_march_queue"])
        self.assertEqual(options["target_main_nest_name"],"Main Nest")
        with self.assertRaises(Exception):
            safe_options("supply_caravan",{"target_main_nest_coords":"North Gate"})
        with self.assertRaises(Exception):
            safe_options("supply_caravan",{"keep_food":-1})


if __name__=="__main__":
    unittest.main()
