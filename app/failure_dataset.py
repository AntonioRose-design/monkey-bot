"""Failure-labeling dataset (audit P3) + relay incident-evidence export (P6).

Jungle Vision X-Ray's best use is labeling failures: routine, scene, the
correct control and where it is, saved to a manifest that golden regression
can replay (a labeled failure must never report SUCCESS again).

Also holds the X-Ray polling policy (pause while a routine runs so mirror /
OCR polling stops competing with routine ADB+OCR) and a secret-scrubbed
evidence-bundle export for the Remote Relay incident channel.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .teach_consumer import is_spend_blocked

_SECRET_KEY = re.compile(
    r"(token|secret|password|passwd|pin|authorization|api[_-]?key|cookie)",
    re.IGNORECASE)
_LABEL_KINDS = {"correct_control", "do_not_tap"}
_MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024


def xray_polling_policy(*, routine_running: bool,
                        teach_mode: bool = False) -> dict[str, Any]:
    """Pause X-Ray polling while a routine runs (slowness contributor).

    Teach Mode is a deliberate user interaction, so it keeps live polling
    even if a routine flag is stale.
    """
    if routine_running and not teach_mode:
        return {"paused": True, "interval_ms": 5000,
                "reason": "routine_running: X-Ray OCR/mirror polling paused "
                          "so it does not compete with routine ADB/OCR"}
    return {"paused": False, "interval_ms": 1500,
            "reason": "idle: normal X-Ray refresh"}


def scrub_evidence(value: Any) -> Any:
    """Drop secret-bearing keys recursively before any evidence export."""
    if isinstance(value, dict):
        return {k: scrub_evidence(v) for k, v in value.items()
                if not _SECRET_KEY.search(str(k))}
    if isinstance(value, list):
        return [scrub_evidence(item) for item in value]
    return value


class FailureDataset:
    """Append-only JSONL manifest + screenshot folder under ``root``."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.manifest_path = self.root / "manifest.jsonl"
        self.screenshots_dir = self.root / "screenshots"

    def _read_manifest(self) -> list[dict[str, Any]]:
        try:
            lines = self.manifest_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        records = []
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                records.append(item)
        return records

    def add_label(self, *, routine: str, scene: str, correct_control: str,
                  x_pct: float, y_pct: float, failure_code: str = "",
                  expected_outcome: str = "", notes: str = "",
                  label_kind: str = "correct_control", verified: bool = False,
                  screenshot_bytes: bytes | None = None) -> dict[str, Any]:
        routine, scene = str(routine or "").strip(), str(scene or "").strip()
        control = str(correct_control or "").strip()
        if not routine or not scene or not control:
            raise ValueError("routine, scene and correct_control are required.")
        if label_kind not in _LABEL_KINDS:
            raise ValueError(f"label_kind must be one of {sorted(_LABEL_KINDS)}.")
        if label_kind == "correct_control" and is_spend_blocked(control):
            raise ValueError(
                "Spend-like controls cannot be labeled as the correct tap "
                "target; label them do_not_tap instead.")
        if not (0 <= float(x_pct) <= 1 and 0 <= float(y_pct) <= 1):
            raise ValueError("x_pct/y_pct must be between 0 and 1.")
        if screenshot_bytes is not None and len(screenshot_bytes) > _MAX_SCREENSHOT_BYTES:
            raise ValueError("Screenshot exceeds the 8 MiB labeling limit.")
        digest = hashlib.sha256(
            (screenshot_bytes or b"")
            + f"|{routine}|{scene}|{control}|{label_kind}".encode()).hexdigest()
        for existing in self._read_manifest():
            if existing.get("dedupe_sha256") == digest:
                return {**existing, "duplicate": True}
        screenshot_name = None
        if screenshot_bytes:
            if self.root.is_symlink() or self.screenshots_dir.is_symlink():
                raise ValueError("Failure dataset folders cannot be symlinks.")
            self.screenshots_dir.mkdir(parents=True, exist_ok=True)
            screenshot_name = f"failure_{digest[:16]}.png"
            target = self.screenshots_dir / screenshot_name
            if not target.exists():
                target.write_bytes(screenshot_bytes)
        record = {
            "id": digest[:16],
            "dedupe_sha256": digest,
            "routine": routine[:80], "scene": scene[:80],
            "correct_control": control[:80], "label_kind": label_kind,
            "x_pct": round(float(x_pct), 6), "y_pct": round(float(y_pct), 6),
            "failure_code": str(failure_code or "")[:120],
            "expected_outcome": str(expected_outcome or "")[:240],
            "notes": str(notes or "")[:500],
            "verified": bool(verified),
            "screenshot": screenshot_name,
            "labeled_at": datetime.now(timezone.utc).isoformat(),
            "golden_regression": bool(verified),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        with self.manifest_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {**record, "duplicate": False}

    def list_labels(self) -> list[dict[str, Any]]:
        return self._read_manifest()

    def golden_cases(self) -> list[dict[str, Any]]:
        """Verified labels only: these are the regression fixtures."""
        return [r for r in self._read_manifest() if r.get("verified")]

    def export_evidence_bundle(self, extra: dict[str, Any] | None = None) -> bytes:
        """Secret-scrubbed zip: manifest + referenced screenshots + summary.

        This is the payload for the Remote Relay incident-evidence channel:
        a failure can be sent to the operator without tokens/PINs/secrets.
        """
        labels = scrub_evidence(self._read_manifest())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json",
                             json.dumps(labels, ensure_ascii=False, indent=2))
            archive.writestr("incident.json", json.dumps(scrub_evidence({
                "kind": "monkeybot_incident_evidence",
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "label_count": len(labels),
                "golden_case_count": sum(1 for r in labels if r.get("verified")),
                "extra": extra or {},
            }), ensure_ascii=False, indent=2))
            for record in labels:
                name = record.get("screenshot")
                if not name or Path(str(name)).name != name:
                    continue
                path = self.screenshots_dir / name
                if path.is_file() and not path.is_symlink():
                    archive.write(path, f"screenshots/{name}")
        return buffer.getvalue()
