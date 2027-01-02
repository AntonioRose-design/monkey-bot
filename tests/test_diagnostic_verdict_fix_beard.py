"""Diagnostic 2027-01-02 regressions (Beard).

Scan: heartbeat age grew for the whole run, 45s quarantine, then a
late PASS with streak credit, screenshot none, delivery not_configured.
Alliance: 70s FAIL alliance_tech_destination_unverified after 2 polls
on OCR Alliance / Alliance Tech / War / Construction / Close / Food /
Water, donation not attempted.
Switch: 219.5s FAIL unknown character_switch_dialog_unproven with
exact name + Switch + Confirm present, no confirmation tapped,
screenshot null, quarantine 165s.

No emulator control anywhere here: fakes, frames, and clocks only.
"""
import hashlib
import time

import pytest
from PIL import Image

from app.auto_explorer import alliance_tech_screen_proof
from app.character_switcher import CharacterSwitcher, switch_dialog_proof
from app.routine_deadlines import RoutineStallError
from app.run_verdict import (
    beat, build_verdict, claim_terminal_verdict, clear_heartbeat,
    clear_terminal_fence, fence_terminal, heartbeat,
    save_terminal_screenshot, terminal_fence)
from app.telemetry import failure_code_for, outcome_for_failure


def _region(label, left=100, top=100):
    return {"label": label, "left": left, "top": top, "width": 200,
            "height": 50, "confidence": 95}


# --- Heartbeat progress -------------------------------------------------

def test_heartbeat_age_resets_on_progress_not_total_duration():
    beat("diag-hb", "capture_png")
    first = heartbeat("diag-hb")
    beat("diag-hb", "capture_ocr_done")
    beat("diag-hb", "roster_scroll_3", "6 cards")
    hb = heartbeat("diag-hb")
    assert hb["progress_count"] == first["progress_count"] + 2
    assert hb["step"] == "roster_scroll_3"
    assert hb["age_seconds"] < 5
    assert hb["stalled"] is False
    assert hb["stall_budget_seconds"] == 45.0
    clear_heartbeat("diag-hb")


def test_stall_error_names_stall_budget_not_routine_deadline():
    err = RoutineStallError("scan_characters", 45.0, 300.0)
    text = str(err)
    assert "routine_timeout_no_heartbeat" in text
    assert "stall budget" in text and "300s routine deadline" in text
    assert failure_code_for(text) == "routine_timeout_no_heartbeat"
    assert outcome_for_failure(text, "transient") == "timeout"


# --- Terminal fence: late success never PASS ----------------------------

def test_fenced_late_scan_success_is_fail_streak_reset_no_credit():
    fence_terminal("diag-fence", "routine_timeout_no_heartbeat")
    try:
        v = build_verdict(
            run_id="r-late", routine_key="scan_characters",
            instance_id="diag-fence", outcome="success", label="ok",
            duration_ms=80800,
            result={"characters_scanned": 6, "startup_ms": 5280})
        assert v["verdict"] == "fail"
        assert v["label"] == "routine_timeout_no_heartbeat"
        assert v["streak_after"] == 0
        assert v["proof_credit"] is False
        assert v["counts_toward_proof"] is False
        assert v["quarantined"] is True
        assert v["late_outcome"] == "pass"
        # Speed budgets measured, not vibes.
        assert v["speed"]["budget_ms"] == 90000
        assert v["speed"]["over_budget"] is False
        assert v["speed"]["startup_ms"] == 5280
        assert v["speed"]["startup_over_budget"] is False
    finally:
        clear_terminal_fence("diag-fence")


def test_terminal_verdict_claimed_exactly_once():
    fence_terminal("diag-claim", "routine_timeout_no_heartbeat")
    try:
        assert claim_terminal_verdict("diag-claim") is True
        assert claim_terminal_verdict("diag-claim") is False
        assert terminal_fence("diag-claim")["verdict_claimed"] is True
    finally:
        clear_terminal_fence("diag-claim")
    assert claim_terminal_verdict("diag-unfenced") is True


