import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from app import visual_routine_recorder as recorder


def test_recording_persists_normalized_step_and_template(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "ROOT", tmp_path)
    monkeypatch.setattr(recorder, "DATA_FILE", tmp_path / "recorded_routines.json")
    monkeypatch.setattr(recorder, "TEMPLATE_DIR", tmp_path / "routine_templates")
    rng = np.random.default_rng(42)
    before = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
    after = before.copy()
    after[10:30, 10:30] = 0
    step = recorder.append_step("daily_login_rewards", before, after, 320, 180, wait_ms=650)
    assert step["norm_x"] == pytest.approx(320 / 639)
    assert step["norm_y"] == pytest.approx(180 / 359)
    assert step["wait_ms"] == 650
    assert len(step["before_hash"]) == 64
    assert len(step["after_hash"]) == 64
    assert (tmp_path / step["template_path"].split("/", 1)[-1]).exists()
    saved = recorder.get_recording("daily_login_rewards")
    assert len(saved["steps"]) == 1
    assert recorder.match_step(before, step, threshold=.8) is not None


def test_delete_recording_removes_templates(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "DATA_FILE", tmp_path / "recorded_routines.json")
    monkeypatch.setattr(recorder, "TEMPLATE_DIR", tmp_path / "routine_templates")
    frame = np.random.default_rng(7).integers(0, 255, (160, 240, 3), dtype=np.uint8)
    step = recorder.append_step("alliance_tech", frame, frame.copy(), 120, 80)
    template = recorder.ROOT / step["template_path"]
    assert template.exists()
    assert recorder.delete_recording("alliance_tech") is True
    assert not template.exists()
    assert recorder.get_recording("alliance_tech") is None
