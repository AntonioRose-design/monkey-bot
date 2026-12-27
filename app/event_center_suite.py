"""Safe, modular parsers and image planners for rotating Ant Legion events."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterable

try:
    from PIL import Image, ImageOps
except ImportError:  # Event parsing remains usable without image-planning helpers.
    Image = ImageOps = None

EVENT_MODULES_BY_TAB = {
    "Regular Events": (
        "Specialized Ant Operation", "Bug Flipper", "Food Tussle", "Strike First",
        "Alliance Flag Capture", "Personal Activity", "Improve Specialized Ant", "Ant Quiz",
    ),
    "Holiday Events": (
        "Dream Manor", "Lucky Gold Egg", "Lucky Gold Egg Pass", "Aggression", "Rare Hatchery",
    ),
}
EVENT_HANDLER_KEYS = {
    "Specialized Ant Operation": "specialized_ant_operation",
    "Bug Flipper": "bug_flipper",
    "Food Tussle": "food_tussle",
    "Strike First": "strike_first",
    "Dream Manor": "dream_manor",
    "Lucky Gold Egg": "lucky_gold_egg",
    "Lucky Gold Egg Pass": "lucky_gold_egg_pass",
    "Aggression": "aggression",
    "Alliance Flag Capture": "alliance_flag_capture",
    "Personal Activity": "personal_activity",
    "Improve Specialized Ant": "improve_specialized_ant",
    "Ant Quiz": "ant_quiz",
    "Rare Hatchery": "rare_hatchery",
}
EVENT_MODULE_NAMES = tuple(event for events in EVENT_MODULES_BY_TAB.values() for event in events)
# Named Event Center events with NO action handler: the sweep opens and
# scans them, then reports scan_only. Single source for the UI/API label
# so scan-only coverage can never silently read as automation.
SCAN_ONLY_EVENT_NAMES = (
    "Global Ace Ant", "Elite Tournament", "Break Through", "Garden Mayhem",
    "Jester's Showtime", "Advent Calendar Gift Box", "Lucky Carnival",
    "Gala Shop",
)
EVENT_COVERAGE = {
    **{name: "handler" for name in EVENT_HANDLER_KEYS},
    **{name: "scan_only" for name in SCAN_ONLY_EVENT_NAMES},
}
EVENT_OPTION_KEYS = {
    "Specialized Ant Operation": "specialized_ant_operation_enabled",
    "Bug Flipper": "bug_flipper_enabled",
    "Food Tussle": "food_tussle_enabled",
    "Strike First": "strike_first_enabled",
    "Dream Manor": "dream_manor_enabled",
    "Lucky Gold Egg": "lucky_gold_egg_pass_enabled",
    "Lucky Gold Egg Pass": "lucky_gold_egg_pass_enabled",
    "Aggression": "aggression_enabled",
    "Alliance Flag Capture": "alliance_flag_capture_enabled",
    "Personal Activity": "personal_activity_enabled",
    "Improve Specialized Ant": "improve_specialized_ant_enabled",
    "Ant Quiz": "ant_quiz_enabled",
    "Rare Hatchery": "rare_hatchery_enabled",
}
SAFE_EVENT_CLAIM_LABELS = ("Claim All", "Claim More", "Claim")
BLOCKED_EVENT_LABELS = frozenset({
    "Advance", "Buy Pack", "Buy", "Purchase", "Unlock", "Top Up",
    "Make a top-up", "Purchase any pack", "Buy & Use", "Confirm", "Go", "+", "＋", "Plus",
})
EVENT_PAID_SURFACE_PATTERNS = (
    r"\b(?:buy|purchase|spend)\b.{0,45}\b(?:diamonds?|gems?|hammer|attempt)\b",
)


def event_safe_context_text(screen_text: str) -> str:
    """Remove separately displayed paid-pass offer copy from text passed to action guards.

    The corresponding targets remain blocked by label. Diamond purchase prompts
    are deliberately retained and still stop the action.
    """
    text = re.sub(r"Lucky Gold Egg Pass", "Lucky Gold Egg", str(screen_text or ""), flags=re.IGNORECASE)
    text = re.sub(r"\bPass\s+Points?\b", "Points", text, flags=re.IGNORECASE)
    kept = []
    for line in text.splitlines():
        if re.search(r"\$\s*\d+(?:\.\d{2})?", line):
            continue
        if re.search(r"\b(?:make\s+a\s+top[ -]?up|purchase\s+any\s+pack|buy\s+pack)\b", line, re.IGNORECASE):
            continue
        kept.append(line)
    return "\n".join(kept)


def event_paid_surface_reason(screen_text: str) -> str | None:
    """Return a reason whenever a known hard-blocked paid surface is visible."""
    text = str(screen_text or "")
    for pattern in EVENT_PAID_SURFACE_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return f"blocked paid control/text detected: {match.group(0)[:80]}"
    if re.search(r"(?:💎|diamond|gem).{0,36}(?:buy|purchase|spend|confirm)|(?:buy|purchase|spend|confirm).{0,36}(?:💎|diamond|gem)", text, re.IGNORECASE):
        return "Diamond/gem purchase surface detected"
    return None


def parse_free_attempts(screen_text: str) -> dict[str, int] | None:
    """Parse explicit Free X/Y counters; never infer missing attempts."""
    match = re.search(r"\bFree\s*[:：]?\s*(\d{1,2})\s*/\s*(\d{1,2})\b", str(screen_text or ""), re.IGNORECASE)
    if not match:
        return None
    current, maximum = int(match.group(1)), int(match.group(2))
    if maximum <= 0 or maximum > 20 or current > maximum:
        return None
    return {"remaining": current, "maximum": maximum}


def parse_attempts_left(screen_text: str) -> int | None:
    match = re.search(r"\bAttempts?\s+left\s*[:：]?\s*(\d{1,2})\b", str(screen_text or ""), re.IGNORECASE)
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 <= value <= 20 else None


def parse_owned_counter(screen_text: str, names: Iterable[str]) -> int | None:
    escaped = "|".join(re.escape(str(name)) for name in names)
    if not escaped:
        return None
    for pattern in (
        rf"(?:{escaped})\s*[:：]?\s*(\d{{1,4}})",
        rf"(\d{{1,4}})\s*(?:{escaped})",
    ):
        match = re.search(pattern, str(screen_text or ""), re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def parse_cookie_coordinates(screen_text: str) -> tuple[int, int] | None:
    match = re.search(
        r"\bCookie\s+Coordinates?\s*[:：]?\s*\(?\s*(\d{1,5})\s*[,，]\s*(\d{1,5})\s*\)?",
        str(screen_text or ""), re.IGNORECASE,
    )
    if not match:
        return None
    x, y = int(match.group(1)), int(match.group(2))
    return (x, y) if 0 <= x <= 9999 and 0 <= y <= 9999 else None


def parse_stage_number(screen_text: str) -> int | None:
    match = re.search(r"\bStage\s*([1-4])\b", str(screen_text or ""), re.IGNORECASE)
    return int(match.group(1)) if match else None


def parse_hammer_count(screen_text: str) -> int | None:
    parsed = parse_owned_counter(screen_text, ("Hammers", "Hammer"))
    if parsed is not None:
        return parsed
    match = re.search(r"🔨\s*[>：:]\s*(\d{1,4})", str(screen_text or ""))
    return int(match.group(1)) if match else None


def parse_key_count(screen_text: str) -> int | None:
    parsed = parse_owned_counter(screen_text, ("Keys", "Key"))
    if parsed is not None:
        return parsed
    match = re.search(r"🔑\s*[>：:]\s*(\d{1,4})", str(screen_text or ""))
    return int(match.group(1)) if match else None


def normalized_event_claims(inspection: dict[str, Any]) -> list[dict[str, Any]]:
    """Only exact Claim controls carrying their own visual red-dot badge qualify."""
    image = inspection.get("image")
    if image is None:
        return []
    from .auto_explorer import has_red_notification_badge
    accepted = []
    for region in inspection.get("regions", []):
        if str(region.get("label") or "").strip() in SAFE_EVENT_CLAIM_LABELS:
            if has_red_notification_badge(image, region):
                accepted.append(region)
    accepted.sort(key=lambda item: (
        0 if str(item.get("label") or "") == "Claim All" else
        1 if str(item.get("label") or "") == "Claim More" else 2,
        int(item.get("top", 0)), int(item.get("left", 0)),
    ))
    return accepted


def dhash64(image: Image.Image) -> str:
    """Return a 16-hex perceptual dHash from a detected event card/tile crop."""
    if not isinstance(image, Image.Image) or image.width < 8 or image.height < 8:
        raise ValueError("A valid card/tile crop is required.")
    sample = ImageOps.grayscale(image).resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(sample.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | int(pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    return f"{bits:016x}"


def crop_card64(image: Image.Image, box: dict[str, Any]) -> Image.Image:
    """Capture the centered 64x64 fingerprint crop from a detected card/tile box."""
    left, top = int(box.get("left", 0)), int(box.get("top", 0))
    width, height = int(box.get("width", 0)), int(box.get("height", 0))
    if width < 12 or height < 12:
        raise ValueError("Detected card bounds are too small.")
    inset_x, inset_y = max(2, int(width * .12)), max(2, int(height * .12))
    crop = image.crop((
        max(0, left + inset_x), max(0, top + inset_y),
        min(image.width, left + width - inset_x),
        min(image.height, top + height - inset_y),
    ))
    if crop.width < 8 or crop.height < 8:
        raise ValueError("Card crop is outside the current screen.")
    return crop.resize((64, 64), Image.Resampling.LANCZOS)


def matching_memory_index(fingerprint: str, cache: dict[str, int], *, exclude: int | None = None) -> int | None:
    index = cache.get(str(fingerprint).lower())
    return index if index is not None and index != exclude else None


def plan_memory_pair(fingerprints: Iterable[str]) -> list[tuple[int, int]]:
    values = [str(value).lower() for value in fingerprints]
    if len(values) != 20 or any(not re.fullmatch(r"[0-9a-f]{16}", value) for value in values):
        raise ValueError("Bug Flipper requires exactly 20 valid card dHashes.")
    groups: dict[str, list[int]] = defaultdict(list)
    for index, value in enumerate(values):
        groups[value].append(index)
    if any(len(indexes) != 2 for indexes in groups.values()) or len(groups) != 10:
        raise ValueError("Each Bug Flipper fingerprint must occur in exactly one pair.")
    return [(indexes[0], indexes[1]) for indexes in groups.values()]


def tile_signature64(image: Image.Image) -> str:
    """Combine dHash with a coarse RGB cluster to separate similarly shaped tiles."""
    crop = image.convert("RGB").resize((8, 8), Image.Resampling.BOX)
    buckets: dict[tuple[int, int, int], int] = defaultdict(int)
    for red, green, blue in crop.getdata():
        key = (red // 64, green // 64, blue // 64)
        buckets[key] += 1
    dominant = max(buckets.items(), key=lambda item: item[1])[0]
    color_code = (dominant[0] << 4) | (dominant[1] << 2) | dominant[2]
    return dhash64(image) + f"{color_code:02x}"


def choose_matching_triple(fingerprints: Iterable[str], tray_count: int, tray_capacity: int = 7) -> tuple[int, int, int] | None:
    """Return only a visible matching triple; isolated additions are never planned."""
    if not 0 <= int(tray_count) <= tray_capacity:
        raise ValueError("Dream Manor tray count is outside the seven-slot limit.")
    groups: dict[str, list[int]] = defaultdict(list)
    for index, value in enumerate(str(x).lower() for x in fingerprints):
        if re.fullmatch(r"[0-9a-f]{16}(?:[0-9a-f]{2})?", value):
            groups[value].append(index)
    triples = [indexes[:3] for indexes in groups.values() if len(indexes) >= 3]
    return tuple(triples[0]) if triples else None


def parse_tray_count(screen_text: str) -> int | None:
    text = str(screen_text or "")
    for pattern in (r"\b(?:tray|slots?)\s*[:：]?\s*(\d)\s*/\s*7\b", r"\b(\d)\s*/\s*7\s*(?:tray|slots?)\b"):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            value = int(match.group(1))
            return value if 0 <= value <= 7 else None
    return None


def event_handler_for(name: str) -> str | None:
    return EVENT_HANDLER_KEYS.get(str(name or "").strip())


def normalize_quiz_text(value: str) -> str:
    """Normalize OCR text without inventing or broadening answer matches."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def match_quiz_answer(question: str, choices: Iterable[str], answer_bank: dict[str, str]) -> str | None:
    """Return an answer only for an exact normalized question and listed choice."""
    normalized_question = normalize_quiz_text(question)
    if not normalized_question or not isinstance(answer_bank, dict):
        return None
    answer = answer_bank.get(normalized_question)
    if not answer:
        return None
    normalized_answer = normalize_quiz_text(answer)
    for choice in choices:
        if normalize_quiz_text(choice) == normalized_answer:
            return str(choice)
    return None


def event_module_enabled(name: str, options: dict[str, Any]) -> bool:
    """Respect the Matrix checkbox before opening an individual event card.

    Unknown/legacy event names preserve their existing behavior, while the
    seven configured toggles gate all eight event handler names (Egg + Pass
    intentionally share one user-facing checkbox).
    """
    option_key = EVENT_OPTION_KEYS.get(str(name or "").strip())
    if option_key is None:
        return True
    return isinstance(options, dict) and options.get(option_key, True) is True
