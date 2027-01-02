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
import json
import re
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.auto_explorer import alliance_tech_screen_proof
from app.routine_deadlines import RoutineStallError
from app.run_verdict import (
    beat, build_verdict, claim_terminal_verdict, clear_heartbeat,
    clear_stale_terminal_fence, consume_terminal_timeout,
    emit_verdict_once, hash_screenshot_file, heartbeat,
    mark_terminal_timeout, save_terminal_screenshot, terminal_fence,
    terminal_verdict_emitted)
from app.telemetry import failure_code_for, outcome_for_failure


def _region(label, left=100, top=100):
    return {"label": label, "left": left, "top": top, "width": 200,
            "height": 50, "confidence": 95}


DIAGNOSTIC_TECH = ["Alliance", "Alliance Tech", "War", "Construction",
                   "Close", "Food", "Water"]

# Realistic diagnostic geometry: title, War/Construction tabs on one
# row, Food/Water costs on one row, Close control.
DIAGNOSTIC_POSITIONS = {
    "Alliance": (60, 60), "Alliance Tech": (300, 60),
    "War": (100, 300), "Construction": (500, 300),
    "Close": (900, 60), "Food": (100, 900), "Water": (500, 900),
}


def _diagnostic_regions(labels=None):
    return [_region(label, *DIAGNOSTIC_POSITIONS[label])
            for label in (labels or DIAGNOSTIC_TECH)]


class AllianceAnchorSetTests(unittest.TestCase):
    def test_diagnostic_anchor_set_proves_destination(self):
        regions = _diagnostic_regions()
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
            regions = _diagnostic_regions(labels)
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
        order = []
        executor._auto_label_failure = lambda *a, **k: (
            order.append("label")
            or {"id": "label-1", "screenshot": "label-1.png"})
        with patch("app.run_verdict.emit_verdict",
                   side_effect=lambda v: order.append("emit")
                   or emitted.append(v)), \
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
        # Auto label ran before the verdict emit, linked into the
        # same metadata, even though the child never returned.
        self.assertEqual(order, ["label", "emit"])
        self.assertEqual(len(emitted), 1)
        verdict = emitted[0]
        self.assertEqual(verdict["verdict"], "fail")
        self.assertEqual(verdict["label"],
                         "routine_timeout_no_heartbeat")
        self.assertEqual(verdict["streak_after"], 0)
        self.assertEqual(verdict["screenshot_state"], "captured")
        self.assertTrue(verdict["screenshot_sha256"])
        self.assertEqual(
            verdict["screenshot_sha256"],
            hash_screenshot_file(verdict["screenshot"]))
        self.assertEqual(verdict["auto_failure_label"], "label-1")
        self.assertEqual(verdict["auto_failure_screenshot"],
                         "label-1.png")
        self.assertEqual(finished[0][1]["metadata"]
                         ["auto_failure_label"], "label-1")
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


class AllianceGeometryMutationTests(unittest.TestCase):
    """Hub words scattered on one frame never prove the destination."""

    def test_hub_tile_alliance_war_stray_construction_not_proof(self):
        labels = ["Alliance Tech", "Alliance War", "Alliance Help",
                  "Construction", "Food", "Water"]
        regions = [_region("Alliance Tech", 100, 300),
                   _region("Alliance War", 500, 300),
                   _region("Alliance Help", 100, 500),
                   _region("Construction", 500, 900),
                   _region("Food", 100, 100),
                   _region("Water", 500, 100)]
        self.assertFalse(alliance_tech_screen_proof(
            " ".join(labels), regions)["proven"])

    def test_diagnostic_words_without_geometry_not_proof(self):
        self.assertFalse(alliance_tech_screen_proof(
            " ".join(DIAGNOSTIC_TECH), [])["proven"])
        self.assertFalse(alliance_tech_screen_proof(
            " ".join(DIAGNOSTIC_TECH), None)["proven"])

    def test_tabs_on_different_rows_not_proof(self):
        regions = _diagnostic_regions()
        for region in regions:
            if region["label"] == "Construction":
                region["top"] = 1200
        self.assertFalse(alliance_tech_screen_proof(
            " ".join(DIAGNOSTIC_TECH), regions)["proven"])

    def test_hub_mutation_zero_donation_taps(self):
        from app.runtime_worker import DirectADBExecutor

        def frame(pairs):
            labels = [label for label, _pos in pairs]
            return {"image": Image.new("RGB", (1080, 1920), (10, 10, 10)),
                    "regions": [_region(label, *pos)
                                for label, pos in pairs],
                    "text": " ".join(labels),
                    "fingerprint": " ".join(labels),
                    "vision_intelligence_v4": {"scene": "alliance",
                                               "confidence": 0.9}}

        hub = frame([("Alliance Tech", (100, 300)),
                     ("Alliance War", (500, 300)),
                     ("Alliance Help", (100, 500)),
                     ("Gift Level", (500, 500)),
                     ("Construction", (500, 900)),
                     ("Food", (100, 100)), ("Water", (500, 100))])
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._best_region = lambda insp, labels: next(
            (r for r in insp["regions"] if r["label"] in labels), None)
        taps = []

        def tap(_id, _label, _adb, _serial, inspection, region,
                tap_list, stop_event=None, **_kw):
            taps.append(region["label"])
            tap_list.append({"label": region["label"]})
            return hub

        executor._tap_verified_region = tap
        executor._wait_destination = lambda *a, **k: hub
        with self.assertRaisesRegex(
                RuntimeError, "alliance_tech_destination_unverified"):
            executor._complete_alliance_tech_donation(
                "diag-hub-mutation", "Alliance Tasks", "adb", "serial",
                hub, [], stop_event=None)
        self.assertEqual(taps, ["Alliance Tech"])


