"""YOLO shadow -> gate criteria. Shadow until every criterion clears.

Free-stack honesty: YOLO26n is AGPL, trained mostly synthetic, recall
under gate on real frames (docs/HUD_YOLO.md). It earns tap authority
only when ALL of these hold on held-out REAL frames; otherwise it
stays shadow telemetry beside the OCR/template authority.
"""
from __future__ import annotations

GATE_CRITERIA = {
    "license_decided": "Antonio licensing call made (AGPL distribution, "
                       "enterprise license, or permissive retrain)",
    "real_frames_per_class": 20,
    "recall_at_gate": 0.90,
    "spend_false_positives": 0,
    "hard_negative_false_positives": 0,
    "max_ms_per_frame": 150,
    "confidence_gate": 0.80,
}


def evaluate_shadow_metrics(metrics: dict) -> dict:
    """Verdict from shadow metrics; missing data = stay shadow."""
    metrics = metrics or {}
    checks = {
        "license_decided": bool(metrics.get("license_decided")),
        "real_frames_per_class": int(
            metrics.get("real_frames_per_class") or 0)
            >= GATE_CRITERIA["real_frames_per_class"],
        "recall_at_gate": float(metrics.get("recall_at_gate") or 0)
            >= GATE_CRITERIA["recall_at_gate"],
        "spend_false_positives": int(
            metrics.get("spend_false_positives", 1))
            <= GATE_CRITERIA["spend_false_positives"],
        "hard_negative_false_positives": int(
            metrics.get("hard_negative_false_positives", 1))
            <= GATE_CRITERIA["hard_negative_false_positives"],
        "max_ms_per_frame": 0 < float(metrics.get("ms_per_frame") or 0)
            <= GATE_CRITERIA["max_ms_per_frame"],
    }
    passed = all(checks.values())
    return {"verdict": "gate" if passed else "shadow",
            "tap_authority": passed, "checks": checks,
            "failed": [k for k, ok in checks.items() if not ok]}
