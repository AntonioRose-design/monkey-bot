"""TEMPORARY CI diagnostic (remove before merge): surface failing test
names as a GitHub annotation, since job logs are not readable here."""
import subprocess
import sys
import unittest

PATTERNS = [
    "test_daily_quest_consolidation.py",
    "test_rotation_order_beard.py",
    "test_queue_health.py",
    "test_automation.py",
    "test_routine_matrix.py",
    "test_membership_entitlements.py",
    "test_membership_ui.py",
    "test_u1u2_deepscan_honesty.py",
    "test_daily_quest_overlay_switch_characters.py",
    "test_auto_failure_labeling_queue.py",
    "test_farm_command_suite.py",
    "test_commander_intent.py",
    "test_vision_verifier.py",
    "test_routine_deadlines.py",
    "test_flyer_routines.py",
    "test_direct_runtime.py",
    "test_auto_explorer.py",
]


class CiDiagTests(unittest.TestCase):
    def test_diag_suspects(self):
        failures = []
        for pattern in PATTERNS:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover",
                 "-s", "tests", "-p", pattern],
                capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout)[-2500:]
                failures.append(pattern + " :: " + tail)
        if failures:
            msg = " ||| ".join(failures)
            msg = msg.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print("::error title=CI-DIAG::" + msg[:6000], flush=True)
        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()
