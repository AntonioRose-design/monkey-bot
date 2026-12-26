"""One fail-closed scene arbiter for Ant Legion screens (tech audit P2).

Pure-stdlib, no taps, no learning side effects.  Classification NEVER records
training data: ``arbitrate_scene`` is a pure function of the current frame.
That stops the record-on-classify pollution where a guessed scene taught
itself (audit 2026-12-24).

Honest confidences only: confidence is derived from the number/strength of
distinct evidences actually seen on this frame and the margin over the
runner-up, capped below 1.0.  Nothing here fabricates 92/1.0-style scores.
Notification badges are evidence that *something* is pending nearby; they are
never scene evidence and never tap targets.

Level-agnostic: anchors are labels/states only -- no queen/building/troop
levels, tiers, or fixed coordinates.  Bottom-nav chrome (Bag/Mail/Alliance
tabs on the nest HUD) and the top-left commander avatar block do not count as
destination evidence.
"""
from __future__ import annotations

import math
import re
from typing import Any

# scene -> (positive anchors [(phrase, weight)], negative phrases, required-any)
# A scene needs >=2 distinct positive evidences, at least one required anchor
# (when listed), a minimum score, and a margin over the runner-up; otherwise
# the arbiter returns "unknown" (fail closed) instead of guessing.
SCENE_ANCHORS: dict[str, dict[str, Any]] = {
    "alliance": {
        "positive": [("alliance", 0.9), ("alliance help", 1.0), ("alliance tech", 1.0),
                     ("alliance gifts", 1.0), ("alliance shop", 1.0), ("alliance tasks", 1.0),
                     ("donate", 0.7), ("help allies", 0.9), ("members", 0.5),
                     ("contribution", 0.6), ("gift level", 0.7)],
        "negative": ["system mail", "battle report", "commander info", "inventory",
                     "resource box", "train now", "member log", "no logs"],
        "required": ["alliance"],
    },
    "alliance_member_log": {
        # Member Log / No Logs (2026-12-25 22:40): proven known screen,
        # never nest_overview, never the alliance hub destination.
        "positive": [("member log", 1.1), ("no logs", 0.8),
                     ("alliance member", 0.7), ("last login", 0.8),
                     ("member login", 1.0)],
        "negative": ["alliance tech", "alliance help", "alliance gifts",
                     "gift level"],
        "required": ["member log", "member login", "alliance member"],
    },
    "mail": {
        "positive": [("mail", 0.9), ("inbox", 0.9), ("system mail", 1.0),
                     ("alliance mail", 1.0), ("reports", 0.7), ("battle report", 0.9),
                     ("claim gold", 0.8), ("unread", 0.6), ("delete read", 0.8)],
        "negative": ["alliance help", "alliance tech", "commander info", "inventory",
                     "resource box", "train now"],
        "required": ["mail", "inbox", "reports"],
    },
    "bag": {
        "positive": [("bag", 0.9), ("inventory", 1.0), ("resource box", 0.9),
                     ("speedup", 0.8), ("speedups", 0.8), ("items", 0.5),
                     ("shield", 0.5), ("use item", 0.7), ("owned", 0.4)],
        "negative": ["alliance help", "system mail", "commander info", "train now"],
        "required": ["bag", "inventory"],
    },
    "snail": {
        "positive": [("snail", 1.0), ("interact", 0.7), ("shell", 0.6),
                     ("genes", 0.6), ("feed", 0.6), ("army scale", 0.5)],
        "negative": ["peanut", "daisy", "commander info", "system mail"],
        "required": ["snail"],
    },
    "peanut": {
        "positive": [("peanut", 1.0), ("water", 0.6), ("watering", 0.8),
                     ("visitor", 0.6), ("visit", 0.5)],
        "negative": ["snail", "daisy", "commander info", "system mail"],
        "required": ["peanut"],
    },
    "daisy": {
        "positive": [("daisy", 1.0), ("collect", 0.6), ("free resources", 0.8),
                     ("daily gift", 0.6)],
        "negative": ["snail", "peanut", "commander info", "system mail"],
        "required": ["daisy"],
    },
    "commander_info": {
        "positive": [("commander info", 1.1), ("commander boosts", 1.0),
                     ("talent", 0.8), ("achievement", 0.8), ("alliance info", 0.7),
                     ("researcher", 0.5), ("trainer", 0.5)],
        "negative": ["alliance help", "system mail", "inventory", "resource box"],
        "required": ["commander info", "commander boosts", "talent"],
    },
    "nest_overview": {
        "positive": [("quests", 0.45), ("specialized ant", 0.7), ("queen", 0.5),
                     ("colony", 0.5), ("food", 0.35), ("leaf", 0.35),
                     ("fungus", 0.4), ("more", 0.35)],
        "negative": ["commander info", "system mail", "alliance help",
                     "inventory", "manage characters", "construction queue"],
        "required": [],
    },
    "left_drawer_open": {
        "positive": [("manage characters", 1.0), ("construction", 0.8),
                     ("building list", 0.9), ("settings", 0.6), ("build", 0.5),
                     ("queue", 0.5)],
        "negative": ["commander info", "system mail", "alliance help"],
        "required": ["manage characters", "construction", "building list"],
    },
    "building_detail": {
        "positive": [("building upgrade", 1.0), ("upgrade building", 1.0),
                     ("required materials", 0.9), ("upgrade available", 0.8),
                     ("building details", 0.9)],
        "negative": ["commander info", "talent", "train now", "system mail"],
        "required": ["building upgrade", "upgrade building", "building details",
                     "required materials"],
    },
    "modal_dialog": {
        "positive": [("confirm", 0.7), ("cancel", 0.7), ("are you sure", 1.0),
                     ("tap to continue", 0.9), ("notice", 0.6)],
        "negative": [],
        "required": [],
    },
    "reconnect_or_loading": {
        "positive": [("reconnecting", 1.1), ("connection lost", 1.1),
                     ("loading", 0.8), ("please wait", 0.9), ("tap to retry", 1.0)],
        "negative": [],
        "required": [],
    },
}

