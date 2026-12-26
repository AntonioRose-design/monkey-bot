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

def _verdict(result, label="ok"):
    return build_verdict(run_id="rx", routine_key="daily_quests",
                         instance_id="oz", outcome="success", label=label,
                         duration_ms=1000, result=result)

def test_zero_action_success_is_not_proven():
    v = _verdict({"tap_count": 0, "taps": []})
    assert v["verdict"] == "fail" and v["label"] == "zero_action_not_proven"
    assert v["streak_after"] == 0 and v["proven"] is False

def test_skipped_success_is_not_proven():
    v = _verdict({"skipped": "auto shield disabled", "tap_count": 0})
    assert v["verdict"] == "fail" and v["label"] == "zero_action_not_proven"

def test_verified_noop_still_passes():
    v = _verdict({"tap_count": 0, "already_done": True,
                  "reason": "already_done_no_claimable"})
    assert v["verdict"] == "pass" and v["verified_noop"] is True

def test_readonly_work_with_evidence_passes():
    v = _verdict({"tap_count": 0, "characters_scanned": 3})
    assert v["verdict"] == "pass"

def test_capture_truncated_fails():
    v = _verdict({"tap_count": 2, "capture_truncated": True})
    assert v["verdict"] == "fail" and v["label"] == "capture_truncated"
    assert v["streak_after"] == 0

def test_scan_truncated_identity_is_capture_truncated():
    import pytest
    from app.character_switcher import summarize_scan_roster
    with pytest.raises(RuntimeError, match="capture_truncated"):
        summarize_scan_roster([{"game_state": "S123", "character_name": "LongName...",
                                "is_active": True}])

def test_daily_quest_stranded_screen_named_and_honest_evidence():
    # Consolidated Daily Quest (PR #251 deleted the duplicate routine):
    # stranded Quest screen gets the named label + honest evidence.
    from unittest.mock import Mock, patch
    from app.auto_explorer import DAILY_QUEST_TASKS
    from app.runtime_worker import DirectADBExecutor
    inspection = {"text": "Daily Quest Activity Points", "regions": [],
                  "image": Mock(width=1080, height=1920)}
    options = {t["key"]: False for t in DAILY_QUEST_TASKS}
    options.update({"claim_milestone_chests": False,
                    "claim_gold_only": True})
    for returned, success, label in (
            (False, False, "daily_quest_stranded_quest_screen"),
            (True, True, None)):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        with patch.object(executor, "_capture_inspection",
                          return_value=inspection), \
             patch.object(executor, "_ensure_daily_quest_page",
                          return_value=inspection), \
             patch.object(executor, "_daily_quest_page_proof",
                          return_value={"proven": True, "evidences": ["x"],
                                        "completed_evidence": False}), \
             patch.object(executor, "_claim_daily_quest_gold_claims",
                          return_value=(inspection, 1)), \
             patch.object(executor, "_daily_quest_return_to_hud",
                          return_value=(inspection, returned)), \
             patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_daily_quest(
                {}, {"id": 1}, options, None, "adb", "serial")
        assert result["success"] is success
        assert result["label"] == label and result["reason"] == label
        assert result["milestone_chests_scanned"] is False
        # gold-claim scan runs in-loop and once more at the end
        assert result["claims"] == 2 and result["gold_claims"] == 2