class RecommendedBranchTests(unittest.TestCase):
    def test_recommended_tap_unproven_waits_then_zero_donation(self):
        from app.runtime_worker import DirectADBExecutor

        def frame(labels):
            return {"image": Image.new("RGB", (1080, 1920), (10, 10, 10)),
                    "regions": [_region(label, 100, 100 + i * 200)
                                for i, label in enumerate(labels)],
                    "text": " ".join(labels),
                    "fingerprint": " ".join(labels),
                    "vision_intelligence_v4": {"scene": "alliance",
                                               "confidence": 0.9}}

        proven = frame(["Alliance Tech", "Recommended"])
        unproven = frame(["Alliance", "Close"])
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._best_region = lambda insp, labels: next(
            (r for r in insp["regions"] if r["label"] in labels), None)
        taps = []
        waits = []

        def tap(_id, _label, _adb, _serial, inspection, region,
                tap_list, stop_event=None, **_kw):
            taps.append(region["label"])
            tap_list.append({"label": region["label"]})
            return unproven

        def wait(*args, **kwargs):
            waits.append(kwargs.get("description"))
            return unproven

        executor._tap_verified_region = tap
        executor._wait_destination = wait
        with self.assertRaisesRegex(
                RuntimeError, "alliance_tech_destination_unverified"):
            executor._complete_alliance_tech_donation(
                "diag-recommended", "Alliance Tasks", "adb", "serial",
                proven, [], stop_event=None)
        self.assertEqual(taps, ["Recommended"])
        self.assertEqual(waits, ["alliance_tech_recommended_destination"])