def test_speed_budget_over_flagged_without_changing_proof():
    v = build_verdict(
        run_id="r-slow", routine_key="switch_characters",
        instance_id="diag-slow", outcome="success", label="ok",
        duration_ms=219500, result={"outcome_evidence": ["switched"],
                                    "startup_ms": 7000})
    assert v["speed"]["over_budget"] is True
    assert v["speed"]["startup_over_budget"] is True


# --- Terminal screenshot --------------------------------------------------

def test_terminal_screenshot_saved_with_hash(tmp_path):
    image = Image.new("RGB", (1080, 1920), (20, 30, 40))
    path, digest = save_terminal_screenshot("run-1", image, root=tmp_path)
    assert path and path.endswith("terminal_run-1.png")
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert digest == hashlib.sha256(data).hexdigest()
    v = build_verdict(
        run_id="run-1", routine_key="alliance_tasks",
        instance_id="diag-shot", outcome="failure",
        label="alliance_tech_destination_unverified", duration_ms=70000,
        result={"screenshot_sha256": digest}, screenshot_path=path)
    assert v["screenshot"] == path
    assert v["screenshot_state"] == "captured"
    assert v["screenshot_sha256"] == digest


def test_no_frame_screenshot_is_explicit_unknown():
    assert save_terminal_screenshot("run-2", None) == (None, None)
    v = build_verdict(
        run_id="run-2", routine_key="switch_characters",
        instance_id="diag-noshot", outcome="failure",
        label="character_switch_dialog_unproven", duration_ms=219500,
        result={})
    assert v["screenshot"] is None
    assert v["screenshot_state"] == "unknown_no_frame"


# --- Alliance destination anchors (mutation style) ------------------------

DIAGNOSTIC_TECH = ["Alliance", "Alliance Tech", "War", "Construction",
                   "Close", "Food", "Water"]


def test_alliance_diagnostic_anchor_set_proves_destination():
    regions = [_region(label, 100 + i * 10, 100 + i * 60)
               for i, label in enumerate(DIAGNOSTIC_TECH)]
    proof = alliance_tech_screen_proof(
        " ".join(DIAGNOSTIC_TECH), regions)
    assert proof["proven"] is True
    assert "tech_category_tabs" in proof["evidences"]
    assert "tech_resource_pair" in proof["evidences"]


@pytest.mark.parametrize("dropped", ["War", "Construction", "Food",
                                     "Water", "Alliance Tech"])
def test_alliance_anchor_mutation_breaks_proof(dropped):
    labels = [label for label in DIAGNOSTIC_TECH if label != dropped]
    regions = [_region(label) for label in labels]
    assert alliance_tech_screen_proof(
        " ".join(labels), regions)["proven"] is False


def test_alliance_hub_tile_plus_resource_bar_is_not_proof():
    labels = ["Alliance Tech", "Alliance Help", "Gift Level",
              "Food", "Water"]
    regions = [_region(label) for label in labels]
    assert alliance_tech_screen_proof(
        " ".join(labels), regions)["proven"] is False


def test_alliance_wait_polls_past_two_frames_to_proof():
    from app.runtime_worker import DirectADBExecutor

    def frame(labels, scene="alliance"):
        return {"image": Image.new("RGB", (1080, 1920), (10, 10, 10)),
                "regions": [_region(label, 100, 100 + i * 80)
                            for i, label in enumerate(labels)],
                "text": " ".join(labels), "fingerprint": " ".join(labels),
                "vision_intelligence_v4": {"scene": scene,
                                           "confidence": 0.9}}

    hub = ["Alliance Tech", "Alliance Help", "Gift Level"]
    tech = DIAGNOSTIC_TECH + ["Donate", "Contribution 3/10"]
    after = DIAGNOSTIC_TECH + ["Donation limit reached"]
    frames = [frame(hub), frame(hub), frame(tech, "alliance_tech"),
              frame(after, "alliance_tech")]
    executor = DirectADBExecutor.__new__(DirectADBExecutor)
    executor._clock = time.monotonic
    executor._sleep = lambda _s: None
    executor._best_region = lambda insp, labels: next(
        (r for r in insp["regions"] if r["label"] in labels), None)
    taps = []

    def tap(_id, _label, _adb, _serial, inspection, region, tap_list,
            stop_event=None, **_kw):
        taps.append(region["label"])
        tap_list.append({"label": region["label"]})
        return frames.pop(0) if frames else inspection

    executor._tap_verified_region = tap
    executor._capture_inspection = lambda *a, **k: (
        frames.pop(0) if frames else frame(hub))
    _inspection, result = executor._complete_alliance_tech_donation(
        "diag-alliance", "Alliance Tasks", "adb", "serial",
        frame(hub), [], stop_event=None)
    # Tile tap, two unproven polls, proof on the third frame, donate.
    assert taps == ["Alliance Tech", "Donate"]
    assert result["donations"] == 1


