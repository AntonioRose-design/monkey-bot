"""Consumer for Teach Mode anchors (audit P5: consume or remove Teach Mode).

Teach Mode persisted anchors that no routine ever read. This module is the
read side routines can query. It is ADVISORY ONLY by construction:

- It never taps and returns no tap authority (``tap_authority`` is False).
- A candidate is only a hint about where a control was once taught; the
  caller must corroborate it on the CURRENT frame (OCR label or template
  match at/near the anchor) before any tap, and must verify the resulting
  scene transition afterwards (see :func:`verify_transition`).
- Spend-like labels are filtered out here as well as at teach time, so a
  stale/hand-edited graph can never surface a diamond/paid control as a
  candidate. Existing spend guards in the tap path stay authoritative.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

SPEND_BLOCK = re.compile(
    r"(?:\$|diamond|gem|top.?up|recharge|purchase|buy|spend|paid|premium|"
    r"bundle|real.?money|payment|subscribe|vip.?pack|growth.?fund|"
    r"special.?offer|svip|quick.?complete|heal.?now|speed.?up|boost.?output|"
    r"weekly.?pass|monthly.?card|gardener|global.?relocate|quit|reset|"
    r"replace|unequip|get.?materials)",
    re.IGNORECASE,
)
_NORMALIZE = re.compile(r"[^a-z0-9]+")


def normalize_label(value: str) -> str:
    return _NORMALIZE.sub("", str(value or "").casefold())


def is_spend_blocked(label: str) -> bool:
    raw = str(label or "")
    return not raw.strip() or bool(SPEND_BLOCK.search(raw))


def hamming_distance(left: str, right: str) -> int | None:
    if not (re.fullmatch(r"[0-9a-f]{16}", left or "")
            and re.fullmatch(r"[0-9a-f]{16}", right or "")):
        return None
    return bin(int(left, 16) ^ int(right, 16)).count("1")


def verify_transition(before_scene: str, after_scene: str,
                      expected_scene: str, *,
                      outcome_evidence: bool = False) -> dict[str, Any]:
    """A taught-anchor tap counts only if the scene actually moved as expected.

    Same-scene expectations (e.g. Claim inside a panel) require explicit
    outcome evidence (claimed state, timer, queue entry); a landed tap alone
    is never success.
    """
    before, after, expected = (str(s or "unknown") for s in
                               (before_scene, after_scene, expected_scene))
    if after != expected:
        return {"verified": False, "reason": "transition_not_observed",
                "before": before, "after": after, "expected": expected}
    if before == after and not outcome_evidence:
        return {"verified": False, "reason": "same_scene_without_outcome_evidence",
                "before": before, "after": after, "expected": expected}
    return {"verified": True, "reason": "transition_verified",
            "before": before, "after": after, "expected": expected}


class TeachAnchorConsumer:
    """Query persisted teach anchors as advisory candidates."""

    def __init__(self, actions: Iterable[dict[str, Any]]):
        self._actions = [dict(a) for a in actions or [] if isinstance(a, dict)]

    @classmethod
    def from_graph(cls, graph: dict[str, Any]) -> "TeachAnchorConsumer":
        return cls((graph or {}).get("learned_actions", []))

    @classmethod
    def from_graph_file(cls, graph_path: str | Path) -> "TeachAnchorConsumer":
        try:
            payload = json.loads(Path(graph_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls([])
        return cls.from_graph(payload if isinstance(payload, dict) else {})

    def query(self, label: str, *, screen_dhash: str | None = None,
              ocr_labels: Iterable[str] | None = None,
              max_results: int = 5) -> dict[str, Any]:
        wanted = normalize_label(label)
        ocr = {normalize_label(item) for item in (ocr_labels or [])}
        candidates = []
        for action in self._actions:
            action_label = str(action.get("label") or "").strip()
            if is_spend_blocked(action_label):
                continue  # spend guard: never surface paid controls
            try:
                x_pct, y_pct = float(action["x_pct"]), float(action["y_pct"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (0 <= x_pct <= 1 and 0 <= y_pct <= 1):
                continue
            reasons: list[str] = []
            score = 0
            if wanted and normalize_label(action_label) == wanted:
                score += 50
                reasons.append("label_exact")
            elif wanted and (wanted in normalize_label(action_label)
                             or normalize_label(action_label) in wanted):
                score += 25
                reasons.append("label_partial")
            distance = hamming_distance(str(screen_dhash or ""),
                                        str(action.get("screen_dhash") or ""))
            if distance is not None and distance <= 12:
                score += 30 - distance
                reasons.append(f"screen_fingerprint_distance_{distance}")
            if normalize_label(action_label) in ocr:
                score += 20
                reasons.append("ocr_label_present_on_current_frame")
            if not reasons:
                continue
            candidates.append({
                "label": action_label,
                "x_pct": round(x_pct, 6), "y_pct": round(y_pct, 6),
                "node_id": action.get("node_id"),
                "button_file": action.get("button_file"),
                "screen_dhash_distance": distance,
                "match_reasons": reasons,
                # Honest advisory score from match evidence, not a
                # fabricated confidence: capped below certainty.
                "advisory_score": min(95, score),
                "advisory_only": True,
                "tap_authority": False,
                "requires_live_corroboration": True,
                "requires_transition_verification": True,
                "spend_guard_passed": True,
            })
        candidates.sort(key=lambda c: -c["advisory_score"])
        return {
            "label": str(label or ""),
            "candidates": candidates[:max(1, int(max_results))],
            "advisory_only": True,
            "tap_authority": False,
            "note": ("Corroborate on the current frame (OCR/template) before "
                     "any tap; verify the scene transition after. Teach "
                     "anchors alone never authorize a tap."),
        }
