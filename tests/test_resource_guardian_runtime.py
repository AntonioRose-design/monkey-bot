import tempfile
import unittest
from pathlib import Path
import threading
from unittest.mock import patch

from PIL import Image

from app.automation import safe_execution_rules
from app.resource_guardian import ResourceGuardian
from app.runtime_worker import DirectADBExecutor
from app.vision_intelligence import VisionIntelligence


def _executor(tmp_path):
    db_path = tmp_path / "safety.sqlite3"
    vision = VisionIntelligence(db_path=db_path)
    guardian = ResourceGuardian(db_path=db_path)
    with patch("app.vision_intelligence.VisionIntelligence", return_value=vision), \
         patch("app.resource_guardian.ResourceGuardian", return_value=guardian):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
    executor._resource_guardian_context["slot-1"] = {
        "scope_id": "nest-1",
        "routine_key": "daily_quest",
        "rules": safe_execution_rules({}),
        "options": {},
    }
    guardian.begin_run("slot-1")
    return executor, vision, guardian


class ResourceGuardianRuntimeTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def test_verified_tap_passes_through_vision_and_resource_guardian(self):
        executor, vision, guardian = _executor(self.tmp_path)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        region = {"label": "Go", "left": 510, "top": 300, "width": 70, "height": 30, "confidence": 98}
        inspection = {
            "image": image, "fingerprint": "before-frame",
            "text": "Queen Quests Go", "regions": [
                {"label": "Queen", "left": 12, "top": 18, "width": 60, "height": 20, "confidence": 98},
                {"label": "Quests", "left": 90, "top": 18, "width": 62, "height": 20, "confidence": 96},
                region,
            ],
        }
        identified = {"node_id": "nest_hud", "confidence": 95}
        inspection["vision_intelligence"] = vision.analyze(
            image, inspection["regions"], inspection["text"], brained=identified,
        )
        after = {**inspection, "fingerprint": "after-frame"}
        executor._capture_inspection = lambda *_args: after
        with patch.object(executor, "_tap") as tap, \
             patch.object(executor, "_guard_incoming_attack"), \
             patch.object(executor, "_record_brain_transition"), \
             patch("app.runtime_worker.record_execution_log"):
            result = executor._tap_verified_region(
                "slot-1", "Daily Quest", "adb.exe", "127.0.0.1:5555",
                inspection, region, [], threading.Event(),
            )
        tap.assert_called_once()
        assert result["fingerprint"] == "after-frame"
        summary = guardian.audit_summary("nest-1")
        assert summary["allowed"] == 1
        assert summary["denied"] == 0


    def test_ambiguous_screen_is_denied_before_adb_tap_and_recorded(self):
        executor, vision, guardian = _executor(self.tmp_path)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        region = {"label": "Go", "left": 510, "top": 300, "width": 70, "height": 30, "confidence": 99}
        inspection = {
            "image": image, "text": "Unrecognized screen", "regions": [region],
            "vision_intelligence": vision.analyze(image, [region], "Unrecognized screen"),
        }
        with patch.object(executor, "_tap") as tap, \
             patch("app.runtime_worker.record_execution_log"):
            try:
                executor._tap_verified_region(
                    "slot-1", "Daily Quest", "adb.exe", "127.0.0.1:5555",
                    inspection, region, [], threading.Event(),
                )
            except RuntimeError as exc:
                assert "Vision Intelligence blocked" in str(exc)
            else:
                raise AssertionError("ambiguous screen should fail closed")
        tap.assert_not_called()
        summary = guardian.audit_summary("nest-1")
        assert summary["allowed"] == 1
        assert summary["denied"] == 0


    def test_nest_hud_safe_navigation_ignores_screen_wide_diamond_and_topup_words(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        region = {
            "label": "More", "left": 550, "top": 280,
            "width": 54, "height": 34, "confidence": 98,
        }
        inspection = {
            "text": "Diamonds: 25,000\\nTop-up\\nBuy",
            "regions": [region],
            "vision_intelligence_v4": {"scene": "nest_overview", "confidence": 0.96},
        }
        after = {**inspection, "text": "Event Center"}
        with patch.object(executor, "_tap_verified_region", return_value=after) as tap:
            result = executor._navigate_sequence(
                "slot-1", "Auto-Explore", "adb.exe", "127.0.0.1:5555",
                inspection, ("More",), [],
            )
        tap.assert_called_once()
        self.assertEqual(result["text"], "Event Center")

    def test_verified_nest_hud_tap_ignores_remote_diamond_and_event_markers(self):
        executor, vision, guardian = _executor(self.tmp_path)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        target = {
            "label": "More", "left": 510, "top": 270,
            "width": 70, "height": 34, "confidence": 98,
        }
        regions = [
            target,
            {"label": "Diamond", "left": 520, "top": 10, "width": 64, "height": 20, "confidence": 98},
            {"label": "Top-up", "left": 565, "top": 75, "width": 56, "height": 22, "confidence": 96},
            {"label": "Buy", "left": 12, "top": 140, "width": 35, "height": 22, "confidence": 96},
        ]
        inspection = {
            "image": image, "fingerprint": "before-frame",
            "text": "Diamonds: 25,000\\nTop-up\\nBuy", "regions": regions,
            "vision_intelligence_v4": {"scene": "nest_overview", "confidence": 0.96},
            "vision_intelligence": {
                "screen_state": "nest_hud", "screen_confidence": 98,
                "blocked": False, "ambiguous": False, "overlay": {"blocked": False},
                "screen_candidates": [], "candidate_controls": [],
            },
        }
        after = {
            **inspection, "fingerprint": "after-frame", "text": "Nest HUD",
            "vision_intelligence_v4": {"scene": "left_drawer_open", "confidence": 0.96},
        }
        executor._capture_inspection = lambda *_args: after
        with patch.object(executor.vision_intelligence, "assess_tap", return_value={
            "allowed": True, "decision": "ALLOW", "reason": "verified safe navigation target",
        }), patch.object(executor.vision_intelligence, "audit_decision"), \
             patch.object(executor, "_tap") as tap, \
             patch.object(executor, "_guard_incoming_attack"), \
             patch.object(executor, "_record_brain_transition"), \
             patch("app.runtime_worker.record_execution_log"):
            result = executor._tap_verified_region(
                "slot-1", "Event Center Sweep", "adb.exe", "127.0.0.1:5555",
                inspection, target, [], threading.Event(),
            )
        tap.assert_called_once()
        self.assertEqual(result["fingerprint"], "after-frame")
        summary = guardian.audit_summary("nest-1")
        self.assertEqual(summary["allowed"], 1)
        self.assertEqual(summary["denied"], 0)


    def test_event_center_nest_hud_tabs_ignore_ambient_diamond_topup_copy(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        region = {
            "label": "Regular Events", "left": 300, "top": 270,
            "width": 130, "height": 28, "confidence": 98,
        }
        inspection = {
            "image": image,
            "text": "Diamonds: 25,000\\nTop-up\\nBuy",
            "regions": [region],
            "vision_intelligence_v4": {"scene": "nest_overview", "confidence": 0.96},
        }
        after = {**inspection, "text": "Regular Events"}
        with patch.object(executor, "_tap_verified_region", return_value=after) as tap:
            result = executor._event_safe_tap(
                "slot-1", "Event Center Sweep", "adb.exe", "127.0.0.1:5555",
                inspection, region, [], threading.Event(),
            )
        tap.assert_called_once()
        self.assertEqual(result["text"], "Regular Events")


    def test_nest_drawer_navigation_ignores_ambient_purchase_copy_but_uses_local_guard(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        target = {
            "label": "Event Center", "left": 250, "top": 170,
            "width": 125, "height": 30, "confidence": 98,
        }
        regions = [
            target,
            {"label": "Diamond", "left": 540, "top": 8, "width": 70, "height": 18, "confidence": 98},
            {"label": "Top-up", "left": 560, "top": 65, "width": 60, "height": 20, "confidence": 96},
            {"label": "Buy", "left": 8, "top": 145, "width": 35, "height": 20, "confidence": 96},
        ]
        inspection = {
            "image": image, "fingerprint": "drawer-before",
            "text": "Diamonds: 25,000\\nTop-up\\nBuy", "regions": regions,
            "vision_intelligence_v4": {"scene": "left_drawer_open", "confidence": 0.96},
            "vision_intelligence": {
                "screen_state": "nest_hud", "screen_confidence": 98,
                "blocked": False, "ambiguous": False, "overlay": {"blocked": False},
                "screen_candidates": [], "candidate_controls": [],
            },
        }
        after = {
            **inspection, "fingerprint": "drawer-after", "text": "Event Center",
            "vision_intelligence_v4": {"scene": "event_minigame", "confidence": 0.96},
        }
        executor._capture_inspection = lambda *_args: after
        with patch.object(executor.vision_intelligence, "assess_tap", return_value={
            "allowed": True, "decision": "ALLOW", "reason": "verified safe navigation target",
        }), patch.object(executor.vision_intelligence, "audit_decision"), \
             patch.object(executor, "_tap") as tap, \
             patch.object(executor, "_guard_incoming_attack"), \
             patch.object(executor, "_record_brain_transition"), \
             patch("app.runtime_worker.record_execution_log"):
            result = executor._tap_verified_region(
                "slot-1", "Event Center Sweep", "adb.exe", "127.0.0.1:5555",
                inspection, target, [], threading.Event(),
            )
        tap.assert_called_once()
        self.assertEqual(result["fingerprint"], "drawer-after")

    def test_nest_drawer_event_tab_ignores_ambient_purchase_copy(self):
        executor = DirectADBExecutor(harvester=object(), sleeper=lambda _seconds: None)
        image = Image.new("RGB", (640, 360), (14, 18, 25))
        region = {
            "label": "Regular Events", "left": 270, "top": 275,
            "width": 130, "height": 28, "confidence": 98,
        }
        inspection = {
            "image": image,
            "text": "Diamonds: 25,000\\nTop-up\\nBuy",
            "regions": [region],
            "vision_intelligence_v4": {"scene": "left_drawer_open", "confidence": 0.96},
        }
        after = {**inspection, "text": "Regular Events"}
        with patch.object(executor, "_tap_verified_region", return_value=after) as tap:
            result = executor._event_safe_tap(
                "slot-1", "Event Center Sweep", "adb.exe", "127.0.0.1:5555",
                inspection, region, [], threading.Event(),
            )
        tap.assert_called_once()
        self.assertEqual(result["text"], "Regular Events")

    def test_ambiguous_daily_quest_go_tap_requires_expected_screen(self):
        # Execution path for the live screen_not_confident:ambiguous:0.668
        # block: same frame, same Go region -- denied without the declared
        # source screen, tapped with it, all other gates unchanged.
        executor, vision, guardian = _executor(self.tmp_path)
        image = Image.new("RGB", (1280, 720), (18, 22, 30))
        region = {"label": "Go", "left": 1050, "top": 120, "width": 80,
                  "height": 34, "confidence": 95}
        regions = [
            {"label": "Daily Quest", "left": 40, "top": 30, "width": 200,
             "height": 28, "confidence": 90},
            {"label": "Alliance Tech", "left": 40, "top": 120, "width": 220,
             "height": 28, "confidence": 90},
            {"label": "Challenge", "left": 40, "top": 200, "width": 160,
             "height": 28, "confidence": 90},
            region,
        ]
        text = "Daily Quest Alliance Tech Challenge Go"
        inspection = {
            "image": image, "fingerprint": "before-frame", "text": text,
            "regions": regions,
            "vision_intelligence": vision.analyze(image, regions, text),
        }
        self.assertEqual(
            inspection["vision_intelligence"]["screen_state"], "ambiguous",
        )
        after = {**inspection, "fingerprint": "after-frame"}
        executor._capture_inspection = lambda *_args: after
        with patch.object(executor, "_tap") as tap, \
             patch.object(executor, "_guard_incoming_attack"), \
             patch.object(executor, "_record_brain_transition"), \
             patch("app.runtime_worker.record_execution_log"):
            with self.assertRaisesRegex(
                RuntimeError, "screen_not_confident:ambiguous:",
            ):
                executor._tap_verified_region(
                    "slot-1", "Daily Quest", "adb.exe", "127.0.0.1:5555",
                    inspection, region, [], threading.Event(),
                )
            tap.assert_not_called()
            result = executor._tap_verified_region(
                "slot-1", "Daily Quest", "adb.exe", "127.0.0.1:5555",
                inspection, region, [], threading.Event(),
                expected_screen_state="daily_quest",
            )
        tap.assert_called_once()
        self.assertEqual(result["fingerprint"], "after-frame")
