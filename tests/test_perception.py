"""Perception facade: calibration, decisions, cache, ROI, speed."""
import time
import unittest

from PIL import Image, ImageDraw

from app.perception import (
    ACT_CONFIDENCE,
    SAFE_CONTROL_MIN_CONFIDENCE,
    VERIFY_CONFIDENCE,
    Decision,
    Perception,
    PerceptionCache,
    calibrate_confidence,
    decide,
    frame_fingerprint,
    normalize_confidence,
    scene_of_inspection,
)


def _image(color=(20, 40, 60), box=None):
    image = Image.new("RGB", (960, 540), color)
    if box:
        ImageDraw.Draw(image).rectangle(box, fill=(240, 240, 240))
    return image


def _ocr(regions, text=""):
    calls = {"count": 0}

    def run(image):
        calls["count"] += 1
        return [dict(r) for r in regions], text, "ok"

    return run, calls


def _scene(name="nest_overview", confidence=0.93):
    return lambda image, regions, text: {
        "scene": name,
        "confidence": confidence,
        "candidates": [{"scene": name, "confidence": confidence,
                        "evidence": ["synthetic"]}],
    }


class ConfidenceScaleTests(unittest.TestCase):
    def test_normalizes_every_legacy_dialect(self):
        self.assertEqual(normalize_confidence(92), 0.92)       # OCR percent
        self.assertEqual(normalize_confidence(0.92), 0.92)     # v4/YOLO unit
        self.assertEqual(normalize_confidence(100), 1.0)
        self.assertEqual(normalize_confidence(150), 1.0)       # clamped
        self.assertEqual(normalize_confidence(-5), 0.0)
        self.assertEqual(normalize_confidence(None), 0.0)
        self.assertEqual(normalize_confidence("junk"), 0.0)
        self.assertEqual(normalize_confidence(float("nan")), 0.0)

    def test_calibration_blends_reliability(self):
        self.assertEqual(calibrate_confidence(90), 0.9)
        # 0.7*0.9 + 0.3*0.5 = 0.78: a shaky track record demotes act->verify.
        self.assertEqual(calibrate_confidence(90, reliability=0.5), 0.78)
        self.assertEqual(decide(calibrate_confidence(90, reliability=0.5)),
                         Decision.VERIFY)

    def test_decision_bands(self):
        self.assertEqual(decide(ACT_CONFIDENCE), Decision.ACT)
        self.assertEqual(decide(0.85), Decision.VERIFY)
        self.assertEqual(decide(VERIFY_CONFIDENCE), Decision.VERIFY)
        self.assertEqual(decide(0.69), Decision.PARK)
        self.assertEqual(decide(0), Decision.PARK)

    def test_safety_critical_raises_park_floor(self):
        # 0.75 is verify-worthy for a read, park for a dismissal.
        self.assertEqual(decide(0.75), Decision.VERIFY)
        self.assertEqual(decide(0.75, safety_critical=True), Decision.PARK)
        self.assertEqual(decide(SAFE_CONTROL_MIN_CONFIDENCE, safety_critical=True),
                         Decision.VERIFY)


