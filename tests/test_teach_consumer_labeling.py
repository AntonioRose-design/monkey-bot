"""Execution-path tests: teach consumption, failure labeling, polling, export."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import ui_brain
from app.failure_dataset import FailureDataset, scrub_evidence, xray_polling_policy
from app.teach_consumer import TeachAnchorConsumer, verify_transition

ACTION = {
    "label": "Claim All", "x_pct": 0.5, "y_pct": 0.8,
    "screen_dhash": "0123456789abcdef", "template_dhash": "fedcba9876543210",
    "screen_width": 900, "screen_height": 1600,
    "button_file": "teach_claim_all_abc123.png",
    "metadata_file": "teach_claim_all_abc123.json",
    "node_id": "learned_screen_0123456789abcdef",
}


class TeachConsumerTests(unittest.TestCase):
    def test_query_returns_advisory_candidate_never_tap_authority(self):
        result = TeachAnchorConsumer([ACTION]).query(
            "Claim All", screen_dhash="0123456789abcdef",
            ocr_labels=["Claim All"])
        self.assertFalse(result["tap_authority"])
        cand = result["candidates"][0]
        self.assertEqual(cand["label"], "Claim All")
        self.assertTrue(cand["advisory_only"])
        self.assertFalse(cand["tap_authority"])
        self.assertTrue(cand["requires_live_corroboration"])
        self.assertTrue(cand["requires_transition_verification"])
        self.assertLessEqual(cand["advisory_score"], 95)

    def test_spend_label_never_surfaces(self):
        evil = {**ACTION, "label": "Buy Diamonds"}
        result = TeachAnchorConsumer([evil]).query("Buy Diamonds")
        self.assertEqual(result["candidates"], [])

    def test_unrelated_label_no_candidate(self):
        result = TeachAnchorConsumer([ACTION]).query("Arena")
        self.assertEqual(result["candidates"], [])

    def test_transition_verification(self):
        self.assertTrue(verify_transition("nest_hud", "alliance_hub",
                                          "alliance_hub")["verified"])
        self.assertFalse(verify_transition("nest_hud", "nest_hud",
                                           "alliance_hub")["verified"])
        # Same-scene claim without outcome evidence is not success.
        self.assertFalse(verify_transition("mail", "mail", "mail")["verified"])
        self.assertTrue(verify_transition(
            "mail", "mail", "mail", outcome_evidence=True)["verified"])


class FailureDatasetTests(unittest.TestCase):
    def test_add_dedupe_golden_and_export_scrubs_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = FailureDataset(Path(tmp) / "failure_dataset")
            rec = ds.add_label(routine="base_rewards", scene="mail",
                               correct_control="Claim All", x_pct=0.5, y_pct=0.8,
                               failure_code="badge_loop_false_success",
                               verified=True, screenshot_bytes=b"\x89PNGfake")
            self.assertFalse(rec["duplicate"])
            again = ds.add_label(routine="base_rewards", scene="mail",
                                 correct_control="Claim All", x_pct=0.5, y_pct=0.8,
                                 screenshot_bytes=b"\x89PNGfake")
            self.assertTrue(again["duplicate"])
            self.assertEqual(len(ds.list_labels()), 1)
            self.assertEqual(len(ds.golden_cases()), 1)
            bundle = ds.export_evidence_bundle(
                extra={"host_token": "sekrit", "routine": "base_rewards"})
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                names = archive.namelist()
                incident = archive.read("incident.json").decode()
            self.assertIn("manifest.json", names)
            self.assertTrue(any(n.startswith("screenshots/") for n in names))
            self.assertNotIn("sekrit", incident)

    def test_spend_control_rejected_as_correct_but_allowed_do_not_tap(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = FailureDataset(Path(tmp))
            with self.assertRaises(ValueError):
                ds.add_label(routine="r", scene="s", correct_control="Buy Now",
                             x_pct=0.1, y_pct=0.1)
            rec = ds.add_label(routine="r", scene="s", correct_control="Buy Now",
                               x_pct=0.1, y_pct=0.1, label_kind="do_not_tap")
            self.assertEqual(rec["label_kind"], "do_not_tap")

    def test_polling_policy_pauses_while_routine_runs(self):
        self.assertTrue(xray_polling_policy(routine_running=True)["paused"])
        self.assertFalse(xray_polling_policy(routine_running=False)["paused"])
        self.assertFalse(xray_polling_policy(
            routine_running=True, teach_mode=True)["paused"])

    def test_scrub_evidence_recursive(self):
        cleaned = scrub_evidence({"a": {"pin_hash": "x", "ok": 1},
                                  "authorization": "y"})
        self.assertEqual(cleaned, {"a": {"ok": 1}})


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.brain = ui_brain.UIBrain(graph_path=root / "ui_graph.json",
                                      db_path=root / "monkeybot.db")
        self.brain.record_taught_action(dict(ACTION))
        self._orig_brain = ui_brain.brain
        ui_brain.brain = self.brain
        app = FastAPI()
        app.include_router(ui_brain.router)
        self.client = TestClient(app)

    def tearDown(self):
        ui_brain.brain = self._orig_brain
        self.tmp.cleanup()

    def test_brain_teach_anchors_consumes_persisted_action(self):
        result = self.brain.teach_anchors("Claim All",
                                          screen_dhash="0123456789abcdef")
        self.assertEqual(result["candidates"][0]["label"], "Claim All")

    def test_endpoints_execute(self):
        resp = self.client.get("/api/ui-brain/teach/anchors",
                               params={"label": "Claim All"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["tap_authority"])

        with mock.patch.object(ui_brain, "_capture_instance",
                               return_value=("adb", "serial", b"\x89PNGfake")):
            resp = self.client.post("/api/ui-brain/failure-labels", json={
                "routine": "mail_rewards", "scene": "mail",
                "correct_control": "Claim All", "x_pct": 0.5, "y_pct": 0.8,
                "instance_id": "inst-1", "verified": True,
                "failure_code": "return_proof_failed"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["golden_regression"])

        resp = self.client.get("/api/ui-brain/failure-labels")
        self.assertEqual(resp.json()["golden_case_count"], 1)

        resp = self.client.get("/api/ui-brain/failure-labels/export")
        self.assertEqual(resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            self.assertIn("manifest.json", archive.namelist())

        resp = self.client.get("/api/ui-brain/xray-polling-policy",
                               params={"routine_running": "true"})
        self.assertTrue(resp.json()["paused"])

    def test_spend_label_endpoint_422(self):
        resp = self.client.post("/api/ui-brain/failure-labels", json={
            "routine": "r", "scene": "s", "correct_control": "Buy Diamonds",
            "x_pct": 0.1, "y_pct": 0.1})
        self.assertEqual(resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()
