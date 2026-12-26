# MonkeyBot membership — prices set 2026-12-24, honest readiness, launch gates

> **Prices set by Antonio 2026-12-24: Basic $10/mo · Elite $25/mo ·
> Legendary VIP $34.99/mo.** Basic is fair on purpose: auto farming,
> core dailies, train/heal and shield are in the $10 tier. Shield is
> NEVER gated at any tier, including free/expired/revoked. Still
> **coming soon / reserve only — no charging** until live routine
> proof (5+ routines, week >=98% telemetry) and GPL/commercial
> licensing are resolved. Historical flyer analysis below retained
> where it still applies; old $50/$100/$150 prices are superseded.


Status: **coming soon. Nobody is charged, checkout does not exist, and beta
access is grandfathered with every routine unlocked.** This document records
what the public flyer promises, what the code actually does today, the gaps
between them, and the gates that must pass before charging anyone.

Flyer (published by Antonio, 2026-12-20):

| Tier | Price | Flyer promises |
|---|---|---|
| Basic | $10/mo | 28 core routines: auto farming, core dailies, auto train/heal, shield (never gated), character scan/switch |
| Elite | $25/mo | Everything in Basic + 17 growth/event/alliance routines (45 total) |
| Legendary VIP | $34.99/mo | Everything in Elite + deep scanning, rally battle support (all 51 routines) + priority support/early access |