class PerceptionFacadeTests(unittest.TestCase):
    def test_perceive_normalizes_regions_and_scene(self):
        ocr, _ = _ocr([
            {"label": "Mail", "left": 700, "top": 480, "width": 80,
             "height": 40, "confidence": 94},
            {"label": "Close", "left": 430, "top": 420, "width": 100,
             "height": 48, "confidence": 0.92},
        ], text="Mail Close")
        result = Perception(ocr_fn=ocr, scene_fn=_scene()).perceive(_image())
        self.assertEqual(result.scene, "nest_overview")
        self.assertEqual(result.confidence, 0.93)
        self.assertEqual(result.decision, Decision.ACT)
        self.assertEqual(result.find(["mail"]).confidence, 0.94)
        self.assertEqual([r.label for r in result.safe_controls()], ["Close"])
        inspection = result.to_inspection()
        self.assertEqual(inspection["vision_intelligence_v4"]["scene"],
                         "nest_overview")
        self.assertEqual(inspection["regions"][0]["confidence"], 94.0)

    def test_safe_controls_never_include_forbidden_or_low_confidence(self):
        ocr, _ = _ocr([
            {"label": "Buy now", "left": 1, "top": 1, "width": 90,
             "height": 40, "confidence": 99},
            {"label": "OK", "left": 1, "top": 60, "width": 90,
             "height": 40, "confidence": 99},
            {"label": "Close", "left": 1, "top": 120, "width": 90,
             "height": 40, "confidence": 79},
        ])
        result = Perception(ocr_fn=ocr, scene_fn=_scene()).perceive(_image())
        self.assertEqual(result.safe_controls(), ())

    def test_from_legacy_inspection(self):
        result = Perception().perceive(inspection={
            "text": "Queen",
            "vision_intelligence_v4": {"scene": "nest_overview", "confidence": 0.88},
            "regions": [{"label": "Queen", "left": 1, "top": 2, "width": 60,
                         "height": 30, "confidence": 91}],
        })
        self.assertEqual(result.scene, "nest_overview")
        self.assertEqual(result.decision, Decision.VERIFY)
        self.assertEqual(scene_of_inspection(result), "nest_overview")
        self.assertEqual(scene_of_inspection(
            {"vision_intelligence": {"screen_state": "nest_hud"}}), "nest_hud")

    def test_low_confidence_emits_telemetry_event(self):
        events = []
        ocr, _ = _ocr([], text="")
        Perception(ocr_fn=ocr, scene_fn=_scene("unknown", 0.3),
                   event_sink=events.append).perceive(_image())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "perception_low_confidence")
        self.assertEqual(events[0]["decision"], "park")

    def test_detector_regions_merge(self):
        ocr, _ = _ocr([])
        detect = lambda image: [{"label": "popup_close_x", "left": 880,
                                 "top": 20, "width": 40, "height": 40,
                                 "confidence": 88, "source": "yolo11n_onnx"}]
        result = Perception(ocr_fn=ocr, scene_fn=_scene(),
                            detect_fn=detect).perceive(_image())
        self.assertEqual(result.regions[0].source, "yolo11n_onnx")
        self.assertEqual(result.sources["detector_regions"], 1)


class CacheAndSpeedTests(unittest.TestCase):
    def test_unchanged_frame_skips_ocr_changed_frame_does_not(self):
        ocr, calls = _ocr([{"label": "Mail", "left": 1, "top": 1,
                            "width": 50, "height": 30, "confidence": 95}])
        perception = Perception(ocr_fn=ocr, scene_fn=_scene())
        frame = _image()
        first = perception.perceive(frame)
        second = perception.perceive(frame)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(calls["count"], 1)  # OCR saved on the poll
        changed = perception.perceive(_image(box=(100, 100, 500, 300)))
        self.assertFalse(changed.cache_hit)
        self.assertEqual(calls["count"], 2)  # never stale after change

    def test_invalidate_and_ttl(self):
        now = [100.0]
        cache = PerceptionCache(ttl_seconds=2.0, clock=lambda: now[0])
        ocr, calls = _ocr([])
        perception = Perception(ocr_fn=ocr, scene_fn=_scene(), cache=cache,
                                clock=lambda: now[0])
        perception.perceive(_image())
        perception.invalidate()  # executor tap boundary
        perception.perceive(_image())
        self.assertEqual(calls["count"], 2)
        now[0] += 3.0  # past TTL: evidence is stale, re-perceive
        perception.perceive(_image())
        self.assertEqual(calls["count"], 3)

    def test_roi_ocr_offsets_coordinates_and_caches_separately(self):
        seen_sizes = []

        def ocr(image):
            seen_sizes.append(image.size)
            return ([{"label": "Close", "left": 10, "top": 10, "width": 50,
                      "height": 30, "confidence": 95}], "Close", "ok")

        perception = Perception(ocr_fn=ocr, scene_fn=_scene())
        result = perception.perceive(_image(), roi=(0.5, 0.5, 1.0, 1.0))
        self.assertEqual(seen_sizes, [(480, 270)])  # quarter-frame OCR
        self.assertEqual(result.regions[0].left, 490.0)  # offset to full frame
        self.assertEqual(result.regions[0].top, 280.0)

    def test_fingerprint_stable_and_sensitive(self):
        self.assertEqual(frame_fingerprint(_image()), frame_fingerprint(_image()))
        self.assertNotEqual(frame_fingerprint(_image()),
                            frame_fingerprint(_image(box=(0, 0, 400, 200))))

    def test_cached_poll_is_fast(self):
        # Synthetic benchmark: 200 cached polls must be far cheaper than
        # 200 OCR passes; assert an absolute ceiling, not a ratio, so CI
        # noise cannot flake it.
        ocr, calls = _ocr([{"label": "Mail", "left": 1, "top": 1,
                            "width": 50, "height": 30, "confidence": 95}])
        perception = Perception(ocr_fn=ocr, scene_fn=_scene())
        frame = _image()
        perception.perceive(frame)
        started = time.perf_counter()
        for _ in range(200):
            perception.perceive(frame)
        elapsed = time.perf_counter() - started
        self.assertEqual(calls["count"], 1)
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
