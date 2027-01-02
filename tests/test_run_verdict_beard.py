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
                      result={"tap_count": 5, "characters_scanned": 3},
                      diamonds_before=61400, diamonds_after=61400)
    assert v["verdict"] == "pass" and v["diamonds_delta"] == 0
    assert "VERDICT PASS" in verdict_line(v)
    bad = build_verdict(run_id="r2", routine_key="scan_characters", instance_id="oz",
                        outcome="success", label="ok", duration_ms=1000,
                        result={"tap_count": 5},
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

def test_verified_noop_is_honest_terminal_but_not_proof():
    # Beard review PR #281: verified no-op passes honestly but must NOT
    # build a clean-run proof streak.
    v = _verdict({"tap_count": 0, "already_done": True,
                  "reason": "already_done_no_claimable"})
    assert v["verdict"] == "fail" and v["verified_noop"] is True
    assert v["label"] == "zero_action_not_proven"
    assert v["counts_toward_proof"] is False and v["proof_credit"] is False
    assert v["streak_after"] == 0 and v["proven"] is False

def test_verified_noop_x3_does_not_prove():
    for _ in range(3):
        v = _verdict({"tap_count": 2, "taps": ["a", "b"],
                      "already_done": True, "claims": 0,
                      "reason": "already_done_no_claimable"})
        assert v["verdict"] == "fail"
        assert v["label"] == "zero_action_not_proven"
        assert v["proof_credit"] is False
        assert v["streak_after"] == 0 and v["proven"] is False

def test_missing_action_evidence_fails_closed():
    # Beard review PR #281: no evidence at all is not proof of work,
    # however clean the success / destination proof looks.
    for result in ({}, {"verified": True},
                   {"verified": True,
                    "destination_proof": {"proven": True}}):
        v = _verdict(result)
        assert v["verdict"] == "fail"
        assert v["label"] == "zero_action_not_proven"
        assert v["evidence_missing"] is True
        assert v["counts_toward_proof"] is False
        assert v["streak_after"] == 0 and v["proven"] is False

def _streak_with_rows(rows):
    import json
    from unittest.mock import patch
    from app.run_verdict import streak_for
    class _DB:
        def execute(self, *a):
            return self
        def fetchall(self):
            return [{"outcome": o, "metadata_json": json.dumps(m)}
                    for o, m in rows]
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    with patch("app.database.connect", return_value=_DB()), \
         patch("app.telemetry.ensure_telemetry_schema", lambda db: None):
        return streak_for("daily_quests")

def _row(meta, label="ok", verdict="pass"):
    return ("success", {**meta, "verdict": {"verdict": verdict,
                                            "label": label}})

def test_historical_streak_breaks_on_non_proof_rows():
    clean = _row({"tap_count": 3, "claims": 1})
    # Missing-evidence historical success breaks the streak.
    assert _streak_with_rows([clean, _row({}), clean, clean]) == 1
    assert _streak_with_rows([_row({}), clean, clean, clean]) == 0
    # Verified no-op historical row breaks / never extends.
    noop = _row({"tap_count": 0, "already_done": True},
                label="verified_noop")
    assert _streak_with_rows([noop, noop, noop]) == 0
    assert _streak_with_rows([clean, noop, clean, clean]) == 1
    # Zero-action and truncated historical rows break too.
    assert _streak_with_rows(
        [clean, _row({"tap_count": 0}), clean, clean]) == 1
    assert _streak_with_rows(
        [clean, clean, clean]) == 3

def test_runtime_copies_all_evidence_keys():
    from app.run_verdict import EVIDENCE_KEYS
    from app.runtime_worker import proof_evidence_metadata
    result = {k: 1 for k in EVIDENCE_KEYS}
    result["unrelated"] = "dropped"
    meta = proof_evidence_metadata(result)
    assert set(meta) == set(EVIDENCE_KEYS)
    assert all(meta[k] == 1 for k in EVIDENCE_KEYS)
    for key in ("claims", "donations", "help_count", "completed_actions",
                "actions", "truncated", "already_claimed",
                "alliance_tech_donations", "milestone_claims"):
        assert key in meta

def test_skipped_takes_precedence_over_tap_count():
    for result in ({"skipped": "disabled", "tap_count": 9},
                   {"status": "verified_skip", "tap_count": 9,
                    "claims": 2},
                   {"verified_skip": True, "tap_count": 9}):
        v = _verdict(result)
        assert v["verdict"] == "fail"
        assert v["label"] == "zero_action_not_proven"
        assert v["proof_credit"] is False and v["streak_after"] == 0

def test_outcome_evidence_counts_as_proof():
    # Generic routines: productive outcome evidence, never taps alone.
    v = build_verdict(run_id="rx", routine_key="base_rewards",
                      instance_id="oz", outcome="success", label="ok",
                      duration_ms=1000,
                      result={"tap_count": 0,
                              "outcome_evidence": ["claimed_gold"],
                              "timing": {"first_action_ms": 100,
                                         "steps": [{"name": "tap",
                                                    "kind": "tap",
                                                    "duration_ms": 100}]}},
                      identity_evidence={
                          "character": {"account_id": "acct-oz",
                                        "character_id": "char-oz",
                                        "character_name": "Beard of Oz"},
                          "device": {"instance_id": "oz",
                                     "adb_serial": "serial-oz"}})
    assert v["verdict"] == "pass" and v["proof_credit"] is True
    # Daily Quest table: outcome list alone is not gold/milestone proof.
    v = _verdict({"tap_count": 0, "outcome_evidence": ["claimed_gold"]})
    assert v["verdict"] == "fail" and v["proof_credit"] is False

def test_readonly_work_with_evidence_passes():
    v = build_verdict(run_id="rx", routine_key="scan_characters",
                      instance_id="oz", outcome="success", label="ok",
                      duration_ms=1000,
                      result={"tap_count": 0, "characters_scanned": 3})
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
