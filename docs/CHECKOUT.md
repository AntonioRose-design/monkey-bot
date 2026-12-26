# MonkeyBot checkout — Stripe TEST MODE only (built 2026-12-24)

Antonio asked: "can you build checkout safely?" Yes — with the guardrails
below, which are enforced in code (`app/checkout.py`,
`tests/test_checkout_test_mode.py`), not just promised here.

## What exists now

- **Hosted checkout, no card data in MonkeyBot.** `POST
  /api/membership/checkout` (loopback only) creates a Stripe Checkout
  Session (subscription) and returns the Stripe-hosted URL. Card entry
  happens on Stripe's page only.
- **Tiers:** Basic $10/mo (`STANDARD`, 27 routines) · Elite $25/mo
  (`ELITE`, 44) · Legendary VIP $34.99/mo (`LEGENDARY_VIP`, 50). Shield
  is never gated at any tier, including expired/revoked.
- **Founding offer:** $5 off the first month via a Stripe coupon with
  `duration=once`, applied server-side by Stripe (not a display price).
- **Webhook:** `POST /api/membership/stripe/webhook` verifies the
  Stripe-Signature HMAC (constant-time, 5-minute replay window).
  `checkout.session.completed` (paid) and `invoice.paid` issue/extend
  the license; `charge.refunded`, `charge.dispute.created`, and
  `customer.subscription.deleted` revoke it. Event ids are recorded
  once — Stripe retries never double-issue.
- **License claim:** the webhook stores only a placeholder hash. The
  buyer claims the signed key once via `POST
  /api/membership/checkout/claim` (loopback only, session id from the
  success URL); the key is shown once and only its hash is stored.
- **Config view:** `GET /api/membership/checkout/config` (loopback)
  reports readiness without exposing any secret.

## Why a live charge is impossible in this build

1. `CHARGING_ENABLED = False` in `app/licensing.py` — unchanged.
2. Checkout refuses to run unless `MONKEYBOT_CHECKOUT_TEST_MODE=1`.
3. Only `sk_test_`/`rk_test_` keys are accepted; `sk_live_`/`rk_live_`
   are rejected outright.
4. A livemode Checkout Session or livemode webhook event is rejected.
5. No Stripe SDK dependency was added (stdlib urllib + hmac), so the
   installer/lockfiles are untouched.

## Launch gates — do NOT enable live charging until ALL pass

1. **Licensing (GPL/AGPL).** This repo is GPL-3.0 (`LICENSE`) and is a
   fork; Ultralytics/YOLO is AGPL-3.0 (training/shadow only, no model
   shipped). Charging for a closed binary that withholds corresponding
   source would breach GPL-3.0. Before any live charge, pick and
   document one path (see `docs/TERMS-DRAFT.md` § Source offer):
   (a) sell support/hosting/convenience while the software stays
   GPL with a written source offer, or (b) obtain rights/relicense
   every copyleft component (including upstream fork code and any
   AGPL model path) — that needs the copyright holders, not just
   Antonio. Until then: **test mode only.**
2. **Live proof:** at least 5 routines live-proven on Antonio's PC and
   a rolling week at ≥98% telemetry. Today: Scan Characters proven,
   Daily Quest partial. Selling unproven routines = refunds/chargebacks.
3. **Stripe account review:** game-automation tools can trip Stripe's
   restricted-business rules. Confirm the business description is
   accepted before relying on Stripe; keep a fallback processor in mind.
4. **Terms published:** `docs/TERMS-DRAFT.md` reviewed (ideally by a
   lawyer), support channel staffed, refund/cancel paths tested in
   test mode end-to-end (pay → claim → cancel → refund → revoke).

## Antonio's exact steps (later, test mode) — keys never go in chat

1. Create a free Stripe account at stripe.com; stay in **Test mode**
   (toggle top-right of the Dashboard). Do not activate live payments.
2. Dashboard → Product catalog → create 3 recurring monthly Prices:
   Basic $10.00, Elite $25.00, Legendary VIP $34.99. Copy each
   `price_...` id.
3. Dashboard → Product catalog → Coupons → create coupon: $5.00 off,
   duration **once**. Copy its id.
4. Dashboard → Developers → API keys → copy the **test** secret key
   (`sk_test_...`). Never paste it in chat, Discord, or the repo.
5. Dashboard → Developers → Webhooks → add endpoint
   `https://<your-host>/api/membership/stripe/webhook`, events:
   `checkout.session.completed`, `invoice.paid`, `charge.refunded`,
   `charge.dispute.created`, `customer.subscription.deleted`.
   Copy the signing secret (`whsec_...`). For local testing use the
   Stripe CLI: `stripe listen --forward-to localhost:8000/api/membership/stripe/webhook`.
6. Set these in the **server environment** (the machine running
   MonkeyBot's API), e.g. PowerShell `$env:NAME = "value"` for a test
   run, or the host's secret store — never a committed file:

   ```
   MONKEYBOT_CHECKOUT_TEST_MODE=1
   STRIPE_SECRET_KEY_TEST=sk_test_...
   STRIPE_PRICE_BASIC_TEST=price_...
   STRIPE_PRICE_ELITE_TEST=price_...
   STRIPE_PRICE_LEGENDARY_VIP_TEST=price_...
   STRIPE_FOUNDING_COUPON_ID_TEST=<coupon id>
   STRIPE_WEBHOOK_SECRET_TEST=whsec_...
   MONKEYBOT_LICENSE_SECRET=<long random secret, server only>
   ```

7. Test with Stripe test card `4242 4242 4242 4242`, any future expiry,
   any CVC. Verify: checkout page shows the founding $5 off first
   month (Basic $5.00, Elite $20.00, VIP $29.99), webhook issues,
   claim returns the key once, cancel/refund in the Dashboard revokes.
8. Report the result (screenshot of the test payment + claim) before
   anyone discusses live mode. Live mode is a separate, reviewed
   launch after the gates above — it is not a flag flip in this code.
