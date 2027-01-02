"""Hub/Tasks/Shield verdict wiring (Beard rulings 2026-12-26).

Productive outcome only; noop/skip neutral no credit; gift tap alone
never counts; Tasks tech_donations>=1; Shield real activation, never
gated, auto_shield default False; tap_count alone never credits.
"""
from unittest.mock import patch

from app.run_verdict import build_verdict, streak_for


OZ_IDENTITY = {"character": {"account_id": "acct-oz",
                             "character_id": "char-oz",
                             "character_name": "Beard of Oz"},
               "device": {"instance_id": "oz", "adb_serial": "serial-oz"}}

def _v(key, result, outcome="success"):
    # These cases simulate Beard of Oz runs: proof credit is exact
    # Oz identity only (2027-01-02), so the helper carries it.
    # Measured timing within budget: unmeasured steps read slow
    # and earn zero proof (speed gate on current main).
    result = {**result, "timing": {"first_action_ms": 100, "steps": [
        {"name": "tap", "kind": "tap", "duration_ms": 100}]}}
    return build_verdict(run_id="rx", routine_key=key, instance_id="oz",
                         outcome=outcome, label="ok", duration_ms=1000,
                         result=result, identity_evidence=OZ_IDENTITY)


def test_hub_gift_outcome_or_proven_help_only():
    assert _v("alliance_hub", {"tap_count": 9, "gift_level_claims": 1,
              "gift_outcome_evidence": ["claim_all_cleared"]}
              )["proof_credit"] is True
    # Gift tap alone (no outcome evidence) never counts.
    v = _v("alliance_hub", {"tap_count": 9, "gift_level_claims": 1})
    assert v["verdict"] == "fail" and v["proof_credit"] is False
    assert _v("alliance_hub", {"tap_count": 5, "help_all_sent": True,
              "help_proven": True,
              "help_evidences": ["successfully provided help"]}
              )["proof_credit"] is True
    # Help tap without proven outcome: attempted, resets, no credit.
    v = _v("alliance_hub", {"tap_count": 5, "help_all_sent": True})
    assert v["proof_credit"] is False and v["streak_neutral"] is False


def test_hub_nothing_pending_noop_neutral_no_credit():
    v = _v("alliance_hub", {"tap_count": 4, "gift_level_claims": 0,
           "help_nothing_pending": True, "help_all_sent": False})
    assert v["verdict"] == "fail" and v["proof_credit"] is False
    assert v["streak_neutral"] is True and v["proven"] is False


def test_tasks_tech_donations_only_help_never_sufficient():
    assert _v("alliance_tasks", {"tap_count": 8, "tech_donations": 1,
              "help_proven": True, "help_all_sent": True}
              )["proof_credit"] is True
    v = _v("alliance_tasks", {"tap_count": 8, "tech_donations": 0,
           "help_proven": True, "help_all_sent": True,
           "gift_level_claims": 1,
           "gift_outcome_evidence": ["claim_all_cleared"]})
    assert v["proof_credit"] is False


def test_tasks_already_done_neutral_no_credit():
    v = _v("alliance_tasks", {"tap_count": 6, "tech_donations": 0,
           "donation_already_done": True})
    assert v["proof_credit"] is False and v["streak_neutral"] is True


def test_shield_real_activation_only_skip_neutral():
    assert _v("shield", {"tap_count": 3, "shield_activations": 1,
              "outcome_evidence": ["owned_shield_count_decreased"]}
              )["proof_credit"] is True
    # Activation count without outcome evidence: no credit.
    assert _v("shield", {"tap_count": 3, "shield_activations": 1}
              )["proof_credit"] is False
    # Outcome list / taps alone: no credit.
    assert _v("shield", {"tap_count": 3,
              "outcome_evidence": ["shield_activation_toast"]}
              )["proof_credit"] is False
    for skip in ("shield above threshold", "auto shield disabled",
                 "NO INVENTORY SHIELD AVAILABLE"):
        v = _v("shield", {"tap_count": 0, "shield_activations": 0,
               "skipped": skip})
        assert v["proof_credit"] is False and v["streak_neutral"] is True
    # Legacy alias key, aligned fields.
    assert _v("auto_shield_defense",
              {"shield_applied": True, "shield_activations": 1,
               "outcome_evidence": ["shield_activation_toast"]}
              )["proof_credit"] is True


