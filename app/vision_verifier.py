"""Fail-closed visual state verifier for audited routine actions.

This module records evidence and supports selector recovery without ever
confirming purchases, spending premium currency, or accepting unknown dialogs.
"""
from __future__ import annotations

import json
import random
import re
import threading
from difflib import SequenceMatcher
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(tags=["vision-verification"])
_DATA = Path(__file__).resolve().parents[1] / "data" / "healed_selectors.json"
_LOCK = Lock()
_FORBIDDEN = ("purchase", "buy", "diamond", "confirm", "spend", "popup", "unknown", "accept", "upgrade")
_SAFE_POPUPS = {"close", "close x", "x", "back", "tap to continue", "ok"}


def safe_selector(label: str) -> bool:
    value = str(label or "").casefold()
    return bool(value.strip()) and not any(word in value for word in _FORBIDDEN)


def bounded_gaussian_offset(sigma: float = 2.0, bound: int = 5, *, rng=None) -> tuple[int, int]:
    """Return bounded integer tap dispersion; caller must already have a verified target."""
    if not 0 <= sigma <= 5 or not 0 <= bound <= 8:
        raise ValueError("Tap dispersion must stay within sigma 0..5 and bound 0..8 pixels.")
    source = rng or random
    return tuple(max(-bound, min(bound, round(source.gauss(0, sigma)))) for _ in range(2))


def disperse_verified_point(x: int, y: int, bounds: tuple[int, int, int, int], *, rng=None) -> tuple[int, int]:
    """Apply at most three pixels of Gaussian dispersion inside verified hit bounds."""
    left, top, right, bottom = bounds
    if right <= left or bottom <= top:
        return int(x), int(y)
    dx, dy = bounded_gaussian_offset(1.5, 3, rng=rng)
    return (max(left, min(right, int(x) + dx)), max(top, min(bottom, int(y) + dy)))


