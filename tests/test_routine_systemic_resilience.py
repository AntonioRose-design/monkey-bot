"""Systemic routine resilience (Antonio, 2026-12-25): single canonical
ADB serial + reconnect, OCR-empty template fallback, no empty-OCR cache.
(Exit-Cancel/no-Back #248, capture dedupe/Stop #250, one Daily Quest
#251 are separate PRs.)"""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.adb_transport import canonical_adb_serial
from app.auto_harvester import AutoHarvester
from app.emulator_scanner import ldplayer_expected_adb_serials


def _png(color=(40, 60, 90), size=(320, 180)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class CanonicalSerialTests(unittest.TestCase):
    def test_emulator_form_canonicalizes_to_tcp(self):
        self.assertEqual(canonical_adb_serial("emulator-5558"), "127.0.0.1:5559")
        self.assertEqual(canonical_adb_serial("127.0.0.1:5559"), "127.0.0.1:5559")
        self.assertEqual(canonical_adb_serial("localhost:5559"), "127.0.0.1:5559")

    def test_ldplayer_candidates_tcp_first(self):
        self.assertEqual(ldplayer_expected_adb_serials(2),
                         ("127.0.0.1:5559", "emulator-5558"))

    def test_harvester_serial_canonical(self):
        self.assertEqual(AutoHarvester._serial("emulator-5558"), "127.0.0.1:5559")


class OcrFallbackTests(unittest.TestCase):
    def test_empty_ocr_not_cached_and_template_fallback_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            harvester = AutoHarvester(root=Path(tmp))
            template_region = [{"label": "Quests", "left": 10, "top": 150,
                                "width": 60, "height": 20, "confidence": 90,
                                "source": "template_fallback"}]
            with patch.object(harvester, "_ocr_scan",
                              return_value=([], "", "available", [])), \
                 patch.object(harvester, "_template_fallback_regions",
                              return_value=template_region):
                result = harvester.inspect_live_frame("inst", _png())
            self.assertEqual([r["label"] for r in result["regions"]], ["Quests"])
            self.assertIn("template_fallback", result["ocr_status"])
            # Empty OCR must not poison the perception cache.
            with patch.object(harvester, "_ocr_scan",
                              return_value=([], "", "available", [])), \
                 patch.object(harvester, "_template_fallback_regions",
                              return_value=[]):
                empty = harvester.inspect_live_frame("inst", _png((1, 2, 3)))
            self.assertEqual(empty["regions"], [])
            self.assertFalse(empty["perception"]["cache_hit"])


if __name__ == "__main__":
    unittest.main()
