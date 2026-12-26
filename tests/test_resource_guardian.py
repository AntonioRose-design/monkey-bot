import tempfile
import unittest
from pathlib import Path

from app.automation import safe_execution_rules
from app.resource_guardian import ResourceGuardian


def _rules(**guardian_overrides):
    result = safe_execution_rules({})
    result["resource_guardian"].update(guardian_overrides)
    return result


def _guardian(tmp_path):
    engine = ResourceGuardian(tmp_path / "guardian.sqlite3")
    engine.begin_run("slot-1")
    return engine


def _evaluate(engine, *, action, text="", routine="hunt_predator", inspection=None, rules=None, options=None):
    return engine.evaluate_action(
        instance_id="slot-1", scope_id="nest-1", routine_key=routine,
        routine_label=routine, action_label=action, screen_text=text,
        inspection=inspection or {}, rules=rules or safe_execution_rules({}),
        options=options or {},
    )


class ResourceGuardianTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def test_visual_threat_is_recorded_as_alert_without_spending(self):
        engine = _guardian(self.tmp_path)
        engine.record_threat_alert(
            "slot-1", "red_edge_pulse", {"priority": "high"}, scope_id="nest-1",
        )
        from app.database import connect
        with connect(engine.db_path) as db:
            row = db.execute(
                "SELECT decision,reason,after_json,scope_id FROM resource_guardian_audit ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(row["decision"], "ALERT")
        self.assertEqual(row["reason"], "red_edge_pulse")
        self.assertEqual(row["scope_id"], "nest-1")
        self.assertIn('"paid_spend_allowed": false', row["after_json"])

    def test_diamond_purchase_and_buy_use_are_denied_and_audited(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(engine, action="Buy & Use", text="Peace Shield • 8-Hour • 50 Diamonds", routine="shield")
        assert result["decision"] == "DENY"
        assert "permanently blocked" in result["reason"]


    def test_dispatch_cost_estimate_and_reserve_floor_are_enforced(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="March", text="Stamina: 60/100 • AP: 40/50 • Cost: 10 Stamina",
            rules=_rules(max_stamina_per_run=30),
        )
        assert result["decision"] == "ALLOW"
        assert result["before"]["stamina"]["current"] == 60
        assert result["after"]["stamina"]["remaining"] == 50

        low = _evaluate(
            engine, action="March", text="Stamina: 35/100 • AP: 40/50 • Cost: 10 Stamina",
        )
        assert low["decision"] == "DENY"
        assert "reserve" in low["reason"]


    def test_dispatch_fails_closed_when_cost_or_balance_is_unreadable(self):
        engine = _guardian(self.tmp_path)
        unknown_cost = _evaluate(engine, action="Attack", text="Stamina: 90/100")
        assert unknown_cost["decision"] == "DENY"
        assert "cost estimate is missing" in unknown_cost["reason"]

        unknown_balance = _evaluate(engine, action="March", text="Cost: 10 Stamina")
        assert unknown_balance["decision"] == "DENY"
        assert "not OCR-confirmed" in unknown_balance["reason"]


    def test_per_run_stamina_allowance_is_enforced(self):
        engine = _guardian(self.tmp_path)
        rules = _rules(max_stamina_per_run=12)
        first = _evaluate(engine, action="March", text="Stamina 80/100 • AP 40/50 • Cost 8 Stamina", rules=rules)
        second = _evaluate(engine, action="March", text="Stamina 72/100 • AP 40/50 • Cost 8 Stamina", rules=rules)
        assert first["decision"] == "ALLOW"
        assert second["decision"] == "DENY"
        assert "allowance" in second["reason"]


    def test_resource_spend_uses_before_cost_after_estimates_and_floors(self):
        engine = _guardian(self.tmp_path)
        text = "Food 120K/100K • Leaf 80K/50K • Water 70K/40K • Fungus 60K/30K"
        result = _evaluate(
            engine, action="Upgrade", text=text, routine="building_upgrading",
            rules=_rules(min_food=10_000, min_leaf=20_000, min_water=20_000, min_fungus=20_000),
        )
        assert result["decision"] == "ALLOW"
        assert result["before"]["food"] == {"current": 120_000, "cost": 100_000}
        assert result["after"]["food"]["remaining"] == 20_000

        blocked = _evaluate(
            engine, action="Upgrade", text=text, routine="building_upgrading",
            rules=_rules(min_food=25_000),
        )
        assert blocked["decision"] == "DENY"
        assert "Food" in blocked["reason"]


    def test_base_resource_action_requires_explicit_cost_estimates(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="Start Research", text="Research Lab • Food 120K • Leaf 80K",
            routine="research",
        )
        assert result["decision"] == "DENY"
        assert "no explicit OCR" in result["reason"]


    def test_only_verified_inventory_shield_use_is_allowed(self):
        engine = _guardian(self.tmp_path)
        selected = "8-Hour Charged Peace Shield"
        result = _evaluate(
            engine, action="Use",
            text="8-Hour Charged Peace Shield x1 • Buy & Use • 500 Diamonds",
            routine="shield",
            inspection={"_verified_owned_shield_use": selected},
            options={"shield_priority": [selected, "2-Hour Peace Shield"]},
        )
        assert result["decision"] == "ALLOW"
        assert "inventory-only" in result["reason"]

        unverified = _evaluate(
            engine, action="Use", text="8-Hour Charged Peace Shield x1",
            routine="shield", inspection={},
            options={"shield_priority": [selected]},
        )
        assert unverified["decision"] == "DENY"
        assert "verified owned inventory" in unverified["reason"]


    def test_speedups_are_limited_to_configured_free_or_owned_items(self):
        engine = _guardian(self.tmp_path)
        free = _evaluate(engine, action="Free", text="Free 1m Speed Up", routine="research")
        assert free["decision"] == "ALLOW"

        item = _evaluate(
            engine, action="Use", text="Bag • Speedup item x4", routine="research",
        )
        assert item["decision"] == "ALLOW"

        denied = _evaluate(
            engine, action="Use", text="Bag • Speedup item x4", routine="research",
            rules=_rules(allow_item_speedups=False),
        )
        assert denied["decision"] == "DENY"


    def test_resource_box_use_obeys_per_run_limit(self):
        engine = _guardian(self.tmp_path)
        text = "Bag • Bag Resource Box x5 • Use"
        first = _evaluate(engine, action="Use", text=text, routine="heal_wounded", options={"auto_use_bag_resource_boxes": True})
        second = _evaluate(
            engine, action="Use", text=text, routine="heal_wounded",
            rules=_rules(max_resource_boxes_per_run=1), options={"auto_use_bag_resource_boxes": True},
        )
        assert first["decision"] == "ALLOW"
        assert second["decision"] == "DENY"
        assert "cap" in second["reason"]


    def test_resource_guardian_audit_summary_reports_allow_and_deny(self):
        engine = _guardian(self.tmp_path)
        _evaluate(engine, action="March", text="Stamina 80/100 • AP 40/50 • Cost 10 Stamina")
        _evaluate(engine, action="Attack", text="Stamina 80/100")
        summary = engine.audit_summary("nest-1")
        assert summary["allowed"] == 1
        assert summary["denied"] == 1
        assert summary["total"] == 2
        assert summary["last_decision"] == "DENY"
        assert summary["last_action"] == "hunt_predator • Attack"


    def test_resource_guardian_hard_locks_and_numeric_limits_are_validated(self):
        for field in ("enabled", "block_diamonds", "require_cost_estimates"):
            with self.assertRaises(Exception):
                safe_execution_rules({"resource_guardian": {field: False}})
        with self.assertRaises(Exception):
            safe_execution_rules({"resource_guardian": {"max_resource_boxes_per_run": 21}})


    def test_dispatch_uses_configured_per_routine_allowance(self):
        engine = _guardian(self.tmp_path)
        rules = safe_execution_rules({
            "resource_guardian": {
                "routine_allowances": {
                    "hunt_predator": {"stamina": 6},
                    "join_rally": {"stamina": 18},
                }
            }
        })
        hunt = _evaluate(
            engine, action="March", text="Stamina 80/100 • AP 40/50 • Cost 8 Stamina",
            routine="hunt_predator", rules=rules,
        )
        rally = _evaluate(
            engine, action="March", text="Stamina 80/100 • AP 40/50 • Cost 8 Stamina",
            routine="join_rally", rules=rules,
        )
        assert hunt["decision"] == "DENY"
        assert "allowance" in hunt["reason"]
        assert rally["decision"] == "ALLOW"


    def test_healing_is_restricted_to_healing_pool_free_or_owned_items(self):
        engine = _guardian(self.tmp_path)
        pool = _evaluate(
            engine, action="Heal", text="Healing Pool • Wounded Ants",
            routine="heal_wounded", options={"healing_pool_only": True},
        )
        assert pool["decision"] == "ALLOW"

        unowned = _evaluate(
            engine, action="Use", text="Healing Medicine • Purchase",
            routine="heal_wounded", options={"healing_pool_only": False},
        )
        assert unowned["decision"] == "DENY"

        owned = _evaluate(
            engine, action="Use", text="Bag • Healing Medicine x2",
            routine="heal_wounded", options={"healing_pool_only": False},
        )
        assert owned["decision"] == "ALLOW"


    def test_global_ap_reserve_is_required_even_when_only_stamina_is_spent(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="March",
            text="Stamina 70/100 • AP 10/50 • Cost 8 Stamina",
            routine="hunt_predator",
        )
        assert result["decision"] == "DENY"
        assert "AP policy" in result["reason"]


    def test_direct_diamond_control_is_unconditionally_blocked(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(engine, action="Diamonds", text="Wallet • 5,000", routine="daily_quest")
        assert result["decision"] == "DENY"
        assert result["category"] == "diamonds"


    def test_reward_modal_heading_and_reward_text_do_not_block_free_ok(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="OK",
            text="Notice on Streamlining Pack Purchase Process • Diamond x50",
            routine="daily_login_rewards",
            inspection={"vision_intelligence_v4": {"scene": "modal_dialog"}},
        )
        assert result["decision"] == "ALLOW"
        assert result["category"] == "navigation"

    def test_modal_direct_diamond_control_remains_blocked(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="Diamonds",
            text="Notice on Streamlining Pack Purchase Process • Diamond x50",
            routine="daily_login_rewards",
            inspection={"vision_intelligence_v4": {"scene": "modal_dialog"}},
        )
        assert result["decision"] == "DENY"
        assert result["category"] == "diamonds"

    def test_nest_hud_remote_diamond_balance_and_topup_copy_do_not_block_navigation(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="More",
            text="Diamonds: 25,000\\nTop-up\\nBuy",
            routine="event_center_sweep",
            inspection={"vision_intelligence_v4": {"scene": "nest_overview"}},
        )
        assert result["decision"] == "ALLOW"
        assert result["category"] == "navigation"

    def test_nest_hud_direct_diamond_control_remains_blocked(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="Diamonds", text="Diamonds: 25,000\\nTop-up",
            routine="event_center_sweep",
            inspection={"vision_intelligence_v4": {"scene": "nest_overview"}},
        )
        assert result["decision"] == "DENY"
        assert result["category"] == "diamonds"


    def test_nest_drawer_remote_diamond_balance_does_not_block_navigation(self):
        engine = _guardian(self.tmp_path)
        result = _evaluate(
            engine, action="Event Center",
            text="Diamonds: 25,000\\nTop-up\\nBuy",
            routine="event_center_sweep",
            inspection={"vision_intelligence_v4": {"scene": "left_drawer_open"}},
        )
        assert result["decision"] == "ALLOW"
        assert result["category"] == "navigation"

