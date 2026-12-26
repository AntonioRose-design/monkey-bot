from app.build_info import builds_match
from app.routine_deadlines import ROUTINE_DEADLINE_OVERRIDES
from app.run_verdict import build_verdict, parse_diamonds, verdict_line, beat, heartbeat, clear_heartbeat

def test_parse_diamonds():
    assert parse_diamonds("61.4K") == 61400
    assert parse_diamonds("1,234") == 1234
    assert parse_diamonds("unreadable") is None

def test_verdict_pass_and_negative_delta():
    v = build_verdict(run_id="r1", routine_key="scan_characters", instance_id="oz",
                      outcome="success", label="ok", duration_ms=84000,
                      result={"characters_scanned": 6},
                      diamonds_before=61400, diamonds_after=61400)
    assert v["verdict"] == "pass" and v["diamonds_delta"] == 0
    assert "VERDICT PASS" in verdict_line(v)
    bad = build_verdict(run_id="r2", routine_key="scan_characters", instance_id="oz",
                        outcome="success", label="ok", duration_ms=1000,
                        result={"characters_scanned": 6},
                        diamonds_before=61400, diamonds_after=61000)
    assert bad["verdict"] == "fail" and bad["label"] == "diamond_delta_negative"
    assert bad["streak_after"] == 0

def test_builds_match_running_commit():
    assert builds_match({"commit": "aaaa1111", "runningCommit": "bbbb2222"}, "aaaa1111") is False
    assert builds_match({"commit": "aaaa1111", "runningCommit": "aaaa1111"}, "aaaa1111") is True

def test_scan_deadline_not_20min():
    assert ROUTINE_DEADLINE_OVERRIDES["scan_characters"] <= 300

def test_heartbeat():
    beat("oz-test", "roster_scroll_7", "23 cards")
    hb = heartbeat("oz-test")
    assert hb["step"] == "roster_scroll_7" and hb["stalled"] is False
    clear_heartbeat("oz-test")
    assert heartbeat("oz-test") is None


def test_zero_action_never_passes_verdict():
    for result in (None, {}, {"tap_count": 0}, {"taps": []},
                   {"skipped": "already_done"}, {"gold_claims": 0},
                   {"characters_scanned": 0},
                   {"completed_actions": [{"status": "skipped"}]},
                   {"tap_count": 3, "skipped": True}):
        v = build_verdict(run_id="z", routine_key="shield",
                          instance_id="oz", outcome="success",
                          label="ok", duration_ms=1000, result=result)
        assert v["verdict"] == "fail", result
        assert v["label"] == "zero_action_not_proven", result
        assert v["streak_after"] == 0 and v["proven"] is False
        assert v["proof_credit"] is False


def test_action_evidence_passes_verdict():
    for result in ({"tap_count": 1}, {"characters_scanned": 6},
                   {"gold_claims": 2},
                   {"outcome_evidence": ["visited:donate"]},
                   {"completed_actions": [{"status": "completed"}]}):
        v = build_verdict(run_id="a", routine_key="daily_quest",
                          instance_id="oz", outcome="success",
                          label="ok", duration_ms=1000, result=result)
        assert v["verdict"] == "pass", result
        assert v["proof_credit"] is True


def test_capture_truncated_never_passes_verdict():
    v = build_verdict(run_id="t", routine_key="scan_characters",
                      instance_id="oz", outcome="success",
                      label="capture_truncated", duration_ms=1000,
                      result={"characters_scanned": 6,
                              "capture_truncated": True})
    assert v["verdict"] == "fail" and v["label"] == "capture_truncated"
    assert v["streak_after"] == 0 and v["proof_credit"] is False


def test_parse_character_cards_flags_clipped_bottom_card():
    from app.character_switcher import parse_character_cards

    def data(rows):
        keys = ("text", "conf", "left", "top", "width", "height",
                "block_num", "par_num", "line_num")
        return {key: [row[i] for row in rows]
                for i, key in enumerate(keys)}

    rows = [
        ("S123 State", 95, 100, 100, 200, 40, 1, 1, 1),
        ("Monkey", 95, 100, 150, 200, 40, 1, 1, 2),
        ("Queen Level 30", 95, 100, 200, 200, 40, 1, 1, 3),
        ("S124 State", 95, 100, 960, 200, 40, 2, 1, 1),
    ]
    parsed = parse_character_cards(data(rows), 1080, 1000)
    assert len(parsed["cards"]) == 1
    assert parsed["capture_truncated"] is True
    assert parsed["truncated_states"] == ["S124 State"]
