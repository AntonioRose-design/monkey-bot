"""Persistent screen-state graph, OCR calibration, and guarded ADB navigation."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from threading import RLock
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
try:
    from PIL import Image
except ImportError:  # Vision endpoints degrade gracefully; FastAPI still boots.
    Image = None

from .database import connect, database_path
from .emulator_scanner import find_adb_for_console, resolve_ldplayer_adb_serial
from .process_utils import run_hidden
from .failure_dataset import FailureDataset, xray_polling_policy
from .teach_consumer import TeachAnchorConsumer
from .vision_detectors import detect_visual_cues
from .world_navigator import pan_world_map, spiral_search_world_map, scroll_menu_until_target, reverse_pan_path

router = APIRouter(prefix="/api/ui-brain", tags=["ui-brain"])

NODE_ANCHORS: dict[str, tuple[str, ...]] = {
    "nest_hud": ("queen", "nest", "colony", "quests", "alliance", "bag", "mail"),
    "daily_quest": ("daily quest", "daily tasks", "quest rewards", "claim all", "activity points"),
    "arena_hub": ("arena", "challenge", "rank reward", "daily challenge", "battle"),
    "arena_legion_war": ("legion war", "legion", "war season", "war ranking"),
    "arena_specialized_duel": ("specialized duel", "duel", "specialized ant", "opponent"),
    "alliance_hub": ("alliance", "alliance tech", "alliance territory", "gift level", "alliance member"),
    "alliance_member_log": ("member log", "no logs", "alliance member", "last login", "member login"),
    "alliance_shop": ("alliance shop", "alliance coin", "weekly discount", "stock", "exchange"),
    "katydid_quiz": ("katydid", "quiz", "question", "answer", "katydid quiz"),
    "event_center": ("event center", "regular events", "holiday events", "upcoming events", "event rewards"),
    "hatchery": ("hatchery", "hatch", "egg", "incubate", "ant egg"),
    "world_map": ("world map", "coordinates", "gather", "food", "leaf", "water", "fungus"),
    "building_hub": ("building list", "building management", "construction", "upgrade building", "buildings"),
    "research_lab": ("research lab", "research queue", "start research", "research available"),
    "scout_post": ("scout post", "pheromone", "scout event", "scouting"),
    "combat": ("battle formation", "troop formation", "combat report", "march queue", "attack target"),
    "shield_inventory": ("peace shield", "shield inventory", "8-hour charged", "2-hour peace shield"),
    "beast_den": ("beast den", "beast quest", "assist exploration record", "pet food"),
    "evolution_cave": ("evolution cave", "cavern floor", "cave challenge"),
    "odyssey": ("odyssey", "odyssey expedition", "odyssey floor"),
    "mechanical_workshop": ("mechanical workshop", "workshop", "mechanical parts"),
    "insect_farm": ("insect farm", "insect egg", "hatch insect"),
    "mantis_cave": ("mantis cave", "mantis gathering"),
    "adventure": ("adventure", "stage challenge", "daily reward chest"),
    "merchant": ("merchant", "bazaar", "resource transport", "transport cap"),
    "gift_center": ("gift center", "free gift", "gift pack"),
    "specialized_ant": ("specialized ant", "ant skill", "specialized operation"),
    "snail": ("snail", "foster organ", "foster fruit"),
    "vip_points": ("vip points", "vip level", "vip benefits"),
    "dark_cavern": ("dark cavern", "cavern energy", "cavern exploration"),
    "healing_pool": ("healing pool", "wounded ants", "heal wounded"),
    "loading_screen": ("loading", "please wait", "connecting", "reconnecting", "synchronizing"),
    "system_dialog": ("android system", "system ui", "not responding", "usb debugging", "choose an app"),
    "unknown_popup": ("reconnect", "connection lost", "network error", "tap to continue", "try again"),
}
NODE_NAMES = tuple(NODE_ANCHORS)
# Seeded screen graph (tech audit P5): known menu topology as PLANNING
# hints only.  Seeded edges carry traversal_count=0, no coordinates
# (layout/level-agnostic: the tap label is relocated by live OCR), and
# verified=False.  shortest_path() already refuses traversal_count=0
# edges, so a seeded edge can never drive a tap until record_transition
# observes the destination scene after a real traversal -- learned edges
# are verified transitions only.  Teach anchors stay advisory (#206).
SEEDED_EDGES: tuple[tuple[str, str, str], ...] = (
    ("nest_hud", "alliance_hub", "Alliance"),
    ("nest_hud", "daily_quest", "Quests"),
    ("nest_hud", "world_map", "World Map"),
    ("nest_hud", "event_center", "Event Center"),
    ("nest_hud", "arena_hub", "Arena"),
    ("nest_hud", "hatchery", "Hatchery"),
    ("nest_hud", "building_hub", "Building"),
    ("nest_hud", "research_lab", "Research Lab"),
    ("nest_hud", "gift_center", "Gift Center"),
    ("nest_hud", "snail", "Snail"),
    ("nest_hud", "beast_den", "Beast Den"),
    ("alliance_hub", "alliance_shop", "Alliance Shop"),
    ("alliance_hub", "nest_hud", "Back"),
    ("daily_quest", "nest_hud", "Back"),
    ("world_map", "nest_hud", "Home"),
    ("event_center", "nest_hud", "Back"),
    ("arena_hub", "nest_hud", "Back"),
    ("hatchery", "nest_hud", "Back"),
    ("building_hub", "nest_hud", "Back"),
    ("research_lab", "nest_hud", "Back"),
    ("gift_center", "nest_hud", "Back"),
    ("snail", "nest_hud", "Back"),
    ("beast_den", "nest_hud", "Back"),
    ("alliance_shop", "alliance_hub", "Back"),
    ("alliance_member_log", "alliance_hub", "Back"),
)
SAFE_BACK_LABELS = {"close x", "close", "back", "x", "android back", "keycode back"}
NAVIGATION_EDGE_LABELS = {
    "more", "building", "construction", "queue", "world map", "map",
    "research lab", "event center", "quests", "quest", "alliance", "arena",
    "hatchery", "bag", "mail", "profile", "buffs", "buff",
    "gift center", "specialized ant", "vip", "vip points", "snail", "alliance shop",
    "beast den", "odyssey", "evolution cave", "mechanical workshop",
    "insect farm", "mantis cave", "merchant", "bazaar", "dark cavern",
    "healing pool", "scout post", "pheromone", "daily quest", "event",
    "home", "nest", "queen", "menu", "settings", "go",
}
BLOCKED_ACTION = re.compile(
    r"(?:\$|💎|diamond|gem|top.?up|recharge|purchase|buy|spend|paid|premium|bundle|"
    r"real.?money|payment|subscribe|vip.?pack|growth.?fund|special.?offer|"
    r"svip|quick.?complete|heal.?now|💎.{0,24}speed.?up|"
    r"(?:💎|diamond).{0,30}boost.?output|boost.?output.{0,30}(?:💎|diamond)|"
    r"growth.?weekly.?pass|ant.?growth.?supply|cell.?weekly.?pass|"
    r"supply.?monthly.?card|golden.?monthly.?pass|silver.?weekly.?pass|"
    r"gardener|subscribe|global.?relocate|state.?list|relocation.?rules|"
    r"nest.?defense|quit|reset|replace|unequip|get.?materials)",
    re.IGNORECASE,
)
OCR_NORMALIZE = re.compile(r"[^a-z0-9]+")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_label(value: str) -> str:
    return OCR_NORMALIZE.sub("", str(value or "").casefold())


def is_blocked_action(value: str) -> bool:
    """Strict fail-closed filter used before every graph-driven tap."""
    raw = str(value or "")
    return not raw.strip() or bool(BLOCKED_ACTION.search(raw))


def dhash(image: Image.Image) -> str:
    """64-bit horizontal difference hash on the central 70% of a frame."""
    source = image.convert("L")
    width, height = source.size
    crop = source.crop((
        int(width * .15), int(height * .15),
        max(int(width * .15) + 1, int(width * .85)),
        max(int(height * .15) + 1, int(height * .85)),
    )).resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(crop.getdata())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return f"{value:016x}"


def hamming_distance(left: str, right: str) -> int:
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except (TypeError, ValueError):
        return 65


_OCR_CACHE: dict[bytes, tuple[list[dict[str, Any]], str, str]] = {}
_OCR_CACHE_LOCK = RLock()
_OCR_CACHE_MAX = 256


def _ocr_scan(image: Image.Image) -> tuple[list[dict[str, Any]], str, str]:
    """RapidOCR (3.x adapter, legacy fallback) first, second-pass retry on
    empty, then Tesseract --psm 11 if its executable is present.

    Exact-pixel cache: universal-button crops repeat verbatim across
    polling frames of a static screen, and OCR of identical pixels is
    deterministic.  Keyed on size+mode+pixel bytes, so a changed crop
    can never reuse stale text (spend/cost gates see fresh OCR).
    """
    cache_key = None
    try:
        cache_key = hashlib.blake2b(
            f"{image.width}x{image.height}:{image.mode}:".encode()
            + image.tobytes(), digest_size=16,
        ).digest()
        with _OCR_CACHE_LOCK:
            hit = _OCR_CACHE.get(cache_key)
        if hit is not None:
            regions, text, status = hit
            return [dict(item) for item in regions], text, status
    except Exception:
        cache_key = None
    regions, text, status = _ocr_scan_uncached(image)
    if cache_key is not None and status in {"rapidocr_ready", "ready"}:
        with _OCR_CACHE_LOCK:
            if len(_OCR_CACHE) >= _OCR_CACHE_MAX:
                _OCR_CACHE.pop(next(iter(_OCR_CACHE)), None)
            _OCR_CACHE[cache_key] = ([dict(item) for item in regions], text, status)
    return regions, text, status


def _ocr_scan_uncached(image: Image.Image) -> tuple[list[dict[str, Any]], str, str]:
    try:
        from .ocr_second_pass import rapidocr_words_compat, second_pass_rapidocr
        rapid = rapidocr_words_compat(image)
        if not rapid:
            # Empty RapidOCR must not suppress Tesseract: ROI upscale+
            # contrast retry first, then fall through to --psm 11 below.
            rapid = second_pass_rapidocr(image) or None
        if rapid:
            regions = [{
                "label": word["text"], "left": word["left"], "top": word["top"],
                "width": word["width"], "height": word["height"],
                "confidence": word["confidence"],
                "normalized_x": (word["left"] + word["width"] / 2) / max(1, image.width),
                "normalized_y": (word["top"] + word["height"] / 2) / max(1, image.height),
            } for word in rapid]
            return regions, " ".join(word["text"] for word in rapid), "rapidocr_ready"
    except Exception:
        pass
    try:
        import pytesseract
        from pytesseract import Output
        from .auto_harvester import AutoHarvester
        command = AutoHarvester._tesseract_command()
        if not command:
            return [], "", "tesseract_executable_not_found"
        pytesseract.pytesseract.tesseract_cmd = command
        data = pytesseract.image_to_data(
            image, lang="eng", config="--psm 11", output_type=Output.DICT,
        )
        regions = []
        words = []
        for index, raw in enumerate(data.get("text", [])):
            label = str(raw or "").strip()
            if not label:
                continue
            try:
                confidence = float(data["conf"][index])
                left, top = int(data["left"][index]), int(data["top"][index])
                width, height = int(data["width"][index]), int(data["height"][index])
            except (ValueError, TypeError, KeyError, IndexError):
                continue
            if confidence < 20 or width < 1 or height < 1:
                continue
            words.append(label)
            regions.append({
                "label": label, "left": left, "top": top,
                "width": width, "height": height,
                "confidence": max(0.0, min(100.0, confidence)),
                "normalized_x": (left + width / 2) / max(1, image.width),
                "normalized_y": (top + height / 2) / max(1, image.height),
            })
        return regions, " ".join(words), "ready"
    except ImportError:
        return [], "", "pytesseract_not_installed"
    except Exception as exc:
        return [], "", f"ocr_error:{type(exc).__name__}"


class UIBrain:
    """Owns a JSON+SQLite graph and provides explainable, conservative navigation."""

    def __init__(self, graph_path: str | Path | None = None, db_path: str | Path | None = None):
        self.db_path = Path(db_path or database_path()).expanduser().resolve()
        self.graph_path = Path(graph_path or (self.db_path.parent / "ui_graph.json")).expanduser().resolve()
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        if self.graph_path.is_symlink():
            raise RuntimeError("UI graph path cannot be a symlink.")
        self._lock = RLock()
        self._nodes: dict[str, dict[str, Any]] = {}
        self._edges: list[dict[str, Any]] = []
        self._learned_actions: list[dict[str, Any]] = []
        self._tap_reliability: dict[str, Any] = {}
        self._vision_intelligence_v4_schema = 0
        self._create_tables()
        self._load()

    def _create_tables(self) -> None:
        with connect(self.db_path) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS ui_brain_nodes(
                    node_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS ui_brain_edges(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    from_node TEXT NOT NULL, to_node TEXT NOT NULL,
                    tap_label TEXT NOT NULL, normalized_x REAL, normalized_y REAL,
                    traversal_count INTEGER NOT NULL DEFAULT 0,
                    successes INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    UNIQUE(from_node,to_node,tap_label,normalized_x,normalized_y)
                )
            """)

    def _load(self) -> None:
        payload = None
        try:
            if self.graph_path.exists():
                payload = json.loads(self.graph_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = None
        if isinstance(payload, dict) and payload.get("version") == 1:
            reliability = payload.get("tap_reliability") or {}
            self._tap_reliability = dict(reliability) if isinstance(reliability, dict) else {}
            self._vision_intelligence_v4_schema = int(payload.get("vision_intelligence_v4_schema") or 0)
            nodes = payload.get("nodes", {})
            edges = payload.get("edges", [])
            if isinstance(nodes, dict):
                self._nodes = {
                    key: value for key, value in nodes.items()
                    if (key in NODE_NAMES or re.fullmatch(r"learned_screen_[0-9a-f]{16}", str(key)))
                    and isinstance(value, dict)
                }
            if isinstance(edges, list):
                self._edges = [item for item in edges if isinstance(item, dict)]
            actions = payload.get("learned_actions", [])
            if isinstance(actions, list):
                self._learned_actions = [
                    dict(item) for item in actions[:1000]
                    if isinstance(item, dict) and self._valid_learned_action(item)
                ]
        if not self._nodes or not self._edges:
            try:
                with connect(self.db_path) as db:
                    if not self._nodes:
                        rows = db.execute("SELECT node_id,payload_json FROM ui_brain_nodes").fetchall()
                        for row in rows:
                            try:
                                self._nodes[row["node_id"]] = json.loads(row["payload_json"])
                            except (ValueError, TypeError):
                                continue
                    if not self._edges:
                        self._edges = [dict(row) for row in db.execute(
                            "SELECT from_node,to_node,tap_label,normalized_x,normalized_y,"
                            "traversal_count,successes,failures,confidence,updated_at "
                            "FROM ui_brain_edges ORDER BY id"
                        )]
            except sqlite3.Error:
                pass
        self._merge_seeded_edges()
        if not self.graph_path.exists():
            self._persist()

    def _merge_seeded_edges(self) -> None:
        """Add missing seeded planning edges; never overwrite learned ones."""
        known = {
            (item.get("from_node"), item.get("to_node"),
             str(item.get("tap_label", "")).casefold())
            for item in self._edges if isinstance(item, dict)
        }
        for from_node, to_node, label in SEEDED_EDGES:
            if (from_node, to_node, label.casefold()) in known:
                continue
            self._edges.append({
                "from_node": from_node, "to_node": to_node,
                "tap_label": label, "normalized_x": None,
                "normalized_y": None, "traversal_count": 0,
                "successes": 0, "failures": 0, "confidence": 0,
                "seeded": True, "verified": False,
            })

    def _persist(self, changed_nodes: set[str] | None = None,
                 edges_changed: bool = True) -> None:
        # Vision 4.0 updates tap_reliability independently from the UI Brain's
        # node/edge writer. Preserve the latest file-backed history so a later
        # screen graph save cannot erase Template/OCR/Landmark success rates.
        disk_reliability: dict[str, Any] = {}
        disk_v4_schema = 0
        disk_landmark_schema = None
        disk_resolution_policy = None
        # Re-reading+parsing the whole graph on every persist was the
        # dominant seeding cost once landmarks accumulate (multi-MB
        # file).  Cache the preserved fields keyed by (mtime,size);
        # an external writer (Vision 4.0) changes the stamp and is
        # re-read, so preservation semantics are unchanged.
        stamp = None
        try:
            stat = self.graph_path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        cached_meta = getattr(self, "_persist_meta_cache", None)
        if stamp is not None and cached_meta is not None and cached_meta[0] == stamp:
            (disk_reliability, disk_v4_schema,
             disk_landmark_schema, disk_resolution_policy) = cached_meta[1]
            disk_reliability = dict(disk_reliability)
        else:
            try:
                if stamp is not None:
                    latest = json.loads(self.graph_path.read_text(encoding="utf-8"))
                    if isinstance(latest, dict):
                        value = latest.get("tap_reliability") or {}
                        if isinstance(value, dict):
                            disk_reliability = value
                        disk_v4_schema = int(latest.get("vision_intelligence_v4_schema") or 0)
                        disk_landmark_schema = latest.get("landmark_schema")
                        disk_resolution_policy = latest.get("cross_fleet_resolution_policy")
            except (OSError, ValueError, TypeError):
                pass
        self._tap_reliability = disk_reliability
        self._vision_intelligence_v4_schema = max(
            self._vision_intelligence_v4_schema, disk_v4_schema,
        )
        payload = {
            "version": 1, "updated_at": _utc_now(), "nodes": self._nodes,
            "edges": self._edges, "learned_actions": self._learned_actions,
            "tap_reliability": self._tap_reliability,
        }
        if self._vision_intelligence_v4_schema:
            payload["vision_intelligence_v4_schema"] = self._vision_intelligence_v4_schema
        if disk_landmark_schema is not None:
            payload["landmark_schema"] = disk_landmark_schema
        if disk_resolution_policy is not None:
            payload["cross_fleet_resolution_policy"] = disk_resolution_policy
        # Compact: landmark histograms/geometry make indent=2 multiply
        # file size (and every parse/write) several-fold; readers use json.
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        if self.graph_path.is_symlink():
            raise RuntimeError("UI graph path cannot be a symlink.")
        handle, temporary = tempfile.mkstemp(prefix="ui_graph_", suffix=".json", dir=str(self.graph_path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.graph_path)
            try:
                stat = self.graph_path.stat()
                self._persist_meta_cache = (
                    (stat.st_mtime_ns, stat.st_size),
                    (dict(self._tap_reliability),
                     self._vision_intelligence_v4_schema,
                     disk_landmark_schema, disk_resolution_policy),
                )
            except OSError:
                self._persist_meta_cache = None
        finally:
            try:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            except OSError:
                pass
        with connect(self.db_path) as db:
            # Dirty-node writes: a landmark batch touches one node; do
            # not re-serialize every node (and rebuild every edge) for
            # it.  Fall back to a full write if the DB is behind.
            node_items = list(self._nodes.items())
            if changed_nodes is not None:
                try:
                    row = db.execute(
                        "SELECT COUNT(*) AS n FROM ui_brain_nodes").fetchone()
                    if row is not None and int(row["n"]) >= len(self._nodes):
                        node_items = [(k, v) for k, v in node_items
                                      if k in changed_nodes]
                except Exception:
                    pass
            for node_id, node in node_items:
                db.execute(
                    "INSERT INTO ui_brain_nodes(node_id,payload_json,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(node_id) DO UPDATE SET payload_json=excluded.payload_json,updated_at=excluded.updated_at",
                    (node_id, json.dumps(node, ensure_ascii=False), node.get("updated_at", _utc_now())),
                )
            if not edges_changed and changed_nodes is not None and len(node_items) < len(self._nodes):
                return
            db.execute("DELETE FROM ui_brain_edges")
            for edge in self._edges:
                db.execute(
                    "INSERT INTO ui_brain_edges(from_node,to_node,tap_label,normalized_x,normalized_y,"
                    "traversal_count,successes,failures,confidence,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(from_node,to_node,tap_label,normalized_x,normalized_y) DO UPDATE SET "
                    "traversal_count=excluded.traversal_count,successes=excluded.successes,"
                    "failures=excluded.failures,confidence=excluded.confidence,updated_at=excluded.updated_at",
                    (
                        edge["from_node"], edge["to_node"], edge["tap_label"],
                        edge.get("normalized_x"), edge.get("normalized_y"),
                        int(edge.get("traversal_count", 0)), int(edge.get("successes", 0)),
                        int(edge.get("failures", 0)), float(edge.get("confidence", 0)),
                        edge.get("updated_at", _utc_now()),
                    ),
                )

    def graph(self) -> dict[str, Any]:
        with self._lock:
            edges = [dict(item) for item in self._edges]
            return {
                "version": 1, "nodes": {key: dict(value) for key, value in self._nodes.items()},
                "edges": edges, "node_count": len(self._nodes), "edge_count": len(edges),
                "seeded_edge_count": sum(1 for e in edges if e.get("seeded")),
                "verified_edge_count": sum(1 for e in edges if e.get("verified")),
                "learned_actions": [dict(item) for item in self._learned_actions],
                "learned_action_count": len(self._learned_actions),
                "tap_reliability": dict(self._tap_reliability),
                "vision_intelligence_v4_schema": self._vision_intelligence_v4_schema,
                "graph_path": str(self.graph_path),
            }

    def record_node(
        self, node_id: str, fingerprint: str, confidence: float,
        anchors: list[str], width: int, height: int, screen_file: str | None = None,
    ) -> dict[str, Any]:
        if node_id not in NODE_NAMES:
            raise ValueError("Unknown UI node name.")
        with self._lock:
            previous = self._nodes.get(node_id, {})
            fingerprints = list(previous.get("fingerprints", []))
            if fingerprint and fingerprint not in fingerprints:
                fingerprints.append(fingerprint)
            fingerprints = fingerprints[-30:]
            record = {
                "node_id": node_id,
                "fingerprint": fingerprint,
                "fingerprints": fingerprints,
                "confidence": round(float(confidence), 2),
                "anchors": sorted(set(str(item) for item in anchors))[:32],
                "width": int(width), "height": int(height),
                "screen_file": screen_file or previous.get("screen_file"),
                "advisor_observations": previous.get("advisor_observations", []),
                "spatial_landmarks": list(previous.get("spatial_landmarks", [])),
                "learned_at": previous.get("learned_at") or _utc_now(),
                "updated_at": _utc_now(),
            }
            self._nodes[node_id] = record
            self._persist()
            return dict(record)

    @staticmethod
    def _validated_landmark(node_id: str, landmark: dict[str, Any]) -> dict[str, Any]:
        if not (node_id in NODE_NAMES or re.fullmatch(r"learned_screen_[0-9a-f]{16}", node_id)):
            raise ValueError("Spatial landmark node is not a known UI Brain node.")
        if not isinstance(landmark, dict):
            raise ValueError("Spatial landmark payload must be an object.")
        label = str(landmark.get("label") or "").strip()
        try:
            x_pct, y_pct = float(landmark["x_pct"]), float(landmark["y_pct"])
            width, height = int(landmark["screen_width"]), int(landmark["screen_height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Spatial landmark coordinates or resolution are invalid.") from exc
        # Spatial memory is descriptive only. Blocked actions may be remembered
        # for layout context, but execution still passes through is_blocked_action()
        # and Resource Guardian immediately before every tap.
        if not label or len(label) > 80 or not (0 <= x_pct <= 1 and 0 <= y_pct <= 1):
            raise ValueError("Spatial landmark label or normalized coordinates are invalid.")
        if width < 64 or height < 64:
            raise ValueError("Spatial landmark resolution is below 64x64.")
        dhash = str(landmark.get("template_dhash") or "")
        if not re.fullmatch(r"[0-9a-f]{16}", dhash):
            raise ValueError("Spatial landmark template hash is invalid.")
        record = dict(landmark)
        record.update({
            "label": label, "x_pct": round(x_pct, 6), "y_pct": round(y_pct, 6),
            "screen_width": width, "screen_height": height,
            "aspect_ratio": round(width / height, 6), "updated_at": _utc_now(),
        })
        return record

    def record_spatial_landmarks(
        self, node_id: str, landmarks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Batch-persist landmarks with ONE graph write.

        Seeding previously called record_spatial_landmark per anchor,
        and each call re-read, re-serialized, fsynced and DB-rewrote
        the entire graph -- tens of seconds per capture once the
        graph grew.  Validation is all-or-nothing before any write.
        """
        node_id = str(node_id or "").strip()
        records = [self._validated_landmark(node_id, item) for item in landmarks or []]
        if not records:
            return {"saved": False, "node_id": node_id, "landmarks": [], "count": 0}
        with self._lock:
            node = dict(self._nodes.get(node_id, {}))
            node.setdefault("node_id", node_id)
            current = [dict(item) for item in node.get("spatial_landmarks", [])
                       if isinstance(item, dict)]
            for record in records:
                target_ratio = record["screen_width"] / record["screen_height"]
                current = [item for item in current if not (
                    str(item.get("label", "")).casefold() == record["label"].casefold()
                    and abs(float(item.get("aspect_ratio") or 0) - target_ratio) <= 0.02
                )]
                current.append(record)
            node["spatial_landmarks"] = current[-500:]
            node["updated_at"] = _utc_now()
            self._nodes[node_id] = node
            self._persist(changed_nodes={node_id}, edges_changed=False)
        return {"saved": True, "node_id": node_id,
                "landmarks": [dict(item) for item in records],
                "count": len(records)}

    def record_spatial_landmark(self, node_id: str, landmark: dict[str, Any]) -> dict[str, Any]:
        """Persist resolution-aware control geometry shared by every emulator using this Brain."""
        result = self.record_spatial_landmarks(node_id, [landmark])
        return {"saved": True, "node_id": result["node_id"],
                "landmark": result["landmarks"][0]}

    @staticmethod
    def _valid_learned_action(action: dict[str, Any]) -> bool:
        if not isinstance(action, dict):
            return False
        label = str(action.get("label") or "").strip()
        if not label or len(label) > 60 or is_blocked_action(label):
            return False
        try:
            x_pct, y_pct = action.get("x_pct"), action.get("y_pct")
            if isinstance(x_pct, bool) or isinstance(y_pct, bool):
                return False
            if not (0 <= float(x_pct) <= 1 and 0 <= float(y_pct) <= 1):
                return False
            screen_width = int(action.get("screen_width"))
            screen_height = int(action.get("screen_height"))
            if screen_width < 64 or screen_height < 64:
                return False
        except (TypeError, ValueError):
            return False
        for key in ("screen_dhash", "template_dhash"):
            if not re.fullmatch(r"[0-9a-f]{16}", str(action.get(key) or "")):
                return False
        button_file = str(action.get("button_file") or "")
        metadata_file = str(action.get("metadata_file") or "")
        return (
            Path(button_file).name == button_file and button_file.lower().endswith(".png")
            and Path(metadata_file).name == metadata_file and metadata_file.lower().endswith(".json")
        )

    def record_taught_action(self, action: dict[str, Any]) -> dict[str, Any]:
        """Persist a manually taught button anchor and its full-screen fingerprint."""
        record = dict(action or {})
        record["label"] = str(record.get("label") or "").strip()
        if not self._valid_learned_action(record):
            raise ValueError("Taught action label, hashes, coordinates, dimensions, or filenames are invalid.")
        screen_hash = str(record["screen_dhash"])
        node_id = "learned_screen_" + screen_hash[:16]
        record["action_id"] = str(record.get("action_id") or uuid4().hex)
        record["node_id"] = node_id
        record["recorded_at"] = str(record.get("recorded_at") or _utc_now())
        record["x_pct"] = round(float(record["x_pct"]), 6)
        record["y_pct"] = round(float(record["y_pct"]), 6)
        with self._lock:
            previous = self._nodes.get(node_id, {})
            action_ids = list(previous.get("learned_action_ids", []))
            if record["action_id"] not in action_ids:
                action_ids.append(record["action_id"])
            self._nodes[node_id] = {
                "node_id": node_id,
                "fingerprint": screen_hash,
                "fingerprints": list(dict.fromkeys(
                    list(previous.get("fingerprints", [])) + [screen_hash]
                ))[-30:],
                "confidence": 100.0,
                "anchors": sorted(set(
                    list(previous.get("anchors", [])) + [record["label"]]
                ))[:32],
                "width": int(record["screen_width"]),
                "height": int(record["screen_height"]),
                "screen_file": previous.get("screen_file"),
                "learned_action_ids": action_ids[-1000:],
                "spatial_landmarks": list(previous.get("spatial_landmarks", [])),
                "source": "teach_mode",
                "learned_at": previous.get("learned_at") or record["recorded_at"],
                "updated_at": _utc_now(),
            }
            self._learned_actions = [
                item for item in self._learned_actions
                if item.get("action_id") != record["action_id"]
            ]
            self._learned_actions.append(record)
            self._learned_actions = self._learned_actions[-1000:]
            self._persist()
        return dict(record)

    def record_advisory_hint(self, advice: dict[str, Any]) -> None:
        """Persist local VLM suggestions as unverified metadata, never as a learned action."""
        node_hint = str(advice.get("node_name", "unknown"))
        if node_hint not in NODE_NAMES:
            node_hint = "unknown"
        labels = [
            item for item in advice.get("safe_label_hints", [])
            if isinstance(item, dict) and item.get("unverified") is True
        ][:20]
        if node_hint == "unknown" and not labels:
            return
        with self._lock:
            record = self._nodes.setdefault("unknown_popup", {"node_id": "unknown_popup"})
            history = list(record.get("advisor_observations", []))
            history.append({
                "node_hint": node_hint,
                "safe_label_hints": labels,
                "unverified": True,
                "observed_at": _utc_now(),
            })
            record["advisor_observations"] = history[-20:]
            record["updated_at"] = _utc_now()
            self._persist()

    def record_transition(
        self, from_node: str, to_node: str, tap_label: str,
        normalized_x: float | None = None, normalized_y: float | None = None,
        *, success: bool = True,
    ) -> dict[str, Any]:
        if from_node not in NODE_NAMES or to_node not in NODE_NAMES:
            raise ValueError("Transitions must connect known UI nodes.")
        label = str(tap_label or "").strip()[:80]
        if not label:
            raise ValueError("tap_label is required.")
        if normalized_x is not None and not 0 <= float(normalized_x) <= 1:
            raise ValueError("normalized_x must be between 0 and 1.")
        if normalized_y is not None and not 0 <= float(normalized_y) <= 1:
            raise ValueError("normalized_y must be between 0 and 1.")
        with self._lock:
            edge = next((item for item in self._edges if (
                item.get("from_node") == from_node and item.get("to_node") == to_node
                and item.get("tap_label") == label
                and item.get("normalized_x") == normalized_x
                and item.get("normalized_y") == normalized_y
            )), None)
            if edge is None:
                # Promote the seeded planning edge in place (it has no
                # coordinates yet) instead of duplicating it.
                edge = next((item for item in self._edges if (
                    item.get("seeded")
                    and item.get("from_node") == from_node
                    and item.get("to_node") == to_node
                    and item.get("tap_label") == label
                )), None)
                if edge is not None:
                    edge["normalized_x"] = normalized_x
                    edge["normalized_y"] = normalized_y
            if edge is None:
                edge = {
                    "from_node": from_node, "to_node": to_node, "tap_label": label,
                    "normalized_x": normalized_x, "normalized_y": normalized_y,
                    "traversal_count": 0, "successes": 0, "failures": 0, "confidence": 0,
                }
                self._edges.append(edge)
            edge["traversal_count"] = int(edge.get("traversal_count", 0)) + 1
            edge["successes" if success else "failures"] = int(edge.get("successes" if success else "failures", 0)) + 1
            edge["confidence"] = round(100 * edge["successes"] / max(1, edge["traversal_count"]), 2)
            # Verified = destination actually observed after traversal.
            edge["verified"] = bool(edge["successes"]) and edge["confidence"] >= 50
            edge["updated_at"] = _utc_now()
            self._persist()
            return dict(edge)

    def recalibrate_transition(
        self, from_node: str, to_node: str, tap_label: str,
        normalized_x: float, normalized_y: float,
    ) -> bool:
        """Update the learned tap anchor in place after live OCR relocates it."""
        if not (0 <= float(normalized_x) <= 1 and 0 <= float(normalized_y) <= 1):
            return False
        with self._lock:
            edge = next((item for item in self._edges if (
                item.get("from_node") == from_node and item.get("to_node") == to_node
                and item.get("tap_label") == tap_label
            )), None)
            if edge is None:
                return False
            edge["normalized_x"] = round(float(normalized_x), 6)
            edge["normalized_y"] = round(float(normalized_y), 6)
            edge["updated_at"] = _utc_now()
            self._persist()
            return True

    def classify(self, image: Image.Image, regions: list[dict[str, Any]]) -> dict[str, Any]:
        fingerprint = dhash(image)
        labels = [str(item.get("label", "")).casefold() for item in regions]
        joined = " ".join(labels)
        candidates = []
        for node_id, anchors in NODE_ANCHORS.items():
            hits = [anchor for anchor in anchors if anchor in joined]
            keyword_score = min(96.0, 48.0 + len(hits) * 12.0) if hits else 0.0
            best_distance = min(
                (hamming_distance(fingerprint, item) for item in
                 self._nodes.get(node_id, {}).get("fingerprints", []) + ([self._nodes[node_id].get("fingerprint")] if self._nodes.get(node_id, {}).get("fingerprint") else [])),
                default=65,
            )
            hash_score = max(0.0, 100.0 - best_distance * 1.5) if best_distance <= 24 else 0.0
            if keyword_score and hash_score:
                score = min(99.0, keyword_score * .62 + hash_score * .38)
            else:
                score = max(keyword_score, hash_score)
            if score:
                candidates.append((score, node_id, hits, best_distance))
        candidates.sort(reverse=True)
        # Member Log / No Logs (2026-12-25 22:40) is a proven known
        # screen: bottom-nav OCR must not outvote its title into
        # nest_hud, and "alliance member" must not call it the hub.
        if "member log" in joined or "member login" in joined:
            hits = [a for a in NODE_ANCHORS["alliance_member_log"]
                    if a in joined]
            candidates = [(max(84.0, candidates[0][0] if candidates else 0.0),
                           "alliance_member_log", hits, 65)]
        if candidates and candidates[0][0] >= 55:
            score, node_id, hits, distance = candidates[0]
        else:
            score, node_id, hits, distance = 0.0, "unknown", [], 65
        screen_file = self._screen_for_fingerprint(fingerprint)
        node = None
        if node_id in NODE_NAMES:
            node = self.record_node(
                node_id, fingerprint, score, hits, image.width, image.height, screen_file,
            )
        return {
            "node_id": node_id, "confidence": round(score, 2),
            "fingerprint": fingerprint, "hamming_distance": distance,
            "anchor_hits": hits, "node": node,
        }

    def _screen_for_fingerprint(self, fingerprint: str) -> str | None:
        root = self.db_path.parent / "harvested_templates" / "screens"
        try:
            if root.is_symlink() or not root.is_dir():
                return None
            for sidecar in root.glob("*.json"):
                if sidecar.is_symlink() or sidecar.resolve().parent != root.resolve():
                    continue
                try:
                    item = json.loads(sidecar.read_text(encoding="utf-8"))
                    if item.get("fingerprint") == fingerprint or item.get("screen_bucket") == fingerprint:
                        name = str(item.get("screen_file", ""))
                        candidate = root / name
                        if candidate.is_file() and not candidate.is_symlink() and candidate.resolve().parent == root.resolve():
                            return name
                except (OSError, ValueError, TypeError):
                    continue
        except OSError:
            return None
        return None

    def shortest_path(self, start: str, target: str) -> list[dict[str, Any]]:
        if start == target:
            return []
        queue = deque([(start, [])])
        visited = {start}
        while queue:
            current, path = queue.popleft()
            outgoing = sorted(
                (edge for edge in self._edges
                 if edge.get("from_node") == current
                 and int(edge.get("traversal_count", 0)) > 0
                 and not is_blocked_action(edge.get("tap_label", ""))),
                key=lambda item: (-float(item.get("confidence", 0)), -int(item.get("traversal_count", 0))),
            )
            for edge in outgoing:
                next_node = str(edge.get("to_node", ""))
                if next_node in visited:
                    continue
                next_path = path + [dict(edge)]
                if next_node == target:
                    return next_path
                visited.add(next_node)
                queue.append((next_node, next_path))
        return []

    def planned_path(self, start: str, target: str) -> list[dict[str, Any]]:
        """Planning hint over seeded+learned edges.  NOT tap authority:
        every step is stamped verified/unverified, and navigate_to keeps
        using shortest_path (verified traversals only)."""
        if start == target:
            return []
        queue = deque([(start, [])])
        visited = {start}
        while queue:
            current, path = queue.popleft()
            outgoing = sorted(
                (edge for edge in self._edges
                 if edge.get("from_node") == current
                 and not is_blocked_action(edge.get("tap_label", ""))),
                key=lambda item: (not item.get("verified"),
                                  -float(item.get("confidence", 0))),
            )
            for edge in outgoing:
                next_node = str(edge.get("to_node", ""))
                if next_node in visited:
                    continue
                step = {**edge, "verified": bool(edge.get("verified")),
                        "tap_authority": bool(edge.get("verified"))}
                next_path = path + [step]
                if next_node == target:
                    return next_path
                visited.add(next_node)
                queue.append((next_node, next_path))
        return []

    def identify_image(self, image: Image.Image, image_bytes: bytes | None = None) -> dict[str, Any]:
        regions, full_text, ocr_status = _ocr_scan(image)
        classification = self.classify(image, regions)
        visuals = detect_visual_cues(image)
        advice = None
        if classification["confidence"] < 70 and image_bytes:
            try:
                from .local_vlm_advisor import advise_screen
                advice = advise_screen(image_bytes)
                if advice.get("available"):
                    self.record_advisory_hint(advice)
            except Exception:
                advice = {"available": False, "approved": False, "reason": "advisor_unavailable"}
        return {
            **classification, "ocr_status": ocr_status, "ocr_text": full_text[:4000],
            "ocr_regions": regions[:300], "visual_cues": visuals,
            "vlm_advice": advice,
        }

    def teach_anchors(self, label: str, *, screen_dhash: str | None = None,
                      ocr_labels: list[str] | None = None,
                      max_results: int = 5) -> dict[str, Any]:
        """Advisory Teach Mode candidates for routines (audit P5).

        In-process consumer API: a routine may ask where a control was
        taught, but must corroborate on the current frame and verify the
        transition after any tap. Never blind tap authority; spend-like
        labels are filtered inside the consumer.
        """
        with self._lock:
            actions = [dict(item) for item in self._learned_actions]
        return TeachAnchorConsumer(actions).query(
            label, screen_dhash=screen_dhash, ocr_labels=ocr_labels,
            max_results=max_results)


brain = UIBrain()


def _capture_instance(instance_id: str) -> tuple[str, str, bytes]:
    with connect() as db:
        row = db.execute(
            "SELECT emulator_engine,emulator_index,console_path,emulator_state FROM android_instances WHERE id=?",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Android emulator instance not found.")
    if row["emulator_engine"] != "LDPlayer" or row["emulator_index"] is None or not row["console_path"]:
        raise HTTPException(409, "UI Brain ADB navigation currently requires a discovered LDPlayer instance.")
    if row["emulator_state"] != "running":
        raise HTTPException(409, "Launch the LDPlayer slot and Ant Legion before using UI Brain navigation.")
    try:
        adb_path = find_adb_for_console(row["console_path"])
        serial = resolve_ldplayer_adb_serial(row["console_path"], int(row["emulator_index"]), adb_path=adb_path)
        result = run_hidden(
            [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise HTTPException(502, "ADB could not capture the selected emulator screen.") from exc
    image_bytes = result.stdout or b""
    if result.returncode != 0 or not image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(502, "ADB did not return a valid PNG screenshot.")
    return adb_path, serial, image_bytes


def _screen_from_bytes(raw: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            opened.load()
            return opened.convert("RGB")
    except Exception as exc:
        raise HTTPException(422, "The supplied or captured screenshot is not a valid image.") from exc


def _find_ocr_target(regions: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    target = normalize_label(label)
    if not target:
        return None
    candidates = []
    for region in regions:
        value = normalize_label(str(region.get("label", "")))
        if value and (value == target or target in value or value in target):
            candidates.append(region)
    return max(candidates, key=lambda item: float(item.get("confidence", 0)), default=None)


def _adb_tap(adb_path: str, serial: str, x: int, y: int) -> None:
    # Central transport: canonical serial + identity guard + reconnect.
    from .adb_transport import run_adb_command
    result = run_adb_command(
        adb_path, serial,
        ["shell", "input", "tap", str(int(x)), str(int(y))], timeout=5)
    if result.returncode != 0:
        detail = result.stderr
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        raise RuntimeError(str(detail or "ADB tap failed")[:240])


def _adb_back(adb_path: str, serial: str) -> None:
    from .adb_transport import run_adb_command
    result = run_adb_command(
        adb_path, serial, ["shell", "input", "keyevent", "4"], timeout=5)
    if result.returncode != 0:
        detail = result.stderr
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        raise RuntimeError(str(detail or "Android Back failed")[:240])


def _execute_edge(
    adb_path: str, serial: str, image: Image.Image,
    edge: dict[str, Any], regions: list[dict[str, Any]],
) -> None:
    label = str(edge.get("tap_label", ""))
    if is_blocked_action(label):
        raise RuntimeError("Blocked by the Zero-Diamond / Zero-Monetization action guard.")
    normalized_label = re.sub(r"\s+", " ", label.casefold()).strip()
    if normalized_label not in SAFE_BACK_LABELS and normalized_label not in NAVIGATION_EDGE_LABELS:
        raise RuntimeError(
            f"UI Brain learned route refused non-navigation action {label!r}; "
            "spending, dispatch, healing, boost and routine controls must use the central pre-action gate."
        )
    is_dismissal = normalized_label in SAFE_BACK_LABELS
    visible_monetization = any(
        is_blocked_action(str(region.get("label", "")))
        for region in regions
    )
    if visible_monetization and not is_dismissal:
        raise RuntimeError(
            "Monetization content is visible on this screen; only a verified Close/Back action is allowed."
        )
    if label.casefold() in {"android back", "keycode back"}:
        _adb_back(adb_path, serial)
        return
    region = _find_ocr_target(regions, label)
    if region:
        x = int(region["left"] + region["width"] / 2)
        y = int(region["top"] + region["height"] / 2)
        edge["normalized_x"] = x / max(1, image.width)
        edge["normalized_y"] = y / max(1, image.height)
        brain.recalibrate_transition(
            str(edge.get("from_node")), str(edge.get("to_node")), label,
            edge["normalized_x"], edge["normalized_y"],
        )
    elif label.casefold() in {"close x", "x"}:
        cues = detect_visual_cues(image).get("close_x", [])
        if not cues:
            raise RuntimeError("Close X is not visibly detected; refusing a guessed tap.")
        cue = cues[0]
        x = int(cue["left"] + cue["width"] / 2)
        y = int(cue["top"] + cue["height"] / 2)
    else:
        nx, ny = edge.get("normalized_x"), edge.get("normalized_y")
        if nx is None or ny is None:
            raise RuntimeError(f"OCR could not relocate {label!r}; no calibrated coordinate is stored.")
        x, y = int(float(nx) * image.width), int(float(ny) * image.height)
    if not (0 <= x < image.width and 0 <= y < image.height):
        raise RuntimeError("Calibrated action coordinate is outside the live display.")
    _adb_tap(adb_path, serial, x, y)


def traceback_to_nest(instance_id: str, max_hops: int = 5) -> dict[str, Any]:
    """Recover to nest HUD using known close/back edges or safe Android Back."""
    adb_path, serial, raw = _capture_instance(instance_id)
    image = _screen_from_bytes(raw)
    first = brain.identify_image(image, raw)
    current = first["node_id"]
    steps = []
    limit = max(1, min(int(max_hops), 5))
    for hop in range(limit):
        if current == "nest_hud" and first["confidence"] >= 55:
            return {"recovered": True, "node_id": current, "hops": len(steps), "steps": steps}
        if current in {"unknown", "unknown_popup", "nest_hud",
                       "loading_screen", "system_dialog"}:
            # Android Back at the nest HUD / an unclassified frame
            # raises "Would you like to exit the game?" -- never press
            # it there.  Park fail-closed; a human or a proven modal
            # Cancel clears it, never OK/Back.
            steps.append({"action": "parked_no_android_back",
                          "from_node": current,
                          "reason": "exit_game_guard"})
            return {"recovered": current == "nest_hud",
                    "node_id": current, "hops": len(steps),
                    "steps": steps, "reason": "exit_game_guard"}
        graph = brain.graph()
        outgoing = [
            edge for edge in graph["edges"]
            if edge.get("from_node") == current
            and str(edge.get("tap_label", "")).casefold() in SAFE_BACK_LABELS
            and not is_blocked_action(edge.get("tap_label", ""))
        ]
        chosen = None
        for edge in sorted(outgoing, key=lambda item: -float(item.get("confidence", 0))):
            remaining = brain.shortest_path(str(edge.get("to_node")), "nest_hud")
            if edge.get("to_node") == "nest_hud" or remaining:
                chosen = edge
                break
        try:
            if chosen and str(chosen.get("tap_label", "")).casefold() in {
                    "android back", "keycode back"} and current in {
                    "unknown", "unknown_popup", "nest_hud",
                    "loading_screen", "system_dialog"}:
                chosen = None  # exit-game guard: never Back at HUD/unknown
            if chosen:
                regions, _text, _status = _ocr_scan(image)
                origin = current
                _execute_edge(adb_path, serial, image, chosen, regions)
                steps.append({"action": chosen["tap_label"], "from_node": origin, "to_node": chosen["to_node"]})
            elif current in ("unknown", "", None) or float(first.get("confidence") or 0) < 55:
                # Unknown frame may be the nest HUD; Back there opens
                # the quit prompt.  Stop named, tap nothing.
                return {"recovered": False, "node_id": current,
                        "hops": len(steps), "steps": steps,
                        "reason": "unknown_screen_no_back"}
            else:
                _adb_back(adb_path, serial)
                steps.append({"action": "Android Back", "to_node": "pending"})
            time.sleep(.45)
            _adb_path, _serial_value, raw = _capture_instance(instance_id)
            image = _screen_from_bytes(raw)
            first = brain.identify_image(image, raw)
            current = first["node_id"]
            if steps:
                previous = steps[-1]
                if previous["to_node"] == "pending":
                    previous["to_node"] = current
                elif (current in NODE_NAMES
                        and previous.get("from_node") in NODE_NAMES
                        and current == previous.get("to_node")):
                    # Only a traversal that actually landed on the
                    # edge's destination is verified.  Recording the
                    # observed node unconditionally learned a verified
                    # alliance_hub->alliance_hub self-loop (2026-12-25)
                    # while alliance_hub->nest_hud stayed traversal 0.
                    brain.record_transition(
                        previous["from_node"], current, previous["action"], success=True,
                    )
        except Exception as exc:
            steps.append({"action": "recovery_stopped", "error": str(exc)[:180]})
            return {"recovered": False, "node_id": current, "hops": len(steps), "steps": steps}
    return {"recovered": current == "nest_hud", "node_id": current, "hops": len(steps), "steps": steps}


def navigate_to(instance_id: str, target_node: str) -> dict[str, Any]:
    """Pathfind to a learned UI node, recovering to nest first on unknown screens."""
    if target_node not in NODE_NAMES:
        raise HTTPException(422, "target_node is not in the supported UI node catalog.")
    adb_path, serial, raw = _capture_instance(instance_id)
    image = _screen_from_bytes(raw)
    identified = brain.identify_image(image, raw)
    current = identified["node_id"]
    recovered = None
    if current in {"unknown", "unknown_popup", "loading_screen", "system_dialog"} or identified["confidence"] < 55:
        recovered = traceback_to_nest(instance_id, max_hops=5)
        if not recovered.get("recovered"):
            return {"success": False, "reason": "traceback_to_nest_failed", "traceback": recovered}
        adb_path, serial, raw = _capture_instance(instance_id)
        image = _screen_from_bytes(raw)
        identified = brain.identify_image(image, raw)
        current = identified["node_id"]
    path = brain.shortest_path(current, target_node)
    if current != target_node and not path and current != "nest_hud":
        recovered = traceback_to_nest(instance_id, max_hops=5)
        if recovered.get("recovered"):
            adb_path, serial, raw = _capture_instance(instance_id)
            image = _screen_from_bytes(raw)
            identified = brain.identify_image(image, raw)
            current = identified["node_id"]
            path = brain.shortest_path(current, target_node)
    if current != target_node and not path:
        return {
            "success": False, "from_node": current, "target_node": target_node,
            "reason": "no_safe_known_path", "traceback": recovered,
        }
    executed = []
    for edge in path:
        raw = _capture_instance(instance_id)[2]
        image = _screen_from_bytes(raw)
        before = brain.identify_image(image, raw)
        regions, _text, _status = _ocr_scan(image)
        if before["node_id"] in {"unknown", "unknown_popup", "loading_screen", "system_dialog"} or before["confidence"] < 55:
            recovered = traceback_to_nest(instance_id, max_hops=5)
            return {"success": False, "reason": "unexpected_screen_traceback_attempted", "traceback": recovered, "steps": executed}
        try:
            _execute_edge(adb_path, serial, image, edge, regions)
            time.sleep(.45)
            next_raw = _capture_instance(instance_id)[2]
            next_image = _screen_from_bytes(next_raw)
            after = brain.identify_image(next_image, next_raw)
            success = after["node_id"] == edge["to_node"]
            brain.record_transition(
                edge["from_node"], edge["to_node"], edge["tap_label"],
                edge.get("normalized_x"), edge.get("normalized_y"), success=success,
            )
            executed.append({
                "from_node": edge["from_node"], "to_node": edge["to_node"],
                "tap_label": edge["tap_label"], "confidence": edge.get("confidence", 0),
                "observed_node": after["node_id"], "success": success,
            })
            if not success:
                recovered = traceback_to_nest(instance_id, max_hops=5)
                return {"success": False, "reason": "transition_not_observed", "steps": executed, "traceback": recovered}
        except Exception as exc:
            brain.record_transition(
                edge["from_node"], edge["to_node"], edge["tap_label"],
                edge.get("normalized_x"), edge.get("normalized_y"), success=False,
            )
            return {"success": False, "reason": str(exc)[:240], "steps": executed}
    return {"success": True, "from_node": identified["node_id"], "target_node": target_node, "steps": executed}


class InstanceRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)


class TransitionRequest(BaseModel):
    from_node: str
    to_node: str
    tap_label: str = Field(min_length=1, max_length=80)
    normalized_x: float | None = Field(default=None, ge=0, le=1)
    normalized_y: float | None = Field(default=None, ge=0, le=1)
    success: bool = True


class NavigateRequest(InstanceRequest):
    target_node: str


class PanRequest(InstanceRequest):
    direction: str


class SpiralRequest(InstanceRequest):
    max_rings: int = Field(default=3, ge=1, le=6)


class ScrollRequest(InstanceRequest):
    target_labels: list[str] = Field(min_length=1, max_length=12)
    direction: str = "down"
    max_swipes: int = Field(default=6, ge=1, le=10)


@router.get("/graph")
def get_ui_graph():
    return brain.graph()


def identify_current_screen(instance_id: str) -> dict[str, Any]:
    """Capture and classify the currently visible emulator frame."""
    _adb, _serial, raw = _capture_instance(instance_id)
    image = _screen_from_bytes(raw)
    return brain.identify_image(image, raw)


@router.post("/identify")
def identify_live_screen(payload: InstanceRequest):
    return identify_current_screen(payload.instance_id)


class TeachActionRequest(InstanceRequest):
    label: str = Field(min_length=1, max_length=60)
    x_pct: float = Field(ge=0, le=1)
    y_pct: float = Field(ge=0, le=1)


@router.post("/teach")
def teach_live_action(payload: TeachActionRequest):
    """Save an exact 64x64 template at a normalized coordinate on a fresh live screen."""
    label = payload.label.strip()
    if not label or is_blocked_action(label):
        raise HTTPException(422, "That action label is blank or blocked by the safety policy.")
    _adb_path, _serial, raw = _capture_instance(payload.instance_id)
    image = _screen_from_bytes(raw)
    if image.width < 64 or image.height < 64:
        raise HTTPException(422, "The live screen must be at least 64x64 pixels to teach a template.")

    center_x = min(image.width - 1, max(0, round(payload.x_pct * (image.width - 1))))
    center_y = min(image.height - 1, max(0, round(payload.y_pct * (image.height - 1))))
    left = min(max(0, center_x - 32), image.width - 64)
    top = min(max(0, center_y - 32), image.height - 64)
    crop = image.crop((left, top, left + 64, top + 64))
    screen_hash = dhash(image)
    template_hash = dhash(crop)

    library_root = brain.db_path.parent / "harvested_templates"
    buttons_dir = library_root / "buttons"
    if library_root.is_symlink():
        raise HTTPException(422, "Harvest Library root cannot be a symlink.")
    library_root.mkdir(parents=True, exist_ok=True)
    if buttons_dir.is_symlink():
        raise HTTPException(422, "Harvested button folder cannot be a symlink.")
    buttons_dir.mkdir(parents=True, exist_ok=True)
    if buttons_dir.resolve().parent != library_root.resolve():
        raise HTTPException(422, "Harvested button folder escaped its library root.")

    slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")[:28] or "action"
    suffix = uuid4().hex[:12]
    button_name = f"teach_{slug}_{suffix}.png"
    metadata_name = f"teach_{slug}_{suffix}.json"
    button_path = buttons_dir / button_name
    metadata_path = buttons_dir / metadata_name
    if button_path.is_symlink() or metadata_path.is_symlink():
        raise HTTPException(422, "Teach Mode cannot overwrite a symbolic-link destination.")
    buffer = io.BytesIO()
    crop.save(buffer, format="PNG", optimize=True)
    metadata = {
        "kind": "taught_action_template",
        "label": label,
        "instance_id": payload.instance_id,
        "recorded_at": _utc_now(),
        "button_file": button_name,
        "template_file": button_name,
        "metadata_file": metadata_name,
        "x_pct": round(float(payload.x_pct), 6),
        "y_pct": round(float(payload.y_pct), 6),
        "screen_dhash": screen_hash,
        "template_dhash": template_hash,
        "screen_width": image.width,
        "screen_height": image.height,
        "crop": {"left": left, "top": top, "width": 64, "height": 64},
    }
    created_button = False
    try:
        with button_path.open("xb") as stream:
            stream.write(buffer.getvalue())
        created_button = True
        with metadata_path.open("x", encoding="utf-8") as stream:
            json.dump(metadata, stream, ensure_ascii=False, indent=2)
        saved = brain.record_taught_action(metadata)
    except FileExistsError as exc:
        if created_button:
            button_path.unlink(missing_ok=True)
        raise HTTPException(409, "Teach Mode could not create its unique template file; click Save again.") from exc
    except Exception as exc:
        if created_button:
            button_path.unlink(missing_ok=True)
        if metadata_path.exists() and not metadata_path.is_symlink():
            metadata_path.unlink(missing_ok=True)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(500, "The taught action could not be persisted.") from exc
    spatial_landmark = {"saved": False, "reason": "spatial_enrichment_unavailable"}
    try:
        from .vision_intelligence_v3 import vision_v3
        ocr_regions, _ocr_text, _ocr_status = _ocr_scan(image)
        spatial_landmark = vision_v3.register_taught_action(
            saved, image, ocr_regions, brain=brain,
        )
    except Exception as exc:
        # Teach Mode remains successful even if optional spatial enrichment is unavailable.
        spatial_landmark = {"saved": False, "reason": type(exc).__name__}
    return {
        "success": True,
        "action": saved,
        "spatial_landmark": spatial_landmark,
        "node": brain.graph()["nodes"].get(saved["node_id"]),
        "template_size": [64, 64],
        "directory": "data/harvested_templates/buttons/",
    }


@router.get("/teach/anchors")
def teach_anchor_candidates(label: str, screen_dhash: str | None = None,
                            ocr_labels: str | None = None):
    """Advisory-only Teach Mode candidates; never tap authority."""
    labels = [item.strip() for item in (ocr_labels or "").split(",") if item.strip()]
    return brain.teach_anchors(label, screen_dhash=screen_dhash, ocr_labels=labels)


def _failure_dataset() -> FailureDataset:
    # Same root the executor auto-labeler writes to: the env override when
    # set, otherwise beside the database (brain.db_path).
    import os
    override = os.getenv("MONKEY_BOT_FAILURE_DATASET_DIR", "").strip()
    if override:
        return FailureDataset(Path(override).expanduser())
    return FailureDataset(brain.db_path.parent / "failure_dataset")


class FailureLabelRequest(BaseModel):
    routine: str = Field(min_length=1, max_length=80)
    scene: str = Field(min_length=1, max_length=80)
    correct_control: str = Field(min_length=1, max_length=80)
    x_pct: float = Field(ge=0, le=1)
    y_pct: float = Field(ge=0, le=1)
    instance_id: str | None = Field(default=None, max_length=120)
    failure_code: str = Field(default="", max_length=120)
    expected_outcome: str = Field(default="", max_length=240)
    notes: str = Field(default="", max_length=500)
    label_kind: str = "correct_control"
    verified: bool = False


@router.post("/failure-labels")
def create_failure_label(payload: FailureLabelRequest):
    """Optional manual correction/verification of an auto-labeled failure.

    Labeling itself is automatic on every routine failure; this endpoint
    exists only so a human can verify a golden case or name the correct
    control. With instance_id, captures the live frame; without, stores
    the label alone. Spend-like controls can only be labeled do_not_tap.
    """
    screenshot = None
    if payload.instance_id:
        screenshot = _capture_instance(payload.instance_id)[2]
    try:
        return _failure_dataset().add_label(
            routine=payload.routine, scene=payload.scene,
            correct_control=payload.correct_control,
            x_pct=payload.x_pct, y_pct=payload.y_pct,
            failure_code=payload.failure_code,
            expected_outcome=payload.expected_outcome, notes=payload.notes,
            label_kind=payload.label_kind, verified=payload.verified,
            screenshot_bytes=screenshot)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/failure-labels")
def list_failure_labels():
    """Auto-labeled failures (every routine failure) + manual corrections."""
    dataset = _failure_dataset()
    labels = dataset.list_labels()
    return {"labels": labels, **dataset.counts(),
            "automatic": True,
            "note": "Routine failures are labeled automatically; manual "
                    "labels are optional corrections only."}


@router.get("/failure-labels/export")
def export_failure_evidence():
    """Secret-scrubbed incident-evidence bundle (relay P6 payload)."""
    return StreamingResponse(
        io.BytesIO(_failure_dataset().export_evidence_bundle()),
        media_type="application/zip",
        headers={"Content-Disposition":
                 'attachment; filename="monkeybot-incident-evidence.zip"'})


@router.get("/xray-polling-policy")
def get_xray_polling_policy(routine_running: bool = False,
                            teach_mode: bool = False):
    """Frontend polls this: pause X-Ray while a routine runs."""
    return xray_polling_policy(routine_running=routine_running,
                               teach_mode=teach_mode)


@router.get("/classify")
def classify_harvested_screen(screen_file: str):
    if Path(screen_file).name != screen_file or not screen_file.lower().endswith(".png"):
        raise HTTPException(422, "screen_file must be a plain PNG filename.")
    root = brain.db_path.parent / "harvested_templates" / "screens"
    candidate = root / screen_file
    try:
        if root.is_symlink() or candidate.is_symlink() or candidate.resolve(strict=True).parent != root.resolve():
            raise HTTPException(404, "Harvested screen not found.")
        raw = candidate.read_bytes()
    except OSError as exc:
        raise HTTPException(404, "Harvested screen not found.") from exc
    image = _screen_from_bytes(raw)
    return brain.identify_image(image, raw)


@router.post("/transition")
def add_transition(payload: TransitionRequest):
    try:
        return brain.record_transition(
            payload.from_node, payload.to_node, payload.tap_label,
            payload.normalized_x, payload.normalized_y, success=payload.success,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/traceback")
def api_traceback(payload: InstanceRequest):
    return traceback_to_nest(payload.instance_id, max_hops=5)


@router.post("/navigate")
def api_navigate(payload: NavigateRequest):
    return navigate_to(payload.instance_id, payload.target_node)


def _screen_dimensions(instance_id: str) -> tuple[str, str, int, int]:
    adb_path, serial, raw = _capture_instance(instance_id)
    image = _screen_from_bytes(raw)
    return adb_path, serial, image.width, image.height


@router.post("/pan")
def api_pan(payload: PanRequest):
    adb_path, serial, width, height = _screen_dimensions(payload.instance_id)
    try:
        return pan_world_map(adb_path, serial, payload.direction, width, height)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _inspect_world_frame(frame: Image.Image) -> list[dict[str, Any]]:
    regions, full_text, _status = _ocr_scan(frame)
    cues = detect_visual_cues(frame)
    banners = cues.get("occupied_tiles", [])
    if cues.get("incoming_attack", {}).get("alert"):
        return []
    searchable = ("food", "leaf", "water", "fungus", "predator nest", "rally")
    candidates = []
    for region in regions:
        label = str(region.get("label", "")).strip()
        normalized = normalize_label(label)
        if not any(term.replace(" ", "") in normalized for term in searchable):
            continue
        level_match = re.search(r"lv\s*([1-7])", full_text, re.IGNORECASE)
        if "predator" not in normalized and "rally" not in normalized and not level_match:
            continue
        left = max(0, int(region["left"] - region["width"] * .7))
        top = max(0, int(region["top"] - region["height"] * 1.3))
        box = {
            "left": left, "top": top,
            "width": min(frame.width - left, int(region["width"] * 2.4)),
            "height": min(frame.height - top, int(region["height"] * 3.0)),
        }
        right, bottom = box["left"] + box["width"], box["top"] + box["height"]
        occupied = any(
            item["left"] < right and item["left"] + item["width"] > left
            and item["top"] < bottom and item["top"] + item["height"] > top
            for item in banners
        )
        candidates.append({
            "label": label, "resource_text": full_text[:300],
            "level": int(level_match.group(1)) if level_match else None,
            "box": box, "occupied": occupied, "unoccupied": not occupied,
        })
    return candidates


@router.post("/spiral")
def api_spiral(payload: SpiralRequest):
    adb_path, serial, width, height = _screen_dimensions(payload.instance_id)
    capture = lambda: _screen_from_bytes(_capture_instance(payload.instance_id)[2])
    result = spiral_search_world_map(
        adb_path, serial, width, height, capture=capture,
        inspect=_inspect_world_frame, max_rings=payload.max_rings,
        pause_seconds=.2,
    )
    recentered = []
    if result.get("visited"):
        recentered = reverse_pan_path(
            adb_path, serial, width, height, result["visited"],
        )
    return {
        **result, "recentered": bool(recentered),
        "recenter_swipes": len(recentered),
        "note": "Map panning and OCR search only; no gather or rally march is launched. Occupied nameplates and incoming-attack borders are rejected.",
    }


@router.post("/scroll")
def api_scroll(payload: ScrollRequest):
    adb_path, serial, width, height = _screen_dimensions(payload.instance_id)

    def capture():
        latest = _capture_instance(payload.instance_id)[2]
        return _screen_from_bytes(latest)

    def read_labels(frame):
        labels, _text, _status = _ocr_scan(frame)
        return [str(item.get("label", "")) for item in labels]

    try:
        return scroll_menu_until_target(
            adb_path, serial, width, height, payload.target_labels,
            capture=capture, read_labels=read_labels,
            direction=payload.direction, max_swipes=payload.max_swipes,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/brain-pack/export")
def export_brain_pack():
    library_root = brain.db_path.parent / "harvested_templates"
    buffer = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("ui_graph.json", json.dumps(brain.graph(), ensure_ascii=False, indent=2))
        for folder in ("screens", "buttons"):
            source = library_root / folder
            if source.is_symlink() or not source.is_dir():
                continue
            for path in source.iterdir():
                if path.is_symlink() or not path.is_file() or path.suffix.lower() not in {".png", ".json"}:
                    continue
                if path.resolve().parent != source.resolve():
                    continue
                size = path.stat().st_size
                total += size
                if total > 120 * 1024 * 1024:
                    raise HTTPException(413, "Harvest Library exceeds the 120 MiB Brain Pack export limit.")
                archive.write(path, f"harvested_templates/{folder}/{path.name}")
    buffer.seek(0)
    return StreamingResponse(
        buffer, media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="monkeybot-brain-pack.zip"'},
    )


@router.post("/brain-pack/import")
async def import_brain_pack(request: Request):
    raw = await request.body()
    if not raw or len(raw) > 120 * 1024 * 1024:
        raise HTTPException(413, "Brain Pack must be a ZIP no larger than 120 MiB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise HTTPException(422, "The uploaded Brain Pack is not a valid ZIP archive.") from exc
    root = brain.db_path.parent / "harvested_templates"
    if root.is_symlink():
        raise HTTPException(422, "Harvest Library root cannot be a symlink.")
    root.mkdir(parents=True, exist_ok=True)
    safe_root = root.resolve()
    for folder in ("screens", "buttons"):
        directory = root / folder
        if directory.is_symlink():
            raise HTTPException(422, "Harvest Library folders cannot be symlinks.")
        directory.mkdir(parents=True, exist_ok=True)
        if directory.resolve().parent != safe_root:
            raise HTTPException(422, "Harvest Library folder escaped its root.")
    graph_data = None
    assets: list[tuple[str, bytes]] = []
    total_uncompressed = 0
    try:
        for info in archive.infolist():
            if info.is_dir():
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise HTTPException(422, "Symlinks are not allowed in a Brain Pack.")
            name = PurePosixPath(info.filename)
            if name.is_absolute() or ".." in name.parts or "\\" in info.filename:
                raise HTTPException(422, "The Brain Pack contains an unsafe path.")
            total_uncompressed += info.file_size
            if total_uncompressed > 160 * 1024 * 1024:
                raise HTTPException(413, "The uncompressed Brain Pack exceeds 160 MiB.")
            if info.filename == "ui_graph.json":
                if info.file_size > 4 * 1024 * 1024:
                    raise HTTPException(413, "The UI graph JSON is too large.")
                graph_data = json.loads(archive.read(info))
                continue
            parts = name.parts
            if len(parts) != 3 or parts[0] != "harvested_templates" or parts[1] not in {"screens", "buttons"}:
                continue
            if Path(parts[2]).name != parts[2] or Path(parts[2]).suffix.lower() not in {".png", ".json"}:
                continue
            if info.file_size > 12 * 1024 * 1024:
                raise HTTPException(413, "An imported template exceeds the 12 MiB per-file limit.")
            assets.append((f"{parts[1]}/{parts[2]}", archive.read(info)))
    except (ValueError, KeyError, OSError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, "The Brain Pack contents could not be validated.") from exc
    imported = skipped = 0
    name_map: dict[str, str] = {}
    for relative, data in assets:
        folder, filename = relative.split("/", 1)
        digest = hashlib.sha256(data).hexdigest()
        destination_name = f"brain_{digest[:12]}_{filename}"
        destination = root / folder / destination_name
        destination_dir = destination.parent
        if destination_dir.is_symlink() or destination_dir.resolve().parent != root.resolve():
            raise HTTPException(422, "Brain Pack destination is outside the Harvest Library.")
        if destination.is_symlink():
            raise HTTPException(422, "Brain Pack destination cannot overwrite a symlink.")
        if destination.exists():
            skipped += 1
        else:
            destination.write_bytes(data)
            imported += 1
        name_map[filename] = destination_name
    for relative, data in assets:
        folder, filename = relative.split("/", 1)
        if folder not in {"screens", "buttons"} or not filename.endswith(".json"):
            continue
        try:
            metadata = json.loads(data)
            changed = False
            for field in ("screen_file", "button_file", "template_file", "metadata_file"):
                old_name = str(metadata.get(field) or "")
                if old_name in name_map and name_map[old_name] != old_name:
                    metadata[field] = name_map[old_name]
                    changed = True
            if changed:
                target = root / folder / name_map[filename]
                if target.is_symlink() or target.resolve().parent != (root / folder).resolve():
                    continue
                target.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        except (ValueError, OSError, TypeError):
            continue
    if isinstance(graph_data, dict) and graph_data.get("version") == 1:
        nodes = graph_data.get("nodes", {})
        if isinstance(nodes, dict):
            for key, value in nodes.items():
                learned_node = bool(re.fullmatch(r"learned_screen_[0-9a-f]{16}", str(key)))
                if (key not in NODE_NAMES and not learned_node) or not isinstance(value, dict):
                    continue
                existing = brain._nodes.get(key, {})
                merged = dict(existing)
                allowed_fields = (
                    "fingerprint", "fingerprints", "confidence", "anchors", "width",
                    "height", "learned_at", "updated_at",
                ) + (("learned_action_ids", "source") if learned_node else ())
                merged.update({item: value[item] for item in allowed_fields if item in value})
                merged["fingerprints"] = list(dict.fromkeys(
                    list(existing.get("fingerprints", [])) + list(value.get("fingerprints", []))
                ))[-30:]
                brain._nodes[key] = merged
        edges = graph_data.get("edges", [])
        if isinstance(edges, list):
            for edge in edges[:5000]:
                if not isinstance(edge, dict):
                    continue
                try:
                    if edge.get("from_node") not in NODE_NAMES or edge.get("to_node") not in NODE_NAMES:
                        continue
                    brain.record_transition(
                        edge["from_node"], edge["to_node"], str(edge.get("tap_label", "")),
                        edge.get("normalized_x"), edge.get("normalized_y"), success=True,
                    )
                except (ValueError, TypeError):
                    continue
        actions = graph_data.get("learned_actions", [])
        if isinstance(actions, list):
            for item in actions[:1000]:
                if not isinstance(item, dict):
                    continue
                imported_action = dict(item)
                for field in ("button_file", "template_file", "metadata_file"):
                    old_name = str(imported_action.get(field) or "")
                    if old_name in name_map:
                        imported_action[field] = name_map[old_name]
                if not brain._valid_learned_action(imported_action):
                    continue
                button_path = root / "buttons" / imported_action["button_file"]
                if (
                    button_path.is_symlink() or not button_path.is_file()
                    or button_path.resolve().parent != (root / "buttons").resolve()
                ):
                    continue
                action_id = str(imported_action.get("action_id") or "")
                brain._learned_actions = [
                    existing for existing in brain._learned_actions
                    if existing.get("action_id") != action_id
                ]
                brain._learned_actions.append(imported_action)
            brain._learned_actions = brain._learned_actions[-1000:]
        brain._persist()
    return {
        "success": True, "assets_imported": imported, "assets_deduplicated": skipped,
        "nodes": len(brain._nodes), "edges": len(brain._edges),
    }