NEW_SCENES = ("alliance", "alliance_member_log", "mail", "bag", "snail",
              "peanut", "daisy", "commander_info")
MIN_SCORE = 0.9
MIN_EVIDENCES = 2
MIN_MARGIN = 0.25
_NAV_CHROME = {"bag", "mail", "alliance", "quests", "more", "specialized ant"}
_BADGE_SOURCES = {"notification_badge", "badge", "red_dot"}


def _normal(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _confidence_factor(region: dict[str, Any]) -> float:
    """OCR confidence as a 0..1 factor; unknown confidence is discounted,
    never assumed perfect."""
    raw = region.get("confidence")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.6
    if not math.isfinite(value) or value <= 0:
        return 0.6
    if value > 1.0:  # 0-100 scale
        value /= 100.0
    return max(0.1, min(1.0, value))


def _position(region: dict[str, Any], width: float, height: float) -> tuple[float, float] | None:
    for x_key, y_key in (("x_pct", "y_pct"), ("cx_pct", "cy_pct")):
        if region.get(x_key) is not None and region.get(y_key) is not None:
            try:
                return float(region[x_key]), float(region[y_key])
            except (TypeError, ValueError):
                pass
    if width > 0 and height > 0 and region.get("left") is not None:
        try:
            cx = (float(region["left"]) + float(region.get("width", 0) or 0) / 2.0) / width
            cy = (float(region.get("top", 0) or 0) + float(region.get("height", 0) or 0) / 2.0) / height
            return cx, cy
        except (TypeError, ValueError):
            return None
    return None


def extract_evidences(observation: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Distinct label evidences from one frame. Badges excluded; bottom-nav
    chrome and the commander-avatar corner flagged so they cannot prove a
    destination."""
    obs = observation or {}
    width = float(obs.get("width") or obs.get("screen_width") or 0)
    height = float(obs.get("height") or obs.get("screen_height") or 0)
    regions = []
    for key in ("regions", "items", "candidates", "labels"):
        value = obs.get(key)
        if isinstance(value, list):
            regions.extend(v for v in value if isinstance(v, dict))
    evidences: list[dict[str, Any]] = []
    seen: set[str] = set()
    for region in regions:
        label = _normal(region.get("label") or region.get("text") or region.get("name"))
        if not label:
            continue
        source = _normal(region.get("source")).replace(" ", "_")
        if source in _BADGE_SOURCES:
            continue  # a red dot proves nothing about which screen this is
        pos = _position(region, width, height)
        chrome = bool(pos and pos[1] >= 0.86 and label in _NAV_CHROME)
        avatar_corner = bool(pos and pos[0] < 0.20 and pos[1] < 0.20)
        key = f"{label}|{chrome}|{avatar_corner}"
        if key in seen:
            continue
        seen.add(key)
        evidences.append({
            "label": label, "factor": _confidence_factor(region),
            "chrome": chrome, "avatar_corner": avatar_corner,
            "state": _normal(region.get("state") or region.get("color") or
                             ("selected" if region.get("selected") else "")),
            "source": source or "ocr",
        })
    text = _normal(obs.get("text") or obs.get("screen_text") or "")
    if text:
        known = {e["label"] for e in evidences}
        # Screen text is one discounted evidence stream; phrases are matched
        # against anchors later, not double-counted with region labels.
        evidences.append({"label": text, "factor": 0.65, "chrome": False,
                          "avatar_corner": False, "state": "", "source": "screen_text",
                          "_text_only": True, "_known": known})
    return evidences


def _phrase_in(phrase: str, label: str) -> bool:
    return bool(re.search(rf"(?:^| ){re.escape(phrase)}(?: |$)", label))


def arbitrate_scene(observation: dict[str, Any] | None) -> dict[str, Any]:
    """Return the one scene for this frame, or unknown (fail closed)."""
    evidences = extract_evidences(observation)
    scored: list[dict[str, Any]] = []
    for scene, spec in SCENE_ANCHORS.items():
        matched: dict[str, float] = {}
        negatives: list[str] = []
        for ev in evidences:
            if ev["avatar_corner"]:
                continue  # commander block is HUD, not a destination
            if ev["chrome"] and scene != "nest_overview":
                continue  # bottom-nav tab label != being on that screen
            for phrase, weight in spec["positive"]:
                if _phrase_in(phrase, ev["label"]):
                    # Chrome tabs are weak nest evidence only.
                    w = weight * (0.6 if ev["chrome"] else 1.0) * ev["factor"]
                    if w > matched.get(phrase, 0.0):
                        matched[phrase] = w
            for phrase in spec["negative"]:
                if _phrase_in(phrase, ev["label"]) and phrase not in negatives:
                    negatives.append(phrase)
        score = sum(matched.values()) - 0.45 * len(negatives)
        required_ok = (not spec["required"]) or any(
            any(_phrase_in(req, phrase) or _phrase_in(phrase, req) for phrase in matched)
            for req in spec["required"])
        scored.append({"scene": scene, "score": round(score, 4),
                       "evidences": sorted(matched), "negative": negatives,
                       "required_ok": required_ok})
    ranked = sorted(scored, key=lambda s: (s["score"], s["scene"]), reverse=True)
    top = ranked[0] if ranked else {"scene": "unknown", "score": 0.0, "evidences": []}
    second = ranked[1]["score"] if len(ranked) > 1 else 0.0
    margin = round(top["score"] - second, 4)
    proven = (top["score"] >= MIN_SCORE and len(top["evidences"]) >= MIN_EVIDENCES
              and top["required_ok"] and margin >= MIN_MARGIN)
    if proven:
        # Honest confidence: grows with evidence strength and margin, capped
        # at 0.95 -- a label match is never certainty.
        confidence = min(0.95, (1.0 - math.exp(-top["score"])) *
                         (0.75 + 0.25 * min(1.0, margin)))
        scene = top["scene"]
    else:
        confidence = 0.0
        scene = "unknown"
    return {
        "scene": scene, "confidence": round(confidence, 4), "margin": margin,
        "fail_closed": not proven,
        "candidates": [c for c in ranked if c["score"] > 0][:5],
        "evidences": top["evidences"] if proven else [],
        "reason": ("proven" if proven else
                   "insufficient_or_ambiguous_evidence"),
    }
