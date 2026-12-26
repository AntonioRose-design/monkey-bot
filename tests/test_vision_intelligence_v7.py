import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import vlm_fallback, tactical_brain, threat_guard, event_mapper, vision_intelligence_v7

class VisionIntelligenceV7Tests(unittest.TestCase):
    def test_status_control_route_toggles_vision7_runtime(self):
        self.assertTrue(vision_intelligence_v7.is_enabled())
        disabled=vision_intelligence_v7.vision7_control({"enabled":False})
        self.assertFalse(disabled["enabled"])
        self.assertFalse(vision_intelligence_v7.is_enabled())
        enabled=vision_intelligence_v7.vision7_control({"enabled":True})
        self.assertTrue(enabled["enabled"])
        self.assertTrue(vision_intelligence_v7.is_enabled())

    def test_vlm_skips_cleanly_without_configured_provider_key(self):
        vlm_fallback._failures.clear()
        with patch.dict("os.environ", {"VISION7_VLM_API_KEY": "", "OPENAI_API_KEY": ""}):
            first=vlm_fallback.maybe_solve("no-key-slot",b"png","Main Nest","Open quests",[],actionable_control_found=False)
            second=vlm_fallback.maybe_solve("no-key-slot",b"png","Main Nest","Open quests",[],actionable_control_found=False)
        self.assertEqual(first["status"],"waiting")
        self.assertEqual(second["status"],"skipped")
        self.assertIn("configure VISION7_VLM_API_KEY",second["reason"])

    def test_vlm_rejects_paid_context_and_caches_only_verified_coordinates(self):
        candidate={"target_label":"Claim","x":210,"y":430,"confidence":0.94,"is_safe":True,"reason":"Free claim"}
        accepted,reason=vlm_fallback.validate_vlm_result(candidate,["Diamond 500"])
        self.assertIsNone(accepted)
        self.assertIn("blocked_context",reason)
        accepted,reason=vlm_fallback.validate_vlm_result(candidate,[])
        self.assertIsNotNone(accepted)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(vlm_fallback,"DATA",Path(folder)), patch.object(vlm_fallback,"CACHE",Path(folder)/"healed_selectors.json"):
                self.assertFalse(vlm_fallback.cache_verified_selector("abc","daily claim",candidate,post_tap_verified=False))
                self.assertTrue(vlm_fallback.cache_verified_selector("abc","daily claim",candidate,post_tap_verified=True,active_instance_ids=["i-1","i-2"]))
                cached=vlm_fallback.lookup_cached("abc","daily claim")
                self.assertEqual(cached["source"],"vlm_7.0")
                self.assertEqual(cached["x"],210)
                self.assertEqual(cached["fleet_instances"],["i-1","i-2"])

    def test_vlm_runs_after_two_failed_checks_and_reuses_verified_cache(self):
        vlm_fallback._failures.clear()
        calls=[]
        provider=lambda png,screen,goal:calls.append(goal) or {"target_label":"Claim","x":120,"y":240,"confidence":0.91,"is_safe":True,"reason":"Free reward"}
        png=b"fake-540x960-png"
        first=vlm_fallback.maybe_solve("slot-vlm",png,"Daily Quests","Claim reward",[],actionable_control_found=False,provider=provider)
        self.assertEqual(first["status"],"waiting")
        second=vlm_fallback.maybe_solve("slot-vlm",png,"Daily Quests","Claim reward",[],actionable_control_found=False,provider=provider)
        self.assertEqual(second["status"],"candidate")
        self.assertEqual(len(calls),1)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(vlm_fallback,"DATA",Path(folder)), patch.object(vlm_fallback,"CACHE",Path(folder)/"healed_selectors.json"):
                self.assertTrue(vlm_fallback.cache_verified_selector(second["screen_hash"],"Claim reward",second["selector"],post_tap_verified=True))
                reused=vlm_fallback.maybe_solve("slot-vlm",png,"Daily Quests","Claim reward",[],actionable_control_found=False,provider=provider)
                self.assertEqual(reused["status"],"candidate")
                self.assertTrue(reused.get("cached"))
                self.assertEqual(len(calls),1)

    def test_vlm_rejects_all_paid_or_destructive_context_and_deduplicates_frame_calls(self):
        candidate={"target_label":"Claim","x":120,"y":240,"confidence":0.91,"is_safe":True,"reason":"Free reward"}
        for blocked in ("Buy", "$", "Diamond", "Gem", "Top-up", "Recharge", "Unbind", "Delete", "Confirm Spend"):
            accepted,reason=vlm_fallback.validate_vlm_result(candidate,[blocked])
            self.assertIsNone(accepted,blocked)
            self.assertIn("blocked_context",reason)
        for unsafe in (
            {**candidate,"confidence":0.79},
            {**candidate,"is_safe":False},
        ):
            accepted,_=vlm_fallback.validate_vlm_result(unsafe,[])
            self.assertIsNone(accepted)
        vlm_fallback._failures.clear()
        vlm_fallback._failure_goals.clear()
        vlm_fallback._attempted.clear()
        calls=[]
        provider=lambda png,screen,goal:calls.append(goal) or {**candidate,"target_label":"Diamond Pack"}
        self.assertEqual(vlm_fallback.maybe_solve("dedupe-slot",b"unique-frame","Main Nest","Claim",[],actionable_control_found=False,provider=provider)["status"],"waiting")
        rejected=vlm_fallback.maybe_solve("dedupe-slot",b"unique-frame","Main Nest","Claim",[],actionable_control_found=False,provider=provider)
        self.assertEqual(rejected["status"],"rejected")
        repeated=vlm_fallback.maybe_solve("dedupe-slot",b"unique-frame","Main Nest","Claim",[],actionable_control_found=False,provider=provider)
        self.assertEqual(repeated["status"],"attempted")
        self.assertEqual(len(calls),1)

    def test_tactical_brain_selects_largest_upgrade_deficit(self):
        telemetry=tactical_brain.extract_telemetry("Food: 100K Water: 2M Leaves: 500K Queen Level 31 Upgrade Requirement: Water 4M\nMarch Queue Slots: 2/5")
        self.assertEqual(telemetry["balances"]["Water"],2_000_000)
        self.assertEqual(telemetry["march_slots"],{"used":2,"total":5})
        plan=tactical_brain.build_tactical_plan(telemetry,[
            {"id":"water-7","resource":"Water","level":7},
            {"id":"food-9","resource":"Food","level":9},
            {"id":"water-8","resource":"Water","level":8},
        ],occupied={"water-8"})
        self.assertEqual(plan["bottleneck_resource"],"Water")
        self.assertEqual(plan["next_march_target"]["id"],"water-7")

    def test_threat_guard_pauses_recalls_and_alerts_but_never_auto_activates_shield(self):
        calls=[]
        result=threat_guard.handle_threat("nest-1","Incoming scout detected",{
            "auto_recall_on_attack":True,"auto_shield_on_attack":True
        },alert_indicator=True,pause_routines=lambda x:calls.append(("pause",x)),
          recall_marches=lambda x:calls.append(("recall",x)) or True,webhook=lambda msg:calls.append(("alert",msg)) or True)
        self.assertTrue(result["threat_confirmed"])
        self.assertEqual(calls[0],("pause","nest-1"))
        self.assertEqual(calls[1],("recall","nest-1"))
        self.assertTrue(any("alert"==x[0] for x in calls))
        self.assertIn("exposed_marches_recalled",result["actions"])
        self.assertIn("shield_activation_blocked_inventory_only_manual_action_required",result["actions"])

    def test_tactical_brain_extracts_only_unoccupied_resource_tiles(self):
        tiles=tactical_brain.extract_gathering_tiles("Food Level 9 unoccupied\nWater Level 12 occupied by alliance member")
        self.assertEqual(len(tiles),1)
        self.assertEqual(tiles[0]["resource"],"Food")
        self.assertEqual(tiles[0]["level"],9)

    def test_tactical_brain_holds_consumables_for_upcoming_points_phase(self):
        event,phase=tactical_brain.parse_event_phase_context("Global Ace Ant · Next Phase: Construction")
        decision=tactical_brain.event_phase_decision(event,phase)
        self.assertTrue(decision["hold_items"])
        self.assertFalse(tactical_brain.event_phase_decision(event,phase,override=True)["hold_items"])
        active=tactical_brain.event_phase_decision("Predator","hunt")
        self.assertFalse(active["hold_items"])

    def test_edge_flash_alone_is_a_threat_signature(self):
        self.assertTrue(threat_guard.detect_threat("",edge_flash=True)["threat_confirmed"])

    def test_event_mapper_ignores_paid_and_maps_only_free_claims(self):
        regions=[{"label":"Claim","x":20,"y":30},{"label":"Free","x":40,"y":50},
                 {"label":"Diamond Pack","x":60,"y":70},{"label":"Top-up Rebate","x":80,"y":90}]
        found=event_mapper.discover_safe_actions(regions)
        self.assertEqual([x["button_label"] for x in found],["Claim","Free"])
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(event_mapper,"DATA",Path(folder)/"event_maps.json"):
                self.assertFalse(event_mapper.record_verified_event_path("Daily",["Rewards"],"Diamond Pack",1,2,post_action_verified=True))
                self.assertTrue(event_mapper.record_verified_event_path("Daily",["Rewards"],"Claim",20,30,post_action_verified=True,active_instance_ids=["a","b"]))
                self.assertEqual(len(event_mapper.get_event_map()),1)

    def test_legacy_version_labels_are_absent_from_monkeybot_surfaces(self):
        root=Path(__file__).resolve().parents[1]
        paths=["app/static/index.html","app/static/multiplayer.html","app/runtime_worker.py",
               "app/vision_intelligence_v5.py","data/release_notes.json","README.md","tests/test_vision_intelligence_v5.py"]
        for relative in paths:
            text=(root/relative).read_text(encoding="utf-8")
            self.assertNotRegex(text,r"(?i)vision(?:\s+intelligence)?\s*[56]\.0",relative)

if __name__=="__main__": unittest.main()
