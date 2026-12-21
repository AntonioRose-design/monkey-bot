"""Unified, confidence-scored screen and control recognition for MonkeyBot.

The runtime combines live OCR regions, harvested button-template scores, the
UI Brain's learned state, graph metadata, and proportional HUD geometry. Any
overlay, ambiguous state, or weak target is a hard stop; this module never
chooses a tap coordinate.
"""
from __future__ import annotations

import json
import re
import os
import sys
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from PIL import Image
except ImportError:  # Optional image-processing dependency.
    Image = None

from .database import connect, database_path
from .perception import normal_label, normalize_confidence

def _tesseract_command() -> str | None:
    """Resolve the system OCR executable, including standard Linux package paths."""
    configured = os.environ.get("TESSERACT_CMD", "").strip()
    if configured and Path(configured).is_file():
        return configured
    discovered = shutil.which("tesseract.exe") or shutil.which("tesseract")
    if discovered:
        return discovered
    if sys.platform.startswith("linux"):
        linux_executable = next((str(path) for path in (Path("/usr/bin/tesseract"), Path("/usr/local/bin/tesseract")) if path.is_file()), None)
        if linux_executable:
            return linux_executable
    roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    ]
    candidates = [root / "Tesseract-OCR" / "tesseract.exe" for root in roots]
    return next((str(path) for path in candidates if path.is_file()), None)




SCREEN_ANCHORS: dict[str, tuple[str, ...]] = {
    "nest_hud": ("queen", "nest", "colony", "quests", "alliance", "bag", "mail"),
    "daily_quest": ("daily quest", "daily tasks", "quest rewards", "claim all", "activity points"),
    "arena_hub": ("arena", "challenge", "rank reward", "daily challenge"),
    "arena_legion_war": ("legion war", "war season", "war ranking"),
    "arena_specialized_duel": ("specialized duel", "duel opponent", "opponent"),
    "alliance_hub": ("alliance tech", "alliance territory", "alliance member", "alliance hub"),
    "alliance_shop": ("alliance shop", "alliance coin", "weekly discount", "shop stock"),
    "katydid_quiz": ("katydid", "quiz question", "quiz answer"),
    "event_center": ("event center", "regular events", "holiday events", "upcoming events"),
    "hatchery": ("hatchery", "ant egg", "incubate", "egg hatching"),
    "world_map": ("world map", "coordinates", "gather resources", "tile level", "search bar"),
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
    "unknown_popup": ("connection lost", "network error", "reconnect", "tap to continue", "try again"),
}

_LOADING_TEXT = re.compile(
    r"\b(?:loading|please\s+wait|connecting|reconnecting|synchroni[sz]ing|processing)\b",
    re.IGNORECASE,
)
_SYSTEM_DIALOG = re.compile(
    r"\b(?:android\s+system|system\s+ui|isn't\s+responding|not\s+responding|"
    r"allow\s+usb\s+debugging|usb\s+debugging|choose\s+an\s+app|open\s+with|"
    r"install\s+unknown\s+apps|app\s+not\s+installed|permission\s+request)\b",
    re.IGNORECASE,
)
_UNEXPECTED_POPUP = re.compile(
    r"\b(?:connection\s+lost|network\s+error|reconnect|maintenance|server\s+notice|"
    r"unexpected\s+error|session\s+expired|tap\s+to\s+continue|try\s+again|"
    r"svip\s+privilege\s+card|privilege\s+card|exclusive\s+svip)\b",
    re.IGNORECASE,
)
_ACTION_WORDS = re.compile(r"\b(?:go|start|claim|attack|march|explore|upgrade|use|search|send|transport|fight)\b", re.I)
_CLOSE_WORDS = re.compile(r"\b(?:back|close|close\s+x)\b", re.I)


def _normal(value: Any) -> str:
    return normal_label(value)


def _confidence(value: Any) -> float:
    # Calibrated 0-1 scale; NaN/inf park at 0 instead of clamping to 1.
    return normalize_confidence(value)