class ClaimEmitAtomicityTests(unittest.TestCase):
    def tearDown(self):
        for key in ("diag-fault", "diag-build-fault", "diag-concurrent",
                    "diag-second-run"):
            consume_terminal_timeout(key)
            clear_heartbeat(key)

    def _executor(self, key, run_id):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._active_telemetry_context = lambda _id: {
            "run_id": run_id, "routine_key": "scan_characters",
            "identity": {"task_id": "task-1"}}
        executor._last_inspections = {key: {
            "image": Image.new("RGB", (1080, 1920), (20, 30, 40)),
            "regions": [], "text": "roster"}}
        executor._auto_label_failure = lambda *a, **k: {
            "id": "label-x", "screenshot": "label-x.png"}
        return executor

    def test_emit_exception_releases_claim_late_child_emits_once(self):
        from app import runtime_worker
        executor = self._executor("diag-fault", "r-fault")
        emitted = []

        def exploding_emit(_verdict):
            raise RuntimeError("emit exploded")

        with patch("app.run_verdict.emit_verdict",
                   side_effect=exploding_emit), \
                patch.object(runtime_worker, "safe_finish_routine_run",
                             return_value=True):
            self.assertFalse(executor._emit_terminal_timeout_verdict(
                "diag-fault", "scan_characters",
                "routine_timeout_no_heartbeat", 45000))
        # Claim released, nothing emitted: the late child still can.
        self.assertFalse(terminal_fence("diag-fault")["verdict_claimed"])
        self.assertFalse(terminal_verdict_emitted("diag-fault", "r-fault"))
        verdict = {"run_id": "r-fault", "verdict": "fail"}
        self.assertTrue(emit_verdict_once(
            "diag-fault", "r-fault", verdict,
            emit_fn=emitted.append))
        self.assertFalse(emit_verdict_once(
            "diag-fault", "r-fault", verdict,
            emit_fn=emitted.append))
        self.assertEqual(len(emitted), 1)

    def test_build_exception_consumes_no_claim(self):
        from app import runtime_worker
        executor = self._executor("diag-build-fault", "r-build")
        emitted = []
        with patch("app.run_verdict.build_verdict",
                   side_effect=RuntimeError("build exploded")), \
                patch.object(runtime_worker, "safe_finish_routine_run",
                             return_value=True):
            self.assertFalse(executor._emit_terminal_timeout_verdict(
                "diag-build-fault", "scan_characters",
                "routine_deadline", 60000))
        self.assertFalse(
            terminal_fence("diag-build-fault")["verdict_claimed"])
        self.assertTrue(emit_verdict_once(
            "diag-build-fault", "r-build", {"run_id": "r-build"},
            emit_fn=emitted.append))
        self.assertEqual(len(emitted), 1)

    def test_concurrent_watchdog_and_child_emit_exactly_once(self):
        mark_terminal_timeout("diag-concurrent", "routine_deadline",
                              run_id="r-concurrent")
        emitted = []
        results = []

        def slow_emit(verdict):
            threading.Event().wait(0.05)
            emitted.append(verdict)

        def emit():
            results.append(emit_verdict_once(
                "diag-concurrent", "r-concurrent",
                {"run_id": "r-concurrent"}, emit_fn=slow_emit))

        threads = [threading.Thread(target=emit) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sorted(results), [False, False, False, True])
        self.assertEqual(len(emitted), 1)

    def test_fence_never_poisons_next_run_same_instance(self):
        # Run 1 fenced and emitted; its child never returns, so the
        # fence is never consumed.
        mark_terminal_timeout("diag-second-run",
                              "routine_timeout_no_heartbeat",
                              run_id="r-first")
        self.assertTrue(emit_verdict_once(
            "diag-second-run", "r-first", {"run_id": "r-first"},
            emit_fn=lambda _v: None))
        # Run 2 starts on the same instance: stale fence cleared.
        self.assertTrue(clear_stale_terminal_fence(
            "diag-second-run", run_id="r-second"))
        self.assertIsNone(terminal_fence("diag-second-run"))
        # Run 2 can fence, claim, and emit on its own identity.
        mark_terminal_timeout("diag-second-run", "routine_deadline",
                              run_id="r-second")
        emitted = []
        self.assertTrue(emit_verdict_once(
            "diag-second-run", "r-second", {"run_id": "r-second"},
            emit_fn=emitted.append))
        entry = consume_terminal_timeout(
            "diag-second-run", run_id="r-second")
        self.assertTrue(entry["verdict_emitted"])
        # A fence predating the consuming run is popped, not kept.
        mark_terminal_timeout("diag-second-run", "routine_deadline",
                              run_id="r-third")
        fence_at = terminal_fence("diag-second-run")["at"]
        self.assertIsNone(consume_terminal_timeout(
            "diag-second-run", started_monotonic=fence_at + 10))
        self.assertIsNone(terminal_fence("diag-second-run"))


class ScreenshotDigestDowngradeTests(unittest.TestCase):
    def test_preexisting_name_without_digest_is_not_captured(self):
        verdict = build_verdict(
            run_id="r-shot", routine_key="alliance_tasks",
            instance_id="diag-shot2", outcome="failure",
            label="alliance_tech_destination_unverified",
            duration_ms=1000, result={"screenshot": "old_frame.png"})
        self.assertEqual(verdict["screenshot"], "old_frame.png")
        self.assertEqual(verdict["screenshot_state"], "unknown_unhashed")
        self.assertIsNone(verdict["screenshot_sha256"])

    def test_malformed_digest_downgrades_valid_digest_captures(self):
        bad = build_verdict(
            run_id="r-shot", routine_key="alliance_tasks",
            instance_id="diag-shot2", outcome="failure",
            label="alliance_tech_destination_unverified",
            duration_ms=1000,
            result={"screenshot": "f.png",
                    "screenshot_sha256": "not-a-hash"})
        self.assertEqual(bad["screenshot_state"], "unknown_unhashed")
        self.assertIsNone(bad["screenshot_sha256"])
        good = build_verdict(
            run_id="r-shot", routine_key="alliance_tasks",
            instance_id="diag-shot2", outcome="failure",
            label="alliance_tech_destination_unverified",
            duration_ms=1000,
            result={"screenshot": "f.png",
                    "screenshot_sha256": "a" * 64})
        self.assertEqual(good["screenshot_state"], "captured")
        self.assertEqual(good["screenshot_sha256"], "a" * 64)


class UnmappedFailureCodeTests(unittest.TestCase):
    def test_unmapped_exception_code_is_named_never_unknown(self):
        for failure_class in (None, "transient", "permanent", "safety"):
            with self.subTest(failure_class=failure_class):
                code = failure_code_for(
                    "totally novel glorp failure", failure_class)
                self.assertNotEqual(code, "unknown")
                self.assertRegex(code, r"^[a-z][a-z0-9_]+$")
        self.assertEqual(
            failure_code_for("totally novel glorp failure"),
            "unclassified_routine_failure")
        self.assertEqual(
            failure_code_for("totally novel glorp failure"),
            failure_code_for("totally novel glorp failure"))

    def test_unknown_label_never_reaches_verdict(self):
        verdict = build_verdict(
            run_id="r-code", routine_key="scan_characters",
            instance_id="diag-code", outcome="failure", label="unknown",
            duration_ms=1000, result={})
        self.assertEqual(verdict["label"],
                         "unclassified_routine_failure")