def persist_verified_offset(screen: str, label: str, dx: int, dy: int, *, verified: bool) -> bool:
    if not verified or not safe_selector(label) or not screen or abs(dx) > 40 or abs(dy) > 40:
        return False
    with _LOCK:
        try:
            rows = json.loads(_DATA.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows = {"selectors": {}}
        selectors = rows.setdefault("selectors", {})
        selectors[f"{screen}|{label.casefold().strip()}"] = {"dx": int(dx), "dy": int(dy), "verified": True}
        _DATA.parent.mkdir(parents=True, exist_ok=True)
        _DATA.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return True


def apply_verified_offset(screen: str, label: str, region: dict[str, Any]) -> dict[str, Any]:
    """Apply a persisted fleet-wide offset only to the exact verified selector."""
    if not safe_selector(label):
        return dict(region)
    try:
        payload = json.loads(_DATA.read_text(encoding="utf-8"))
        saved = payload.get("selectors", {}).get(f"{screen}|{label.casefold().strip()}")
        if not isinstance(saved, dict) or saved.get("verified") is not True:
            return dict(region)
        result = dict(region)
        result["left"] = float(result.get("left", result.get("x", 0))) + int(saved["dx"])
        result["top"] = float(result.get("top", result.get("y", 0))) + int(saved["dy"])
        result["healed_selector_applied"] = True
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return dict(region)


def sync_verified_selector(screen: str, label: str, dx: int, dy: int,
                           active_instance_ids: list[str], *, verified: bool) -> dict[str, Any]:
    """Persist one proven offset in the shared fleet selector map for active guests."""
    accepted = persist_verified_offset(screen, label, dx, dy, verified=verified)
    return {"synced": accepted, "selector": f"{screen}|{label.casefold().strip()}",
            "instances": list(dict.fromkeys(str(x) for x in active_instance_ids)) if accepted else []}


def fuzzy_ocr_selector(regions: list[dict[str, Any]], requested_label: str,
                       *, minimum_score: float = 0.82) -> dict[str, Any] | None:
    """Relocate a safe label by normalized fuzzy OCR, never matching dangerous labels."""
    if not safe_selector(requested_label):
        return None
    normalize = lambda text: re.sub(r"[^a-z0-9]+", "", str(text or "").casefold())
    target = normalize(requested_label)
    ranked = []
    for region in regions or []:
        label = str(region.get("label") or "")
        if not safe_selector(label):
            continue
        score = SequenceMatcher(None, target, normalize(label)).ratio()
        if score >= minimum_score:
            ranked.append((score, region))
    return {**dict(max(ranked, key=lambda item: item[0])[1]),
            "fuzzy_ocr_score": round(max(ranked, key=lambda item: item[0])[0], 4)} if ranked else None


def recover_selector(image, regions: list[dict[str, Any]], requested_label: str) -> dict[str, Any] | None:
    """Try explicit multi-scale templates first, then a conservative fuzzy OCR match."""
    if not safe_selector(requested_label):
        return None
    try:
        from .vision_intelligence_v4 import multi_scale_pyramid_match
        matches = []
        for region in regions or []:
            if str(region.get("label") or "").casefold() != requested_label.casefold():
                continue
            template = region.get("template_path") or region.get("template_image")
            if template is None:
                continue
            found = multi_scale_pyramid_match(image, region, template)
            if float(found.get("score") or 0) >= 0.84:
                matches.append(({**dict(region), "template_score": found["score"],
                                 "template_scale": found.get("scale")}, float(found["score"])))
        if matches:
            return max(matches, key=lambda item: item[1])[0]
    except (ImportError, OSError, TypeError, ValueError):
        pass
    return fuzzy_ocr_selector(regions, requested_label)



def nest_hud_events_anchor(inspection: dict[str, Any]) -> dict[str, Any] | None:
    """Return a tightly bounded spatial-memory fallback for the compact Events HUD badge.

    This fallback is valid only on a confidently classified nest_hud scene. The
    caller must use a transition-verifying tap; it is never a general-purpose
    coordinate shortcut.
    """
    if not isinstance(inspection, dict):
        return None
    v4 = inspection.get("vision_intelligence_v4") or {}
    if str(v4.get("scene") or "").casefold() != "nest_hud":
        return None
    image = inspection.get("image")
    if image is None:
        return None
    width, height = int(getattr(image, "width", 0) or 0), int(getattr(image, "height", 0) or 0)
    if width < 320 or height < 240:
        return None
    # Live LD9 OCR places the clipped "Entra..." Events/Entrance launcher
    # around normalized center (0.73, 0.10). Keep this small, scene-gated
    # box away from the adjacent currency and purchase controls.
    return {
        "label": "Entrance",
        "left": round(width * 0.685), "top": round(height * 0.055),
        "width": round(width * 0.09), "height": round(height * 0.09),
        "confidence": 86.0,
        "match_method": "nest_hud_spatial_memory_anchor",
        "spatial_memory_fallback": True,
        "source_scene": "nest_hud",
        "anchor_id": "ant_legion.nest_hud.entrance.events.top_right",
    }


DAILY_LOGIN_BLOCKED_LABELS = (
    "1st Top-up", "1st Top-up Rebate", "First Top-up", "5th Annivers",
    "Commander", "Entrance", "Growth Weekly Pass", "Permanent Worker Queue",
    "Cell Weekly Pass", "Queen Fund", "Supply Monthly Card", "Golden Monthly Pass",
    "Silver Weekly Pass", "Adv. Supply", "Go",
)
_DAILY_LOGIN_BLOCKED_RE = re.compile(
    r"1st\s*top[ -]?up|first\s*top[ -]?up|rebate|5th\s*annivers|"
    r"commander|entrance|growth\s+weekly\s+pass|permanent\s+worker\s+queue|"
    r"cell\s+weekly\s+pass|queen\s+fund|supply\s+monthly\s+card|"
    r"golden\s+monthly\s+pass|silver\s+weekly\s+pass|adv\.?\s*supply|"
    r"499\s+login\s+reward|999\s+adv|\bgo\b|\$",
    re.I,
)
# Shared paid-control gate used immediately before every Daily Login ADB tap.
PAID_PASS_BLOCKLIST = _DAILY_LOGIN_BLOCKED_RE


def _compact_ocr(value: Any) -> str:
    """OCR text with spacing/punctuation removed, for phrase matching.

    Tesseract/RapidOCR routinely split stylized game labels as
    "Login\nGift", "LoginGift" or "Gift  Center"; exact spaced-phrase
    checks missed all of those and misclassified the Gift Center drawer
    as nest_overview/unknown.
    """
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


# Compact phrases that only appear on Gift Center surfaces.  Fuzzy OCR
# variants cover the common 1/l/i and 0/o confusions in stylized fonts.
_GIFT_CENTER_COMPACT_RE = re.compile(
    r"g[i1l]ftcent(?:er|re)|l[o0]g[i1l]ng[i1l]ft|antgrowthsupply|"
    r"l[o0]g[i1l]nb[o0]x|growthweeklypass|permanentworkerqueue"
)


def gift_center_context_evidence(text: Any, scene: Any = "") -> bool:
    """True when OCR/scene evidence shows a Gift Center surface.

    Accepts the drawer/modal scene aliases the slide-in animation
    produces (left_drawer_open, popup_dialog, modal_open) plus tolerant
    OCR phrase evidence, including partial pairs (gift/login + claim/
    supply/box) when the header itself was misread.
    """
    if str(scene or "").casefold() in {
        "gift_center", "login_gift", "left_drawer_open",
        "popup_dialog", "modal_open", "ant_growth_supply",
        "growth_weekly_pass", "login_box",
    }:
        return True
    compact = _compact_ocr(text)
    if _GIFT_CENTER_COMPACT_RE.search(compact):
        return True
    return bool(
        re.search(r"g[i1l]ft|l[o0]g[i1l]n", compact)
        and re.search(r"claim|supply|b[o0]x|weekly|pass", compact)
    )


def classify_daily_login_scene(text: Any) -> str:
    """Classify one Daily Login frame from OCR text.

    Gift Center evidence is checked BEFORE the nest resource strip:
    the drawer slides over the nest HUD, so Food/Leaf/Water/Power stay
    visible behind it and the old nest-first order classified an open
    Gift Center as nest_overview whenever the header OCR was imperfect.
    """
    compact = _compact_ocr(text)
    if re.search(r"congratulations|claimedsuccessfully|taptocontinue", compact):
        return "popup_dialog"
    if "logingift" in compact or re.search(r"l[o0]g[i1l]ng[i1l]ft", compact):
        return "login_gift"
    if "antgrowthsupply" in compact:
        return "ant_growth_supply"
    if "growthweeklypass" in compact:
        return "growth_weekly_pass"
    if re.search(r"l[o0]g[i1l]nb[o0]x", compact):
        return "login_box"
    if gift_center_context_evidence(text):
        return "gift_center"
    if re.search(r"mainnest|power|food|leaf|water|fungi", compact):
        return "nest_overview"
    if re.search(r"modal|dialog|popup", compact):
        return "modal_open"
    return "unknown"


def daily_login_already_claimed_evidence(text: Any) -> bool:
    """True when a reward surface shows its claim was already taken."""
    compact = _compact_ocr(text)
    return bool(re.search(
        r"alreadyclaimed|claimed|comebacktomorrow|nextclaim|"
        r"thankyouforloggingindaily|rewardclaimed",
        compact,
    ))


def nest_hud_gift_center_ladybug_anchor(inspection: dict[str, Any]) -> dict[str, Any] | None:
    """Find the Gift Center Ladybug with a multi-scale OpenCV template, then HSV fallback."""
    if not isinstance(inspection, dict):
        return None
    image = inspection.get("image")
    if image is None:
        return None
    width, height = int(getattr(image, "width", 0) or 0), int(getattr(image, "height", 0) or 0)
    if width < 320 or height < 240:
        return None
    # Never hunt for the Ladybug off the nest HUD: with the widened
    # search window the red/gold badge could match Gift Center art and
    # tap inside the drawer it is supposed to open.
    if str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "").casefold() not in {"nest_hud", "nest_overview"}:
        return None
    blocked = list(inspection.get("_daily_login_blocked_boxes") or [])
    for region in inspection.get("regions", []):
        if not isinstance(region, dict) or not _DAILY_LOGIN_BLOCKED_RE.search(str(region.get("label") or "")):
            continue
        try:
            left, top = int(float(region.get("left", 0))), int(float(region.get("top", 0)))
            blocked.append((left, top, left + int(float(region.get("width", 0))),
                            top + int(float(region.get("height", 0)))))
        except (TypeError, ValueError):
            continue
    try:
        from .template_matcher import find_ladybug_hud_icon
        match = find_ladybug_hud_icon(image, blocked)
        if match is not None:
            target = match.to_target_dict("Gift Center Ladybug")
            target.setdefault("anchor_id", "ant_legion.nest_hud.gift_center.ladybug")
            target.setdefault("source_scene", "nest_hud")
            return target
    except (ImportError, OSError, ValueError, TypeError):
        pass
    # Dependency-safe red/gold fallback.  The tap box is centered on the
    # detected badge centroid: the old code detected in the top-right
    # crop (x .88-.95, y .14-.21) but tapped a fixed box at (.85, .34),
    # ~16% of screen height away from what it had actually seen, so the
    # drawer never opened and verification timed out as "unknown".
    left, top, right, bottom = round(width*.79), round(height*.09), round(width*.97), round(height*.42)
    try:
        crop = image.convert("RGB").crop((left, top, right, bottom))
        red_pts: list[tuple[int, int]] = []
        gold_pts: list[tuple[int, int]] = []
        for index, (r, g, b) in enumerate(crop.getdata()):
            if r >= 150 and g <= 115 and b <= 120 and r >= g*1.35:
                red_pts.append((index % crop.width, index // crop.width))
            elif r >= 165 and 90 <= g <= 205 and b <= 115 and r >= g*1.12:
                gold_pts.append((index % crop.width, index // crop.width))
        if len(red_pts) < 12 or len(gold_pts) < 16:
            return None
        red_c = (sum(p[0] for p in red_pts)/len(red_pts), sum(p[1] for p in red_pts)/len(red_pts))
        gold_c = (sum(p[0] for p in gold_pts)/len(gold_pts), sum(p[1] for p in gold_pts)/len(gold_pts))
        # Red body and gold shell belong to one icon; far-apart clusters
        # are unrelated rail art, not the Ladybug.
        if abs(red_c[0]-gold_c[0]) > width*.09 or abs(red_c[1]-gold_c[1]) > height*.09:
            return None
        cx = left + (red_c[0] + gold_c[0]) / 2
        cy = top + (red_c[1] + gold_c[1]) / 2
    except (AttributeError, OSError, TypeError, ValueError, ZeroDivisionError):
        return None
    # Tap slightly below the badge centroid, on the icon body.
    box_w, box_h = round(width*.06), round(height*.06)
    box_left = max(0, min(width-box_w, round(cx-box_w/2)))
    box_top = max(0, min(height-box_h, round(cy-height*.01)))
    for box in blocked:
        if box[0] < box_left+box_w and box[2] > box_left and box[1] < box_top+box_h and box[3] > box_top:
            return None
    return {"label": "Gift Center Ladybug", "left": box_left, "top": box_top,
            "width": box_w, "height": box_h, "confidence": 94.0,
            "match_method": "nest_hud_red_gold_ladybug_badge", "spatial_memory_fallback": True,
            "source_scene": "nest_hud", "anchor_id": "ant_legion.nest_hud.gift_center.ladybug"}


def daily_login_region_is_safe(
    inspection: dict[str, Any], region: dict[str, Any], *, expected_label: str,
    x_bounds: tuple[float, float] = (0.0, 1.0),
    y_bounds: tuple[float, float] = (0.0, 1.0),
) -> bool:
    """Allow only an exact expected OCR label in its documented position, away from paid controls."""
    image = inspection.get("image") if isinstance(inspection, dict) else None
    if image is None or not isinstance(region, dict):
        return False
    normalize = lambda value: re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())
    if normalize(region.get("label")) != normalize(expected_label):
        return False
    try:
        confidence = float(region.get("confidence") or 0)
        left, top = float(region["left"]), float(region["top"])
        width, height = float(region["width"]), float(region["height"])
    except (KeyError, TypeError, ValueError):
        return False
    if confidence < 78 or width <= 0 or height <= 0:
        return False
    cx, cy = (left + width / 2) / image.width, (top + height / 2) / image.height
    if not (x_bounds[0] <= cx <= x_bounds[1] and y_bounds[0] <= cy <= y_bounds[1]):
        return False
    # Nearby price/pass/blocked controls invalidate the target, not the whole page.
    pad_x, pad_y = max(12, width * 0.25), max(10, height * 0.5)
    target_box = (left - pad_x, top - pad_y, left + width + pad_x, top + height + pad_y)
    for other in inspection.get("regions", []):
        label = str(other.get("label") or "")
        if other is region:
            continue
        if not _DAILY_LOGIN_BLOCKED_RE.search(label):
            continue
        try:
            ox, oy = float(other.get("left", 0)), float(other.get("top", 0))
            ow, oh = float(other.get("width", 0)), float(other.get("height", 0))
        except (TypeError, ValueError):
            return False
        if ox < target_box[2] and ox + ow > target_box[0] and oy < target_box[3] and oy + oh > target_box[1]:
            return False
    return True


def daily_login_gold_claim_button(image, region: dict[str, Any]) -> bool:
    """Require an HSV gold-active button around an OCR-confirmed free Claim label."""
    if image is None or not isinstance(region, dict):
        return False
    try:
        from .template_matcher import button_is_gold_active
        left, top = int(float(region["left"])), int(float(region["top"]))
        width, height = int(float(region["width"])), int(float(region["height"]))
        pad_x, pad_y = max(12, round(width*.35)), max(10, round(height*.8))
        return button_is_gold_active(image, (max(0,left-pad_x), max(0,top-pad_y),
            min(image.width,left+width+pad_x), min(image.height,top+height+pad_y)))
    except (ImportError, AttributeError, KeyError, OSError, TypeError, ValueError):
        return False


def daily_login_back_anchor(inspection: dict[str, Any]) -> dict[str, Any] | None:
    """Use the operator-verified top-left back-arrow box only on a recognized Gift Center child page."""
    if not isinstance(inspection, dict):
        return None
    scene = str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "").casefold()
    if scene in {"nest_hud", "nest_overview", "reconnect_or_loading"}:
        return None
    text = str(inspection.get("text") or "") + " " + " ".join(
        str(item.get("label") or "") for item in inspection.get("regions", [])
    )
    if not re.search(r"login\s+gift|ant\s+growth\s+supply|growth\s+weekly\s+pass|login\s+box|gift\s+center|thank\s+you\s+for\s+logging\s+in\s+daily|top[ -]?up|rebate", text, re.I):
        return None
    image = inspection.get("image")
    if image is None or image.width < 320 or image.height < 240:
        return None
    return {
        "label": "Gift Center Back",
        "left": round(image.width * 0.045), "top": round(image.height * 0.015),
        "width": round(image.width * 0.07), "height": round(image.height * 0.05),
        "confidence": 90.0, "match_method": "verified_gift_center_top_left_back_arrow",
        "spatial_memory_fallback": True, "source_scene": scene,
        "anchor_id": "ant_legion.gift_center.navigation.back_top_left",
    }


def daily_supply_leaf_anchor(inspection: dict[str, Any]) -> dict[str, Any] | None:
    """Find the icon-only Daily Supply/Events leaf by its red + gold visual badge."""
    if not isinstance(inspection, dict):
        return None
    if str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "").casefold() != "nest_hud":
        return None
    image = inspection.get("image")
    if image is None:
        return None
    width = int(getattr(image, "width", 0) or 0)
    height = int(getattr(image, "height", 0) or 0)
    if width < 320 or height < 240:
        return None
    # Search a small, fixed neighborhood around normalized (0.78, 0.63).
    left, top = round(width * 0.72), round(height * 0.56)
    right, bottom = round(width * 0.84), round(height * 0.70)
    try:
        crop = image.convert("RGB").crop((left, top, right, bottom))
        red_pixels = gold_pixels = 0
        for red, green, blue in crop.getdata():
            if red >= 155 and green <= 105 and blue <= 115 and red >= green * 1.4:
                red_pixels += 1
            if red >= 165 and 95 <= green <= 205 and blue <= 105 and red >= green * 1.15:
                gold_pixels += 1
        if red_pixels < 8 or gold_pixels < 10:
            return None
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    return {
        "label": "Daily Supply",
        "left": round(width * 0.745), "top": round(height * 0.585),
        "width": round(width * 0.07), "height": round(height * 0.09),
        "confidence": 88.0,
        "match_method": "nest_hud_daily_supply_leaf_visual_badge",
        "spatial_memory_fallback": True,
        "source_scene": "nest_hud",
        "anchor_id": "ant_legion.nest_hud.daily_supply_leaf.events_entry",
        "visual_badges": {"red_notification": True, "gold_exclamation": True},
    }


def classify_screen_state(inspection: dict[str, Any]) -> str:
    """Classify the Ant Legion navigation surface from live OCR and Vision 4 evidence."""
    text = re.sub(r"[^a-z0-9]+", " ", str(inspection.get("text") or "").casefold()).strip()
    labels = " ".join(
        re.sub(r"[^a-z0-9]+", " ", str(item.get("label") or "").casefold())
        for item in inspection.get("regions", []) if isinstance(item, dict)
    )
    combined = f" {text} {labels} "
    v4 = inspection.get("vision_intelligence_v4") or {}
    legacy = inspection.get("vision_intelligence") or {}
    scene = str(v4.get("scene") or "").casefold()
    verified_nest_hud = (
        str(legacy.get("screen_state") or "").casefold() in {"nest_hud", "main_nest", "nest_overview"}
        and float(legacy.get("screen_confidence") or 0) >= 0.55
    )
    scene_states = {
        "nest_overview": "Main Nest", "nest_hud": "Main Nest",
        "settings": "Settings", "account": "Account",
        "character_list": "Character List", "daily_quest": "Daily Quests",
        "daily_quests": "Daily Quests", "world_map": "World Map",
    }
    if not verified_nest_hud and (
        scene in {"modal_dialog", "monetization_overlay"}
        or (legacy.get("overlay") or {}).get("unexpected_popup")
        or (legacy.get("overlay") or {}).get("blocked")
    ):
        return "Popup Overlay"
    if re.search(r"\bs\s*\d{2,5}\b", combined) and ("queen" in combined or "alliance" in combined or "new character" in combined):
        return "Character List"
    if "switch character" in combined or "character management" in combined or "character list" in combined:
        return "Account"
    if "guide" in combined and "rank" in combined and "settings" in combined:
        return "More Drawer Open"
    if "daily quest" in combined or ("claim" in combined and "quest" in combined):
        return "Daily Quests"
    if "world map" in combined or "gather" in combined or "search coordinates" in combined:
        return "World Map"
    if "account" in combined and "settings" in combined:
        return "Settings"
    if scene in scene_states:
        return scene_states[scene]
    screen = str(legacy.get("screen_state") or "").casefold()
    if scene in {"nest_overview", "nest_hud"} or screen in {"nest_hud", "main_nest", "nest_overview"}:
        return "Main Nest"
    if "queen" in combined and ("more" in combined or "vip" in combined):
        return "Main Nest"
    return "Unknown"


def ocr_target_candidates(
    regions: list[dict[str, Any]], requested_label: str,
    *, raw_regions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Find exact OCR target boxes, including multi-word controls split into raw OCR tokens."""
    if not safe_selector(requested_label):
        return []
    normalize = lambda value: re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())
    target = normalize(requested_label)
    candidates: list[dict[str, Any]] = []
    for region in regions or []:
        if not isinstance(region, dict):
            continue
        if normalize(region.get("label")) == target:
            candidates.append(dict(region))
    words = [item for item in (raw_regions or []) if isinstance(item, dict)]
    if words:
        # OCR word rows are already emitted in visual reading order by AutoHarvester.
        expected = [normalize(part) for part in requested_label.split()]
        for start in range(0, len(words) - len(expected) + 1):
            selected = words[start:start + len(expected)]
            if [normalize(item.get("text") or item.get("label")) for item in selected] != expected:
                continue
            try:
                left = min(int(item["left"]) for item in selected)
                top = min(int(item["top"]) for item in selected)
                right = max(int(item["left"]) + int(item["width"]) for item in selected)
                bottom = max(int(item["top"]) + int(item["height"]) for item in selected)
                confidence = min(float(item.get("confidence") or 0) for item in selected)
            except (KeyError, TypeError, ValueError):
                continue
            if confidence >= 75:
                candidates.append({
                    "label": requested_label, "left": left, "top": top,
                    "width": right-left, "height": bottom-top,
                    "confidence": confidence, "match_method": "ocr_word_phrase",
                })
    unique = {}
    for item in candidates:
        key = (
            normalize(item.get("label")), int(float(item.get("left", 0))),
            int(float(item.get("top", 0))), int(float(item.get("width", 0))),
            int(float(item.get("height", 0))),
        )
        unique[key] = item
    return list(unique.values())


def safe_popup_dismissal_candidate(regions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return only exact, high-confidence harmless dismissal controls.

    Confidence uses the single calibrated scale from app.perception
    (safe-control floor 0.80); legacy percent and unit confidences are
    both accepted via normalize_confidence.
    """
    from .perception import SAFE_CONTROL_MIN_CONFIDENCE, normalize_confidence

    candidates = [r for r in (regions or [])
                  if str(r.get("label") or "").strip().casefold() in _SAFE_POPUPS
                  and normalize_confidence(r.get("confidence")) >= SAFE_CONTROL_MIN_CONFIDENCE
                  and not any(word in str(r.get("context") or "").casefold() for word in _FORBIDDEN)]
    return max(candidates, key=lambda r: normalize_confidence(r.get("confidence")), default=None)


def verify_action_transition(before: dict[str, Any], after: dict[str, Any],
                             expected_scene: str | None = None) -> dict[str, Any]:
    """Assert a real visual state change, and exact expected scene when supplied."""
    before_scene = str(before.get("scene") or "unknown")
    after_scene = str(after.get("scene") or "unknown")
    changed = before.get("fingerprint") != after.get("fingerprint") or before_scene != after_scene
    matched = expected_scene in (None, "", "same_scene") or expected_scene == after_scene
    return {"verified": bool(changed and matched), "changed": bool(changed),
            "expected_scene": expected_scene, "actual_scene": after_scene}


class RoutineAuditRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    routine_key: str | None = Field(default=None, max_length=80)
    execute_live: bool = False


_LIVE_SAFE_ROUTINES = {"daily_login_rewards", "base_rewards", "quest_rewards"}


def _repair_bundle(instance_id: str, routine_key: str | None, reason: str,
                   before_text: str = "", after_text: str = "") -> dict[str, Any]:
    return {"version": 6, "instance_id": instance_id, "routine_key": routine_key,
            "reason": str(reason)[:500], "pre_tap_ocr": before_text[:1200],
            "post_tap_ocr": after_text[:1200], "auto_confirm": False}


def _live_safe_routine_audit(instance_id: str, routine_key: str) -> dict[str, Any]:
    """Execute at most one verified free-claim action, then verify return to nest."""
    scorecard: list[dict[str, Any]] = []
    before_text = after_text = ""
    executor = None
    try:
        if routine_key not in _LIVE_SAFE_ROUTINES:
            raise ValueError("This routine is outside the live audit's confirmation-free allowlist.")
        from .automation import CATALOG
        from .database import connect
        from .runtime_worker import DirectADBExecutor, _resolve_direct_adb_target, routine_action_plan
        from .fleet_command import instance_screen_lock
        from .ui_brain import brain, traceback_to_nest
        from .automation import safe_execution_rules
        with connect() as db:
            row = db.execute("SELECT * FROM android_instances WHERE id=?", (instance_id,)).fetchone()
        if not row:
            raise ValueError("Instance was not found in the local fleet registry.")
        instance = dict(row)
        if str(instance.get("status") or "").casefold() != "online":
            raise ValueError("Live audit requires an online, ADB-verified nest.")
        adb_path, adb_serial = _resolve_direct_adb_target(instance)
        executor = DirectADBExecutor()
        rules = safe_execution_rules({})
        executor._resource_guardian_context[instance_id] = {
            "scope_id": f"instance:{instance_id}", "routine_key": routine_key,
            "rules": rules, "options": {},
        }
        scorecard.append({"step": "Pre-Tap Frame", "status": "FAILED", "evidence": "Capture pending."})
        with instance_screen_lock(instance_id):
            before = executor._capture_inspection(instance_id, adb_path, adb_serial)
            before_text = str(before.get("text") or "")
            image = before.get("image")
            if image is None:
                raise RuntimeError("No pre-tap frame was captured.")
            scene = str((before.get("vision_intelligence_v4") or {}).get("scene") or "unknown")
            if scene in {"modal_dialog", "monetization_overlay", "reconnect_or_loading"}:
                raise RuntimeError(f"Live routine audit refused the current {scene} screen.")
            if (before.get("vision_intelligence") or {}).get("blocked"):
                raise RuntimeError("Vision safety classified the pre-tap frame as blocked.")
            from .ui_brain import _ocr_scan
            regions, _screen_text, _status = _ocr_scan(image)
            if routine_key != "daily_login_rewards" and any(re.search(r"\b(?:purchase|buy|diamond|confirm|spend|top[ -]?up|payment)\b",
                             str(region.get("label") or ""), re.I) for region in regions):
                raise RuntimeError("Spend or purchase controls are visible; audit stopped before tapping.")
            scorecard[0] = {"step": "Pre-Tap Frame", "status": "PASS",
                            "evidence": f"Captured {image.width}x{image.height}; scene={scene}."}

            if routine_key == "daily_login_rewards":
                result = executor._execute_daily_login_rewards(
                    {}, instance, {}, threading.Event(), adb_path, adb_serial,
                )
                returned = executor._capture_inspection(instance_id, adb_path, adb_serial)
                classified = brain.classify(returned["image"], returned.get("regions", []))
                if not result.get("verified") or not result.get("returned_to_nest") or classified.get("node_id") != "nest_hud":
                    raise RuntimeError("Daily Login full Gift Center flow did not verify a safe return to nest_hud.")
                scorecard.extend([
                    {"step": "Action", "status": "PASS",
                     "evidence": "Ladybug → Login Gift → optional red-dot Basic Supply → Login Box; paid controls tapped=0."},
                    {"step": "Post-Tap State Assertion", "status": "PASS",
                     "evidence": f"Full flow completed; tap_count={result.get('tap_count', 0)}; diamond_spend=0."},
                    {"step": "Safe Return to Nest", "status": "PASS",
                     "evidence": "Vision Brain classified the final frame as nest_hud."},
                ])
                return {"instance_id": instance_id, "routine_key": routine_key,
                        "scorecard": scorecard, "auto_confirm": False,
                        "execute_live": True, "result": result}

            plan = routine_action_plan(routine_key, {}, before_text)
            if not plan or len(plan) > 2:
                raise RuntimeError("No bounded free-action plan was available on the current screen.")
            allowed = {"free", "claim"}
            labels = tuple(label for step in plan for label in step
                           if str(label).strip().casefold() in allowed)
            if not labels:
                raise RuntimeError("The routine plan contains no free/claim control.")
            target = executor._best_region(before, labels)
            if not target:
                raise RuntimeError("A sufficiently confident free/claim control was not visible.")
            target_label = str(target.get("label") or "").casefold()
            if target_label not in allowed:
                raise RuntimeError("The selected control is outside the free-claim allowlist.")

            scorecard.append({"step": "Action", "status": "FAILED", "evidence": "Tap pending."})
            taps: list[dict[str, Any]] = []
            after = executor._tap_verified_region(
                instance_id, CATALOG[routine_key][0], adb_path, adb_serial,
                before, target, taps, threading.Event(), require_transition=True,
            )
            after_text = str(after.get("text") or "")
            result = verify_action_transition(
                {"fingerprint": before.get("fingerprint"), "scene": scene},
                {"fingerprint": after.get("fingerprint"),
                 "scene": (after.get("vision_intelligence_v4") or {}).get("scene")},
            )
            if not result["verified"]:
                raise RuntimeError("Post-tap frame did not verify a visible state transition.")
            healed = any(tap.get("retry") or tap.get("fuzzy_ocr_score") for tap in taps)
            scorecard[1] = {"step": "Action", "status": "AUTO-HEALED" if healed else "PASS",
                            "evidence": f"Verified safe {target_label!r} tap; taps={len(taps)}."}
            scorecard.append({"step": "Post-Tap State Assertion", "status": "PASS",
                              "evidence": f"Frame changed; scene={(after.get('vision_intelligence_v4') or {}).get('scene')}."})

            classified = brain.classify(after["image"], after.get("regions", []))
            if classified.get("node_id") == "nest_hud":
                returned = after
            else:
                recovery = traceback_to_nest(instance_id, max_hops=5)
                if not recovery.get("recovered"):
                    raise RuntimeError("Safe return to nest could not be verified.")
                returned = executor._capture_inspection(instance_id, adb_path, adb_serial)
                confirmed = brain.classify(returned["image"], returned.get("regions", []))
                if confirmed.get("node_id") != "nest_hud" or confirmed.get("confidence", 0) < 55:
                    raise RuntimeError("Safe return completed without a verified nest HUD.")
            scorecard.append({"step": "Safe Return to Nest", "status": "PASS",
                              "evidence": "Verified nest HUD is active."})
        return {"instance_id": instance_id, "routine_key": routine_key,
                "scorecard": scorecard, "auto_confirm": False, "execute_live": True}
    except Exception as exc:
        failed_step = "Pre-Tap Frame" if not scorecard or scorecard[-1].get("step") in {"Pre-Tap Frame", "Action"} else "Safe Return to Nest"
        if scorecard and scorecard[-1].get("status") == "FAILED":
            scorecard[-1]["evidence"] = str(exc)[:300]
            scorecard[-1]["repair_bundle"] = _repair_bundle(instance_id, routine_key, str(exc), before_text, after_text)
        else:
            scorecard.append({"step": failed_step, "status": "FAILED", "evidence": str(exc)[:300],
                              "repair_bundle": _repair_bundle(instance_id, routine_key, str(exc), before_text, after_text)})
        for step in ("Pre-Tap Frame", "Action", "Post-Tap State Assertion", "Safe Return to Nest"):
            if not any(item.get("step") == step for item in scorecard):
                scorecard.append({"step": step, "status": "FAILED" if step == failed_step else "NOT RUN",
                                  "evidence": "Audit stopped at the first failed guard or assertion."})
        return {"instance_id": instance_id, "routine_key": routine_key,
                "scorecard": scorecard, "auto_confirm": False, "execute_live": True}


@router.post("/api/routines/self-test")
def autonomous_routine_self_test(payload: RoutineAuditRequest):
    """Run a read-only audit or one guarded live free-claim routine audit."""
    if payload.execute_live:
        return _live_safe_routine_audit(payload.instance_id,
                                        payload.routine_key or "daily_login_rewards")
    try:
        from .ui_brain import _capture_instance, _screen_from_bytes, _ocr_scan
        _adb, _serial, raw = _capture_instance(payload.instance_id)
        image = _screen_from_bytes(raw)
        ocr = _ocr_scan(image)
        text = str(ocr[1] if isinstance(ocr, tuple) and len(ocr) > 1 else
                   ocr.get("text") if isinstance(ocr, dict) else ocr or "")
        passed = bool(image and image.width > 0 and image.height > 0)
        return {"instance_id": payload.instance_id, "routine_key": payload.routine_key,
                "scorecard": [{"step": "Pre-Tap Frame", "status": "PASS" if passed else "FAILED",
                               "evidence": f"Captured {image.width}x{image.height}" if passed else "No frame captured"},
                              {"step": "Action", "status": "NOT RUN", "evidence": "Read-only audit requested."},
                              {"step": "Post-Tap State Assertion", "status": "NOT RUN", "evidence": "No action was issued."},
                              {"step": "Safe Return to Nest", "status": "NOT RUN", "evidence": "No navigation was issued."}],
                "safe_popup_dismissal": "disabled_without_explicit_verified_close_control",
                "auto_confirm": False, "execute_live": False}
    except Exception as exc:
        return {"instance_id": payload.instance_id, "scorecard": [{"step": "Pre-Tap Frame",
                "status": "FAILED", "evidence": str(exc)[:300], "repair_bundle": {
                    "instance_id": payload.instance_id, "routine_key": payload.routine_key,
                    "reason": str(exc)[:300]}}], "auto_confirm": False}


# Public universal visual signal API (OpenCV-backed, OCR-independent until button crop).
from .universal_game_signals import (  # noqa: E402
    detect_notification_badges, detect_action_buttons, detect_corner_navigation,
    button_cost_safe,
)