Founding offer: reserve a founding tier for $5 off the first month.
The old first-time $15 / $25 off offers were dropped 2026-12-24 (they
exceed the $10 Basic price; see #187). Benchmark: BoostBot.org premium
is about $25/mo.

## Reality check (2026-12-20)

- **Routines:** 49 in the catalog (`app/automation.py` `CATALOG`, incl.
  Switch Characters; the duplicate Daily Quest card was consolidated
  into one Daily Quest routine 2026-12-25) plus the on-demand Deep
  Tally Scan = **50 runnable routines**. A count, not a
  proven-routines claim.
- **Reliability:** only Scan Characters and Daily Login carry a Dev
  Verified badge, both **provisional** (declared, not measured). Measured
  verification requires ≥98% success over ≥50 completed runs in a rolling
  7-day window (`docs/DEV_VERIFIED.md`); structured telemetry only just
  landed, so **no routine is measured-verified yet**. Calling 45 routines
  "premium" today is an aspiration, not evidence.
- **Installer:** no signed, one-click installer for paying customers
  (developer install scripts exist). **Support:** no support channel, SLA,
  or staffing behind "priority" / "VIP priority" support.
  **Payments/license server:** none. License keys are offline HMAC tokens
  verified with a secret that must live on the client, so anyone who
  extracts it can mint Legendary VIP keys; there is no device binding and
  no revocation distribution. Fine for beta, not for charging.
- **Terms:** no ToS, refund policy, or game-ToS risk disclosure. Automating
  a game account can get that account banned; paying customers must be told
  that plainly before paying, with a refund policy that survives a ban wave.

## Audit gaps found (and what this change does about each)

1. **Unlicensed = free Standard.** `effective_membership` defaulted a
   missing license to tier `STANDARD` with full Standard entitlements, and
   the badge displayed "STANDARD" as if paid. Fixed: unlicensed is its own
   state; during the coming-soon beta it is honestly labelled
   `beta_grandfathered` ("BETA · ALL ACCESS"), never a paid tier.
2. **39 of 49 routines were unmapped** in `ROUTINE_ENTITLEMENTS`, so the
   entitlement check silently allowed them for everyone. Fixed: every
   catalog routine plus Deep Tally is mapped in `ROUTINE_TIERS`
   (Basic 27 / Elite 44 cumulative / VIP 50 after the Daily Quest
   consolidation), pinned by a test against
   the catalog source. In enforced mode an unmapped routine fails closed.
3. **Shield was paywalled to Elite.** An expired or missing license could
   block `shield` / `auto_shield_defense` — a nest under attack with a
   lapsed card is a safety failure. Fixed: shield routines are a safety
   floor that runs at every tier and in every license state. Consequence:
   Elite's flyer line "auto shield & defense" currently has no honest
   differentiator; Elite needs *advanced* defense automation (threat-aware
   shield timing, march recall, alliance alerting) before that line is
   claimed as an Elite exclusive.
4. **Beta contradiction.** Login says "all beta features are unlocked", but
   the runtime entitlement check blocked Deep Tally / alliance / shield for
   beta users without a license or owner mode. Fixed by grandfathering:
   until enforcement is deliberately switched on, nothing is blocked.
5. **One blended license error.** Invalid, expired, and unverifiable keys
   all returned "invalid, expired, or cannot be verified". Fixed: distinct
   states — `active`, `grace` (7 days past expiry, access kept), `expired`,
   `invalid`, `offline` (verification not configured on this host, or the
   local engine unreachable in the UI), `revoked`, `unlicensed`,
   `beta_grandfathered`, `owner` — each with its own API status and UI copy.
   An expired stored license also used to report `status: active` while
   silently dropping the tier; that is fixed.
6. **Revoked keys could be reactivated.** Activation upserted
   `status='active'` unconditionally. Fixed: reactivation of a revoked key
   is refused.
7. **Invented entitlements.** VIP included `multi_instance_fleet`,
   `discord_mobile_bridge`, and `custom_yolo11n` — none on the flyer, none
   implemented as tier features. Removed; entitlements now mirror flyer
   language. Missing flyer features were added as entitlements
   (`smart_resource_management`, `priority_updates`, `advanced_routines`,
   `exclusive_features`, `ultimate_auto_farming`,
   `advanced_battle_support`, `vip_priority_support`,
   `exclusive_vip_rewards`) — as *declared* entitlements, with readiness
   notes, not as claims they are built.
8. **"Faster execution" does not exist** as a tier behavior (no code reads
   it). It is declared for Elite with a readiness note; do not advertise it
   as live until pacing/queue priority actually differs by tier — and think
   hard before making lower tiers artificially slower, which users read as
   hostage-taking.
9. **Promo codes were theatre.** `FIRST5/15/25` were printed in the UI,
   applied only to a display price (no charge exists), and "first-time"
   was enforced only against the local database, which any reinstall
   resets. They are now presented as founding offers attached to reserve
   interest; real first-time enforcement needs the payment provider /
   license server.
10. **No tiers UI at all.** Only an Activate License modal and a badge.
    Fixed: the modal is now a gold/obsidian tiers panel with flyer
    features, prices, coming-soon/reserve, founding offers, honest
    readiness copy, license-state banner, and activation. No payment
    fields, no fake checkout. Reserve records interest **locally only**
    (`membership_interest` table) and the UI says so — there is no server
    to send it to, so it cannot guarantee a founding slot until Antonio
    collects interest through a real channel (e.g. Discord) as well.
11. **Routine-count discrepancy (flagged, not hidden).** The catalog
    is 49 + Deep Tally = 50 runnable after consolidating the duplicate
    Daily Quest card into one routine (2026-12-25). It is not
    a proven-routines claim: only 2 routines carry a provisional Dev
    Verified badge and none is measured-verified yet, so "premium"
    still has to be earned before checkout opens.
12. **Beta auth has no tier concept** (`app/beta_auth.py`: full access for
    admitted accounts). Discord sign-in no longer fails open: with no
    `DISCORD_ALLOWED_USER_IDS`/`DISCORD_OWNER_USER_ID` configured, the first
    Discord account to sign in claims the install as owner and other
    accounts are denied (`DISCORD_OPEN_BETA=1` is the explicit public-beta
    opt-in). Grandfathering still means admitted beta accounts get full
    access. Before charging, beta must close or convert:
    founding members keep their discount, beta access ends or becomes the
    paid tier, with notice.

## Entitlement mapping (launch intent, not enforced yet)

- **Basic (27):** everything except the five below — mail, daily login,
  scan characters, daily quests, farming/gathering, train ants, building,
  research, event center sweep, shield (safety floor), heal, and the rest
  of the daily/base, ants/troops, and world-map catalog.
- **Elite (+3 = 48):** `deep_tally_scan` (deep resource scanning),
  `alliance_support`, `alliance_tasks` (smart alliance support).
- **Legendary VIP (+6 = 50):** `host_rally`, `join_rally` (advanced battle
  support).
- **Safety floor (never gated):** `shield`, `auto_shield_defense`, plus
  the non-routine guards (diamond-spend blocks, resource guardian, popup
  interrupter) which are never tier features.
- **Beta grandfathering:** `MONKEYBOT_MEMBERSHIP_ENFORCEMENT` defaults to
  `grandfathered` (full access). Setting it to `enforced` is the launch
  switch and must only happen after the gates below pass. Owner/dev mode
  (`MONKEYBOT_OWNER_MODE`) remains full access.

Note the tension: gating only 5 routines above Standard means Elite/VIP
value must come from service and advanced automation (deep scanning,
alliance intelligence, battle support, support, early access), not from
withholding the daily-driver routines. That is the honest shape of this
catalog; inventing more gates would break the flyer's own "45+" Standard
promise.

## Pricing assessment vs BoostBot ($25/mo)

Honest version: **at $50/$100/$150, MonkeyBot is priced at 2×/4×/6× the
benchmark before proving the one thing the benchmark sells — routines that
finish unattended.** A customer comparing today sees BoostBot premium at
~$25 with an established routine set, versus MonkeyBot at $50 with 2
provisional badges, no installer, and no support. The flyer prices are
defensible only as *founding/aspirational* prices for a deeper, one-game
product (Ant Legion-specific intelligence: deep tally, alliance support,
battle support, fleet operation) **after** reliability is measured. Risks
of holding the flyer prices at launch without that proof: near-zero
conversion, refund/chargeback exposure, and reputational damage in a small
community where the flyer is already public.

Options for Antonio (decision required, not made here):

1. **Hold flyer prices, delay charging** until gates pass; founding reserve
   honors $5/$15/$25 off. Flyer stays true as a coming-soon price list.
2. **Founding price lock:** first cohort pays e.g. Standard at the
   benchmark-beating founding rate for life, list price rises as badges are
   earned. Keeps flyer list prices, lowers the proof burden for early cash.
3. **Reprice before checkout** (e.g. $25/$50/$75) and update the flyer
   publicly with a "founding members keep the better price" note. Cheapest
   in trust if reliability slips.

What not to do: open checkout at flyer prices on provisional reliability.
The first ban wave or stuck-menu week becomes a refund and reputation event.

## Readiness gates before charging (all must pass)

1. **Telemetry thresholds:** the routines each tier advertises are measured
   Dev Verified (≥98% / ≥50 runs / 7d) — at minimum the Standard daily
   drivers (daily login, mail, daily quests, gather, train, shield) and
   each tier's headline routine (Deep Tally for Elite, rally for VIP).
   Publish the rates; the badge system already computes them.
2. **Installer:** signed one-click Windows installer (and update path) that
   a non-developer can run; clean-machine test; uninstall that removes
   credentials.
3. **License server:** server-issued, device-bound licenses with revocation
   and renewal; client secret extraction must not mint keys. Offline grace
   behavior defined (this change's 7-day grace is the local stub contract).
4. **Payment provider:** real checkout (e.g. Stripe/Paddle/Lemon Squeezy —
   check game-automation ToS acceptance), taxes, refunds, chargebacks,
   founding-offer enforcement server-side. No card fields in the app.
5. **Support:** a staffed channel with stated response times before
   selling "priority" or "VIP priority" support; status/incident process.
6. **ToS / refund / risk disclosure:** account-ban risk, no-affiliation
   disclaimer, refund window, what happens when the game updates and
   routines break (pause billing? credit?).
7. **Beta conversion plan:** notice period, founding discount honoring,
   closing open Discord beta access, data/credential handling.
8. **Flyer truth pass:** routine counts (50 vs 50+), "premium", "24/7"
   (sleep windows/fatigue breaks exist by design — say "background
   operation with safety breaks"), "faster execution", VIP rewards —
   each line either true, dated, or removed.

## Launch sequence

1. Now: coming-soon panel + local reserve interest; collect founding
   interest in Discord too (local reserve never reaches Antonio).
2. Reliability tranche: live telemetry baselines → measured badges for
   Standard drivers; fix stuck-menu/popup failure modes the telemetry
   names.
3. Installer + license server + payment provider in test mode; founding
   cohort (small, invited) at founding offers; support channel live.
4. Flyer truth pass + ToS/refund published; beta conversion notice.
5. Flip `MONKEYBOT_MEMBERSHIP_ENFORCEMENT=enforced` for new installs,
   grandfather existing beta through the notice period, open checkout.
6. Elite/VIP headline features (advanced defense, battle support depth,
   VIP rewards) ship or those lines come off the flyer before their tiers
   are sold.

## Decisions for Antonio

- Pricing option 1, 2, or 3 above — and whether Elite/VIP open at the same
  time as Standard or staggered behind their headline features.
- Flyer correction: "50 routines" now, or ship routine #51 first?
- Which founding offer maps to which tier ($5 reserve is clear; $15/$25
  first-time mapping is unspecified).
- Is rally host/join really VIP-only, or should battle support be Elite
  and VIP value be purely service/early-access/rewards?
- Reserve channel of record (Discord form/role?) since in-app reserve is
  local-only.
- Beta end/conversion date and founding-member grandfather terms.
