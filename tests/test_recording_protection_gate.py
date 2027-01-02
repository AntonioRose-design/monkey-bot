"""Gate tests: protected recording routines (Beard 2027-01-02).

Failing case must be blocked and passing case let through at every
layer: storage, API, card, replay, and proof verdict. The protected
set names real CATALOG keys only; dead aliases protect nothing.
"""
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from app.automation import CATALOG
from app import visual_routine_recorder as recorder
from app.run_verdict import (
    PROTECTED_RECORDING_ROUTINES as VERDICT_PROTECTED,
    build_verdict,
    productive_requirement,
)

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = recorder.PROTECTED_RECORDING_ROUTINES
EXPECTED = {
    "shield", "host_rally", "join_rally", "hunt_predator",
    "arena", "dark_cavern", "in_game_quiz",
}


def verdict(key, result):
    return build_verdict(
        run_id="gate", routine_key=key, instance_id="oz",
        outcome="success", label="ok", duration_ms=1000, result=result)


class ProtectedSetTests(unittest.TestCase):
    def test_set_names_real_catalog_keys_only(self):
        self.assertEqual(set(PROTECTED), EXPECTED)
        self.assertTrue(PROTECTED <= set(CATALOG))
        self.assertNotIn("rally", PROTECTED)
        self.assertNotIn("hunt", PROTECTED)

    def test_verdict_and_card_copies_match(self):
        self.assertEqual(set(VERDICT_PROTECTED), set(PROTECTED))
        html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
        match = re.search(
            r"PROTECTED_RECORDING_ROUTINES=new Set\(\[([^\]]+)\]\)", html)
        self.assertIsNotNone(match)
        card_keys = set(re.findall(r"'([a-z_]+)'", match.group(1)))
        self.assertEqual(card_keys, set(PROTECTED))
        # Card renders no Record button for protected keys and both
        # recording handlers refuse them.
        self.assertIn("PROTECTED_RECORDING_ROUTINES.has(key)?''", html)
        self.assertGreaterEqual(
            html.count("PROTECTED_RECORDING_ROUTINES.has("), 3)


class StorageAndApiGateTests(unittest.TestCase):
    def test_append_step_blocks_every_protected_key(self):
        for key in sorted(PROTECTED):
            with self.assertRaisesRegex(ValueError, "Recording blocked"):
                recorder.append_step(key, None, None, 1, 1)

    def test_api_blocks_protected_before_capture(self):
        from fastapi import HTTPException
        from app.main import RoutineRecordingTap, record_routine_tap
        payload = RoutineRecordingTap(instance_id="oz", x=1, y=1)
        for key in sorted(PROTECTED):
            with self.assertRaises(HTTPException) as ctx:
                record_routine_tap(key, payload)
            self.assertEqual(ctx.exception.status_code, 403, key)

    def test_api_unknown_slot_still_404(self):
        from fastapi import HTTPException
        from app.main import RoutineRecordingTap, record_routine_tap
        payload = RoutineRecordingTap(instance_id="oz", x=1, y=1)
        for dead in ("rally", "hunt"):
            with self.assertRaises(HTTPException) as ctx:
                record_routine_tap(dead, payload)
            self.assertEqual(ctx.exception.status_code, 404, dead)


class ReplayGateTests(unittest.TestCase):
    def _replay(self, key, steps):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        recording = {"steps": steps} if steps else None
        with patch.object(recorder, "get_recording",
                          return_value=recording):
            return executor._execute_saved_visual_recording(
                {"routine_key": key}, {"id": "oz"}, "adb", "serial")

    def test_replay_refused_for_every_protected_key(self):
        for key in sorted(PROTECTED):
            result = self._replay(key, [{"norm_x": 0.5, "norm_y": 0.5}])
            self.assertIs(result["success"], False, key)
            self.assertEqual(result["completed_steps"], 0, key)
            self.assertIn("protected", result["reason"], key)

    def test_no_recording_passes_through_to_body(self):
        for key in sorted(PROTECTED) + ["base_rewards"]:
            self.assertIsNone(self._replay(key, []), key)


class VerdictGateTests(unittest.TestCase):
    def test_completed_steps_alone_earns_no_credit(self):
        for key in sorted(PROTECTED):
            result = {"executor": "saved_visual_recording",
                      "completed_steps": 5, "taps": [1, 2, 3, 4, 5],
                      "verified": True}
            _req, met, _attempted = productive_requirement(key, result)
            self.assertFalse(met, key)
            v = verdict(key, result)
            self.assertFalse(v["proof_credit"], key)
            self.assertFalse(v["counts_toward_proof"], key)

    def test_completed_steps_alone_no_credit_even_without_executor(self):
        # Historical rows may lack the executor tag; the tap count
        # still cannot satisfy a confirmation routine.
        for key in ("host_rally", "join_rally", "hunt_predator",
                    "arena", "dark_cavern", "in_game_quiz"):
            _req, met, _a = productive_requirement(
                key, {"completed_steps": 5})
            self.assertFalse(met, key)

    def test_replay_never_earns_credit_even_with_outcome_text(self):
        result = {"executor": "saved_visual_recording",
                  "completed_steps": 5,
                  "outcome_evidence": ["march_dispatched"]}
        _req, met, _a = productive_requirement("host_rally", result)
        self.assertFalse(met)

    def test_real_outcome_evidence_still_earns_credit(self):
        # Passing case: a guarded body result with outcome evidence.
        for key in ("host_rally", "hunt_predator", "arena",
                    "dark_cavern"):
            result = {"executor": "windows_adb", "diamond_spend": 0,
                      "outcome_evidence": ["verified_outcome"]}
            _req, met, _a = productive_requirement(key, result)
            self.assertTrue(met, key)
            self.assertTrue(verdict(key, result)["proof_credit"], key)

    def test_unprotected_replay_also_earns_no_credit(self):
        result = {"executor": "saved_visual_recording",
                  "completed_steps": 3}
        _req, met, _a = productive_requirement("base_rewards", result)
        self.assertFalse(met)
        # Real claim evidence from a guarded body still passes.
        result = {"executor": "windows_adb", "claims": 2,
                  "diamond_spend": 0}
        self.assertTrue(verdict("base_rewards", result)["proof_credit"])


