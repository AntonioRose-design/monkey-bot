"""Verdict delivery: ack-only sent, outbox drain, honest states.

Execution-path tests with a fake opener; no network. unittest style
to match CI discovery (python -m unittest discover -s tests).
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from app.run_verdict import build_verdict, drain_outbox, emit_verdict

TOKEN = "test-token-" + "x" * 32


def _verdict(run_id="run-1"):
    return build_verdict(
        run_id=run_id, routine_key="alliance_tasks",
        instance_id="leidian2", outcome="success",
        label="tech_donation_complete", duration_ms=1200,
        result={"tech_donations": 1})


def _write_outbox(base: Path, verdict) -> None:
    base.mkdir(parents=True, exist_ok=True)
    with (base / "outbox.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(verdict) + "\n")


class _Resp:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class VerdictDeliveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.base = self.tmp / "logs" / "verdicts"
        env = {
            "MONKEYBOT_VERDICT_ENDPOINT":
                "https://accountmaster.pages.dev/api/verdict-report",
            "MONKEY_BOT_REMOTE_HOST_ID": "host-1",
            "MONKEY_BOT_REMOTE_HOST_TOKEN": TOKEN,
            "MONKEY_BOT_REMOTE_CONFIG_PATH": str(self.tmp / "nope.json"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_ack_match_marks_sent_and_records_delivery(self):
        _write_outbox(self.base, _verdict())

        def opener(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["kind"], "monkeybot-run-verdict")
            self.assertEqual(body["verdict"]["run_id"], "run-1")
            self.assertEqual(req.headers["X-relay-host-id"], "host-1")
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": "run-1"})

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(results["run-1"]["state"], "sent")
        log = (self.base / "delivery.jsonl").read_text(encoding="utf-8")
        self.assertIn('"run_id": "run-1"', log)
        self.assertNotIn(TOKEN, log)

    def test_ack_mismatch_is_failed_never_sent(self):
        _write_outbox(self.base, _verdict())
        results = drain_outbox(self.base, opener=lambda req, timeout=None:
                               _Resp({"ok": True, "delivered": ["discord"],
                                      "run_id": "someone-else"}))
        self.assertEqual(results["run-1"]["state"], "failed")
        self.assertEqual(results["run-1"]["reason"], "ack_mismatch")

    def test_http_error_is_failed_with_code(self):
        _write_outbox(self.base, _verdict())

        def opener(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 502, "bad gateway", None, None)

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(results["run-1"]["state"], "failed")
        self.assertEqual(results["run-1"]["reason"], "http_502")

    def test_no_credential_is_not_configured(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            _write_outbox(self.base, _verdict())
            results = drain_outbox(
                self.base,
                opener=lambda req, timeout=None: self.fail(
                    "must not call network"))
        self.assertEqual(results["run-1"]["state"], "not_configured")
        self.assertEqual(results["run-1"]["reason"],
                         "relay_credential_not_enrolled")

    def test_disabled_endpoint_is_not_configured(self):
        with mock.patch.dict(
                os.environ, {"MONKEYBOT_VERDICT_ENDPOINT": "off"}):
            v = _verdict()
            self.assertEqual(v["delivery"]["state"], "not_configured")
            _write_outbox(self.base, v)
            results = drain_outbox(
                self.base,
                opener=lambda req, timeout=None: self.fail(
                    "must not call network"))
        self.assertEqual(results, {})

    def test_plain_http_endpoint_refused(self):
        with mock.patch.dict(os.environ, {
                "MONKEYBOT_VERDICT_ENDPOINT": "http://example.com/x"}):
            _write_outbox(self.base, _verdict())
            results = drain_outbox(
                self.base,
                opener=lambda req, timeout=None: self.fail(
                    "must not call network"))
        self.assertEqual(results["run-1"]["state"], "failed")
        self.assertEqual(results["run-1"]["reason"],
                         "endpoint_not_https")

    def test_acked_never_resent(self):
        _write_outbox(self.base, _verdict("run-old"))
        (self.base / "delivery.jsonl").write_text(
            json.dumps({"run_id": "run-old", "state": "sent"}) + "\n", encoding="utf-8")
        _write_outbox(self.base, _verdict("run-new"))
        seen = []

        def opener(req, timeout=None):
            run_id = json.loads(req.data.decode())["verdict"]["run_id"]
            seen.append(run_id)
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": run_id})

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(seen, ["run-new"])
        self.assertNotIn("run-old", results)

    def test_429_stops_drain(self):
        _write_outbox(self.base, _verdict("run-a"))
        _write_outbox(self.base, _verdict("run-b"))
        calls = []

        def opener(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(
                req.full_url, 429, "slow down", None, None)

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 1)

    def test_emit_end_to_end_sent_on_ack(self):
        def opener(req, timeout=None):
            run_id = json.loads(req.data.decode())["verdict"]["run_id"]
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": run_id})

        v = emit_verdict(_verdict("run-emit"), root=self.tmp,
                         opener=opener)
        self.assertEqual(v["delivery"]["state"], "sent")
        stored = json.loads(
            (self.base / "run-emit.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["delivery"]["state"], "sent")

    def test_screenshot_basename_only_in_payload(self):
        v = build_verdict(
            run_id="run-shot", routine_key="gift_center",
            instance_id="leidian2", outcome="failed", label="x",
            duration_ms=10,
            screenshot_path=r"C:\Users\Admin\shots\oz.png")
        _write_outbox(self.base, v)
        seen = {}

        def opener(req, timeout=None):
            seen.update(json.loads(req.data.decode())["verdict"])
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": "run-shot"})

        drain_outbox(self.base, opener=opener)
        self.assertEqual(seen["screenshot"], "oz.png")


if __name__ == "__main__":
    unittest.main()