def test_shield_never_gated_and_default_off():
    from app.automation import CATALOG
    from app.licensing import SAFETY_FLOOR_ROUTINES
    assert CATALOG["shield"][2]["auto_shield"] is False
    assert "shield" in SAFETY_FLOOR_ROUTINES


def test_five_table_and_generic_tap_count_alone_never_credits():
    for key in ("scan_characters", "daily_quest", "alliance_hub",
                "alliance_tasks", "shield", "base_rewards", "mail"):
        v = _v(key, {"tap_count": 12, "taps": [{"label": "x"}] * 12,
                     "action_count": 12})
        assert v["verdict"] == "fail" and v["proof_credit"] is False, key
    assert _v("scan_characters", {"characters_scanned": 2}
              )["proof_credit"] is True
    assert _v("daily_quest", {"gold_claims": 1})["proof_credit"] is True
    assert _v("daily_quest", {"gold_claims": 0, "milestone_claims": 1}
              )["proof_credit"] is True
    # Cross-routine evidence never leaks into another key's proof.
    assert _v("daily_quest", {"tech_donations": 3}
              )["proof_credit"] is False
    assert _v("scan_characters", {"gold_claims": 3}
              )["proof_credit"] is False


def test_neutral_rows_neither_extend_nor_reset_streak():
    import json

    def row(meta, verdict):
        return {"outcome": "success",
                "metadata_json": json.dumps({**meta, "verdict": verdict})}
    clean = row({"tech_donations": 1},
                {"verdict": "pass", "label": "ok", "proof_credit": True})
    neutral = row({"tech_donations": 0, "donation_already_done": True},
                  {"verdict": "fail", "label": "zero_action_not_proven",
                   "proof_credit": False, "streak_neutral": True})
    attempted = row({"tech_donations": 0},
                    {"verdict": "fail", "label": "zero_action_not_proven",
                     "proof_credit": False, "streak_neutral": False})

    class _DB:
        def __init__(self, rows): self.rows = rows
        def execute(self, *a): return self
        def fetchall(self): return self.rows
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def streak(rows):
        with patch("app.database.connect", return_value=_DB(rows)), \
             patch("app.telemetry.ensure_telemetry_schema", lambda db: None):
            return streak_for("alliance_tasks")
    assert streak([clean, neutral, clean, clean]) == 3
    assert streak([neutral, neutral, neutral]) == 0
    assert streak([clean, attempted, clean, clean]) == 1

def test_gift_center_fresh_claim_with_outcome_only():
    assert _v("gift_center", {"tap_count": 3, "gift_claims": 1,
              "outcome_evidence": ["Login Box:claim_control_cleared"],
              "gift_claim_attempted": True})["proof_credit"] is True
    # Tap/count alone, no post-tap outcome: attempted, resets, no credit.
    v = _v("gift_center", {"tap_count": 3, "gift_claims": 1,
           "gift_claim_attempted": True})
    assert v["proof_credit"] is False and v["streak_neutral"] is False


def test_gift_center_already_claimed_neutral_no_credit():
    v = _v("gift_center", {"tap_count": 2, "gift_claims": 0,
           "already_claimed": True, "verified_noop": True})
    assert v["proof_credit"] is False and v["streak_neutral"] is True


def test_alliance_support_already_done_neutral_no_credit():
    v = _v("alliance_support", {"tap_count": 4, "free_tech_donations": 0,
           "alliance_tech_already_done": True})
    assert v["proof_credit"] is False and v["streak_neutral"] is True
