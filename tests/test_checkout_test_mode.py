"""Stripe checkout must be provably incapable of a live charge.

These tests pin the safety contract: test-mode flag required, live keys
refused, livemode webhooks refused, signature verified, license issued
only on verified payment, idempotent replay, refund/cancel revokes,
one-time claim, CHARGING_ENABLED stays False.
"""
import hashlib
import hmac
import json
import os
import sqlite3
import time
import unittest
import urllib.parse
from unittest.mock import patch

from app.checkout import (
    CheckoutNotConfigured,
    WebhookRejected,
    checkout_config,
    claim_license_key,
    create_checkout_session,
    handle_webhook_event,
    verify_webhook_signature,
)
from app.licensing import CHARGING_ENABLED, classify_license_key

LICENSE_SCHEMA = """
CREATE TABLE membership_licenses (
 license_id TEXT PRIMARY KEY, license_key_hash TEXT NOT NULL UNIQUE,
 tier TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 activated_at TEXT NOT NULL, expires_at TEXT, promo_code TEXT,
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
"""

BASE_ENV = {
    "MONKEYBOT_CHECKOUT_TEST_MODE": "1",
    "STRIPE_SECRET_KEY_TEST": "sk_test_unit",
    "STRIPE_PRICE_BASIC_TEST": "price_basic_test",
    "STRIPE_PRICE_ELITE_TEST": "price_elite_test",
    "STRIPE_PRICE_LEGENDARY_VIP_TEST": "price_vip_test",
    "STRIPE_FOUNDING_COUPON_ID_TEST": "coupon_first5_test",
    "STRIPE_WEBHOOK_SECRET_TEST": "whsec_unit",
    "MONKEYBOT_LICENSE_SECRET": "unit-test-secret",
}


def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(LICENSE_SCHEMA)
    return conn


def paid_event(event_id="evt_1", tier="ELITE"):
    return {
        "id": event_id, "type": "checkout.session.completed",
        "livemode": False,
        "data": {"object": {
            "id": "cs_test_1", "payment_status": "paid",
            "subscription": "sub_test_1", "customer": "cus_test_1",
            "metadata": {"tier": tier},
        }},
    }


def sign(payload: bytes, secret="whsec_unit", timestamp=None):
    ts = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + payload,
                      hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


