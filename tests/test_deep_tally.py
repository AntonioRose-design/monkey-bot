import unittest

from app.deep_tally import parse_speed_durations, parse_tally_amount_rows, parse_deep_tally


class DeepTallyParsingTests(unittest.TestCase):
    def test_resource_quantity_total_and_box_columns(self):
        parsed = parse_tally_amount_rows(
            "Food 12,345 67,890 1.2M\nLeaf 2K 3K 4K\n"
            "Water 10 20 30\nFungus 1M 2M 3M"
        )
        self.assertEqual(parsed["food"], {
            "item_quantity": 12345, "total_resources": 67890, "total_resource_box": 1200000,
        })
        self.assertEqual(parsed["leaf"]["total_resource_box"], 4000)

    def test_speed_durations_are_normalized_to_seconds(self):
        parsed = parse_speed_durations(
            "Generic Speed ↑ 2d 3hrs 4mins\n"
            "Building Speed ↑ 1d 2hr 5min\n"
            "Research Speed ↑ 8hrs\nTraining Speed ↑ 45mins\nHeal Speed ↑ 30min"
        )
        self.assertEqual(parsed["generic speed ↑"], 183840)
        self.assertEqual(parsed["building speed ↑"], 93900)
        self.assertEqual(parsed["research speed ↑"], 28800)
        self.assertEqual(parsed["training speed ↑"], 2700)
        self.assertEqual(parsed["heal speed ↑"], 1800)

    def test_missing_rows_remain_explicitly_unknown(self):
        parsed = parse_deep_tally("Food 10 20 30", "Generic Speed ↑ 1h")
        self.assertEqual(parsed["resources"]["stamina"]["item_quantity"], None)
        self.assertEqual(parsed["speed_seconds"]["generic speed ↑"], 3600)


if __name__ == "__main__":
    unittest.main()