def _anchor_matches(anchor: str, text: str) -> bool:
    return _normal(anchor) in _normal(text)


def _spinner_detected(image: Image.Image | None) -> bool:
    """Conservative centered ring check; text evidence remains the primary signal."""
    if not isinstance(image, Image.Image) or image.width < 120 or image.height < 120:
        return False
    gray = image.convert("L")
    cx, cy = gray.width // 2, gray.height // 2
    radius = max(8, int(min(gray.width, gray.height) * 0.045))
    center = gray.getpixel((cx, cy))
    if center > 145:
        return False
    bright = 0
    for index in range(12):
        angle = index * 3.141592653589793 / 6
        x = max(0, min(gray.width - 1, round(cx + radius * __import__("math").cos(angle))))
        y = max(0, min(gray.height - 1, round(cy + radius * __import__("math").sin(angle))))
        bright += int(gray.getpixel((x, y)) >= 165)
    return bright >= 9


class VisionIntelligence:
    SCREEN_MINIMUM = 0.48
    TARGET_MINIMUM = 0.50
    # Top-two candidates closer than this are "ambiguous" and fail closed,
    # unless the caller declares the source screen it independently verified
    # (see _expected_screen_candidate). The margin itself is not calibrated
    # per routine: lowering it globally would re-admit the Queen + Research
    # Lab class of incompatible-screen frames for every routine.
    AMBIGUITY_MARGIN = 0.12
    # Source screens a caller may declare to resolve an ambiguous frame, the
    # anchor evidence that candidate must carry, and the only target labels
    # that declaration may authorize. Daily Quest legitimately produces
    # ambiguous frames: its task rows name other screens (Alliance Tech,
    # Challenge, Dark Cavern) and the nest HUD bleeds through the quest
    # panel, so daily_quest/nest_hud routinely score within the margin
    # (live: screen_not_confident:ambiguous:0.668) even though the exact
    # "Daily Quest" header and the geometry-paired Go/Claim region are
    # already verified by the routine before the tap is requested.
    EXPECTED_SCREEN_RESOLUTION = {
        "daily_quest": {
            "required_anchor": "daily quest",
            "min_anchors": 1,
            "labels": frozenset({"go", "claim", "daily quest"}),
        },
        "nest_hud": {
            "required_anchor": None,
            "min_anchors": 2,
            "labels": frozenset({"quest", "quests"}),
        },
    }

    def __init__(self, graph_path: str | Path | None = None, db_path: str | Path | None = None):
        self.graph_path = Path(graph_path or (Path(__file__).resolve().parents[1] / "data" / "ui_graph.json"))
        self.db_path = Path(db_path or database_path())
        self._static_graph: dict[str, Any] = {}
        try:
            payload = json.loads(self.graph_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("version") == 1:
                self._static_graph = payload
        except (OSError, ValueError, TypeError):
            self._static_graph = {}
        self._ensure_audit_table()

    def _ensure_audit_table(self) -> None:
        with connect(self.db_path) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS vision_recognition_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instance_id TEXT NOT NULL,
                    screen_state TEXT NOT NULL,
                    screen_confidence REAL NOT NULL,
                    target_label TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recognition_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_vision_audit_instance_created "
                "ON vision_recognition_audit(instance_id, created_at)"
            )

    @staticmethod
    def _regions_for_anchor(anchor: str, regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        needle = _normal(anchor)
        return [
            region for region in regions
            if needle and needle in _normal(region.get("label"))
        ]

    @staticmethod
    def _hud_position_score(state: str, matched: list[dict[str, Any]], image: Image.Image | None) -> float:
        if not matched or image is None or image.width <= 0 or image.height <= 0:
            return 0.0
        expected_bottom = {
            "research_lab", "world_map", "combat", "scout_post", "building_hub",
            "healing_pool", "dark_cavern", "odyssey", "evolution_cave",
        }
        ratios = []
        for region in matched:
            y = (float(region.get("top", 0)) + float(region.get("height", 0)) / 2) / image.height
            if state in expected_bottom:
                ratios.append(0.9 if y >= 0.35 else 0.45)
            elif state in {"nest_hud", "daily_quest", "event_center"}:
                ratios.append(0.85 if y <= 0.82 else 0.55)
            else:
                ratios.append(0.65)
        return sum(ratios) / len(ratios)

    def _graph_nodes(self, graph: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
        nodes: dict[str, dict[str, Any]] = {}
        static_nodes = self._static_graph.get("nodes", {})
        if isinstance(static_nodes, dict):
            nodes.update({str(k): v for k, v in static_nodes.items() if isinstance(v, dict)})
        supplied_nodes = (graph or {}).get("nodes", {}) if isinstance(graph, dict) else {}
        if isinstance(supplied_nodes, dict):
            for key, value in supplied_nodes.items():
                if isinstance(value, dict):
                    nodes[str(key)] = {**nodes.get(str(key), {}), **value}
        return nodes

    def analyze(
        self,
        image: Image.Image | None,
        regions: list[dict[str, Any]] | None,
        screen_text: str = "",
        *,
        graph: dict[str, Any] | None = None,
        brained: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        regions = [dict(item) for item in (regions or []) if isinstance(item, dict)]
        text = str(screen_text or "")
        labels_text = " ".join(str(item.get("label") or "") for item in regions)
        combined_text = f"{text} {labels_text}"
        spinner = _spinner_detected(image)
        overlay = {
            "loading": bool(_LOADING_TEXT.search(combined_text) or spinner),
            "system_dialog": bool(_SYSTEM_DIALOG.search(combined_text)),
            "unexpected_popup": bool(_UNEXPECTED_POPUP.search(combined_text)),
            "spinner": spinner,
        }
        overlay["blocked"] = any(overlay[key] for key in ("loading", "system_dialog", "unexpected_popup"))

        graph_nodes = self._graph_nodes(graph)
        brain_state = str((brained or {}).get("node_id") or "unknown")
        brain_conf = _confidence((brained or {}).get("confidence"))
        candidates: list[dict[str, Any]] = []
        frame_template_scores = [
            _confidence(region.get("template_score"))
            for region in regions if region.get("template_score") is not None
        ]
        frame_template_score = max(frame_template_scores, default=0.0)
        states = dict(SCREEN_ANCHORS)
        for node_id, node in graph_nodes.items():
            anchors = node.get("anchors") or node.get("screen_anchors")
            if isinstance(anchors, list) and anchors:
                states[node_id] = tuple(str(value) for value in anchors if str(value).strip())

        for node_id, anchors in states.items():
            matched_anchors: list[str] = []
            matched_regions: list[dict[str, Any]] = []
            anchor_confidences: list[float] = []
            template_scores: list[float] = []
            for anchor in anchors:
                found = self._regions_for_anchor(anchor, regions)
                text_hit = _anchor_matches(anchor, combined_text)
                if found or text_hit:
                    matched_anchors.append(anchor)
                    if found:
                        best = max(found, key=lambda item: _confidence(item.get("confidence")))
                        matched_regions.extend(found)
                        anchor_confidences.append(_confidence(best.get("confidence")))
                        for item in found:
                            score = item.get("template_score")
                            if score is not None:
                                template_scores.append(_confidence(score))
                    else:
                        # OCR joined text is useful even when Tesseract returned coarse boxes.
                        anchor_confidences.append(0.68)

            ocr_score = 0.0
            if matched_anchors:
                quality = sum(anchor_confidences) / max(1, len(anchor_confidences))
                ocr_score = min(0.98, 0.48 + 0.15 * len(matched_anchors)) * (0.72 + 0.28 * quality)

            # A harvested button crop can support the screen identity even
            # when its label is a control rather than one of the screen anchors.
            template_score = max(template_scores, default=(frame_template_score if matched_anchors else 0.0))
            brain_score = brain_conf if brain_state == node_id else 0.0
            graph_node = graph_nodes.get(node_id, {})
            graph_score = 0.86 if matched_anchors and (
                node_id in graph_nodes or bool(graph_node)
            ) else 0.0
            hud_score = self._hud_position_score(node_id, matched_regions, image)

            signals = []
            if ocr_score:
                signals.append((ocr_score, 0.56))
            if template_score:
                signals.append((template_score, 0.14))
            if brain_score:
                signals.append((brain_score, 0.20))
            if graph_score:
                signals.append((graph_score, 0.06))
            if hud_score:
                signals.append((hud_score, 0.04))
            score = sum(value * weight for value, weight in signals) / sum(weight for _, weight in signals) if signals else 0.0
            if score:
                candidates.append({
                    "screen_state": node_id,
                    "confidence": round(score, 4),
                    "ocr_score": round(ocr_score, 4),
                    "template_score": round(template_score, 4),
                    "brain_score": round(brain_score, 4),
                    "graph_score": round(graph_score, 4),
                    "proportional_hud_score": round(hud_score, 4),
                    "matched_anchors": matched_anchors,
                })

        candidates.sort(key=lambda item: (item["confidence"], item["screen_state"]), reverse=True)
        selected = candidates[0] if candidates else None
        # Gift Center's Ladybug template is a high-specificity navigation anchor.
        # A competing generic drawer/quest label must not veto this verified entry.
        gift_center_candidates = [
            item for item in candidates
            if str(item.get("screen_state") or "").casefold() == "gift_center"
            or (
                any("gift center" in _normal(anchor) for anchor in item.get("matched_anchors", []))
                and _confidence(item.get("template_score")) >= 0.75
            )
        ]
        gift_center_verified = bool(gift_center_candidates)
        if gift_center_verified:
            selected = dict(max(
                gift_center_candidates,
                key=lambda item: (
                    str(item.get("screen_state") or "").casefold() == "gift_center",
                    _confidence(item.get("template_score")),
                    _confidence(item.get("confidence")),
                ),
            ))
            # An explicit Gift Center anchor wins even if another state bucket
            # happened to collect the same strong template evidence.
            if any("gift center" in _normal(anchor) for anchor in selected.get("matched_anchors", [])):
                selected["screen_state"] = "gift_center"
        ambiguous = False
        # Screen labels from different UI regions can each be individually strong
        # while describing incompatible views (for example, Queen + Research Lab).
        # Use a wider fail-closed margin unless the vision brain has a decisive,
        # high-confidence winner; a narrow 0.055 gap was too permissive.
        if (
            not gift_center_verified
            and len(candidates) > 1
            and candidates[0]["confidence"] >= self.SCREEN_MINIMUM
            and candidates[1]["confidence"] >= self.SCREEN_MINIMUM
            and candidates[0]["confidence"] - candidates[1]["confidence"] <= self.AMBIGUITY_MARGIN
        ):
            if not (brain_state == candidates[0]["screen_state"] and brain_conf >= 0.72):
                ambiguous = True
        if overlay["system_dialog"]:
            state = "system_dialog"
            screen_confidence = 0.99
        elif overlay["loading"]:
            state = "loading_screen"
            screen_confidence = 0.99
        elif overlay["unexpected_popup"]:
            state = "unknown_popup"
            screen_confidence = 0.95
        elif selected and not ambiguous:
            state = selected["screen_state"]
            screen_confidence = selected["confidence"]
        else:
            state = "ambiguous" if ambiguous else "unknown"
            screen_confidence = selected["confidence"] if selected else 0.0

        controls = []
        for region in regions:
            label = str(region.get("label") or "").strip()
            if not label:
                continue
            ocr_score = _confidence(region.get("confidence"))
            template_score = _confidence(region.get("template_score"))
            center_y = (
                float(region.get("top", 0)) + float(region.get("height", 0)) / 2
            ) / max(1, image.height if image is not None else 1)
            hud_score = 0.85 if (
                (_ACTION_WORDS.search(label) and center_y >= 0.35)
                or (_CLOSE_WORDS.search(label) and center_y <= 0.35)
            ) else 0.55
            values = [ocr_score * 0.84, template_score, hud_score * 0.55]
            confidence = max(values)
            controls.append({
                "label": label,
                "confidence": round(confidence, 4),
                "ocr_score": round(ocr_score, 4),
                "template_score": round(template_score, 4),
                "proportional_hud_score": round(hud_score, 4),
                "left": int(region.get("left", 0) or 0),
                "top": int(region.get("top", 0) or 0),
                "width": int(region.get("width", 0) or 0),
                "height": int(region.get("height", 0) or 0),
            })
        controls.sort(key=lambda item: item["confidence"], reverse=True)

        reason = "recognized"
        if overlay["blocked"]:
            reason = "overlay_detected"
        elif ambiguous:
            reason = "competing_screen_states"
        elif state == "unknown" or screen_confidence < self.SCREEN_MINIMUM:
            reason = "screen_confidence_below_threshold"
        return {
            "screen_state": state,
            "screen_confidence": round(screen_confidence, 4),
            "screen_candidates": candidates[:20],
            "candidate_controls": controls[:40],
            "overlay": overlay,
            "ambiguous": ambiguous,
            "gift_center_verified": gift_center_verified,
            "blocked": bool(
                overlay["blocked"] or ambiguous or state == "unknown"
                or (screen_confidence < self.SCREEN_MINIMUM and not gift_center_verified)
            ),
            "reason": "gift_center_template_verified" if gift_center_verified and not overlay["blocked"] else reason,
            "recognition_breakdown": {
                "ocr_status": "available" if regions or text else ("ready_no_text" if _tesseract_command() else "unavailable_or_empty"),
                "tesseract_executable": _tesseract_command(),
                "ocr_region_count": len(regions),
                "screen_brain_state": brain_state,
                "screen_brain_confidence": round(brain_conf, 4),
                "graph_node_count": len(graph_nodes),
                "candidate_state_count": len(candidates),
                "selected_candidate": selected,
                "overlay": overlay,
            },
        }

    def _expected_screen_candidate(
        self, analysis: dict[str, Any], expected_screen_state: str | None, label: str,
    ) -> dict[str, Any] | None:
        """Resolve an ambiguous frame only for a caller-declared source screen.

        This is not a threshold relaxation: SCREEN_MINIMUM, the ambiguity
        margin, overlay blocking, and TARGET_MINIMUM all still apply. The
        declared screen must be one of the top-two competing candidates
        (within AMBIGUITY_MARGIN of the leader), clear SCREEN_MINIMUM, carry
        its required anchor evidence, and the target label must be on that
        screen's allowlist. Anything else stays fail-closed.
        """
        rule = self.EXPECTED_SCREEN_RESOLUTION.get(str(expected_screen_state or ""))
        if rule is None or _normal(label) not in rule["labels"]:
            return None
        candidates = [
            item for item in analysis.get("screen_candidates", [])
            if isinstance(item, dict)
        ]
        if len(candidates) < 2:
            return None
        leader = _confidence(candidates[0].get("confidence"))
        for candidate in candidates[:2]:
            if str(candidate.get("screen_state") or "") != expected_screen_state:
                continue
            confidence = _confidence(candidate.get("confidence"))
            anchors = [_normal(anchor) for anchor in candidate.get("matched_anchors", [])]
            if (
                confidence < self.SCREEN_MINIMUM
                or leader - confidence > self.AMBIGUITY_MARGIN
                or len(anchors) < rule["min_anchors"]
                or (rule["required_anchor"] and rule["required_anchor"] not in anchors)
            ):
                return None
            return candidate
        return None

    def assess_tap(
        self, analysis: dict[str, Any], region: dict[str, Any],
        expected_screen_state: str | None = None,
    ) -> dict[str, Any]:
        label = str(region.get("label") or "").strip()
        if not label:
            return {"allowed": False, "decision": "DENY", "reason": "target_label_missing", "target_confidence": 0.0}
        overlay = analysis.get("overlay") or {}
        if overlay.get("blocked"):
            kinds = [key for key in ("loading", "system_dialog", "unexpected_popup") if overlay.get(key)]
            return {"allowed": False, "decision": "DENY", "reason": "overlay_blocks_tap:" + ",".join(kinds), "target_confidence": 0.0}
        state = str(analysis.get("screen_state") or "unknown")
        screen_confidence = _confidence(analysis.get("screen_confidence"))
        expected_candidate = None
        if state == "ambiguous":
            expected_candidate = self._expected_screen_candidate(
                analysis, expected_screen_state, label,
            )
        if expected_candidate is not None:
            state = str(expected_candidate["screen_state"])
            screen_confidence = _confidence(expected_candidate.get("confidence"))
        elif state in {"unknown", "ambiguous"} or (
            screen_confidence < self.SCREEN_MINIMUM and not analysis.get("gift_center_verified")
        ):
            return {
                "allowed": False, "decision": "DENY",
                "reason": f"screen_not_confident:{state}:{screen_confidence:.3f}",
                "target_confidence": 0.0,
            }

        ocr_score = _confidence(region.get("confidence"))
        template_score = _confidence(region.get("template_score"))
        control = None
        for candidate in analysis.get("candidate_controls", []):
            same_position = (
                str(candidate.get("label") or "").casefold() == label.casefold()
                and abs(int(candidate.get("left", 0)) - int(region.get("left", 0) or 0)) <= 2
                and abs(int(candidate.get("top", 0)) - int(region.get("top", 0) or 0)) <= 2
            )
            if same_position:
                control = candidate
                break
        hud_score = _confidence((control or {}).get("proportional_hud_score"))
        target_confidence = max(ocr_score * 0.84, template_score, hud_score * 0.55)
        if target_confidence < self.TARGET_MINIMUM:
            return {
                "allowed": False, "decision": "DENY",
                "reason": f"target_confidence_below_threshold:{target_confidence:.3f}",
                "target_confidence": round(target_confidence, 4),
                "breakdown": {"ocr": ocr_score, "template": template_score, "proportional_hud": hud_score},
            }
        return {
            "allowed": True, "decision": "ALLOW",
            "reason": (
                f"expected_screen_resolved_ambiguous:{state}"
                if expected_candidate is not None
                else "screen_and_control_confidence_verified"
            ),
            "target_confidence": round(target_confidence, 4),
            "breakdown": {
                "screen_state": state, "screen_confidence": round(screen_confidence, 4),
                "ocr": round(ocr_score, 4), "template": round(template_score, 4),
                "proportional_hud": round(hud_score, 4),
                "expected_screen_state": expected_screen_state if expected_candidate is not None else None,
            },
        }

    def audit_decision(
        self, instance_id: str, analysis: dict[str, Any], region: dict[str, Any],
        decision: str, reason: str, extra: dict[str, Any] | None = None,
    ) -> None:
        created_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "recognition_breakdown": analysis.get("recognition_breakdown", {}),
            "screen_candidates": analysis.get("screen_candidates", [])[:20],
            "candidate_controls": analysis.get("candidate_controls", [])[:40],
            "overlay": analysis.get("overlay", {}),
            "chosen_target": {
                "label": str(region.get("label") or ""),
                "left": region.get("left"), "top": region.get("top"),
                "width": region.get("width"), "height": region.get("height"),
                "ocr_confidence": region.get("confidence"),
                "template_score": region.get("template_score"),
            },
            "extra": extra or {},
        }
        try:
            with connect(self.db_path) as db:
                db.execute(
                    """INSERT INTO vision_recognition_audit
                    (instance_id,screen_state,screen_confidence,target_label,decision,reason,recognition_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        str(instance_id), str(analysis.get("screen_state") or "unknown"),
                        _confidence(analysis.get("screen_confidence")),
                        str(region.get("label") or "")[:120], str(decision).upper(),
                        str(reason)[:500], json.dumps(payload, ensure_ascii=False, default=str)[:30000],
                        created_at,
                    ),
                )
        except Exception:
            # The recognition gate must never become dependent on audit storage availability.
            return


