"""OCR-grounded Ant Legion nest, Arena, and Daily Quest navigation catalog.

All actionable points are derived from live OCR boxes. The helpers in this module
never manufacture a tap target from a guessed pixel coordinate.
"""
from __future__ import annotations

import re
from typing import Any

SAFE_NEST_HUD_TARGETS = (
    "Specialized Ant", "Quests", "Bag", "Mail", "Alliance", "More",
)
COLONY_DRAWER_TARGETS = (
    "Build (0/1)", "Research (0/1)", "Mantis Cave", "Insect Farm", "Repel Invaders",
)
ALLIANCE_HUB_TARGETS = (
    "Alliance Territory", "Gift Level", "Alliance War", "Alliance Tech",
    "Alliance Treasury", "Rank", "Alliance Event", "Alliance Member",
    "Alliance Shop", "Alliance Mail", "Alliance Help",
)
ALLIANCE_SHOP_TABS = (
    "Weekly Discount", "Shop", "Resource", "Speed ↑", "War",
    "Treasure", "Misc", "Stock",
)
ARENA_RANK_TABS = ("Rank Reward", "Daily Challenge", "Daily Reward")
ARENA_CHALLENGE_MULTIPLIERS = (1, 2, 4, 6, 8)
EVENT_CENTER_TABS = ("Regular Events", "Holiday Events", "Upcoming Events")
EVENT_CENTER_NAMES = (
    "Specialized Ant Operation", "Bug Flipper", "Food Tussle", "Strike First",
    "Dream Manor", "Lucky Gold Egg", "Lucky Gold Egg Pass", "Aggression",
    "Global Ace Ant", "Elite Tournament", "Break Through", "Garden Mayhem",
    "Jester's Showtime", "Advent Calendar Gift Box", "Lucky Carnival", "Gala Shop",
)
HUD_EXPLORATION_TARGETS = (
    "World Map", *SAFE_NEST_HUD_TARGETS, "Events", "Event Center",
)


# (exact in-game name, maximum number of copies in a nest)
BUILDING_CATALOG = (
    ("Queen", 1),
    ("Research Lab", 1),
    ("Evolution Cave", 1),
    ("Odyssey", 1),
    ("Fortification", 1),
    ("Scout Post", 1),
    ("Entrance", 1),
    ("Vault", 1),
    ("Melee Soldier Habitat", 1),
    ("Haste Soldier Habitat", 1),
    ("Mover Habitat", 1),
    ("Ranged Soldier Habitat", 1),
    ("Soldier Habitat", 1),
    ("Healing Pool", 4),
    ("Nursery", 5),
    ("Rally Ground", 1),
    ("Alliance Hall", 1),
    ("Hatchery", 1),
    ("Daisy", 1),
    ("Snail", 1),
    ("Peanut", 1),
    ("Katydid", 1),
    ("Mechanical Scorpion", 1),
    ("Beast Den", 1),
    ("Food Depot", 6),
    ("Leaf Pile", 4),
    ("Juicy Root", 6),
    ("Fungus Farm", 6),
    ("Honey Jar", 1),
    ("Stash", 1),
    ("Merchant", 1),
    ("Bazaar", 1),
    ("Dark Cavern", 1),
    ("Adventure", 1),
    ("Arena", 1),
    ("Mantis Cave", 1),
    ("Insect Farm", 1),
)
BUILDING_EXPLORATION_TARGETS = tuple(name for name, _limit in BUILDING_CATALOG)
BUILDING_NAME_ALIASES = {
    "Melee Soldier Habitat": ("Melee Soldier Habitat", "Melee Barracks"),
    "Ranged Soldier Habitat": ("Ranged Soldier Habitat", "Ranged Barracks"),
    "Haste Soldier Habitat": ("Haste Soldier Habitat", "Haste Barracks"),
    "Mover Habitat": ("Mover Habitat", "Mover Barracks"),
}
BUILDING_INSTANCE_LIMITS = dict(BUILDING_CATALOG)
ROUTINE_BUILDING_ROUTES = {
    "research": ("Research Lab",),
    "evolution_cave_odyssey": ("Odyssey",),
    "hatch_special_ants": ("Hatchery",),
    "building_upgrading": ("Evolution Cave",),
    "heal_wounded": ("Healing Pool",),
    "daisy": ("Daisy",),
    "snail": ("Snail",),
    "peanut": ("Peanut",),
    "adventure": ("Adventure",),
    "mantis_gathering": ("Mantis Cave",),
    "mechanical_workshop": ("Mechanical Scorpion",),
    "insect_farm": ("Insect Farm",),
    "arena": ("Arena",),
}
NEST_BUILDING_NAME_COUNT = len(BUILDING_CATALOG)

EXPLORE_TARGETS = HUD_EXPLORATION_TARGETS + BUILDING_EXPLORATION_TARGETS
# Queue / "Build (n/n)" is the building-queue indicator, never a drawer
# opener: tapping it strands routines in the queue panel (2026-12-25).
DRAWER_OPENERS = ("Build", "Construct", "Building", "Construction")
STANDARD_NAVIGATION_LABELS = frozenset({
    "war", "speed", "speed ↑", "resource", "shop", "alliance", "quests", "more",
})
RETURN_LABELS = ("Back", "Close X")

UNSAFE_EXPLORATION_LABELS = frozenset({
    "Diamond", "Purchase", "Spend", "Confirm", "Spend Block",
    "Top-up", "Rebate", "Pass", "Dollar Price", "Buy Box",
    "Quick Complete", "Speed Up Now", "SVIP Privilege Card", "30-Day SVIP Card",
    "90-Day SVIP Card", "Permanent SVIP Card",
    "500 💎 Speed Up Now", "200 💎 Speed Up Now",
    "Growth Weekly Pass", "Ant Growth Supply", "Gardener", "Cell Weekly Pass",
    "Supply Monthly Card", "Golden Monthly Pass", "Silver Weekly Pass",
    "Subscribe", "Reset", "Replace", "Unequip", "Get Materials",
    "Quit", "State List", "Global Relocate", "Relocation Rules", "Nest Defense",
})
UNSAFE_DAILY_QUEST_ROWS = ("Buy box x1", "Buy box")

ARENA_MODES = (
    "Queen·Legion War",
    "Specialized Duel",
    "Queen·Legion Combat",
)
ARENA_EXCHANGE_SHOP = "Exchange Shop"
ARENA_DEFAULT_MODE_ORDER = ARENA_MODES[:2]
ARENA_FREE_ATTEMPTS_PER_MODE = 3
ARENA_FREE_ACTION_LABELS = ("Challenge", "Fight", "Battle", "Start", "Join")

EXPLORATION_PATHS = {
    **{label: (label,) for label in SAFE_NEST_HUD_TARGETS},
    "Daily Quest": ("Quests", "Daily Quest"),
    **{label: ("Alliance", label) for label in ALLIANCE_HUB_TARGETS},
    **{label: ("Alliance", "Alliance Shop", label) for label in ALLIANCE_SHOP_TABS},
    **{label: ("Arena", mode, "Rank Reward", label) for mode in ARENA_MODES
       for label in ARENA_RANK_TABS},
    **{mode: ("Arena", mode) for mode in ARENA_MODES},
    "Arena": ("Arena",),
    "Event Center": ("More", "Event Center"),
    **{label: ("Arena", ARENA_MODES[0], "Rank Reward", label) for label in ARENA_RANK_TABS},
    **{tab: ("More", "Event Center", tab) for tab in EVENT_CENTER_TABS},
    **{event: ("More", "Event Center") for event in EVENT_CENTER_NAMES},
}

