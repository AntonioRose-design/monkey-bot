"""OCR second pass + RapidOCR 3.x adapter tests (fakes only, no models)."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from app import ocr_second_pass as ocr
from app.auto_harvester import AutoHarvester
from app import ui_brain


BOX = [[10, 10], [60, 10], [60, 30], [10, 30]]


class FakeNewEngine:
    """rapidocr 3.x shape: object with boxes/txts/scores."""
    def __call__(self, array):
        return SimpleNamespace(boxes=[BOX], txts=["Alliance"], scores=[0.91])


class FakeEmptyNewEngine:
    """rapidocr 3.10.1 empty detection: boxes/txts/scores all None."""

    def __call__(self, array):
        return SimpleNamespace(boxes=None, txts=None, scores=None)


class FakeOldEngine:
    """rapidocr_onnxruntime 1.4.4 shape: (rows, elapse)."""
    def __call__(self, array):
        return ([(BOX, "Alliance", 0.91)], [0.01, 0.02, 0.03])


class AdapterTests(unittest.TestCase):
    def test_new_and_old_shapes_normalize_identically(self):
        image = Image.new("RGB", (100, 100), "white")
        new = ocr.rapidocr_words_compat(image, engine=FakeNewEngine(), source="rapidocr")
        old = ocr.rapidocr_words_compat(
            image, engine=FakeOldEngine(), source="rapidocr_onnxruntime")
        for words in (new, old):
            self.assertEqual(len(words), 1)
            self.assertEqual(words[0]["text"], "Alliance")
            self.assertEqual(words[0]["raw_text"], "Alliance")
            self.assertEqual((words[0]["left"], words[0]["top"],
                              words[0]["width"], words[0]["height"]), (10, 10, 50, 20))
            self.assertEqual(words[0]["confidence"], 91.0)
            self.assertTrue(words[0]["confidence_known"])
        self.assertEqual(new[0]["source"], "rapidocr")
        self.assertEqual(old[0]["source"], "rapidocr_onnxruntime")

    def test_empty_new_engine_output_is_empty_words_not_error(self):
        # rapidocr 3.10.1 blank-frame output: boxes/txts/scores=None.
        words = ocr.rapidocr_words_compat(
            Image.new("RGB", (100, 100), "white"),
            engine=FakeEmptyNewEngine(), source="rapidocr")
        self.assertEqual(words, [])

    def test_new_engine_numpy_boxes_normalize(self):
        # Real rapidocr 3.10.1 returns boxes as a numpy array; the
        # adapter must not truthiness-test it.
        import numpy as np

        class NumpyEngine:
            def __call__(self, array):
                return SimpleNamespace(
                    boxes=np.array([BOX], dtype=float),
                    txts=["Alliance"], scores=[0.91])

        words = ocr.rapidocr_words_compat(
            Image.new("RGB", (100, 100), "white"),
            engine=NumpyEngine(), source="rapidocr")
        self.assertEqual([w["text"] for w in words], ["Alliance"])
        self.assertEqual(words[0]["confidence"], 91.0)

    def test_loader_prefers_new_package_then_falls_back(self):
        def importer(name):
            if name == "rapidocr":
                return SimpleNamespace(RapidOCR=FakeNewEngine)
            raise ImportError(name)
        engine, package = ocr.load_rapidocr_engine(importer)
        self.assertEqual(package, "rapidocr")
        self.assertIsInstance(engine, FakeNewEngine)

        def importer_old(name):
            if name == "rapidocr":
                raise ImportError(name)
            return SimpleNamespace(RapidOCR=FakeOldEngine)
        engine, package = ocr.load_rapidocr_engine(importer_old)
        self.assertEqual(package, "rapidocr_onnxruntime")

        def importer_none(name):
            raise ImportError(name)
        self.assertEqual(ocr.load_rapidocr_engine(importer_none), (None, None))

    def test_missing_score_is_honest_zero_never_fabricated(self):
        words = ocr.normalize_engine_result(
            SimpleNamespace(boxes=[BOX], txts=["Claim"], scores=[None]),
            (100, 100), "rapidocr")
        self.assertEqual(words[0]["confidence"], 0.0)
        self.assertFalse(words[0]["confidence_known"])
        self.assertEqual(ocr.normalize_engine_result(None, (100, 100)), [])
        self.assertEqual(ocr.normalize_engine_result((None, [0.1]), (100, 100)), [])


class SecondPassTests(unittest.TestCase):
    def test_enhance_upscales_roi_and_maps_boxes_back(self):
        image = Image.new("RGB", (200, 100), "white")
        seen = {}

        def fake_rapid(enhanced):
            seen["size"] = enhanced.size
            return [{"text": "Mail", "raw_text": "Mail", "left": 20, "top": 10,
                     "width": 40, "height": 20, "confidence": 88.0,
                     "confidence_known": True, "source": "rapidocr"}]

        words = ocr.second_pass_rapidocr(
            image, roi_norm=(0.5, 0.0, 1.0, 1.0), rapid_fn=fake_rapid)
        self.assertEqual(seen["size"], (200, 200))  # 100x100 ROI at 2x
        self.assertEqual((words[0]["left"], words[0]["top"]), (110, 5))
        self.assertEqual((words[0]["width"], words[0]["height"]), (20, 10))
        self.assertEqual(words[0]["pass"], 2)
        self.assertEqual(words[0]["raw_text"], "Mail")

    def test_second_pass_empty_or_error_returns_empty(self):
        image = Image.new("RGB", (100, 100), "white")
        self.assertEqual(ocr.second_pass_rapidocr(image, rapid_fn=lambda i: []), [])
        self.assertEqual(ocr.second_pass_rapidocr(image, rapid_fn=lambda i: None), [])

        def boom(_):
            raise RuntimeError("engine died")
        self.assertEqual(ocr.second_pass_rapidocr(image, rapid_fn=boom), [])

    def test_tesseract_psm11_only_with_executable_and_honest_conf(self):
        image = Image.new("RGB", (100, 100), "white")
        self.assertIsNone(ocr.tesseract_words_psm11(image, None))
        data = {"text": ["Claim", "Ghost"], "conf": ["85", "-1"],
                "left": [5, 5], "top": [5, 40], "width": [40, 40],
                "height": [12, 12]}
        words = ocr.tesseract_words_psm11(image, "tesseract", data_fn=lambda i: data)
        self.assertEqual([w["text"] for w in words], ["Claim"])
        self.assertEqual(words[0]["confidence"], 85.0)
        self.assertEqual(words[0]["source"], "tesseract_psm11")


class FuzzyTests(unittest.TestCase):
    WORD = {"left": 400, "top": 850, "width": 100, "height": 40}
    SIZE = (1000, 1000)
    CANDIDATES = ["Alliance", "Mail", "Quests", "Bag", "Claim"]

    def test_fuzzy_requires_geometry_corroboration(self):
        # No zone, no neighbours -> fail closed despite distance 1.
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Alliancc", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=90))
        hit = ocr.fuzzy_label_candidate(
            "Alliancc", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=90, expected_zone=(0.0, 0.8, 1.0, 1.0))
        self.assertEqual(hit["label"], "Alliance")
        self.assertEqual(hit["raw_text"], "Alliancc")  # raw preserved
        self.assertEqual(hit["confidence"], 90)  # unboosted
        self.assertTrue(hit["fuzzy"])

    def test_fuzzy_neighbour_anchors_and_min_count(self):
        neighbours = [{"left": 100, "top": 850, "width": 60, "height": 40},
                      {"left": 700, "top": 850, "width": 60, "height": 40}]
        hit = ocr.fuzzy_label_candidate(
            "Alliancc", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=90, neighbour_anchors=neighbours, min_neighbours=2)
        self.assertEqual(hit["corroboration"], "neighbour_anchors")
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Alliancc", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=90, neighbour_anchors=neighbours[:1], min_neighbours=2))

    def test_confidence_gate_78_kept_for_exact_and_fuzzy(self):
        zone = (0.0, 0.8, 1.0, 1.0)
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Alliance", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=77.9, expected_zone=zone))
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Alliancc", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=50, expected_zone=zone))
        exact = ocr.fuzzy_label_candidate(
            "Alliance", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=78, expected_zone=zone)
        self.assertEqual(exact["edit_distance"], 0)

    def test_fuzzy_never_spend_short_or_ambiguous(self):
        zone = (0.0, 0.8, 1.0, 1.0)
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Diamond", ["Diamonds", "Alliance"], word=self.WORD,
            image_size=self.SIZE, confidence=99, expected_zone=zone))
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Buyy", ["Buy Box", "Alliance"], word=self.WORD,
            image_size=self.SIZE, confidence=99, expected_zone=zone))
        # Short labels are too dangerous at distance 1 (Bag/Big).
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Big", self.CANDIDATES, word=self.WORD, image_size=self.SIZE,
            confidence=99, expected_zone=zone))
        # Ambiguous tie fails closed.
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Clain", ["Claim", "Plain"], word=self.WORD, image_size=self.SIZE,
            confidence=99, expected_zone=zone))
        # Distance 2 only for long labels.
        self.assertIsNone(ocr.fuzzy_label_candidate(
            "Allian", ["Alliance"], word=self.WORD, image_size=self.SIZE,
            confidence=99, expected_zone=zone))


class EmptyRapidDoesNotSuppressTesseractTests(unittest.TestCase):
    """Execution path: both live OCR callers fall through on empty RapidOCR."""

    def _fake_tesseract(self, text="Claim"):
        return SimpleNamespace(
            Output=SimpleNamespace(DICT="dict"),
            pytesseract=SimpleNamespace(tesseract_cmd=""),
            image_to_data=lambda *a, **k: {
                "text": [text], "conf": ["91"], "left": [20], "top": [30],
                "width": [80], "height": [24], "block_num": [1],
                "par_num": [1], "line_num": [1]})

    def test_auto_harvester_empty_rapidocr_reaches_tesseract(self):
        with tempfile.TemporaryDirectory() as tmp:
            harvester = AutoHarvester(Path(tmp))
            with mock.patch.object(ocr, "rapidocr_words_compat", return_value=[]), \
                 mock.patch.object(ocr, "second_pass_rapidocr", return_value=[]), \
                 mock.patch.dict(sys.modules, {"pytesseract": self._fake_tesseract()}), \
                 mock.patch.object(harvester, "_tesseract_command",
                                   return_value="fake-tesseract"):
                regions, text, status, words = harvester._ocr_scan(
                    Image.new("RGB", (200, 100), "white"), include_words=True)
        self.assertEqual(status, "available")
        self.assertEqual(text, "Claim")
        self.assertEqual(words[0]["text"], "Claim")

    def test_auto_harvester_second_pass_retry_recovers_words(self):
        retry = [{"text": "Alliance", "raw_text": "Alliance", "left": 10,
                  "top": 80, "width": 60, "height": 16, "confidence": 90.0,
                  "confidence_known": True, "source": "rapidocr_second_pass",
                  "pass": 2}]
        with tempfile.TemporaryDirectory() as tmp:
            harvester = AutoHarvester(Path(tmp))
            with mock.patch.object(ocr, "rapidocr_words_compat", return_value=[]), \
                 mock.patch.object(ocr, "second_pass_rapidocr", return_value=retry):
                regions, text, status, words = harvester._ocr_scan(
                    Image.new("RGB", (200, 100), "white"), include_words=True)
        self.assertEqual(status, "available")
        self.assertEqual(text, "Alliance")
        self.assertIn("Alliance", [r["label"] for r in regions])

    def test_ui_brain_empty_rapidocr_reaches_tesseract_psm11(self):
        fake = self._fake_tesseract("Queen")
        with mock.patch.object(ocr, "rapidocr_words_compat", return_value=[]), \
             mock.patch.object(ocr, "second_pass_rapidocr", return_value=[]), \
             mock.patch.dict(sys.modules, {"pytesseract": fake}), \
             mock.patch.object(AutoHarvester, "_tesseract_command",
                               return_value="fake-tesseract"):
            regions, text, status = ui_brain._ocr_scan_uncached(
                Image.new("RGB", (200, 100), "white"))
        self.assertEqual(status, "ready")
        self.assertEqual(text, "Queen")
        self.assertEqual(regions[0]["label"], "Queen")

    def test_fuzzy_label_flows_through_auto_harvester_with_neighbours(self):
        # Bottom-nav-like row: exact neighbours corroborate the near-miss.
        words = [
            {"text": "Quests", "raw_text": "Quests", "left": 20, "top": 880,
             "width": 80, "height": 30, "confidence": 95.0},
            {"text": "Alliancc", "raw_text": "Alliancc", "left": 300, "top": 880,
             "width": 100, "height": 30, "confidence": 90.0},
            {"text": "Mail", "raw_text": "Mail", "left": 600, "top": 880,
             "width": 60, "height": 30, "confidence": 95.0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            harvester = AutoHarvester(Path(tmp))
            with mock.patch.object(ocr, "rapidocr_words_compat", return_value=words):
                regions, text, status, raw = harvester._ocr_scan(
                    Image.new("RGB", (1000, 1000), "white"), include_words=True)
        self.assertIn("Alliance", [r["label"] for r in regions])
        self.assertIn("Alliancc", text)  # raw OCR preserved in full text
        self.assertEqual(raw[1]["raw_text"], "Alliancc")


if __name__ == "__main__":
    unittest.main()
