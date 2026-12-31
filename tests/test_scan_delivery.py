"""Desktop scan delivery: bundle really saved, really forwarded, honest failure.

Regression for 2026-12-25: client-side delivery claimed "bundle downloaded"
in the desktop webview while 0 files landed in Downloads and nothing
reached Discord (no admin session on localhost).
"""
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import scan_delivery

BUNDLE = {
    "kind": "ant-legion-all-pages-scan",
    "version": 2,
    "universe": "monkeybot-multiplayer",
    "capturedAt": "2026-12-25T10:25:00Z",
    "summary": {"pages": 2, "screenshots": 0, "overlaps": 3, "clipped": 1,
                "blurryImages": 0, "brokenImages": 0, "hOverflowPages": 0},
    "pages": [
        {"universe": "monkeybot", "page": "MonkeyBot Desktop", "capture": "metrics",
         "metrics": {"overlaps": [], "overlapTotal": 3, "clipped": [], "clippedTotal": 1,
                     "images": [], "hOverflow": 0}},
        {"universe": "multiplayer", "page": "Monkey MultiPlayer", "capture": "metrics",
         "metrics": {"overlaps": [], "overlapTotal": 0, "clipped": [], "clippedTotal": 0,
                     "images": [], "hOverflow": 0}},
    ],
}


def _client(monkeypatch, tmp_path, forward_result):
    monkeypatch.setenv("MONKEY_BOT_SCAN_DIR", str(tmp_path))
    monkeypatch.setattr(scan_delivery, "forward_bundle", lambda bundle: forward_result)
    app = FastAPI()
    app.include_router(scan_delivery.router)
    return TestClient(app)


def test_scan_saved_to_downloads_and_delivered(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, {
        "ok": True, "delivered": ["discord"],
        "scores": {"overall": 91, "universes": []}, "verified": False, "bugCount": 4,
    })
    r = client.post("/api/scan-report", json=BUNDLE)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["delivered"] == ["discord"]
    assert body["scores"]["overall"] == 91
    saved = tmp_path / body["savedFile"]
    assert saved.is_file() and saved.stat().st_size > 0
    assert json.loads(saved.read_text())["summary"]["overlaps"] == 3


def test_forward_failure_is_honest_but_bundle_still_saved(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path,
                     {"delivered": [], "error": "relay host credential not enrolled on this PC"})
    r = client.post("/api/scan-report", json=BUNDLE)
    body = r.json()
    assert body["ok"] is False and body["delivered"] == []
    assert "not enrolled" in body["error"]
    assert (tmp_path / body["savedFile"]).is_file()


def test_bad_bundle_rejected(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, {"delivered": ["discord"]})
    assert client.post("/api/scan-report", json={"kind": "nope", "pages": []}).status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_forward_requires_enrolled_host_credential(monkeypatch, tmp_path):
    monkeypatch.setenv("MONKEY_BOT_REMOTE_CONFIG_PATH", str(tmp_path / "missing.json"))
    monkeypatch.delenv("MONKEY_BOT_REMOTE_HOST_ID", raising=False)
    monkeypatch.delenv("MONKEY_BOT_REMOTE_HOST_TOKEN", raising=False)
    result = scan_delivery.forward_bundle(BUNDLE)
    assert result["delivered"] == [] and "not enrolled" in result["error"]


def test_forward_non_delivery_names_multiverse(monkeypatch):
    monkeypatch.setenv("MONKEY_BOT_REMOTE_HOST_ID", "host-1")
    monkeypatch.setenv("MONKEY_BOT_REMOTE_HOST_TOKEN", "x" * 40)

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"ok": false, "delivered": [], "error": "nope"}'

    seen = {}

    def _open(request, timeout=0):
        seen["url"] = request.full_url
        return _Resp()

    monkeypatch.setattr(scan_delivery, "urlopen", _open)
    result = scan_delivery.forward_bundle(BUNDLE)
    assert seen["url"] == "https://ant-legion-multiverse.pages.dev/api/scan-report"
    assert result["error"].startswith("Ant Legion Multiverse did not deliver")
