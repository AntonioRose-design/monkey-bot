"""Local MonkeyBot membership entitlements and signed offline license keys.

Membership is **coming soon**: the set prices (Basic $10/mo,
Elite $25/mo, Legendary VIP $34.99/mo; Antonio, 2026-12-24) are reflected here and in the UI, but
no payment processing, checkout, or license server exists yet, so nobody is
charged and nobody loses access. Until the readiness gates in
``docs/MEMBERSHIP.md`` pass and ``MONKEYBOT_MEMBERSHIP_ENFORCEMENT=enforced``
is set deliberately, every beta install is grandfathered with full access
(``grandfathered: True`` with underlying state preserved), which matches the login screen's "all beta
features are unlocked" promise.

Honesty constraints baked into this module:

- The routine catalog has 49 routines plus the on-demand ``deep_tally_scan``
  (50 runnable keys) since the duplicate Daily Quest card was consolidated
  into one routine (2026-12-25) -- a count, not a proven-routines claim; see
  ``ROUTINE_COUNT_DISCREPANCY``.
- Only Scan Characters and Daily Login carry a Dev Verified badge, and both
  are *provisional* (declared, not yet measured at >=98% over >=50 runs/7d;
  see ``app/dev_verified.py``). Nothing here calls the rest "premium" or
  "proven".
- Safety is never paywalled: the shield routines run at every tier, in
  every license state (unlicensed, expired, revoked), enforced or not.
- License states are distinct: ``active`` / ``grace`` / ``expired`` /
  ``invalid`` / ``offline`` (cannot verify on this host) / ``revoked`` /
  ``unlicensed`` / ``owner``; ``owner_state`` is not_requested/unverified/verified. They used to collapse
  into one "invalid, expired, or cannot be verified" error.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any

# --- Launch state -----------------------------------------------------------
# Charging stays off until the gates in docs/MEMBERSHIP.md pass. Flipping
# enforcement is a deliberate operator decision, never a side effect.
MEMBERSHIP_COMING_SOON = True
CHARGING_ENABLED = False
GRACE_DAYS = 7
_GRACE_SECONDS = GRACE_DAYS * 24 * 60 * 60

TIER_ORDER = ("STANDARD", "ELITE", "LEGENDARY_VIP")
TIER_RANK = {name: rank for rank, name in enumerate(TIER_ORDER)}

_STANDARD_ENTITLEMENTS = {
    "core_routines", "daily_login_rewards", "scan_characters", "mail",
    "daily_quest", "auto_farming", "auto_train_troop",
    "smart_resource_management", "background_operation",
    "priority_updates",
    # Safety floor: basic shield protection is in every tier, even though
    # the flyer lists "auto shield & defense" under Elite. An expired or
    # missing license must never leave a nest unshielded under attack.
    # Elite's honest differentiator (advanced defense automation) is not
    # built yet; see docs/MEMBERSHIP.md.
    "auto_shield_defense",
}
_ELITE_ENTITLEMENTS = _STANDARD_ENTITLEMENTS | {
    # event_center_sweep + alliance_tasks/hub map to ELITE in ROUTINE_TIERS.
    "advanced_routines", "event_automation", "smart_alliance_support",
    "faster_execution", "exclusive_features",
}
_VIP_ENTITLEMENTS = _ELITE_ENTITLEMENTS | {
    # deep_tally_scan + alliance_support map to LEGENDARY_VIP in ROUTINE_TIERS.
    "all_50_routines", "deep_resource_scanning",
    "ultimate_auto_farming", "advanced_battle_support",
    "vip_priority_support", "early_access", "exclusive_vip_rewards",
}

TIERS = {
    "STANDARD": {"monthly_usd": 10, "entitlements": set(_STANDARD_ENTITLEMENTS)},
    "ELITE": {"monthly_usd": 25, "entitlements": set(_ELITE_ENTITLEMENTS)},
    "LEGENDARY_VIP": {"monthly_usd": 34.99, "entitlements": set(_VIP_ENTITLEMENTS)},
}

# Flyer copy, kept next to the prices so UI/API/docs cannot drift apart.
# ``readiness`` is the honest status of each promise today.
TIER_PROFILES = {
    "STANDARD": {
        "display_name": "Basic",
        "monthly_usd": 10,
        "flyer_features": [
            "27 core routines",
            "Auto farming",
            "Auto train troop",
            "Smart resource management",
            "Shield protection (never paywalled)",
            "24/7 background operation",
            "Priority updates",
        ],
        "readiness": (
            "27 of the 50 runnable routines map to Basic: auto farming, core dailies, train/heal, shield, character scan/switch. Only Scan "
            "Characters and Daily Login are Dev Verified (provisional, "
            "pending measured telemetry); the rest are unverified, so "
            "'premium' is an aspiration, not a measured claim yet."
        ),
    },
    "ELITE": {
        "display_name": "Elite",
        "monthly_usd": 25,
        "flyer_features": [
            "Everything in Basic",
            "Advanced routines",
            "Event automation",
            "Smart alliance support",
            "Faster execution",
            "Exclusive features",
        ],
        "readiness": (
            "Event automation (Event Center sweep, 8 named events "
            "scan-only) and smart alliance support (Alliance Tasks/Hub) "
            "map to Elite. Shield protection is Basic and never "
            "paywalled. Tier-based faster execution is not implemented."
        ),
    },
    "LEGENDARY_VIP": {
        "display_name": "Legendary VIP",
        "monthly_usd": 34.99,
        "flyer_features": [
            "Everything in Elite",
            "All 50 routines",
            "Deep resource scanning (Deep Tally)",
            "Ultimate auto farming",
            "Advanced battle support",
            "VIP priority support",
            "Early access",
            "Exclusive VIP rewards",
        ],
        "readiness": (
            "The full catalog is 50 runnable routines. Rally "
            "host/join map to VIP as advanced battle support. VIP support, "
            "early access, and VIP rewards are service promises with no "
            "infrastructure behind them yet."
        ),
    },
}

# Founding offers from the flyer. These are display/reserve offers only:
# there is no checkout, so no discount is ever applied to a charge today.
PROMO_CODES = {"FIRST5": 5, "FIRST15": 15, "FIRST25": 25}
FOUNDING_OFFERS = [
    {"code": "FIRST5", "discount_usd": 5,
     "label": "Reserve founding offer — $5 off your first month"},
]

# --- Routine -> tier mapping -------------------------------------------------
# Every catalog routine (app/automation.py CATALOG, 49 keys) plus the
# on-demand deep_tally_scan is mapped explicitly. Basic holds 27 core routines (auto farming and dailies are never
# held hostage); Elite adds growth/event/alliance automation (44);
# VIP adds deep scanning + rally battle support (all 50). A test
# pins this map against the catalog source so new routines cannot silently
# ship unmapped (previously 39 of 49 routines were unmapped and therefore
# free for everyone, including unlicensed installs).
ROUTINE_TIERS = {
    # Basic (27 core: auto farming, dailies, train/heal, shield)
    "mail": "STANDARD",
    "auto_shield_defense": "STANDARD",  # safety floor, never paywalled
    "scan_characters": "STANDARD",
    "switch_characters": "STANDARD",
    "daily_login_rewards": "STANDARD",
    "base_rewards": "STANDARD",
    "quest_rewards": "STANDARD",
    "building_upgrading": "ELITE",
    "research": "ELITE",
    "talents": "ELITE",
    "shield": "STANDARD",  # safety floor, never paywalled
    "hatch_special_ants": "ELITE",
    "train_ants": "STANDARD",
    "heal_wounded": "STANDARD",
    "daisy": "STANDARD",
    "snail": "STANDARD",
    "peanut": "STANDARD",
    "pheromone": "STANDARD",
    "gather_resources": "STANDARD",
    "collect_resources": "STANDARD",
    "mantis_gathering": "STANDARD",
    "hunt_predator": "ELITE",
    "adventure": "ELITE",
    "arena": "ELITE",
    "rank_rewards": "ELITE",
    "showdown_sweep": "ELITE",
    "dark_cavern": "ELITE",
    "in_game_quiz": "ELITE",
    "daily_quest": "STANDARD",
    "mechanical_workshop": "ELITE",
    "insect_farm": "STANDARD",
    "evolution_cave_legacy": "ELITE",
    "evolution_cave_odyssey": "LEGENDARY_VIP",
    "honey_jar": "STANDARD",
    "merchant": "STANDARD",
    "resource_output_boost": "STANDARD",
    "commander_info": "STANDARD",
    "specialized_ant": "ELITE",
    "gift_center": "STANDARD",
    "vip_points": "STANDARD",
    "alliance_hub": "ELITE",
    "alliance_shop": "STANDARD",
    "event_center_sweep": "ELITE",
    "supply_caravan": "STANDARD",
    "beast_den": "LEGENDARY_VIP",
    "alliance_tasks": "ELITE",
    # Legendary VIP (6 more; 50 cumulative: deep scan, rallies, battle)
    "deep_tally_scan": "LEGENDARY_VIP",
    "alliance_support": "LEGENDARY_VIP",
    "host_rally": "LEGENDARY_VIP",
    "join_rally": "LEGENDARY_VIP",
}

ON_DEMAND_ROUTINES = ("deep_tally_scan",)
# Derived from the tier map (pinned by test to app/automation.py CATALOG
# plus Deep Tally), so the count can never drift from the routines that
# actually exist: 49 Matrix profiles + Deep Tally = 50 runnable.
RUNNABLE_ROUTINE_COUNT = len(ROUTINE_TIERS)
CATALOG_ROUTINE_COUNT = RUNNABLE_ROUTINE_COUNT - len(ON_DEMAND_ROUTINES)
_TIER_COUNTS = {
    tier: sum(1 for required in ROUTINE_TIERS.values()
              if TIER_RANK[required] <= TIER_RANK[tier])
    for tier in TIER_ORDER
}
ROUTINE_COUNT_DISCREPANCY = (
    f"Catalog: {CATALOG_ROUTINE_COUNT} routines + {len(ON_DEMAND_ROUTINES)} "
    f"on-demand (Deep Tally) = {RUNNABLE_ROUTINE_COUNT} runnable. "
    f"Basic maps to {_TIER_COUNTS['STANDARD']}, Elite to "
    f"{_TIER_COUNTS['ELITE']}, Legendary VIP to all "
    f"{_TIER_COUNTS['LEGENDARY_VIP']}. Only 2 "
    "routines carry a provisional Dev Verified badge and none is "
    "measured-verified yet, so no tier claims 'premium' or proven '50+'."
)

# Routines that must run regardless of tier or license state. Paywalling a
# shield behind a lapsed subscription is a safety failure, not a feature.
SAFETY_FLOOR_ROUTINES = frozenset({"shield", "auto_shield_defense"})
SAFETY_FLOOR_ENTITLEMENTS = frozenset({"auto_shield_defense"})

# Routine -> feature entitlement (legacy map, kept for compatibility).
ROUTINE_ENTITLEMENTS = {
    "deep_tally_scan": "deep_resource_scanning",
    "shield": "auto_shield_defense",
    "auto_shield_defense": "auto_shield_defense",
    "alliance_tasks": "smart_alliance_support",
    "alliance_support": "smart_alliance_support",
    "mail": "mail",
    "daily_quest": "daily_quest",
    "daily_login_rewards": "daily_login_rewards",
    "scan_characters": "scan_characters",
    "train_ants": "auto_train_troop",
    "gather_resources": "auto_farming",
    "host_rally": "advanced_battle_support",
    "join_rally": "advanced_battle_support",
    "event_center_sweep": "event_automation",
}


def routine_counts_by_tier() -> dict[str, int]:
    """Cumulative runnable-routine count available at each tier."""
    return {
        tier: sum(1 for required in ROUTINE_TIERS.values()
                  if TIER_RANK[required] <= TIER_RANK[tier])
        for tier in TIER_ORDER
    }


def enforcement_mode() -> str:
    """``grandfathered`` (default, coming-soon beta) or ``enforced``."""
    raw = os.environ.get("MONKEYBOT_MEMBERSHIP_ENFORCEMENT", "").strip().casefold()
    return "enforced" if raw == "enforced" else "grandfathered"


def _secret() -> bytes:
    return os.environ.get("MONKEYBOT_LICENSE_SECRET", "").encode()


def _owner_flag_requested() -> bool:
    return os.environ.get("MONKEYBOT_OWNER_MODE", "0").strip().casefold() in {
        "1", "true", "yes", "on"}


def owner_state() -> str:
    """not_requested / unverified / verified owner elevation. Flag alone NEVER elevates; requires MONKEYBOT_OWNER_IDENTITY matching MONKEYBOT_OWNER_ALLOWLIST. Operator-config gate, not production identity."""
    if not _owner_flag_requested():
        return "not_requested"
    identity = os.environ.get("MONKEYBOT_OWNER_IDENTITY", "").strip().casefold()
    allowlist = {e.strip().casefold() for e in os.environ.get("MONKEYBOT_OWNER_ALLOWLIST", "").replace(";", ",").split(",") if e.strip()}
    # Wildcards never verify: "*" in either field is a config mistake,
    # not an identity. Operator-config gate only; production identity
    # provisioning is an owner decision, not this module.
    if not identity or identity == "*" or "*" in allowlist:
        return "unverified"
    return "verified" if identity in allowlist else "unverified"


def owner_mode_enabled() -> bool:
    return owner_state() == "verified"


def issue_license_key(tier: str, *, expires_at: int | None = None,
                      nonce: str | None = None) -> str:
    tier = tier.upper()
    if tier not in TIERS:
        raise ValueError("Unknown membership tier.")
    secret = _secret()
    if not secret:
        raise RuntimeError(
            "MONKEYBOT_LICENSE_SECRET must be configured to issue license keys.")
    expiry = str(int(expires_at or 0))
    token = nonce or secrets.token_hex(8)
    payload = f"MB1.{tier}.{expiry}.{token}"
    signature = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{signature}"


def classify_license_key(key: str, *, now: int | None = None) -> dict[str, Any]:
    """Classify a license key into a distinct, user-presentable state.

    States: ``active``, ``grace`` (expired within GRACE_DAYS; access kept),
    ``expired``, ``invalid`` (malformed or bad signature), ``offline``
    (this host has no license secret configured, so the key cannot be
    verified here at all — not the user's fault, and not "invalid").
    """
    parts = str(key or "").strip().split(".")
    if len(parts) != 5 or parts[0] != "MB1" or parts[1] not in TIERS:
        return {"state": "invalid", "tier": None, "expires_at": None}
    secret = _secret()
    if not secret:
        return {"state": "offline", "tier": None, "expires_at": None}
    payload = ".".join(parts[:4])
    expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, parts[4]):
        return {"state": "invalid", "tier": None, "expires_at": None}
    try:
        expiry = int(parts[2])
    except ValueError:
        return {"state": "invalid", "tier": None, "expires_at": None}
    current = int(time.time()) if now is None else int(now)
    if not expiry or expiry > current:
        state = "active"
    elif expiry + _GRACE_SECONDS > current:
        state = "grace"
    else:
        state = "expired"
    return {"state": state, "tier": parts[1], "expires_at": expiry or None}


def verify_license_key(key: str) -> dict[str, Any] | None:
    """Back-compatible verifier: dict for active/grace keys, else None."""
    result = classify_license_key(key)
    if result["state"] not in {"active", "grace"}:
        return None
    return {"tier": result["tier"], "expires_at": result["expires_at"],
            "state": result["state"]}


def key_hash(key: str) -> str:
    return hashlib.sha256(str(key).strip().encode()).hexdigest()


def _parse_expiry(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _all_entitlements() -> list[str]:
    return sorted(set().union(*(v["entitlements"] for v in TIERS.values())))


def effective_membership(db=None, *, now: datetime | None = None) -> dict[str, Any]:
    """Resolve the effective membership for this install.

    ``tier`` is the tier whose entitlements apply right now (``None`` when
    enforced and unlicensed/expired/revoked — safety floor only).
    ``licensed_tier`` is what a stored license actually says, so the UI
    never has to claim an unlicensed install is a paid Standard member
    (the old behaviour) or that a grandfathered beta install bought VIP.
    """
    current = now or datetime.now(timezone.utc)
    mode = enforcement_mode()
    base: dict[str, Any] = {
        "owner_mode": False,
        "owner_state": owner_state(),
        "coming_soon": MEMBERSHIP_COMING_SOON,
        "charging_enabled": CHARGING_ENABLED,
        "enforcement": mode,
        "grandfathered": False,
        "licensed_tier": None,
        "expires_at": None,
        "grace_days": GRACE_DAYS,
    }
    if owner_mode_enabled():
        return {**base, "tier": "LEGENDARY_VIP", "owner_mode": True,
                "status": "unlocked", "state": "owner",
                "entitlements": _all_entitlements()}
    row = None
    if db is not None:
        row = db.execute(
            "SELECT tier,status,expires_at FROM membership_licenses "
            "ORDER BY activated_at DESC LIMIT 1").fetchone()
    licensed_tier = str(row["tier"]) if row and row["tier"] in TIERS else None
    expires_at = row["expires_at"] if row else None
    base.update({"licensed_tier": licensed_tier, "expires_at": expires_at})
    stored_status = str(row["status"]).strip().casefold() if row else ""
    if row and stored_status == "revoked":
        state = "revoked"
    elif row and stored_status == "expired":
        state = "expired"
    elif row and licensed_tier and stored_status == "active":
        if expires_at and _parse_expiry(expires_at) is None:
            state = "invalid"
        else:
            expiry = _parse_expiry(expires_at)
            if expiry is None or expiry > current:
                state = "active"
            elif expiry.timestamp() + _GRACE_SECONDS > current.timestamp():
                state = "grace"
            else:
                state = "expired"
    elif row:
        state = "invalid"
    else:
        state = "unlicensed"
    if state in {"active", "grace"}:
        return {**base, "tier": licensed_tier, "status": state, "state": state,
                "entitlements": sorted(TIERS[licensed_tier]["entitlements"])}
    if mode == "grandfathered":
        # Coming-soon beta: full access, honestly labelled. Nobody can buy
        # a tier yet, so blocking Elite/VIP routines would only punish
        # beta testers for a checkout that does not exist.
        return {**base, "tier": "LEGENDARY_VIP", "status": state, "state": state,
                "grandfathered": True, "entitlements": _all_entitlements()}
    return {**base, "tier": None, "status": state, "state": state,
            "entitlements": sorted(SAFETY_FLOOR_ENTITLEMENTS)}


def require_routine_entitlement(routine_key: str, db=None) -> None:
    """Raise PermissionError if the routine is above the effective tier.

    Safety-floor routines never raise. In grandfathered (coming-soon)
    mode nothing raises. In enforced mode an unmapped routine fails
    closed rather than silently becoming free.
    """
    key = str(routine_key)
    if key in SAFETY_FLOOR_ROUTINES:
        return
    if db is None:
        from .database import connect
        with connect() as conn:
            return require_routine_entitlement(key, conn)
    membership = effective_membership(db)
    if membership["owner_mode"] or membership["grandfathered"]:
        return
    required = ROUTINE_TIERS.get(key)
    current_tier = membership["tier"]
    if required is None:
        raise PermissionError(
            f"{key} has no membership tier mapping and is not available "
            f"until it is classified (membership state: {membership['state']}).")
    if current_tier is None or TIER_RANK[current_tier] < TIER_RANK[required]:
        current_label = (TIER_PROFILES[current_tier]["display_name"]
                         if current_tier else "no active membership")
        raise PermissionError(
            f"{key} requires {TIER_PROFILES[required]['display_name']} "
            f"membership (current: {current_label}).")


def membership_catalog() -> dict[str, Any]:
    """Flyer-facing catalog for the API/UI, with honest readiness data."""
    counts = routine_counts_by_tier()
    return {
        "coming_soon": MEMBERSHIP_COMING_SOON,
        "charging_enabled": CHARGING_ENABLED,
        "enforcement": enforcement_mode(),
        "catalog_routine_count": CATALOG_ROUTINE_COUNT,
        "runnable_routine_count": RUNNABLE_ROUTINE_COUNT,
        "routine_count_discrepancy": ROUTINE_COUNT_DISCREPANCY,
        "dev_verified": {
            "provisional": ["scan_characters", "daily_login_rewards"],
            "measured_verified": [],
            "threshold": ">=98% success over >=50 completed runs in 7 days",
            "note": ("Scan Characters and Daily Login are provisional "
                     "(declared, not yet measured). No routine is "
                     "measured Dev Verified yet."),
        },
        "founding_offers": FOUNDING_OFFERS,
        "tiers": {
            name: {
                "display_name": TIER_PROFILES[name]["display_name"],
                "monthly_usd": TIERS[name]["monthly_usd"],
                "entitlements": sorted(TIERS[name]["entitlements"]),
                "flyer_features": TIER_PROFILES[name]["flyer_features"],
                "readiness": TIER_PROFILES[name]["readiness"],
                "routine_count": counts[name],
            }
            for name in TIER_ORDER
        },
    }


# --- Reserve / founding interest ---------------------------------------------
# Local-only interest capture. There is no MonkeyBot server to send this
# to, so a reserve click is stored on this PC only and the UI must say so.
# It is not a reservation of a paid slot, takes no payment, and collects
# no card data. Contact is an optional free-text handle (e.g. Discord).
RESERVE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS membership_interest (
 interest_id TEXT PRIMARY KEY, tier TEXT NOT NULL
  CHECK(tier IN ('STANDARD','ELITE','LEGENDARY_VIP')),
 contact TEXT, founding_offer_code TEXT,
 created_at TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'local_ui'
);
"""


def record_reserve_interest(db, tier: str, contact: str | None = None,
                            founding_offer_code: str | None = None) -> dict[str, Any]:
    import uuid

    normalized_tier = str(tier or "").strip().upper()
    if normalized_tier not in TIERS:
        raise ValueError("Unknown membership tier.")
    normalized_contact = str(contact or "").strip()[:120] or None
    code = str(founding_offer_code or "").strip().upper() or None
    if code and code not in PROMO_CODES:
        raise ValueError("Founding offer code is not recognized.")
    db.execute(RESERVE_TABLE_SQL)
    existing = db.execute(
        "SELECT interest_id,created_at FROM membership_interest "
        "WHERE tier=? AND IFNULL(contact,'')=IFNULL(?,'') LIMIT 1",
        (normalized_tier, normalized_contact)).fetchone()
    if existing:
        return {"tier": normalized_tier, "already_reserved": True,
                "created_at": existing["created_at"], "stored_locally_only": True}
    created_at = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO membership_interest "
        "(interest_id,tier,contact,founding_offer_code,created_at) "
        "VALUES(?,?,?,?,?)",
        (str(uuid.uuid4()), normalized_tier, normalized_contact, code, created_at))
    return {"tier": normalized_tier, "already_reserved": False,
            "created_at": created_at, "stored_locally_only": True}
