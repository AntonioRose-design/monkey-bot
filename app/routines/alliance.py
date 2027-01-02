"""Alliance Help and Alliance Tech donations with destination proof.

Donate step contract (2026-12-24 live failure: Alliance hub opened, task
counted done, Alliance Tech never opened, nothing donated): Alliance Tech
destination proof (>=2 evidences; hub tile alone never counts) -> exact
safe Donate tap (resource contribution only; diamond/gem/cash markers
reject) -> outcome evidence per tap. Anything less raises a named
[alliance_tech_*] code, which the executor auto-labels. Already-done /
donation limit is a verified no-op. Level-agnostic throughout.
"""
from __future__ import annotations
import re
from ..auto_explorer import (
    alliance_tech_already_done,
    alliance_tech_donate_region,
    alliance_tech_donation_outcome,
    alliance_tech_screen_proof,
)
from .flyer_common import tap_label, exit_nest, frame_text, tap_bottom_nav


def _observed(text, regions):
    labels = [str(r.get("label") or "") for r in regions or []
              if isinstance(r, dict) and r.get("label")]
    return "OCR: " + ", ".join(labels[:12])


def _donate_tech(machine, options):
    """Open Alliance Tech from the hub and donate with proof, or raise."""
    if tap_label(machine, ("Alliance Tech",), min_conf=45) is None:
        text, regions = frame_text(machine)
        if alliance_tech_screen_proof(text, regions)["proven"]:
            pass  # already on the tech screen
        else:
            raise RuntimeError(
                "[alliance_tech_entry_not_found] Alliance hub is open but "
                "the Alliance Tech tile was not OCR-confirmed (expected "
                f"Alliance Tech tile; observed {_observed(text, regions)}). "
                "No blind tap was issued.")
    # Reuse the wait result; recapturing here paid a full frame for
    # evidence the wait already proved (or timed out holding).
    text, regions = machine.wait_until(
        lambda text, regions: alliance_tech_screen_proof(text, regions)["proven"],
        timeout=4.0, description="Alliance Tech screen", raise_on_timeout=False)
    proof = alliance_tech_screen_proof(text, regions)
    if not proof["proven"]:
        raise RuntimeError(
            "[alliance_tech_destination_unverified] Alliance Tech tile was "
            "tapped but the Alliance Tech screen was not proven (expected "
            "Alliance Tech title plus Recommended/Donate/contribution "
            f"evidence; observed {_observed(text, regions)}). "
            "Donation was not attempted.")
    if alliance_tech_donate_region(regions) is None and not alliance_tech_already_done(text, regions):
        tap_label(machine, ("Recommended", "HOT"), min_conf=45)
        text, regions = machine.wait_until(
            lambda t, r: alliance_tech_screen_proof(t, r)["proven"],
            timeout=3.0, description="Alliance Tech Recommended tab",
            raise_on_timeout=False)
        if not alliance_tech_screen_proof(text, regions)["proven"]:
            raise RuntimeError(
                "[alliance_tech_destination_unverified] Recommended/HOT tap "
                "left the proven Alliance Tech screen (expected Alliance "
                f"Tech screen; observed {_observed(text, regions)}).")
    donations = 0
    evidences = []
    max_donations = 10
    while donations < max_donations:
        text, regions = frame_text(machine)
        if re.search(r"diamond|💎|\$", text, re.I) and re.search(
                r"\b(buy|purchase|spend|top\s?up|recharge)\b", text, re.I):
            raise RuntimeError(
                "[alliance_tech_diamond_blocked] HARD BLOCK: Diamond spend "
                "prompt on the Alliance Tech screen; no donation tap was "
                "issued beyond the intended resource donation.")
        region = alliance_tech_donate_region(regions)
        if region is None:
            if donations or alliance_tech_already_done(text, regions):
                break
            raise RuntimeError(
                "[alliance_tech_donate_not_found] Alliance Tech screen is "
                "proven but no exact safe Donate/Contribute control was "
                "OCR-confirmed (expected Donate control; observed "
                f"{_observed(text, regions)}). No blind tap was issued.")
        x, y, w, h = (int(region[k]) for k in ("left", "top", "width", "height"))
        before = text
        machine.tap_normalized(
            (x + w / 2) / machine.last_frame.width,
            (y + h / 2) / machine.last_frame.height,
            str(region.get("label") or "Donate"), ocr_text=text)
        text, regions = machine.wait_until(
            lambda t, r: alliance_tech_donation_outcome(before, t, r)["proven"],
            timeout=3.0, description="Alliance Tech donation outcome",
            raise_on_timeout=False)
        if re.search(r"not enough|insufficient|lack of|no resources",
                     text, re.I):
            raise RuntimeError(
                "[alliance_tech_insufficient_resources] Alliance Tech "
                "donation was refused for insufficient resources "
                f"(observed {_observed(text, regions)}).")
        outcome = alliance_tech_donation_outcome(before, text, regions)
        if not outcome["proven"]:
            raise RuntimeError(
                "[alliance_tech_donation_unverified] Donate was tapped on "
                "the proven Alliance Tech screen but no donation outcome "
                "evidence appeared (expected donated / contribution / "
                f"counter increase / limit; observed {_observed(text, regions)}).")
        donations += 1
        evidences.extend(outcome["evidences"])
        if alliance_tech_already_done(text, regions):
            break
        if not alliance_tech_screen_proof(text, regions)["proven"]:
            break
    return {
        "donations": donations,
        "already_done": bool(donations == 0),
        "destination_proof": proof,
        "outcome_evidence": sorted(set(evidences)),
    }


def run(machine, options=None):
    options = options or {}
    before, _ = frame_text(machine)
    tap_bottom_nav(machine, ("Alliance",), (.82, .945), "Alliance bottom navigation")
    machine.wait_for_text(("alliance",), description="Alliance screen",
                          before_text=before)
    help_count = 0
    if tap_label(machine, ("Alliance Help", "Help"), min_conf=45) is not None:
        machine.wait_until(lambda text, regions: "help all" in text.casefold(),
                           timeout=4.0,
                           description="Alliance Help All control",
                           raise_on_timeout=False)
        if tap_label(machine, ("Help All",), min_conf=45) is not None:
            help_count = 1
        # Back to the hub for the tech tile; proof below fails closed if
        # this does not land where the tile is visible.
        if machine.press_back_callback:
            machine.press_back_callback(.075, .042)
            if hasattr(machine, "invalidate_frame"):
                machine.invalidate_frame()
            machine.wait_until(
                lambda text, regions: "alliance tech" in text.casefold(),
                timeout=3.0, description="Alliance hub after Help",
                raise_on_timeout=False)
    tech = _donate_tech(machine, options)
    if not exit_nest(machine):
        raise RuntimeError(
            "Alliance routine could not verify return to nest HUD.")
    return {"success": True, "help_all": help_count,
            "free_tech_donations": tech["donations"],
            "alliance_tech_already_done": tech["already_done"],
            "alliance_tech_outcome_evidence": tech["outcome_evidence"],
            "returned_to_nest": True}