EXPLORE_TARGETS = tuple(dict.fromkeys((
    *HUD_EXPLORATION_TARGETS,
    "Daily Quest",
    *COLONY_DRAWER_TARGETS,
    *BUILDING_EXPLORATION_TARGETS,
    *ALLIANCE_HUB_TARGETS,
    *ALLIANCE_SHOP_TABS,
    *ARENA_MODES,
    ARENA_EXCHANGE_SHOP,
    *ARENA_RANK_TABS,
    *EVENT_CENTER_TABS,
    *EVENT_CENTER_NAMES,
)))

DAILY_QUEST_TASKS = (
    {
        "key": "worship_personal_cp_rank",
        "label": "Worship 1x in Personal CP Rank",
        "aliases": ("Worship 1x in Personal CP Rank",
                    "Worship 1x Personal CP Rank",
                    "Worship Personal CP Rank"),
        "default_enabled": True,
    },
    {
        "key": "boost_resource_output",
        "label": "Boost any resource building's output 1x",
        "aliases": ("Boost any resource building's output 1x", "Boost any resource building output 1x",
                    "Boost resource output 1x", "Boost resource output"),
        "default_enabled": True,
    },
    {
        "key": "get_supplies",
        "label": "Get supplies 5x",
        "aliases": ("Get supplies 5x",),
        "default_enabled": True,
    },
    {
        "key": "odyssey",
        "label": "Odyssey x10",
        "aliases": ("Odyssey x10",),
        "default_enabled": True,
    },
    {
        "key": "challenge_dark_cavern",
        "label": "Challenge Dark Cavern 1x",
        "aliases": ("Challenge Dark Cavern 1x", "Challenge Dark Cavern"),
        "default_enabled": True,
    },
    {
        "key": "challenge_adventure",
        "label": "Challenge 1x in Adventure",
        "aliases": ("Challenge 1x in Adventure", "Challenge 1 in Adventure",
                    "Challenge Adventure 1x", "Challenge Adventure"),
        "default_enabled": True,
    },
    {
        "key": "answer_quiz",
        "label": "Answer quiz correctly x1",
        "aliases": ("Answer quiz correctly x1", "Answer quiz correctly 1x",
                    "Answer quiz correctly"),
        "default_enabled": True,
    },
    {
        "key": "harvest_peanut",
        "label": "Harvest peanut 1x",
        "aliases": ("Harvest peanut 1x", "Harvest peanut"),
        "default_enabled": True,
    },
    {
        "key": "donate_alliance_tech",
        "label": "Donate for alliance tech 10x",
        "aliases": ("Donate for alliance tech 10x",
                    "Donate alliance tech 10x", "Donate alliance tech"),
        "default_enabled": True,
    },
    {
        "key": "help_ally",
        "label": "Help Ally 10x",
        "aliases": ("Help Ally 10x",),
        "default_enabled": True,
    },
    {
        "key": "upgrade_gear_gene_cell",
        "label": "Upgrade Gear/Gene/Cell 1x",
        "aliases": ("Upgrade Gear/Gene/Cell 1x", "Upgrade Gear Gene Cell 1x",
                    "Upgrade Gear", "Upgrade Gene", "Upgrade Cell"),
        "default_enabled": True,
    },
    {
        "key": "mantis_shop_free_token_items",
        "label": "Mantis Shop free/token items",
        "aliases": ("Mantis Shop", "Mantis Shop free/token items"),
        "default_enabled": True,
        "shop": True,
    },
    {
        "key": "alliance_shop_free_token_items",
        "label": "Alliance Shop free/token items",
        "aliases": ("Alliance Shop", "Alliance Shop free/token items"),
        "default_enabled": True,
        "shop": True,
    },
    {
        "key": "dark_cavern_shop_free_token_items",
        "label": "Dark Cavern Shop free/token items",
        "aliases": ("Dark Cavern Shop", "Dark Cavern Shop free/token items"),
        "default_enabled": True,
        "shop": True,
    },
)
DAILY_QUEST_TASK_BY_KEY = {item["key"]: item for item in DAILY_QUEST_TASKS}
DAILY_QUEST_MILESTONES = (30, 60, 90, 120, 150)
# Slow <=2-row steps (manual capture 2026-12-25: a 700ms half swipe
# moves ~2 of 35 rows; the old ~4-row step skipped Hatch / Train
# Ranged / Alliance Shop rows entirely), so the scroll budget doubles.
DAILY_QUEST_MAX_SCROLLS = 24
DAILY_QUEST_SWIPE_DURATION_MS = 700
DAILY_QUEST_SHOP_ACTIONS = ("Claim", "Exchange", "Redeem", "Get")

MILESTONE_LABELS = {
    points: (
        f"Milestone {points}",
        f"{points} pts",
        f"{points} points",
        str(points),
    )
    for points in DAILY_QUEST_MILESTONES
}



# Any button or offer carrying these markers is never actionable by ordinary
# exploration/routine code. Alliance Coin purchases use a separate gated helper.
MONETIZATION_BLOCK_TERMS = (
    "topup", "rebate", "pass", "$", "buybox", "diamondspend",
    "spenddiamonds", "usegems", "spendgems", "quickcomplete", "speedupnow",
    "svip", "healnow", "trainnow", "growthweeklypass", "antgrowthsupply", "gardener",
    "cellweeklypass", "supplymonthlycard", "goldenmonthlypass", "silverweeklypass",
    "subscribe",
)
ALLIANCE_COIN_ITEM_CATALOG = {
    "T1 Gear Upgrade Material": {"price": 1000, "category": "Resource"},
    "5-min Speed ↑": {"price": 2400, "category": "Speed ↑"},
}


def is_svip_privilege_card_visible(value: str) -> bool:
    """Recognize the F2P-blocked SVIP purchase card and its named durations."""
    raw = str(value or "")
    return bool(re.search(
        r"\bsvip\s+privilege\s+card\b"
        r"|\b(?:30|90)\s*[- ]?day\s+svip\s+card\b"
        r"|\bpermanent\s+svip\s+card\b",
        raw, re.IGNORECASE,
    ))


def is_hard_blocked_game_action(value: str, context: str = "") -> bool:
    """Final fail-closed blocklist for relocation, officer-only actions and equipment destruction."""
    raw = str(value or "").strip()
    normalized = normalize_label(raw)
    combined = raw + " " + str(context or "")
    blocked = {
        "quit", "statelist", "globalrelocate", "relocationrules",
        "nestdefense", "reset", "replace", "unequip", "getmaterials",
    }
    if normalized in blocked:
        return True
    # Only the Lure Trap unlock is blocked; active Lure Trap rally Join remains valid.
    if normalized == "unlock" and re.search(r"(?:lure\s*trap.{0,32}unlock|unlock.{0,32}lure\s*trap)", combined, re.IGNORECASE):
        return True
    if (
        normalized in {"start", "begin", "launch"}
        and re.search(r"\bnest\s+defense\b", combined, re.IGNORECASE)
    ):
        return True
    return False


def is_monetization_blocked(value: str) -> bool:
    raw_value = str(value or "").strip()
    if normalize_label(raw_value) in {normalize_label(item) for item in STANDARD_NAVIGATION_LABELS}:
        return False
    normalized = normalize_label(raw_value)
    raw = raw_value.casefold()
    spend_context = r"buy|purchase|spend|use|cost|confirm|speed\s*up"
    return (
        any(term in normalized for term in MONETIZATION_BLOCK_TERMS if term != "$")
        or "$" in raw
        or is_svip_privilege_card_visible(raw)
        or bool(re.search(r"(?:💎|diamond).{0,30}boost\s+output|boost\s+output.{0,30}(?:💎|diamond)", raw, re.IGNORECASE))
        or "💎" in raw and bool(re.search(spend_context, raw))
        or "diamond" in normalized and bool(re.search(spend_context, raw))
    )


