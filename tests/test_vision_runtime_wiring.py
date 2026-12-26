"""Vision PR 2 execution-path tests.

These drive the real runtime capture path (fake ADB/harvester/YOLO only):
harvester OCR cache through the Perception facade cache, per-slot
annotation + low-confidence telemetry, gated YOLO popup_close_x into the
popup dismissal decision, tap-boundary invalidation, and parity of the
retired duplicate hash/confidence helpers.
"""
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from app.auto_harvester import AutoHarvester
from app.perception import Perception, frame_hash64, perceptual_dhash
from app.popup_interrupter import DISMISS, decide_popup
from app.runtime_worker import DirectADBExecutor


def png_bytes(image):
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def frame(color=(20, 20, 20), size=(1080, 1920)):
    return Image.new("RGB", size, color)


class HarvesterFacadeCacheTests(unittest.TestCase):
    def make_harvester(self, tmp):
        harvester = AutoHarvester(Path(tmp))
        calls = []

        def fake_ocr(image, include_words=False):
            calls.append(1)
            regions = [{"label": "Mail", "left": 10, "top": 20, "width": 80,
                        "height": 40, "confidence": 95}]
            words = [{"text": "Mail", "left": 10, "top": 20, "width": 80,
                      "height": 40, "confidence": 95}]
            return regions, "Mail", "fake", words

        harvester._ocr_scan = fake_ocr
        harvester._template_score = lambda *_a: None
        return harvester, calls

    def test_unchanged_frame_hits_changed_and_other_slot_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            harvester, calls = self.make_harvester(tmp)
            first = harvester.inspect_live_frame("slot-1", png_bytes(frame()))
            self.assertFalse(first["perception"]["cache_hit"])
            second = harvester.inspect_live_frame("slot-1", png_bytes(frame()))
            self.assertTrue(second["perception"]["cache_hit"])
            self.assertEqual(second["ocr_status"], "frame_hash_cache")
            self.assertEqual(len(calls), 1)  # OCR skipped on unchanged poll
            # Per-instance isolation: same pixels, different slot = miss.
            harvester.inspect_live_frame("slot-2", png_bytes(frame()))
            self.assertEqual(len(calls), 2)
            # Changed frame can never serve stale regions.
            changed = frame()
            changed.paste("white", (100, 100, 700, 900))
            harvester.inspect_live_frame("slot-1", png_bytes(changed))
            self.assertEqual(len(calls), 3)

    def test_cached_regions_are_copy_isolated_and_invalidate_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            harvester, calls = self.make_harvester(tmp)
            first = harvester.inspect_live_frame("slot-1", png_bytes(frame()))
            first["regions"][0]["label"] = "MUTATED"
            first["regions"][0]["template_score"] = 0.99
            second = harvester.inspect_live_frame("slot-1", png_bytes(frame()))
            self.assertEqual(second["regions"][0]["label"], "Mail")
            harvester.invalidate_perception_cache("slot-1")
            harvester.inspect_live_frame("slot-1", png_bytes(frame()))
            self.assertEqual(len(calls), 2)  # tap boundary forced re-OCR


class FakeYolo:
    available = True

    def __init__(self, candidates):
        self._candidates = candidates
        self.calls = 0

    def candidates(self, image):
        self.calls += 1
        return [dict(item) for item in self._candidates]


def yolo_close(confidence=92, left=980, top=60):
    return {"label": "popup_close_x", "left": left, "top": top,
            "width": 60, "height": 60, "confidence": confidence,
            "source": "yolo11n_onnx"}