class WhatsNewParityTests(unittest.TestCase):
    def test_entry_exactly_once_both_files_cap_respected(self):
        root = Path(__file__).resolve().parents[1]
        data = json.loads(
            (root / "app" / "static" / "whats-new.json").read_text(
                encoding="utf-8"))
        js = (root / "app" / "static" / "logos-whatsnew.js").read_text(
            encoding="utf-8")
        match = re.search(r"var WHATS_NEW = (\{.*\});", js)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1)), data)
        titles = [entry["title"] for entry in data["monkeybot"]]
        self.assertEqual(
            titles.count(
                "Alliance proof and terminal verdicts tell the truth"), 1)
        self.assertLessEqual(len(data["monkeybot"]), 14)


class DeadlineWatchdogIntegrationTests(unittest.TestCase):
    """_execute_task_with_deadline stall and deadline quarantine."""

    def _manager(self, release):
        from app import runtime_worker
        from app.runtime_worker import DirectRuntimeManager

        class FakeExecutor:
            def __init__(self):
                self.cancelled = []
                self.emitted = []

            def execute(self, task, instance, options, stop_event,
                        rules=None):
                release.wait(timeout=10)
                return {"success": True}

            def cancel_routine(self, instance_id, reason):
                self.cancelled.append((instance_id, reason))

            def _emit_terminal_timeout_verdict(self, instance_id,
                                               routine_key, label,
                                               duration_ms):
                self.emitted.append((instance_id, routine_key, label))
                return True

        manager = DirectRuntimeManager.__new__(DirectRuntimeManager)
        manager._lock = threading.Lock()
        manager._quarantine = {}
        manager.deadline_grace_seconds = 0.05
        manager.executor = FakeExecutor()
        return manager, runtime_worker

    def _run(self, manager, runtime_worker, key, options):
        fleet = types.ModuleType("app.fleet_command")
        fleet.instance_screen_lock = lambda _id: _NullContext()
        context = {
            "task": {"routine_key": "scan_characters", "id": "task-9"},
            "instance": {"id": key}, "options": options, "rules": {}}
        with patch.dict(sys.modules, {"app.fleet_command": fleet}), \
                patch.object(runtime_worker, "_LeaseHeartbeat",
                             lambda *a, **k: _NullContext()), \
                patch.object(runtime_worker, "record_execution_log",
                             lambda *a, **k: None):
            return manager._execute_task_with_deadline(
                key, "task-9", context, None, "agent-1")

    def test_stall_quarantine_emits_terminal_verdict(self):
        from app.routine_deadlines import RoutineStallError
        release = threading.Event()
        manager, runtime_worker = self._manager(release)
        beats = iter([
            {"progress": 1, "stalled": False, "step": "capture",
             "age_seconds": 1.0, "elapsed_seconds": 1.0, "detail": ""},
            {"progress": 1, "stalled": True, "step": "capture",
             "age_seconds": 46.0, "elapsed_seconds": 46.0,
             "detail": ""}])
        try:
            with patch("app.run_verdict.heartbeat",
                       side_effect=lambda _id: next(beats)):
                with self.assertRaises(RoutineStallError):
                    self._run(manager, runtime_worker, "diag-stall",
                              {"deadline_seconds": 60})
        finally:
            release.set()
        self.assertEqual(manager.executor.emitted, [
            ("diag-stall", "scan_characters",
             "routine_timeout_no_heartbeat")])
        self.assertIn("diag-stall", manager._quarantine)
        consume_terminal_timeout("diag-stall")

    def test_deadline_quarantine_emits_terminal_verdict(self):
        from app.routine_deadlines import RoutineDeadlineError
        release = threading.Event()
        manager, runtime_worker = self._manager(release)
        try:
            with patch("app.run_verdict.heartbeat",
                       return_value={"progress": 1, "stalled": False,
                                     "step": "capture",
                                     "age_seconds": 0.1,
                                     "elapsed_seconds": 0.1,
                                     "detail": ""}):
                with self.assertRaises(RoutineDeadlineError):
                    self._run(manager, runtime_worker, "diag-deadline",
                              {"deadline_seconds": 0.2})
        finally:
            release.set()
        self.assertEqual(manager.executor.emitted, [
            ("diag-deadline", "scan_characters", "routine_deadline")])
        self.assertIn("diag-deadline", manager._quarantine)
        consume_terminal_timeout("diag-deadline")


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False



if __name__ == "__main__":
    unittest.main()
