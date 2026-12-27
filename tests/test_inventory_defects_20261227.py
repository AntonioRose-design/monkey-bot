"""Inventory-defect sweep 2026-12-27: tier copy, dead options, scan-only
event labels, supply_caravan config-required. Proof stays 0/5."""
import unittest

from app.automation import CATALOG, RETIRED_OPTIONS, safe_options
from app.auto_explorer import EVENT_CENTER_NAMES
from app.event_center_suite import (
    EVENT_COVERAGE, EVENT_HANDLER_KEYS, SCAN_ONLY_EVENT_NAMES,
)
from app.licensing import (
    ROUTINE_TIERS, TIERS, TIER_PROFILES, routine_counts_by_tier,
)
from app.routines import auto_shield


class TierCopyMatchesMapTests(unittest.TestCase):
    def test_counts_27_44_50(self):
        self.assertEqual(routine_counts_by_tier(),
                         {"STANDARD": 27, "ELITE": 44, "LEGENDARY_VIP": 50})

    def test_entitlements_follow_routine_tiers(self):
        self.assertNotIn("event_automation", TIERS["STANDARD"]["entitlements"])
        self.assertIn("event_automation", TIERS["ELITE"]["entitlements"])
        self.assertNotIn("deep_resource_scanning",
                         TIERS["ELITE"]["entitlements"])
        self.assertIn("deep_resource_scanning",
                      TIERS["LEGENDARY_VIP"]["entitlements"])
        self.assertIn("auto_shield_defense",
                      TIERS["STANDARD"]["entitlements"])
        self.assertNotIn("50_plus_routines",
                         TIERS["LEGENDARY_VIP"]["entitlements"])
        self.assertEqual(ROUTINE_TIERS["event_center_sweep"], "ELITE")
        self.assertEqual(ROUTINE_TIERS["deep_tally_scan"], "LEGENDARY_VIP")
        self.assertEqual(ROUTINE_TIERS["shield"], "STANDARD")

    def test_flyer_copy_follows_routine_tiers(self):
        basic = " ".join(TIER_PROFILES["STANDARD"]["flyer_features"])
        elite = " ".join(TIER_PROFILES["ELITE"]["flyer_features"])
        vip = " ".join(TIER_PROFILES["LEGENDARY_VIP"]["flyer_features"])
        self.assertNotIn("Event automation", basic)
        self.assertIn("Shield protection", basic)
        self.assertIn("Event automation", elite)
        self.assertNotIn("Deep resource scanning", elite)
        self.assertNotIn("Auto shield", elite)
        self.assertIn("Deep resource scanning", vip)


class DeadOptionTests(unittest.TestCase):
    def test_retired_options_gone_from_catalog(self):
        for key, retired in RETIRED_OPTIONS.items():
            for option in retired:
                self.assertNotIn(option, CATALOG[key][2], f"{key}.{option}")
        self.assertNotIn("tabs", CATALOG["mail"][2])
        self.assertNotIn("claim_gold_only", CATALOG["mail"][2])

    def test_stored_profiles_with_retired_options_load(self):
        for key, retired in RETIRED_OPTIONS.items():
            supplied = {option: True for option in retired}
            merged = safe_options(key, supplied)
            for option in retired:
                self.assertNotIn(option, merged, f"{key}.{option}")

    def test_mail_options_match_executor_and_legacy_tabs_map(self):
        self.assertEqual(set(CATALOG["mail"][2]),
                         {"claim_system_mail", "claim_alliance_mail",
                          "claim_battle_reports", "return_to_nest"})
        merged = safe_options("mail", {"tabs": ["System"],
                                       "claim_gold_only": True})
        self.assertTrue(merged["claim_system_mail"])
        self.assertFalse(merged["claim_alliance_mail"])
        self.assertFalse(merged["claim_battle_reports"])

    def test_auto_shield_toggle_honored(self):
        result = auto_shield.run(None, {"auto_shield": False})
        self.assertEqual(result["skipped"], "auto_shield_disabled")
        self.assertEqual(result["tap_count"], 0)
        self.assertFalse(result["shield_applied"])


class ScanOnlyAndConfigLabelTests(unittest.TestCase):
    def test_scan_only_registry_reconciles_event_names(self):
        self.assertEqual(len(SCAN_ONLY_EVENT_NAMES), 8)
        for name in SCAN_ONLY_EVENT_NAMES:
            self.assertIn(name, EVENT_CENTER_NAMES)
            self.assertNotIn(name, EVENT_HANDLER_KEYS)
            self.assertEqual(EVENT_COVERAGE[name], "scan_only")
        named_handlers = [n for n in EVENT_CENTER_NAMES
                          if n in EVENT_HANDLER_KEYS]
        self.assertEqual(len(named_handlers) + len(SCAN_ONLY_EVENT_NAMES),
                         len(EVENT_CENTER_NAMES))

    def test_card_labels_name_scan_only_and_config_required(self):
        self.assertIn("8 scan-only", CATALOG["event_center_sweep"][0])
        self.assertIn("set Main Nest first", CATALOG["supply_caravan"][0])
        self.assertEqual(
            CATALOG["supply_caravan"][2]["target_main_nest_name"], "")


if __name__ == "__main__":
    unittest.main()
