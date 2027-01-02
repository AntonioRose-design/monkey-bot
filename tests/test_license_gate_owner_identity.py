"""Lane3 2026-12-28: owner elevation must require a verified identity.

Proposed path in repo: tests/test_license_gate_owner_identity.py
These tests FAIL against monkey-bot main b5a155aa (env flag alone grants
owner VIP; stored status 'expired'/'pending' and malformed expiry still
resolve active; offline classify leaks an unverified tier claim) and PASS
with license-gate-fix.patch. Enforcement is only set inside these tests;
nothing here enables it in production. No real/fake license keys: the
offline case uses a deliberately unverifiable string.
"""
import os
import sqlite3
import unittest
from unittest.mock import patch

from app.licensing import (
    classify_license_key,
    effective_membership,
    require_routine_entitlement,
)

SCHEMA = """
CREATE TABLE membership_licenses (
 license_id TEXT PRIMARY KEY, license_key_hash TEXT NOT NULL UNIQUE,
 tier TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 activated_at TEXT NOT NULL, expires_at TEXT, promo_code TEXT,
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
"""
FUTURE = "2999-01-01T00:00:00+00:00"


def license_db(tier="LEGENDARY_VIP", status="active", expires_at=FUTURE):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.execute(
        "INSERT INTO membership_licenses VALUES "
        "('id1','hash1',?,?,'2026-12-01',?,NULL,'{}')",
        (tier, status, expires_at))
    return db


def empty_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def env(**overrides):
    base = {
        "MONKEYBOT_LICENSE_SECRET": "unit-test-secret",
        "MONKEYBOT_MEMBERSHIP_ENFORCEMENT": "enforced",
        "MONKEYBOT_OWNER_MODE": "0",
        "MONKEYBOT_OWNER_IDENTITY": "",
        "MONKEYBOT_OWNER_ALLOWLIST": "",
    }
    base.update(overrides)
    return base


class OwnerElevationTests(unittest.TestCase):
    def test_owner_flag_alone_does_not_elevate(self):
        with patch.dict(os.environ, env(MONKEYBOT_OWNER_MODE="1")):
            membership = effective_membership(empty_db())
            self.assertFalse(membership["owner_mode"])
            self.assertEqual(membership["owner_state"], "unverified")
            self.assertEqual(membership["state"], "unlicensed")
            self.assertIsNone(membership["tier"])
            with self.assertRaises(PermissionError):
                require_routine_entitlement("deep_tally_scan", empty_db())
            require_routine_entitlement("shield", empty_db())  # safety floor

    def test_wildcard_identity_or_allowlist_never_elevates(self):
        for identity, allowlist in (("*", "*"), ("owner", "*"), ("*", "owner")):
            with self.subTest(identity=identity, allowlist=allowlist):
                with patch.dict(os.environ, env(
                        MONKEYBOT_OWNER_MODE="1",
                        MONKEYBOT_OWNER_IDENTITY=identity,
                        MONKEYBOT_OWNER_ALLOWLIST=allowlist), clear=True):
                    result = effective_membership(empty_db())
                self.assertFalse(result["owner_mode"])
                self.assertEqual(result["owner_state"], "unverified")

    def test_identity_not_on_allowlist_does_not_elevate(self):
        with patch.dict(os.environ, env(
                MONKEYBOT_OWNER_MODE="1",
                MONKEYBOT_OWNER_IDENTITY="someone-else",
                MONKEYBOT_OWNER_ALLOWLIST="beard-owner")):
            membership = effective_membership(empty_db())
            self.assertFalse(membership["owner_mode"])
            self.assertEqual(membership["owner_state"], "unverified")
            self.assertIsNone(membership["tier"])

    def test_allowlisted_identity_elevates(self):
        with patch.dict(os.environ, env(
                MONKEYBOT_OWNER_MODE="1",
                MONKEYBOT_OWNER_IDENTITY=" Beard-Owner ",
                MONKEYBOT_OWNER_ALLOWLIST="other, beard-owner")):
            membership = effective_membership(empty_db())
            self.assertTrue(membership["owner_mode"])
            self.assertEqual(membership["owner_state"], "verified")
            self.assertEqual(membership["state"], "owner")
            self.assertEqual(membership["tier"], "LEGENDARY_VIP")
            require_routine_entitlement("deep_tally_scan", empty_db())

    def test_allowlist_without_flag_does_not_elevate(self):
        with patch.dict(os.environ, env(
                MONKEYBOT_OWNER_IDENTITY="beard-owner",
                MONKEYBOT_OWNER_ALLOWLIST="beard-owner")):
            membership = effective_membership(empty_db())
            self.assertFalse(membership["owner_mode"])
            self.assertEqual(membership["owner_state"], "not_requested")
            self.assertIsNone(membership["tier"])

    def test_unverified_owner_in_beta_is_grandfathered_not_owner(self):
        beta = env(MONKEYBOT_OWNER_MODE="1",
                   MONKEYBOT_MEMBERSHIP_ENFORCEMENT="")
        with patch.dict(os.environ, beta):
            membership = effective_membership(empty_db())
            self.assertFalse(membership["owner_mode"])
            self.assertEqual(membership["owner_state"], "unverified")
            self.assertTrue(membership["grandfathered"])
            self.assertEqual(membership["state"], "unlicensed")

    def test_unverified_owner_does_not_override_revoked(self):
        with patch.dict(os.environ, env(MONKEYBOT_OWNER_MODE="1")):
            membership = effective_membership(license_db(status="revoked"))
            self.assertFalse(membership["owner_mode"])
            self.assertEqual(membership["state"], "revoked")
            self.assertIsNone(membership["tier"])


class StoredEntitlementStateTests(unittest.TestCase):
    def test_stored_expired_status_wins_over_future_expiry(self):
        with patch.dict(os.environ, env()):
            membership = effective_membership(license_db(status="expired"))
            self.assertEqual(membership["state"], "expired")
            self.assertIsNone(membership["tier"])
            self.assertEqual(membership["entitlements"],
                             ["auto_shield_defense"])

    def test_unknown_stored_status_is_invalid_not_active(self):
        with patch.dict(os.environ, env()):
            for status in ("pending", "trial", ""):
                membership = effective_membership(license_db(status=status))
                self.assertEqual(membership["state"], "invalid", status)
                self.assertIsNone(membership["tier"], status)

    def test_malformed_expiry_is_invalid_not_perpetual(self):
        with patch.dict(os.environ, env()):
            membership = effective_membership(
                license_db(expires_at="not-a-date"))
            self.assertEqual(membership["state"], "invalid")
            self.assertIsNone(membership["tier"])

    def test_offline_classify_does_not_leak_unverified_tier(self):
        with patch.dict(os.environ, env(MONKEYBOT_LICENSE_SECRET="")):
            result = classify_license_key("MB1.LEGENDARY_VIP.0.abc.def")
            self.assertEqual(result["state"], "offline")
            self.assertIsNone(result["tier"])
            self.assertIsNone(result["expires_at"])


if __name__ == "__main__":
    unittest.main()
