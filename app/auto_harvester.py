"""Automatic ADB screen harvesting and optional OCR button-template extraction."""
from __future__ import annotations

import app.process_utils  # noqa: F401  # Install the Windows-wide silent Popen hook before Tesseract imports.

import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageFilter, ImageOps
except ImportError:  # Optional vision dependency; API boot must remain available.
    Image = ImageFilter = ImageOps = None

from .database import database_path
from .emulator_scanner import (
    _adb_port_from_serial, find_adb_for_console, resolve_ldplayer_adb_serial,
)
from .execution_logs import record_execution_log
from .auto_explorer import (
    ALLIANCE_HUB_TARGETS,
    ALLIANCE_SHOP_TABS,
    ARENA_EXCHANGE_SHOP,
    ARENA_MODES,
    ARENA_RANK_TABS,
    BUILDING_EXPLORATION_TARGETS,
    COLONY_DRAWER_TARGETS,
    DAILY_QUEST_MILESTONES,
    DAILY_QUEST_TASKS,
    DRAWER_OPENERS,
    EVENT_CENTER_NAMES,
    EVENT_CENTER_TABS,
    EXPLORE_TARGETS,
    EXPLORATION_PATHS,
    RETURN_LABELS,
    SAFE_NEST_HUD_TARGETS,
    UNSAFE_EXPLORATION_LABELS,
    anchor_to_pixel,
    building_drawer_opener_region,
    building_drawer_visible,
    building_go_region,
    has_centered_monetization_modal,
    has_local_spend_hazard,
    has_red_notification_badge,
    is_monetization_blocked,
    is_svip_privilege_card_visible,
    normalize_label,
    normalized_anchor,
    safe_ocr_region,
)
from .perception import PerceptionCache, PerceptionResult, frame_fingerprint
from .process_utils import run_hidden

logger = logging.getLogger(__name__)

CLICKABLE_LABELS = {
    "free": "Free",
    "claim": "Claim",
    "hatch": "Hatch",
    "train": "Train",
    "gather": "Gather",
    "search": "Search",
    "march": "March",
    "explore": "Explore",
    "shield": "Shield",
    "heal": "Heal",
    "help": "Help",
    "close": "Close X",
    "x": "Close X",
    "closex": "Close X",
    "back": "Back",
    "ants": "Ants",
    "alliance": "Alliance",
    "alliancetech": "Alliance Tech",
    "donate": "Donate",
    "contribute": "Contribute",
    "recommended": "Recommended",
    "mail": "Mail",
    "bag": "Bag",
    "quest": "Quest",
    "events": "Events",
    "worldmap": "World Map",
    "queen": "Queen",
    "hatchery": "Hatchery",
    "go": "Go",
    "building": "Building",
    "construction": "Construction",
    "queue": "Queue",
    "evolutioncave": "Evolution Cave",
    "healingpool": "Healing Pool",
    "daisy": "Daisy",
    "food": "Food",
    "leaf": "Leaf",
    "water": "Water",
    "fungi": "Fungi",
    "snail": "Snail",
    "peanut": "Peanut",
    "pheromone": "Pheromone",
    "darkcavern": "Dark Cavern",
    "occupied": "Occupied",
    "unoccupied": "Unoccupied",
    "empty": "Empty",
    "diamond": "Diamond",
    "diamonds": "Diamond",
    "gem": "Diamond",
    "gems": "Diamond",
    "purchase": "Purchase",
    "buy": "Purchase",
    "confirm": "Confirm",
    "spend": "Spend",
    "sweep": "Sweep",
    "available": "Available",
    "freehatch": "Free Hatch",
    "level1": "Level 1", "lv1": "Level 1",
    "level2": "Level 2", "lv2": "Level 2",
    "level3": "Level 3", "lv3": "Level 3",
    "level4": "Level 4", "lv4": "Level 4",
    "level5": "Level 5", "lv5": "Level 5",
    "level6": "Level 6", "lv6": "Level 6",
    "level7": "Level 7", "lv7": "Level 7",
}
CLICKABLE_LABELS.update({f"t{level}": f"T{level}" for level in range(1, 15)})

# Exact controls from the user-supplied live-game map.
EXACT_UI_LABELS = (
    *SAFE_NEST_HUD_TARGETS,
    *COLONY_DRAWER_TARGETS,
    *ALLIANCE_HUB_TARGETS,
    *ALLIANCE_SHOP_TABS,
    *ARENA_RANK_TABS,
    *EVENT_CENTER_TABS,
    *EVENT_CENTER_NAMES,
    "Event Center", "Build", "Construct", "Manage Char.", "Manage Char", "Manage Characters",
    "Quiz", "Hostile", "Irrelevant", "Symbiotic",
    "OK", "Cancel", "Would you like to exit game?", "Checkbox", "Daily Reward", "Daily Challenge",
    "Claim All", "Claim More", "Deployable", "Deploy", "Battle", "Start Battle",
    "Stage 1", "Stage 2", "Stage 3", "Stage 4", "4x5", "Bug Flipper",
    "Food Tussle", "Cookie", "Cookie Coordinates", "Attempts left", "MELEE",
    "Preset 1", "Auto-Fill", "Steal", "Strike First", "Alliance Pts Reward",
    "Dream Manor", "Free Discard", "Free Withdraw", "Free Refresh",
    "Lucky Gold Egg", "Lucky Gold Egg Pass", "Wish Reward", "Hammers", "Hammer",
    "Egg", "Gold Egg", "Skip Animation", "Aggression", "Daily Quest",
    "Advanced Quest", "Quest", "Reward", "Keys", "Open", "Objective", "Rewards",
    "Daily Quest", "Advanced Quest", "Quest", "Reward", "Rewards", "Daily Quests", "Objective", "Phase 1", "Phase 2", "Phase 3", "Phase 4", "Phase 5", "Phase 6", "Phase 7", "Phase 8", "Phase 9", "Phase 10", "Alliance Pts Reward", "Alliance Points Reward",

    "T1 Gear Upgrade Material", "5-min Speed ↑",
    "Legacy", "Odyssey", "Common", "Exclusively", "Make",
    "Resin Production", "Legacy Storage", "Auto", "Start",
    "Produce", "Start Production", "Odyssey Reward",
    "Foster Organ", "Foster 1x", "Foster Fruit", "Milestone 50",
    "Milestone 100", "Milestone 200", "Milestone 300",
    "Clear Cave", "Skip", "Attack", "Explore", "Dispatch", "NPC Army",
    "Victory", "LOSE", "Tap to continue...", "Tap to continue",
    "Deposit", "1-day (7%)", "7-day (7%)", "14-day (20%)", "30-day (50%)",
    "Boost output (1-day)", "1 Boost output (1-day)",
    "Commander Info", "Gear", "Gene", "Cell", "Totem", "Organ", "Builder",
    "Researcher", "Trainer", "Combat", "Equip", "Apply", "Advance", "Reset",
    "Replace", "Unequip", "Get Materials", "Required Materials",
    "Specialized Ant", "Bag", "Aid", "Spore", "Spores", "Fruit", "Collect",
    "Gift Center", "Login Box", "Login Gift", "Claimed", "Growth Weekly Pass",
    "Ant Growth Supply", "Gardener", "Cell Weekly Pass", "Supply Monthly Card",
    "Golden Monthly Pass", "Subscribe", "Silver Weekly Pass",
    "VIP", "VIP Level", "Obtain Points", "VIP Points", "Use", "Buy Now",
    "Exclusive VIP Pack", "Quit", "State List", "Global Relocate",
    "Relocation Rules", "Nest Defense", "Lure Trap", "Unlock",
    "Resource Boxes are automatically used during Auto Use", "Auto Use",
    "Queen's Cavern", "Select All", "Magnifying Glass", "Predator",
    "Predator Nest", "Search", "Level",
    "Bazaar", "Transport Resources", "Transport Cap", "Transport Fee",
    "Alliance Member", "Transport", "Transport Successful", "Transported",
    "Amount", "Collect Larvae", "Honor Level", "Mark of Honor", "Not reached",
)
for _label in EXACT_UI_LABELS:
    CLICKABLE_LABELS[normalize_label(_label)] = _label
CLICKABLE_LABELS.update({
    "specializedant": "Specialized Ant",
    "quests": "Quests",
    "build01": "Build (0/1)",
    "research01": "Research (0/1)",
    "speed": "Speed ↑",
    "speedup": "Speed ↑",
    "rankreward": "Rank Reward",
    "dailychallenge": "Daily Challenge",
    "dailyreward": "Daily Reward",
    "firsttopup": "Spend Block",
    "timedtopup": "Spend Block",
    "1sttopuprebate": "Spend Block",
    "genepass": "Spend Block",
    "buyboxx1": "Spend Block",
    "499": "Spend Block",
    "growthweeklypass": "Spend Block", "antgrowthsupply": "Spend Block",
    "gardener": "Spend Block", "cellweeklypass": "Spend Block",
    "supplymonthlycard": "Spend Block", "goldenmonthlypass": "Spend Block",
    "silverweeklypass": "Spend Block", "exclusivevippack": "Spend Block",
    "globalrelocate": "Spend Block", "statelist": "Spend Block",
    "relocationrules": "Spend Block", "nestdefense": "Spend Block",
    "q": "Q", "plus": "+", "minus": "-",
    "1000": "1,000",
    "2400": "2,400",
})


# Canonical OCR names are sourced from the shared game-structure catalog.
for _building_name in BUILDING_EXPLORATION_TARGETS:
    CLICKABLE_LABELS[normalize_label(_building_name)] = _building_name

for _arena_label in (*ARENA_MODES, ARENA_EXCHANGE_SHOP):
    CLICKABLE_LABELS[normalize_label(_arena_label)] = _arena_label

for _task in DAILY_QUEST_TASKS:
    for _task_alias in _task["aliases"]:
        CLICKABLE_LABELS[normalize_label(_task_alias)] = _task["label"]

CLICKABLE_LABELS.update({
    "dailyquest": "Daily Quest",
    "buybox": "Buy Box",
    "buyboxx1": "Buy Box",
    "challenge": "Challenge",
    "challenge1x": "Challenge 1x",
    "challenge2x": "Challenge 2x",
    "challenge4x": "Challenge 4x",
    "challenge6x": "Challenge 6x",
    "challenge8x": "Challenge 8x",
    "ok": "OK",
    "checkbox": "Checkbox",
    "participantreward": "Participant Reward",
    "winnerreward": "Winner Reward",
    "dailycheckin": "Daily Check-In",
    "checkin": "Check-In",
    "signindaily": "Daily Sign-In",
    "signin": "Sign-In",
    "helpall": "Help All",
    "fight": "Fight",
    "battle": "Battle",
    "start": "Start",
    "exchange": "Exchange",
    "redeem": "Redeem",
    "get": "Get",
    "token": "Token",
    "tokens": "Tokens",
    "coin": "Coin",
    "coins": "Coins",
})
for _milestone in DAILY_QUEST_MILESTONES:
    CLICKABLE_LABELS[str(_milestone)] = f"Milestone {_milestone}"
    CLICKABLE_LABELS[f"{_milestone}pts"] = f"Milestone {_milestone}"
    CLICKABLE_LABELS[f"{_milestone}points"] = f"Milestone {_milestone}"




