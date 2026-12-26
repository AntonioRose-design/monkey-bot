import os
import pathlib
import re
import sqlite3
import time
import unittest
from unittest.mock import patch

from app.licensing import (
    CHARGING_ENABLED,
    GRACE_DAYS,
    MEMBERSHIP_COMING_SOON,
    ROUTINE_ENTITLEMENTS,
    ROUTINE_TIERS,
    SAFETY_FLOOR_ROUTINES,
    TIERS,
    classify_license_key,
    effective_membership,
    issue_license_key,
    membership_catalog,
    record_reserve_interest,
    require_routine_entitlement,
    routine_counts_by_tier,
    verify_license_key,
)

SECRET_ENV = {"MONKEYBOT_LICENSE_SECRET": "unit-test-secret",
              "MONKEYBOT_OWNER_MODE": "0"}
LICENSE_SCHEMA = """
CREATE TABLE membership_licenses (
 license_id TEXT PRIMARY KEY, license_key_hash TEXT NOT NULL UNIQUE,
 tier TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 activated_at TEXT NOT NULL, expires_at TEXT, promo_code TEXT,
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
"""


def license_db(tier="ELITE", status="active", expires_at=None):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(LICENSE_SCHEMA)
    db.execute(
        "INSERT INTO membership_licenses VALUES ('id1','hash1',?,?,'2026-12-01',?,NULL,'{}')",
        (tier, status, expires_at))
    return db


