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
                      diamonds_before=61400, diamonds_after=61400)
    assert v["verdict"] == "pass" and v["diamonds_delta"] == 0
    assert "VERDICT PASS" in verdict_line(v)
    bad = build_verdict(run_id="r2", routine_key="scan_characters", instance_id="oz",
                        outcome="success", label="ok", duration_ms=1000,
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
