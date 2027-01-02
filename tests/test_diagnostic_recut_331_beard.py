"""Diagnostic 2027-01-02 recut regressions (Beard).

PR 331 remaining delta onto main after PR 333 merged. PR 333 already
landed heartbeat progress beats, the terminal fence, verdict
screenshot from the freshest frame, cheap destination polls, and
routine timing budgets; PR 334 owns the exact switch dialog boundary
and frame reuse. This file covers only what was still missing:
Alliance diagnostic anchor set, diagnostic failure codes, stall vs
deadline semantics, exactly one terminal verdict emitted at watchdog
quarantine time, screenshot state/hash, and auto-label linkage.

No emulator control anywhere here: fakes, frames, and clocks only.
Merged is not live proven; proof stays 0 of 5, 0 of 15, 0 of 42.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.auto_explorer import alliance_tech_screen_proof
from app.routine_deadlines import RoutineStallError
from app.run_verdict import (
    beat, build_verdict, claim_terminal_verdict, clear_heartbeat,
    consume_terminal_timeout, heartbeat, mark_terminal_timeout,
    save_terminal_screenshot, terminal_fence)
from app.telemetry import failure_code_for, outcome_for_failure


def _region(label, left=100, top=100):
    return {"label": label, "left": left, "top": top, "width": 200,
            "height": 50, "confidence": 95}


DIAGNOSTIC_TECH = ["Alliance", "Alliance Tech", "War", "Construction",
                   "Close", "Food", "Water"]


class AllianceAnchorSetTests(unittest.TestCase):
    def test_diagnostic_anchor_set_proves_destination(self):
        regions = [_region(label, 100 + i * 10, 100 + i * 60)
                   for i, label in enumerate(DIAGNOSTIC_TECH)]
        proof = alliance_tech_screen_proof(
            " ".join(DIAGNOSTIC_TECH), regions)
        self.assertTrue(proof["proven"])
        self.assertIn("tech_category_tabs", proof["evidences"])
        self.assertIn("tech_resource_pair", proof["evidences"])

    def test_anchor_mutation_breaks_proof(self):
        for dropped in ("War", "Construction", "Food", "Water",
                        "Alliance Tech"):
            labels = [label for label in DIAGNOSTIC_TECH
                      if label != dropped]
            regions = [_region(label) for label in labels]
            with self.subTest(dropped=dropped):
                self.assertFalse(alliance_tech_screen_proof(
                    " ".join(labels), regions)["proven"])

    def test_hub_tile_plus_resource_bar_is_not_proof(self):
        labels = ["Alliance Tech", "Alliance Help", "Gift Level",
                  "Food", "Water"]
        regions = [_region(label) for label in labels]
        self.assertFalse(alliance_tech_screen_proof(
            " ".join(labels), regions)["proven"])

    def test_classic_evidence_still_proves(self):
        labels = ["Alliance Tech", "Recommended", "Donate"]
        regions = [_region(label) for label in labels]
        self.assertTrue(alliance_tech_screen_proof(
            " ".join(labels), regions)["proven"])


class AllianceFailClosedTests(unittest.TestCase):
    def test_unproven_destination_zero_donation_taps(self):
        from app.runtime_worker import DirectADBExecutor

        def frame(labels):
            return {"image": Image.new("RGB", (1080, 1920), (10, 10, 10)),
                    "regions": [_region(label, 100, 100 + i * 80)
                                for i, label in enumerate(labels)],
                    "text": " ".join(labels),
                    "fingerprint": " ".join(labels),
                    "vision_intelligence_v4": {"scene": "alliance",
                                               "confidence": 0.9}}

        hub = frame(["Alliance Tech", "Alliance Help", "Gift Level"])
        # Tech screen missing one diagnostic anchor: never proven.
        unproven = frame(["Alliance", "Alliance Tech", "War", "Close",
                          "Food", "Water"])
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._best_region = lambda insp, labels: next(
            (r for r in insp["regions"] if r["label"] in labels), None)
        taps = []

        def tap(_id, _label, _adb, _serial, inspection, region,
                tap_list, stop_event=None, **_kw):
            taps.append(region["label"])
            tap_list.append({"label": region["label"]})
            return unproven

        executor._tap_verified_region = tap
        executor._wait_destination = lambda *a, **k: unproven
        with self.assertRaisesRegex(
                RuntimeError, "alliance_tech_destination_unverified"):
            executor._complete_alliance_tech_donation(
                "diag-alliance", "Alliance Tasks", "adb", "serial",
                hub, [], stop_event=None)
        # Tile tap only; donation never attempted on unproven screen.
        self.assertEqual(taps, ["Alliance Tech"])


class TelemetryCodeTests(unittest.TestCase):
    def test_diagnostic_codes_never_unknown(self):
        for code in ("routine_timeout_no_heartbeat",
                     "character_switch_dialog_unproven",
                     "character_switch_hud_unproven",
                     "character_identity_unproven",
                     "character_target_not_found",
                     "character_roster_not_recognized",
                     "scan_characters_identity_incomplete",
                     "scan_characters_identity_ambiguous",
                     "scan_characters_active_identity_unproven",
                     "alliance_tech_destination_unverified"):
            with self.subTest(code=code):
                self.assertEqual(
                    failure_code_for(f"[{code}] expected x"), code)

    def test_stall_error_names_stall_budget_not_deadline(self):
        err = RoutineStallError("scan_characters", 45.0, 300.0)
        text = str(err)
        self.assertIn("routine_timeout_no_heartbeat", text)
        self.assertIn("stall budget", text)
        self.assertIn("300s routine deadline", text)
        self.assertEqual(failure_code_for(text),
                         "routine_timeout_no_heartbeat")
        self.assertEqual(outcome_for_failure(text, "transient"),
                         "timeout")


class HeartbeatProgressTests(unittest.TestCase):
    def test_age_resets_on_progress_elapsed_keeps_counting(self):
        beat("diag-hb", "capture_png")
        first = heartbeat("diag-hb")
        beat("diag-hb", "capture_ocr_done")
        beat("diag-hb", "roster_scroll_3", "6 cards")
        hb = heartbeat("diag-hb")
        self.assertEqual(hb["progress"], first["progress"] + 2)
        self.assertEqual(hb["progress_count"], hb["progress"])
        self.assertEqual(hb["step"], "roster_scroll_3")
        self.assertLess(hb["age_seconds"], 5)
        self.assertGreaterEqual(hb["elapsed_seconds"], hb["age_seconds"])
        self.assertEqual(hb["stall_budget_seconds"], 45.0)
        self.assertFalse(hb["stalled"])
        clear_heartbeat("diag-hb")


class TerminalFenceTests(unittest.TestCase):
    def tearDown(self):
        for key in ("diag-fence", "diag-claim", "diag-emit"):
            consume_terminal_timeout(key)
            clear_heartbeat(key)

    def test_fenced_late_success_is_fail_streak_reset_no_credit(self):
        mark_terminal_timeout("diag-fence",
                              "routine_timeout_no_heartbeat")
        entry = consume_terminal_timeout("diag-fence")
        self.assertIsNotNone(entry)
        verdict = build_verdict(
            run_id="r-late", routine_key="scan_characters",
            instance_id="diag-fence", outcome="success", label="ok",
            duration_ms=80800,
            result={"characters_scanned": 6, "terminal_timeout": True,
                    "terminal_timeout_reason":
                        "routine_timeout_no_heartbeat"})
        self.assertEqual(verdict["verdict"], "fail")
        self.assertEqual(verdict["label"],
                         "routine_timeout_no_heartbeat")
        self.assertEqual(verdict["streak_after"], 0)
        self.assertFalse(verdict["proof_credit"])
        self.assertFalse(verdict["counts_toward_proof"])
        self.assertTrue(verdict["quarantined"])
        self.assertEqual(verdict["late_outcome"], "pass")
        # PR 333 speed budgets are not reverted: 80.8s Scan is slow.
        self.assertFalse(verdict["clean_fast"])
        self.assertEqual(
            verdict["timing_budgets_ms"]["total_hard"], 25000)

    def test_terminal_verdict_claimed_exactly_once(self):
        mark_terminal_timeout("diag-claim",
                              "routine_timeout_no_heartbeat")
        self.assertTrue(claim_terminal_verdict("diag-claim"))
        self.assertFalse(claim_terminal_verdict("diag-claim"))
        self.assertTrue(
            terminal_fence("diag-claim")["verdict_claimed"])
        self.assertTrue(claim_terminal_verdict("diag-unfenced"))

    def test_watchdog_emit_once_then_late_child_suppressed(self):
        from app import runtime_worker
        from app.runtime_worker import DirectADBExecutor

        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._active_telemetry_context = lambda _id: {
            "run_id": "r-emit", "routine_key": "scan_characters"}
        executor._last_inspections = {"diag-emit": {
            "image": Image.new("RGB", (1080, 1920), (20, 30, 40)),
            "regions": [], "text": "roster"}}
        emitted = []
        finished = []
        with patch("app.run_verdict.emit_verdict",
                   side_effect=emitted.append), \
                patch.object(runtime_worker, "safe_finish_routine_run",
                             side_effect=lambda *a, **k:
                             finished.append((a, k)) or True):
            self.assertTrue(executor._emit_terminal_timeout_verdict(
                "diag-emit", "scan_characters",
                "routine_timeout_no_heartbeat", 45000))
            # Second watchdog/late claim never re-emits.
            self.assertFalse(executor._emit_terminal_timeout_verdict(
                "diag-emit", "scan_characters",
                "routine_timeout_no_heartbeat", 46000))
        self.assertEqual(len(emitted), 1)
        verdict = emitted[0]
        self.assertEqual(verdict["verdict"], "fail")
        self.assertEqual(verdict["label"],
                         "routine_timeout_no_heartbeat")
        self.assertEqual(verdict["streak_after"], 0)
        self.assertEqual(verdict["screenshot_state"], "captured")
        self.assertTrue(verdict["screenshot_sha256"])
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0][0][1], "timeout")
        # Late child consumes the fence and sees the claim, so its
        # finish suppresses the duplicate emit.
        entry = consume_terminal_timeout("diag-emit")
        self.assertTrue(entry["verdict_claimed"])


class ScreenshotStateTests(unittest.TestCase):
    def test_terminal_screenshot_saved_with_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Image.new("RGB", (1080, 1920), (20, 30, 40))
            name, digest = save_terminal_screenshot(
                "run-1", image, root=Path(tmp))
            self.assertEqual(name, "run-1_frame.png")
            data = (Path(tmp) / "logs" / "verdicts" / name).read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            verdict = build_verdict(
                run_id="run-1", routine_key="alliance_tasks",
                instance_id="diag-shot", outcome="failure",
                label="alliance_tech_destination_unverified",
                duration_ms=70000,
                result={"screenshot_sha256": digest},
                screenshot_path=name)
            self.assertEqual(verdict["screenshot"], name)
            self.assertEqual(verdict["screenshot_state"], "captured")
            self.assertEqual(verdict["screenshot_sha256"], digest)

    def test_no_frame_screenshot_is_explicit_unknown(self):
        self.assertEqual(save_terminal_screenshot("run-2", None),
                         (None, None))
        verdict = build_verdict(
            run_id="run-2", routine_key="switch_characters",
            instance_id="diag-noshot", outcome="failure",
            label="character_switch_dialog_unproven",
            duration_ms=219500, result={})
        self.assertIsNone(verdict["screenshot"])
        self.assertEqual(verdict["screenshot_state"], "unknown_no_frame")
        self.assertEqual(verdict["label"],
                         "character_switch_dialog_unproven")


if __name__ == "__main__":
    unittest.main()
