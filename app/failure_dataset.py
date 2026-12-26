"""Failure-labeling dataset (audit P3) + relay incident-evidence export (P6).

Failure labeling is AUTOMATIC (Beard, 2026-12-24): every routine failure
is labeled by the executor itself -- scene, expected vs observed, failure
code and OCR evidence, plus the failure frame when one was captured -- and
appended to this dataset with no manual "Label Failure" step. The manual
form remains only as an optional correction/verification path; verified
manual labels are the golden-regression cases (a labeled failure must
never report SUCCESS again). Auto labels are never verified, never golden,
and never authorize a tap.

Also holds the X-Ray polling policy (pause while a routine runs so mirror /
OCR polling stops competing with routine ADB+OCR) and a secret-scrubbed
evidence-bundle export for the Remote Relay incident channel.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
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
_MAX_OCR_TEXT = 2000
_MAX_OCR_REGIONS = 40
# Auto labels fire on every failure; keep the newest auto screenshots and
# prune older auto frames (manifest records stay). Manual/golden frames
# are never pruned.
_MAX_AUTO_SCREENSHOTS = 300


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


def sanitize_ocr_evidence(text: Any = "", regions: Any = None) -> dict[str, Any]:
    """Bound + scrub OCR evidence for an auto label (never raises)."""
    clean_regions: list[dict[str, Any]] = []
    for region in list(regions or [])[:_MAX_OCR_REGIONS]:
        if not isinstance(region, dict):
            continue
        label = str(region.get("label") or "").strip()[:80]
        if not label:
            continue
        entry: dict[str, Any] = {"label": label}
        try:
            entry["confidence"] = round(float(region.get("confidence") or 0), 2)
        except (TypeError, ValueError):
            entry["confidence"] = 0.0
        for key in ("x_pct", "y_pct", "left", "top", "width", "height"):
            if region.get(key) is not None:
                try:
                    entry[key] = round(float(region[key]), 4)
                except (TypeError, ValueError):
                    pass
        clean_regions.append(entry)
    return scrub_evidence({
        "text": str(text or "")[:_MAX_OCR_TEXT],
        "regions": clean_regions,
        "labels": [item["label"] for item in clean_regions],
    })


_EXIT_MARKERS = ("exit the game", "quit the game", "would you like to exit",
                 "do you want to exit", "leave the game")
_HUD_ANCHORS = ("quests", "bag", "mail", "alliance", "more")


def refine_failure_scene(scene: str, *, ocr_text: str = "",
                         ocr_labels: Any = None, error: str = "") -> str:
    """Name an unclassified failure frame accurately for Jungle Vision.

    "unknown" alone hid three different defects (2026-12-25): an
    OCR-empty HUD frame, a HUD misread as a popup, and the exit-game
    prompt raised by Android Back at the HUD.  Refine only from
    evidence on the frame itself; a proven scene is never overwritten.
    """
    text = " ".join([str(ocr_text or "")]
                    + [str(x) for x in (ocr_labels or [])]).casefold()
    if any(marker in text for marker in _EXIT_MARKERS):
        return "exit_game_prompt"
    base = str(scene or "").strip() or "unknown_no_frame"
    if base not in {"unknown", "unknown_no_frame"}:
        return base
    if not text.strip():
        # unknown_no_frame = nothing was captured; unknown + a captured
        # frame with zero OCR is the distinct OCR-empty defect.
        return base if base == "unknown_no_frame" else "unknown_ocr_empty"
    anchors = sum(1 for a in _HUD_ANCHORS
                  if re.search(rf"\b{a}\b", text))
    if anchors >= 3:
        return "nest_hud_ocr_anchors"
    if "popup" in str(error or "").casefold() and "parked" in str(
            error or "").casefold():
        return "unknown_popup_parked"
    return base



def next_fix_for(failure_code: str, scene: str = "") -> str:
    code = str(failure_code or "").lower()
    table = [
        ("no_heartbeat", "Watchdog fired: check last step, OCR/ADB hang, RAM; shorten wait or add heartbeat beat at that step."),
        ("deadline", "Routine exceeded deadline: profile step timings, cut unbounded waits/OCR, raise only with heartbeat proof."),
        ("no_progress", "Scroll/list made no progress: check sentinel, swipe distance, fingerprint change, identity dedupe."),
        ("unknown_screen", "Unknown screen parked safely: capture frame, add scene classifier anchor, recovery to verified HUD."),
        ("member_log", "Alliance member-login cascade: classify Member Log, exit exact Cancel/Back, re-verify HUD before next routine."),
        ("adb", "ADB serial/device issue: canonical serial, reconnect backoff, wrong-device guard; never switch emulator."),
        ("ocr", "OCR miss/timeout: check scale/PSM, template fallback, confidence threshold; never blind tap."),
        ("protected", "Protected slot blocked: select Beard of Oz, Frosty stays BOT OFF."),
        ("diamond", "Diamond delta negative: stop, audit spend guard, Train Now forbidden."),
    ]
    for key, fix in table:
        if key in code:
            return fix
    return f"Inspect expected vs observed on scene={scene or 'unknown'}, add anchor/recovery, rerun x3 on Oz only."


def derive_expected_observed(error: str, *, scene: str = "",
                             expected: str = "",
                             ocr_labels: Any = None) -> tuple[str, str]:
    """Expected vs observed for an auto label, from the failure itself.

    An explicit ``expected`` (the routine goal) wins; otherwise an
    ``(expected X)`` / ``expected X, observed Y`` phrase in the error is
    used. Observed is always grounded in the captured scene + OCR labels,
    never invented.
    """
    text = str(error or "")
    found_expected = str(expected or "").strip()
    if not found_expected:
        match = re.search(r"\(expected\s+([^)]{1,120})\)", text, re.IGNORECASE)
        if not match:
            match = re.search(
                r"expected\s+([^,.;]{1,120}?)(?:,?\s+(?:observed|got|saw)\b|[.;]|$)",
                text, re.IGNORECASE)
        found_expected = match.group(1).strip() if match else ""
    labels = [str(item).strip() for item in list(ocr_labels or []) if str(item).strip()]
    observed_scene = str(scene or "").strip() or "unknown_no_frame"
    observed = f"scene={observed_scene}"
    if labels:
        observed += "; OCR: " + ", ".join(labels[:12])
    match = re.search(r"(?:observed|got|saw)\s+([^.;]{1,160})", text, re.IGNORECASE)
    if match and match.group(1).strip().casefold() not in observed.casefold():
        observed += "; error reported: " + match.group(1).strip()
    return found_expected[:240], observed[:400]


def failure_dataset_root() -> Path:
    """Dataset root shared by the API and the executor auto-labeler."""
    override = os.getenv("MONKEY_BOT_FAILURE_DATASET_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    from .database import database_path
    return database_path().expanduser().resolve().parent / "failure_dataset"


def auto_labeling_enabled() -> bool:
    return os.getenv("MONKEY_BOT_AUTO_FAILURE_LABELING", "1").strip().lower() \
        not in {"0", "false", "off", "no"}


def auto_label_failure_frame(**kwargs: Any) -> dict[str, Any] | None:
    """Best-effort automatic label; returns the record or None.

    Never raises: labeling must not mask or replace the routine failure
    it describes.
    """
    if not auto_labeling_enabled():
        return None
    try:
        return FailureDataset(failure_dataset_root()).add_auto_label(**kwargs)
    except Exception:
        return None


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
            "source": "manual",
            "routine": routine[:80], "scene": scene[:80],
            "correct_control": control[:80], "label_kind": label_kind,
            "x_pct": round(float(x_pct), 6), "y_pct": round(float(y_pct), 6),
            "failure_code": str(failure_code or "")[:120],
            "expected_outcome": str(expected_outcome or "")[:240],
            "notes": str(notes or "")[:500],
            "verified": bool(verified),
            "screenshot": screenshot_name,
            "confidence": {
                "avg": round(sum(float(r.get("confidence") or 0) for r in (evidence.get("regions") or [])) / max(1, len(evidence.get("regions") or [])), 3),
                "max": round(max([float(r.get("confidence") or 0) for r in (evidence.get("regions") or [])] or [0]), 3),
                "regions": len(evidence.get("regions") or []),
            },
            "ocr_text": str(ocr_text or "")[:1000],
            "last_tap": None,
            "recovery": "recover_to_verified_hud_or_park_named",
            "next_fix": next_fix_for(code, scene),
            "summary": f"[{code}] expected: {expected_text} | observed: {observed_text} | scene={scene} | next: {next_fix_for(code, scene)}",
            "labeled_at": datetime.now(timezone.utc).isoformat(),
            "golden_regression": bool(verified),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        with self.manifest_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {**record, "duplicate": False}

    def add_auto_label(self, *, routine: str, scene: str = "",
                       expected: str = "", observed: str = "",
                       failure_code: str = "", failure_class: str = "",
                       error: str = "", instance_id: str = "",
                       task_id: str = "", ocr_text: str = "",
                       ocr_regions: Any = None,
                       screenshot_bytes: bytes | None = None) -> dict[str, Any]:
        """Label one routine failure automatically; no human step.

        Auto records are evidence, not ground truth: ``verified`` and
        ``golden_regression`` are always False and no correct control is
        claimed (the executor does not know it -- that is what a later
        optional manual correction is for).
        """
        routine = str(routine or "").strip() or "unknown_routine"
        scene = refine_failure_scene(
            str(scene or "").strip() or "unknown_no_frame",
            ocr_text=ocr_text,
            ocr_labels=[r.get("label") for r in (ocr_regions or [])
                        if isinstance(r, dict)],
            error=error)
        code = str(failure_code or "").strip() or "unknown"
        error_text = str(error or "")[:900]
        evidence = sanitize_ocr_evidence(ocr_text, ocr_regions)
        expected_text, observed_text = derive_expected_observed(
            error_text, scene=scene, expected=expected,
            ocr_labels=evidence.get("labels"))
        if observed:
            observed_text = str(observed)[:400]
        if screenshot_bytes is not None and len(screenshot_bytes) > _MAX_SCREENSHOT_BYTES:
            screenshot_bytes = None
        digest = hashlib.sha256(
            (screenshot_bytes or b"")
            + f"|auto|{routine}|{scene}|{code}|{error_text}".encode()).hexdigest()
        existing_records = self._read_manifest()
        for existing in existing_records:
            if existing.get("dedupe_sha256") == digest:
                return {**existing, "duplicate": True}
        screenshot_name = None
        if screenshot_bytes:
            if self.root.is_symlink() or self.screenshots_dir.is_symlink():
                raise ValueError("Failure dataset folders cannot be symlinks.")
            self.screenshots_dir.mkdir(parents=True, exist_ok=True)
            screenshot_name = f"auto_failure_{digest[:16]}.png"
            target = self.screenshots_dir / screenshot_name
            if not target.exists():
                target.write_bytes(screenshot_bytes)
        record = {
            "id": digest[:16],
            "dedupe_sha256": digest,
            "source": "automatic",
            "label_kind": "auto_failure",
            "routine": routine[:80],
            "scene": scene[:80],
            "observed_scene": scene[:80],
            "expected": expected_text,
            "expected_outcome": expected_text,
            "observed": observed_text,
            "failure_code": code[:120],
            "failure_class": str(failure_class or "")[:40],
            "error": error_text,
            "instance_id": str(instance_id or "")[:120],
            "task_id": str(task_id or "")[:120],
            "ocr_evidence": evidence,
            "correct_control": None,
            "x_pct": None,
            "y_pct": None,
            "verified": False,
            "golden_regression": False,
            "tap_authority": False,
            "screenshot": screenshot_name,
            "confidence": {
                "avg": round(sum(float(r.get("confidence") or 0) for r in (evidence.get("regions") or [])) / max(1, len(evidence.get("regions") or [])), 3),
                "max": round(max([float(r.get("confidence") or 0) for r in (evidence.get("regions") or [])] or [0]), 3),
                "regions": len(evidence.get("regions") or []),
            },
            "ocr_text": str(ocr_text or "")[:1000],
            "last_tap": None,
            "recovery": "recover_to_verified_hud_or_park_named",
            "next_fix": next_fix_for(code, scene),
            "summary": f"[{code}] expected: {expected_text} | observed: {observed_text} | scene={scene} | next: {next_fix_for(code, scene)}",
            "labeled_at": datetime.now(timezone.utc).isoformat(),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        with self.manifest_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._prune_auto_screenshots(existing_records + [record])
        return {**record, "duplicate": False}

    def _prune_auto_screenshots(self, records: list[dict[str, Any]]) -> None:
        auto_frames = [
            str(record["screenshot"]) for record in records
            if record.get("source") == "automatic" and record.get("screenshot")
            and Path(str(record["screenshot"])).name == record["screenshot"]
        ]
        for name in auto_frames[:-_MAX_AUTO_SCREENSHOTS] if len(auto_frames) > _MAX_AUTO_SCREENSHOTS else []:
            try:
                path = self.screenshots_dir / name
                if path.is_file() and not path.is_symlink():
                    path.unlink()
            except OSError:
                pass

    def list_labels(self) -> list[dict[str, Any]]:
        return self._read_manifest()

    def counts(self) -> dict[str, int]:
        records = self._read_manifest()
        return {
            "count": len(records),
            "auto_count": sum(1 for r in records if r.get("source") == "automatic"),
            "manual_count": sum(1 for r in records if r.get("source") != "automatic"),
            "golden_case_count": sum(1 for r in records if r.get("verified")),
        }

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
