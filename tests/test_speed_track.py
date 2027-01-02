"""Speed-track regressions: batching, caching, wait-for-condition.

Safety invariants under test: batch validation is all-or-nothing, OCR /
template / universal caches are exact-pixel (changed input misses), and
the confident-animation shortcut never accepts a blocked frame.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import ui_brain
from app.character_switcher import CharacterSwitcher
from app.ui_brain import UIBrain
from app.vision_intelligence_v3 import VisionIntelligenceV3
from app.wait_for_condition import (
    DEFAULT_INITIAL_INTERVAL_SECONDS, DEFAULT_MAX_INTERVAL_SECONDS,
)


def _landmark(label):
    return {"label": label, "x_pct": 0.5, "y_pct": 0.5,
            "screen_width": 1080, "screen_height": 1920,
            "template_dhash": "0123456789abcdef", "confidence": 0.9}


class BatchLandmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.graph = UIBrain(root / "ui_graph.json", root / "brain.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_batch_persists_once_for_many_landmarks(self):
        calls = []
        original = self.graph._persist
        self.graph._persist = lambda **kw: (calls.append(kw), original(**kw))[1]
        result = self.graph.record_spatial_landmarks(
            "nest_hud", [_landmark(f"Anchor {i}") for i in range(12)])
        self.assertTrue(result["saved"])
        self.assertEqual(result["count"], 12)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("changed_nodes"), {"nest_hud"})
        node = self.graph.graph()["nodes"]["nest_hud"]
        self.assertEqual(len(node["spatial_landmarks"]), 12)
        # Reload from disk: compact JSON still round-trips.
        reloaded = UIBrain(self.graph.graph_path, self.graph.db_path)
        self.assertEqual(
            len(reloaded.graph()["nodes"]["nest_hud"]["spatial_landmarks"]), 12)

    def test_batch_validation_is_all_or_nothing(self):
        bad = _landmark("Bad")
        bad["template_dhash"] = "not-a-hash"
        with self.assertRaises(ValueError):
            self.graph.record_spatial_landmarks(
                "nest_hud", [_landmark("Good"), bad])
        node = self.graph.graph()["nodes"].get("nest_hud", {})
        self.assertEqual(node.get("spatial_landmarks", []), [])

    def test_single_record_still_works(self):
        saved = self.graph.record_spatial_landmark("nest_hud", _landmark("Bag"))
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["landmark"]["label"], "Bag")


class _BatchBrain:
    def __init__(self, nodes):
        self._nodes = nodes
        self.batch_calls = 0
        self.single_calls = 0

    def graph(self):
        return {"nodes": self._nodes}

    def record_spatial_landmarks(self, node_id, landmarks):
        self.batch_calls += 1
        node = self._nodes.setdefault(node_id, {})
        node.setdefault("spatial_landmarks", []).extend(
            dict(item) for item in landmarks)
        return {"saved": True, "count": len(landmarks)}

    def record_spatial_landmark(self, node_id, landmark):
        self.single_calls += 1
        return {"saved": True}


class LearnAnchorsSpeedTests(unittest.TestCase):
    def test_seeding_uses_one_batch_write(self):
        brain = _BatchBrain({"healing_pool": {
            "anchors": ["Healing Pool", "Heal Now"],
            "spatial_landmarks": [],
        }})
        image = Image.new("RGB", (320, 180), (20, 24, 30))
        regions = [
            {"label": "Healing Pool", "left": 50, "top": 18,
             "width": 90, "height": 18, "confidence": 96},
            {"label": "Heal Now", "left": 50, "top": 104,
             "width": 65, "height": 18, "confidence": 96},
        ]
        result = VisionIntelligenceV3().learn_known_screen_anchors(
            "healing_pool", image, regions, brain=brain)
        self.assertEqual(result["learned"], 2)
        self.assertEqual(brain.batch_calls, 1)
        self.assertEqual(brain.single_calls, 0)

    def test_already_seeded_anchors_return_immediately(self):
        brain = _BatchBrain({"healing_pool": {
            "anchors": ["Healing Pool"],
            "spatial_landmarks": [{
                "label": "Healing Pool", "screen_width": 320,
                "screen_height": 180}],
        }})
        image = Image.new("RGB", (320, 180), (20, 24, 30))
        regions = [{"label": "Healing Pool", "left": 50, "top": 18,
                    "width": 90, "height": 18, "confidence": 96}]
        result = VisionIntelligenceV3().learn_known_screen_anchors(
            "healing_pool", image, regions, brain=brain)
        self.assertEqual(result["learned"], 0)
        self.assertEqual(result["reason"], "anchors_already_seeded")
        self.assertEqual(brain.batch_calls, 0)


class OcrCacheTests(unittest.TestCase):
    def test_exact_pixel_cache_and_change_misses(self):
        ui_brain._OCR_CACHE.clear()
        calls = []

        def fake_uncached(image):
            calls.append(image.size)
            return ([{"label": "Claim"}], "Claim", "rapidocr_ready")

        image = Image.new("RGB", (40, 20), (10, 20, 30))
        with patch.object(ui_brain, "_ocr_scan_uncached", fake_uncached):
            first = ui_brain._ocr_scan(image)
            second = ui_brain._ocr_scan(image.copy())
            changed = image.copy()
            changed.putpixel((0, 0), (200, 0, 0))
            ui_brain._ocr_scan(changed)
        self.assertEqual(len(calls), 2)  # identical pixels served from cache
        self.assertEqual(first[1], second[1])
        # Cached payloads are copies: mutating one cannot poison the cache.
        first[0][0]["label"] = "Mutated"
        with patch.object(ui_brain, "_ocr_scan_uncached", fake_uncached):
            again = ui_brain._ocr_scan(image)
        self.assertEqual(again[0][0]["label"], "Claim")


class TemplateCacheTests(unittest.TestCase):
    def test_score_cache_and_listing(self):
        from app.auto_harvester import AutoHarvester
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(root=Path(folder) / "lib")
            template = harvester.buttons_dir / "nest_bag_1.png"
            Image.new("RGB", (30, 20), (0, 120, 0)).save(template)
            calls = []

            def fake_match(image, region, path):
                calls.append(str(path))
                return {"score": 0.91, "scale": 1.0, "method": "Template"}

            image = Image.new("RGB", (200, 200), (0, 0, 0))
            region = {"label": "Bag", "left": 10, "top": 10,
                      "width": 30, "height": 20}
            with patch("app.vision_intelligence_v4.multi_scale_pyramid_match",
                       fake_match):
                first = harvester._template_score(
                    "slot", image, dict(region), fingerprint="fp1")
                second = harvester._template_score(
                    "slot", image, dict(region), fingerprint="fp1")
                third = harvester._template_score(
                    "slot", image, dict(region), fingerprint="fp2")
            self.assertEqual((first, second, third), (0.91, 0.91, 0.91))
            self.assertEqual(len(calls), 2)  # fp1 repeat cached, fp2 fresh


class WaitForHudTests(unittest.TestCase):
    def test_returns_as_soon_as_hud_verifies(self):
        sleeps = []
        now = [0.0]
        switcher = CharacterSwitcher(
            sleeper=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
            clock=lambda: now[0])
        frames = [
            {"lines": [{"text": "Loading"}]},
            {"lines": [{"text": "More"}, {"text": "Bag"}]},
        ]
        switcher._capture = lambda *a: frames.pop(0)
        hud = switcher._wait_for_hud("slot", "adb", "serial")
        self.assertTrue(switcher._looks_like_hud(hud))
        self.assertEqual(sleeps, [0.4])  # poll, not the old fixed 5s

    def test_deadline_preserved_when_hud_never_appears(self):
        sleeps = []
        now = [0.0]
        switcher = CharacterSwitcher(
            sleeper=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
            clock=lambda: now[0])
        switcher._capture = lambda *a: {"lines": [{"text": "Loading"}]}
        hud = switcher._wait_for_hud("slot", "adb", "serial")
        self.assertFalse(switcher._looks_like_hud(hud))
        self.assertAlmostEqual(sum(sleeps), 5.0)


class ConfidentAnimationTests(unittest.TestCase):
    def _predicate(self, *, blocked=False, confidence=0.9):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        captured = {}

        class _V4:
            def verify_transition(self, expected, actual, source, conf):
                return {"matched": True, "interruption": False}

        executor.vision_intelligence_v4 = _V4()

        def fake_wait(instance_id, adb_path, adb_serial, predicate, **kw):
            captured["predicate"] = predicate
            from app.wait_for_condition import WaitResult
            return WaitResult({"fingerprint": "after"}, 0.0, 1)

        executor._wait_for_condition = fake_wait
        executor._wait_post_tap(
            "slot", "adb", "serial", before={"fingerprint": "before"},
            expected_scene="gift_center", source_scene="nest_hud",
            require_transition=True, timeout=8.0)
        after = {
            "fingerprint": "after",
            "vision_intelligence_v3": {"temporal_state": "Transitioning"},
            "vision_intelligence_v4": {"scene": "gift_center",
                                       "confidence": confidence},
            "vision_intelligence": {"blocked": blocked, "ambiguous": False},
            "regions": [], "text": "",
        }
        return captured["predicate"](after)

    def test_confident_match_settles_despite_animation(self):
        self.assertTrue(self._predicate())

    def test_blocked_frame_never_takes_shortcut(self):
        self.assertFalse(self._predicate(blocked=True))

    def test_low_confidence_still_waits(self):
        self.assertFalse(self._predicate(confidence=0.6))


class WaitIntervalTests(unittest.TestCase):
    def test_poll_intervals_tightened(self):
        self.assertLessEqual(DEFAULT_INITIAL_INTERVAL_SECONDS, 0.12)
        self.assertLessEqual(DEFAULT_MAX_INTERVAL_SECONDS, 0.40)


if __name__ == "__main__":
    unittest.main()