def canonical_button_label(value: str) -> str | None:
    raw = str(value or "").strip()
    normalized = re.sub(r"[^a-z0-9]", "", raw.casefold())
    resource_price = re.fullmatch(
        r"([0-9][0-9,.]*(?:\s*[KMB])?)\s*(Food|Leaf|Water|Fungus|Fungi)",
        raw, re.IGNORECASE,
    )
    if resource_price:
        return "Resource Price: " + resource_price.group(1).strip() + " " + resource_price.group(2).title()
    if re.search(r"(?:💎|diamond).{0,30}boost\s+output|boost\s+output.{0,30}(?:💎|diamond)", raw, re.IGNORECASE):
        return "Spend Block"
    if normalized in {"buybox", "buyboxx1"}:
        return "Buy Box"
    if normalized in {"reset","replace","unequip","getmaterials","quit","statelist","globalrelocate","relocationrules","nestdefense"}:
        return "Spend Block"
    if is_monetization_blocked(raw):
        return "Spend Block"
    # Preserve exact UI names even when a Daily Quest alias shares the same
    # normalized spelling (for example "Alliance Shop").
    for exact_label in EXACT_UI_LABELS:
        if raw.casefold() == exact_label.casefold():
            return exact_label
    return CLICKABLE_LABELS.get(normalized)



# Hard limits keep the local Harvest Library bounded across long-running sessions.
MAX_SCREEN_LAYOUTS = 500
MAX_BUTTON_TEMPLATES = 1500
MAX_HARVEST_LIBRARY_BYTES = 256 * 1024 * 1024
SCREEN_DEDUP_HAMMING_DISTANCE = 24
OCR_TRIGGER_HAMMING_DISTANCE = 12
SCREEN_DEDUP_OCR_WINDOW_SECONDS = 20.0


def _fingerprint(image: Image.Image) -> str:
    """Return a dHash for the blurred center 70% of a game screen."""
    width, height = image.size
    left = int(width * 0.15)
    top = int(height * 0.15)
    right = max(left + 1, int(width * 0.85))
    bottom = max(top + 1, int(height * 0.85))
    center = image.crop((left, top, min(width, right), min(height, bottom))).convert("L")
    blur_radius = max(1.0, min(center.size) * 0.01)
    sample = center.filter(ImageFilter.GaussianBlur(radius=blur_radius)).resize(
        (9, 8), Image.Resampling.LANCZOS,
    )
    pixels = list(sample.getdata())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return f"{bits:016x}"


def _hamming_distance(left: str, right: str) -> int:
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except (TypeError, ValueError):
        return 65


