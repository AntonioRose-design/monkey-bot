import unittest
from pydantic import ValidationError

from app.main import RotationStart


class RotationStartRequestTests(unittest.TestCase):
    def test_queue_and_requested_concurrency_have_no_arbitrary_product_ceiling(self):
        payload = RotationStart(
            instance_ids=[f"ldplayer-{index}" for index in range(6001)],
            max_concurrent_slots=10**9,
        )
        self.assertEqual(len(payload.instance_ids), 6001)
        self.assertEqual(payload.max_concurrent_slots, 10**9)


    def test_requested_concurrency_rejects_boolean_and_numeric_strings(self):
        for invalid in (True, "12", 1.5):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValidationError):
                    RotationStart(instance_ids=["ldplayer-1"], max_concurrent_slots=invalid)

    def test_empty_queue_is_rejected(self):
        with self.assertRaises(ValidationError):
            RotationStart(instance_ids=[], max_concurrent_slots=1)


if __name__ == "__main__":
    unittest.main()
