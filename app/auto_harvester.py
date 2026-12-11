"""Automatic ADB screen harvesting and optional OCR button-template extraction."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from .database import database_path
from .emulator_scanner import (
    _adb_port_from_serial, find_adb_for_console, resolve_ldplayer_adb_serial,
)
from .execution_logs import record_execution_log
from .process_utils import run_hidden

CLICKABLE_LABELS = {
    "free": "Free",
    "claim": "Claim",
    "hatch": "Hatch",
    "train": "Train",
    "gather": "Gather",
    "search": "Search",
    "march": "March",
    "shield": "Shield",
    "heal": "Heal",
    "help": "Help",
    "close": "Close X",
    "x": "Close X",
    "closex": "Close X",
    "back": "Back",
    "ants": "Ants",
    "alliance": "Alliance",
    "mail": "Mail",
    "bag": "Bag",
    "quest": "Quest",
    "events": "Events",
    "worldmap": "World Map",
    "queen": "Queen",
    "hatchery": "Hatchery",
    "healingpool": "Healing Pool",
    "barracks": "Barracks",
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


def canonical_button_label(value: str) -> str | None:
    normalized = re.sub(r"[^a-z0-9]", "", str(value or "").casefold())
    return CLICKABLE_LABELS.get(normalized)


HUD_EXPLORATION_TARGETS = ("Ants", "Alliance", "Mail", "Bag", "Quest", "Events", "World Map")
BUILDING_EXPLORATION_TARGETS = ("Queen", "Hatchery", "Daisy", "Snail", "Peanut", "Healing Pool", "Barracks")
EXPLORE_TARGETS = HUD_EXPLORATION_TARGETS + BUILDING_EXPLORATION_TARGETS
UNSAFE_EXPLORATION_LABELS = frozenset({"Diamond", "Purchase", "Spend", "Confirm"})


def _fingerprint(image: Image.Image) -> str:
    """Return a 64-bit difference hash (dHash) that tolerates small visual changes."""
    sample = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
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


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


@dataclass
class _ExplorationWorker:
    instance_id: str
    adb_path: str
    adb_serial: str
    thread: threading.Thread | None = None
    state: str = "starting"
    targets_total: int = len(EXPLORE_TARGETS)
    targets_visited: int = 0
    targets_skipped: int = 0
    screens_saved: int = 0
    buttons_saved: int = 0
    current_target: str | None = None
    last_error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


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
    last_capture_at: str | None = None
    last_fingerprint: str | None = None
    last_error: str | None = None
    ocr_status: str = "not_checked"
    adb_serial: str | None = None


class AutoHarvester:
    """One background capture worker per selected LDPlayer instance."""

    def __init__(self, root: Path | None = None) -> None:
        data_root = root or (database_path().expanduser().resolve().parent / "harvested_templates")
        self.root = Path(data_root)
        self.screens_dir = self.root / "screens"
        self.buttons_dir = self.root / "buttons"
        self.screens_dir.mkdir(parents=True, exist_ok=True)
        self.buttons_dir.mkdir(parents=True, exist_ok=True)
        self._workers: dict[str, _Worker] = {}
        self._explorers: dict[str, _ExplorationWorker] = {}
        self._known_screen_hashes: set[str] = set()
        self._screen_buckets_by_file: dict[str, str] = {}
        self._button_keys: set[tuple[str, str]] = set()
        self._lock = threading.RLock()
        self._load_existing_catalog()

    def _load_existing_catalog(self) -> None:
        """Index older and current library files so deduplication survives restarts."""
        canonical_buckets: list[str] = []
        for screen_path in sorted(self.screens_dir.glob("*.png"), key=lambda item: item.name):
            try:
                with Image.open(screen_path) as opened:
                    opened.load()
                    bucket_hash = _fingerprint(opened)
            except (OSError, ValueError):
                continue
            self._known_screen_hashes.add(bucket_hash)
            canonical = next(
                (item for item in canonical_buckets if _hamming_distance(bucket_hash, item) <= 10),
                None,
            )
            if canonical is None:
                canonical = bucket_hash
                canonical_buckets.append(canonical)
            self._screen_buckets_by_file[screen_path.name] = canonical
            sidecar = screen_path.with_suffix(".json")
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            for button in data.get("buttons", []):
                normalized = _normalized_button_label(button.get("label", ""))
                if normalized:
                    self._button_keys.add((normalized, canonical))

    @staticmethod
    def _quiet_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    @staticmethod
    def _serial(value: str | int) -> str:
        return str(value).strip() if isinstance(value, str) else f"127.0.0.1:{int(value)}"

    def _device_is_running(self, adb_path: str, adb_serial: str | int) -> bool:
        """Check adb devices -l and require this exact serial to be attached as a device."""
        serial = self._serial(adb_serial)
        try:
            result = run_hidden(
                [adb_path, "devices", "-l"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=3, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if result.returncode != 0:
            return False
        for line in (result.stdout or "").splitlines():
            fields = line.strip().split()
            if len(fields) >= 2 and fields[0] == serial:
                return fields[1] == "device"
        return False

    def _capture_png(self, adb_path: str, adb_serial: str | int) -> bytes:
        """Capture a raw PNG from the selected, already-resolved ADB serial."""
        serial = self._serial(adb_serial)
        try:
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
        roots = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path(r"C:\Program Files"),
            Path(r"C:\Program Files (x86)"),
        ]
        candidates = [root / "Tesseract-OCR" / "tesseract.exe" for root in roots]
        return next((str(path) for path in candidates if path.is_file()), None)

    def _ocr_scan(self, image: Image.Image) -> tuple[list[dict[str, Any]], str, str]:
        try:
            import pytesseract
            from pytesseract import Output
        except ImportError:
            return [], "", "pytesseract_not_installed"

        command = self._tesseract_command()
        if command:
            pytesseract.pytesseract.tesseract_cmd = command
        else:
            return [], "", "tesseract_executable_not_found"

        try:
            data = pytesseract.image_to_data(
                image,
                lang="eng",
                config="--psm 11",
                output_type=Output.DICT,
            )
        except Exception as exc:
            return [], "", f"ocr_unavailable: {str(exc)[:180]}"

        words: list[dict[str, Any]] = []
        grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
        for index, raw_text in enumerate(data.get("text", [])):
            text = str(raw_text or "").strip()
            if not text:
                continue
            try:
                confidence = float(data.get("conf", [])[index])
                left = int(data.get("left", [])[index])
                top = int(data.get("top", [])[index])
                width = int(data.get("width", [])[index])
                height = int(data.get("height", [])[index])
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
        return detections, full_text, "available"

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

        regions, full_text, ocr_status = self._ocr_scan(image)
        for region in regions:
            region["template_score"] = self._template_score(instance_id, image, region)
        return {
            "image": image,
            "regions": regions,
            "text": full_text,
            "ocr_status": ocr_status,
            "fingerprint": _fingerprint(image),
        }

    def _template_score(self, instance_id: str, image: Image.Image, region: dict[str, Any]) -> float | None:
        from PIL import ImageChops, ImageOps, ImageStat

        label = str(region.get("label") or "")
        label_slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
        # Screen buckets are global, so templates must be reusable across emulator slots.
        templates = sorted(self.buttons_dir.glob(f"*_{label_slug}_*.png"))
        if not templates:
            return None
        pad_x = max(8, int(region["width"] * 0.22))
        pad_y = max(8, int(region["height"] * 0.35))
        left = max(0, int(region["left"]) - pad_x)
        top = max(0, int(region["top"]) - pad_y)
        right = min(image.width, int(region["left"]) + int(region["width"]) + pad_x)
        bottom = min(image.height, int(region["top"]) + int(region["height"]) + pad_y)
        if right <= left or bottom <= top:
            return None
        live = image.crop((left, top, right, bottom)).convert("L")
        live = ImageOps.fit(live, (64, 64), method=Image.Resampling.LANCZOS)
        best = 0.0
        for path in templates[-20:]:
            try:
                with Image.open(path) as opened:
                    template = ImageOps.fit(opened.convert("L"), (64, 64), method=Image.Resampling.LANCZOS)
                difference = ImageChops.difference(live, template)
                score = 1.0 - (sum(ImageStat.Stat(difference).mean) / (255.0 * len(ImageStat.Stat(difference).mean)))
                best = max(best, score)
            except (OSError, ValueError):
                continue
        return round(best, 3) if templates else None

    def _process_frame(
        self,
        instance_id: str,
        png_bytes: bytes,
        regions_override: list[dict[str, Any]] | None = None,
        ocr_status_override: str | None = None,
    ) -> dict[str, Any] | None:
        from io import BytesIO

        try:
            with Image.open(BytesIO(png_bytes)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception as exc:
            raise RuntimeError("Captured screen image could not be decoded.") from exc

        fingerprint = _fingerprint(image)
        with self._lock:
            if any(_hamming_distance(fingerprint, known) <= 10
                   for known in self._known_screen_hashes):
                return None
            self._known_screen_hashes.add(fingerprint)

        captured_at = datetime.now(timezone.utc).isoformat()
        stamp = _stamp()
        safe_instance = re.sub(r"[^a-zA-Z0-9_-]", "_", instance_id)[:48] or "instance"
        screen_name = f"{safe_instance}_{stamp}_{fingerprint[:12]}.png"
        screen_path = self.screens_dir / screen_name
        try:
            image.save(screen_path, format="PNG", optimize=True)
        except Exception:
            with self._lock:
                self._known_screen_hashes.discard(fingerprint)
            raise

        if regions_override is None:
            regions, ocr_status = self._ocr_regions(image)
        else:
            regions = regions_override
            ocr_status = ocr_status_override or "available"
        button_records: list[dict[str, Any]] = []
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
            "width": image.width,
            "height": image.height,
            "ocr_status": ocr_status,
            "button_count": len(button_records),
            "buttons": button_records,
        }
        sidecar = screen_path.with_suffix(".json")
        sidecar.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        with self._lock:
            self._screen_buckets_by_file[screen_name] = fingerprint
            worker = self._workers.get(instance_id)
            if worker is not None:
                worker.last_fingerprint = fingerprint
                worker.screens_harvested += 1
                worker.buttons_harvested += len(button_records)
                worker.last_capture_at = captured_at
                worker.ocr_status = ocr_status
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
                    result = self._process_frame(worker.instance_id, png)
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
            if existing and existing.thread and existing.thread.is_alive():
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
        with self._lock:
            worker = self._workers.get(instance_id)
            if worker is None:
                return {"instance_id": instance_id, "active": False, "state": "stopped"}
            worker.stop_event.set()
            thread = worker.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        return self.status(instance_id)

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            for worker in workers:
                worker.stop_event.set()
            explorers = list(self._explorers.values())
        for worker in workers:
            if worker.thread and worker.thread is not threading.current_thread():
                worker.thread.join(timeout=1.0)
        for explorer in explorers:
            if explorer.thread and explorer.thread is not threading.current_thread():
                explorer.thread.join(timeout=1.0)

    @staticmethod
    def _send_adb_input(adb_path: str, serial: str, *arguments: str) -> None:
        command = [adb_path, "-s", serial, "shell", "input", *arguments]
        try:
            result = run_hidden(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=8, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("ADB input command failed during menu exploration.") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:240]
            raise RuntimeError(detail or "ADB rejected a menu exploration input command.")

    @staticmethod
    def _safe_target_region(
        image: Image.Image,
        regions: list[dict[str, Any]],
        target: str,
    ) -> dict[str, Any] | None:
        if target not in EXPLORE_TARGETS:
            return None
        hazards = [
            item for item in regions
            if str(item.get("label") or "") in UNSAFE_EXPLORATION_LABELS
        ]
        candidates = sorted(
            (item for item in regions if str(item.get("label") or "") == target),
            key=lambda item: float(item.get("confidence", 0)),
            reverse=True,
        )
        for candidate in candidates:
            left = int(candidate.get("left", 0))
            top = int(candidate.get("top", 0))
            width = int(candidate.get("width", 0))
            height = int(candidate.get("height", 0))
            confidence = float(candidate.get("confidence", 0))
            if confidence < 70 or width < 4 or height < 4 or width > image.width * 0.45 or height > image.height * 0.25:
                continue
            # Never tap an OCR target if its box or an 8px safety margin overlaps
            # an explicit Diamond, Purchase, Spend, or Confirm control.
            overlaps_hazard = False
            for hazard in hazards:
                h_left = int(hazard.get("left", 0)) - 8
                h_top = int(hazard.get("top", 0)) - 8
                h_right = int(hazard.get("left", 0)) + int(hazard.get("width", 0)) + 8
                h_bottom = int(hazard.get("top", 0)) + int(hazard.get("height", 0)) + 8
                if left < h_right and left + width > h_left and top < h_bottom and top + height > h_top:
                    overlaps_hazard = True
                    break
            if not overlaps_hazard:
                return candidate
        return None

    def _tap_explore_target(
        self,
        adb_path: str,
        serial: str,
        image: Image.Image,
        regions: list[dict[str, Any]],
        target: str,
    ) -> bool:
        region = self._safe_target_region(image, regions, target)
        if region is None:
            return False
        x = max(0, min(image.width - 1, int(region["left"]) + int(region["width"]) // 2 + random.randint(-4, 4)))
        y = max(0, min(image.height - 1, int(region["top"]) + int(region["height"]) // 2 + random.randint(-4, 4)))
        self._send_adb_input(adb_path, serial, "tap", str(x), str(y))
        return True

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

    def _capture_exploration_frame(
        self, worker: _ExplorationWorker,
    ) -> tuple[Image.Image, list[dict[str, Any]], dict[str, Any] | None]:
        from io import BytesIO

        png = self._capture_png(worker.adb_path, worker.adb_serial)
        try:
            with Image.open(BytesIO(png)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception as exc:
            raise RuntimeError("Captured exploration screen could not be decoded.") from exc
        regions, _full_text, ocr_status = self._ocr_scan(image)
        saved = self._process_frame(
            worker.instance_id, png, regions_override=regions,
            ocr_status_override=ocr_status,
        )
        if saved:
            worker.screens_saved += 1
            worker.buttons_saved += int(saved.get("button_count", 0))
        return image, regions, saved

    def _run_exploration(self, worker: _ExplorationWorker) -> None:
        worker.state = "running"
        worker.started_at = datetime.now(timezone.utc).isoformat()
        record_execution_log(
            worker.instance_id, "Auto-Explore Menus & Buildings", "INFO",
            "OCR-guided exploration started. Only allowlisted menu/building labels can be tapped; Diamond and purchase controls are excluded.",
        )
        try:
            self._capture_exploration_frame(worker)
            for target in EXPLORE_TARGETS:
                worker.current_target = target
                attempts = 3 if target in BUILDING_EXPLORATION_TARGETS else 1
                visited = False
                for attempt in range(attempts):
                    image, regions, _saved = self._capture_exploration_frame(worker)
                    if self._tap_explore_target(
                        worker.adb_path, worker.adb_serial, image, regions, target,
                    ):
                        worker.targets_visited += 1
                        visited = True
                        time.sleep(0.95)
                        self._capture_exploration_frame(worker)
                        self._send_adb_input(worker.adb_path, worker.adb_serial, "keyevent", "4")
                        time.sleep(0.4)
                        self._capture_exploration_frame(worker)
                        break
                    if attempt < attempts - 1:
                        if not self._safe_exploration_swipe(
                            worker.adb_path, worker.adb_serial, image, regions,
                        ):
                            break
                        time.sleep(0.45)
                if not visited:
                    worker.targets_skipped += 1
                    record_execution_log(
                        worker.instance_id, "Auto-Explore Menus & Buildings", "INFO",
                        f"Skipped {target}: no safe OCR target was visible; no guessed coordinate was tapped.",
                    )
            worker.state = "completed"
            record_execution_log(
                worker.instance_id, "Auto-Explore Menus & Buildings", "SUCCESS",
                f"Exploration completed: {worker.targets_visited} target(s) visited, {worker.targets_skipped} safely skipped, {worker.screens_saved} unique screen(s) and {worker.buttons_saved} unique button template(s) saved.",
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
            if existing and existing.thread and existing.thread.is_alive():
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
                "active": bool(worker.thread and worker.thread.is_alive()),
                "state": worker.state,
                "targets_total": worker.targets_total,
                "targets_visited": worker.targets_visited,
                "targets_skipped": worker.targets_skipped,
                "screens_saved": worker.screens_saved,
                "buttons_saved": worker.buttons_saved,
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

    def media_path(self, kind: str, filename: str) -> Path | None:
        if kind not in {"screens", "buttons"} or Path(filename).name != filename:
            return None
        directory = self.screens_dir if kind == "screens" else self.buttons_dir
        candidate = directory / filename
        try:
            if candidate.resolve().parent != directory.resolve() or not candidate.is_file():
                return None
        except OSError:
            return None
        return candidate
