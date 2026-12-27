"""Vision evidence chain (Beard 2026-12-27): execution / objective /
character / device / fresh captures / monotonic timestamps stamped on
every verdict. complete never overstates: productive + account +
character + device + measured vision + ordered timestamps, or False.
Zero-action talents never verified. Proof stays 0/5."""
import threading
import unittest
from unittest.mock import patch

import app.runtime_worker as rw


def _executor(clock_value=10.0):
    ex = rw.DirectADBExecutor.__new__(rw.DirectADBExecutor)
    ex._telemetry_runs = {}
    ex._capture_counters = {"oz": {"count": 4, "total_ms": 400,
                                   "fast": 3, "full": 1}}
    ex._active_devices = {"oz": ("adb", "127.0.0.1:5555")}
    ex._clock = lambda: clock_value
    return ex


def _finish(ex, metadata, identity=None, started=5.0, vision=True):
    captured = {}
    context = {"run_id": "r1", "instance_id": "oz",
               "routine_key": "gift_center",
               "identity": identity if identity is not None else {
                   "account_id": "a1", "character_id": "c1",
                   "character_name": "Beard of Oz", "nest_id": "character:c1",
                   "attempt": 1},
               "started_monotonic": started, "popup_count": 0,
               "dismissal_count": 0, "parked_popup_keys": set()}
    with patch.object(rw, "safe_record_run_event", lambda *a, **k: None), \
         patch.object(rw, "safe_finish_routine_run",
                      lambda *a, **k: captured.update(k)), \
         patch.object(rw, "vision7_enabled", lambda: vision):
        ex._finish_telemetry_run(context, "success", metadata=metadata)
    return captured["metadata"]


_PRODUCTIVE = {"executor": "windows_adb", "gift_claims": 1,
               "outcome_evidence": ["claimed"]}


class EvidenceChainTests(unittest.TestCase):
    def test_complete_only_with_all_links(self):
        meta = _finish(_executor(), dict(_PRODUCTIVE))
        chain = meta["evidence_chain"]
        self.assertIs(chain["complete"], True)
        self.assertEqual(chain["execution"]["executor"], "windows_adb")
        self.assertIs(chain["objective"]["productive_met"], True)
        self.assertIn("gift", chain["objective"]["productive_requirement"])
        self.assertEqual(chain["character"]["account_id"], "a1")
        self.assertEqual(chain["character"]["character_name"], "Beard of Oz")
        self.assertEqual(chain["device"]["adb_serial"], "127.0.0.1:5555")
        self.assertEqual(chain["fresh_captures"], {
            "count": 4, "fast": 3, "full": 1, "vision_measured": True,
            "vision_enabled": True, "captured": True})
        self.assertEqual(chain["timestamps"], {
            "started_monotonic": 5.0, "finished_monotonic": 10.0,
            "duration_ms": 5000, "monotonic_ordered": True})
        self.assertEqual(meta["verdict"]["evidence_chain"], chain)

    def test_complete_false_when_productive_not_met(self):
        # Executor/identity/device/captures present, objective unmet:
        # complete must not overstate.
        meta = _finish(_executor(), {"executor": "saved_visual_recording",
                                     "claims": 1})
        chain = meta["evidence_chain"]
        self.assertIs(chain["objective"]["productive_met"], False)
        self.assertIs(chain["complete"], False)
        self.assertEqual(chain["execution"]["executor"],
                         "saved_visual_recording")

    def test_complete_false_without_account(self):
        identity = {"character_id": "c1", "character_name": "Beard of Oz",
                    "nest_id": "character:c1", "attempt": 1}
        meta = _finish(_executor(), dict(_PRODUCTIVE), identity=identity)
        self.assertIsNone(meta["evidence_chain"]["character"]["account_id"])
        self.assertIs(meta["evidence_chain"]["complete"], False)

    def test_vision_measured_honestly_when_off(self):
        meta = _finish(_executor(), dict(_PRODUCTIVE), vision=False)
        fresh = meta["evidence_chain"]["fresh_captures"]
        self.assertIs(fresh["vision_measured"], True)
        self.assertIs(fresh["vision_enabled"], False)
        self.assertNotIn("vision_default_on", fresh)
        self.assertIs(meta["evidence_chain"]["complete"], False)

    def test_timestamps_unordered_never_complete(self):
        # Clock reading before start: recorded raw, ordered=False,
        # duration clamped, complete=False -- never repaired/invented.
        meta = _finish(_executor(clock_value=4.0), dict(_PRODUCTIVE),
                       started=5.0)
        stamps = meta["evidence_chain"]["timestamps"]
        self.assertEqual(stamps["started_monotonic"], 5.0)
        self.assertEqual(stamps["finished_monotonic"], 4.0)
        self.assertIs(stamps["monotonic_ordered"], False)
        self.assertEqual(stamps["duration_ms"], 0)
        self.assertIs(meta["evidence_chain"]["complete"], False)

    def test_missing_links_never_invented(self):
        ex = _executor()
        ex._capture_counters = {}
        ex._active_devices = {}
        meta = _finish(ex, {"executor": None}, identity={})
        chain = meta["evidence_chain"]
        self.assertIs(chain["complete"], False)
        self.assertIsNone(chain["character"]["character_name"])
        self.assertIsNone(chain["device"]["adb_serial"])
        self.assertIs(chain["fresh_captures"]["captured"], False)
        self.assertIs(meta["verdict"]["proof_credit"], False)
        self.assertEqual(meta["verdict"]["label"],
                         "zero_action_not_proven")


class TalentsBehaviorTests(unittest.TestCase):
    def _run_talents(self, talent_taps):
        ex = rw.DirectADBExecutor.__new__(rw.DirectADBExecutor)
        ex._clock = lambda: 10.0
        ex._routine_machines = {}
        ex.harvester = object()
        ex._resource_guardian_context = {}
        ex.resource_guardian = type(
            "G", (), {"begin_run": lambda self, i: None})()
        ex._reset_popup_budget = lambda instance_id: None
        ex._brain_preflight = lambda *a, **k: None
        ex._execute_saved_visual_recording = lambda *a, **k: None
        ex._prepare_task_talent_tree = lambda *a, **k: talent_taps
        ex._prepare_task_commander_gear = lambda *a, **k: []
        task = {"routine_key": "talents", "nest_id": "character:c1",
                "payload_json": "{}"}
        instance = {"id": "oz"}
        with patch.object(rw, "record_execution_log", lambda *a, **k: None):
            return ex._execute_unwrapped(
                task, instance, {"talent_path": "Economy"},
                threading.Event(), adb_target=("adb", "127.0.0.1:5555"))

    def test_talents_zero_action_is_neutral_skip(self):
        result = self._run_talents([])
        self.assertIs(result["verified"], False)
        self.assertIs(result["skipped"], True)
        self.assertIs(result["verified_skip"], True)
        self.assertEqual(result["reason"],
                         "talent_preset_no_verified_change")
        self.assertEqual(result["taps"], [])
        self.assertEqual(result["executor"], "windows_adb_talent_preset")

    def test_talents_with_taps_verified(self):
        taps = [(100, 200), (300, 400)]
        result = self._run_talents(taps)
        self.assertIs(result["verified"], True)
        self.assertEqual(result["taps"], taps)
        self.assertEqual(result["talent_path"], "Economy")


if __name__ == "__main__":
    unittest.main()
