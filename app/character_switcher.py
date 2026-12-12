"""Fail-closed Ant Legion Manage Char. discovery and switching for LDPlayer.

The module never taps New Character. Card taps require an exact (state, name)
match from fresh OCR, and switch confirmation requires the target name again.
"""
from __future__ import annotations

import re
import subprocess
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .process_utils import run_hidden

_STATE_RE = re.compile(r"\bS\s*(\d{1,5})\s*STATE\b|\bSTATE\s*S\s*(\d{1,5})\b", re.I)
_QUEEN_RE = re.compile(r"\bQUEEN\s*LEVEL\s*[:：]?\s*(\d{1,3})\b", re.I)
_EXCLUDED_NAMES = {
    "manage char", "manage characters", "new character", "queen level",
    "settings", "more", "switch", "confirm", "cancel", "back", "close",
    "state", "select", "current character",
}


def character_key(instance_id: str, game_state: str, character_name: str) -> str:
    """Stable id across rescans of the same LDPlayer login."""
    identity = f"{instance_id.strip()}|{game_state.strip()}|{character_name.strip()}"
    return str(uuid5(NAMESPACE_URL, "monkey-bot-character:" + identity))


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
    """Parse ordered character cards from raw Tesseract image_to_data output."""
    lines = _ocr_lines(data)
    full_text = " ".join(line["text"] for line in lines)
    sentinel = any(re.search(r"\bNEW\s+CHARACTER\b", line["text"], re.I) for line in lines)
    state_lines = [(index, line, _state_number(line["text"]))
                   for index, line in enumerate(lines) if _state_number(line["text"])]
    cards: list[dict[str, Any]] = []
    incomplete: list[str] = []
    used_names: set[tuple[str, str]] = set()
    for state_index, (line_index, state_line, state) in enumerate(state_lines):
        next_y = (
            int(state_lines[state_index + 1][1]["top"])
            if state_index + 1 < len(state_lines) else height + 1
        )
        start_y = max(0, int(state_line["top"]) - 115)
        end_y = min(height, max(int(state_line["top"]) + 115, next_y - 18))
        candidates = [
            line for line in lines
            if start_y <= int(line["top"]) <= end_y
            and not _state_number(line["text"])
            and _queen_level(line["text"]) is None
            and _norm(line["text"]) not in _EXCLUDED_NAMES
            and not re.search(r"\bNEW\s+CHARACTER\b", line["text"], re.I)
            and len(line["text"].strip()) >= 2
            and len(line["text"].strip()) <= 72
        ]
        queen_candidates = [
            line for line in lines
            if abs(int(line["top"]) - int(state_line["top"])) <= 180
            and _queen_level(line["text"]) is not None
        ]
        queen_line = min(
            queen_candidates,
            key=lambda item: abs(int(item["top"]) - int(state_line["top"])),
            default=None,
        )
        if not candidates or queen_line is None:
            incomplete.append(state)
            continue
        midpoint = (
            int(state_line["top"]) + int(state_line["height"]) / 2
            + int(queen_line["top"]) + int(queen_line["height"]) / 2
        ) / 2
        name_line = min(
            candidates,
            key=lambda item: (
                abs((int(item["top"]) + int(item["height"]) / 2) - midpoint),
                -float(item["confidence"]),
            ),
        )
        name = re.sub(r"\s+", " ", name_line["text"]).strip()
        # Require a letter and reject common labels; do not guess from fragments.
        if not re.search(r"[A-Za-z]", name) or _norm(name) in _EXCLUDED_NAMES:
            incomplete.append(state)
            continue
        identity = (state, name)
        if identity in used_names:
            continue
        used_names.add(identity)
        cards.append({
            "game_state": state,
            "character_name": name,
            "queen_level": _queen_level(queen_line["text"]),
            "is_active": _green_check(image, state_line, queen_line),
            "sort_order": len(cards),
            "_name_region": dict(name_line),
            "_state_region": dict(state_line),
            "_queen_region": dict(queen_line),
        })
    cards.sort(key=lambda item: (item["_state_region"]["top"], item["_state_region"]["left"]))
    for index, card in enumerate(cards):
        card["sort_order"] = index
    return {
        "cards": cards,
        "has_new_character": sentinel,
        "incomplete_states": incomplete,
        "text": full_text,
        "lines": lines,
    }