def has_red_notification_badge(image: Any, region: dict[str, Any]) -> bool:
    """Detect a small red notification dot at the top-right edge of an OCR label."""
    width, height = image.size
    left = max(0, min(width - 1, int(region.get("left", 0))))
    top = max(0, min(height - 1, int(region.get("top", 0))))
    right = max(left + 1, min(width, left + int(region.get("width", 0)) + 18))
    bottom = max(top + 1, min(height, top + min(24, int(region.get("height", 0)) + 12)))
    red_pixels = 0
    for y in range(top, bottom):
        for x in range(left, right):
            red, green, blue = image.convert("RGB").getpixel((x, y))
            if red >= 165 and green <= 105 and blue <= 110 and red >= green * 1.45:
                red_pixels += 1
                if red_pixels >= 4:
                    return True
    return False


def arena_daily_claim_regions(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    tab_label: str,
) -> list[dict[str, Any]]:
    """Return Claim boxes tied to an enabled Arena row, never an unrelated button."""
    tab = normalize_label(tab_label)
    pairs: list[tuple[int, dict[str, Any]]] = []
    if tab == "dailychallenge":
        row_labels = tuple(f"Challenge {count}x" for count in ARENA_CHALLENGE_MULTIPLIERS)
    elif tab == "dailyreward":
        row_labels = ("Daily Reward", "Reward", "Participant Reward", "Winner Reward")
    else:
        return []
    for label in row_labels:
        matches = _same_row_candidates(
            image_width, image_height, regions, (label,), ("Claim",),
            row_tolerance=30, max_label_width_ratio=0.7,
        )
        for score, row, claim in matches:
            if _overlaps_hazard(claim, regions):
                continue
            row_y = int(row.get("top", 0)) + int(row.get("height", 0)) // 2
            pairs.append((row_y, claim))
    unique: dict[tuple[int, int, int, int], dict[str, Any]] = {}
    for _y, claim in sorted(pairs, key=lambda item: item[0]):
        key = (
            int(claim.get("left", 0)), int(claim.get("top", 0)),
            int(claim.get("width", 0)), int(claim.get("height", 0)),
        )
        unique[key] = claim
    return list(unique.values())


def parse_alliance_coin_balance(screen_text: str) -> int | None:
    match = re.search(
        r"alliance\s+coins?\s*[:：]?\s*([0-9][0-9,]*)",
        str(screen_text or ""), re.IGNORECASE,
    )
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def alliance_coin_purchase_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    item_name: str,
    screen_text: str,
    *,
    max_daily_coin_spend: int,
    enabled: bool,
) -> dict[str, Any] | None:
    """Find one exact allowlisted Alliance Coin purchase after explicit opt-in."""
    item = ALLIANCE_COIN_ITEM_CATALOG.get(item_name)
    if not enabled or item is None or max_daily_coin_spend < item["price"]:
        return None
    if is_monetization_blocked(screen_text) or has_spend_hazard(screen_text, regions):
        return None
    balance = parse_alliance_coin_balance(screen_text)
    if balance is None or balance < item["price"]:
        return None
    price_label = str(item["price"])
    name_regions = [
        region for region in regions
        if normalize_label(str(region.get("label") or "")) == normalize_label(item_name)
        and float(region.get("confidence") or 0) >= 70
    ]
    price_regions = [
        region for region in regions
        if normalize_label(str(region.get("label") or "")).replace(",", "") == price_label
        and float(region.get("confidence") or 0) >= 70
    ]
    purchase_regions = [
        region for region in regions
        if normalize_label(str(region.get("label") or "")) in {"purchase", "buy", "exchange"}
        and float(region.get("confidence") or 0) >= 70
        and not _overlaps_hazard(region, [other for other in regions if other is not region])
    ]
    for name_region in name_regions:
        name_y = int(name_region.get("top", 0)) + int(name_region.get("height", 0)) / 2
        for price_region in price_regions:
            price_y = int(price_region.get("top", 0)) + int(price_region.get("height", 0)) / 2
            if abs(name_y - price_y) > 30:
                continue
            for purchase in purchase_regions:
                purchase_x = int(purchase.get("left", 0)) + int(purchase.get("width", 0)) / 2
                purchase_y = int(purchase.get("top", 0)) + int(purchase.get("height", 0)) / 2
                name_x = int(name_region.get("left", 0)) + int(name_region.get("width", 0)) / 2
                if purchase_x > name_x and abs(purchase_y - name_y) <= 32:
                    return purchase
    return None


