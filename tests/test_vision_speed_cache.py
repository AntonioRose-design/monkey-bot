"""Vision speed: CLAHE/template-signature caching must not change scores.

Template scoring (auto_harvester._template_score) runs
multi_scale_pyramid_match for up to 20 templates per OCR region.  It used
to re-open + pure-Python-CLAHE the template file and re-CLAHE the
identical candidate crop on every call (~16s for one region x 20
templates in local measurement).  These tests pin the two properties
that make the speedup safe: byte-identical CLAHE output vs the Python
reference, and cache invalidation when a template file changes.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from app import template_matcher as matcher
from app import vision_intelligence_v4 as v4


def _noise_image(rng, width, height):
    return Image.fromarray(
        rng.integers(0, 255, (height, width, 3), dtype=np.uint8))


class ClaheEquivalenceTests(unittest.TestCase):
    def test_numpy_clahe_is_byte_identical_to_python_reference(self):
        rng = np.random.default_rng(3)
        for width, height in ((317, 119), (64, 64), (8, 8), (3, 5),
                              (100, 37), (640, 200)):
            for kind in range(3):
                if kind == 0:
                    image = _noise_image(rng, width, height)
                elif kind == 1:
                    arr = np.full((height, width, 3), 128, dtype=np.uint8)
                    arr[height // 2:] = 200
                    image = Image.fromarray(arr)
                else:
                    arr = np.tile(
                        np.linspace(0, 255, width, dtype=np.uint8),
                        (height, 1))[:, :, None].repeat(3, 2)
                    image = Image.fromarray(arr)
                for grid, clip in ((8, 2.0), (4, 1.0), (16, 4.0)):
                    with self.subTest(size=(width, height), kind=kind,
                                      grid=grid, clip=clip):
                        self.assertEqual(
                            v4._clahe_grayscale(
                                image, grid_size=grid, clip_limit=clip
                            ).tobytes(),
                            v4._clahe_grayscale_python(
                                image, grid_size=grid, clip_limit=clip
                            ).tobytes(),
                        )

    def test_edge_correlation_identical_and_constant(self):
        rng = np.random.default_rng(5)
        signature = v4._edge_signature(_noise_image(rng, 120, 60))
        correlation, mae_score = v4._edge_correlation(signature, signature)
        self.assertAlmostEqual(correlation, 1.0, places=9)
        self.assertAlmostEqual(mae_score, 1.0, places=9)
        flat = Image.new("L", (64, 64), 90)
        correlation, mae_score = v4._edge_correlation(flat, flat)
        self.assertEqual(correlation, 0.0)
        self.assertAlmostEqual(mae_score, 1.0, places=9)


class TemplateSignatureCacheTests(unittest.TestCase):
    def setUp(self):
        v4._template_signature_cache.clear()
        v4._candidate_signature_cache.clear()
        self.addCleanup(v4._template_signature_cache.clear)
        self.addCleanup(v4._candidate_signature_cache.clear)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        rng = np.random.default_rng(7)
        self.screen = _noise_image(rng, 900, 1600)
        self.region = {"label": "Quests", "left": 340, "top": 1400,
                       "width": 220, "height": 70}
        self.templates = []
        for index in range(3):
            path = Path(self.temp_dir.name) / f"quests_{index}.png"
            _noise_image(rng, 320, 100).save(path)
            self.templates.append(path)

    def test_candidate_and_template_signatures_computed_once(self):
        real = v4._edge_signature
        with patch.object(v4, "_edge_signature", wraps=real) as counted:
            first = [v4.multi_scale_pyramid_match(
                self.screen, self.region, path) for path in self.templates]
            # 3 template signatures + 7 candidate scales, not 3 x (1 + 7).
            self.assertEqual(counted.call_count, 3 + 7)
            second = [v4.multi_scale_pyramid_match(
                self.screen, self.region, path) for path in self.templates]
            self.assertEqual(counted.call_count, 3 + 7)
        self.assertEqual(first, second)

    def test_changed_template_file_invalidates_cached_signature(self):
        path = self.templates[0]
        before = v4.multi_scale_pyramid_match(self.screen, self.region, path)
        # Replace the template with the exact candidate crop at scale 1.0
        # geometry (region expanded 1.44x / 1.70x around its center).
        crop = self.screen.crop((340 + 110 - 158, 1400 + 35 - 60,
                                 340 + 110 + 159, 1400 + 35 + 60))
        crop.save(path)
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        after = v4.multi_scale_pyramid_match(self.screen, self.region, path)
        self.assertGreater(after["score"], before["score"])
        self.assertGreater(after["score"], 0.9)


class TemplatePyramidCacheTests(unittest.TestCase):
    def setUp(self):
        matcher._TEMPLATE_PYRAMID_CACHE.clear()
        self.addCleanup(matcher._TEMPLATE_PYRAMID_CACHE.clear)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        patcher = patch.object(matcher, "TEMPLATE_DIR",
                               Path(self.temp_dir.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        rng = np.random.default_rng(11)
        self.screen = _noise_image(rng, 540, 960)
        for name in ("alpha", "beta"):
            _noise_image(rng, 48, 48).save(
                Path(self.temp_dir.name) / f"{name}.png")

    def test_alternating_templates_do_not_thrash_pyramid_cache(self):
        real_imread = matcher.cv2.imread
        with patch.object(matcher.cv2, "imread", wraps=real_imread) as read:
            for _ in range(3):
                matcher.match_template_multiscale(self.screen, "alpha")
                matcher.match_template_multiscale(self.screen, "beta")
            # One read per template total; the old clear-on-insert cache
            # re-read on every alternation (6 reads).
            self.assertEqual(read.call_count, 2)


if __name__ == "__main__":
    unittest.main()
