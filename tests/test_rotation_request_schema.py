import unittest
from pydantic import ValidationError

from app.main import RotationStart


class RotationStartRequestTests(unittest.TestCase):
    def test_large_queued_fleet_and_requested_concurrency_are_accepted(self):
        payload = RotationStart(
            instance_ids=[f"ldplayer-{index}" for index in range(5000)],
            max_concurrent_slots=500,
        )
        self.assertEqual(len(payload.instance_ids), 5000)
        self.assertEqual(payload.max_concurrent_slots, 500)

    def test_queue_selection_guardrail_rejects_more_than_5000(self):
        with self.assertRaises(ValidationError):
            RotationStart(
                instance_ids=[f"ldplayer-{index}" for index in range(5001)],
                max_concurrent_slots=10,
            )

    def test_requested_concurrency_guardrail_rejects_more_than_500(self):
        with self.assertRaises(ValidationError):
            RotationStart(instance_ids=["ldplayer-1"], max_concurrent_slots=501)

    def test_empty_queue_is_rejected(self):
        with self.assertRaises(ValidationError):
            RotationStart(instance_ids=[], max_concurrent_slots=1)


if __name__ == "__main__":
    unittest.main()