def _normalized_button_label(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def safe_file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() and not path.is_symlink() else 0
    except OSError:
        return 0


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


class _ExplorationStopped(Exception):
    """Raised inside the explore loop when Beard presses Stop Auto-Explore."""


@dataclass
class _ExplorationWorker:
    instance_id: str
    adb_path: str
    adb_serial: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    state: str = "starting"
    targets_total: int = len(EXPLORE_TARGETS)
    targets_visited: int = 0
    targets_skipped: int = 0
    screens_saved: int = 0
    buttons_saved: int = 0
    frames_captured: int = 0
    duplicates_skipped: int = 0
    current_scene: str | None = None
    current_target: str | None = None
    last_error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    last_node: str | None = None
    last_action: str | None = None


@dataclass
class _Worker:
    instance_id: str
    adb_path: str
    adb_port: int
    interval_seconds: float
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    state: str = "starting"
    screens_harvested: int = 0
    buttons_harvested: int = 0
    frames_captured: int = 0
    duplicates_skipped: int = 0
    current_scene: str | None = None
    last_capture_at: str | None = None
    last_fingerprint: str | None = None
    last_seen_fingerprint: str | None = None
    last_frame_sha256: str | None = None
    last_error: str | None = None
    ocr_status: str = "not_checked"
    adb_serial: str | None = None


class AutoHarvester:
    """One background capture worker per selected LDPlayer instance."""

    def __init__(self, root: Path | None = None) -> None:
        data_root = root or (database_path().expanduser().resolve().parent / "harvested_templates")
        self.root = Path(data_root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.screens_dir = self.root / "screens"
        self.buttons_dir = self.root / "buttons"
        for directory in (self.screens_dir, self.buttons_dir):
            if directory.is_symlink():
                raise RuntimeError("Harvest Library directories cannot be symlinks.")
            directory.mkdir(parents=True, exist_ok=True)
            if directory.resolve().parent != self.root:
                raise RuntimeError("Harvest Library directory escaped its configured root.")
        self._workers: dict[str, _Worker] = {}
        self._explorers: dict[str, _ExplorationWorker] = {}
        self._known_screen_hashes: set[str] = set()
        self._known_ocr_label_sets: dict[tuple[str, ...], float] = {}
        # Every OCR label ever learned. A known layout whose labels are all
        # already in here teaches nothing new, however often it is recaptured.
        self._known_ocr_labels: set[str] = set()
        self._screen_buckets_by_file: dict[str, str] = {}
        self._button_keys: set[tuple[str, str]] = set()
        self._library_bytes = 0
        self._lock = threading.RLock()
        self._adb_clients: dict[str, Any] = {}
        self._adb_clients_lock = threading.RLock()
        # Facade-owned frame cache (PR 2): unchanged frames within the
        # TTL skip OCR; fingerprint keying means a changed frame can
        # never serve stale regions.  Per-instance keys preserve the
        # historical isolation between emulator slots.
        self._perception_cache = PerceptionCache(ttl_seconds=2.5, max_entries=128)
        # Template-score caches: directory listing keyed by dir mtime,
        # scores keyed by (frame fingerprint, label, box, template set).
        self._template_listing_cache: tuple[int, list[str]] | None = None
        self._template_score_cache: dict[tuple, tuple[float, dict]] = {}
        self._template_cache_lock = threading.Lock()
        self._load_existing_catalog()

    def _load_existing_catalog(self) -> None:
        """Deduplicate old files and rebuild the in-memory fingerprint catalog."""
        if Image is None:
            logging.getLogger(__name__).warning(
                "Pillow is unavailable; skipping image-library catalog loading during API boot."
            )
            return
        self.cleanup_library()

    def cleanup_library(self) -> dict[str, int]:
        """Keep one screen per dHash layout and one crop per normalized label/layout.

        The newest valid screen is retained for each layout. Duplicate/orphan files
        are removed, then the oldest layouts are pruned until all hard storage caps
        are satisfied. All filesystem access is constrained to the library folders.
        """
        stats = {
            "duplicate_screens_removed": 0,
            "duplicate_buttons_removed": 0,
            "orphan_files_removed": 0,
            "capped_screens_removed": 0,
            "capped_buttons_removed": 0,
            "cleanup_errors": 0,
            "screens_kept": 0,
            "buttons_kept": 0,
            "bytes_before": 0,
            "bytes_after": 0,
        }

        def safe_unlink(path: Path) -> bool:
            try:
                if path.is_symlink() or path.is_file():
                    path.unlink()
                    return True
            except OSError:
                stats["cleanup_errors"] += 1
            return False

        with self._lock:
            self._known_screen_hashes.clear()
            self._known_ocr_label_sets.clear()
            self._known_ocr_labels.clear()
            self._screen_buckets_by_file.clear()
            self._button_keys.clear()
            all_files = list(self.screens_dir.glob("*")) + list(self.buttons_dir.glob("*"))
            stats["bytes_before"] = sum(safe_file_size(path) for path in all_files)

            screens_root = self.screens_dir.resolve()
            buttons_root = self.buttons_dir.resolve()
            if (
                self.screens_dir.is_symlink()
                or self.buttons_dir.is_symlink()
                or screens_root.parent != self.root.resolve()
                or buttons_root.parent != self.root.resolve()
            ):
                raise RuntimeError("Harvest Library directory escaped its configured root.")

            screen_paths: list[Path] = []
            for path in self.screens_dir.glob("*.png"):
                try:
                    if path.is_symlink() or path.resolve().parent != screens_root:
                        stats["orphan_files_removed"] += int(safe_unlink(path))
                        continue
                    screen_paths.append(path)
                except OSError:
                    stats["cleanup_errors"] += 1

            screen_paths.sort(
                key=lambda path: path.stat().st_mtime_ns if path.exists() else 0,
                reverse=True,
            )
            groups: list[dict[str, Any]] = []
            duplicate_screen_paths: set[Path] = set()
            duplicate_sidecars: set[Path] = set()

            for screen_path in screen_paths:
                try:
                    with Image.open(screen_path) as opened:
                        opened.load()
                        screen_image = opened.convert("RGB")
                        fingerprint = _fingerprint(screen_image)
                        width, height = screen_image.size
                except (OSError, ValueError):
                    stats["orphan_files_removed"] += int(safe_unlink(screen_path))
                    stats["orphan_files_removed"] += int(safe_unlink(screen_path.with_suffix(".json")))
                    continue

                sidecar = screen_path.with_suffix(".json")
                try:
                    if sidecar.is_symlink() or sidecar.resolve().parent != screens_root:
                        stats["orphan_files_removed"] += int(safe_unlink(sidecar))
                        metadata = {}
                    else:
                        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
                        if not isinstance(metadata, dict):
                            metadata = {}
                except (OSError, ValueError, TypeError, RuntimeError):
                    metadata = {}
                file_mtime = screen_path.stat().st_mtime
                metadata["instance_id"] = str(metadata.get("instance_id") or screen_path.stem)
                metadata["captured_at"] = str(
                    metadata.get("captured_at")
                    or datetime.fromtimestamp(file_mtime, timezone.utc).isoformat()
                )
                try:
                    captured_dt = datetime.fromisoformat(
                        metadata["captured_at"].replace("Z", "+00:00")
                    )
                    if captured_dt.tzinfo is None:
                        captured_dt = captured_dt.replace(tzinfo=timezone.utc)
                    captured_epoch = captured_dt.timestamp()
                except (TypeError, ValueError, OverflowError):
                    captured_epoch = file_mtime

                raw_ocr_labels = metadata.get("ocr_label_set")
                if not isinstance(raw_ocr_labels, list):
                    raw_ocr_labels = [
                        button.get("label", "")
                        for button in metadata.get("buttons", [])
                        if isinstance(button, dict)
                    ]
                ocr_label_set = tuple(sorted({
                    normalized for normalized in (
                        _normalized_button_label(label) for label in raw_ocr_labels
                    ) if normalized
                }))
                metadata["ocr_label_set"] = list(ocr_label_set)

                group = next(
                    (
                        item for item in groups
                        if _hamming_distance(fingerprint, item["fingerprint"])
                        <= SCREEN_DEDUP_HAMMING_DISTANCE
                        or (
                            ocr_label_set
                            and item["ocr_label_set"] == ocr_label_set
                            and abs(captured_epoch - item["captured_epoch"])
                            <= SCREEN_DEDUP_OCR_WINDOW_SECONDS
                        )
                    ),
                    None,
                )
                if group is None:
                    group = {
                        "path": screen_path,
                        "fingerprint": fingerprint,
                        "metadata": metadata,
                        "width": width,
                        "height": height,
                        "mtime_ns": screen_path.stat().st_mtime_ns,
                        "ocr_label_set": ocr_label_set,
                        "captured_epoch": captured_epoch,
                        "buttons": {},
                    }
                    groups.append(group)
                else:
                    duplicate_screen_paths.add(screen_path)
                    duplicate_sidecars.add(sidecar)
                    stats["duplicate_screens_removed"] += 1

                existing_buttons = metadata.get("buttons", [])
                if not isinstance(existing_buttons, list):
                    existing_buttons = []
                for button in existing_buttons:
                    if not isinstance(button, dict):
                        continue
                    label = str(button.get("label") or "").strip()
                    normalized = _normalized_button_label(label)
                    filename = str(button.get("file") or "")
                    if not normalized or not filename or Path(filename).name != filename:
                        continue
                    button_path = self.buttons_dir / filename
                    try:
                        if button_path.is_symlink() or button_path.resolve().parent != buttons_root:
                            stats["orphan_files_removed"] += int(safe_unlink(button_path))
                            continue
                    except (OSError, ValueError, RuntimeError):
                        stats["cleanup_errors"] += 1
                        continue
                    if not button_path.is_file():
                        continue
                    if normalized in group["buttons"]:
                        stats["duplicate_buttons_removed"] += 1
                        continue
                    cleaned_button = dict(button)
                    cleaned_button["label"] = label
                    cleaned_button["screen_bucket"] = group["fingerprint"]
                    group["buttons"][normalized] = cleaned_button

            # Merge button metadata first, then remove duplicate screen assets.
            for path in duplicate_screen_paths:
                safe_unlink(path)
            for path in duplicate_sidecars:
                safe_unlink(path)

            kept_groups: list[dict[str, Any]] = []
            kept_button_files: set[str] = set()
            used_bytes = 0
            button_count = 0
            groups.sort(key=lambda item: item["mtime_ns"], reverse=True)

            for group in groups:
                screen_path = group["path"]
                screen_file = screen_path.name
                screen_size = safe_file_size(screen_path)
                metadata = dict(group["metadata"])
                metadata.update({
                    "fingerprint": group["fingerprint"],
                    "screen_bucket": group["fingerprint"],
                    "screen_file": screen_file,
                    "width": group["width"],
                    "height": group["height"],
                    "button_count": 0,
                    "buttons": [],
                })
                base_sidecar_bytes = len(
                    json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8")
                )
                def button_confidence(pair: tuple[str, dict[str, Any]]) -> float:
                    try:
                        return float(pair[1].get("confidence", 0) or 0)
                    except (TypeError, ValueError):
                        return 0.0

                candidate_buttons = sorted(
                    group["buttons"].items(),
                    key=lambda pair: (
                        button_confidence(pair),
                        str(pair[1].get("file", "")),
                    ),
                    reverse=True,
                )
                if (
                    len(kept_groups) >= MAX_SCREEN_LAYOUTS
                    or used_bytes + screen_size + base_sidecar_bytes > MAX_HARVEST_LIBRARY_BYTES
                ):
                    stats["capped_screens_removed"] += 1
                    safe_unlink(screen_path)
                    safe_unlink(screen_path.with_suffix(".json"))
                    # Crops may be referenced by another retained layout; the
                    # final orphan sweep removes only files with no kept reference.
                    continue

                selected_buttons: list[dict[str, Any]] = []
                selected_button_bytes = 0
                for _normalized, button in candidate_buttons:
                    filename = str(button["file"])
                    button_path = self.buttons_dir / filename
                    crop_size = safe_file_size(button_path)
                    projected = dict(metadata)
                    projected["buttons"] = selected_buttons + [button]
                    projected["button_count"] = len(selected_buttons) + 1
                    projected_sidecar_bytes = len(
                        json.dumps(projected, ensure_ascii=False, indent=2).encode("utf-8")
                    )
                    if (
                        button_count >= MAX_BUTTON_TEMPLATES
                        or used_bytes + screen_size + selected_button_bytes + crop_size + projected_sidecar_bytes > MAX_HARVEST_LIBRARY_BYTES
                    ):
                        stats["capped_buttons_removed"] += 1
                        continue
                    selected_buttons.append(button)
                    kept_button_files.add(filename)
                    selected_button_bytes += crop_size
                    button_count += 1

                metadata.update({
                    "button_count": len(selected_buttons),
                    "buttons": selected_buttons,
                })
                sidecar = screen_path.with_suffix(".json")
                try:
                    sidecar.write_text(
                        json.dumps(metadata, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except OSError:
                    stats["cleanup_errors"] += 1

                kept_groups.append(group)
                used_bytes += screen_size + selected_button_bytes + safe_file_size(sidecar)
                self._known_screen_hashes.add(group["fingerprint"])
                if group["ocr_label_set"]:
                    previous_epoch = self._known_ocr_label_sets.get(group["ocr_label_set"])
                    self._known_ocr_label_sets[group["ocr_label_set"]] = max(
                        group["captured_epoch"],
                        previous_epoch if previous_epoch is not None else group["captured_epoch"],
                    )
                self._screen_buckets_by_file[screen_file] = group["fingerprint"]
                self._known_ocr_labels.update(group["ocr_label_set"])
                for button in selected_buttons:
                    normalized = _normalized_button_label(button.get("label", ""))
                    if normalized:
                        self._button_keys.add((normalized, group["fingerprint"]))

            kept_screen_files = {group["path"].name for group in kept_groups}
            for path in self.screens_dir.glob("*.png"):
                if path.name not in kept_screen_files:
                    stats["orphan_files_removed"] += int(safe_unlink(path))
                    stats["orphan_files_removed"] += int(safe_unlink(path.with_suffix(".json")))
            for path in self.screens_dir.glob("*.json"):
                if path.stem + ".png" not in kept_screen_files:
                    stats["orphan_files_removed"] += int(safe_unlink(path))

            for path in self.buttons_dir.glob("*.png"):
                if path.name not in kept_button_files:
                    if safe_unlink(path):
                        stats["orphan_files_removed"] += 1

            stats["screens_kept"] = len(kept_groups)
            stats["buttons_kept"] = len(kept_button_files)
            remaining = list(self.screens_dir.glob("*")) + list(self.buttons_dir.glob("*"))
            stats["bytes_after"] = sum(safe_file_size(path) for path in remaining)
            self._library_bytes = stats["bytes_after"]

        return stats

    @staticmethod
    def _quiet_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    @staticmethod
    def _serial(value: str | int) -> str:
        from .adb_transport import canonical_adb_serial
        raw = str(value).strip() if isinstance(value, str) else f"127.0.0.1:{int(value)}"
        return canonical_adb_serial(raw)

    def _adb_connect(self, adb_path: str, serial: str) -> None:
        try:
            run_hidden([adb_path, "connect", serial], capture_output=True,
                       text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _device_is_running(self, adb_path: str, adb_serial: str | int) -> bool:
        """Check adb devices -l for this instance's canonical serial/aliases."""
        from .adb_stability import canonical_serial_for, lookup_identity
        from .adb_transport import canonical_adb_serial
        serial = canonical_adb_serial(canonical_serial_for(adb_path, self._serial(adb_serial)))
        try:
            result = run_hidden(
                [adb_path, "devices", "-l"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=3, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if result.returncode != 0:
            return False
        identity = lookup_identity(adb_path, serial)
        accepted = set(identity.aliases) if identity else {serial}
        for line in (result.stdout or "").splitlines():
            fields = line.strip().split()
            if len(fields) >= 2 and fields[0] in accepted:
                if fields[1] == "device":
                    return True
                break
        # Canonical serial absent/offline: one reconnect, then recheck.
        self._adb_connect(adb_path, serial)
        try:
            result = run_hidden([adb_path, "devices", "-l"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=3, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return any(
            len(f := line.strip().split()) >= 2 and f[0] in accepted and f[1] == "device"
            for line in (result.stdout or "").splitlines())

    def _capture_png(self, adb_path: str, adb_serial: str | int) -> bytes:
        """Capture a raw PNG from the instance's canonical ADB serial.

        Reconnects with backoff on device-not-found/offline/server-version
        mismatch instead of failing the routine on the first transient.
        """
        from .adb_stability import (
            ADB_SERVER_VERSION_MISMATCH, RECONNECT_BACKOFF_SECONDS,
            RETRYABLE_CODES, canonical_serial_for, classify_adb_error,
        )
        from .adb_transport import canonical_adb_serial
        serial = canonical_adb_serial(canonical_serial_for(adb_path, self._serial(adb_serial)))
        server_restarted = False
        for attempt in range(3):
            try:
                return self._capture_png_once(adb_path, serial)
            except RuntimeError as exc:
                code = classify_adb_error(str(exc))
                if code not in RETRYABLE_CODES or attempt == 2:
                    if code and not str(exc).startswith(f"[{code}]"):
                        raise RuntimeError(f"[{code}] {exc}") from exc
                    raise
                from .adb_transport import reconnect_adb
                restart = (
                    code == ADB_SERVER_VERSION_MISMATCH and not server_restarted)
                server_restarted = server_restarted or restart
                reconnect_adb(adb_path, serial, code, restart_server=restart)
                time.sleep(RECONNECT_BACKOFF_SECONDS[attempt])
        raise RuntimeError("[adb_unreachable] ADB screen capture failed.")

    def _capture_png_once(self, adb_path: str, serial: str) -> bytes:
        try:
            from .adb_transport import ADBSocketClient
            with self._adb_clients_lock:
                client = self._adb_clients.get(serial)
                if client is None:
                    client = ADBSocketClient(adb_path=adb_path, timeout=15.0)
                    self._adb_clients[serial] = client
            try:
                # Use the ADB server socket first. Keep the established run_hidden
                # subprocess path as the compatibility fallback (and for callers
                # that mock or wrap the platform ADB launcher).
                output = client.execute(serial, "screencap -p", timeout=15)
                result = subprocess.CompletedProcess(
                    [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                    0, output, b"",
                )
            except (OSError, RuntimeError, ConnectionError, ValueError):
                result = run_hidden(
                    [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                    capture_output=True, timeout=15, check=False,
                )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("ADB screen capture timed out.") from exc
        except OSError as exc:
            raise RuntimeError("ADB could not capture this emulator screen.") from exc
        data = result.stdout or b""
        if result.returncode != 0 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            detail0 = (result.stderr or b"").decode("utf-8", errors="replace").lower()
            if any(m in detail0 for m in ("not found", "offline", "no devices",
                                          "doesn't match", "does not match")):
                self._adb_connect(adb_path, serial)
                result = run_hidden(
                    [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                    capture_output=True, timeout=15, check=False)
                data = result.stdout or b""
        if result.returncode != 0 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail[:300] or "ADB did not return a valid PNG screen.")
        return data

    @staticmethod
    def _tesseract_command() -> str | None:
        configured = os.environ.get("TESSERACT_CMD", "").strip()
        if configured and Path(configured).is_file():
            return configured
        discovered = shutil.which("tesseract.exe") or shutil.which("tesseract")
        if discovered:
            return discovered
        if sys.platform.startswith("linux"):
            linux_candidates = (Path("/usr/bin/tesseract"), Path("/usr/local/bin/tesseract"))
            linux_executable = next((str(path) for path in linux_candidates if path.is_file()), None)
            if linux_executable:
                return linux_executable
        roots = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path(r"C:\Program Files"),
            Path(r"C:\Program Files (x86)"),
        ]
        candidates = [root / "Tesseract-OCR" / "tesseract.exe" for root in roots]
        return next((str(path) for path in candidates if path.is_file()), None)

    def _ocr_scan(self, image: Image.Image, *, include_words: bool = False):
        def result(regions, full_text, status, words=None):
            if include_words:
                return regions, full_text, status, list(words or [])
            return regions, full_text, status

        # RapidOCR is primary when it returns usable words. Tesseract remains
        # the compatibility fallback when RapidOCR is missing, errors, or
        # produces an empty frame (common on stylized/low-contrast game labels).
        rapid_words = None
        try:
            from .ocr_second_pass import (
                empty_ocr_fallback_words, rapidocr_words_compat)
            rapid_words = rapidocr_words_compat(image)
            if not rapid_words:
                # P1 second pass: empty/failure must not suppress fallback.
                # Full-frame ROI upscale retry, then cropped bottom-HUD /
                # top strips (2026-12-25 empty-OCR HUD frame); if still
                # empty, fall through to Tesseract --psm 11 below.
                retry = empty_ocr_fallback_words(image)
                if retry:
                    rapid_words = retry
        except Exception as exc:
            logger.debug("RapidOCR failed; using Tesseract fallback: %s", str(exc)[:180])
            rapid_words = None
        if rapid_words:
            grouped_rapid: dict[int, list[dict[str, Any]]] = {}
            for word in rapid_words:
                grouped_rapid.setdefault(int(word["top"]) // 14, []).append(word)
            detections: list[dict[str, Any]] = []
            seen: set[tuple[str, int, int, int, int]] = set()
            def add_rapid(label, tokens):
                if not label or not tokens:
                    return
                left=min(x["left"] for x in tokens); top=min(x["top"] for x in tokens)
                right=max(x["left"]+x["width"] for x in tokens)
                bottom=max(x["top"]+x["height"] for x in tokens)
                confidence=sum(x["confidence"] for x in tokens)/len(tokens)
                key=(label,left,top,right-left,bottom-top)
                if key in seen or confidence < 35: return
                seen.add(key)
                detections.append({"label":label,"left":left,"top":top,
                    "width":right-left,"height":bottom-top,"confidence":round(confidence,1)})
            # Bounded fuzzy candidates for near-miss labels: >=78 confidence,
            # small edit distance, unique best, >=2 exact neighbour anchors
            # nearby, never spend/blocked (see ocr_second_pass). Raw OCR text
            # stays in rapid_words/full_text regardless.
            from .ocr_second_pass import fuzzy_label_candidate
            _exact_neighbours = [
                w for w in rapid_words if canonical_button_label(w["text"])
            ]
            def _fuzzy_label(word):
                if canonical_button_label(word["text"]):
                    return None
                hit = fuzzy_label_candidate(
                    word["text"], set(CLICKABLE_LABELS.values()), word=word,
                    image_size=image.size, confidence=word.get("confidence"),
                    neighbour_anchors=[w for w in _exact_neighbours if w is not word],
                    min_neighbours=2,
                )
                return hit["label"] if hit else None
            for group in grouped_rapid.values():
                group.sort(key=lambda x:x["left"])
                for word in group:
                    add_rapid(canonical_button_label(word["text"]) or _fuzzy_label(word),[word])
                add_rapid(canonical_button_label(" ".join(x["text"] for x in group)),group)
            full_text=" ".join(x["text"] for x in rapid_words)
            if detections:
                return result(detections,full_text,"available",rapid_words)
            # Words but zero canonical detections (Daily Quest 2026-12-25
            # OCR-empty/unknown): do NOT early-return; Tesseract below
            # gets its chance and results merge.
            rapid_fallback = (detections, full_text, rapid_words)

        rapid_fallback = locals().get("rapid_fallback")
        try:
            import pytesseract
            from pytesseract import Output
        except ImportError:
            if rapid_fallback:
                return result(rapid_fallback[0], rapid_fallback[1],
                              "available", rapid_fallback[2])
            return result([], "", "pytesseract_not_installed")

        command = self._tesseract_command()
        if command:
            pytesseract.pytesseract.tesseract_cmd = command
        else:
            return (result(rapid_fallback[0], rapid_fallback[1], "available", rapid_fallback[2])
                    if rapid_fallback else result([], "", "tesseract_executable_not_found"))

        try:
            # Ant Legion's stylized labels are small and low-contrast. OCR at 2x
            # on a grayscale, contrast-normalized, sharpened copy, then map every
            # returned box back to the original screenshot coordinate space.
            ocr_scale = 2
            ocr_image = image.convert("L").resize(
                (max(1, image.width * ocr_scale), max(1, image.height * ocr_scale)),
                Image.Resampling.LANCZOS,
            )
            ocr_image = ImageOps.autocontrast(ocr_image).filter(ImageFilter.SHARPEN)
            data = pytesseract.image_to_data(
                ocr_image,
                lang="eng",
                config="--psm 11",
                output_type=Output.DICT, timeout=10,
            )
        except Exception as exc:
            if rapid_fallback:
                return result(rapid_fallback[0], rapid_fallback[1],
                              "available", rapid_fallback[2])
            return result([], "", f"ocr_unavailable: {str(exc)[:180]}")

        words: list[dict[str, Any]] = []
        grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
        for index, raw_text in enumerate(data.get("text", [])):
            text = str(raw_text or "").strip()
            if not text:
                continue
            try:
                confidence = float(data.get("conf", [])[index])
                left = round(int(data.get("left", [])[index]) / ocr_scale)
                top = round(int(data.get("top", [])[index]) / ocr_scale)
                width = max(1, round(int(data.get("width", [])[index]) / ocr_scale))
                height = max(1, round(int(data.get("height", [])[index]) / ocr_scale))
            except (ValueError, TypeError, IndexError):
                continue
            if confidence < 0 or width < 2 or height < 2:
                continue
            item = {
                "text": text, "left": left, "top": top,
                "width": width, "height": height, "confidence": confidence,
            }
            words.append(item)
            try:
                key = (
                    int(data.get("block_num", [0])[index]),
                    int(data.get("par_num", [0])[index]),
                    int(data.get("line_num", [0])[index]),
                )
            except (ValueError, TypeError, IndexError):
                key = (0, 0, index)
            grouped.setdefault(key, []).append(item)

        detections: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int, int, int]] = set()

        def add_detection(label: str | None, tokens: list[dict[str, Any]]) -> None:
            if not label or not tokens:
                return
            left = min(item["left"] for item in tokens)
            top = min(item["top"] for item in tokens)
            right = max(item["left"] + item["width"] for item in tokens)
            bottom = max(item["top"] + item["height"] for item in tokens)
            confidence = sum(item["confidence"] for item in tokens) / len(tokens)
            key = (label, left, top, right-left, bottom-top)
            if key in seen or confidence < 35:
                return
            seen.add(key)
            detections.append({
                "label": label, "left": left, "top": top,
                "width": right-left, "height": bottom-top,
                "confidence": round(confidence, 1),
            })

        for group in grouped.values():
            group.sort(key=lambda item: item["left"])
            # Individual words preserve compact controls such as T1, Lv1 and X.
            for word in group:
                add_detection(canonical_button_label(word["text"]), [word])
            # Line phrases support labels split into several OCR words.
            phrase = " ".join(item["text"] for item in group)
            add_detection(canonical_button_label(phrase), group)

        full_text = " ".join(item["text"] for item in words)
        if rapid_fallback:
            seen_keys = {(d["label"], d["left"], d["top"]) for d in detections}
            for d in rapid_fallback[0]:
                if (d["label"], d["left"], d["top"]) not in seen_keys:
                    detections.append(d)
            full_text = (full_text + " " + rapid_fallback[1]).strip()
            words = words + list(rapid_fallback[2])
        return result(detections, full_text, "available", words)

    def _ocr_regions(self, image: Image.Image) -> tuple[list[dict[str, Any]], str]:
        regions, _full_text, status = self._ocr_scan(image)
        return regions, status

    def inspect_live_frame(self, instance_id: str, png_bytes: bytes) -> dict[str, Any]:
        """Decode a fresh screenshot and return OCR controls plus template confirmation scores."""
        from io import BytesIO
        from PIL import ImageChops, ImageOps, ImageStat

        try:
            with Image.open(BytesIO(png_bytes)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception as exc:
            raise RuntimeError("Captured screen image could not be decoded.") from exc

        _inspect_started = time.monotonic()
        fingerprint = frame_fingerprint(image)
        cache_key = f"{instance_id}|{fingerprint}" if fingerprint else ""
        cache_hit = False
        # OCR stays under the harvester lock as before (shared RapidOCR
        # singleton); the facade cache only skips the OCR pass itself.
        with self._lock:
            cached = self._perception_cache.get(cache_key) if cache_key else None
            if cached is not None:
                cache_hit = True
                # Copy isolation: callers mutate regions (template_score,
                # calibrated_confidence); cached payloads must stay clean.
                regions = [dict(item) for item in cached.sources.get("regions_data") or []]
                raw_regions = [dict(item) for item in cached.sources.get("raw_regions") or []]
                full_text = cached.text
                ocr_status = "frame_hash_cache"
            else:
                regions, full_text, ocr_status, raw_regions = self._ocr_scan(image, include_words=True)
                if not regions:
                    template_regions = self._template_fallback_regions(image)
                    if template_regions:
                        regions = template_regions
                        full_text = " ".join(r["label"] for r in regions)
                        ocr_status = f"{ocr_status}+template_fallback"
                # Never cache an empty OCR result: a transient empty frame
                # must not be served again as scene=unknown.
                if cache_key and (regions or full_text.strip()):
                    self._perception_cache.put(cache_key, PerceptionResult(
                        scene="unknown", confidence=0.0, text=full_text,
                        fingerprint=fingerprint,
                        sources={
                            "ocr_status": ocr_status,
                            "regions_data": [dict(item) for item in regions],
                            "raw_regions": [dict(item) for item in raw_regions],
                        },
                    ))
        # Template scoring is per-region independent (read-only image +
        # template files); run it concurrently instead of serially
        # multiplying 20-template multiscale matches by region count.
        # Results are assigned in region order; scores are unchanged.
        def _score(region):
            try:
                return self._template_score(
                    instance_id, image, region, fingerprint=fingerprint)
            except TypeError:
                # Tolerate older/stubbed scorers without the cache key.
                return self._template_score(instance_id, image, region)
        # Template-first where it matters, skipped where it cannot change
        # a decision: a high-confidence OCR region whose label is not a
        # canonical actionable control never gates a tap (tap targets are
        # canonical labels or low-confidence regions needing template
        # corroboration). Scoring those burned up to 20 multiscale
        # matches per region per frame for a signal nothing consumed.
        _canonical = {str(v).casefold() for v in CLICKABLE_LABELS.values()}
        def _needs_template(region):
            try:
                confidence = float(region.get("confidence") or 0)
            except (TypeError, ValueError):
                confidence = 0.0
            label = str(region.get("label") or "").casefold()
            return confidence < 90.0 or label in _canonical
        _scored = [r for r in regions if _needs_template(r)]
        _template_started = time.monotonic()
        if len(_scored) > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(_scored))) as pool:
                scores = list(pool.map(_score, _scored))
            for region, score in zip(_scored, scores):
                region["template_score"] = score
        elif _scored:
            _scored[0]["template_score"] = _score(_scored[0])
        _template_ms = int((time.monotonic() - _template_started) * 1000)
        return {
            "image": image,
            "regions": regions,
            "raw_regions": raw_regions[:500],
            "text": full_text,
            "ocr_status": ocr_status,
            "fingerprint": _fingerprint(image),
            "perception": {
                "cache_hit": cache_hit,
                "fingerprint": fingerprint,
                "ocr_cache": "perception",
                "cache_stats": self._perception_cache.stats,
                "timing_ms": {
                    "inspect_total": int((time.monotonic() - _inspect_started) * 1000),
                    "template_scoring": _template_ms,
                    "template_regions_scored": len(_scored),
                    "template_regions_skipped": len(regions) - len(_scored),
                    "ocr_cache_hit": bool(cache_hit),
                },
            },
        }

    def invalidate_perception_cache(self, instance_id: str | None = None) -> None:
        """Executor tap boundary: drop cached OCR for one slot (or all)."""
        cache = getattr(self, "_perception_cache", None)
        if cache is None:
            return
        if instance_id is None:
            cache.invalidate()
        else:
            cache.invalidate_prefix(f"{instance_id}|")

    _TEMPLATE_FALLBACK_LABELS = ("Quests", "More", "Alliance", "Bag",
                                 "Mail", "Cancel", "Daily Quest", "Queen")

    def _template_fallback_regions(self, image: Image.Image) -> list[dict[str, Any]]:
        """OCR returned nothing: search harvested button templates in-frame.

        Strong match only (>=0.85); geometry comes from the match, never
        a blind coordinate. No cv2 / no templates -> no regions.
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return []
        try:
            gray = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        except Exception:
            return []
        found: list[dict[str, Any]] = []
        for label in self._TEMPLATE_FALLBACK_LABELS:
            slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
            best = None
            for path in self._template_paths(slug)[-10:]:
                try:
                    template = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
                except Exception:
                    continue
                if template is None:
                    continue
                for scale in (0.8, 0.9, 1.0, 1.1, 1.25):
                    tw = max(8, round(template.shape[1] * scale))
                    th = max(8, round(template.shape[0] * scale))
                    if tw >= gray.shape[1] or th >= gray.shape[0]:
                        continue
                    resized = cv2.resize(template, (tw, th),
                                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
                    scores = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
                    _, score, _, loc = cv2.minMaxLoc(scores)
                    if score >= 0.85 and (best is None or score > best[0]):
                        best = (float(score), int(loc[0]), int(loc[1]), tw, th)
            if best:
                score, left, top, tw, th = best
                found.append({"label": label, "left": left, "top": top,
                              "width": tw, "height": th,
                              "confidence": round(score * 100, 1),
                              "template_score": round(score, 4),
                              "source": "template_fallback"})
        return found

    def _template_paths(self, label_slug: str) -> list[Path]:
        """Template files for a label, listing cached by directory mtime.

        Previously every region of every frame globbed the buttons
        directory from disk.  A harvested/removed template changes the
        directory mtime and invalidates the listing.
        """
        try:
            stamp = self.buttons_dir.stat().st_mtime_ns
        except OSError:
            stamp = -1
        with self._template_cache_lock:
            cached = getattr(self, "_template_listing_cache", None)
            if cached is None or cached[0] != stamp:
                try:
                    names = sorted(
                        item.name for item in self.buttons_dir.iterdir()
                        if item.name.endswith(".png"))
                except OSError:
                    names = []
                self._template_listing_cache = (stamp, names)
            else:
                names = cached[1]
        suffix = f"_{label_slug}_"
        return [self.buttons_dir / name for name in names if suffix in name]

    def _template_score(self, instance_id: str, image: Image.Image, region: dict[str, Any],
                        fingerprint: str = "") -> float | None:
        """Score harvested OCR crops with Vision 4.0 CLAHE edge pyramids."""
        label = str(region.get("label") or "")
        label_slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
        # Screen buckets are global, so templates must be reusable across emulator slots.
        templates = self._template_paths(label_slug)
        if not templates:
            return None
        # Same frame fingerprint + same box + same template set =>
        # identical deterministic score; polling a static screen must
        # not re-run up to 20 multiscale matches per region per poll.
        cache_key = None
        if fingerprint:
            cache_key = (
                fingerprint, label_slug,
                int(region.get("left") or 0), int(region.get("top") or 0),
                int(region.get("width") or 0), int(region.get("height") or 0),
                tuple(path.name for path in templates[-20:]),
            )
            with self._template_cache_lock:
                hit = self._template_score_cache.get(cache_key)
            if hit is not None:
                score, meta = hit
                region.update(meta)
                return score
        from .vision_intelligence_v4 import multi_scale_pyramid_match
        best = {"score": 0.0, "scale": None, "method": "Template", "path": None}
        for path in templates[-20:]:
            result = multi_scale_pyramid_match(image, region, path)
            if float(result.get("score") or 0) > float(best["score"]):
                best = {**result, "path": path.name}
        meta = {}
        if best.get("path"):
            meta = {"template_file": str(best["path"]),
                    "template_scale": best.get("scale"),
                    "template_method": "CLAHE edge pyramid"}
            region.update(meta)
        score = round(float(best["score"]), 4) if templates else None
        if cache_key is not None and score is not None:
            with self._template_cache_lock:
                if len(self._template_score_cache) >= 1024:
                    self._template_score_cache.pop(
                        next(iter(self._template_score_cache)), None)
                self._template_score_cache[cache_key] = (score, dict(meta))
        return score

    def _frame_owner(self, instance_id: str, source: str):
        """Worker whose honest counters a frame belongs to, if it is running."""
        if source == "explore":
            return self._explorers.get(instance_id)
        return self._workers.get(instance_id)

    def _note_duplicate_frame(
        self, instance_id: str, source: str, scene: str | None = None,
    ) -> None:
        with self._lock:
            owner = self._frame_owner(instance_id, source)
            if owner is not None:
                owner.frames_captured += 1
                owner.duplicates_skipped += 1
                if scene:
                    owner.current_scene = scene

    @staticmethod
    def _scene_label(image: Image.Image, regions: list[dict[str, Any]]) -> str | None:
        try:
            from .vision_intelligence_v4 import classify_semantic_scene

            scene = str(classify_semantic_scene(image, regions).get("scene") or "")
            return scene or None
        except Exception:
            return None

    def _process_frame(
        self,
        instance_id: str,
        png_bytes: bytes,
        regions_override: list[dict[str, Any]] | None = None,
        ocr_status_override: str | None = None,
        force_ocr: bool = False,
        source: str = "capture",
    ) -> dict[str, Any] | None:
        """Save a frame only when it teaches something new.

        ``force_ocr`` means "OCR this frame even if the layout looks known"
        (a new button label may have appeared on a familiar screen). It must
        never mean "save the same screen again": a known layout whose OCR
        labels are all already learned is a duplicate and is skipped, so
        Auto-Capture cannot flood the library with the same HUD every
        interval while a routine or Auto-Explore is active.
        """
        from io import BytesIO

        try:
            with Image.open(BytesIO(png_bytes)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception as exc:
            raise RuntimeError("Captured screen image could not be decoded.") from exc

        fingerprint = _fingerprint(image)
        with self._lock:
            known_layout = any(
                _hamming_distance(fingerprint, known) <= SCREEN_DEDUP_HAMMING_DISTANCE
                for known in self._known_screen_hashes
            )
        if known_layout and not force_ocr and regions_override is None:
            self._note_duplicate_frame(instance_id, source)
            return None

        if regions_override is None:
            regions, ocr_status = self._ocr_regions(image)
        else:
            regions = regions_override
            ocr_status = ocr_status_override or "available"
        ocr_label_set = tuple(sorted({
            normalized for normalized in (
                _normalized_button_label(region.get("label", ""))
                for region in regions
            ) if normalized
        }))
        scene = self._scene_label(image, regions)
        captured_epoch = time.time()
        with self._lock:
            expired_labels = [
                labels for labels, previous_epoch in self._known_ocr_label_sets.items()
                if captured_epoch < previous_epoch
                or captured_epoch - previous_epoch > SCREEN_DEDUP_OCR_WINDOW_SECONDS
            ]
            for labels in expired_labels:
                self._known_ocr_label_sets.pop(labels, None)
            known_layout = any(
                _hamming_distance(fingerprint, known) <= SCREEN_DEDUP_HAMMING_DISTANCE
                for known in self._known_screen_hashes
            )
            # The dedupe that force_ocr used to bypass: same layout and no
            # OCR label we have not already learned = duplicate, forever,
            # not just inside the 20-second label-set window.
            if known_layout and set(ocr_label_set) <= self._known_ocr_labels:
                duplicate = True
            else:
                previous_epoch = (
                    self._known_ocr_label_sets.get(ocr_label_set)
                    if ocr_label_set else None
                )
                duplicate = bool(
                    previous_epoch is not None
                    and 0 <= captured_epoch - previous_epoch
                    <= SCREEN_DEDUP_OCR_WINDOW_SECONDS
                )
            if duplicate:
                owner = self._frame_owner(instance_id, source)
                if owner is not None:
                    owner.frames_captured += 1
                    owner.duplicates_skipped += 1
                    if scene:
                        owner.current_scene = scene
                return None
            self._known_screen_hashes.add(fingerprint)
            self._known_ocr_labels.update(ocr_label_set)
            if ocr_label_set:
                self._known_ocr_label_sets[ocr_label_set] = captured_epoch

        captured_at = datetime.now(timezone.utc).isoformat()
        stamp = _stamp()
        safe_instance = re.sub(r"[^a-zA-Z0-9_-]", "_", instance_id)[:48] or "instance"
        screen_name = f"{safe_instance}_{stamp}_{fingerprint[:12]}.png"
        screen_path = self.screens_dir / screen_name
        try:
            with screen_path.open("xb") as image_file:
                image.save(image_file, format="PNG", optimize=True)
        except Exception:
            with self._lock:
                self._known_screen_hashes.discard(fingerprint)
                if ocr_label_set and self._known_ocr_label_sets.get(ocr_label_set) == captured_epoch:
                    self._known_ocr_label_sets.pop(ocr_label_set, None)
            raise

        button_records: list[dict[str, Any]] = []
        button_bytes_added = 0
        for region in regions:
            pad_x = max(8, int(region["width"] * 0.22))
            pad_y = max(8, int(region["height"] * 0.35))
            left = max(0, int(region["left"]) - pad_x)
            top = max(0, int(region["top"]) - pad_y)
            right = min(image.width, int(region["left"]) + int(region["width"]) + pad_x)
            bottom = min(image.height, int(region["top"]) + int(region["height"]) + pad_y)
            if right <= left or bottom <= top:
                continue
            crop = image.crop((left, top, right, bottom))
            buffer = BytesIO()
            crop.save(buffer, format="PNG", optimize=True)
            crop_bytes = buffer.getvalue()
            crop_hash = hashlib.sha256(crop_bytes).hexdigest()
            normalized_label = _normalized_button_label(region.get("label", ""))
            if not normalized_label:
                continue
            button_key = (normalized_label, fingerprint)
            with self._lock:
                if button_key in self._button_keys:
                    continue
                self._button_keys.add(button_key)
            label_slug = re.sub(r"[^a-z0-9]+", "_", str(region["label"]).casefold()).strip("_")
            button_name = f"screen_{label_slug}_{fingerprint[:12]}.png"
            button_path = self.buttons_dir / button_name
            try:
                if not button_path.exists():
                    button_path.write_bytes(crop_bytes)
                    button_bytes_added += len(crop_bytes)
            except Exception:
                with self._lock:
                    self._button_keys.discard(button_key)
                raise
            button_records.append({
                "label": region["label"],
                "file": button_name,
                "fingerprint": crop_hash,
                "screen_bucket": fingerprint,
                "confidence": region["confidence"],
                "bounds": {"left": left, "top": top, "width": right-left, "height": bottom-top},
            })

        metadata = {
            "instance_id": instance_id,
            "captured_at": captured_at,
            "fingerprint": fingerprint,
            "screen_bucket": fingerprint,
            "screen_file": screen_name,
            "ocr_label_set": list(ocr_label_set),
            "width": image.width,
            "height": image.height,
            "ocr_status": ocr_status,
            "scene": scene,
            "button_count": len(button_records),
            "buttons": button_records,
        }
        sidecar = screen_path.with_suffix(".json")
        sidecar.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        with self._lock:
            self._screen_buckets_by_file[screen_name] = fingerprint
            self._library_bytes += safe_file_size(screen_path) + safe_file_size(sidecar) + button_bytes_added
            owner = self._frame_owner(instance_id, source)
            if owner is not None:
                owner.frames_captured += 1
                if scene:
                    owner.current_scene = scene
            worker = self._workers.get(instance_id) if source == "capture" else None
            if worker is not None:
                worker.last_fingerprint = fingerprint
                worker.screens_harvested += 1
                worker.buttons_harvested += len(button_records)
                worker.last_capture_at = captured_at
                worker.ocr_status = ocr_status
            enforce_caps = (
                len(self._known_screen_hashes) > MAX_SCREEN_LAYOUTS
                or len(self._button_keys) > MAX_BUTTON_TEMPLATES
                or self._library_bytes > MAX_HARVEST_LIBRARY_BYTES
            )
        if enforce_caps:
            self.cleanup_library()
        return metadata

    def _run(self, worker: _Worker) -> None:
        worker.state = "running"
        record_execution_log(
            worker.instance_id,
            "Auto-Capture & Learn",
            "INFO",
            f"Automatic ADB screen harvesting started at {worker.interval_seconds:g}s intervals.",
        )
        try:
            while not worker.stop_event.is_set():
                serial = worker.adb_serial or worker.adb_port
                # Routine execution owns this slot's ADB/screenshot/OCR lane.
                # Pause before screencap so Auto-Capture cannot contend with Run Now / Go Dailies.
                active_task = False
                try:
                    from .database import connect
                    with connect() as db:
                        active_task = bool(db.execute(
                            "SELECT 1 FROM automation_tasks WHERE instance_id=? "
                            "AND status IN ('claimed','running') LIMIT 1",
                            (worker.instance_id,),
                        ).fetchone())
                except Exception:
                    # Unknown routine ownership is not permission to compete for ADB.
                    active_task = True
                if active_task:
                    if worker.state != "paused":
                        worker.state = "paused"
                        worker.last_error = "Paused while an active routine owns this slot."
                        record_execution_log(
                            worker.instance_id, "Auto-Capture & Learn", "INFO",
                            "Background harvesting paused while the slot is executing a routine.",
                        )
                    worker.stop_event.wait(min(0.5, worker.interval_seconds))
                    continue
                if not self._device_is_running(worker.adb_path, serial):
                    if worker.state != "paused":
                        worker.state = "paused"
                        worker.last_error = "Waiting for a RUNNING LDPlayer emulator."
                        record_execution_log(
                            worker.instance_id, "Auto-Capture & Learn", "INFO",
                            "Capture paused because no emulator is RUNNING; it will resume automatically.",
                        )
                    worker.stop_event.wait(worker.interval_seconds)
                    continue
                if worker.state == "paused":
                    worker.state = "running"
                    worker.last_error = None
                    record_execution_log(
                        worker.instance_id, "Auto-Capture & Learn", "INFO",
                        "Capture resumed because the LDPlayer emulator is RUNNING.",
                    )
                try:
                    png = self._capture_png(worker.adb_path, serial)
                    # Stop pressed while the screencap was in flight: do not
                    # OCR or save another frame, exit the loop promptly.
                    if worker.stop_event.is_set():
                        break
                    frame_sha = hashlib.sha256(png).hexdigest()
                    if frame_sha == worker.last_frame_sha256:
                        # Byte-identical frame: a duplicate, counted, never
                        # decoded, OCR'd, or stored again.
                        worker.frames_captured += 1
                        worker.duplicates_skipped += 1
                        worker.last_error = None
                        worker.stop_event.wait(worker.interval_seconds)
                        continue
                    worker.last_frame_sha256 = frame_sha
                    from io import BytesIO
                    with Image.open(BytesIO(png)) as opened:
                        opened.load()
                        live_image=opened.convert("RGB")
                    fingerprint=_fingerprint(live_image)
                    previous=worker.last_seen_fingerprint
                    shifted=(previous is None or _hamming_distance(fingerprint,previous)>OCR_TRIGGER_HAMMING_DISTANCE)
                    active_task=False
                    try:
                        from .database import connect
                        with connect() as db:
                            active_task=bool(db.execute("SELECT id FROM automation_tasks WHERE instance_id=? AND status IN ('claimed','running') LIMIT 1",(worker.instance_id,)).fetchone())
                    except Exception:
                        active_task=False
                    explorer=self._explorers.get(worker.instance_id)
                    active_explore=bool(
                        explorer and explorer.thread and explorer.thread.is_alive()
                        and not explorer.stop_event.is_set()
                    )
                    worker.last_seen_fingerprint=fingerprint
                    if shifted or active_task or active_explore:
                        # force_ocr only forces the OCR look for new labels;
                        # _process_frame still dedupes a known layout with
                        # no new labels instead of saving the same HUD.
                        result=self._process_frame(worker.instance_id,png,force_ocr=True)
                    else:
                        worker.frames_captured += 1
                        worker.duplicates_skipped += 1
                        result=None
                    if result:
                        record_execution_log(
                            worker.instance_id,
                            "Auto-Capture & Learn",
                            "SUCCESS",
                            f"Saved changed screen {result['fingerprint'][:12]} and {result['button_count']} OCR button template(s).",
                        )
                    worker.last_error = None
                except Exception as exc:
                    worker.last_error = str(exc)[:300]
                    record_execution_log(
                        worker.instance_id,
                        "Auto-Capture & Learn",
                        "WARN",
                        f"Screen harvesting retry: {worker.last_error}",
                    )
                worker.stop_event.wait(worker.interval_seconds)
        finally:
            worker.state = "stopped"
            record_execution_log(
                worker.instance_id,
                "Auto-Capture & Learn",
                "INFO",
                "Automatic screen harvesting stopped.",
            )

    def start(
        self,
        instance_id: str,
        console_path: str,
        emulator_index: int,
        adb_port: int | None,
        interval_seconds: float = 2.0,
    ) -> dict[str, Any]:
        interval = float(interval_seconds)
        if not 1.0 <= interval <= 15.0:
            raise ValueError("Harvester interval must be between 1 and 15 seconds.")
        adb_path = find_adb_for_console(console_path)
        serial = resolve_ldplayer_adb_serial(
            console_path, int(emulator_index), adb_path=adb_path
        )
        port = _adb_port_from_serial(serial)
        if port is None:
            raise RuntimeError("Resolved LDPlayer ADB serial has no compatible host port.")
        with self._lock:
            existing = self._workers.get(instance_id)
            stopping_thread = None
            if existing and existing.thread and existing.thread.is_alive():
                if not existing.stop_event.is_set():
                    return self.status(instance_id)
                stopping_thread = existing.thread
        if stopping_thread is not None:
            # A previous Stop is still unwinding an in-flight capture/OCR.
            # Wait for it instead of reporting a dead-looking "active" worker
            # or running two capture loops on one slot.
            stopping_thread.join(timeout=5.0)
            if stopping_thread.is_alive():
                return self.status(instance_id)
        with self._lock:
            existing = self._workers.get(instance_id)
            if (
                existing and existing.thread and existing.thread.is_alive()
                and not existing.stop_event.is_set()
            ):
                return self.status(instance_id)
            worker = _Worker(
                instance_id=instance_id,
                adb_path=adb_path,
                adb_port=port,
                interval_seconds=interval,
                adb_serial=serial,
            )
            thread = threading.Thread(
                target=self._run,
                args=(worker,),
                name=f"monkey-harvest-{instance_id[:8]}",
                daemon=True,
            )
            worker.thread = thread
            self._workers[instance_id] = worker
            thread.start()
        return self.status(instance_id)

    def stop(self, instance_id: str) -> dict[str, Any]:
        """Stop Auto-Capture promptly and report the honest resulting state.

        The interval wait is interruptible and the loop re-checks the stop
        event after every screencap, so the only delay is one in-flight
        capture/OCR. If that outlasts the join, state stays "stopping"
        (never a fake "stopped" while the thread is still alive).
        """
        with self._lock:
            worker = self._workers.get(instance_id)
            if worker is None:
                return {"instance_id": instance_id, "active": False, "state": "stopped"}
            worker.stop_event.set()
            if worker.thread and worker.thread.is_alive():
                worker.state = "stopping"
            thread = worker.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        return self.status(instance_id)

    def stop_exploration(self, instance_id: str) -> dict[str, Any]:
        """Stop Auto-Explore: no further taps, captures, or targets."""
        with self._lock:
            worker = self._explorers.get(instance_id)
            if worker is None:
                return {
                    "instance_id": instance_id, "active": False, "state": "idle",
                    "targets_total": len(EXPLORE_TARGETS), "targets_visited": 0,
                    "targets_skipped": 0, "screens_saved": 0, "buttons_saved": 0,
                }
            worker.stop_event.set()
            if worker.thread and worker.thread.is_alive():
                worker.state = "stopping"
            thread = worker.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        return self.explore_status(instance_id)

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            for worker in workers:
                worker.stop_event.set()
            explorers = list(self._explorers.values())
            for explorer in explorers:
                explorer.stop_event.set()
        for worker in workers:
            if worker.thread and worker.thread is not threading.current_thread():
                worker.thread.join(timeout=1.0)
        for explorer in explorers:
            if explorer.thread and explorer.thread is not threading.current_thread():
                explorer.thread.join(timeout=1.0)

    @staticmethod
    def _send_adb_input(adb_path: str, serial: str, *arguments: str) -> None:
        # Central transport: canonical serial, identity guard before input,
        # reconnect/retry on not-found/offline/version mismatch.
        from .adb_transport import run_adb_command
        try:
            result = run_adb_command(
                adb_path, serial, ["shell", "input", *arguments], timeout=8)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("ADB input command failed during menu exploration.") from exc
        if result.returncode != 0:
            raw = result.stderr or result.stdout or b""
            detail = (
                raw.decode("utf-8", "replace") if isinstance(raw, bytes)
                else str(raw)
            ).strip()[:240]
            raise RuntimeError(detail or "ADB rejected a menu exploration input command.")

    @staticmethod
    def _safe_target_region(image: Image.Image, regions: list[dict[str, Any]], target: str) -> dict[str, Any] | None:
        if target not in EXPLORE_TARGETS and target not in COLONY_DRAWER_TARGETS:return None
        return safe_ocr_region(image.width,image.height,regions,(target,))

    def _tap_explore_target(self, adb_path: str, serial: str, image: Image.Image,
                            regions: list[dict[str, Any]], target: str) -> bool:
        """Tap a building Go control with V4 interior geometry and scene prediction."""
        from io import BytesIO
        from .vision_intelligence_v4 import classify_semantic_scene, vision_intelligence_v4
        region = (
            building_go_region(image.width, image.height, regions, target)
            if target in BUILDING_EXPLORATION_TARGETS
            else self._safe_target_region(image, regions, target)
        )
        if region is None or has_local_spend_hazard(image.width, image.height, regions, region):
            return False
        source_scene = classify_semantic_scene(image, regions)["scene"]
        expected = vision_intelligence_v4.expected_scene_for_action(
            target, source_scene, explicit="same_scene",
        )
        safe = vision_intelligence_v4.safe_tap_point(
            region, image.width, image.height, regions,
            edge_inset=0.20, safety_buffer=30.0,
        )
        if not safe.get("safe"):
            return False
        x, y = int(safe["x"]), int(safe["y"])
        vision_intelligence_v4.record_planned_transition(
            "auto-explore:" + str(serial), target, source_scene, expected,
        )
        self._send_adb_input(adb_path, serial, "tap", str(x), str(y))
        time.sleep(0.45)
        try:
            raw = self._capture_png(adb_path, serial)
            with Image.open(BytesIO(raw)) as opened:
                opened.load()
                after_image = opened.convert("RGB")
        except Exception as exc:
            logger.warning(
                "Auto-Explore stopped after %s because the post-tap frame could not be verified: %s",
                target, type(exc).__name__,
            )
            return False
        after_regions, after_text, _status = self._ocr_scan(after_image)
        after_scene = vision_intelligence_v4.classify(
            "auto-explore:" + str(serial), after_image, after_regions, after_text,
        )
        verification = vision_intelligence_v4.verify_transition(
            expected, str(after_scene.get("scene") or "unknown"),
            source_scene, float(after_scene.get("confidence") or 0),
        )
        return not verification.get("unexpected") and not verification.get("interruption")

    def _tap_exploration_region(
        self,
        worker: _ExplorationWorker,
        image: Image.Image,
        regions: list[dict[str, Any]],
        label: str,
        *,
        require_red_dot: bool = False,
        require_transition: bool = True,
    ) -> bool:
        self._check_explore_stop(worker)
        if is_monetization_blocked(label):
            return False
        if label in BUILDING_EXPLORATION_TARGETS:
            region = building_go_region(image.width, image.height, regions, label)
        else:
            region = self._safe_target_region(image, regions, label)
        if region is None or has_local_spend_hazard(
            image.width, image.height, regions, region,
        ):
            return False
        if require_red_dot and not has_red_notification_badge(image, region):
            return False
        from .vision_intelligence_v4 import classify_semantic_scene, vision_intelligence_v4
        source_scene = classify_semantic_scene(image, regions)["scene"]
        explicit = "same_scene" if label in BUILDING_EXPLORATION_TARGETS else None
        expected_scene = vision_intelligence_v4.expected_scene_for_action(
            label, source_scene, explicit=explicit,
        )
        safe = vision_intelligence_v4.safe_tap_point(
            region, image.width, image.height, regions,
            edge_inset=0.20, safety_buffer=30.0,
        )
        if not safe.get("safe"):
            return False
        before = _fingerprint(image)
        x, y = int(safe["x"]), int(safe["y"])
        vision_intelligence_v4.record_planned_transition(
            worker.instance_id, label, source_scene, expected_scene,
        )
        self._send_adb_input(
            worker.adb_path, worker.adb_serial, "tap", str(x), str(y),
        )
        time.sleep(.7)
        after_image, after_regions, _saved = self._capture_exploration_frame(worker)
        after_scene = classify_semantic_scene(after_image, after_regions)
        transition = vision_intelligence_v4.verify_transition(
            expected_scene, str(after_scene.get("scene") or "unknown"),
            source_scene, float(after_scene.get("confidence") or 0),
        )
        if transition.get("interruption") or (
            transition.get("unexpected")
            and (require_transition or not transition.get("uncertain"))
        ):
            message = (
                f"Auto-Explore stopped after {label}: expected {expected_scene}, "
                f"observed {after_scene.get('scene')}; no further tap was issued."
            )
            try:
                record_execution_log(
                    worker.instance_id, "Vision Intelligence 4.0", "WARN", message,
                )
            except Exception as exc:
                logger.warning(
                    "Could not persist Vision Intelligence 4.0 stop record: %s",
                    type(exc).__name__,
                )
            return False
        changed = _fingerprint(after_image) != before
        return (changed or not require_transition)

    def _navigate_exploration_path(
        self,
        worker: _ExplorationWorker,
        target: str,
    ) -> bool:
        path = EXPLORATION_PATHS.get(target, (target,))
        if target in EVENT_CENTER_NAMES:
            for label in ("More", "Event Center"):
                image, regions, _saved = self._capture_exploration_frame(worker)
                if not self._tap_exploration_region(worker, image, regions, label):
                    return False
            for tab in EVENT_CENTER_TABS:
                image, regions, _saved = self._capture_exploration_frame(worker)
                tab_region = self._safe_target_region(image, regions, tab)
                if tab_region is None or not has_red_notification_badge(image, tab_region):
                    continue
                if not self._tap_exploration_region(
                    worker, image, regions, tab, require_red_dot=True,
                    require_transition=False,
                ):
                    continue
                image, regions, _saved = self._capture_exploration_frame(worker)
                event_region = self._safe_target_region(image, regions, target)
                if event_region is not None and self._tap_exploration_region(
                    worker, image, regions, target,
                ):
                    self._capture_exploration_frame(worker)
                    return True
            return False
        if not path:
            return False
        for label in path:
            image, regions, _saved = self._capture_exploration_frame(worker)
            if has_centered_monetization_modal(image.width, image.height, regions):
                return False
            if label in BUILDING_EXPLORATION_TARGETS:
                if not building_drawer_visible(image.width, image.height, regions):
                    if not self._open_building_drawer(worker):
                        return False
                    image, regions, _saved = self._capture_exploration_frame(worker)
                if not self._tap_exploration_region(worker, image, regions, label):
                    return False
                continue
            gated = (
                label in EVENT_CENTER_TABS
                or label in EVENT_CENTER_NAMES
                or label == "Gift Level"
            )
            if not self._tap_exploration_region(
                worker, image, regions, label, require_red_dot=gated,
            ):
                return False
        self._capture_exploration_frame(worker)
        return True

    def _open_building_drawer(self,worker:_ExplorationWorker)->bool:
        image,regions,_saved=self._capture_exploration_frame(worker)
        if building_drawer_visible(image.width,image.height,regions):return True
        opener=building_drawer_opener_region(image.width,image.height,regions)
        if opener is None:opener=building_go_region(image.width,image.height,regions,"Queen")
        if opener is None:return False
        anchor=normalized_anchor(opener,image.width,image.height)
        if anchor is None:return False
        x,y=anchor_to_pixel(anchor,image.width,image.height)
        self._send_adb_input(worker.adb_path,worker.adb_serial,"tap",str(x),str(y));time.sleep(.7)
        image,regions,_saved=self._capture_exploration_frame(worker)
        return building_drawer_visible(image.width,image.height,regions)

    def _return_to_colony(self, worker: _ExplorationWorker) -> bool:
        for _ in range(5):
            image, regions, _saved = self._capture_exploration_frame(worker)
            if has_centered_monetization_modal(image.width, image.height, regions):
                return False
            if (
                any(str(item.get("label") or "") in {"Specialized Ant", "Quests", "More"}
                    for item in regions)
                and not any(str(item.get("label") or "") in ALLIANCE_HUB_TARGETS
                            for item in regions)
                and not any(str(item.get("label") or "") in EVENT_CENTER_TABS
                            for item in regions)
            ):
                return True
            region = safe_ocr_region(image.width, image.height, regions, RETURN_LABELS)
            if region is None:
                return False
            anchor = normalized_anchor(region, image.width, image.height)
            if anchor is None:
                return False
            x, y = anchor_to_pixel(anchor, image.width, image.height)
            self._send_adb_input(worker.adb_path, worker.adb_serial, "tap", str(x), str(y))
            time.sleep(.45)
        return False

    def _safe_exploration_swipe(
        self,
        adb_path: str,
        serial: str,
        image: Image.Image,
        regions: list[dict[str, Any]],
    ) -> bool:
        """Scroll only a central content lane that is clear of paid-action OCR regions."""
        center_x = image.width // 2
        start_y = int(image.height * 0.76)
        end_y = int(image.height * 0.38)
        lane_left, lane_right = center_x - 18, center_x + 18
        for hazard in regions:
            if str(hazard.get("label") or "") not in UNSAFE_EXPLORATION_LABELS:
                continue
            h_left = int(hazard.get("left", 0)) - 12
            h_right = int(hazard.get("left", 0)) + int(hazard.get("width", 0)) + 12
            h_top = int(hazard.get("top", 0)) - 12
            h_bottom = int(hazard.get("top", 0)) + int(hazard.get("height", 0)) + 12
            if lane_left < h_right and lane_right > h_left and end_y < h_bottom and start_y > h_top:
                return False
        x1 = max(0, min(image.width - 1, center_x + random.randint(-4, 4)))
        x2 = max(0, min(image.width - 1, center_x + random.randint(-4, 4)))
        y1 = max(0, min(image.height - 1, start_y + random.randint(-4, 4)))
        y2 = max(0, min(image.height - 1, end_y + random.randint(-4, 4)))
        self._send_adb_input(adb_path, serial, "swipe", str(x1), str(y1), str(x2), str(y2), "450")
        return True

    @staticmethod
    def _check_explore_stop(worker: _ExplorationWorker) -> None:
        stop_event = getattr(worker, "stop_event", None)
        if stop_event is not None and stop_event.is_set():
            raise _ExplorationStopped()

    def _capture_exploration_frame(
        self, worker: _ExplorationWorker,
    ) -> tuple[Image.Image, list[dict[str, Any]], dict[str, Any] | None]:
        from io import BytesIO

        self._check_explore_stop(worker)
        png = self._capture_png(worker.adb_path, worker.adb_serial)
        self._check_explore_stop(worker)
        try:
            with Image.open(BytesIO(png)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception as exc:
            raise RuntimeError("Captured exploration screen could not be decoded.") from exc
        regions, full_text, ocr_status = self._ocr_scan(image)
        if is_svip_privilege_card_visible(full_text):
            close = max(
                (item for item in regions
                 if str(item.get("label") or "") == "Close X"
                 and float(item.get("confidence") or 0) >= 70.0),
                key=lambda item: float(item.get("confidence") or 0),
                default=None,
            )
            if close is None:
                record_execution_log(worker.instance_id, "Monetization Guard", "WARN",
                    "SVIP Privilege Card detected in Auto-Explore without a verified Close X; navigation stopped.")
                raise RuntimeError("SVIP Privilege Card detected; no OCR-confirmed Close X was available.")
            anchor = normalized_anchor(close, image.width, image.height)
            if anchor is None:
                raise RuntimeError("SVIP Privilege Card Close X did not have a valid OCR tap anchor.")
            x, y = anchor_to_pixel(anchor, image.width, image.height)
            self._send_adb_input(worker.adb_path, worker.adb_serial, "tap", str(x), str(y))
            time.sleep(0.35)
            png = self._capture_png(worker.adb_path, worker.adb_serial)
            try:
                with Image.open(BytesIO(png)) as opened:
                    opened.load()
                    image = opened.convert("RGB")
            except Exception as exc:
                raise RuntimeError("Screen could not be decoded after closing the SVIP card.") from exc
            regions, full_text, ocr_status = self._ocr_scan(image)
            if is_svip_privilege_card_visible(full_text):
                record_execution_log(worker.instance_id, "Monetization Guard", "WARN",
                    "SVIP Privilege Card remained visible after Close X; Auto-Explore stopped.")
                raise RuntimeError("SVIP Privilege Card remained visible after Close X.")
            record_execution_log(worker.instance_id, "Monetization Guard", "SUCCESS",
                "Closed SVIP Privilege Card using its OCR-confirmed Close X only.")
        saved = self._process_frame(
            worker.instance_id, png, regions_override=regions,
            ocr_status_override=ocr_status, source="explore",
        )
        # Import lazily: ui_brain uses AutoHarvester's OCR command resolver.
        from .ui_brain import brain, NODE_NAMES
        identified = brain.classify(image, regions)
        current_node = identified["node_id"]
        if (
            worker.last_node in NODE_NAMES
            and current_node in NODE_NAMES
            and worker.last_action
            and worker.last_node != current_node
        ):
            matching = next(
                (item for item in regions
                 if str(item.get("label", "")).strip().casefold() == worker.last_action.casefold()),
                None,
            )
            nx = ny = None
            if matching:
                nx = (matching["left"] + matching["width"] / 2) / max(1, image.width)
                ny = (matching["top"] + matching["height"] / 2) / max(1, image.height)
            brain.record_transition(
                worker.last_node, current_node, worker.last_action, nx, ny, success=True,
            )
        worker.last_node = current_node if current_node in NODE_NAMES else worker.last_node
        if current_node in NODE_NAMES:
            worker.current_scene = current_node
        worker.last_action = None
        if saved:
            worker.screens_saved += 1
            worker.buttons_saved += int(saved.get("button_count", 0))
        return image, regions, saved

    def _run_exploration(self, worker: _ExplorationWorker) -> None:
        worker.state = "running"
        worker.started_at = datetime.now(timezone.utc).isoformat()
        record_execution_log(
            worker.instance_id, "Auto-Explore Menus & Buildings", "INFO",
            "OCR-guided exploration started. Nest, Alliance, Arena and Event Center destinations require exact visible labels; event destinations additionally require a red notification dot.",
        )
        try:
            self._capture_exploration_frame(worker)
            for target in EXPLORE_TARGETS:
                self._check_explore_stop(worker)
                worker.current_target = target
                visited = False
                attempts = 3 if target in BUILDING_EXPLORATION_TARGETS else 1
                for attempt in range(attempts):
                    image, regions, _saved = self._capture_exploration_frame(worker)
                    if has_centered_monetization_modal(image.width, image.height, regions):
                        record_execution_log(
                            worker.instance_id, "Auto-Explore Menus & Buildings", "WARN",
                            f"Skipped {target}: centered purchase/top-up dialog detected; no control was tapped.",
                        )
                        break
                    if target in BUILDING_EXPLORATION_TARGETS:
                        worker.last_action = target
                        if not building_drawer_visible(image.width, image.height, regions):
                            if not self._open_building_drawer(worker):
                                break
                            image, regions, _saved = self._capture_exploration_frame(worker)
                        if self._tap_explore_target(
                            worker.adb_path, worker.adb_serial, image, regions, target,
                        ):
                            visited = True
                    else:
                        worker.last_action = target
                        visited = self._navigate_exploration_path(worker, target)
                    if visited:
                        worker.targets_visited += 1
                        worker.stop_event.wait(.5)
                        self._capture_exploration_frame(worker)
                        worker.last_action = "Back"
                        if not self._return_to_colony(worker):
                            record_execution_log(
                                worker.instance_id, "Auto-Explore Menus & Buildings", "WARN",
                                f"Visited {target}, but an OCR-confirmed Back / Close X chain did not return to the nest.",
                            )
                        break
                    if attempt < attempts - 1:
                        if not self._safe_exploration_swipe(
                            worker.adb_path, worker.adb_serial, image, regions,
                        ):
                            break
                        worker.stop_event.wait(.45)
                if not visited:
                    worker.targets_skipped += 1
                    record_execution_log(
                        worker.instance_id, "Auto-Explore Menus & Buildings", "INFO",
                        f"Skipped {target}: the exact OCR label/path or required red-dot evidence was not safely visible.",
                    )
            worker.state = "completed"
            record_execution_log(
                worker.instance_id, "Auto-Explore Menus & Buildings", "SUCCESS",
                f"Exploration completed: {worker.targets_visited} target(s) visited, {worker.targets_skipped} safely skipped, {worker.screens_saved} unique screen(s) and {worker.buttons_saved} unique button template(s) saved.",
            )
        except _ExplorationStopped:
            worker.state = "stopped"
            worker.last_error = None
            record_execution_log(
                worker.instance_id, "Auto-Explore Menus & Buildings", "INFO",
                f"Exploration stopped by Beard: {worker.targets_visited} target(s) visited, "
                f"{worker.screens_saved} unique screen(s) saved, "
                f"{worker.duplicates_skipped} duplicate frame(s) skipped. No further taps.",
            )
        except Exception as exc:
            worker.last_error = str(exc)[:300]
            worker.state = "error"
            record_execution_log(
                worker.instance_id, "Auto-Explore Menus & Buildings", "ERROR",
                f"Exploration stopped safely: {worker.last_error}",
            )
        finally:
            worker.current_target = None
            worker.finished_at = datetime.now(timezone.utc).isoformat()

    def start_exploration(
        self,
        instance_id: str,
        console_path: str,
        emulator_index: int,
        adb_port: int | None,
    ) -> dict[str, Any]:
        adb_path = find_adb_for_console(console_path)
        serial = resolve_ldplayer_adb_serial(
            console_path, int(emulator_index), adb_path=adb_path,
        )
        if not self._device_is_running(adb_path, serial):
            raise RuntimeError("Launch Ant Legion in the running LDPlayer slot and confirm its ADB device is attached before exploring.")
        with self._lock:
            existing = self._explorers.get(instance_id)
            stopping_thread = None
            if existing and existing.thread and existing.thread.is_alive():
                if not existing.stop_event.is_set():
                    return self.explore_status(instance_id)
                stopping_thread = existing.thread
        if stopping_thread is not None:
            stopping_thread.join(timeout=5.0)
            if stopping_thread.is_alive():
                return self.explore_status(instance_id)
        with self._lock:
            existing = self._explorers.get(instance_id)
            if (
                existing and existing.thread and existing.thread.is_alive()
                and not existing.stop_event.is_set()
            ):
                return self.explore_status(instance_id)
            worker = _ExplorationWorker(
                instance_id=instance_id, adb_path=adb_path, adb_serial=serial,
            )
            thread = threading.Thread(
                target=self._run_exploration, args=(worker,),
                name=f"monkey-explore-{instance_id[:8]}", daemon=True,
            )
            worker.thread = thread
            self._explorers[instance_id] = worker
            thread.start()
        return self.explore_status(instance_id)

    def explore_status(self, instance_id: str) -> dict[str, Any]:
        with self._lock:
            worker = self._explorers.get(instance_id)
            if worker is None:
                return {
                    "instance_id": instance_id, "active": False, "state": "idle",
                    "targets_total": len(EXPLORE_TARGETS), "targets_visited": 0,
                    "targets_skipped": 0, "screens_saved": 0, "buttons_saved": 0,
                }
            return {
                "instance_id": worker.instance_id,
                "active": bool(
                    worker.thread and worker.thread.is_alive()
                    and not worker.stop_event.is_set()
                ),
                "state": worker.state,
                "targets_total": worker.targets_total,
                "targets_visited": worker.targets_visited,
                "targets_skipped": worker.targets_skipped,
                "screens_saved": worker.screens_saved,
                "buttons_saved": worker.buttons_saved,
                "frames_captured": worker.frames_captured,
                "unique_screens": worker.screens_saved,
                "duplicates_skipped": worker.duplicates_skipped,
                "current_scene": worker.current_scene,
                "current_target": worker.current_target,
                "last_error": worker.last_error,
                "started_at": worker.started_at,
                "finished_at": worker.finished_at,
            }

    def status(self, instance_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            workers = [
                worker for key, worker in self._workers.items()
                if instance_id is None or key == instance_id
            ]
            payload = [
                {
                    "instance_id": worker.instance_id,
                    "active": bool(worker.thread and worker.thread.is_alive() and not worker.stop_event.is_set()),
                    "state": worker.state,
                    "interval_seconds": worker.interval_seconds,
                    "adb_serial": worker.adb_serial,
                    "screens_harvested": worker.screens_harvested,
                    "buttons_harvested": worker.buttons_harvested,
                    "frames_captured": worker.frames_captured,
                    "unique_screens": worker.screens_harvested,
                    "duplicates_skipped": worker.duplicates_skipped,
                    "current_scene": worker.current_scene,
                    "last_capture_at": worker.last_capture_at,
                    "last_error": worker.last_error,
                    "ocr_status": worker.ocr_status,
                }
                for worker in workers
            ]
        if instance_id is not None:
            return payload[0] if payload else {
                "instance_id": instance_id,
                "active": False,
                "state": "stopped",
                "screens_harvested": 0,
                "buttons_harvested": 0,
                "frames_captured": 0,
                "unique_screens": 0,
                "duplicates_skipped": 0,
                "current_scene": None,
            }
        return {"workers": payload, "active_count": sum(1 for row in payload if row["active"])}

    def gallery(self, limit: int = 30) -> dict[str, Any]:
        screens: list[dict[str, Any]] = []
        seen_screen_buckets: set[str] = set()
        for sidecar in sorted(self.screens_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                screen_file = str(data.get("screen_file", ""))
                if not (self.screens_dir / screen_file).is_file():
                    continue
                screen_bucket = str(
                    data.get("screen_bucket")
                    or self._screen_buckets_by_file.get(screen_file)
                    or data.get("fingerprint", "")
                )
                if screen_bucket and screen_bucket in seen_screen_buckets:
                    continue
                if screen_bucket:
                    seen_screen_buckets.add(screen_bucket)
                data["screen_bucket"] = screen_bucket
                screens.append(data)
            except (OSError, ValueError, TypeError):
                continue
            if len(screens) >= max(1, min(int(limit), 100)):
                break
        button_map: dict[tuple[str, str], dict[str, Any]] = {}
        for screen in screens:
            bucket = str(screen.get("screen_bucket") or screen.get("fingerprint", ""))
            for button in screen.get("buttons", []):
                normalized = _normalized_button_label(button.get("label", ""))
                key = (normalized, bucket)
                if not normalized:
                    continue
                button_map.setdefault(key, {
                    **button,
                    "screen_bucket": bucket,
                    "instance_id": screen["instance_id"],
                    "captured_at": screen["captured_at"],
                })
        buttons = sorted(button_map.values(), key=lambda item: item["captured_at"], reverse=True)[:160]
        return {
            "screens": screens,
            "buttons": buttons,
            "screen_count": len(screens),
            "button_count": len(buttons),
            "ocr_engine": self.ocr_engine_status(),
            "directory": str(self.root),
        }

    @staticmethod
    def ocr_engine_status() -> str:
        try:
            import pytesseract
            command = AutoHarvester._tesseract_command()
            if not command:
                return "tesseract_executable_not_found"
            pytesseract.pytesseract.tesseract_cmd = command
            pytesseract.get_tesseract_version()
            return "ready"
        except ImportError:
            return "pytesseract_not_installed"
        except Exception:
            return "tesseract_executable_not_found"

    def image_path(self, relative_path: str) -> Path | None:
        """Resolve screens/<file>.png or buttons/<file>.png without traversal."""
        raw = str(relative_path or "").strip()
        normalized = raw.replace("\\", "/")
        parts = normalized.split("/")
        if (
            len(parts) != 2
            or parts[0] not in {"screens", "buttons"}
            or not parts[1]
            or parts[1] in {".", ".."}
            or ":" in parts[1]
            or "\x00" in parts[1]
            or Path(parts[1]).name != parts[1]
            or Path(parts[1]).suffix.lower() != ".png"
        ):
            return None
        directory = self.screens_dir if parts[0] == "screens" else self.buttons_dir
        try:
            if directory.is_symlink() or directory.resolve().parent != self.root.resolve():
                return None
        except OSError:
            return None
        candidate = directory / parts[1]
        try:
            resolved = candidate.resolve(strict=True)
            if resolved.parent != directory.resolve() or not resolved.is_file():
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        return resolved

    def media_path(self, kind: str, filename: str) -> Path | None:
        if kind not in {"screens", "buttons"} or Path(filename).name != filename:
            return None
        return self.image_path(f"{kind}/{filename}")