# --- Switch dialog proof (mutation style) ---------------------------------

def _dialog(name="Beard of Oz", anchors=("Switch", "Confirm")):
    lines = [{"text": name, "confidence": 95, "left": 100, "top": 400,
              "width": 300, "height": 40}]
    lines += [{"text": anchor, "confidence": 96, "left": 100 + i * 220,
               "top": 700, "width": 180, "height": 50}
              for i, anchor in enumerate(anchors)]
    return {"text": " ".join([name, *anchors]), "lines": lines}


def test_switch_dialog_exact_name_switch_confirm_proves():
    proof = switch_dialog_proof(_dialog(), "Beard of Oz")
    assert proof["proven"] is True
    assert proof["evidences"] == ["exact_character_name", "switch_anchor",
                                  "confirm_anchor"]


@pytest.mark.parametrize("mutated", [
    ("Beard of Oz2", ("Switch", "Confirm")),
    ("beard of oz", ("Switch", "Confirm")),
    ("Beard of Oz", ("Confirm",)),
    ("Beard of Oz", ("Switch",)),
    ("Beard of Oz", ()),
])
def test_switch_dialog_mutation_breaks_proof(mutated):
    name, anchors = mutated
    assert switch_dialog_proof(
        _dialog(name, anchors), "Beard of Oz")["proven"] is False


def test_switch_dialog_name_in_grouped_sentence_and_word_boxes():
    frame = {
        "text": "Switch to Beard of Oz Confirm Cancel",
        "lines": [{"text": "Switch to Beard of Oz", "confidence": 94,
                   "left": 80, "top": 400, "width": 500, "height": 40},
                  {"text": "Cancel Confirm", "confidence": 95,
                   "left": 100, "top": 700, "width": 420, "height": 50}],
        "ocr_data": {
            "text": ["Cancel", "Confirm"], "conf": ["95", "96"],
            "left": ["100", "340"], "top": ["700", "700"],
            "width": ["180", "180"], "height": ["50", "50"],
            "block_num": ["1", "1"], "par_num": ["1", "1"],
            "line_num": ["2", "2"]},
    }
    assert switch_dialog_proof(frame, "Beard of Oz")["proven"] is True
    switcher = CharacterSwitcher(sleeper=lambda _s: None)
    control = switcher._confirm_control(frame)
    assert control["text"] == "Confirm"
    assert control["left"] == 340


def test_switch_wait_is_wall_clock_not_sleep_counted():
    clock = [0.0]
    captures = []

    def fake_capture(_id, _adb, _serial):
        clock[0] += 4.0  # each capture costs 4s of wall time
        captures.append(clock[0])
        return {"text": "loading", "lines": []}

    beats = []
    switcher = CharacterSwitcher(
        sleeper=lambda _s: None, clock=lambda: clock[0],
        progress=lambda step, detail="", frame=None: beats.append(step))
    switcher._capture = fake_capture
    result = switcher._wait_for_scene(
        {"text": "loading", "lines": []}, lambda frame: False,
        "adb", "serial", timeout=12.0)
    assert result is None
    # 12s wall budget at 4s per capture: at most 3 captures, never the
    # old sleep-counted dozens that burned 165s of quarantine.
    assert len(captures) <= 3
    assert clock[0] <= 16.0
    assert beats  # progress beaten every poll


def test_failure_codes_never_unknown_for_diagnostic_labels():
    for code in ("character_switch_dialog_unproven",
                 "alliance_tech_destination_unverified",
                 "routine_timeout_no_heartbeat"):
        assert failure_code_for(f"[{code}] expected x") == code