def normalize_label(value: str) -> str:
    """Normalize OCR text while treating middle dots and punctuation as separators."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def normalized_anchor(
    region: dict[str, Any],
    image_width: int,
    image_height: int,
) -> dict[str, float] | None:
    """Derive resolution-independent coordinates from an OCR-confirmed box."""
    if image_width <= 0 or image_height <= 0:
        return None
    left = int(region.get("left", 0))
    top = int(region.get("top", 0))
    width = int(region.get("width", 0))
    height = int(region.get("height", 0))
    if width <= 0 or height <= 0:
        return None
    x = max(0, min(image_width - 1, left + width // 2))
    y = max(0, min(image_height - 1, top + height // 2))
    return {"x_pct": x / image_width, "y_pct": y / image_height}


def anchor_to_pixel(
    anchor: dict[str, float],
    image_width: int,
    image_height: int,
) -> tuple[int, int]:
    return (
        max(0, min(image_width - 1, round(anchor["x_pct"] * image_width))),
        max(0, min(image_height - 1, round(anchor["y_pct"] * image_height))),
    )


def has_buy_box(text: str, regions: list[dict[str, Any]] | None = None) -> bool:
    normalized_text = normalize_label(text)
    if any(normalize_label(label) in normalized_text for label in UNSAFE_DAILY_QUEST_ROWS):
        return True
    return any(
        normalize_label(str(region.get("label") or "")) in {
            "buybox", "buyboxx1", "unsafe buy box",
        }
        for region in (regions or [])
    )


def has_spend_hazard(text: str, regions: list[dict[str, Any]]) -> bool:
    """Detect an actual paid/confirmation surface, not a harmless Buy Box quest row."""
    normalized_text = normalize_label(text)
    if has_buy_box(text, regions):
        # The quest row itself is skipped by its task matcher; it must not freeze
        # every other safe row displayed on the same Daily Quest page.
        text_without_buy_box = normalized_text.replace("buyboxx1", "").replace("buybox", "")
    else:
        text_without_buy_box = normalized_text

    if any(str(item.get("label") or "") == "Spend Block" for item in regions):
        return True
    if is_monetization_blocked(text_without_buy_box):
        return True

    spend_word = re.search(
        r"(?:buy|purchase|spend|cost|pay|confirm|use).{0,44}(?:diamond|diamonds|gem|gems)"
        r"|(?:diamond|diamonds|gem|gems).{0,44}(?:buy|purchase|spend|cost|pay|confirm|use)",
        text_without_buy_box,
    )
    if spend_word:
        return True

    # A detected Diamond label is a local hazard. Only controls which overlap it
    # (with a margin) are rejected; unrelated quest Go links remain usable.
    return False


# Exact nest-HUD bottom-bar anchors.  Three or more of them in the bottom
# band prove the nest HUD is on screen, so offer/launcher copy elsewhere on
# that frame (First Top-up, 1st Top-up Rebate, pass icons -- all OCR-
# canonicalized to "Spend Block") is a HUD banner, not a purchase dialog.
_HUD_BOTTOM_ANCHORS = frozenset({
    "specializedant", "quests", "bag", "mail", "alliance", "more",
})
# Exact purchase-action controls.  "Top-up" is deliberately absent: on the
# nest HUD it is a launcher/banner label, never proof of an open dialog.
_PURCHASE_ACTION_LABELS = frozenset({
    "buy", "buynow", "purchase", "confirm", "subscribe", "checkout",
    "recharge",
})
# Exact offer titles (a lone "Pass"/"Shop"/"War" tab word is not an offer).
_OFFER_TITLE_LABELS = frozenset({
    "premiumpass", "firsttopup", "1sttopup", "1sttopuprebate",
    "timedtopup", "topuprebate", "svipprivilegecard", "30daysvipcard",
    "90daysvipcard", "permanentsvipcard", "exclusivevippack",
    "growthweeklypass", "antgrowthsupply", "genepass", "geneweeklypass",
    "cellweeklypass", "supplymonthlycard", "goldenmonthlypass",
    "silverweeklypass",
})
_DIALOG_DISMISS_LABELS = frozenset({"cancel", "close", "closex"})


def _region_center(region: dict[str, Any]) -> tuple[float, float] | None:
    width = int(region.get("width", 0) or 0)
    height = int(region.get("height", 0) or 0)
    if width <= 0 or height <= 0:
        return None
    return (
        int(region.get("left", 0) or 0) + width / 2,
        int(region.get("top", 0) or 0) + height / 2,
    )


def _is_offer_title(label: str) -> bool:
    normalized = normalize_label(label)
    return normalized in _OFFER_TITLE_LABELS or normalized.endswith(
        ("weeklypass", "monthlycard", "privilegecard"),
    )


def _is_price_or_currency(label: str) -> bool:
    raw = str(label or "").strip()
    if re.fullmatch(r"\$\s?[0-9][0-9,.]*", raw):
        return True
    if "💎" in raw and any(char.isdigit() for char in raw):
        return True
    return normalize_label(raw) in {"diamond", "diamonds", "gem", "gems"}


def has_centered_monetization_modal(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> bool:
    """Detect a centered purchase dialog from clustered, exact-label evidence.

    The previous classifier aggregated every OCR label inside a zone covering
    most of the screen and treated a lone "Spend Block" as a modal.  Because
    HUD offer copy (First Top-up / 1st Top-up Rebate / pass icons) is OCR-
    canonicalized to "Spend Block", the nest HUD itself read as a centered
    purchase dialog and Auto-Explore skipped nearly every building
    (2026-12-25 bundle).  A dialog now requires evidence that is actually
    centered and clustered together, the way a real modal lays out:

    - strong: an exact purchase-action control (Buy/Purchase/Confirm/...)
      in the central band, clustered with a price, currency, offer title or
      Spend Block region; or
    - weak: clustered centered price/offer/Spend Block regions (at least
      one truly centered), or a centered offer with a Cancel/Close control.

    Three or more exact HUD bottom-bar anchors veto weak evidence outright:
    that frame is the nest HUD and its banners are not a dialog.  Only the
    strong action+price/offer cluster overrides the HUD veto, because a
    real modal can open over a still-readable bottom bar.  Banner copy
    alone, at any position, is never a dialog; targets that overlap a paid
    marker are still rejected separately by ``_overlaps_hazard``.
    """
    if image_width <= 0 or image_height <= 0:
        return False
    placed: list[tuple[dict[str, Any], str, float, float]] = []
    for item in regions or []:
        center = _region_center(item)
        if center is None:
            continue
        placed.append((
            item, normalize_label(str(item.get("label") or "")),
            center[0] / image_width, center[1] / image_height,
        ))
    if not placed:
        return False

    hud_anchors = {
        label for _item, label, _x, y in placed
        if label in _HUD_BOTTOM_ANCHORS and y >= 0.78
    }

    def clustered(a: tuple, b: tuple) -> bool:
        # One dialog's title, price and button sit within a dialog-sized
        # box; HUD banner copy and the top-bar diamond balance do not.
        return abs(a[2] - b[2]) <= 0.40 and abs(a[3] - b[3]) <= 0.48

    def corroborates(entry: tuple) -> bool:
        item, label, _x, y = entry
        if not 0.15 <= y <= 0.88:
            return False  # top resource bar / bottom HUD bar, not a dialog
        return (
            label == "spendblock"
            or _is_offer_title(str(item.get("label") or ""))
            or _is_price_or_currency(str(item.get("label") or ""))
        )

    # Strong evidence: exact action control in the central band, clustered
    # with price/offer evidence.  This overrides the HUD-anchor veto.
    for entry in placed:
        _item, label, x, y = entry
        if label not in _PURCHASE_ACTION_LABELS:
            continue
        if not (0.28 <= x <= 0.72 and 0.22 <= y <= 0.82):
            continue
        if any(
            other is not entry and corroborates(other) and clustered(entry, other)
            for other in placed
        ):
            return True

    # HUD anchors prove a non-modal nest frame: banners are not a dialog.
    if len(hud_anchors) >= 3:
        return False

    # Weak evidence (no readable action control): clustered, centered
    # price/offer regions, at least one of them truly centered.
    weak = [
        entry for entry in placed
        if corroborates(entry)
        and 0.30 <= entry[2] <= 0.70
        and 0.25 <= entry[3] <= 0.80
    ]
    for index, entry in enumerate(weak):
        for other in weak[index + 1:]:
            if not clustered(entry, other):
                continue
            if 0.40 <= entry[2] <= 0.60 or 0.40 <= other[2] <= 0.60:
                return True
    # A centered offer paired with its own Cancel/Close control is a dialog
    # even when the price/action OCR was canonicalized or missed.
    dismissals = [
        entry for entry in placed
        if entry[1] in _DIALOG_DISMISS_LABELS
        and 0.25 <= entry[2] <= 0.75
        and 0.25 <= entry[3] <= 0.85
    ]
    return any(
        clustered(offer, dismissal)
        for offer in weak
        for dismissal in dismissals
    )


def _is_local_spend_marker(value: str) -> bool:
    raw = str(value or "").strip()
    normalized = normalize_label(raw)
    if raw in {"$", "💎"} or normalized == "spendblock":
        return True
    # A price tag itself is a paid control: a target overlapping "$4.99" or
    # a diamond amount must never be tapped, dialog or no dialog.
    if _is_price_or_currency(raw) and normalize_label(raw) not in {
        "diamond", "diamonds", "gem", "gems",
    }:
        return True
    if _is_offer_title(raw):
        return True
    return bool(re.search(
        r"\b(?:buy|purchase|top[\s-]*up|diamond|diamonds|gem|gems)\b",
        raw, re.IGNORECASE,
    ))


def _overlaps_hazard(
    candidate: dict[str, Any],
    regions: list[dict[str, Any]],
    margin: int = 25,
) -> bool:
    """Only paid markers inside the target's own padded box count as local hazards."""
    left = int(candidate.get("left", 0))
    top = int(candidate.get("top", 0))
    right = left + int(candidate.get("width", 0))
    bottom = top + int(candidate.get("height", 0))
    for hazard in regions:
        if not _is_local_spend_marker(str(hazard.get("label") or "")):
            continue
        hazard_left = int(hazard.get("left", 0)) - margin
        hazard_top = int(hazard.get("top", 0)) - margin
        hazard_right = int(hazard.get("left", 0)) + int(hazard.get("width", 0)) + margin
        hazard_bottom = int(hazard.get("top", 0)) + int(hazard.get("height", 0)) + margin
        if (
            left < hazard_right
            and right > hazard_left
            and top < hazard_bottom
            and bottom > hazard_top
        ):
            return True
    return False


