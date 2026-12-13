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
