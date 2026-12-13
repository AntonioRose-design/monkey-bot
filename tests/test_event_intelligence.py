import unittest
from datetime import datetime, timedelta, timezone

from app.event_intelligence import (
    classify_objective_status,
    parse_reset_countdown,
)


class EventIntelligenceTests(unittest.TestCase):
    def test_reset_countdown_parser_handles_days_hours_minutes_and_clock(self):
        self.assertEqual(parse_reset_countdown("Event ends in 1d 2h 3m"), 93780)
        self.assertEqual(parse_reset_countdown("Reset in 3h 15m"), 11700)
        self.assertEqual(parse_reset_countdown("Ends in 25m"), 1500)
        self.assertEqual(parse_reset_countdown("Reset: 01:30:00"), 5400)
        self.assertIsNone(parse_reset_countdown("Event countdown not visible"))

    def test_objective_states_are_distinguished_from_screen_evidence(self):
        self.assertEqual(classify_objective_status("", {"status": "completed"})[0], "Completed")
        self.assertEqual(classify_objective_status("", {"status": "in_progress"})[0], "In Progress")
        self.assertEqual(classify_objective_status("Locked", {})[0], "Locked")
        self.assertEqual(classify_objective_status("", {}, resource_blocked=True)[0],
                         "Blocked by Resource Guardian")
        self.assertEqual(classify_objective_status("", {}, enabled=False)[0], "Disabled in Matrix")
        self.assertEqual(classify_objective_status("Event card visible", {})[0],
                         "Available / Incomplete")

    def test_resource_blocked_status_requires_resource_evidence(self):
        self.assertEqual(
            classify_objective_status("", {"status": "blocked", "reason": "Resource Guardian reserve floor"} )[0],
            "Blocked by Resource Guardian",
        )
        self.assertEqual(
            classify_objective_status("", {"status": "blocked", "reason": "Waiting for next stage"} )[0],
            "Available / Incomplete",
        )


if __name__ == "__main__":
    unittest.main()