def has_local_spend_hazard(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    target_region: dict[str, Any],
    *,
    padding: int = 25,
) -> bool:
    """Reject a target only when it overlaps a nearby paid control or a centered purchase modal."""
    return has_centered_monetization_modal(image_width, image_height, regions) or _overlaps_hazard(
        target_region, regions, margin=padding,
    )


def building_drawer_opener_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Find the left-side Build/Construct drawer control from live OCR."""
    return safe_ocr_region(
        image_width, image_height, regions, DRAWER_OPENERS,
    )


def safe_ocr_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    labels: tuple[str, ...],
    minimum_confidence: float = 70.0,
) -> dict[str, Any] | None:
    wanted = {normalize_label(label) for label in labels}
    if has_centered_monetization_modal(image_width, image_height, regions):
        return None
    candidates = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) in wanted
        and float(item.get("confidence") or 0) >= minimum_confidence
        and 4 <= int(item.get("width", 0)) <= image_width * 0.45
        and 4 <= int(item.get("height", 0)) <= image_height * 0.25
        and not _overlaps_hazard(item, regions)
    ]
    return max(
        candidates,
        key=lambda item: float(item.get("confidence") or 0),
        default=None,
    )


def _same_row_candidates(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    left_labels: tuple[str, ...],
    right_labels: tuple[str, ...],
    *,
    minimum_confidence: float = 70.0,
    row_tolerance: int | None = None,
    max_label_width_ratio: float = 0.93,
) -> list[tuple[float, dict[str, Any], dict[str, Any]]]:
    left_norms = tuple(normalize_label(label) for label in left_labels)
    right_norms = {normalize_label(label) for label in right_labels}
    left_regions = [
        item for item in regions
        if any(
            wanted and (
                wanted in normalize_label(str(item.get("label") or ""))
                or normalize_label(str(item.get("label") or "")) == wanted
            )
            for wanted in left_norms
        )
        and float(item.get("confidence") or 0) >= minimum_confidence
        and 4 <= int(item.get("width", 0)) <= image_width * max_label_width_ratio
        and 4 <= int(item.get("height", 0)) <= image_height * 0.16
    ]
    right_regions = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) in right_norms
        and float(item.get("confidence") or 0) >= minimum_confidence
        and 4 <= int(item.get("width", 0)) <= image_width * 0.2
        and 4 <= int(item.get("height", 0)) <= image_height * 0.16
    ]

    pairs = []
    for left_region in left_regions:
        left_center_x = int(left_region.get("left", 0)) + int(left_region.get("width", 0)) / 2
        left_center_y = int(left_region.get("top", 0)) + int(left_region.get("height", 0)) / 2
        tolerance = row_tolerance or max(
            20,
            int(max(left_region.get("height", 0), 1) * 1.25),
        )
        for right_region in right_regions:
            right_center_x = int(right_region.get("left", 0)) + int(right_region.get("width", 0)) / 2
            right_center_y = int(right_region.get("top", 0)) + int(right_region.get("height", 0)) / 2
            if (
                right_center_x <= left_center_x
                or abs(right_center_y - left_center_y) > tolerance
                or _overlaps_hazard(right_region, regions)
            ):
                continue
            score = (
                abs(right_center_y - left_center_y)
                + (right_center_x - left_center_x) * 0.001
            )
            pairs.append((score, left_region, right_region))
    return pairs


def building_go_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    building: str,
) -> dict[str, Any] | None:
    if building not in BUILDING_EXPLORATION_TARGETS and not any(
        building in aliases for aliases in BUILDING_NAME_ALIASES.values()
    ):
        return None
    pairs = _same_row_candidates(
        image_width,
        image_height,
        regions,
        (building,),
        ("Go",),
        row_tolerance=26,
        max_label_width_ratio=0.90,
    )
    return min(pairs, key=lambda item: item[0])[2] if pairs else None


def building_drawer_visible(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> bool:
    return any(
        building_go_region(image_width, image_height, regions, name) is not None
        for name in (
            *BUILDING_EXPLORATION_TARGETS,
            *(alias for aliases in BUILDING_NAME_ALIASES.values() for alias in aliases),
        )
    )


def quiz_option_checkbox_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    option_label: str,
) -> dict[str, Any] | None:
    """Locate the OCR/template checkbox immediately to the left of one answer row."""
    options = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) == normalize_label(option_label)
        and float(item.get("confidence") or 0) >= 70.0
    ]
    checkboxes = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) in {"checkbox", "check"}
        and float(item.get("confidence") or 0) >= 60.0
        and not _overlaps_hazard(item, regions)
    ]
    pairs = []
    for option in options:
        ox = int(option.get("left", 0)) + int(option.get("width", 0)) / 2
        oy = int(option.get("top", 0)) + int(option.get("height", 0)) / 2
        for checkbox in checkboxes:
            cx = int(checkbox.get("left", 0)) + int(checkbox.get("width", 0)) / 2
            cy = int(checkbox.get("top", 0)) + int(checkbox.get("height", 0)) / 2
            if cx >= ox or abs(cy - oy) > max(18, int(option.get("height", 0))):
                continue
            if ox - cx > image_width * 0.18:
                continue
            score = abs(cy - oy) + (ox - cx) * 0.01
            pairs.append((score, checkbox))
    return min(pairs, key=lambda item: item[0])[1] if pairs else None


def daily_quest_go_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    task: dict[str, Any] | str,
) -> dict[str, Any] | None:
    task_data = (
        DAILY_QUEST_TASK_BY_KEY.get(task)
        if isinstance(task, str) and task in DAILY_QUEST_TASK_BY_KEY
        else task if isinstance(task, dict) else None
    )
    if not task_data:
        return None
    aliases = tuple(task_data.get("aliases") or (task_data["label"],))
    # The Buy Box objective is intentionally absent from the task allowlist.
    if any(normalize_label(alias) in {"buybox", "buyboxx1"} for alias in aliases):
        return None
    # Beard of Oz 2026-12-25: destination proven, all 14 subtasks
    # skipped.  The live row copy differs from the old aliases
    # ("Worship 1x Personal CP Rank", "Boost resource output 1x",
    # separate Upgrade Gear/Gene/Cell rows) and OCR splits a row into
    # several regions (name / (0/1) / +5), so no single region ever
    # contained a whole alias.  Assemble the row text left of each
    # exact right-side "Go" and match the alias against the assembled
    # row.  A row carrying locked / required / purchase / buy /
    # Train Now / diamond / completed copy is never selected: locked
    # Odyssey and the shop-purchase rows park, gold Claim rows are
    # not Go rows, and no spend surface can be entered from here.
    alias_norms = [normalize_label(alias) for alias in aliases]
    tolerance = max(32, int(image_height * 0.028))
    pairs = []
    for go in regions or []:
        if normalize_label(str(go.get("label") or "")) != "go":
            continue
        if float(go.get("confidence") or 0) < 45.0:
            continue
        if not (4 <= int(go.get("width", 0)) <= image_width * 0.2
                and 4 <= int(go.get("height", 0)) <= image_height * 0.16):
            continue
        go_x = int(go.get("left", 0)) + int(go.get("width", 0)) / 2
        go_y = int(go.get("top", 0)) + int(go.get("height", 0)) / 2
        if go_x < image_width * 0.55 or _overlaps_hazard(go, regions):
            continue
        row = []
        for item in regions or []:
            if item is go or float(item.get("confidence") or 0) < 40.0:
                continue
            center = _region_center(item)
            if center is None or center[0] >= go_x:
                continue
            if abs(center[1] - go_y) <= tolerance:
                row.append((int(item.get("left", 0)), center[1], item))
        if not row:
            continue
        row.sort(key=lambda entry: entry[0])
        row_text = "".join(
            normalize_label(str(entry[2].get("label") or ""))
            for entry in row)
        if any(marker in row_text for marker in (
                "locked", "required", "purchase", "buybox", "buy",
                "trainnow", "diamond", "completed")):
            continue
        if not any(alias and alias in row_text for alias in alias_norms):
            continue
        score = min(abs(entry[1] - go_y) for entry in row)
        pairs.append((score, go))
    return min(pairs, key=lambda item: item[0])[1] if pairs else None


def daily_quest_row_seen(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    task: dict[str, Any] | str,
) -> bool:
    """True when a task row is OCR-visible on the page, Go or not.

    Diagnostics for the all-skipped failure: distinguishes "row never
    seen while scrolling" from "row seen but parked / no safe Go"
    (locked, purchase, Claim/completed) in the outcome evidence.
    """
    task_data = (
        DAILY_QUEST_TASK_BY_KEY.get(task)
        if isinstance(task, str) and task in DAILY_QUEST_TASK_BY_KEY
        else task if isinstance(task, dict) else None
    )
    if not task_data:
        return False
    haystack = "".join(
        normalize_label(str(item.get("label") or ""))
        for item in regions or [] if isinstance(item, dict))
    return any(
        normalize_label(alias) in haystack
        for alias in (task_data.get("aliases") or (task_data["label"],)))


def daily_quest_swipe(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> tuple[int, int, int, int] | None:
    """Slow <=2-row Daily Quest scroll (manual capture 2026-12-25).

    A (300,1350)->(300,650) 700ms swipe on 900x1600 moves ~4 rows and
    skips tasks; a half swipe moves ~2 rows and fills the gaps.  The
    sticky header (tabs/milestones/Pts) stays put while the list
    scrolls, so the lane starts below it.  Pair with
    DAILY_QUEST_SWIPE_DURATION_MS: a fast 400ms swipe does not scroll
    this list at all.
    """
    if image_width < 80 or image_height < 120:
        return None
    center_x = round(image_width * 0.33)
    start_y = round(image_height * 0.80)
    end_y = round(image_height * 0.55)
    lane_left = center_x - max(12, round(image_width * 0.025))
    lane_right = center_x + max(12, round(image_width * 0.025))
    for hazard in regions or []:
        if str(hazard.get("label") or "") not in UNSAFE_EXPLORATION_LABELS:
            continue
        left = int(hazard.get("left", 0)) - 14
        right = int(hazard.get("left", 0)) + int(hazard.get("width", 0)) + 14
        top = int(hazard.get("top", 0)) - 14
        bottom = int(hazard.get("top", 0)) + int(hazard.get("height", 0)) + 14
        if lane_left < right and lane_right > left and end_y < bottom and start_y > top:
            return None
    return (
        max(0, min(image_width - 1, center_x)),
        max(0, min(image_height - 1, start_y)),
        max(0, min(image_width - 1, center_x)),
        max(0, min(image_height - 1, end_y)),
    )


def milestone_claim_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    points: int,
) -> dict[str, Any] | None:
    if points not in DAILY_QUEST_MILESTONES:
        return None
    milestone_norms = {normalize_label(x) for x in MILESTONE_LABELS[points]}
    milestones = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) in milestone_norms
        and float(item.get("confidence") or 0) >= 70.0
    ]
    claims = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) == "claim"
        and float(item.get("confidence") or 0) >= 70.0
        and not _overlaps_hazard(item, regions)
    ]
    pairs = []
    for milestone in milestones:
        mx = int(milestone.get("left", 0)) + int(milestone.get("width", 0)) / 2
        my = int(milestone.get("top", 0)) + int(milestone.get("height", 0)) / 2
        for claim in claims:
            cx = int(claim.get("left", 0)) + int(claim.get("width", 0)) / 2
            cy = int(claim.get("top", 0)) + int(claim.get("height", 0)) / 2
            dx, dy = abs(cx - mx), abs(cy - my)
            if dx <= max(100, image_width * 0.14) and dy <= max(52, image_height * 0.10):
                pairs.append((dx + dy * 1.5, claim))
    return min(pairs, key=lambda item: item[0])[1] if pairs else None


def daily_quest_gold_claim_regions(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Exact "Claim" controls on the Daily Quest page that are NOT the
    point-milestone chest claims (those are claimed separately, only
    when unlocked).  The caller still requires the button to read gold/
    active before tapping, so a grey/locked Claim is never tapped and
    no diamond/buy control can match (label must be exactly "Claim").
    """
    milestone_norms = {
        normalize_label(x)
        for labels in MILESTONE_LABELS.values() for x in labels
    }
    milestones = [
        item for item in regions
        if normalize_label(str(item.get("label") or "")) in milestone_norms
    ]
    claims = []
    for item in regions:
        if normalize_label(str(item.get("label") or "")) != "claim":
            continue
        if float(item.get("confidence") or 0) < 70.0:
            continue
        if _overlaps_hazard(item, regions):
            continue
        cx = int(item.get("left", 0)) + int(item.get("width", 0)) / 2
        cy = int(item.get("top", 0)) + int(item.get("height", 0)) / 2
        near_milestone = any(
            abs(cx - (int(m.get("left", 0)) + int(m.get("width", 0)) / 2))
            <= max(100, image_width * 0.14)
            and abs(cy - (int(m.get("top", 0)) + int(m.get("height", 0)) / 2))
            <= max(52, image_height * 0.10)
            for m in milestones)
        if not near_milestone:
            claims.append(item)
    return claims