class DependabotGateTests(unittest.TestCase):
    def test_ignore_rules_block_numpy_and_opencv_traps(self):
        text = (ROOT / ".github/dependabot.yml").read_text(
            encoding="utf-8")
        for name, versions in (("numpy", '">=2.5"'),
                               ("opencv-python", '">=5"'),
                               ("opencv-python-headless", '">=5"')):
            self.assertIn(f'dependency-name: "{name}"', text)
            self.assertIn(f"versions: [{versions}]", text)


if __name__ == "__main__":
    unittest.main()


class AllCatalogReplayGateTests(unittest.TestCase):
    """Lane G defect 1: the hole was 38 keys, not 3."""

    def test_replay_result_earns_zero_credit_all_49_keys(self):
        self.assertEqual(len(CATALOG), 49)
        for key in sorted(CATALOG):
            for result in (
                    {"executor": "saved_visual_recording",
                     "success": True, "verified": True,
                     "completed_steps": 3, "taps": [1, 2, 3],
                     "diamond_spend": 0},
                    {"success": True, "verified": True,
                     "completed_steps": 3, "taps": [1, 2, 3]}):
                v = verdict(key, result)
                self.assertFalse(v["counts_toward_proof"], (key, result))
                self.assertFalse(v["proof_credit"], (key, result))
                self.assertEqual(v["streak_after"], 0, (key, result))

    def test_navigation_and_raw_list_doors_earn_no_credit(self):
        doors = ({"outcome_evidence": ["x"]}, {"visited_count": 1},
                 {"screens_harvested": 1}, {"buttons_harvested": 1},
                 {"completed_pins": ["x"]}, {"completed_steps": 3})
        for key in sorted(CATALOG):
            for door in doors:
                result = {"executor": "windows_adb",
                          "diamond_spend": 0, **door}
                _req, met, _a = productive_requirement(key, result)
                self.assertFalse(met, (key, door))

    def test_meaningful_outcome_token_still_counts_generic(self):
        result = {"executor": "windows_adb",
                  "outcome_evidence": ["claimed_gold"]}
        _req, met, _a = productive_requirement("base_rewards", result)
        self.assertTrue(met)

    def test_missing_diamond_evidence_fails_spend_capable(self):
        for key in ("honey_jar", "merchant", "supply_caravan",
                    "gather_resources", "arena", "dark_cavern"):
            result = {"executor": "windows_adb",
                      "outcome_evidence": ["verified_outcome"],
                      "claims": 1}
            v = verdict(key, result)
            self.assertEqual(v["verdict"], "fail", key)
            self.assertEqual(v["label"], "diamond_evidence_missing", key)
            self.assertFalse(v["proof_credit"], key)
            ok = verdict(key, {**result, "diamond_spend": 0})
            self.assertTrue(ok["proof_credit"], key)


class DispatchSkipGateTests(unittest.TestCase):
    """Lane G defect 2: no executed-then-discarded recording taps."""

    def test_replay_skipped_for_dedicated_and_protected(self):
        from app.runtime_worker import recording_replay_allowed
        for key in ("scan_characters", "switch_characters",
                    "alliance_hub", "alliance_tasks") + tuple(
                        sorted(PROTECTED)):
            self.assertFalse(recording_replay_allowed(key), key)
        # Shield body is never blocked by a stored recording.
        self.assertFalse(recording_replay_allowed("shield"))
        for key in ("base_rewards", "gather_resources", "mail"):
            self.assertTrue(recording_replay_allowed(key), key)

    def test_early_return_keys_precede_recording_call(self):
        source = (ROOT / "app/runtime_worker.py").read_text(
            encoding="utf-8")
        dispatch = source[source.index("def _execute_unwrapped"):]
        recording_call = dispatch.index(
            "_execute_saved_visual_recording(")
        for key in ('"mail"', '"daily_login_rewards"'):
            self.assertLess(dispatch.index(key), recording_call, key)
        self.assertIn("recording_replay_allowed(routine_key)", dispatch)

    def test_ocr_veto_covers_combat_and_spend_tokens(self):
        from app.runtime_worker import REPLAY_FORBIDDEN_TARGET_RE
        for label in ("Attack", "Join", "Dispatch", "Gather", "Hunt",
                      "Deposit", "Exchange", "Transport", "Confirm",
                      "Buy", "March", "Rally", "Diamond", "Challenge",
                      "Fight", "Upgrade", "Hatch", "Execute", "Trade",
                      "Loot"):
            self.assertIsNotNone(
                REPLAY_FORBIDDEN_TARGET_RE.search(label), label)
        for label in ("Claim", "Free", "Close", "Back"):
            self.assertIsNone(
                REPLAY_FORBIDDEN_TARGET_RE.search(label), label)
