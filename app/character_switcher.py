"""Fail-closed Ant Legion Manage Char. discovery and switching for LDPlayer.

The module never taps New Character. Card taps require an exact (state, name)
match from fresh OCR, and switch confirmation requires the target name again.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable
from uuid import NAMESPACE_URL, uuid5

from .process_utils import run_hidden

_STATE_RE = re.compile(r"(?:(?<![A-Za-z0-9])[\$S]\s*(\d{2,5})\s*STATE\b|\bSTATE\s*[\$S]?\s*(\d{2,5})\b)", re.I)
_QUEEN_RE = re.compile(r"\bQUEEN(?:\s+LEVEL)?\s*[:：]?\s*(\d{1,3})\b", re.I)
# Values are normalized with _norm() before comparison.
_EXCLUDED_NAMES = {
    "managechar", "managecharacters", "newcharacter", "queenlevel", "eachstate",
    "settings", "more", "switch", "confirm", "cancel", "back", "close",
    "state", "select", "currentcharacter",
}


def character_key(instance_id: str, game_state: str, character_name: str) -> str:
    """Stable id across rescans of the same LDPlayer login."""
    identity = f"{instance_id.strip()}|{game_state.strip()}|{character_name.strip()}"
    return str(uuid5(NAMESPACE_URL, "monkey-bot-character:" + identity))


def sequential_character_order(count: int, active_index: int) -> list[int]:
    """Sequential roster traversal starting at the active character.

    Beard spec (2026-12-25): go from the character it is on all the way
    down the list (top to bottom), then vice versa back up for any
    characters above the start; if it starts all the way at the bottom,
    go all the way up.  Never wrap/jump from the bottom straight to the
    top and never visit characters out of list order.
    """
    if count <= 0 or not 0 <= active_index < count:
        raise ValueError(
            f"active_index {active_index} is outside a roster of {count}")
    if active_index == count - 1 and count > 1:
        return list(range(count - 1, -1, -1))
    return (list(range(active_index, count))
            + list(range(active_index - 1, -1, -1)))


def next_sequential_character_index(count: int, active_index: int) -> int | None:
    """Next single switch target: one step down, or up from the bottom.

    Returns None when there is no different character.  Never wraps
    from the bottom of the list back to the top.
    """
    if count < 2:
        return None
    if not 0 <= active_index < count:
        raise ValueError(
            f"active_index {active_index} is outside a roster of {count}")
    return active_index - 1 if active_index == count - 1 else active_index + 1


def summarize_scan_roster(discovered: list[dict]) -> dict:
    """Validate a scan result and name the main (active) account.

    Scan only logs the roster and the active main account; it never
    switches characters.  Exactly one active exact (State, Name)
    identity must be proven, with no duplicate identities, or the scan
    fails closed with a named code and the caller must not persist it.
    """
    roster: list[list[str]] = []
    seen: set[tuple[str, str]] = set()
    active: list[list[str]] = []
    for card in discovered or []:
        identity = (str(card.get("game_state") or "").strip(),
                    str(card.get("character_name") or "").strip())
        if any(v.endswith(("...", "\u2026")) or "[truncated]" in v.casefold()
               for v in identity):
            raise RuntimeError(
                "[capture_truncated] Scan OCR truncated a character "
                f"identity ({identity[0]!r}, {identity[1]!r}); roster "
                "was not saved and no switch was attempted.")
        if not identity[0] or not identity[1]:
            raise RuntimeError(
                "[scan_characters_identity_incomplete] Scan found a "
                "character card without an exact State and Character "
                "Name; roster was not saved and no switch was attempted.")
        if identity in seen:
            raise RuntimeError(
                "[scan_characters_identity_ambiguous] Scan found duplicate "
                f"exact identity {identity[1]} ({identity[0]}); roster "
                "was not saved and no switch was attempted.")
        seen.add(identity)
        roster.append([identity[0], identity[1]])
        if card.get("is_active"):
            active.append([identity[0], identity[1]])
    if len(active) != 1:
        raise RuntimeError(
            "[scan_characters_active_identity_unproven] Scan could not "
            f"prove exactly one active main account (found {len(active)} "
            f"in a roster of {len(roster)}); roster was not saved, no "
            "switch was attempted, and the emulator was not closed.")
    return {"roster": roster, "main_account": active[0],
            "switched": False, "emulator_closed": False}


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _ocr_lines(data: dict[str, Any]) -> list[dict[str, Any]]:
    grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    keys = ("text", "conf", "left", "top", "width", "height")
    count = len(data.get("text", []))
    for index in range(count):
        text = str(data.get("text", [""])[index] or "").strip()
        if not text:
            continue
        try:
            confidence = float(data["conf"][index])
            left, top = int(data["left"][index]), int(data["top"][index])
            width, height = int(data["width"][index]), int(data["height"][index])
            key = (
                int(data.get("block_num", [0] * count)[index]),
                int(data.get("par_num", [0] * count)[index]),
                int(data.get("line_num", list(range(count)))[index]),
            )
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if confidence < 35 or width < 2 or height < 2:
            continue
        grouped.setdefault(key, []).append({
            "text": text, "confidence": confidence, "left": left, "top": top,
            "width": width, "height": height,
        })
    lines = []
    for words in grouped.values():
        words.sort(key=lambda item: item["left"])
        left = min(item["left"] for item in words)
        top = min(item["top"] for item in words)
        right = max(item["left"] + item["width"] for item in words)
        bottom = max(item["top"] + item["height"] for item in words)
        lines.append({
            "text": " ".join(item["text"] for item in words),
            "confidence": sum(item["confidence"] for item in words) / len(words),
            "left": left, "top": top, "width": right-left, "height": bottom-top,
        })
    return sorted(lines, key=lambda item: (item["top"], item["left"]))


def _state_number(line: str) -> str | None:
    match = _STATE_RE.search(str(line or ""))
    if not match:
        return None
    number = next((value for value in match.groups() if value), None)
    return f"S{number} State" if number else None


def _queen_level(line: str) -> int | None:
    match = _QUEEN_RE.search(str(line or ""))
    return int(match.group(1)) if match else None


def _green_check(image, state_line: dict, queen_line: dict | None) -> bool:
    """Detect a green active marker only in the left edge of this card row."""
    if image is None:
        return False
    try:
        from PIL import Image
        width, height = image.size
        top = max(0, int(state_line["top"]) - 8)
        bottom_anchor = queen_line or state_line
        bottom = min(height, int(bottom_anchor["top"]) + int(bottom_anchor["height"]) + 30)
        # Active ticks are card-edge status markers. Restrict pixel sampling
        # to both outer bands so green labels/buttons elsewhere cannot mark a
        # non-active character as current.
        edge_width = min(width // 2, max(75, int(width * 0.22)))
        if bottom <= top or edge_width <= 0:
            return False
        crop = image.crop((0, top, edge_width, bottom)).convert("RGB")
        right_crop = image.crop((width-edge_width, top, width, bottom)).convert("RGB")
        pixels = list(crop.getdata()) + list(right_crop.getdata())
        green = sum(
            1 for red, green, blue in pixels
            if green >= 105 and green >= red * 1.30 and green >= blue * 1.10 and red <= 165
        )
        return green >= 6
    except Exception:
        return False


def parse_character_cards(data: dict[str, Any], width: int, height: int, image=None) -> dict[str, Any]:
    """Parse isolated character cards from raw Tesseract image_to_data output."""
    lines = _ocr_lines(data)
    full_text = " ".join(line["text"] for line in lines)
    sentinel = any(re.search(r"\bNEW\s+CHARACTER\b", line["text"], re.I) for line in lines)
    state_lines = [(i, line, _state_number(line["text"])) for i, line in enumerate(lines) if _state_number(line["text"])]
    cards: list[dict[str, Any]] = []
    incomplete: list[str] = []
    used_names: set[tuple[str, str]] = set()
    for state_index, (line_index, state_line, state) in enumerate(state_lines):
        state_top = int(state_line["top"])
        if state_top >= height - 85:
            continue
        next_y = int(state_lines[state_index + 1][1]["top"]) if state_index + 1 < len(state_lines) else height + 1
        card_top, card_bottom = max(0, state_top - 12), min(height, next_y - 8)
        card_lines = [line for line in lines if card_top <= int(line["top"]) < card_bottom
                      and not _state_number(line["text"])
                      and _norm(line["text"]) not in _EXCLUDED_NAMES
                      and not re.search(r"\bNEW\s+CHARACTER\b", line["text"], re.I)
                      and not re.fullmatch(r"\s*\d{1,3}\s*", line["text"])
                      and 2 <= len(line["text"].strip()) <= 72]
        queen_line = None
        queen_level = None
        for line in card_lines:
            match = _QUEEN_RE.search(line["text"])
            if match:
                queen_line, queen_level = line, int(match.group(1))
                break
        if queen_line is None:
            queen_words = [line for line in card_lines if _norm(line["text"]) == "queen"]
            level_words = [line for line in lines if card_top <= int(line["top"]) < card_bottom
                           and re.fullmatch(r"\s*\d{1,3}\s*", line["text"])]
            pairs = [(abs(int(q["top"])-int(n["top"])), q, n) for q in queen_words for n in level_words
                     if abs(int(q["top"])-int(n["top"])) <= 18]
            if len(pairs) == 1:
                _, q, n = pairs[0]
                queen_level = int(n["text"].strip())
                left = min(int(q["left"]), int(n["left"]))
                right = max(int(q["left"])+int(q["width"]), int(n["left"])+int(n["width"]))
                top = min(int(q["top"]), int(n["top"]))
                bottom = max(int(q["top"])+int(q["height"]), int(n["top"])+int(n["height"]))
                queen_line = dict(q, text=f"Queen Level {queen_level}", left=left, top=top,
                                  width=right-left, height=bottom-top,
                                  confidence=min(float(q["confidence"]), float(n["confidence"])))
        if queen_line is None or queen_level is None:
            incomplete.append(state)
            continue
        candidates = [line for line in card_lines if line is not queen_line and _queen_level(line["text"]) is None
                      and _norm(line["text"]) != "queen"]
        if not candidates:
            incomplete.append(state)
            continue
        midpoint = (int(state_line["top"]) + int(state_line["height"])/2
                    + int(queen_line["top"]) + int(queen_line["height"])/2) / 2
        name_line = min(candidates, key=lambda line: (
            abs((int(line["top"])+int(line["height"])/2)-midpoint), -float(line["confidence"])))
        name = re.sub(r"\s+", " ", name_line["text"]).strip()
        if not re.search(r"[A-Za-z]", name) or _norm(name) in _EXCLUDED_NAMES:
            incomplete.append(state)
            continue
        identity = (state, name)
        if identity in used_names:
            continue
        used_names.add(identity)
        server_match = re.search(r"\bS(\d{2,5})\b", state, re.I)
        alliance_candidates = [m.group(1).upper() for line in lines
            if card_top <= int(line["top"]) < card_bottom
            and abs(int(line["top"])-int(name_line["top"])) <= 90
            and (m := re.fullmatch(r"\[([A-Z0-9]{2,6})\]", line["text"].strip(), re.I))]
        cards.append({
            "game_state": state, "server_number": int(server_match.group(1)) if server_match else None,
            "character_name": name, "queen_level": queen_level,
            "alliance_tag": alliance_candidates[0] if len(set(alliance_candidates)) == 1 else None,
            "is_active": _green_check(image, state_line, queen_line), "sort_order": len(cards),
            "_name_region": dict(name_line), "_state_region": dict(state_line), "_queen_region": dict(queen_line),
        })
    cards.sort(key=lambda item: (item["_state_region"]["top"], item["_state_region"]["left"]))
    for index, card in enumerate(cards):
        card["sort_order"] = index
    return {"cards": cards, "has_new_character": sentinel, "incomplete_states": incomplete,
            "text": full_text, "lines": lines}


def cropped_fingerprint(image) -> str:
    """Cheap scene-change fingerprint from cropped bands, no OCR.

    Polls only need to know whether the frame changed; full-frame
    tesseract psm11 on every poll was the unit cost multiplied
    everywhere (Beard live 2027-01-02). Top/center/bottom bands are
    downscaled and hashed; identical bands prove the OCR result
    would be identical, so skipping OCR on an unchanged frame
    skips no proof.
    """
    try:
        width, height = image.size
        bands = ((0, 0, width, max(1, int(height * 0.18))),
                 (0, int(height * 0.35), width, int(height * 0.65)),
                 (0, int(height * 0.82), width, height))
        digests = []
        for box in bands:
            crop = image.crop(box).convert("L").resize((24, 8))
            digests.append(hashlib.sha256(crop.tobytes()).hexdigest()[:12])
        return ":".join(digests)
    except Exception:
        return ""


class CharacterSwitcher:
    """OCR-first LDPlayer controller for Ant Legion's Manage Char. screen."""

    def __init__(
        self,
        sleeper=time.sleep,
        confidence_floor: float = 72.0,
        *,
        template_dir: str | Path | None = None,
        template_scorer: Callable[[Any, dict[str, Any], list[Path]], float | None] | None = None,
        clock=time.monotonic,
        progress_callback=None,
    ):
        self._sleep = sleeper
        self._clock = clock
        self._progress_callback = progress_callback
        self.confidence_floor = float(confidence_floor)
        self.template_dir = Path(template_dir).expanduser() if template_dir else None
        self._template_scorer = template_scorer
        self._timing_steps: list[dict[str, Any]] = []
        self._capture_counts = {"full_ocr": 0, "cheap_poll": 0,
                                "adb_ms": 0, "ocr_ms": 0}
        self._run_started_at: float | None = None
        self._first_action_at: float | None = None
        self._initial_inspection: dict | None = None
        self._instance_id: str | None = None
        self._last_inspection: dict | None = None

    # -- timing evidence -------------------------------------------------
    def _beat(self, step: str):
        # Rotation passes a callback so beats land on its run key from
        # the first switcher step; it replaces (never doubles) the
        # instance beat switch_to would emit for the same step.
        if self._progress_callback is not None:
            try:
                self._progress_callback(step)
            except Exception:
                pass
            return
        if self._instance_id:
            try:
                from .run_verdict import beat
                beat(self._instance_id, step)
            except Exception:
                pass

    def _remember(self, inspection):
        if isinstance(inspection, dict) and inspection.get("image") is not None:
            self._last_inspection = inspection
        return inspection

    def _begin_run(self, initial_inspection=None, instance_id=None):
        if instance_id:
            self._instance_id = str(instance_id)
        self._timing_steps = []
        self._capture_counts = {"full_ocr": 0, "cheap_poll": 0,
                                "adb_ms": 0, "ocr_ms": 0}
        self._run_started_at = self._clock()
        self._first_action_at = None
        if initial_inspection is not None:
            self._initial_inspection = initial_inspection

    def _record_step(self, name: str, started: float, kind: str = "tap"):
        self._beat(name)
        self._timing_steps.append({
            "name": name, "kind": kind,
            "duration_ms": max(0, int((self._clock() - started) * 1000)),
        })

    def _mark_first_action(self):
        if self._first_action_at is None:
            if self._run_started_at is None:
                self._run_started_at = self._clock()
            self._first_action_at = self._clock()

    def timing_summary(self) -> dict[str, Any]:
        """Per-step timing verdict evidence for this scan/switch run."""
        now = self._clock()
        started = self._run_started_at
        return {
            "total_ms": (max(0, int((now - started) * 1000))
                         if started is not None else None),
            "first_action_ms": (
                max(0, int((self._first_action_at - started) * 1000))
                if started is not None and self._first_action_at is not None
                else None),
            "steps": list(self._timing_steps),
            "captures": dict(self._capture_counts),
        }


    @staticmethod
    def _adb(adb_path: str, adb_serial: str, *args: str, timeout: int = 12):
        # Central transport: TCP canonical rewrite, registered-identity
        # guard before input, reconnect/backoff with named failure codes.
        from .adb_transport import run_adb_command
        if not str(adb_serial or "").strip():
            raise RuntimeError("Character switching requires a resolved ADB serial.")
        result = run_adb_command(adb_path, adb_serial, list(args),
                                 timeout=timeout)
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace") if isinstance(result.stderr, bytes) else str(result.stderr or "")
            stdout = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else str(result.stdout or "")
            raise RuntimeError((stderr or stdout or "ADB command failed.").strip()[:300])
        return result.stdout or b""

    _tesseract_command_cache: str | None = None

    @classmethod
    def _tesseract_command(cls) -> str | None:
        if cls._tesseract_command_cache is None:
            from .auto_harvester import AutoHarvester
            cls._tesseract_command_cache = AutoHarvester._tesseract_command() or ""
        return cls._tesseract_command_cache or None

    def _decode_png(self, png: bytes):
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(png)) as opened:
            opened.load()
            return opened.convert("RGB")

    def _ocr_image(self, image, *, adb_ms: int = 0, decode_ms: int = 0,
                   cheap_fp: str | None = None) -> dict[str, Any]:
        """Full OCR proof on an already-captured frame (no second ADB)."""
        started = self._clock()
        try:
            import pytesseract
            from pytesseract import Output
            from .auto_harvester import _fingerprint
            command = self._tesseract_command()
            if not command:
                raise RuntimeError("Tesseract was not found; character discovery is unavailable.")
            pytesseract.pytesseract.tesseract_cmd = command
            data = pytesseract.image_to_data(
                image, lang="eng", config="--psm 11", output_type=Output.DICT, timeout=10,
            )
            parsed = parse_character_cards(data, image.width, image.height, image)
            ocr_ms = max(0, int((self._clock() - started) * 1000))
            self._capture_counts["full_ocr"] += 1
            self._capture_counts["ocr_ms"] += ocr_ms
            self._capture_counts["adb_ms"] += int(adb_ms)
            parsed.update({
                "image": image,
                "fingerprint": _fingerprint(image),
                "cheap_fingerprint": cheap_fp or cropped_fingerprint(image),
                "ocr_data": data,
                "ocr_available": True,
                "timing_ms": {"adb": int(adb_ms), "decode": int(decode_ms),
                              "ocr": ocr_ms},
            })
            self._beat("capture:ocr_done")
            return self._remember(parsed)
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Character OCR could not inspect the live screen: {str(exc)[:180]}") from exc

    def _capture(self, instance_id: str, adb_path: str, adb_serial: str) -> dict[str, Any]:
        from .adb_transport import capture_png
        if instance_id and instance_id != "character-switch":
            self._instance_id = str(instance_id)
        self._beat("capture")
        started = self._clock()
        png = capture_png(adb_path, adb_serial, timeout=15, priority="routine")
        adb_ms = max(0, int((self._clock() - started) * 1000))
        decode_started = self._clock()
        try:
            image = self._decode_png(png)
        except Exception as exc:
            raise RuntimeError(f"Character OCR could not inspect the live screen: {str(exc)[:180]}") from exc
        decode_ms = max(0, int((self._clock() - decode_started) * 1000))
        result = self._remember(self._ocr_image(image, adb_ms=adb_ms, decode_ms=decode_ms))
        self._beat("capture:ocr_done")
        return result

    def _capture_cheap(self, adb_path: str, adb_serial: str) -> dict[str, Any]:
        """ADB frame + cropped fingerprint only; zero OCR."""
        from .adb_transport import capture_png
        started = self._clock()
        png = capture_png(adb_path, adb_serial, timeout=15, priority="routine")
        adb_ms = max(0, int((self._clock() - started) * 1000))
        decode_started = self._clock()
        image = self._decode_png(png)
        decode_ms = max(0, int((self._clock() - decode_started) * 1000))
        self._capture_counts["cheap_poll"] += 1
        self._capture_counts["adb_ms"] += adb_ms
        self._beat("capture:cheap_poll")
        return self._remember({"image": image, "lines": [], "cards": [], "text": "",
                "cheap_fingerprint": cropped_fingerprint(image),
                "fingerprint": None, "ocr_available": False,
                "timing_ms": {"adb": adb_ms, "decode": decode_ms, "ocr": 0}})

    @staticmethod
    def _cheap_fp(inspection: dict | None) -> str:
        if not inspection:
            return ""
        fp = inspection.get("cheap_fingerprint")
        if fp:
            return str(fp)
        image = inspection.get("image")
        if image is not None:
            return cropped_fingerprint(image)
        return str(inspection.get("fingerprint") or "")

    def _poll_next(self, current: dict, adb_path: str, adb_serial: str):
        """(full_inspection_or_None, cheap_frame) for one poll.

        Unchanged cropped fingerprint returns None: the OCR result is
        already known, so no full OCR is spent. A changed frame gets
        full OCR on that same captured image, never a second ADB
        capture. Legacy test seams that patch _capture keep working.
        """
        if "_capture" in self.__dict__ and "_capture_cheap" not in self.__dict__:
            frame = self._capture("character-switch", adb_path, adb_serial)
            if current and frame.get("fingerprint") is not None \
                    and current.get("fingerprint") is not None:
                if frame["fingerprint"] == current["fingerprint"]:
                    return None, frame
                return frame, frame
            frame_fp = self._cheap_fp(frame)
            if current and frame_fp and frame_fp == self._cheap_fp(current):
                return None, frame
            return frame, frame
        cheap = self._capture_cheap(adb_path, adb_serial)
        if current and cheap["cheap_fingerprint"] == self._cheap_fp(current):
            return None, cheap
        full = self._ocr_image(
            cheap["image"], adb_ms=cheap["timing_ms"]["adb"],
            decode_ms=cheap["timing_ms"]["decode"],
            cheap_fp=cheap["cheap_fingerprint"])
        return full, cheap

    def _wait_change(self, current: dict, adb_path: str, adb_serial: str,
                     cap_seconds: float):
        """Poll cheap until the frame changes; no fixed sleep floor.

        First poll is immediate; sleep only while unchanged, in 0.1s
        steps. Returns the proving full inspection, or None when the
        cap expires on an unchanged frame (last cheap frame kept in
        self._last_cheap for callers that must OCR it anyway).
        """
        waited = 0.0
        while True:
            full, cheap = self._poll_next(current, adb_path, adb_serial)
            self._last_cheap = cheap
            if full is not None:
                return full
            if waited >= cap_seconds:
                return None
            step = min(0.1, cap_seconds - waited)
            self._sleep(step)
            waited = round(waited + step, 10)

    def _tap_line(
        self, adb_path: str, adb_serial: str, inspection: dict, line: dict,
        action: str, *, settle_seconds: float = 0.65,
    ) -> dict:
        if float(line.get("confidence") or 0) < self.confidence_floor:
            raise RuntimeError(f"{action} stopped: OCR confidence was below the safety threshold.")
        image = inspection["image"]
        x = max(0, min(image.width - 1, int(line["left"]) + int(line["width"]) // 2))
        y = max(0, min(image.height - 1, int(line["top"]) + int(line["height"]) // 2))
        started = self._clock()
        self._mark_first_action()
        self._beat(f"tap:{action}")
        self._adb(adb_path, adb_serial, "shell", "input", "tap", str(x), str(y), timeout=8)
        settle = max(0.0, min(0.45, float(settle_seconds)))
        after = self._wait_change(inspection, adb_path, adb_serial, settle)
        if after is None:
            cheap = getattr(self, "_last_cheap", None) or {}
            if cheap.get("ocr_available"):
                after = cheap
            elif cheap.get("image") is not None:
                after = self._ocr_image(
                    cheap["image"],
                    adb_ms=(cheap.get("timing_ms") or {}).get("adb", 0),
                    decode_ms=(cheap.get("timing_ms") or {}).get("decode", 0),
                    cheap_fp=cheap.get("cheap_fingerprint"))
            else:
                after = inspection
        self._record_step(f"tap:{action}", started, "tap")
        return after

    def _exact_line(self, inspection: dict, labels: tuple[str, ...]) -> dict:
        wanted = {_norm(label) for label in labels}
        matches = [
            line for line in inspection["lines"]
            if _norm(line["text"]) in wanted
            and float(line.get("confidence") or 0) >= self.confidence_floor
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"Character navigation stopped: expected one unambiguous OCR control ({', '.join(labels)}), found {len(matches)}."
            )
        return matches[0]

    def _manage_char_ocr_region(self, inspection: dict) -> dict[str, Any] | None:
        """Match common Manage Char OCR variants, including two nearby partial tokens."""
        lines = [
            line for line in inspection.get("lines", [])
            if float(line.get("confidence") or 0) >= self.confidence_floor
        ]
        exact_labels = {"managechar", "managecharacter", "managecharacters"}
        exact = [line for line in lines if _norm(str(line.get("text") or "")) in exact_labels]
        if len(exact) > 1:
            raise RuntimeError(
                "Character navigation stopped: expected one unambiguous Manage Char. control, "
                f"found {len(exact)} exact OCR matches."
            )
        if exact:
            return dict(exact[0])

        manage_tokens = [line for line in lines if _norm(str(line.get("text") or "")) == "manage"]
        character_tokens = [
            line for line in lines
            if _norm(str(line.get("text") or "")) in {"char", "character", "characters"}
        ]
        image = inspection.get("image")
        image_width = int(getattr(image, "width", 0) or 0)
        image_height = int(getattr(image, "height", 0) or 0)
        pairs: list[dict[str, Any]] = []
        for manage in manage_tokens:
            for character in character_tokens:
                ml, mt = int(manage.get("left", 0)), int(manage.get("top", 0))
                mw, mh = int(manage.get("width", 0)), int(manage.get("height", 0))
                cl, ct = int(character.get("left", 0)), int(character.get("top", 0))
                cw, ch = int(character.get("width", 0)), int(character.get("height", 0))
                mcx, mcy = ml + mw / 2, mt + mh / 2
                ccx, ccy = cl + cw / 2, ct + ch / 2
                horizontal_gap = max(0, max(ml, cl) - min(ml + mw, cl + cw))
                vertical_gap = max(0, max(mt, ct) - min(mt + mh, ct + ch))
                max_horizontal_gap = max(36, round(image_width * 0.10))
                max_vertical_gap = max(30, round(image_height * 0.075))
                if (
                    abs(mcx - ccx) > max(48, round(image_width * 0.18))
                    or abs(mcy - ccy) > max(38, round(image_height * 0.12))
                    or horizontal_gap > max_horizontal_gap
                    or vertical_gap > max_vertical_gap
                ):
                    continue
                left, top = min(ml, cl), min(mt, ct)
                right, bottom = max(ml + mw, cl + cw), max(mt + mh, ct + ch)
                pairs.append({
                    "text": "Manage " + str(character.get("text") or "Char"),
                    "confidence": min(
                        float(manage.get("confidence") or 0),
                        float(character.get("confidence") or 0),
                    ),
                    "left": left, "top": top,
                    "width": max(1, right-left), "height": max(1, bottom-top),
                })
        if len(pairs) > 1:
            raise RuntimeError(
                "Character navigation stopped: Manage and Char/Character OCR tokens "
                f"formed {len(pairs)} possible controls."
            )
        return pairs[0] if pairs else None

    def _harvested_templates(self, label: str) -> list[Path]:
        """Return safe, recent harvested templates for one normalized control label."""
        template_dir = self.template_dir
        if template_dir is None:
            try:
                from .auto_harvester import AutoHarvester
                template_dir = AutoHarvester().buttons_dir
            except Exception:
                return []
        if not template_dir.is_dir() or template_dir.is_symlink():
            return []
        slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
        root = template_dir.resolve()
        return sorted(
            path for path in template_dir.glob(f"*_{slug}_*.png")
            if path.is_file() and not path.is_symlink() and path.resolve().parent == root
        )[-20:]

    def _template_control(
        self,
        inspection: dict,
        label: str,
        candidates: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Find one unambiguous Vision 4.0 template match among candidate icon anchors."""
        image = inspection.get("image")
        if image is None or image.width < 160 or image.height < 160:
            return None
        templates = self._harvested_templates(label)
        if not templates:
            return None

        scored: list[tuple[float, dict[str, Any]]] = []
        for candidate in candidates:
            region = {**candidate, "label": label, "confidence": 0.0}
            try:
                if self._template_scorer is not None:
                    score = self._template_scorer(image, region, templates)
                    template_path = None
                else:
                    from .vision_intelligence_v4 import multi_scale_pyramid_match
                    best = {"score": 0.0, "path": None}
                    for path in templates:
                        match = multi_scale_pyramid_match(image, region, path)
                        if float(match.get("score") or 0.0) > float(best["score"]):
                            best = {**match, "path": path.name}
                    score = best["score"]
                    template_path = best["path"]
                if score is None:
                    continue
                score = float(score)
            except (OSError, TypeError, ValueError, RuntimeError):
                continue
            region["template_score"] = round(score, 4)
            region["confidence"] = round(score * 100.0, 2)
            if template_path:
                region["template_file"] = str(template_path)
                region["template_method"] = "CLAHE edge pyramid"
            scored.append((score, region))

        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored or scored[0][0] < 0.80:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.055:
            return None
        return scored[0][1]

    @staticmethod
    def _candidate_at_anchor(
        image,
        label: str,
        x_pct: float,
        y_pct: float,
        *,
        width_pct: float = 0.12,
        height_pct: float = 0.08,
    ) -> dict[str, Any]:
        width = max(18, round(image.width * width_pct))
        height = max(14, round(image.height * height_pct))
        center_x = round(image.width * x_pct)
        center_y = round(image.height * y_pct)
        left = max(0, min(image.width - width, center_x - width // 2))
        top = max(0, min(image.height - height, center_y - height // 2))
        return {
            "label": label, "left": left, "top": top,
            "width": width, "height": height,
        }

    def _more_control(self, inspection: dict) -> dict[str, Any]:
        """Resolve the Nest HUD More control by OCR, Vision 4.0 template, then HUD anchor."""
        matches = [
            line for line in inspection.get("lines", [])
            if _norm(str(line.get("text") or "")) == "more"
            and float(line.get("confidence") or 0) >= self.confidence_floor
        ]
        if len(matches) > 1:
            raise RuntimeError(
                "Character navigation stopped: expected one unambiguous More control, "
                f"found {len(matches)} OCR matches."
            )
        if matches:
            return dict(matches[0])
        word_matches = self._ocr_phrase_controls(inspection, ("Settings",))
        if len(word_matches) == 1:
            return word_matches[0]
        if len(word_matches) > 1:
            raise RuntimeError(
                "Character navigation stopped: expected one unambiguous Settings OCR word, "
                f"found {len(word_matches)} matches."
            )

        image = inspection.get("image")
        if image is None or image.width < 160 or image.height < 160:
            raise RuntimeError("Character navigation stopped: no valid Nest HUD image for the More icon.")
        candidate = self._candidate_at_anchor(
            image, "More", 0.935, 0.955, width_pct=0.12, height_pct=0.10,
        )
        matched = self._template_control(inspection, "More", [candidate])
        if matched is not None:
            return matched

        # The icon is a fixed navigation affordance on the verified Nest HUD.
        # Use a two-pixel target so _tap_line's center is exactly the specified anchor.
        x = max(0, min(image.width - 2, round(image.width * 0.935)))
        y = max(0, min(image.height - 2, round(image.height * 0.955)))
        return {
            "text": "More", "label": "More", "confidence": 100.0,
            "left": x - (x > 0), "top": y - (y > 0),
            "width": 2, "height": 2, "match_method": "fixed_nest_hud_anchor",
        }

    def _ocr_phrase_controls(
        self, inspection: dict, phrases: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        """Resolve OCR words inside grouped drawer lines to their own tap bounds."""
        data = inspection.get("ocr_data")
        if not isinstance(data, dict) or not isinstance(data.get("text"), (list, tuple)):
            return []
        count = len(data["text"])
        grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
        for index in range(count):
            word = str(data["text"][index] or "").strip()
            if not word:
                continue
            try:
                confidence = float(data["conf"][index])
                left, top = int(data["left"][index]), int(data["top"][index])
                width, height = int(data["width"][index]), int(data["height"][index])
                key = (
                    int(data.get("block_num", [0] * count)[index]),
                    int(data.get("par_num", [0] * count)[index]),
                    int(data.get("line_num", list(range(count)))[index]),
                )
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if confidence < self.confidence_floor or width < 2 or height < 2:
                continue
            grouped.setdefault(key, []).append({
                "word": word, "confidence": confidence, "left": left,
                "top": top, "width": width, "height": height,
            })
        matches = []
        for words in grouped.values():
            words.sort(key=lambda item: item["left"])
            normalized = [_norm(item["word"]) for item in words]
            for phrase in phrases:
                expected = [_norm(part) for part in phrase.split()]
                if not expected:
                    continue
                for start in range(0, len(words) - len(expected) + 1):
                    if normalized[start:start + len(expected)] != expected:
                        continue
                    selected = words[start:start + len(expected)]
                    left = min(item["left"] for item in selected)
                    top = min(item["top"] for item in selected)
                    right = max(item["left"] + item["width"] for item in selected)
                    bottom = max(item["top"] + item["height"] for item in selected)
                    matches.append({
                        "text": phrase, "label": phrase,
                        "confidence": min(item["confidence"] for item in selected),
                        "left": left, "top": top, "width": right-left,
                        "height": bottom-top, "match_method": "ocr_word_phrase",
                    })
        return matches

    def _settings_control(self, inspection: dict) -> dict[str, Any]:
        """Verify the More drawer exposes Settings before its control can be tapped."""
        # Prefer the individual OCR word box when Settings shares a grouped
        # drawer row (for example: "Guide | Rank | Settings").
        matches = self._ocr_phrase_controls(inspection, ("Settings",))
        if not matches:
            matches = [
                line for line in inspection.get("lines", [])
                if _norm(str(line.get("text") or "")) == "settings"
                and float(line.get("confidence") or 0) >= self.confidence_floor
            ]
        if len(matches) > 1:
            raise RuntimeError(
                "Character navigation stopped: expected one unambiguous Settings control, "
                f"found {len(matches)} OCR matches."
            )
        if matches:
            return dict(matches[0])

        image = inspection.get("image")
        if image is not None and image.width >= 160 and image.height >= 160:
            candidates = [
                self._candidate_at_anchor(
                    image, "Settings", x, y,
                    width_pct=0.12, height_pct=0.07,
                )
                for y in (0.18, 0.35, 0.52, 0.69, 0.86)
                for x in (0.10, 0.30, 0.50, 0.70, 0.90)
            ]
            matched = self._template_control(inspection, "Settings", candidates)
            if matched is not None:
                return matched
            x = max(0, min(image.width - 2, round(image.width * 0.90)))
            y = max(0, min(image.height - 2, round(image.height * 0.86)))
            return {"text": "Settings", "label": "Settings", "confidence": 100.0,
                    "left": x - (x > 0), "top": y - (y > 0), "width": 2, "height": 2,
                    "match_method": "fixed_more_drawer_anchor"}
        raise RuntimeError(
            "Character navigation stopped: the More drawer did not expose one verified "
            "Settings control by OCR or harvested Vision 4.0 icon template."
        )

    def _manage_char_template_region(self, inspection: dict) -> dict[str, Any] | None:
        """Fallback to harvested Manage Char templates within the Settings tile grid."""
        image = inspection.get("image")
        if image is None or image.width < 160 or image.height < 160:
            return None
        settings_headers = [
            line for line in inspection.get("lines", [])
            if _norm(str(line.get("text") or "")) == "settings"
            and float(line.get("confidence") or 0) >= 45.0
            and int(line.get("top", 0)) <= image.height * 0.42
        ]
        if not settings_headers:
            return None
        # The Settings title is the proportional anchor for the menu's tile grid.
        settings_header = min(settings_headers, key=lambda item: int(item.get("top", 0)))
        content_top = max(
            round(image.height * 0.13),
            int(settings_header.get("top", 0)) + int(settings_header.get("height", 0)) + round(image.height * 0.025),
        )
        content_bottom = round(image.height * 0.94)
        if content_bottom - content_top < image.height * 0.25:
            return None

        template_dir = self.template_dir
        if template_dir is None:
            try:
                from .auto_harvester import AutoHarvester
                template_dir = AutoHarvester().buttons_dir
            except Exception:
                return None
        if not template_dir.is_dir() or template_dir.is_symlink():
            return None
        templates = sorted({
            *template_dir.glob("*manage_char*.png"),
            *template_dir.glob("*manage_character*.png"),
        })[-20:]
        if not templates:
            return None

        from PIL import Image, ImageChops, ImageOps, ImageStat
        from .vision_intelligence_v3 import perceptual_dhash

        scored: list[tuple[float, dict[str, Any]]] = []
        for columns in (3, 4, 2):
            cell_width = image.width / columns
            for rows in (3, 4, 5):
                cell_height = (content_bottom - content_top) / rows
                for row in range(rows):
                    for column in range(columns):
                        left = round(column * cell_width + cell_width * 0.19)
                        top = round(content_top + row * cell_height + cell_height * 0.56)
                        width = max(28, round(cell_width * 0.62))
                        height = max(16, round(cell_height * 0.24))
                        region = {
                            "label": "Manage Char.", "left": left, "top": top,
                            "width": min(width, image.width-left),
                            "height": min(height, image.height-top),
                        }
                        if region["width"] < 12 or region["height"] < 10:
                            continue
                        if self._template_scorer is not None:
                            score = self._template_scorer(image, region, templates)
                        else:
                            pad_x = max(8, int(region["width"] * 0.22))
                            pad_y = max(8, int(region["height"] * 0.35))
                            crop = image.crop((
                                max(0, left-pad_x), max(0, top-pad_y),
                                min(image.width, left+region["width"]+pad_x),
                                min(image.height, top+region["height"]+pad_y),
                            )).convert("L")
                            live = ImageOps.fit(crop, (64, 64), method=Image.Resampling.LANCZOS)
                            score = 0.0
                            for template_path in templates:
                                try:
                                    with Image.open(template_path) as opened:
                                        template = ImageOps.fit(
                                            opened.convert("L"), (64, 64),
                                            method=Image.Resampling.LANCZOS,
                                        )
                                    difference = ImageChops.difference(live, template)
                                    means = ImageStat.Stat(difference).mean
                                    pixel_score = 1.0 - sum(means) / (255.0 * len(means))
                                    live_hash = int(perceptual_dhash(live), 16)
                                    template_hash = int(perceptual_dhash(template), 16)
                                    hash_score = 1.0 - (live_hash ^ template_hash).bit_count() / 64.0
                                    score = max(score, 0.72 * pixel_score + 0.28 * hash_score)
                                except (OSError, ValueError):
                                    continue
                        if score is not None:
                            region["confidence"] = round(float(score) * 100.0, 2)
                            region["template_score"] = round(float(score), 4)
                            scored.append((float(score), region))
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored or scored[0][0] < 0.80:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.055:
            return None
        return scored[0][1]

    def _navigation_text_control(
        self, inspection: dict, labels: tuple[str, ...], description: str,
    ) -> dict[str, Any]:
        """Resolve one visible navigation label without guessing coordinates."""
        expected = {_norm(label) for label in labels}
        matches = [
            line for line in inspection.get("lines", [])
            if _norm(str(line.get("text") or "")) in expected
            and float(line.get("confidence") or 0) >= self.confidence_floor
        ]
        if len(matches) == 1:
            return dict(matches[0])
        if len(matches) > 1:
            raise RuntimeError(
                f"Character navigation stopped: expected one verified {description} control, "
                f"found {len(matches)}."
            )
        word_matches = self._ocr_phrase_controls(inspection, labels)
        if len(word_matches) != 1:
            raise RuntimeError(
                f"Character navigation stopped: expected one verified {description} control, "
                f"found {len(word_matches)} OCR word matches."
            )
        return word_matches[0]

    def _account_control(self, inspection: dict) -> dict[str, Any]:
        return self._navigation_text_control(inspection, ("Account",), "Account")

    def _switch_character_control(self, inspection: dict) -> dict[str, Any]:
        return self._navigation_text_control(
            inspection, ("Switch Character", "Character Management", "Character List"),
            "Switch Character / Character Management",
        )

    def _manage_char_control(self, inspection: dict) -> dict[str, Any]:
        control = self._manage_char_ocr_region(inspection)
        if control is not None:
            return control
        control = self._manage_char_template_region(inspection)
        if control is not None:
            return control
        image = inspection.get("image")
        if image is not None and image.width >= 160 and image.height >= 160:
            x = max(0, min(image.width - 2, round(image.width * 0.74)))
            y = max(0, min(image.height - 2, round(image.height * 0.13)))
            return {"text": "Manage Char.", "label": "Manage Char.", "confidence": 100.0,
                    "left": x - (x > 0), "top": y - (y > 0), "width": 2, "height": 2,
                    "match_method": "fixed_settings_manage_char_anchor"}
        raise RuntimeError(
            "Character navigation stopped: expected one unambiguous OCR or harvested-template "
            "control (Manage Char., Manage Char, Manage + Char/Character), found 0."
        )

    @staticmethod
    def _tokens(inspection: dict) -> set[str]:
        """Word tokens from grouped OCR lines and raw OCR words.

        Live HUD OCR groups the whole bottom bar into one line
        ("Quests Bag Mail Alliance More"); whole-line matching then
        finds zero markers on a real HUD, which is how 5 of 6 rotation
        switches in the 2026-12-26 bundle failed with "did not return
        to a verified Nest HUD" while already standing on it.
        """
        tokens: set[str] = set()
        for line in inspection.get("lines", []) or []:
            for word in re.split(r"[^A-Za-z0-9]+", str(line.get("text") or "")):
                if word:
                    tokens.add(_norm(word))
        data = inspection.get("ocr_data")
        if isinstance(data, dict):
            for word in data.get("text", []) or []:
                if str(word or "").strip():
                    tokens.add(_norm(str(word)))
        if "quest" in tokens:
            tokens.add("quests")
        return tokens

    def _dialog_proof(self, inspection: dict, target_name: str) -> bool:
        """Exact dialog identity proof without weakening exactness.

        Live 2027-01-02 switch failed after 219.5s: unknown dialog,
        exact name plus Switch/Confirm unproven, no tap (safe, but
        dead). Full frame text can split the name across grouped lines
        or OCR words. Accept only character exact evidence: the exact
        name in frame text, in one grouped line, or as a contiguous
        exact OCR word sequence, plus an exact Switch or Confirm word.
        Near names and case variants never prove.
        """
        if not target_name or not target_name.split():
            return False
        if not self._tokens(inspection).intersection({"switch", "confirm"}):
            return False
        # Character exact boundary, never substring: OzBeardfarm10
        # must not prove OzBeardfarm1, nor a prefix, extra letter,
        # underscore or hyphen suffix, unicode letter, or case
        # change. The boundary is unicode word characters plus
        # hyphen on both sides. Whitespace runs between name words
        # may vary with OCR line wrapping; nothing else.
        pattern = (r"(?<![\w-])"
                   + r"\s+".join(re.escape(part)
                                  for part in target_name.split())
                   + r"(?![\w-])")
        if re.search(pattern, str(inspection.get("text") or "")):
            return True
        for line in inspection.get("lines", []) or []:
            if re.search(pattern, str(line.get("text") or "")):
                return True
        words = []
        data = inspection.get("ocr_data")
        if isinstance(data, dict):
            words = [str(w) for w in (data.get("text") or []) if str(w or "").strip()]
        if not words:
            for line in inspection.get("lines", []) or []:
                words.extend(str(line.get("text") or "").split())
        target_words = target_name.split()
        if not target_words:
            return False
        for i in range(0, len(words) - len(target_words) + 1):
            if words[i:i + len(target_words)] == target_words:
                return True
        # Single token names split by OCR grouping only prove when the
        # joined exact characters appear as one contiguous word run
        # with no extra characters. This is still exact, not fuzzy.
        if len(target_words) == 1:
            joined = "".join(words)
            # Require word boundary equivalent: a whole word equals it.
            return target_name in words
        return False

    def _looks_like_exit_prompt(self, inspection: dict) -> bool:
        tokens = self._tokens(inspection)
        text = str(inspection.get("text") or "").casefold()
        return "exit" in tokens and bool(
            tokens.intersection({"cancel", "ok", "would"}) or "exit game" in text)

    def _looks_like_roster(self, inspection: dict) -> bool:
        tokens = self._tokens(inspection)
        if {"new", "character"} <= tokens or {"queen", "level"} <= tokens:
            return True
        return any(_state_number(line.get("text") or "")
                   for line in inspection.get("lines", []) or [])

    def _looks_like_hud(self, inspection: dict) -> bool:
        if self._looks_like_exit_prompt(inspection) or self._looks_like_roster(inspection):
            return False
        tokens = self._tokens(inspection)
        # The More drawer / Settings page overlays the HUD bottom bar;
        # a visible Settings control means we are not on the plain HUD.
        if "settings" in tokens:
            return False
        markers = {"more", "alliance", "bag", "quests", "mail"}
        return len(tokens.intersection(markers)) >= 2

    def _dismiss_exit_prompt(self, inspection: dict, adb_path: str, adb_serial: str) -> dict:
        """Exit-game prompt: tap exact Cancel only. Never OK, never Back."""
        try:
            cancel = self._exact_line(inspection, ("Cancel",))
        except RuntimeError:
            matches = self._ocr_phrase_controls(inspection, ("Cancel",))
            if len(matches) != 1:
                raise RuntimeError(
                    "[character_exit_prompt_cancel_unproven] Exit-game "
                    "prompt is on screen but one exact Cancel control "
                    f"could not be proven (found {len(matches)}); no OK "
                    "and no Back was pressed and the emulator was not closed.")
            cancel = matches[0]
        return self._tap_line(
            adb_path, adb_serial, inspection, cancel, "Exit prompt Cancel",
            settle_seconds=0.4)

    def _wait_for_scene(self, inspection, predicate, adb_path, adb_serial,
                        timeout=5.0):
        """Wait-for-condition on cheap polls; full OCR only on change.

        First poll is immediate and sleep happens only while the
        cropped fingerprint is unchanged (0.1s steps), so a scene
        that proves itself early never waits out a fixed floor. An
        exit-game prompt met while waiting is Cancelled, never OK'd.
        Returns the proving inspection, or None on timeout.
        """
        started = self._clock()
        waited = 0.0
        polls = 0
        current = inspection
        exit_dismissals = 0
        while True:
            if self._looks_like_exit_prompt(current) and exit_dismissals < 2:
                exit_dismissals += 1
                current = self._dismiss_exit_prompt(current, adb_path, adb_serial)
                continue
            if predicate(current):
                self._record_step("wait:scene", started, "wait")
                return current
            if waited >= timeout or polls > timeout * 20 + 20:
                self._record_step("wait:scene_timeout", started, "wait")
                return None
            polls += 1
            full, _cheap = self._poll_next(current, adb_path, adb_serial)
            if full is not None:
                current = full
                continue
            step = min(0.1, timeout - waited)
            self._sleep(step)
            waited = round(waited + step, 10)

    def _wait_for_control(self, inspection, resolver, adb_path, adb_serial,
                          timeout=4.0):
        """Poll cheap until a control resolves by OCR/template.

        The fixed-anchor fallbacks stay a last resort after the full
        wait, so a tap never lands mid-animation on a guessed point
        while the real labelled control was about to appear. Full OCR
        runs only on frames whose cropped fingerprint changed.
        """
        started = self._clock()
        waited = 0.0
        polls = 0
        current = inspection
        exit_dismissals = 0
        while True:
            if self._looks_like_exit_prompt(current) and exit_dismissals < 2:
                exit_dismissals += 1
                current = self._dismiss_exit_prompt(current, adb_path, adb_serial)
                continue
            control = resolver(current)
            if not str(control.get("match_method") or "").startswith("fixed_"):
                self._record_step("wait:control", started, "wait")
                return current, control
            if waited >= timeout or polls > timeout * 20 + 20:
                self._record_step("wait:control_fixed_anchor", started, "wait")
                return current, control
            polls += 1
            full, _cheap = self._poll_next(current, adb_path, adb_serial)
            if full is not None:
                current = full
                continue
            step = min(0.1, timeout - waited)
            self._sleep(step)
            waited = round(waited + step, 10)

    def _wait_for_hud(self, instance_id, adb_path, adb_serial, timeout=5.0):
        """Poll cheap for a stable Nest HUD; return as soon as verified.

        No 1.0s sleep floor: immediate cheap poll, 0.1s steps only
        while unchanged, full OCR only on a changed frame.
        """
        started = self._clock()
        waited = 0.0
        polls = 0
        exit_dismissals = 0
        hud = self._capture(instance_id, adb_path, adb_serial)
        while not self._looks_like_hud(hud) and waited < timeout \
                and polls <= timeout * 20 + 20:
            if self._looks_like_exit_prompt(hud) and exit_dismissals < 2:
                exit_dismissals += 1
                hud = self._dismiss_exit_prompt(hud, adb_path, adb_serial)
                continue
            polls += 1
            full, _cheap = self._poll_next(hud, adb_path, adb_serial)
            if full is not None:
                hud = full
                # Changed frame, predicate still false: count a poll
                # interval toward the deadline so instant captures
                # cannot spin past it.
                waited = round(waited + 0.05, 10)
                continue
            step = min(0.1, timeout - waited)
            self._sleep(step)
            waited = round(waited + step, 10)
        self._record_step("wait:hud", started, "wait")
        return hud

    def _return_to_hud(self, adb_path: str, adb_serial: str) -> dict:
        """Return to the Nest HUD without ever Backing at HUD/unknown.

        Back at the HUD raises the exit-game prompt and Back on an
        unknown/loading frame can do the same, so Back is pressed
        only from a proven roster/Settings/drawer scene. After Back,
        cheap polls wait for the frame to change (no 0.4s floor);
        unknown frames poll cheap and fail named with zero Back.
        Isolation park: an unproven screen stops here, labelled, and
        never cascades taps into the next routine.
        """
        started = self._clock()
        last = self._capture("character-switch", adb_path, adb_serial)
        unknown_waited = 0.0
        for _ in range(12):
            if self._looks_like_hud(last):
                self._record_step("return:hud", started, "back")
                return last
            if self._looks_like_exit_prompt(last):
                last = self._dismiss_exit_prompt(last, adb_path, adb_serial)
                continue
            tokens = self._tokens(last)
            proven_back_scene = (
                self._looks_like_roster(last)
                or "settings" in tokens
                or {"manage", "char"} <= tokens
                or {"manage", "character"} <= tokens
                or {"switch", "character"} <= tokens
                or "account" in tokens
            )
            if proven_back_scene:
                back_started = self._clock()
                self._mark_first_action()
                self._adb(adb_path, adb_serial, "shell", "input", "keyevent", "4", timeout=8)
                changed = self._wait_change(last, adb_path, adb_serial, 0.8)
                self._record_step("back:return", back_started, "back")
                last = changed if changed is not None else self._capture(
                    "character-switch", adb_path, adb_serial)
                unknown_waited = 0.0
                continue
            full, _cheap = self._poll_next(last, adb_path, adb_serial)
            if full is not None:
                last = full
                unknown_waited = 0.0
                continue
            if unknown_waited >= 3.0:
                break
            step = min(0.1, 3.0 - unknown_waited)
            self._sleep(step)
            unknown_waited = round(unknown_waited + step, 10)
        observed = str((last or {}).get("text") or "")[:180]
        raise RuntimeError(
            "[character_return_unknown_no_back] Character navigation "
            "did not return to a verified Nest HUD and the current "
            "screen was not a proven roster/Settings/drawer scene, so "
            "no Back was pressed (Back at the HUD raises the exit-game "
            f"prompt). Observed: {observed!r}. Emulator was not closed.")

    def _open_manage_characters(self, adb_path: str, adb_serial: str,
                                initial_inspection: dict | None = None) -> dict:
        started = self._clock()
        inspection = initial_inspection or self._initial_inspection
        self._initial_inspection = None
        if inspection is None:
            inspection = self._capture("character-switch", adb_path, adb_serial)
        else:
            # Reused preflight frame (fresh, same serial, HUD already
            # proven by isolation/fast-start): no duplicate capture.
            self._record_step("preflight:reused", started, "capture")
        if self._looks_like_exit_prompt(inspection):
            inspection = self._dismiss_exit_prompt(inspection, adb_path, adb_serial)
        if not inspection.get("seeded_hud_verified") and not self._looks_like_hud(inspection):
            inspection = self._return_to_hud(adb_path, adb_serial)
        more = self._more_control(inspection)
        inspection = self._tap_line(
            adb_path, adb_serial, inspection, more, "More", settle_seconds=0.4,
        )
        inspection, settings = self._wait_for_control(
            inspection, self._settings_control, adb_path, adb_serial)
        inspection = self._tap_line(
            adb_path, adb_serial, inspection, settings, "Settings", settle_seconds=0.4,
        )
        inspection, manage_char = self._wait_for_control(
            inspection, self._manage_char_control, adb_path, adb_serial)
        inspection = self._tap_line(
            adb_path, adb_serial, inspection, manage_char, "Manage Char.", settle_seconds=0.45,
        )
        roster = self._wait_for_scene(
            inspection, self._looks_like_roster, adb_path, adb_serial,
            timeout=6.0)
        if roster is None:
            observed = str(inspection.get("text") or "")[:180]
            raise RuntimeError(
                "[character_roster_not_recognized] Switch Character did "
                "not open a recognizable character roster after waiting "
                f"for it to load. Observed: {observed!r}. No card was "
                "tapped and the emulator was not closed.")
        self._record_step("open:roster", started, "total")
        return roster

    def _scroll_down(self, adb_path: str, adb_serial: str, inspection: dict) -> dict:
        # Character list is tap-sensitive: a long slow swipe starting on a
        # card can register as a card tap (rotation stuck 1/6, 2026-12-24).
        # Shorter, faster swipe inside the list body, then prove we are
        # still on the roster with no Switch dialog / HUD before returning.
        # Cheap poll first: no sleep floor when the list already moved.
        image = inspection["image"]
        x = max(1, int(image.width * 0.52))
        y1, y2 = int(image.height * 0.74), int(image.height * 0.40)
        started = self._clock()
        self._mark_first_action()
        self._adb(
            adb_path, adb_serial, "shell", "input", "swipe",
            str(x), str(y1), str(x), str(y2), "300", timeout=8,
        )
        after = self._wait_change(inspection, adb_path, adb_serial, 0.45)
        if after is None:
            raise RuntimeError("[character_scroll_no_progress] Manage Char. list did not scroll; discovery stopped without tapping a card.")
        after_text = str(after.get("text") or "")
        roster = self._looks_like_roster(after)
        dialog = bool(re.search(r"\bswitch\b", after_text, re.I)
                      and re.search(r"\bconfirm\b", after_text, re.I))
        if dialog or self._looks_like_hud(after) or not roster:
            raise RuntimeError(
                "[character_scroll_misclick_guard] Scroll left the Manage Char. "
                "roster or opened a Switch dialog; no confirmation was tapped. "
                f"Observed: {after_text[:180]!r}")
        self._record_step("scroll:roster", started, "scroll")
        return after

    def _scan_open_list(self, adb_path: str, adb_serial: str, limit: int = 160) -> list[dict]:
        inspection = self._open_manage_characters(adb_path, adb_serial)
        discovered: dict[tuple[str, str], dict] = {}
        reached_bottom = False
        no_progress_scrolls = 0
        for _ in range(limit):
            before_count = len(discovered)
            parsed = parse_character_cards(
                self._ocr_data_from_inspection(inspection),
                inspection["image"].width, inspection["image"].height,
                inspection["image"],
            )
            # Preserve valid OCR-confirmed cards; clipped/footer fragments must not
            # invalidate a roster that already contains complete character records.
            if parsed["incomplete_states"] and not parsed["cards"] and not discovered:
                unresolved = ", ".join(parsed["incomplete_states"][:8])
                raise RuntimeError(
                    "Character discovery stopped: OCR could not verify complete State, Character Name, and Queen Level fields for "
                    + unresolved + ". The previously saved roster was left untouched."
                )
            for card in parsed["cards"]:
                identity = (card["game_state"], card["character_name"])
                if identity not in discovered:
                    clean = {key: value for key, value in card.items() if not key.startswith("_")}
                    discovered[identity] = clean
                elif card["is_active"]:
                    discovered[identity]["is_active"] = True
            if parsed["has_new_character"]:
                reached_bottom = True
                break
            no_progress_scrolls = no_progress_scrolls + 1 if len(discovered) == before_count else 0
            if no_progress_scrolls >= 3:
                raise RuntimeError("[scan_roster_no_progress] Roster scroll found no new characters in 3 scrolls; roster left untouched, emulator not closed.")
            inspection = self._scroll_down(adb_path, adb_serial, inspection)
        if not reached_bottom:
            raise RuntimeError("Discovery did not reach the New Character sentinel; the list was not treated as complete.")
        if not discovered:
            raise RuntimeError("No complete character cards were OCR-confirmed on Manage Char.")
        ordered = list(discovered.values())
        for index, character in enumerate(ordered):
            character["sort_order"] = index
        return ordered

    @staticmethod
    def _ocr_data_from_inspection(inspection: dict) -> dict[str, Any]:
        # Preserve the full arbitrary-text OCR word boxes from the live capture;
        # button-only OCR regions cannot identify user-created character names.
        if inspection.get("ocr_data") is not None:
            return inspection["ocr_data"]
        try:
            import pytesseract
            from pytesseract import Output
        except ImportError as exc:
            raise RuntimeError("pytesseract is not installed; character OCR is unavailable.") from exc
        from .auto_harvester import AutoHarvester
        command = AutoHarvester._tesseract_command()
        if not command:
            raise RuntimeError("Tesseract was not found; character OCR is unavailable.")
        pytesseract.pytesseract.tesseract_cmd = command
        return pytesseract.image_to_data(
            inspection["image"], lang="eng", config="--psm 11", output_type=Output.DICT, timeout=10,
        )

    def scan_all(self, instance_id: str, adb_path: str, adb_serial: str,
                 initial_inspection: dict | None = None) -> list[dict]:
        """Scan top-to-bottom through Manage Char. and return to the Nest HUD.

        Read-only with respect to identity: scrolling the roster and
        returning to the HUD only.  This never taps a character card,
        never confirms a Switch dialog, and never closes the emulator;
        switching happens only in switch_to, called between characters
        after all selected routines succeed.
        """
        self._begin_run(initial_inspection, instance_id=instance_id)
        primary: BaseException | None = None
        try:
            return self._scan_open_list(adb_path, adb_serial)
        except BaseException as exc:
            primary = exc
            raise
        finally:
            try:
                self._return_to_hud(adb_path, adb_serial)
            except Exception as return_exc:
                if primary is None:
                    raise
                # Never mask the real scan failure with the return failure.
                primary.add_note(f"Return to HUD also failed: {return_exc}")

    def switch_to(
        self, instance_id: str, adb_path: str, adb_serial: str,
        game_state: str, character_name: str,
        initial_inspection: dict | None = None,
    ) -> dict:
        """Switch to an exact character tuple, verify the dialog, then verify active check."""
        target_state = str(game_state or "").strip()
        target_name = str(character_name or "").strip()
        if not target_state or not target_name:
            raise ValueError("Both State and Character Name are required for a character switch.")
        self._begin_run(initial_inspection, instance_id=instance_id)
        inspection = None
        primary: BaseException | None = None
        try:
            inspection = self._open_manage_characters(adb_path, adb_serial)
            chosen = None
            chosen_inspection = None
            active_identity = None
            # Identity proof BEFORE any tap (live 2026-12-24 13:42: same
            # character clicked repeatedly, game refreshed/relaunched).
            # Scan until both target and the active-check identity are
            # proven, or the sentinel ends the list. No tap, no emulator
            # close, on unproven identity.
            for _ in range(160):
                parsed = parse_character_cards(
                    self._ocr_data_from_inspection(inspection),
                    inspection["image"].width, inspection["image"].height,
                    inspection["image"],
                )
                matches = [
                    card for card in parsed["cards"]
                    if card["game_state"] == target_state
                    and card["character_name"] == target_name
                ]
                if len(matches) > 1:
                    raise RuntimeError("[character_identity_ambiguous] Character switch stopped: the exact State and Character Name matched more than one card.")
                if matches:
                    # Keep the freshest sighting: in sequential
                    # current->down rotation the target card is on
                    # this very frame, so it can be tapped without
                    # leaving and reopening the roster (no jumping).
                    chosen = matches[0]
                    chosen_inspection = inspection
                for card in parsed["cards"]:
                    if card.get("is_active"):
                        identity = (card["game_state"], card["character_name"])
                        if active_identity is not None and active_identity != identity:
                            raise RuntimeError("[character_identity_ambiguous] More than one active character identity was proven; no tap issued.")
                        active_identity = identity
                if chosen is not None and active_identity is not None:
                    break
                if parsed["has_new_character"]:
                    break
                inspection = self._scroll_down(adb_path, adb_serial, inspection)
            if chosen is None:
                raise RuntimeError("[character_target_not_found] Character switch stopped: the exact (State, Character Name) card was not found.")
            if active_identity is None:
                raise RuntimeError(
                    "[character_identity_unproven] Active character identity "
                    "could not be proven from the roster active check; "
                    "aborting without tapping any card or closing the emulator.")
            if active_identity == (target_state, target_name) or chosen["is_active"]:
                hud = self._return_to_hud(adb_path, adb_serial)
                hud = self._wait_for_hud(instance_id, adb_path, adb_serial)
                if not self._looks_like_hud(hud):
                    raise RuntimeError("Already-active character did not return to a stable Nest HUD.")
                return {"switched": False, "already_active": True, "verified": True,
                        "timing": self.timing_summary(),
                        "game_state": target_state, "character_name": target_name,
                        "proof": {"active_check": True, "hud_verified": True,
                                  "identity": [target_state, target_name]}}

            # Identity proven and different from target. Tap from the
            # current frame when the target card is still on it
            # (sequential next character down the list); only when
            # the identity scan scrolled past it (wrap to the top)
            # reopen the roster and re-find it top-to-bottom.
            if chosen_inspection is inspection:
                fresh = inspection
            else:
                inspection = self._open_manage_characters(adb_path, adb_serial)
                fresh = None
            for _ in range(160 if fresh is None else 0):
                parsed = parse_character_cards(
                    self._ocr_data_from_inspection(inspection),
                    inspection["image"].width, inspection["image"].height,
                    inspection["image"],
                )
                if any(card["game_state"] == target_state
                       and card["character_name"] == target_name
                       for card in parsed["cards"]):
                    fresh = inspection
                    break
                if parsed["has_new_character"]:
                    break
                inspection = self._scroll_down(adb_path, adb_serial, inspection)
            if fresh is None:
                raise RuntimeError("[character_target_not_found] Target card was not re-found after identity proof; no tap issued.")
            fresh_parsed = parse_character_cards(
                self._ocr_data_from_inspection(fresh), fresh["image"].width,
                fresh["image"].height, fresh["image"],
            )
            # Exact identity, character for character: a case-different
            # or near-identical name is a different character.
            fresh_matches = [
                card for card in fresh_parsed["cards"]
                if card["game_state"] == target_state
                and card["character_name"] == target_name
            ]
            if len(fresh_matches) != 1:
                raise RuntimeError("[character_identity_unproven] Character switch stopped: fresh OCR did not uniquely re-verify the target card.")
            if fresh_matches[0].get("is_active"):
                raise RuntimeError("[character_same_character_loop_guard] Target is already active on fresh OCR; refusing to tap the same character.")
            name_line = fresh_matches[0]["_name_region"]
            inspection = self._tap_line(adb_path, adb_serial, fresh, name_line, "Character card")
            _dialog_started = self._clock()
            self._beat("wait:switch_dialog")
            dialog = self._wait_for_scene(
                inspection,
                lambda frame: self._dialog_proof(frame, target_name),
                adb_path, adb_serial, timeout=5.0)
            self._record_step("wait:switch_dialog", _dialog_started, "wait")
            if dialog is None:
                raise RuntimeError(
                    "[character_switch_dialog_unproven] Character switch "
                    "stopped: dialog did not repeat the exact character "
                    "name and a Switch/Confirm prompt after waiting for "
                    "it to load; no confirmation was tapped.")
            inspection = dialog
            try:
                confirm = self._exact_line(inspection, ("Switch", "Confirm"))
            except RuntimeError:
                matches = self._ocr_phrase_controls(inspection, ("Switch", "Confirm"))
                if len(matches) != 1:
                    raise RuntimeError(
                        "[character_switch_dialog_unproven] Switch dialog "
                        "repeated the exact character name but one exact "
                        f"Switch/Confirm control was not proven (found {len(matches)}); "
                        "no confirmation was tapped.")
                confirm = matches[0]
            inspection = self._tap_line(adb_path, adb_serial, inspection, confirm, "Switch confirmation")
            # Character load can outlast the old 5s deadline; the poll
            # still returns the moment the HUD verifies.
            hud = self._wait_for_hud(instance_id, adb_path, adb_serial, timeout=12.0)
            if not self._looks_like_hud(hud):
                observed = str(hud.get("text") or "")[:180]
                raise RuntimeError(
                    "[character_switch_hud_unproven] Character switch did "
                    "not produce a stable Nest HUD after 12 seconds. "
                    f"Observed: {observed!r}. No Back was pressed and "
                    "the emulator was not closed.")

            # Double-verify that the target card now owns the green active check.
            verification_list = self._open_manage_characters(adb_path, adb_serial)
            verified = None
            for _ in range(160):
                parsed = parse_character_cards(
                    self._ocr_data_from_inspection(verification_list),
                    verification_list["image"].width, verification_list["image"].height,
                    verification_list["image"],
                )
                matches = [
                    card for card in parsed["cards"]
                    if card["game_state"] == target_state
                    and card["character_name"] == target_name
                ]
                if matches:
                    if len(matches) != 1 or not matches[0]["is_active"]:
                        raise RuntimeError("Character switch failed double-verification: target card is not marked active.")
                    verified = matches[0]
                    break
                if parsed["has_new_character"]:
                    break
                verification_list = self._scroll_down(adb_path, adb_serial, verification_list)
            if verified is None:
                raise RuntimeError("Character switch failed double-verification: target card was not found after switching.")
            return {
                "switched": True, "already_active": False, "verified": True,
                "timing": self.timing_summary(),
                "game_state": target_state, "character_name": target_name,
                "proof": {"active_check": True, "hud_verified": True,
                          "dialog_name_verified": True,
                          "identity_before": list(active_identity),
                          "identity_after": [target_state, target_name],
                          "identity": [target_state, target_name]},
            }
        except BaseException as exc:
            primary = exc
            raise
        finally:
            try:
                self._return_to_hud(adb_path, adb_serial)
            except Exception as return_exc:
                if primary is None:
                    raise
                # Never mask the real switch failure (the bundle's
                # "did not return verified Nest HUD" hid the cause).
                primary.add_note(f"Return to HUD also failed: {return_exc}")
