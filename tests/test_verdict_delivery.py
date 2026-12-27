"""Verdict delivery drain (Beard 2026-12-27): sent only on ack."""
import json
from urllib.error import HTTPError

import pytest

from app.run_verdict import build_verdict, drain_outbox, emit_verdict


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def make_verdict(run_id="run-1"):
    return build_verdict(
        run_id=run_id, routine_key="gift_center", instance_id="oz",
        outcome="failure", label="zero_action_not_proven", duration_ms=1000,
        result={}, diamonds_before=61400, diamonds_after=61400)


@pytest.fixture(autouse=True)
def credential_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MONKEY_BOT_REMOTE_HOST_ID", "monkeybot-desktop")
    monkeypatch.setenv("MONKEY_BOT_REMOTE_HOST_TOKEN", "x" * 40)
    monkeypatch.setenv("MONKEY_BOT_REMOTE_CONFIG_PATH", str(tmp_path / "none.json"))
    monkeypatch.delenv("MONKEYBOT_VERDICT_ENDPOINT", raising=False)


def seed_outbox(base, *verdicts):
    base.mkdir(parents=True, exist_ok=True)
    (base / "outbox.jsonl").write_text(
        "".join(json.dumps(v) + "\n" for v in verdicts), encoding="utf-8")


def ack_opener(calls, ack=None):
    def opener(request, timeout=None):
        calls.append(request)
        body = json.loads(request.data.decode())
        return FakeResponse(ack or {
            "ok": True, "delivered": ["discord"],
            "run_id": body["verdict"]["run_id"]})
    return opener


def test_sent_only_on_matching_ack(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())
    calls = []
    results = drain_outbox(base, opener=ack_opener(calls))
    assert results["run-1"] == {"state": "sent"}
    assert calls[0].full_url == "https://accountmaster.pages.dev/api/verdict-report"
    assert calls[0].headers["X-relay-host-id"] == "monkeybot-desktop"
    rec = json.loads((base / "delivery.jsonl").read_text().strip())
    assert rec["run_id"] == "run-1" and rec["state"] == "sent"


def test_ack_mismatch_is_failed_not_sent(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())
    results = drain_outbox(base, opener=ack_opener(
        [], ack={"ok": True, "delivered": ["discord"], "run_id": "other"}))
    assert results["run-1"] == {"state": "failed", "reason": "ack_mismatch"}


def test_http_error_is_failed_with_code(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())

    def opener(request, timeout=None):
        raise HTTPError(request.full_url, 501, "setup", {}, None)

    results = drain_outbox(base, opener=opener)
    assert results["run-1"] == {"state": "failed", "reason": "http_501"}


def test_no_credential_is_not_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("MONKEY_BOT_REMOTE_HOST_ID")
    monkeypatch.delenv("MONKEY_BOT_REMOTE_HOST_TOKEN")
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())
    calls = []
    results = drain_outbox(base, opener=ack_opener(calls))
    assert results["run-1"]["state"] == "not_configured"
    assert calls == []


def test_disabled_endpoint_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("MONKEYBOT_VERDICT_ENDPOINT", "off")
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())
    assert drain_outbox(base, opener=ack_opener([])) == {}
    v = emit_verdict(make_verdict("run-off"), root=tmp_path,
                     opener=ack_opener([]))
    assert v["delivery"]["state"] == "not_configured"


def test_plain_http_endpoint_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("MONKEYBOT_VERDICT_ENDPOINT", "http://example.com/hook")
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict())
    calls = []
    results = drain_outbox(base, opener=ack_opener(calls))
    assert results["run-1"] == {"state": "failed", "reason": "endpoint_not_https"}
    assert calls == []


def test_acked_never_resent_and_drain_oldest_first(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict("old-1"), make_verdict("old-2"),
                make_verdict("old-1"))
    calls = []
    first = drain_outbox(base, opener=ack_opener(calls))
    assert list(first) == ["old-1", "old-2"]
    assert len(calls) == 2
    second = drain_outbox(base, opener=ack_opener(calls))
    assert second == {} and len(calls) == 2


def test_429_stops_drain(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    seed_outbox(base, make_verdict("a"), make_verdict("b"))
    calls = []

    def opener(request, timeout=None):
        calls.append(request)
        raise HTTPError(request.full_url, 429, "slow", {}, None)

    results = drain_outbox(base, opener=opener)
    assert list(results) == ["a"] and len(calls) == 1


def test_emit_writes_outbox_and_delivery_sent(tmp_path):
    calls = []
    v = emit_verdict(make_verdict("emit-1"), root=tmp_path,
                     opener=ack_opener(calls))
    assert v["delivery"] == {"state": "sent"}
    base = tmp_path / "logs" / "verdicts"
    on_disk = json.loads((base / "emit-1.json").read_text())
    assert on_disk["delivery"] == {"state": "sent"}
    assert "emit-1" in (base / "outbox.jsonl").read_text()


def test_screenshot_basename_only_in_payload(tmp_path):
    base = tmp_path / "logs" / "verdicts"
    verdict = make_verdict()
    verdict["screenshot"] = "C:\\Users\\Admin\\shot.png"
    seed_outbox(base, verdict)
    calls = []
    drain_outbox(base, opener=ack_opener(calls))
    body = json.loads(calls[0].data.decode())
    assert body["verdict"]["screenshot"] == "shot.png"
