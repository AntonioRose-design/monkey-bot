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

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from PIL import Image

from .database import connect, database_path
from .emulator_scanner import find_adb_for_console, resolve_ldplayer_adb_serial
from .process_utils import run_hidden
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
    "alliance_shop": ("alliance shop", "alliance coin", "weekly discount", "stock", "exchange"),
    "katydid_quiz": ("katydid", "quiz", "question", "answer", "katydid quiz"),
    "event_center": ("event center", "regular events", "holiday events", "upcoming events", "event rewards"),
    "hatchery": ("hatchery", "hatch", "egg", "incubate", "ant egg"),
    "world_map": ("world map", "coordinates", "gather", "food", "leaf", "water", "fungus"),
    "unknown_popup": ("reconnect", "connection lost", "network error", "tap to continue", "try again"),
}
NODE_NAMES = tuple(NODE_ANCHORS)
SAFE_BACK_LABELS = {"close x", "close", "back", "x", "android back", "keycode back"}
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


def _ocr_scan(image: Image.Image) -> tuple[list[dict[str, Any]], str, str]:
    """Return OCR boxes in pixels and the joined text; missing Tesseract is harmless."""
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
            nodes = payload.get("nodes", {})
            edges = payload.get("edges", [])
            if isinstance(nodes, dict):
                self._nodes = {key: value for key, value in nodes.items() if key in NODE_NAMES and isinstance(value, dict)}
            if isinstance(edges, list):
                self._edges = [item for item in edges if isinstance(item, dict)]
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
        if not self.graph_path.exists():
            self._persist()

    def _persist(self) -> None:
        payload = {"version": 1, "updated_at": _utc_now(), "nodes": self._nodes, "edges": self._edges}
        data = json.dumps(payload, ensure_ascii=False, indent=2)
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
        finally:
            try:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            except OSError:
                pass
        with connect(self.db_path) as db:
            for node_id, node in self._nodes.items():
                db.execute(
                    "INSERT INTO ui_brain_nodes(node_id,payload_json,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(node_id) DO UPDATE SET payload_json=excluded.payload_json,updated_at=excluded.updated_at",
                    (node_id, json.dumps(node, ensure_ascii=False), node.get("updated_at", _utc_now())),
                )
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
                "learned_at": previous.get("learned_at") or _utc_now(),
                "updated_at": _utc_now(),
            }
            self._nodes[node_id] = record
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
                edge = {
                    "from_node": from_node, "to_node": to_node, "tap_label": label,
                    "normalized_x": normalized_x, "normalized_y": normalized_y,
                    "traversal_count": 0, "successes": 0, "failures": 0, "confidence": 0,
                }
                self._edges.append(edge)
            edge["traversal_count"] = int(edge.get("traversal_count", 0)) + 1
            edge["successes" if success else "failures"] = int(edge.get("successes" if success else "failures", 0)) + 1
            edge["confidence"] = round(100 * edge["successes"] / max(1, edge["traversal_count"]), 2)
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
    result = run_hidden(
        [adb_path, "-s", serial, "shell", "input", "tap", str(int(x)), str(int(y))],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=5, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(str(result.stderr or "ADB tap failed")[:240])


def _adb_back(adb_path: str, serial: str) -> None:
    result = run_hidden(
        [adb_path, "-s", serial, "shell", "input", "keyevent", "4"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=5, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(str(result.stderr or "Android Back failed")[:240])


def _execute_edge(
    adb_path: str, serial: str, image: Image.Image,
    edge: dict[str, Any], regions: list[dict[str, Any]],
) -> None:
    label = str(edge.get("tap_label", ""))
    if is_blocked_action(label):
        raise RuntimeError("Blocked by the Zero-Diamond / Zero-Monetization action guard.")
    is_dismissal = label.casefold() in SAFE_BACK_LABELS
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
            if chosen:
                regions, _text, _status = _ocr_scan(image)
                origin = current
                _execute_edge(adb_path, serial, image, chosen, regions)
                steps.append({"action": chosen["tap_label"], "from_node": origin, "to_node": chosen["to_node"]})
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
                elif current in NODE_NAMES and previous.get("from_node") in NODE_NAMES:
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
    if current in {"unknown", "unknown_popup"} or identified["confidence"] < 55:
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
        if before["node_id"] == "unknown_popup" or before["confidence"] < 55:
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
        if folder != "screens" or not filename.endswith(".json"):
            continue
        try:
            metadata = json.loads(data)
            old_screen = str(metadata.get("screen_file", ""))
            if old_screen in name_map:
                metadata["screen_file"] = name_map[old_screen]
                target_name = name_map[filename]
                target = root / "screens" / target_name
                target.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        except (ValueError, OSError, TypeError):
            continue
    if isinstance(graph_data, dict) and graph_data.get("version") == 1:
        nodes = graph_data.get("nodes", {})
        if isinstance(nodes, dict):
            for key, value in nodes.items():
                if key not in NODE_NAMES or not isinstance(value, dict):
                    continue
                existing = brain._nodes.get(key, {})
                merged = dict(existing)
                merged.update({
                    item: value[item] for item in (
                        "fingerprint", "fingerprints", "confidence", "anchors",
                        "width", "height", "learned_at", "updated_at",
                    ) if item in value
                })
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
                        edge.get("normalized_x"), edge.get("normalized_y"),
                        success=True,
                    )
                except (ValueError, TypeError):
                    continue
        brain._persist()
    return {
        "success": True, "assets_imported": imported, "assets_deduplicated": skipped,
        "nodes": len(brain._nodes), "edges": len(brain._edges),
    }