class CharacterSwitcher:
    """OCR-first LDPlayer controller for Ant Legion's Manage Char. screen."""

    def __init__(self, sleeper=time.sleep, confidence_floor: float = 72.0):
        self._sleep = sleeper
        self.confidence_floor = float(confidence_floor)

    @staticmethod
    def _adb(adb_path: str, adb_serial: str, *args: str, timeout: int = 12):
        serial = str(adb_serial).strip()
        if not serial:
            raise RuntimeError("Character switching requires a resolved ADB serial.")
        result = run_hidden(
            [adb_path, "-s", serial, *args],
            capture_output=True, text=False, timeout=timeout, check=False,
        )
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace") if isinstance(result.stderr, bytes) else str(result.stderr or "")
            stdout = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else str(result.stdout or "")
            raise RuntimeError((stderr or stdout or "ADB command failed.").strip()[:300])
        return result.stdout or b""

    def _capture(self, instance_id: str, adb_path: str, adb_serial: str) -> dict[str, Any]:
        png = self._adb(adb_path, adb_serial, "exec-out", "screencap", "-p", timeout=15)
        if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("ADB did not return a valid screenshot for character OCR.")
        try:
            import pytesseract
            from pytesseract import Output
            from io import BytesIO
            from PIL import Image
            from .auto_harvester import AutoHarvester, _fingerprint
            command = AutoHarvester._tesseract_command()
            if not command:
                raise RuntimeError("Tesseract was not found; character discovery is unavailable.")
            pytesseract.pytesseract.tesseract_cmd = command
            with Image.open(BytesIO(png)) as opened:
                opened.load()
                image = opened.convert("RGB")
            data = pytesseract.image_to_data(
                image, lang="eng", config="--psm 11", output_type=Output.DICT,
            )
            parsed = parse_character_cards(data, image.width, image.height, image)
            parsed.update({
                "image": image,
                "fingerprint": _fingerprint(image),
                "ocr_data": data,
                "ocr_available": True,
            })
            return parsed
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Character OCR could not inspect the live screen: {str(exc)[:180]}") from exc

    def _tap_line(self, adb_path: str, adb_serial: str, inspection: dict, line: dict, action: str) -> dict:
        if float(line.get("confidence") or 0) < self.confidence_floor:
            raise RuntimeError(f"{action} stopped: OCR confidence was below the safety threshold.")
        image = inspection["image"]
        x = max(0, min(image.width - 1, int(line["left"]) + int(line["width"]) // 2))
        y = max(0, min(image.height - 1, int(line["top"]) + int(line["height"]) // 2))
        self._adb(adb_path, adb_serial, "shell", "input", "tap", str(x), str(y), timeout=8)
        self._sleep(0.65)
        return self._capture("character-switch", adb_path, adb_serial)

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

    def _looks_like_hud(self, inspection: dict) -> bool:
        labels = {_norm(line["text"]) for line in inspection.get("lines", [])}
        markers = {"more", "alliance", "bag", "quests", "worldmap"}
        return len(labels.intersection(markers)) >= 2

    def _return_to_hud(self, adb_path: str, adb_serial: str) -> dict:
        last = None
        for _ in range(4):
            last = self._capture("character-switch", adb_path, adb_serial)
            if self._looks_like_hud(last):
                return last
            self._adb(adb_path, adb_serial, "shell", "input", "keyevent", "4", timeout=8)
            self._sleep(0.4)
        last = self._capture("character-switch", adb_path, adb_serial)
        if not self._looks_like_hud(last):
            raise RuntimeError("Character navigation did not return to a verified Nest HUD.")
        return last

    def _open_manage_characters(self, adb_path: str, adb_serial: str) -> dict:
        inspection = self._capture("character-switch", adb_path, adb_serial)
        if not self._looks_like_hud(inspection):
            inspection = self._return_to_hud(adb_path, adb_serial)
        more = self._exact_line(inspection, ("More",))
        inspection = self._tap_line(adb_path, adb_serial, inspection, more, "More")
        settings = self._exact_line(inspection, ("Settings",))
        inspection = self._tap_line(adb_path, adb_serial, inspection, settings, "Settings")
        manage = self._exact_line(inspection, ("Manage Char.", "Manage Char"))
        inspection = self._tap_line(adb_path, adb_serial, inspection, manage, "Manage Char.")
        if not any(_norm(line["text"]) in {"newcharacter", "queenlevel"} or _state_number(line["text"])
                   for line in inspection["lines"]):
            raise RuntimeError("Manage Char. did not open a recognizable character list.")
        return inspection

    def _scroll_down(self, adb_path: str, adb_serial: str, inspection: dict) -> dict:
        image = inspection["image"]
        x = max(1, int(image.width * 0.52))
        y1, y2 = int(image.height * 0.80), int(image.height * 0.28)
        self._adb(
            adb_path, adb_serial, "shell", "input", "swipe",
            str(x), str(y1), str(x), str(y2), "520", timeout=8,
        )
        self._sleep(0.7)
        after = self._capture("character-switch", adb_path, adb_serial)
        if after["fingerprint"] == inspection["fingerprint"]:
            raise RuntimeError("Manage Char. list did not scroll; discovery stopped without tapping a card.")
        return after

    def _scan_open_list(self, adb_path: str, adb_serial: str, limit: int = 160) -> list[dict]:
        inspection = self._open_manage_characters(adb_path, adb_serial)
        discovered: dict[tuple[str, str], dict] = {}
        reached_bottom = False
        for _ in range(limit):
            parsed = parse_character_cards(
                self._ocr_data_from_inspection(inspection),
                inspection["image"].width, inspection["image"].height,
                inspection["image"],
            )
            if parsed["incomplete_states"]:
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
        import pytesseract
        from pytesseract import Output
        from .auto_harvester import AutoHarvester
        command = AutoHarvester._tesseract_command()
        if not command:
            raise RuntimeError("Tesseract was not found; character OCR is unavailable.")
        pytesseract.pytesseract.tesseract_cmd = command
        return pytesseract.image_to_data(
            inspection["image"], lang="eng", config="--psm 11", output_type=Output.DICT,
        )

    def scan_all(self, instance_id: str, adb_path: str, adb_serial: str) -> list[dict]:
        """Scan top-to-bottom through Manage Char. and always return to the Nest HUD."""
        try:
            return self._scan_open_list(adb_path, adb_serial)
        finally:
            self._return_to_hud(adb_path, adb_serial)

    def switch_to(
        self, instance_id: str, adb_path: str, adb_serial: str,
        game_state: str, character_name: str,
    ) -> dict:
        """Switch to an exact character tuple, verify the dialog, then verify active check."""
        target_state = str(game_state or "").strip()
        target_name = str(character_name or "").strip()
        if not target_state or not target_name:
            raise ValueError("Both State and Character Name are required for a character switch.")
        inspection = None
        try:
            inspection = self._open_manage_characters(adb_path, adb_serial)
            chosen = None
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
                    raise RuntimeError("Character switch stopped: the exact State and Character Name matched more than one card.")
                if matches:
                    chosen = matches[0]
                    break
                if parsed["has_new_character"]:
                    break
                inspection = self._scroll_down(adb_path, adb_serial, inspection)
            if chosen is None:
                raise RuntimeError("Character switch stopped: the exact (State, Character Name) card was not found.")
            if chosen["is_active"]:
                hud = self._return_to_hud(adb_path, adb_serial)
                self._sleep(5.0)
                hud = self._capture(instance_id, adb_path, adb_serial)
                if not self._looks_like_hud(hud):
                    raise RuntimeError("Already-active character did not return to a stable Nest HUD.")
                return {"switched": False, "already_active": True, "verified": True}

            # Capture again immediately before tapping: OCR must still show one
            # exact state/name pair, and the tappable line must be the name itself.
            fresh = self._capture(instance_id, adb_path, adb_serial)
            fresh_parsed = parse_character_cards(
                self._ocr_data_from_inspection(fresh), fresh["image"].width,
                fresh["image"].height, fresh["image"],
            )
            fresh_matches = [
                card for card in fresh_parsed["cards"]
                if card["game_state"].casefold() == target_state.casefold()
                and card["character_name"] == target_name
            ]
            if len(fresh_matches) != 1:
                raise RuntimeError("Character switch stopped: fresh OCR did not uniquely re-verify the target card.")
            name_line = fresh_matches[0]["_name_region"]
            inspection = self._tap_line(adb_path, adb_serial, fresh, name_line, "Character card")
            dialog_text = inspection["text"]
            if target_name not in dialog_text or not any(
                word in dialog_text for word in ("switch", "confirm")
            ):
                raise RuntimeError("Character switch stopped: dialog did not repeat the exact character name and a Switch/Confirm prompt.")
            confirm = self._exact_line(inspection, ("Switch", "Confirm"))
            inspection = self._tap_line(adb_path, adb_serial, inspection, confirm, "Switch confirmation")
            self._sleep(5.0)
            hud = self._capture(instance_id, adb_path, adb_serial)
            if not self._looks_like_hud(hud):
                raise RuntimeError("Character switch did not produce a stable Nest HUD after 5 seconds.")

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
                    if card["game_state"].casefold() == target_state.casefold()
                    and card["character_name"].casefold() == target_name.casefold()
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
                "game_state": target_state, "character_name": target_name,
            }
        finally:
            self._return_to_hud(adb_path, adb_serial)