class RuntimeCaptureWiringTests(unittest.TestCase):
    def make_executor(self, inspection, yolo=None):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._active_devices = {}
        executor._sleep = lambda _s: None
        executor._clock = lambda: 100.0
        executor._yolo_detector = yolo if yolo is not None else False
        executor.harvester = Mock()
        executor.harvester._capture_png.return_value = b"png"
        executor.harvester.inspect_live_frame.side_effect = (
            lambda instance_id, png: {
                **inspection,
                "regions": [dict(r) for r in inspection.get("regions") or []],
            }
        )
        executor.telemetry_events = []
        executor._record_telemetry_event = (
            lambda instance_id, event_type, **kwargs:
            executor.telemetry_events.append((instance_id, event_type, kwargs))
        )
        return executor

    def offer_inspection(self):
        return {
            "image": frame(),
            "text": "Exclusive pack Buy now $4.99",
            "regions": [{"label": "Buy now", "left": 380, "top": 900,
                         "width": 200, "height": 60, "confidence": 98}],
            "vision_intelligence_v4": {"scene": "monetization_overlay",
                                       "confidence": 0.96},
            "fingerprint": "legacy-fp",
            "ocr_status": "fake",
        }

    def test_fast_capture_annotates_and_yolo_close_dismisses_offer(self):
        executor = self.make_executor(
            self.offer_inspection(), yolo=FakeYolo([yolo_close(92)]))
        with patch("app.screen_inspector.classify_nest_hud_fast",
                   return_value=None):
            result = executor._capture_fast_inspection_raw("slot", "adb", "serial")
        # Facade annotation is on the real capture path.
        self.assertEqual(result["perception"]["scene"], "monetization_overlay")
        self.assertEqual(result["perception"]["decision"], "act")
        self.assertTrue(result["_yolo_close_x"]["accepted"])
        close = [r for r in result["regions"] if r["label"] == "Close X"]
        self.assertEqual(len(close), 1)
        self.assertEqual(close[0]["yolo_label"], "popup_close_x")
        self.assertEqual(close[0]["calibrated_confidence"], 0.92)
        # And the popup policy now dismisses via that visual close X,
        # never via the labeled Buy control.
        decision = decide_popup(result)
        self.assertEqual(decision.action, DISMISS)
        self.assertEqual(decision.control["label"], "Close X")

    def test_low_confidence_or_wrong_quadrant_yolo_never_merges(self):
        for candidate in (yolo_close(79), yolo_close(95, left=60, top=1700)):
            executor = self.make_executor(
                self.offer_inspection(), yolo=FakeYolo([candidate]))
            with patch("app.screen_inspector.classify_nest_hud_fast",
                       return_value=None):
                result = executor._capture_fast_inspection_raw(
                    "slot", "adb", "serial")
            self.assertFalse(result["_yolo_close_x"]["accepted"])
            self.assertNotIn("Close X",
                             [r["label"] for r in result["regions"]])
            self.assertNotEqual(decide_popup(result).action, DISMISS)

    def test_no_yolo_model_means_no_detector_regions(self):
        executor = self.make_executor(self.offer_inspection())
        executor._yolo_detector = None  # lazy: model file absent in repo
        with patch("app.screen_inspector.classify_nest_hud_fast",
                   return_value=None):
            result = executor._capture_fast_inspection_raw("slot", "adb", "serial")
        self.assertNotIn("_yolo_close_x", result)
        self.assertEqual(result["perception"]["detector_regions"], 0)

    def test_low_confidence_telemetry_once_per_unchanged_frame(self):
        inspection = {
            "image": frame(), "text": "???", "regions": [],
            "vision_intelligence_v4": {"scene": "unknown", "confidence": 0.3},
            "fingerprint": "legacy-fp", "ocr_status": "fake",
        }
        executor = self.make_executor(inspection)
        with patch("app.screen_inspector.classify_nest_hud_fast",
                   return_value=None):
            first = executor._capture_fast_inspection_raw("slot", "adb", "serial")
            second = executor._capture_fast_inspection_raw("slot", "adb", "serial")
        self.assertEqual(first["perception"]["decision"], "park")
        self.assertTrue(second["perception"]["cache_hit"])
        events = [e for e in executor.telemetry_events
                  if e[1] == "perception_low_confidence"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][2]["detail"]["decision"], "park")

    def test_invalidate_clears_facade_and_harvester_cache(self):
        executor = self.make_executor(self.offer_inspection())
        facade = executor._perception_for("slot")
        facade.cache.put("k", Perception().perceive(regions=[]))
        executor._invalidate_perception("slot")
        self.assertEqual(facade.cache.stats["entries"], 0)
        executor.harvester.invalidate_perception_cache.assert_called_once_with("slot")

    def test_popup_dismissal_invalidates_before_recapture(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._resource_guardian_context = {}
        executor._popup_budgets = {}
        executor._popup_capture_guard = set()
        executor._sleep = lambda _s: None
        executor.resource_guardian = Mock()
        executor.resource_guardian.evaluate_action.return_value = {"allowed": True}
        executor.vision_intelligence_v4 = Mock()
        executor.vision_intelligence_v4.safe_tap_point.return_value = {
            "safe": True, "x": 480, "y": 830}
        executor._tap = Mock()
        executor.harvester = Mock()
        popup = {
            "text": "Announcement Close", "image": frame(),
            "regions": [{"label": "Close", "left": 400, "top": 800,
                         "width": 160, "height": 60, "confidence": 95}],
            "vision_intelligence_v4": {"scene": "modal_dialog", "confidence": 0.9},
            "fingerprint": "p1",
        }
        clear = {
            "text": "Queen Power", "image": frame(), "regions": [],
            "vision_intelligence_v4": {"scene": "nest_overview", "confidence": 0.95},
            "fingerprint": "p2",
        }
        executor._capture_inspection_raw = Mock(side_effect=[popup, clear])
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._capture_inspection("slot", "adb", "serial")
        self.assertEqual(result["fingerprint"], "p2")
        executor.harvester.invalidate_perception_cache.assert_called_with("slot")


class RetiredDuplicateHelperTests(unittest.TestCase):
    def test_hash_parity_across_stacks(self):
        from app.screen_inspector import frame_hash64 as legacy_hash
        from app.vision_intelligence_v3 import perceptual_dhash as v3_dhash
        from app.vision_intelligence_v4 import perceptual_dhash as v4_dhash

        image = frame((90, 40, 10), size=(320, 480))
        image.paste("white", (40, 60, 200, 300))
        self.assertEqual(legacy_hash(image), frame_hash64(image))
        self.assertEqual(v3_dhash(image), perceptual_dhash(image))
        self.assertEqual(v4_dhash(image), perceptual_dhash(image))

    def test_confidence_helpers_park_on_garbage(self):
        from app.vision_intelligence import _confidence as v1_confidence
        from app.vision_intelligence_v4 import _confidence as v4_confidence

        self.assertEqual(v1_confidence(92), 0.92)
        self.assertEqual(v1_confidence(float("nan")), 0.0)
        self.assertEqual(v1_confidence(float("inf")), 0.0)
        self.assertEqual(v4_confidence({"confidence": 92}), 0.92)
        self.assertEqual(v4_confidence({"confidence": float("inf")}), 0.0)

    def test_raw_yolo_label_offer_dismissal_and_floor(self):
        base = {
            "text": "Special Offer Buy", "image": frame(),
            "vision_intelligence_v4": {"scene": "monetization_overlay",
                                       "confidence": 0.96},
        }
        good = {**base, "regions": [yolo_close(88)]}
        self.assertEqual(decide_popup(good).action, DISMISS)
        weak = {**base, "regions": [yolo_close(60)]}
        self.assertNotEqual(decide_popup(weak).action, DISMISS)


if __name__ == "__main__":
    unittest.main()