def arena_free_action_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
    action_labels: tuple[str, ...] = ARENA_FREE_ACTION_LABELS,
) -> dict[str, Any] | None:
    pairs = _same_row_candidates(
        image_width,
        image_height,
        regions,
        ("Free", "Free Attempt"),
        action_labels,
        row_tolerance=32,
        max_label_width_ratio=0.45,
    )
    return min(pairs, key=lambda item: item[0])[2] if pairs else None


def free_token_claim_region(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    pairs = _same_row_candidates(
        image_width,
        image_height,
        regions,
        ("Free", "Token", "Tokens", "Coin", "Coins"),
        DAILY_QUEST_SHOP_ACTIONS,
        row_tolerance=34,
        max_label_width_ratio=0.55,
    )
    return min(pairs, key=lambda item: item[0])[2] if pairs else None


def daily_quest_tasks_to_run(options: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    return tuple(
        task for task in DAILY_QUEST_TASKS
        if options.get(task["key"], task.get("default_enabled", True)) is True
    )


# --- Alliance Tech donation (Daily Quest "Donate for alliance tech 10x") ---
# Live failure 2026-12-24 13:14: Go clicked Alliance (hub) and the routine
# counted the task "visited" without ever opening Alliance Tech or
# donating. Destination proof + donate tap + outcome evidence are now
# required; anything less fails closed with a named code. Level-agnostic:
# no queen/tech level, node name or cost is assumed -- only live OCR
# labels. The intended donation is a resource contribution; any diamond /
# gem / cash marker on or beside the donate control rejects it.

_ALLIANCE_TECH_DONATE_LABELS = {
    "donate", "donatex1", "donate1x", "donatex10", "donate10x",
    "contribute", "donatefree", "freedonate",
}
_DONATE_SPEND_MARKERS = (
    "diamond", "gem", "$", "buy", "topup", "top up", "instant",
    "speedupnow", "speed up now", "premium", "recharge",
)
_ALLIANCE_TECH_ALREADY_DONE = (
    "already donated", "donation limit", "max donations",
    "maximum donations", "daily limit reached", "come back tomorrow",
    "no donations left", "donations complete",
)
_ALLIANCE_TECH_OUTCOME = (
    "donated", "donation successful", "donation complete",
    "contribution +", "contribution points +", "thank you for your donation",
    "successfully donated",
)


def _frame_label_text(text: str, regions: list[dict[str, Any]] | None) -> str:
    labels = " ".join(
        str(item.get("label") or "") for item in regions or []
        if isinstance(item, dict))
    return f"{text or ''} {labels}".casefold()


"""Alliance hub / help / tech proof helpers (Beard, 2026-12-25 manual capture).

Ground truth (Beard of Oz direct run, steps 09-17): Alliance bottom-nav
opens the hub (Alliance Territory / Gift Level: N / Alliance War /
Alliance Tech / Alliance Treasury / Rank / Alliance Event / Alliance
Member / Applications / Member Log tiles, Alliance Shop / Alliance
Mail / Alliance Help / Options along the bottom). Alliance Help ->
Speed Help -> Help All; after helping, Help All stays gold under
"There are no pending help requests." -- tapping it again does nothing
and must never repeat. Alliance Tech is a tree (Civil / War / Alliance
Skill tabs, "Today's Donation: N", a HOT node); tapping the HOT node
opens a detail modal with TWO Donate buttons: green LEFT = diamonds,
gold RIGHT = resource, plus "Donation Attempts: remaining/total"
(20/20 at the start of the day -- attempts REMAINING, not done).
"""


def alliance_tech_attempts(
    text: str, regions: list[dict[str, Any]] | None = None,
) -> tuple[int, int] | None:
    """(remaining, total) from 'Donation Attempts: R/T', else None."""
    haystack = _frame_label_text(text, regions)
    match = re.search(
        r"donation\s+attempts?\s*[:：]?\s*(\d+)\s*/\s*(\d+)", haystack)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


_HUB_TILE_LABELS = {
    "alliance war", "alliance help", "gift level", "alliance territory",
    "alliance treasury", "alliance event", "alliance member",
    "alliance shop", "alliance mail", "applications", "member log",
}


def _exact_label_regions(regions, label: str) -> list[dict[str, Any]]:
    """Regions whose whole label is exactly this text, with geometry."""
    found = []
    for item in regions or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("label") or "").strip().casefold() != label:
            continue
        try:
            left = float(item.get("left"))
            top = float(item.get("top"))
            width = float(item.get("width"))
            height = float(item.get("height"))
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0:
            continue
        found.append({"left": left, "top": top, "width": width,
                      "height": height,
                      "cx": left + width / 2, "cy": top + height / 2})
    return found


def _same_row_band(first: dict, second: dict) -> bool:
    """Two regions sit on one tab/cost row, side by side."""
    tolerance = max(80.0, first["height"], second["height"])
    return (abs(first["cy"] - second["cy"]) <= tolerance
            and abs(first["cx"] - second["cx"]) > 40.0)


def _diagnostic_tech_geometry(regions) -> bool:
    """Geometry proof for the diagnostic Alliance Tech anchor set.

    Exact standalone regions only: Alliance Tech title, War and
    Construction tabs on one row, Food and Water costs on one row,
    and zero Alliance hub tiles. Text without region geometry, a
    hub frame, or words scattered across the frame never prove.
    """
    labels = {str(item.get("label") or "").strip().casefold()
              for item in regions or [] if isinstance(item, dict)}
    if labels & _HUB_TILE_LABELS:
        return False
    titles = _exact_label_regions(regions, "alliance tech")
    wars = _exact_label_regions(regions, "war")
    constructions = _exact_label_regions(regions, "construction")
    foods = _exact_label_regions(regions, "food")
    waters = _exact_label_regions(regions, "water")
    if not (titles and wars and constructions and foods and waters):
        return False
    tabs = any(_same_row_band(war, construction)
               for war in wars for construction in constructions)
    costs = any(_same_row_band(food, water)
                for food in foods for water in waters)
    return bool(tabs and costs)


def alliance_tech_screen_proof(
    text: str, regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Prove the Alliance Tech screen, not merely the Alliance hub.

    Requires the Alliance Tech title/phrase AND a tech-screen-only
    evidence. The manual-capture tree has no Recommended tab and no
    Donate control until the HOT node opens: its evidences are the
    "Today's Donation" header and the Civil / Alliance Skill tabs.
    The detail modal evidences are Donate + Donation Attempts. The
    hub tile alone never proves it.
    """
    haystack = _frame_label_text(text, regions)
    evidences = []
    if "alliance tech" in haystack:
        evidences.append("alliance_tech_title")
    if "recommended" in haystack:
        evidences.append("recommended_tab")
    if re.search(r"\b(donate|contribute|contribution)\b", haystack):
        evidences.append("donate_control_or_contribution")
    if "tech level" in haystack or "research progress" in haystack:
        evidences.append("tech_progress")
    if re.search(r"today'?s\s+donation", haystack):
        evidences.append("todays_donation_header")
    if "donation attempts" in haystack:
        evidences.append("donation_attempts")
    if "alliance skill" in haystack and re.search(r"\bcivil\b", haystack):
        evidences.append("tech_tree_tabs")
    if re.search(r"\bhot\b", haystack) and "alliance expansion" in haystack:
        evidences.append("hot_tech_node")
    # Diagnostic 2027-01-02 Alliance 70s: the proven tech screen OCR'd
    # Alliance / Alliance Tech / War / Construction / Close / Food /
    # Water with no Recommended or Donate label, and destination proof
    # failed on title alone. War+Construction are the tech category
    # tabs and Food+Water the paired resource costs. The set proves
    # only as a set, and only with region geometry: exact standalone
    # War and Construction tab regions on one row band, exact Food
    # and Water regions on one row band, an exact Alliance Tech title
    # region, and no Alliance hub tiles on the frame. Loose words in
    # one haystack never prove it: the hub carries an Alliance Tech
    # tile, an Alliance War tile, a Food/Water resource bar, and a
    # stray Construction word from a drawer or chat line would
    # otherwise fake the destination. Donating still needs its own
    # exact safe Donate control and outcome evidence; this only
    # proves the destination.
    if _diagnostic_tech_geometry(regions):
        evidences.append("tech_category_tabs")
        evidences.append("tech_resource_pair")
        evidences.append("diagnostic_geometry")
    diagnostic_set = {"tech_category_tabs", "tech_resource_pair",
                      "diagnostic_geometry"} <= set(evidences)
    classic = [e for e in evidences if e not in (
        "alliance_tech_title", "tech_category_tabs", "tech_resource_pair",
        "diagnostic_geometry")]
    return {
        "proven": "alliance_tech_title" in evidences
        and bool(classic or diagnostic_set),
        "evidences": evidences,
    }


def alliance_hub_proof(
    text: str, regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Prove the Alliance hub (where the Alliance Tech tile lives).

    Two or more hub-tile phrases. The Member Log tile sits ON the hub,
    so "member log" alone is never hub proof and never member-login
    proof when hub tiles are present.
    """
    haystack = _frame_label_text(text, regions)
    evidences = [
        phrase for phrase in (
            "alliance tech", "alliance help", "gift level",
            "alliance territory", "alliance member", "alliance shop",
            "alliance war", "alliance treasury", "alliance event",
            "alliance mail", "applications",
        ) if phrase in haystack
    ]
    return {"proven": len(evidences) >= 2, "evidences": evidences}


def alliance_help_outcome(
    text: str, regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Help outcome evidence: helped, or verified nothing pending."""
    haystack = _frame_label_text(text, regions)
    evidences = [
        phrase for phrase in (
            "successfully provided help", "no pending help requests",
            "no help requests", "help complete", "all helped",
        ) if phrase in haystack
    ]
    return {"proven": bool(evidences), "evidences": evidences,
            "nothing_pending": any(
                "no pending" in e or "no help requests" in e
                for e in evidences)}


def alliance_tech_donate_region(
    regions: list[dict[str, Any]] | None,
    *,
    minimum_confidence: float = 70.0,
) -> dict[str, Any] | None:
    """Exact safe resource Donate control, or None (fail closed).

    Manual capture: the detail modal pairs a green diamond Donate on
    the LEFT with a gold resource Donate on the RIGHT. A spend marker
    (diamond/gem/$) column-aligned with a candidate rejects only that
    candidate; when two Donate controls share a row with no marker
    distinguishing them, only the RIGHT one is the resource control
    and the left is never returned. A single Donate with a spend
    marker in its row is rejected outright. No coordinate fallback.
    """
    rows = [item for item in regions or [] if isinstance(item, dict)]

    def _box(item):
        try:
            left = float(item.get("left", 0)); top = float(item.get("top", 0))
            width = float(item.get("width", 0)); height = float(item.get("height", 0))
        except (TypeError, ValueError):
            return None
        return left, top, width, height

    candidates = []
    for region in rows:
        label = str(region.get("label") or "")
        if normalize_label(label) not in _ALLIANCE_TECH_DONATE_LABELS:
            continue
        if float(region.get("confidence") or 0) < minimum_confidence:
            continue
        if any(marker in label.casefold()
               for marker in _DONATE_SPEND_MARKERS):
            continue
        if _box(region) is None:
            continue
        candidates.append(region)
    if not candidates:
        return None

    def _spend_aligned(region):
        left, top, width, height = _box(region)
        cx, cy = left + width / 2, top + height / 2
        for other in rows:
            if other is region:
                continue
            if not any(marker in str(other.get("label") or "").casefold()
                       for marker in ("diamond", "gem", "$", "💎")):
                continue
            box = _box(other)
            if box is None:
                continue
            ox, oy = box[0] + box[2] / 2, box[1] + box[3] / 2
            # Marker in this candidate's column, at/above its row.
            if abs(ox - cx) <= max(width, 60) and abs(oy - cy) <= max(height * 2.5, 60):
                return True
        return False

    safe = [c for c in candidates if not _spend_aligned(c)]
    if not safe:
        return None
    if len(safe) == 1:
        # A lone Donate beside a spend marker anywhere in its row is
        # the diamond control until proven otherwise.
        only = safe[0]
        left, top, width, height = _box(only)
        cy = top + height / 2
        for other in rows:
            if other is only:
                continue
            if not any(marker in str(other.get("label") or "").casefold()
                       for marker in ("diamond", "gem", "$", "💎")):
                continue
            box = _box(other)
            if box is not None and abs(box[1] + box[3] / 2 - cy) <= max(24, height):
                return None
        return only
    # Paired Donate row: resource is the rightmost (manual capture).
    return max(safe, key=lambda item: _box(item)[0] + _box(item)[2] / 2)


def alliance_tech_already_done(
    text: str, regions: list[dict[str, Any]] | None = None,
) -> bool:
    """Verified donation no-op: attempts exhausted or explicit limit.

    "Donation Attempts: 20/20" is attempts REMAINING at day start --
    the old N/N rule read it as done and donated nothing. Attempts
    remaining > 0 is never already-done.
    """
    haystack = _frame_label_text(text, regions)
    if any(phrase in haystack for phrase in _ALLIANCE_TECH_ALREADY_DONE):
        return True
    attempts = alliance_tech_attempts(text, regions)
    if attempts is not None:
        return attempts[0] <= 0
    # A full contribution counter in a donation context (level-agnostic:
    # any N/N, never a specific queen/tech level). The attempts counter
    # is handled above and never reaches this rule.
    stripped = re.sub(r"donation\s+attempts?\s*[:：]?\s*\d+\s*/\s*\d+",
                      " ", haystack)
    return bool(re.search(r"\b(\d+)\s*/\s*\1\b", stripped)
                and re.search(r"\b(contribution|donated)\b", stripped))


def alliance_tech_donation_outcome(
    before_text: str, after_text: str,
    after_regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Outcome evidence for one donation tap; a screen change alone is not.

    Attempts remaining decreasing (20/20 -> 19/20), Today's Donation
    increasing, a contribution counter increasing, or an explicit
    donated/limit phrase. Attempts reaching 0 is completion, and the
    starting 20/20 is never outcome evidence by itself.
    """
    after = _frame_label_text(after_text, after_regions)
    evidences = [phrase for phrase in _ALLIANCE_TECH_OUTCOME
                 if phrase in after]
    before_attempts = alliance_tech_attempts(before_text)
    after_attempts = alliance_tech_attempts(after_text, after_regions)
    if (before_attempts and after_attempts
            and after_attempts[0] < before_attempts[0]
            and after_attempts[1] == before_attempts[1]):
        evidences.append(
            f"donation_attempts_{after_attempts[0]}_of_{after_attempts[1]}")
    def _today(value):
        match = re.search(r"today'?s\s+donation\s*[:：]?\s*([0-9][0-9,]*)",
                          str(value or "").casefold())
        return int(match.group(1).replace(",", "")) if match else None
    before_today, after_today = _today(before_text), _today(after)
    if (before_today is not None and after_today is not None
            and after_today > before_today):
        evidences.append(f"todays_donation_{after_today}")
    def _counts(value):
        cleaned = re.sub(r"donation\s+attempts?\s*[:：]?\s*\d+\s*/\s*\d+",
                         " ", str(value or "").casefold())
        return {(int(a), int(b)) for a, b in
                re.findall(r"\b(\d+)\s*/\s*(\d+)\b", cleaned)}
    before_counts = _counts(before_text)
    for done, total in _counts(after):
        if total and any(done > prev and total == prev_total
                         for prev, prev_total in before_counts):
            evidences.append(f"donation_counter_{done}_of_{total}")
    if alliance_tech_already_done(after_text, after_regions):
        evidences.append("donation_limit_or_already_done")
    return {"proven": bool(evidences), "evidences": evidences}



def arena_modes_to_run(options: dict[str, Any]) -> tuple[str, ...]:
    modes = []
    for mode, key in (
        (ARENA_MODES[0], "queen_legion_war_enabled"),
        (ARENA_MODES[1], "specialized_duel_enabled"),
        (ARENA_MODES[2], "queen_legion_combat_enabled"),
    ):
        if options.get(key, mode in ARENA_DEFAULT_MODE_ORDER) is True:
            modes.append(mode)
    return tuple(modes)


def safe_content_swipe(
    image_width: int,
    image_height: int,
    regions: list[dict[str, Any]],
) -> tuple[int, int, int, int] | None:
    """Build a center-lane scroll from normalized screen fractions."""
    if image_width < 80 or image_height < 120:
        return None
    center_x = round(image_width * 0.52)
    start_y = round(image_height * 0.80)
    end_y = round(image_height * 0.38)
    lane_left = center_x - max(12, round(image_width * 0.025))
    lane_right = center_x + max(12, round(image_width * 0.025))
    for hazard in regions:
        if str(hazard.get("label") or "") not in UNSAFE_EXPLORATION_LABELS:
            continue
        left = int(hazard.get("left", 0)) - 14
        right = int(hazard.get("left", 0)) + int(hazard.get("width", 0)) + 14
        top = int(hazard.get("top", 0)) - 14
        bottom = int(hazard.get("top", 0)) + int(hazard.get("height", 0)) + 14
        if lane_left < right and lane_right > left and end_y < bottom and start_y > top:
            return None
    return (
        max(0, min(image_width - 1, center_x)),
        max(0, min(image_height - 1, start_y)),
        max(0, min(image_width - 1, center_x)),
        max(0, min(image_height - 1, end_y)),
    )
