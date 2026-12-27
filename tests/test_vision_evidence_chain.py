"""Vision evidence chain (Beard 2026-12-27): execution / objective /
character / device / fresh captures stamped on every verdict, missing
links explicit, zero-action talents never verified. Proof stays 0/5."""
from unittest.mock import patch

import app.runtime_worker as rw


def _executor():
    ex = rw.DirectADBExecutor.__new__(rw.DirectADBExecutor)
    ex._telemetry_runs = {}
    ex._capture_counters = {"oz": {"count": 4, "total_ms": 400,
                                   "fast": 3, "full": 1}}
    ex._active_devices = {"oz": ("adb", "127.0.0.1:5555")}
    return ex


def _finish(ex, metadata, identity=None):
    captured = {}
    context = {"run_id": "r1", "instance_id": "oz",
               "routine_key": "gift_center",
               "identity": identity if identity is not None else {
                   "account_id": "a1", "character_id": "c1",
                   "character_name": "Beard of Oz", "nest_id": "character:c1",
                   "attempt": 1},
               "started_monotonic": 0.0, "popup_count": 0,
               "dismissal_count": 0, "parked_popup_keys": set()}
    with patch.object(rw, "safe_record_run_event", lambda *a, **k: None), \
         patch.object(rw, "safe_finish_routine_run",
                      lambda *a, **k: captured.update(k)):
        ex._finish_telemetry_run(context, "success", metadata=metadata)
    return captured["metadata"]


def test_evidence_chain_complete_links():
    meta = _finish(_executor(), {"executor": "windows_adb",
                                 "gift_claims": 1,
                                 "outcome_evidence": ["claimed"]})
    chain = meta["evidence_chain"]
    assert chain["complete"] is True
    assert chain["execution"]["executor"] == "windows_adb"
    assert chain["objective"]["productive_met"] is True
    assert "gift" in chain["objective"]["productive_requirement"]
    assert chain["character"]["character_name"] == "Beard of Oz"
    assert chain["device"]["adb_serial"] == "127.0.0.1:5555"
    assert chain["fresh_captures"] == {
        "count": 4, "fast": 3, "full": 1,
        "vision_default_on": True, "captured": True}
    assert meta["verdict"]["evidence_chain"] == chain


def test_evidence_chain_missing_links_never_invented():
    ex = _executor()
    ex._capture_counters = {}
    ex._active_devices = {}
    meta = _finish(ex, {"executor": None}, identity={})
    chain = meta["evidence_chain"]
    assert chain["complete"] is False
    assert chain["character"]["character_name"] is None
    assert chain["device"]["adb_serial"] is None
    assert chain["fresh_captures"]["captured"] is False
    # Missing productive evidence still earns no credit.
    assert meta["verdict"]["proof_credit"] is False
    assert meta["verdict"]["label"] == "zero_action_not_proven"


def test_recording_executor_is_named_in_chain():
    meta = _finish(_executor(), {"executor": "saved_visual_recording",
                                 "claims": 1})
    assert meta["evidence_chain"]["execution"]["executor"] == \
        "saved_visual_recording"


def test_talents_zero_action_source_is_neutral_skip():
    src = open("app/runtime_worker.py", encoding="utf-8").read()
    block = src.split('if routine_key == "talents":', 1)[1][:700]
    assert '"verified":False' in block
    assert "talent_preset_no_verified_change" in block
    assert '"verified_skip":True' in block
