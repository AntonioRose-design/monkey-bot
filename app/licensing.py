"""Local MonkeyBot membership entitlements and signed offline license keys."""
from __future__ import annotations
import hashlib, hmac, os, secrets, time
from typing import Any

TIERS = {
    "STANDARD": {"monthly_usd": 50, "entitlements": {
        "core_routines", "daily_login_rewards", "scan_characters", "mail", "daily_quests",
        "auto_farming", "auto_train_troop", "event_automation", "background_operation",
    }},
    "ELITE": {"monthly_usd": 100, "entitlements": {
        "core_routines", "daily_login_rewards", "scan_characters", "mail", "daily_quests",
        "auto_farming", "auto_train_troop", "event_automation", "background_operation",
        "deep_resource_scanning", "auto_shield_defense", "smart_alliance_support", "faster_execution",
    }},
    "LEGENDARY_VIP": {"monthly_usd": 150, "entitlements": {
        "core_routines", "daily_login_rewards", "scan_characters", "mail", "daily_quests",
        "auto_farming", "auto_train_troop", "event_automation", "background_operation",
        "deep_resource_scanning", "auto_shield_defense", "smart_alliance_support", "faster_execution",
        "50_plus_routines", "multi_instance_fleet", "discord_mobile_bridge", "custom_yolo11n", "early_access",
    }},
}
PROMO_CODES = {"FIRST5": 5, "FIRST15": 15, "FIRST25": 25}
ROUTINE_ENTITLEMENTS = {
    "deep_tally_scan": "deep_resource_scanning",
    "shield": "auto_shield_defense", "auto_shield_defense": "auto_shield_defense",
    "alliance_tasks": "smart_alliance_support", "alliance_support": "smart_alliance_support",
    "mail": "mail", "daily_quests": "daily_quests", "daily_login_rewards": "daily_login_rewards",
    "scan_characters": "scan_characters", "train_ants": "auto_train_troop",
    "gather_resources": "auto_farming",
}
def _secret() -> bytes:
    return os.environ.get("MONKEYBOT_LICENSE_SECRET", "").encode()
def owner_mode_enabled() -> bool:
    return os.environ.get("MONKEYBOT_OWNER_MODE", "0").strip().casefold() in {"1","true","yes","on"}
def issue_license_key(tier: str, *, expires_at: int | None = None, nonce: str | None = None) -> str:
    tier = tier.upper()
    if tier not in TIERS: raise ValueError("Unknown membership tier.")
    secret = _secret()
    if not secret: raise RuntimeError("MONKEYBOT_LICENSE_SECRET must be configured to issue license keys.")
    expiry = str(int(expires_at or 0)); token = nonce or secrets.token_hex(8)
    payload = f"MB1.{tier}.{expiry}.{token}"
    signature = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{signature}"
def verify_license_key(key: str) -> dict[str, Any] | None:
    parts = str(key or "").strip().split(".")
    if len(parts) != 5 or parts[0] != "MB1" or parts[1] not in TIERS: return None
    payload = ".".join(parts[:4])
    secret = _secret()
    if not secret: return None
    expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, parts[4]): return None
    try: expiry = int(parts[2])
    except ValueError: return None
    if expiry and expiry <= int(time.time()): return None
    return {"tier": parts[1], "expires_at": expiry or None}
def key_hash(key: str) -> str:
    return hashlib.sha256(str(key).strip().encode()).hexdigest()
def effective_membership(db=None) -> dict[str, Any]:
    if owner_mode_enabled():
        return {"tier":"LEGENDARY_VIP","owner_mode":True,"status":"unlocked",
                "entitlements":sorted(set().union(*(v["entitlements"] for v in TIERS.values())))}
    row = db.execute("SELECT tier,status,expires_at FROM membership_licenses WHERE status='active' ORDER BY activated_at DESC LIMIT 1").fetchone() if db else None
    tier = str(row["tier"]) if row else "STANDARD"
    if row and row["expires_at"]:
        from datetime import datetime, timezone
        try:
            if datetime.fromisoformat(row["expires_at"].replace("Z","+00:00")) <= datetime.now(timezone.utc):
                tier = "STANDARD"
        except ValueError: tier = "STANDARD"
    return {"tier":tier,"owner_mode":False,"status":"active" if row else "unlicensed",
            "entitlements":sorted(TIERS[tier]["entitlements"])}
def require_routine_entitlement(routine_key: str, db=None) -> None:
    from .database import connect
    if db is None:
        with connect() as conn: return require_routine_entitlement(routine_key, conn)
    membership = effective_membership(db)
    entitlement = ROUTINE_ENTITLEMENTS.get(str(routine_key))
    if entitlement and entitlement not in membership["entitlements"]:
        raise PermissionError(f"{routine_key} requires {entitlement.replace('_',' ')} ({membership['tier']} membership).")
