# MonkeyBot terms — DRAFT for Antonio's review (2026-12-24)

> **Draft, not legal advice.** Antonio approved drafting fair
> refund/support terms. Nothing here is published or in force while
> checkout is test-mode only and `CHARGING_ENABLED=False`. Have a
> lawyer review before live charging, especially the GPL/source-offer
> section and the game-account ban-risk disclosure.

## 1. What MonkeyBot is (and is not)

MonkeyBot automates routine in-game actions in Ant Legion Swarm on
accounts you control. It is **not affiliated with, endorsed by, or
connected to** the game's developer/publisher. Membership buys the
software features and support described for your tier (Basic $10/mo,
Elite $25/mo, Legendary VIP $34.99/mo); it does not buy in-game items,
currency, rank, or any guarantee of in-game outcomes.

## 2. Ban risk — read before paying

Automating a game account may violate the game's terms of service and
**can get your game account suspended or banned**, including accounts
you have spent money on. You use MonkeyBot at your own risk. We design
for safety (human-like pacing, spend guards, shield never paywalled),
but no automation can promise zero detection risk. If that risk is not
acceptable, do not subscribe. A ban does not by itself create a refund
right beyond §4, because the risk is disclosed here before payment —
but see the fair-use promise in §4 for mass-ban events.

## 3. Billing, founding offer, cancellation

- Subscriptions renew monthly via Stripe until cancelled. Prices are
  USD; taxes, if any, are calculated by Stripe at checkout.
- **Founding offer:** $5 off the first month, once per subscription,
  applied automatically at checkout for founding members. It does not
  repeat and cannot be combined with other discounts.
- **Cancel anytime** from the Stripe customer portal / billing email
  link; cancellation stops the next renewal and access continues to
  the end of the paid period, plus the 7-day grace period in the app.
  No cancellation fee, no retention dark patterns.
- Failed renewal payment: access continues through the grace period
  while Stripe retries; after that the license expires (shield
  routines keep running regardless — safety is never paywalled).

## 4. Refunds (fair terms)

- **14-day no-questions refund** on the first payment of a new
  subscription. Email/Discord support with the checkout email; refund
  goes to the original payment method via Stripe.
- **Renewals:** refundable within 7 days of the renewal charge if the
  license was not used to run routines in that period; otherwise the
  renewal stands and cancellation prevents the next one.
- **Broken by a game update:** if a game update breaks the routines
  your tier advertises for more than 7 consecutive days, you may
  choose a pro-rated refund for the broken period or a free extension
  of equal length.
- **Mass-ban event:** if a ban wave is credibly tied to MonkeyBot use
  in the same period you paid for, affected subscribers may claim a
  refund of that period. (Goodwill term — final wording needs legal
  review so it is generous without being an open-ended guarantee.)
- **Chargebacks:** please contact support first — refunds above are
  faster than a bank dispute. A chargeback revokes the license while
  it is investigated; if it is resolved in your favor we restore or
  refund. Repeated/fraudulent chargebacks may end the account.
- Founding discount is not refundable as cash; a refund returns what
  you actually paid.

## 5. License, transfer, revocation

- One subscription = one license key for your own installs. Keys are
  shown once at claim; support can re-issue after verifying the
  checkout email (re-issue revokes the old key).
- **Transfer:** you may transfer your subscription/license to another
  person once per 90 days by contacting support (both parties
  confirm); the old key is revoked and a new one issued. Reselling
  keys publicly or sharing one key across unrelated users is not
  allowed and may revoke the license.
- **Revocation:** we may revoke for payment fraud/chargeback, key
  sharing/resale, or abuse of support/staff. Except for fraud, we
  give notice and a chance to cure first. Revocation never disables
  shield routines.
- Beta/grandfathered access terms will be announced with a notice
  period before any enforcement change; founding members keep their
  founding price while continuously subscribed.

## 6. Support — honest SLA by tier

Support is a small team (initially Antonio + community). Targets are
**first-response goals, not guarantees**, and are stated honestly
rather than oversold:

| Tier | Channel | First-response target |
|---|---|---|
| Basic | Discord support channel | 2 business days |
| Elite | Discord, priority queue | 1 business day |
| Legendary VIP | Discord, front of queue + setup help | Same business day |

Support covers MonkeyBot install, routines, billing, and license
issues. It cannot recover banned game accounts, restore in-game
items, or act on the game publisher's behalf. "Priority" means queue
order, not 24/7 staffing — nobody is promised a 3 AM answer.

## 7. Privacy

- **Payments:** card data is handled only by Stripe; MonkeyBot never
  sees or stores card numbers. Stripe shares with us the checkout
  email, tier, subscription status, and payment success/failure.
- **Local-first:** routine telemetry, nest data, screenshots, and
  diagnostics stay on your PC unless you explicitly send a diagnostic
  bundle or enable a relay/Discord feature. Diagnostic bundles redact
  tokens/keys (see `app/diagnostics.py`).
- **What the server stores (when checkout launches):** checkout email,
  tier, subscription/license status, license key **hash** (never the
  key), webhook event ids, and support correspondence.
- **No sale of data.** No advertising trackers in the app.
- **Data deletion:** email support from your checkout email to delete
  your account data; we delete server-side records within 30 days,
  except records we must keep for tax/fraud prevention (Stripe retains
  payment records under its own policy). Local data is yours: delete
  the app folder/database to remove it. Cancelling a subscription
  does not auto-delete support history unless you ask.
- **Children:** membership is for adults (18+), matching payment and
  game-account rules.

## 8. Source offer / GPL-AGPL compliance plan

MonkeyBot's repo is **GPL-3.0** and includes forked upstream code;
Ultralytics/YOLO components are **AGPL-3.0** (training/shadow only; no
model is shipped in the installer). Charging money is allowed under
the GPL — withholding corresponding source from recipients is not.
Plan before any live charge, pick one and document it in the release:

1. **Open-core done honestly (recommended):** the distributed software
   remains GPL-3.0 with complete corresponding source available to
   every recipient (public repo + written offer in the installer/
   About screen, valid 3 years per GPL-3.0 §6). Membership sells
   support, hosted convenience, updates, and community — not secrecy.
   AGPL parts stay out of the shipped binary or are offered under
   AGPL with source, including network-use obligations if a hosted
   service ever runs them.
2. **Relicense:** only with written permission from every copyright
   holder of GPL/AGPL code included (upstream fork authors included)
   or by removing/replacing that code. Antonio alone cannot relicense
   other people's GPL code.
3. Until one path is executed and reviewed: **test-mode checkout
   only, `CHARGING_ENABLED=False`, no live keys anywhere.**

Every release must ship: LICENSE, copyright notices, source link/offer,
and a third-party notices file. Removing license notices is prohibited.

## 9. Changes, liability, contact

- Terms changes apply from the next renewal after 14 days' notice
  (email/Discord + in-app What's New); cancelling before then avoids
  the new terms. Price changes never apply mid-period and founding
  members keep their founding price while continuously subscribed.
- MonkeyBot is provided "as is"; to the extent the law allows,
  liability is capped at the amount you paid in the last 3 months.
  Nothing here limits liability that cannot legally be limited, or
  your statutory consumer rights.
- Contact: support Discord + billing email shown at checkout
  (to be filled in at launch — do not publish placeholders).
