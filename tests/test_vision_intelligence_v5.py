from __future__ import annotations

import json

from app import vision_intelligence_v5 as v5


def test_fuzzy_ocr_candidates_ranks_multiline_matches():
    ranked = v5.fuzzy_ocr_candidates("Research Lab", ["Alliance", "Research", "Research Lab", "Settings"])
    assert ranked[0]["text"] == "Research Lab"
    assert ranked[0]["score"] == 1.0


def test_direct_route_success_does_not_run_fallbacks():
    calls = []
    result = v5.recover_route(
        instance_id="slot-1",
        routine="Research",
        expected_target="research_lab",
        direct_attempt=lambda: calls.append("direct") or {"verified": True},
        drawer_attempt=lambda: calls.append("drawer") or True,
        traceback_attempt=lambda: calls.append("traceback") or True,
        secondary_attempt=lambda: calls.append("secondary") or True,
        settle_seconds=0,
    )
    assert result["success"] is True
    assert result["tier"] == 1
    assert calls == ["direct"]


def test_tier_two_success_learns_verified_anchor(tmp_path, monkeypatch):
    graph = tmp_path / "ui_graph.json"
    graph.write_text(json.dumps({"nodes": {}, "edges": []}), encoding="utf-8")
    monkeypatch.setattr(v5, "GRAPH_PATH", graph)
    result = v5.recover_route(
        instance_id="slot-2",
        routine="Building Upgrading",
        expected_target="building_hub",
        direct_attempt=lambda: False,
        drawer_attempt=lambda: {
            "source_screen": "nest_hud",
            "target_screen": "building_hub",
            "anchor": {"label": "Build", "x_pct": 0.12, "y_pct": 0.42},
        },
        traceback_attempt=lambda: (_ for _ in ()).throw(AssertionError("must not traceback")),
        secondary_attempt=lambda: None,
        settle_seconds=0,
    )
    saved = json.loads(graph.read_text(encoding="utf-8"))
    assert result["success"] is True and result["tier"] == 2
    assert saved["self_corrected_routes"][0]["label"] == "Vision 7.0 Self-Corrected & Learned Route"
    assert saved["self_corrected_routes"][0]["anchor"]["label"] == "Build"


def test_failed_route_pauses_after_guarded_recovery_attempts():
    result = v5.recover_route(
        instance_id="slot-3",
        routine="Event Center",
        expected_target="event_center",
        direct_attempt=lambda: False,
        drawer_attempt=lambda: False,
        traceback_attempt=lambda: True,
        secondary_attempt=lambda: False,
        settle_seconds=0,
    )
    assert result["success"] is False
    assert result["paused"] is True
    assert [entry["tier"] for entry in result["attempts"]] == [1, 2, 3, 3]


def test_route_learning_rejects_unverified_anchor(tmp_path, monkeypatch):
    graph = tmp_path / "ui_graph.json"
    graph.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(v5, "GRAPH_PATH", graph)
    assert v5.learn_route("Research", "nest_hud", "research_lab", {}, 2)["saved"] is False


def test_detect_ant_legion_update_required_uses_explicit_update_phrase(monkeypatch):
    import sys
    import types
    fake = types.ModuleType("app.ui_brain")
    fake._capture_instance = lambda instance_id: ("adb", "127.0.0.1:5555", b"frame")
    fake._screen_from_bytes = lambda raw: types.SimpleNamespace(convert=lambda mode: "image")
    fake._ocr_scan = lambda image: ([{"label": "UPDATE REQUIRED"}], "Please install the latest client", "ready")
    monkeypatch.setitem(sys.modules, "app.ui_brain", fake)
    result = v5.detect_ant_legion_update_required("emu-1")
    assert result["detected"] is True
    assert result["phrase"].lower() == "update required"


def test_detect_ant_legion_update_required_ignores_generic_update_word(monkeypatch):
    import sys
    import types
    fake = types.ModuleType("app.ui_brain")
    fake._capture_instance = lambda instance_id: ("adb", "127.0.0.1:5555", b"frame")
    fake._screen_from_bytes = lambda raw: types.SimpleNamespace(convert=lambda mode: "image")
    fake._ocr_scan = lambda image: ([{"label": "Update Settings"}], "Game settings", "ready")
    monkeypatch.setitem(sys.modules, "app.ui_brain", fake)
    result = v5.detect_ant_legion_update_required("emu-1")
    assert result["detected"] is False


def test_detect_ant_legion_update_required_reports_capture_failure(monkeypatch):
    import sys
    import types
    fake = types.ModuleType("app.ui_brain")
    fake._capture_instance = lambda instance_id: (_ for _ in ()).throw(RuntimeError("no frame"))
    monkeypatch.setitem(sys.modules, "app.ui_brain", fake)
    result = v5.detect_ant_legion_update_required("emu-1")
    assert result["detected"] is False
    assert result["reason"] == "vision_capture_unavailable"


def test_detect_ant_legion_update_required_captures_monkey_emulator_guest_via_adb(monkeypatch):
    import sys
    import types
    fake = types.ModuleType("app.ui_brain")
    fake._capture_instance = lambda instance_id: (_ for _ in ()).throw(RuntimeError("not an LDPlayer row"))
    fake._screen_from_bytes = lambda raw: types.SimpleNamespace(convert=lambda mode: "image")
    fake._ocr_scan = lambda image: ([{"label": "UPDATE REQUIRED"}], "", "ready")
    monkeypatch.setitem(sys.modules, "app.ui_brain", fake)

    from app import emulator_scanner, process_utils
    monkeypatch.setattr(emulator_scanner, "probe_monkey_emulator", lambda: {
        "adb_path": "/usr/bin/adb",
        "instances": [{"id": "emu-1", "adb_port": 5555, "adb_serial": "127.0.0.1:5555"}],
    })
    captured = {}
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48)).save(buf, format="PNG")
    frame = buf.getvalue()
    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return types.SimpleNamespace(returncode=0, stdout=frame)
    monkeypatch.setattr(process_utils, "run_hidden", fake_run)

    result = v5.detect_ant_legion_update_required("emu-1")
    assert result["detected"] is True
    assert result["serial"] == "127.0.0.1:5555"
    assert captured["argv"] == [
        "/usr/bin/adb", "-s", "127.0.0.1:5555", "exec-out", "screencap", "-p"
    ]
