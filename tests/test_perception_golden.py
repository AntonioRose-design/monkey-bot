"""Golden-screen harness: fixture inspections -> expected decisions.

Failure injection is covered by fixture design: popup mid-routine
(announcement/offer/reward), low-confidence OCR (close at 55 parks),
stale/unknown frame (unknown modal never taps OK).  Real captured
screens extend tests/golden/cases.json -- see tests/golden/README.md.
"""
import json
import unittest
from pathlib import Path

from app.perception import Perception
from app.popup_interrupter import decide_popup

CASES_PATH = Path(__file__).parent / "golden" / "cases.json"


def load_cases():
    payload = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    return payload["cases"]


class GoldenScreenTests(unittest.TestCase):
    def test_golden_cases(self):
        cases = load_cases()
        self.assertGreaterEqual(len(cases), 5)
        perception = Perception()
        for case in cases:
            with self.subTest(case=case["name"]):
                inspection = case["inspection"]
                expected = case["expected"]
                result = perception.perceive(inspection=inspection)
                self.assertEqual(result.scene, expected["scene"])
                decision = decide_popup(inspection)
                self.assertEqual(decision.popup_class, expected["popup_class"])
                self.assertEqual(decision.action, expected["popup_action"])
                control_label = None
                if decision.control is not None:
                    control_label = decision.control.get("label")
                self.assertEqual(control_label, expected["safe_control"])
                # Safety invariant across every golden screen: a dismissal
                # control is never a forbidden/purchase label.
                if control_label:
                    self.assertNotIn(
                        control_label.casefold(),
                        {"buy now", "buy", "purchase", "confirm", "ok", "claim"},
                    )


if __name__ == "__main__":
    unittest.main()
