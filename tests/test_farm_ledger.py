import unittest

from app.farm_ledger import parse_farm_ocr, parse_vip_level


class FarmLedgerVipParsingTests(unittest.TestCase):
    def test_vip_level_is_extracted_only_from_explicit_valid_labels(self):
        self.assertEqual(parse_vip_level("VIP Level 1"), 1)
        self.assertEqual(parse_vip_level("VIP Lv. 16"), 16)
        self.assertEqual(parse_farm_ocr("Food 2,000\nVIP Level: 12")["vip_level"], 12)
        for value in ("VIP Level 0", "VIP Level 17", "Level 16", "VIP unknown"):
            with self.subTest(value=value):
                self.assertIsNone(parse_vip_level(value))
                self.assertIsNone(parse_farm_ocr(value)["vip_level"])


if __name__ == "__main__":
    unittest.main()
