"""Stripe hosted checkout — TEST MODE ONLY, charging stays off.

Safety contract (Antonio, 2026-12-24: "build checkout safely"):

- ``CHARGING_ENABLED`` in :mod:`app.licensing` stays ``False``. Nothing in
  this module flips it, and checkout creation refuses to run unless an
  operator deliberately sets ``MONKEYBOT_CHECKOUT_TEST_MODE=1`` *and*
  supplies a Stripe **test** secret key (``sk_test_``/``rk_test_``).
  Live keys (``sk_live_``/``rk_live_``) are rejected outright, and webhook
  events with ``livemode: true`` are rejected, so this build cannot take
  a real charge even if misconfigured with live credentials.
- No card data ever touches MonkeyBot: buyers pay on Stripe-hosted
  Checkout. This module only creates a Checkout Session (form-encoded
  POST to api.stripe.com, stdlib urllib — no new dependency) and verifies
  webhook signatures (HMAC-SHA256, constant-time, replay window).
- A license is issued only from a signature-verified
  ``checkout.session.completed`` (paid) / ``invoice.paid`` event.
  Refunds, disputes, and subscription deletion revoke it. Every event id
  is recorded once (idempotency): Stripe retries never double-issue.
- License keys are stored only as hashes (existing
  ``membership_licenses`` table). The buyer claims the key once via the
  local claim endpoint, which rotates the stored hash so the key exists
  in plaintext only in that one response.

Launch gates that still block real charging (docs/CHECKOUT.md): GPL-3.0
(repo LICENSE) + AGPL Ultralytics/YOLO licensing unresolved, and fewer
than 5 routines live-proven. Test mode exists so the plumbing can be
proven with Stripe test cards before those gates pass.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .licensing import CHARGING_ENABLED, TIERS, issue_license_key, key_hash

STRIPE_API_BASE = "https://api.stripe.com/v1"
WEBHOOK_TOLERANCE_SECONDS = 300
# A paid month plus slack; invoice.paid renewals push this forward, and
# licensing.py adds its own 7-day grace after expiry.
LICENSE_PERIOD_DAYS = 35

TIER_PRICE_ENV = {
    "STANDARD": "STRIPE_PRICE_BASIC_TEST",
    "ELITE": "STRIPE_PRICE_ELITE_TEST",
    "LEGENDARY_VIP": "STRIPE_PRICE_LEGENDARY_VIP_TEST",
}
FOUNDING_COUPON_ENV = "STRIPE_FOUNDING_COUPON_ID_TEST"  # $5 off, duration=once

CHECKOUT_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS checkout_events (
 event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
 processed_at TEXT NOT NULL, outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkout_subscriptions (
 subscription_id TEXT PRIMARY KEY, tier TEXT NOT NULL,
 license_id TEXT, customer_id TEXT, checkout_session_id TEXT,
 claimed_at TEXT, updated_at TEXT NOT NULL
);
"""


class CheckoutNotConfigured(RuntimeError):
    """Checkout cannot run: disabled, unconfigured, or live-key guard."""


