"""Verdict delivery: enrolled-only, ack-bound sent, no double-send.

Execution-path tests with a fake opener; no network. unittest style
to match CI discovery (python -m unittest discover -s tests).

Spec (Beard, Monkey review): endpoint default-off; only the allowlisted
receiver + enrolled relay credential may send; drain is async from
emit_verdict, cap 3 attempts, 2s per post; not_configured drains are
skipped (no network, no delivery record, outbox retained); one lock
covers append/drain/compaction so nothing double-sends; sent only on
a dict ack bound to the exact run_id sent.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from app.run_verdict import (
    build_verdict, drain_outbox, emit_verdict, join_drain_threads)

TOKEN = "test-token-" + "x" * 32
ENDPOINT = "https://ant-legion-multiverse.pages.dev/api/verdict-report"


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


def _outbox_run_ids(base: Path):
    path = base / "outbox.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["run_id"]
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


class _Resp:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ack_opener(seen=None):
    def opener(req, timeout=None):
        assert timeout == 2.0, timeout  # 2s post cap
        run_id = json.loads(req.data.decode("utf-8"))["verdict"]["run_id"]
        if seen is not None:
            seen.append(run_id)
        return _Resp({"ok": True, "delivered": ["discord"],
                      "run_id": run_id})
    return opener


class VerdictDeliveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.base = self.tmp / "logs" / "verdicts"
        env = {
            "MONKEYBOT_VERDICT_ENDPOINT": ENDPOINT,
            "MONKEY_BOT_REMOTE_HOST_ID": "host-1",
            "MONKEY_BOT_REMOTE_HOST_TOKEN": TOKEN,
            "MONKEY_BOT_REMOTE_CONFIG_PATH": str(self.tmp / "nope.json"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(join_drain_threads, 10)

    # --- ack binding -------------------------------------------------
    def test_ack_match_marks_sent_and_records_delivery(self):
        _write_outbox(self.base, _verdict())

        def opener(req, timeout=None):
            self.assertEqual(timeout, 2.0)
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["kind"], "monkeybot-run-verdict")
            self.assertEqual(body["verdict"]["run_id"], "run-1")
            self.assertEqual(req.headers["X-relay-host-id"], "host-1")
            self.assertEqual(req.full_url, ENDPOINT)
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": "run-1"})

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(results["run-1"]["state"], "sent")
        log = (self.base / "delivery.jsonl").read_text(encoding="utf-8")
        self.assertIn('"run_id": "run-1"', log)
        self.assertNotIn(TOKEN, log)
        self.assertEqual(_outbox_run_ids(self.base), [])  # compacted

    def test_ack_mismatch_is_failed_never_sent(self):
        _write_outbox(self.base, _verdict())
        results = drain_outbox(self.base, opener=lambda req, timeout=None:
                               _Resp({"ok": True, "delivered": ["discord"],
                                      "run_id": "someone-else"}))
        self.assertEqual(results["run-1"]["state"], "failed")
        self.assertEqual(results["run-1"]["reason"], "ack_mismatch")
        self.assertEqual(_outbox_run_ids(self.base), ["run-1"])  # retained

    def test_ack_dict_variants_never_sent(self):
        cases = [
            (["not", "a", "dict"], "ack_malformed"),
            ("sent", "ack_malformed"),
            (None, "ack_malformed"),
            ({"ok": True, "delivered": ["discord"]}, "ack_mismatch"),
            ({"ok": True, "delivered": ["discord"], "run_id": 1},
             "ack_mismatch"),
            ({"ok": False, "delivered": ["discord"], "run_id": "run-1"},
             "ack_not_ok"),
            ({"delivered": ["discord"], "run_id": "run-1"}, "ack_not_ok"),
            ({"ok": True, "delivered": [], "run_id": "run-1"},
             "ack_malformed"),
            ({"ok": True, "delivered": "discord", "run_id": "run-1"},
             "ack_malformed"),
            ({"ok": True, "run_id": "run-1"}, "ack_malformed"),
        ]
        for ack, reason in cases:
            with self.subTest(ack=ack):
                _write_outbox(self.base, _verdict())
                results = drain_outbox(
                    self.base,
                    opener=lambda req, timeout=None, ack=ack: _Resp(ack))
                self.assertEqual(results["run-1"]["state"], "failed")
                self.assertEqual(results["run-1"]["reason"], reason)
                (self.base / "outbox.jsonl").unlink()
                (self.base / "delivery.jsonl").unlink()

    def test_http_error_is_failed_with_code(self):
        _write_outbox(self.base, _verdict())

        def opener(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 502, "bad gateway", None, None)

        results = drain_outbox(self.base, opener=opener)
        self.assertEqual(results["run-1"]["state"], "failed")
        self.assertEqual(results["run-1"]["reason"], "http_502")
        self.assertEqual(_outbox_run_ids(self.base), ["run-1"])

    # --- enrolled-only: default-off, allowlist, credential ----------
    def test_no_endpoint_and_no_credential_skips_drain(self):
        # Auto capture (2027-01-02): enrollment is the switch. With
        # no endpoint env AND no enrolled credential nothing sends;
        # enrolled + no env auto-selects the default (covered in
        # test_auto_capture.py).
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEYBOT_VERDICT_ENDPOINT", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            v = _verdict()
            self.assertEqual(v["delivery"]["state"], "not_configured")
            _write_outbox(self.base, v)
            results = drain_outbox(
                self.base,
                opener=lambda req, timeout=None: self.fail(
                    "must not call network"))
            emitted = emit_verdict(_verdict("run-off"), root=self.tmp,
                                   opener=lambda req, timeout=None:
                                   self.fail("must not call network"))
        self.assertEqual(results, {})
        self.assertEqual(emitted["delivery"],
                         {"state": "not_configured",
                          "reason": "relay_credential_not_enrolled"})
        self.assertFalse((self.base / "delivery.jsonl").exists())
        self.assertEqual(_outbox_run_ids(self.base), ["run-1", "run-off"])

    def test_non_allowlisted_endpoint_skips_drain(self):
        for endpoint, reason in (
                ("https://evil.example.com/api/verdict-report",
                 "endpoint_not_allowlisted"),
                ("https://ant-legion-multiverse.pages.dev/api/other",
                 "endpoint_not_allowlisted"),
                ("http://ant-legion-multiverse.pages.dev/api/verdict-report",
                 "endpoint_not_https")):
            with self.subTest(endpoint=endpoint):
                with mock.patch.dict(
                        os.environ,
                        {"MONKEYBOT_VERDICT_ENDPOINT": endpoint}):
                    _write_outbox(self.base, _verdict())
                    results = drain_outbox(
                        self.base,
                        opener=lambda req, timeout=None: self.fail(
                            "must not call network"))
                    emitted = emit_verdict(
                        _verdict("run-x"), root=self.tmp,
                        opener=lambda req, timeout=None: self.fail(
                            "must not call network"))
                self.assertEqual(results, {})
                self.assertEqual(emitted["delivery"]["reason"], reason)
                self.assertFalse((self.base / "delivery.jsonl").exists())
                (self.base / "outbox.jsonl").unlink()

    def test_no_credential_skips_drain(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_ID", None)
            os.environ.pop("MONKEY_BOT_REMOTE_HOST_TOKEN", None)
            v = _verdict()
            self.assertEqual(v["delivery"]["state"], "not_configured")
            _write_outbox(self.base, v)
            results = drain_outbox(
                self.base,
                opener=lambda req, timeout=None: self.fail(
                    "must not call network"))
            emitted = emit_verdict(_verdict("run-nocred"), root=self.tmp,
                                   opener=lambda req, timeout=None:
                                   self.fail("must not call network"))
        self.assertEqual(results, {})  # skipped, not a delivery record
        self.assertEqual(emitted["delivery"]["reason"],
                         "relay_credential_not_enrolled")
        self.assertFalse((self.base / "delivery.jsonl").exists())
        self.assertEqual(_outbox_run_ids(self.base),
                         ["run-1", "run-nocred"])  # retained for enrollment

    def test_short_token_or_bad_host_id_skips_drain(self):
        for env in ({"MONKEY_BOT_REMOTE_HOST_TOKEN": "short"},
                    {"MONKEY_BOT_REMOTE_HOST_ID": "bad host!"}):
            with self.subTest(env=env):
                with mock.patch.dict(os.environ, env):
                    _write_outbox(self.base, _verdict())
                    results = drain_outbox(
                        self.base,
                        opener=lambda req, timeout=None: self.fail(
                            "must not call network"))
                self.assertEqual(results, {})
                (self.base / "outbox.jsonl").unlink()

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

    # --- no double-send: acked, duplicates, concurrency, cap --------
    def test_acked_never_resent_and_compacted(self):
        _write_outbox(self.base, _verdict("run-old"))
        (self.base / "delivery.jsonl").write_text(
            json.dumps({"run_id": "run-old", "state": "sent"}) + "\n",
            encoding="utf-8")
        _write_outbox(self.base, _verdict("run-new"))
        seen = []
        results = drain_outbox(self.base, opener=_ack_opener(seen))
        self.assertEqual(seen, ["run-new"])
        self.assertNotIn("run-old", results)
        self.assertEqual(_outbox_run_ids(self.base), [])

    def test_duplicate_outbox_lines_sent_once(self):
        _write_outbox(self.base, _verdict("run-dup"))
        _write_outbox(self.base, _verdict("run-dup"))
        seen = []
        drain_outbox(self.base, opener=_ack_opener(seen))
        self.assertEqual(seen, ["run-dup"])
        self.assertEqual(_outbox_run_ids(self.base), [])

    def test_concurrent_drains_never_double_send(self):
        for i in range(3):
            _write_outbox(self.base, _verdict(f"run-{i}"))
        seen = []
        lock = threading.Lock()

        def slow_opener(req, timeout=None):
            run_id = json.loads(req.data.decode())["verdict"]["run_id"]
            with lock:
                seen.append(run_id)
            time.sleep(0.05)
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": run_id})

        threads = [threading.Thread(
            target=drain_outbox, args=(self.base,),
            kwargs={"opener": slow_opener}) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(seen), ["run-0", "run-1", "run-2"])
        self.assertEqual(_outbox_run_ids(self.base), [])

    def test_drain_cap_three_then_next_drain_continues(self):
        for i in range(5):
            _write_outbox(self.base, _verdict(f"run-{i}"))
        seen = []
        first = drain_outbox(self.base, opener=_ack_opener(seen))
        self.assertEqual(sorted(first), ["run-0", "run-1", "run-2"])
        self.assertEqual(_outbox_run_ids(self.base), ["run-3", "run-4"])
        second = drain_outbox(self.base, opener=_ack_opener(seen))
        self.assertEqual(sorted(second), ["run-3", "run-4"])
        self.assertEqual(sorted(seen),
                         ["run-0", "run-1", "run-2", "run-3", "run-4"])
        self.assertEqual(_outbox_run_ids(self.base), [])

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
        self.assertEqual(_outbox_run_ids(self.base), ["run-a", "run-b"])

    # --- emit: async drain, sync seam, payload hygiene --------------
    def test_emit_sync_sent_on_ack(self):
        v = emit_verdict(_verdict("run-emit"), root=self.tmp,
                         opener=_ack_opener(), async_drain=False)
        self.assertEqual(v["delivery"]["state"], "sent")
        stored = json.loads(
            (self.base / "run-emit.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["delivery"]["state"], "sent")
        self.assertEqual(_outbox_run_ids(self.base), [])

    def test_emit_async_returns_pending_then_records_sent(self):
        gate = threading.Event()
        seen = []

        def blocking_opener(req, timeout=None):
            run_id = json.loads(req.data.decode())["verdict"]["run_id"]
            seen.append(run_id)
            gate.wait(5)
            return _Resp({"ok": True, "delivered": ["discord"],
                          "run_id": run_id})

        started = time.monotonic()
        v = emit_verdict(_verdict("run-async"), root=self.tmp,
                         opener=blocking_opener)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(v["delivery"]["state"], "pending")
        # A second emit while the drain is in flight must not double-send.
        emit_verdict(_verdict("run-async-2"), root=self.tmp,
                     opener=blocking_opener)
        gate.set()
        self.assertTrue(join_drain_threads(10))
        self.assertEqual(sorted(seen), ["run-async", "run-async-2"])
        stored = json.loads(
            (self.base / "run-async.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["delivery"]["state"], "sent")
        self.assertEqual(_outbox_run_ids(self.base), [])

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
