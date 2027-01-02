"""Black Box auto capture (Beard 2027-01-02): enrolled credential is
the switch, exact Oz identity gates proof, replay earns zero, and
unknown evidence stays unknown. Fake opener; no network."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import run_verdict as rv
from app.auto_capture import capture_terminal
from app.run_verdict import (
    beat, build_verdict, clear_heartbeat, emit_verdict,
    evaluate_auto_capture_gate, heartbeat, join_drain_threads)

TOKEN = "t" * 40
OZ = {"character": {"account_id": "acct-oz", "character_id": "char-oz",
                    "character_name": "Beard of Oz"},
      "device": {"instance_id": "oz", "adb_serial": "serial-oz"}}
RESULT = {"tech_donations": 1, "executor": "guarded_body",
          # Measured timing within budget: unmeasured steps read
          # slow and earn zero proof (speed gate, main 6ed9365).
          "timing": {"first_action_ms": 100, "steps": [
              {"name": "tap:donate", "kind": "tap",
               "duration_ms": 100}]}}


def _v(**kw):
    # Test isolation: never let a leaked global heartbeat for "oz"
    # from another test file change this verdict's payload.
    if "heartbeat_supplied" not in kw:
        clear_heartbeat("oz")
    args = dict(run_id="run-1", routine_key="alliance_tasks",
                instance_id="oz", outcome="success", label="ok",
                duration_ms=1000, result=dict(RESULT),
                identity_evidence=OZ)
    args.update(kw)
    return build_verdict(**args)


class _Resp:
    def __init__(self, body):
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AutoCaptureTests(unittest.TestCase):
    def setUp(self):
        clear_heartbeat("oz")
        self.addCleanup(clear_heartbeat, "oz")
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(join_drain_threads, 10)
        env = {"MONKEY_BOT_REMOTE_HOST_ID": "host-1",
               "MONKEY_BOT_REMOTE_HOST_TOKEN": TOKEN,
               "MONKEY_BOT_REMOTE_CONFIG_PATH": str(self.tmp / "nope.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("MONKEYBOT_VERDICT_ENDPOINT", None)

    def test_enrolled_credential_auto_endpoint_emit_drain_ack(self):
        seen = []

        def opener(req, timeout=None):
            seen.append(req.full_url)
            body = json.loads(req.data.decode())
            assert body["kind"] == "monkeybot-run-verdict"
            v = body["verdict"]
            assert v["instance_identity"]["character_name"] == "Beard of Oz"
            assert v["proof_eligible"] is True
            return _Resp({"ok": True, "delivered": ["stored"],
                          "run_id": v["run_id"]})

        out = emit_verdict(_v(), root=self.tmp, opener=opener,
                           async_drain=False)
        self.assertEqual(out["delivery"]["state"], "sent")
        self.assertEqual(
            seen,
            ["https://ant-legion-multiverse.pages.dev/api/verdict-report"])

    def test_no_enrollment_never_sends_outbox_retained(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            out = emit_verdict(
                _v(), root=self.tmp,
                opener=lambda req, timeout=None: self.fail("network"))
        self.assertEqual(out["delivery"]["state"], "not_configured")
        self.assertEqual(out["delivery"]["reason"],
                         "relay_credential_not_enrolled")
        outbox = self.tmp / "logs" / "verdicts" / "outbox.jsonl"
        self.assertIn("run-1", outbox.read_text())

    def test_explicit_off_and_non_allowlisted_block(self):
        for env, reason in (
                ({"MONKEYBOT_VERDICT_ENDPOINT": "off"},
                 "endpoint_disabled"),
                ({"MONKEYBOT_VERDICT_ENDPOINT":
                  "https://evil.example.com/api/verdict-report"},
                 "endpoint_not_allowlisted")):
            with mock.patch.dict(os.environ, env):
                out = emit_verdict(
                    _v(), root=self.tmp,
                    opener=lambda req, timeout=None: self.fail("network"))
            self.assertEqual(out["delivery"]["reason"], reason)

    def test_exact_oz_productive_pass_earns_proof(self):
        v = _v()
        self.assertEqual(v["verdict"], "pass")
        self.assertTrue(v["proof_credit"])
        self.assertEqual(v["instance_identity"]["status"],
                         "exact_beard_of_oz")

    def test_non_oz_and_unknown_identity_zero_proof_pass_kept(self):
        frosty = {"character": {"account_id": "a", "character_id": "c",
                                "character_name": "Frosty"},
                  "device": {"instance_id": "oz", "adb_serial": "s"}}
        for identity, status in ((frosty, "known_non_oz"), (None, "unknown")):
            v = _v(identity_evidence=identity)
            self.assertEqual(v["verdict"], "pass")
            self.assertFalse(v["proof_credit"])
            self.assertTrue(v["streak_neutral"])
            self.assertEqual(v["instance_identity"]["status"], status)
            self.assertEqual(v["proof_block_reason"],
                             f"identity_{status}")

    def test_name_alone_is_unknown_no_proof(self):
        v = _v(identity_evidence={
            "character": {"character_name": "Beard of Oz"}})
        self.assertFalse(v["proof_credit"])
        self.assertEqual(v["instance_identity"]["status"], "unknown")

    def test_conflicting_identity_names_zero_proof(self):
        # Every present name must agree exact: one conflicting
        # character/account/nest name blocks proof even when another
        # name reads Beard of Oz and every link is present.
        for conflict in ("character_name", "account_name", "nest_name"):
            character = {"account_id": "acct-oz",
                         "character_id": "char-oz",
                         "character_name": "Beard of Oz",
                         "account_name": "Beard of Oz",
                         "nest_name": "Beard of Oz"}
            character[conflict] = "Frosty"
            v = _v(identity_evidence={
                "character": character,
                "device": {"instance_id": "oz",
                           "adb_serial": "serial-oz"}})
            self.assertEqual(v["verdict"], "pass", conflict)
            self.assertFalse(v["proof_credit"], conflict)
            self.assertFalse(v["proven"], conflict)
            self.assertFalse(v["proof_eligible"], conflict)
            self.assertEqual(v["instance_identity"]["status"],
                             "known_non_oz", conflict)
            self.assertIn("conflicting_identity_name",
                          v["instance_identity"]["missing_evidence"])

    def test_missing_instance_id_evidence_zero_proof(self):
        # No supplied instance_id: never default to the verdict
        # instance, even with exact name and every other link.
        v = _v(identity_evidence={
            "character": {"account_id": "acct-oz",
                          "character_id": "char-oz",
                          "character_name": "Beard of Oz"},
            "device": {"adb_serial": "serial-oz"}})
        self.assertFalse(v["proof_credit"])
        self.assertFalse(v["proof_eligible"])
        self.assertIsNone(v["instance_identity"]["instance_id"])
        self.assertEqual(v["instance_identity"]["status"], "unknown")
        self.assertIn("instance_id_evidence",
                      v["instance_identity"]["missing_evidence"])

    def test_identity_sources_never_mixed_with_result(self):
        # Supplied evidence is the only source: loose result fields
        # cannot complete a partial chain or override a conflict.
        partial = {"character": {"account_id": "acct-oz",
                                 "character_id": "char-oz",
                                 "character_name": "Beard of Oz"}}
        completing = {**RESULT, "instance_id": "oz",
                      "adb_serial": "serial-oz",
                      "nest_name": "Beard of Oz"}
        v = _v(identity_evidence=partial, result=completing)
        self.assertFalse(v["proof_credit"])
        self.assertFalse(v["proof_eligible"])
        frosty = {"character": {"account_id": "a", "character_id": "c",
                                "character_name": "Frosty"},
                  "device": {"instance_id": "oz", "adb_serial": "s"}}
        v = _v(identity_evidence=frosty,
               result={**RESULT, "character_name": "Beard of Oz",
                       "nest_name": "Beard of Oz"})
        self.assertFalse(v["proof_credit"])
        self.assertEqual(v["instance_identity"]["status"],
                         "known_non_oz")

    def test_provided_screenshot_hash_not_carried_when_missing(self):
        provided = "a" * 64
        v = _v(result={**RESULT, "screenshot_sha256": provided},
               screenshot_path=str(self.tmp / "missing.png"))
        self.assertIsNone(v["screenshot_sha256"])
        self.assertEqual(v["screenshot_hash_status"],
                         "unknown_missing_file")
        v = _v(result={**RESULT, "screenshot_sha256": provided})
        self.assertIsNone(v["screenshot_sha256"])
        self.assertEqual(v["screenshot_hash_status"],
                         "unknown_not_provided")

    def _complete_proven_candidate(self, **kw):
        shot = self.tmp / "frame.png"
        shot.write_bytes(b"png-bytes")
        clear_heartbeat("oz-auto-capture")
        beat("oz-auto-capture", "step")
        args = dict(heartbeat_supplied=heartbeat("oz-auto-capture"),
                    screenshot_path=str(shot))
        args.update(kw)
        with mock.patch.object(rv, "streak_for", return_value=2):
            v = _v(**args)
        clear_heartbeat("oz-auto-capture")
        return v

    def test_gate_wired_proven_blocked_and_clean_passes(self):
        # Production path: build_verdict itself consults the gate.
        # A streak-complete exact-Oz run is proven only with
        # heartbeat, computed screenshot hash, and delivery set up.
        good = self._complete_proven_candidate()
        self.assertTrue(good["proven"])
        self.assertTrue(good["auto_capture_gate"]["allowed"])
        shot = self.tmp / "frame.png"
        shot.write_bytes(b"png-bytes")
        with mock.patch.object(rv, "streak_for", return_value=2):
            v = _v(screenshot_path=str(shot))
        self.assertFalse(v["proven"])
        self.assertIn("heartbeat_unknown", v["proven_block_reasons"])
        self.assertFalse(v["auto_capture_gate"]["allowed"])
        v = self._complete_proven_candidate(
            screenshot_path=str(self.tmp / "missing.png"))
        self.assertFalse(v["proven"])
        self.assertIn("screenshot_hash_unknown",
                      v["proven_block_reasons"])
        self.assertFalse(v["auto_capture_gate"]["allowed"])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            v = self._complete_proven_candidate()
        self.assertEqual(v["delivery"]["state"], "not_configured")
        self.assertFalse(v["proven"])
        self.assertTrue(any(
            r.startswith("delivery_not_configured")
            for r in v["proven_block_reasons"]))

    def test_gate_wired_emit_strips_proven_when_not_configured(self):
        good = self._complete_proven_candidate()
        self.assertTrue(good["proven"])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            out = emit_verdict(
                good, root=self.tmp,
                opener=lambda req, timeout=None: self.fail("network"))
        self.assertEqual(out["delivery"]["state"], "not_configured")
        self.assertFalse(out["proven"])
        stored = json.loads(
            (self.tmp / "logs" / "verdicts" / "run-1.json")
            .read_text())
        self.assertFalse(stored["proven"])

    def test_replay_zero_credit_even_exact_oz(self):
        v = _v(result={**RESULT, "executor": "saved_visual_recording"})
        self.assertFalse(v["proof_credit"])
        self.assertEqual(v["proof_block_reason"],
                         "replay_executor_zero_credit")

    def test_heartbeat_screenshot_detection_payload(self):
        clear_heartbeat("oz-auto-capture")
        beat("oz-auto-capture", "step_one")
        beat("oz-auto-capture", "step_two", "detail")
        shot = self.tmp / "frame.png"
        shot.write_bytes(b"png-bytes")
        v = _v(heartbeat_supplied=heartbeat("oz-auto-capture"),
               screenshot_path=str(shot))
        clear_heartbeat("oz-auto-capture")
        self.assertEqual(v["heartbeat"]["beat_count"], 2)
        self.assertEqual(v["heartbeat"]["last_step"], "step_two")
        self.assertEqual(v["screenshot_filename"], "frame.png")
        self.assertEqual(
            v["screenshot_sha256"],
            hashlib.sha256(b"png-bytes").hexdigest())
        self.assertEqual(v["screenshot_hash_status"], "computed")
        self.assertNotIn(str(self.tmp), json.dumps(v))

    def test_missing_evidence_stays_unknown(self):
        v = _v(outcome="failure", label="routine_failed")
        self.assertEqual(v["heartbeat"]["status"], "unknown")
        self.assertIsNone(v["screenshot_sha256"])
        self.assertEqual(v["detection"]["status"], "unknown")
        self.assertIsNone(v["detection_failure_label"])

    def test_detection_label_carried_never_invented(self):
        v = _v(outcome="failure", label="routine_failed",
               result={**RESULT,
                       "detection_failure_label": "popup_blocked"})
        self.assertEqual(v["detection_failure_label"], "popup_blocked")
        self.assertEqual(v["detection"]["status"], "labeled")

    def test_gate_pass_and_mutations_blocked(self):
        clear_heartbeat("oz-auto-capture")
        beat("oz-auto-capture", "step")
        shot = self.tmp / "f.png"
        shot.write_bytes(b"x")
        good = _v(heartbeat_supplied=heartbeat("oz-auto-capture"),
                  screenshot_path=str(shot))
        clear_heartbeat("oz-auto-capture")
        self.assertTrue(evaluate_auto_capture_gate(good)["allowed"])
        for mutate, reason in (
                (lambda v: v.update(delivery={
                    "state": "not_configured",
                    "reason": "relay_credential_not_enrolled"}),
                 "delivery_not_configured"),
                (lambda v: v.update(heartbeat={"present": False}),
                 "heartbeat_unknown"),
                (lambda v: v.update(screenshot_hash_status="unknown"),
                 "screenshot_hash_unknown"),
                (lambda v: v.update(replay_executor=True),
                 "replay_executor_proof_credit")):
            v = json.loads(json.dumps(good))
            mutate(v)
            gate = evaluate_auto_capture_gate(v)
            self.assertFalse(gate["allowed"])
            self.assertTrue(any(reason in r
                                for r in gate["blocked_reasons"]),
                            gate)

    def test_capture_terminal_emit_ack_clears_heartbeat(self):
        clear_heartbeat("oz")
        beat("oz", "final_step")

        def opener(req, timeout=None):
            body = json.loads(req.data.decode())
            return _Resp({"ok": True, "delivered": ["stored"],
                          "run_id": body["verdict"]["run_id"]})

        out = capture_terminal(
            run_id="run-9", routine_key="alliance_tasks",
            instance_id="oz", outcome="success", label="ok",
            duration_ms=500, result=dict(RESULT),
            identity_evidence=OZ, root=self.tmp, opener=opener,
            async_drain=False)
        self.assertEqual(out["delivery"]["state"], "sent")
        self.assertEqual(out["heartbeat"]["last_step"], "final_step")
        self.assertIsNone(heartbeat("oz"))

    def test_capture_terminal_before_emit_order_and_clear(self):
        # Runtime order preserved: chain finalization hook runs on
        # the built verdict before emit sends it, heartbeat clears.
        clear_heartbeat("oz")
        beat("oz", "final_step")
        seen = []

        def before_emit(verdict):
            verdict["evidence_chain"] = {"complete": True}
            seen.append("hook")

        def opener(req, timeout=None):
            body = json.loads(req.data.decode())
            seen.append("emit")
            assert body["verdict"]["evidence_chain"] == {
                "complete": True}
            return _Resp({"ok": True, "delivered": ["stored"],
                          "run_id": body["verdict"]["run_id"]})

        out = capture_terminal(
            run_id="run-10", routine_key="alliance_tasks",
            instance_id="oz", outcome="success", label="ok",
            duration_ms=500, result=dict(RESULT),
            identity_evidence=OZ, before_emit=before_emit,
            root=self.tmp, opener=opener, async_drain=False)
        self.assertEqual(seen, ["hook", "emit"])
        self.assertEqual(out["delivery"]["state"], "sent")
        self.assertIsNone(heartbeat("oz"))

    def test_capture_terminal_uses_run_verdict_emit_seam(self):
        # Runtime tests patch app.run_verdict.emit_verdict; the
        # single terminal path must resolve through that module at
        # call time, not a stale imported reference.
        captured = {}

        def fake_emit(verdict, **kw):
            captured.update(verdict)
            return verdict

        with mock.patch.object(rv, "emit_verdict", fake_emit):
            out = capture_terminal(
                run_id="run-12", routine_key="alliance_tasks",
                instance_id="oz", outcome="success", label="ok",
                duration_ms=500, result=dict(RESULT),
                identity_evidence=OZ, root=self.tmp,
                async_drain=False)
        self.assertEqual(captured["run_id"], "run-12")
        self.assertEqual(out["run_id"], "run-12")

    def test_capture_terminal_exception_still_clears_heartbeat(self):
        clear_heartbeat("oz")
        beat("oz", "final_step")

        def before_emit(verdict):
            raise RuntimeError("chain finalize failed")

        with self.assertRaises(RuntimeError):
            capture_terminal(
                run_id="run-11", routine_key="alliance_tasks",
                instance_id="oz", outcome="success", label="ok",
                duration_ms=500, result=dict(RESULT),
                identity_evidence=OZ, before_emit=before_emit,
                root=self.tmp, async_drain=False)
        self.assertIsNone(heartbeat("oz"))


class BlockedTimeoutTests(unittest.TestCase):
    def test_blocked_timeout_later_pass_no_proof_no_streak(self):
        for result in ({**RESULT, "timed_out": True},
                       {**RESULT, "status": "blocked"}):
            v = _v(result=result)
            self.assertEqual(v["verdict"], "fail")
            self.assertEqual(v["label"], "blocked_timeout_not_proven")
            self.assertFalse(v["proof_credit"])
            self.assertEqual(v["streak_after"], 0)
            self.assertFalse(v["streak_neutral"])


if __name__ == "__main__":
    unittest.main()
