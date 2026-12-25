import unittest
from app.macro_replay_gate import ReplayGate, validate_macro, proof_criteria

class MacroGateTests(unittest.TestCase):
    def test_macro_requires_proof_no_blind(self):
        self.assertTrue(validate_macro([
            {"target": "Alliance Tech", "destination_proof": "tech screen"},
            {"target": "Donate", "destination_proof": "outcome counter",
             "spend": True, "spend_guard": "resource only"}])["valid"])
        bad = validate_macro([{"target": "", "blind_coordinate": True}])
        self.assertFalse(bad["valid"])

    def test_three_clean_replays_proven_failure_resets(self):
        gate = ReplayGate()
        for _ in range(2):
            verdict = gate.record("daily_quest", success=True)
        self.assertFalse(verdict["proven"])
        verdict = gate.record("daily_quest", success=True)
        self.assertTrue(verdict["proven"])
        verdict = gate.record("daily_quest", success=False,
                              failure_code="alliance_tech_donate_not_found")
        self.assertFalse(verdict["proven"])
        self.assertEqual(verdict["clean_streak"], 0)

    def test_proof_criteria_honest(self):
        criteria = proof_criteria("arena")
        self.assertEqual(criteria["required_clean_replays"], 3)
        self.assertIn("green CI", criteria["not_proof"])

if __name__ == "__main__":
    unittest.main()