class WebhookRejected(ValueError):
    """Webhook signature/livemode/payload failed verification."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def test_mode_enabled() -> bool:
    return _env("MONKEYBOT_CHECKOUT_TEST_MODE").casefold() in {
        "1", "true", "yes", "on"}


def _test_secret_key() -> str:
    key = _env("STRIPE_SECRET_KEY_TEST")
    if key.startswith(("sk_live_", "rk_live_")):
        raise CheckoutNotConfigured(
            "Live Stripe keys are refused by this build. Checkout is "
            "test-mode only until the licensing and live-proof gates in "
            "docs/CHECKOUT.md pass.")
    if not key.startswith(("sk_test_", "rk_test_")):
        raise CheckoutNotConfigured(
            "STRIPE_SECRET_KEY_TEST must be a Stripe test secret key "
            "(sk_test_...), set in the server environment — never in chat "
            "or in the repo.")
    return key


def checkout_config() -> dict[str, Any]:
    """Public, secret-free view of checkout readiness for the UI/API."""
    prices = {tier: bool(_env(env)) for tier, env in TIER_PRICE_ENV.items()}
    return {
        "charging_enabled": CHARGING_ENABLED,
        "test_mode": test_mode_enabled(),
        "mode": "test" if test_mode_enabled() else "disabled",
        "prices_configured": prices,
        "founding_coupon_configured": bool(_env(FOUNDING_COUPON_ENV)),
        "webhook_configured": bool(_env("STRIPE_WEBHOOK_SECRET_TEST")),
        "live_charges_possible": False,
        "note": ("Stripe test mode only. No real charge can occur: live "
                 "keys and livemode webhooks are rejected, and "
                 "CHARGING_ENABLED stays False until GPL/AGPL licensing "
                 "and 5+ live-proven routines clear the launch gates."),
    }


def _require_test_checkout(tier: str) -> tuple[str, str]:
    tier = str(tier or "").strip().upper()
    if tier not in TIERS:
        raise ValueError("Unknown membership tier.")
    if CHARGING_ENABLED:
        # Defensive: if someone flips the global switch, this test-mode
        # module still must not become the live charging path silently.
        raise CheckoutNotConfigured(
            "CHARGING_ENABLED is on, but this checkout module is "
            "test-mode only. Live charging needs its own reviewed launch.")
    if not test_mode_enabled():
        raise CheckoutNotConfigured(
            "Checkout is disabled. Set MONKEYBOT_CHECKOUT_TEST_MODE=1 in "
            "the server environment to enable Stripe test mode.")
    price_id = _env(TIER_PRICE_ENV[tier])
    if not price_id.startswith("price_"):
        raise CheckoutNotConfigured(
            f"{TIER_PRICE_ENV[tier]} must be a Stripe test-mode Price id "
            f"(price_...) for the {tier} tier.")
    return tier, price_id


def _default_transport(url: str, body: bytes, headers: dict[str, str]) -> dict:
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


def create_checkout_session(
    tier: str, *, founding: bool = False,
    transport: Callable[[str, bytes, dict[str, str]], dict] | None = None,
) -> dict[str, Any]:
    """Create a Stripe-hosted Checkout Session (subscription, test mode).

    Founding offer: $5 off the first month via a Stripe coupon with
    ``duration=once`` (env ``STRIPE_FOUNDING_COUPON_ID_TEST``); Stripe
    enforces once-per-subscription server-side, unlike the old local
    promo display. Returns only the hosted URL + session id.
    """
    tier, price_id = _require_test_checkout(tier)
    secret = _test_secret_key()
    success_url = _env("STRIPE_CHECKOUT_SUCCESS_URL") or (
        "http://127.0.0.1:8000/?checkout=success&session_id={CHECKOUT_SESSION_ID}")
    cancel_url = _env("STRIPE_CHECKOUT_CANCEL_URL") or (
        "http://127.0.0.1:8000/?checkout=cancelled")
    form: dict[str, str] = {
        "mode": "subscription",
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata[tier]": tier,
        "metadata[founding_offer]": "FIRST5" if founding else "",
        "subscription_data[metadata][tier]": tier,
        "allow_promotion_codes": "false" if founding else "true",
    }
    if founding:
        coupon = _env(FOUNDING_COUPON_ENV)
        if not coupon:
            raise CheckoutNotConfigured(
                f"{FOUNDING_COUPON_ENV} is not set: create a test-mode "
                "coupon ($5.00 off, duration once) in Stripe and put its "
                "id in the server environment.")
        form["discounts[0][coupon]"] = coupon
    body = urllib.parse.urlencode(form).encode()
    headers = {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Idempotency-Key": str(uuid.uuid4()),
    }
    session = (transport or _default_transport)(
        f"{STRIPE_API_BASE}/checkout/sessions", body, headers)
    if session.get("livemode"):
        raise CheckoutNotConfigured(
            "Stripe returned a livemode session; refusing it in test mode.")
    return {
        "checkout_url": session.get("url"),
        "session_id": session.get("id"),
        "tier": tier,
        "founding_offer_applied": bool(founding),
        "mode": "test",
        "charging_enabled": CHARGING_ENABLED,
    }


def verify_webhook_signature(payload: bytes, signature_header: str,
                             *, now: int | None = None) -> dict[str, Any]:
    """Verify Stripe-Signature and return the parsed event.

    Rejects: missing/malformed header, stale timestamp (replay), bad
    HMAC, non-JSON payload, and any ``livemode: true`` event.
    """
    secret = _env("STRIPE_WEBHOOK_SECRET_TEST")
    if not secret.startswith("whsec_"):
        raise WebhookRejected(
            "STRIPE_WEBHOOK_SECRET_TEST (whsec_...) is not configured.")
    parts = dict(
        piece.split("=", 1) for piece in str(signature_header or "").split(",")
        if "=" in piece)
    timestamp_raw, signatures = parts.get("t", ""), [
        piece[3:] for piece in str(signature_header or "").split(",")
        if piece.startswith("v1=")]
    if not timestamp_raw.isdigit() or not signatures:
        raise WebhookRejected("Malformed Stripe-Signature header.")
    current = int(time.time()) if now is None else int(now)
    if abs(current - int(timestamp_raw)) > WEBHOOK_TOLERANCE_SECONDS:
        raise WebhookRejected("Webhook timestamp outside tolerance (replay?).")
    signed = f"{timestamp_raw}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in signatures):
        raise WebhookRejected("Webhook signature verification failed.")
    try:
        event = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise WebhookRejected("Webhook payload is not valid JSON.") from error
    if event.get("livemode"):
        raise WebhookRejected(
            "Livemode webhook rejected: this build is test-mode only.")
    return event


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _issue_or_extend_license(db, *, tier: str, subscription_id: str,
                             customer_id: str | None,
                             session_id: str | None,
                             now: datetime) -> str:
    """Issue a fresh license for a subscription, or extend the existing."""
    expires = _iso(now + timedelta(days=LICENSE_PERIOD_DAYS))
    row = db.execute(
        "SELECT license_id FROM checkout_subscriptions WHERE subscription_id=?",
        (subscription_id,)).fetchone()
    if row and row["license_id"]:
        db.execute(
            "UPDATE membership_licenses SET status='active', tier=?, "
            "expires_at=? WHERE license_id=?",
            (tier, expires, row["license_id"]))
        license_id = row["license_id"]
    else:
        # Placeholder hash until claim rotates in the real key; the buyer
        # never sees this value and it cannot be activated.
        license_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO membership_licenses (license_id,license_key_hash,"
            "tier,status,activated_at,expires_at,promo_code,metadata_json) "
            "VALUES(?,?,?,'active',?,?,NULL,?)",
            (license_id, key_hash(f"unclaimed:{license_id}"), tier,
             _iso(now), expires,
             json.dumps({"source": "stripe_test_checkout",
                         "subscription_id": subscription_id})))
    db.execute(
        "INSERT INTO checkout_subscriptions (subscription_id,tier,license_id,"
        "customer_id,checkout_session_id,claimed_at,updated_at) "
        "VALUES(?,?,?,?,?,NULL,?) ON CONFLICT(subscription_id) DO UPDATE SET "
        "tier=excluded.tier, license_id=excluded.license_id, "
        "customer_id=COALESCE(excluded.customer_id, customer_id), "
        "checkout_session_id=COALESCE(excluded.checkout_session_id, "
        "checkout_session_id), updated_at=excluded.updated_at",
        (subscription_id, tier, license_id, customer_id, session_id, _iso(now)))
    return license_id


def _revoke_subscription(db, subscription_id: str | None, *, now: datetime,
                         reason: str) -> bool:
    if not subscription_id:
        return False
    row = db.execute(
        "SELECT license_id FROM checkout_subscriptions WHERE subscription_id=?",
        (subscription_id,)).fetchone()
    if not row or not row["license_id"]:
        return False
    db.execute(
        "UPDATE membership_licenses SET status='revoked' WHERE license_id=?",
        (row["license_id"],))
    db.execute(
        "UPDATE checkout_subscriptions SET updated_at=? WHERE subscription_id=?",
        (_iso(now), subscription_id))
    return True


def handle_webhook_event(db, event: dict[str, Any],
                         *, now: datetime | None = None) -> dict[str, Any]:
    """Apply one verified test-mode event. Idempotent per event id."""
    moment = now or datetime.now(timezone.utc)
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    if not event_id or not event_type:
        raise WebhookRejected("Event is missing id/type.")
    if event.get("livemode"):
        raise WebhookRejected("Livemode event rejected (test mode only).")
    db.executescript(CHECKOUT_TABLES_SQL)
    seen = db.execute(
        "SELECT outcome FROM checkout_events WHERE event_id=?",
        (event_id,)).fetchone()
    if seen:
        return {"event_id": event_id, "type": event_type,
                "outcome": "duplicate_ignored", "duplicate": True}
    obj = (event.get("data") or {}).get("object") or {}
    outcome = "ignored"
    if event_type == "checkout.session.completed":
        tier = str((obj.get("metadata") or {}).get("tier") or "").upper()
        if obj.get("payment_status") == "paid" and tier in TIERS \
                and obj.get("subscription"):
            _issue_or_extend_license(
                db, tier=tier, subscription_id=str(obj["subscription"]),
                customer_id=obj.get("customer"), session_id=obj.get("id"),
                now=moment)
            outcome = "license_issued"
        else:
            outcome = "not_paid_or_unknown_tier"
    elif event_type == "invoice.paid":
        subscription_id = obj.get("subscription")
        row = db.execute(
            "SELECT tier FROM checkout_subscriptions WHERE subscription_id=?",
            (subscription_id,)).fetchone() if subscription_id else None
        if row:
            _issue_or_extend_license(
                db, tier=row["tier"], subscription_id=str(subscription_id),
                customer_id=obj.get("customer"), session_id=None, now=moment)
            outcome = "license_extended"
    elif event_type in {"customer.subscription.deleted",
                        "charge.refunded", "charge.dispute.created"}:
        subscription_id = obj.get("id") if event_type.startswith("customer.") \
            else (obj.get("metadata") or {}).get("subscription_id")
        # Refund/dispute objects carry no subscription id by default;
        # fall back to the customer mapping recorded at checkout.
        if not subscription_id and obj.get("customer"):
            row = db.execute(
                "SELECT subscription_id FROM checkout_subscriptions "
                "WHERE customer_id=? ORDER BY updated_at DESC LIMIT 1",
                (obj["customer"],)).fetchone()
            subscription_id = row["subscription_id"] if row else None
        outcome = "license_revoked" if _revoke_subscription(
            db, subscription_id, now=moment, reason=event_type) \
            else "revoke_no_match"
    db.execute(
        "INSERT INTO checkout_events (event_id,event_type,processed_at,outcome)"
        " VALUES(?,?,?,?)", (event_id, event_type, _iso(moment), outcome))
    return {"event_id": event_id, "type": event_type, "outcome": outcome,
            "duplicate": False}


def claim_license_key(db, checkout_session_id: str,
                      *, now: datetime | None = None) -> dict[str, Any]:
    """One-time local claim: rotate in a real signed key, return it once.

    The webhook stored only a placeholder hash. Claiming mints the signed
    key, stores its hash, and marks the subscription claimed; a second
    claim is refused (support re-issue is a manual, audited action).
    """
    moment = now or datetime.now(timezone.utc)
    db.executescript(CHECKOUT_TABLES_SQL)
    row = db.execute(
        "SELECT subscription_id,tier,license_id,claimed_at "
        "FROM checkout_subscriptions WHERE checkout_session_id=?",
        (str(checkout_session_id or ""),)).fetchone()
    if not row or not row["license_id"]:
        raise LookupError(
            "No paid test checkout found for that session id yet. If you "
            "just paid with a test card, wait for the webhook, then retry.")
    if row["claimed_at"]:
        raise PermissionError(
            "This checkout's license key was already claimed. Keys are "
            "shown once; contact support for a re-issue.")
    license_row = db.execute(
        "SELECT status,expires_at FROM membership_licenses WHERE license_id=?",
        (row["license_id"],)).fetchone()
    if not license_row or license_row["status"] != "active":
        raise PermissionError("This license is not active (refunded/cancelled?).")
    expires_at = None
    if license_row["expires_at"]:
        expires_at = int(datetime.fromisoformat(
            str(license_row["expires_at"]).replace("Z", "+00:00")).timestamp())
    key = issue_license_key(row["tier"], expires_at=expires_at)
    db.execute(
        "UPDATE membership_licenses SET license_key_hash=? WHERE license_id=?",
        (key_hash(key), row["license_id"]))
    db.execute(
        "UPDATE checkout_subscriptions SET claimed_at=?, updated_at=? "
        "WHERE subscription_id=?",
        (_iso(moment), _iso(moment), row["subscription_id"]))
    return {"license_key": key, "tier": row["tier"],
            "expires_at": license_row["expires_at"], "mode": "test",
            "note": "Test-mode license. Shown once — save it now."}