class MembershipTests(unittest.TestCase):
    def test_tier_entitlements_are_cumulative(self):
        standard = TIERS["STANDARD"]["entitlements"]
        elite = TIERS["ELITE"]["entitlements"]
        vip = TIERS["LEGENDARY_VIP"]["entitlements"]
        self.assertTrue(standard.issubset(elite))
        self.assertTrue(elite.issubset(vip))
        self.assertEqual(
            [TIERS[x]["monthly_usd"] for x in ("STANDARD", "ELITE", "LEGENDARY_VIP")],
            [10, 25, 34.99])

    def test_signed_license_key_round_trip_and_expiry(self):
        with patch.dict(os.environ, SECRET_ENV):
            key = issue_license_key("ELITE", nonce="fixed")
            self.assertEqual(verify_license_key(key)["tier"], "ELITE")
            self.assertIsNone(verify_license_key(key + "x"))
            self.assertIsNone(verify_license_key(
                issue_license_key("STANDARD", expires_at=1)))

    def test_routine_entitlement_mapping(self):
        self.assertEqual(ROUTINE_ENTITLEMENTS["deep_tally_scan"],
                         "deep_resource_scanning")
        self.assertEqual(ROUTINE_ENTITLEMENTS["alliance_support"],
                         "smart_alliance_support")
        self.assertEqual(ROUTINE_ENTITLEMENTS["auto_shield_defense"],
                         "auto_shield_defense")

    def test_every_catalog_routine_is_mapped_to_a_tier(self):
        # Parse the catalog source (no FastAPI import needed) so a new
        # routine cannot silently ship unmapped/free.
        source = (pathlib.Path(__file__).resolve().parents[1]
                  / "app" / "automation.py").read_text(encoding="utf-8")
        catalog_block = source[source.index("CATALOG={"):
                               source.index("\n}\n\n# Every catalog")]
        catalog_keys = set(re.findall(r'^"([a-z0-9_]+)":\(', catalog_block, re.M))
        self.assertEqual(len(catalog_keys), 50)
        self.assertEqual(set(ROUTINE_TIERS), catalog_keys | {"deep_tally_scan"})
        self.assertEqual(routine_counts_by_tier(),
                         {"STANDARD": 28, "ELITE": 45, "LEGENDARY_VIP": 51})

    def test_safety_floor_is_never_paywalled(self):
        self.assertIn("auto_shield_defense", TIERS["STANDARD"]["entitlements"])
        for routine in SAFETY_FLOOR_ROUTINES:
            self.assertEqual(ROUTINE_TIERS[routine], "STANDARD")
        # Even enforced + expired: shield still runs.
        env = {**SECRET_ENV, "MONKEYBOT_MEMBERSHIP_ENFORCEMENT": "enforced"}
        with patch.dict(os.environ, env):
            db = license_db(status="expired", expires_at="2020-01-01T00:00:00+00:00")
            require_routine_entitlement("shield", db)
            require_routine_entitlement("auto_shield_defense", db)

    def test_coming_soon_beta_is_grandfathered_not_sold(self):
        self.assertTrue(MEMBERSHIP_COMING_SOON)
        self.assertFalse(CHARGING_ENABLED)
        with patch.dict(os.environ, SECRET_ENV):
            membership = effective_membership(license_db(tier="STANDARD",
                                                         status="revoked"))
            # Revoked is reported honestly, but beta access is full and
            # never labelled as a paid tier.
            self.assertEqual(membership["state"], "revoked")
            self.assertTrue(membership["grandfathered"])
            self.assertEqual(membership["licensed_tier"], "STANDARD")
            require_routine_entitlement("host_rally", license_db(status="revoked"))
            empty = sqlite3.connect(":memory:")
            empty.row_factory = sqlite3.Row
            empty.executescript(LICENSE_SCHEMA)
            unlicensed = effective_membership(empty)
            self.assertEqual(unlicensed["state"], "unlicensed")
            self.assertTrue(unlicensed["grandfathered"])

    def test_enforced_mode_gates_by_tier_and_fails_closed(self):
        env = {**SECRET_ENV, "MONKEYBOT_MEMBERSHIP_ENFORCEMENT": "enforced"}
        with patch.dict(os.environ, env):
            standard = license_db(tier="STANDARD")
            require_routine_entitlement("gather_resources", standard)
            with self.assertRaises(PermissionError):
                require_routine_entitlement("deep_tally_scan", standard)
            with self.assertRaises(PermissionError):
                require_routine_entitlement("host_rally", standard)
            with self.assertRaises(PermissionError):
                require_routine_entitlement("not_a_routine", standard)
            elite = license_db(tier="ELITE")
            with self.assertRaises(PermissionError):
                require_routine_entitlement("deep_tally_scan", elite)
            with self.assertRaises(PermissionError):
                require_routine_entitlement("join_rally", elite)
            vip = license_db(tier="LEGENDARY_VIP")
            require_routine_entitlement("deep_tally_scan", vip)
            require_routine_entitlement("join_rally", vip)

    def test_license_states_are_distinct(self):
        now = int(time.time())
        with patch.dict(os.environ, SECRET_ENV):
            active = issue_license_key("ELITE", expires_at=now + 86400)
            self.assertEqual(classify_license_key(active, now=now)["state"], "active")
            grace = issue_license_key("ELITE", expires_at=now - 86400)
            self.assertEqual(classify_license_key(grace, now=now)["state"], "grace")
            self.assertIsNotNone(verify_license_key(grace))
            expired = issue_license_key(
                "ELITE", expires_at=now - (GRACE_DAYS + 1) * 86400)
            self.assertEqual(classify_license_key(expired, now=now)["state"],
                             "expired")
            self.assertEqual(classify_license_key("MB1.ELITE.0.x.bad",
                                                  now=now)["state"], "invalid")
            self.assertEqual(classify_license_key("nonsense", now=now)["state"],
                             "invalid")
        with patch.dict(os.environ, {"MONKEYBOT_LICENSE_SECRET": "",
                                     "MONKEYBOT_OWNER_MODE": "0"}):
            # No secret on this host: offline/unverifiable, not invalid.
            self.assertEqual(
                classify_license_key("MB1.ELITE.0.abc.def")["state"], "offline")

    def test_stored_license_grace_and_expiry_states(self):
        env = {**SECRET_ENV, "MONKEYBOT_MEMBERSHIP_ENFORCEMENT": "enforced"}
        with patch.dict(os.environ, env):
            from datetime import datetime, timedelta, timezone
            grace_expiry = (datetime.now(timezone.utc)
                            - timedelta(days=1)).isoformat()
            membership = effective_membership(
                license_db(tier="ELITE", expires_at=grace_expiry))
            self.assertEqual(membership["state"], "grace")
            self.assertEqual(membership["tier"], "ELITE")
            old_expiry = (datetime.now(timezone.utc)
                          - timedelta(days=GRACE_DAYS + 1)).isoformat()
            membership = effective_membership(
                license_db(tier="ELITE", expires_at=old_expiry))
            self.assertEqual(membership["state"], "expired")
            self.assertIsNone(membership["tier"])
            self.assertEqual(membership["entitlements"], ["auto_shield_defense"])

    def test_catalog_is_honest_about_counts_and_badges(self):
        catalog = membership_catalog()
        self.assertTrue(catalog["coming_soon"])
        self.assertFalse(catalog["charging_enabled"])
        self.assertEqual(catalog["runnable_routine_count"], 51)
        self.assertIn("28", catalog["routine_count_discrepancy"])
        self.assertEqual(catalog["dev_verified"]["measured_verified"], [])
        self.assertEqual(catalog["dev_verified"]["provisional"],
                         ["scan_characters", "daily_login_rewards"])
        self.assertEqual(
            [catalog["tiers"][t]["routine_count"]
             for t in ("STANDARD", "ELITE", "LEGENDARY_VIP")], [28, 45, 51])

    def test_reserve_interest_is_local_and_idempotent(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        first = record_reserve_interest(db, "ELITE", contact="@ant",
                                        founding_offer_code="FIRST5")
        self.assertFalse(first["already_reserved"])
        self.assertTrue(first["stored_locally_only"])
        again = record_reserve_interest(db, "ELITE", contact="@ant")
        self.assertTrue(again["already_reserved"])
        with self.assertRaises(ValueError):
            record_reserve_interest(db, "DIAMOND")
        with self.assertRaises(ValueError):
            record_reserve_interest(db, "ELITE", founding_offer_code="FREE100")


if __name__ == "__main__":
    unittest.main()