class CheckoutSafetyTests(unittest.TestCase):
    def test_charging_stays_disabled(self):
        self.assertFalse(CHARGING_ENABLED)
        with patch.dict(os.environ, BASE_ENV):
            config = checkout_config()
        self.assertFalse(config["charging_enabled"])
        self.assertFalse(config["live_charges_possible"])
        self.assertEqual(config["mode"], "test")

    def test_checkout_refused_without_test_mode_flag(self):
        env = {**BASE_ENV, "MONKEYBOT_CHECKOUT_TEST_MODE": "0"}
        with patch.dict(os.environ, env):
            with self.assertRaises(CheckoutNotConfigured):
                create_checkout_session("STANDARD", transport=lambda *a: {})

    def test_live_key_refused(self):
        env = {**BASE_ENV, "STRIPE_SECRET_KEY_TEST": "sk_live_nope"}
        with patch.dict(os.environ, env):
            with self.assertRaises(CheckoutNotConfigured):
                create_checkout_session("STANDARD", transport=lambda *a: {})

    def test_session_uses_tier_price_and_founding_coupon(self):
        captured = {}

        def transport(url, body, headers):
            captured["url"] = url
            captured["form"] = dict(urllib.parse.parse_qsl(body.decode()))
            captured["auth"] = headers["Authorization"]
            return {"id": "cs_test_1", "url": "https://checkout.stripe.com/x",
                    "livemode": False}

        with patch.dict(os.environ, BASE_ENV):
            result = create_checkout_session(
                "LEGENDARY_VIP", founding=True, transport=transport)
        self.assertEqual(result["mode"], "test")
        self.assertEqual(captured["form"]["line_items[0][price]"],
                         "price_vip_test")
        self.assertEqual(captured["form"]["discounts[0][coupon]"],
                         "coupon_first5_test")
        self.assertEqual(captured["form"]["mode"], "subscription")
        self.assertTrue(captured["auth"].startswith("Bearer sk_test_"))

    def test_livemode_session_refused(self):
        with patch.dict(os.environ, BASE_ENV):
            with self.assertRaises(CheckoutNotConfigured):
                create_checkout_session(
                    "STANDARD",
                    transport=lambda *a: {"id": "cs_live", "livemode": True})

    def test_webhook_signature_verified_and_replay_rejected(self):
        payload = json.dumps(paid_event()).encode()
        with patch.dict(os.environ, BASE_ENV):
            event = verify_webhook_signature(payload, sign(payload))
            self.assertEqual(event["id"], "evt_1")
            with self.assertRaises(WebhookRejected):
                verify_webhook_signature(payload, sign(payload, "whsec_wrong"))
            stale = int(time.time()) - 10_000
            with self.assertRaises(WebhookRejected):
                verify_webhook_signature(payload, sign(payload, timestamp=stale))

    def test_livemode_webhook_rejected(self):
        event = paid_event()
        event["livemode"] = True
        payload = json.dumps(event).encode()
        with patch.dict(os.environ, BASE_ENV):
            with self.assertRaises(WebhookRejected):
                verify_webhook_signature(payload, sign(payload))

    def test_paid_event_issues_then_claim_once(self):
        conn = db()
        with patch.dict(os.environ, BASE_ENV):
            result = handle_webhook_event(conn, paid_event())
            self.assertEqual(result["outcome"], "license_issued")
            replay = handle_webhook_event(conn, paid_event())
            self.assertEqual(replay["outcome"], "duplicate_ignored")
            count = conn.execute(
                "SELECT COUNT(*) c FROM membership_licenses").fetchone()["c"]
            self.assertEqual(count, 1)
            claimed = claim_license_key(conn, "cs_test_1")
            self.assertEqual(claimed["tier"], "ELITE")
            self.assertEqual(
                classify_license_key(claimed["license_key"])["state"], "active")
            with self.assertRaises(PermissionError):
                claim_license_key(conn, "cs_test_1")

    def test_unpaid_event_issues_nothing(self):
        conn = db()
        event = paid_event()
        event["data"]["object"]["payment_status"] = "unpaid"
        with patch.dict(os.environ, BASE_ENV):
            result = handle_webhook_event(conn, event)
        self.assertEqual(result["outcome"], "not_paid_or_unknown_tier")
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) c FROM membership_licenses").fetchone()["c"], 0)

    def test_refund_and_cancel_revoke(self):
        for event_type, obj in (
            ("charge.refunded", {"customer": "cus_test_1"}),
            ("customer.subscription.deleted", {"id": "sub_test_1"}),
            ("charge.dispute.created", {"customer": "cus_test_1"}),
        ):
            conn = db()
            with patch.dict(os.environ, BASE_ENV):
                handle_webhook_event(conn, paid_event())
                result = handle_webhook_event(conn, {
                    "id": f"evt_{event_type}", "type": event_type,
                    "livemode": False, "data": {"object": obj}})
            self.assertEqual(result["outcome"], "license_revoked", event_type)
            status = conn.execute(
                "SELECT status FROM membership_licenses").fetchone()["status"]
            self.assertEqual(status, "revoked", event_type)

    def test_invoice_paid_extends(self):
        conn = db()
        with patch.dict(os.environ, BASE_ENV):
            handle_webhook_event(conn, paid_event())
            result = handle_webhook_event(conn, {
                "id": "evt_invoice", "type": "invoice.paid", "livemode": False,
                "data": {"object": {"subscription": "sub_test_1",
                                    "customer": "cus_test_1"}}})
        self.assertEqual(result["outcome"], "license_extended")


if __name__ == "__main__":
    unittest.main()
