"""Mail sweep: System, Alliance and Reports; claim only active gold controls.

Destination proof: OCR-confirmed Mail entry (no blind bottom-nav tap),
Mail header + >=2 tab evidences, at least one tab visited, and verified
return to nest. Failures carry named codes for auto-labeling.
"""
from __future__ import annotations
import re
from .flyer_common import tap_label, gold_claims, exit_nest, frame_text

def _observed(regions):
    return ", ".join(str(r.get("label") or "") for r in (regions or [])[:10]
                     if isinstance(r, dict) and r.get("label"))

def run(machine, options=None):
    options = options or {}
    if tap_label(machine, ("Mail",), y_range=(.82, 1.0), min_conf=45) is None:
        text, regions = frame_text(machine)
        if not re.search(r"\bmail\b", text, re.I):
            raise RuntimeError(
                "[mail_entry_not_found] No OCR-confirmed Mail bottom-nav "
                f"control; observed [{_observed(regions)}]. No blind tap issued.")
    text, regions = frame_text(machine)
    tabs_present = [t for t in ("System", "Alliance", "Reports")
                    if re.search(rf"\b{t}\b", text, re.I)]
    if not re.search(r"\bmail\b", text, re.I) or len(tabs_present) < 2:
        raise RuntimeError(
            "[mail_destination_unverified] Mail screen not proven "
            f"(tabs={tabs_present}, observed [{_observed(regions)}]).")
    wanted = []
    if options.get("claim_system_mail", True): wanted.append("System")
    if options.get("claim_alliance_mail", True): wanted.append("Alliance")
    if options.get("claim_battle_reports", True): wanted.append("Reports")
    total = 0; visited = []
    for tab in wanted:
        before, _ = frame_text(machine)
        if tap_label(machine, (tab,), y_range=(.08, .28), min_conf=45) is None:
            continue
        machine.wait_for_change(before, timeout=3.0, description=f"Mail {tab} tab")
        total += gold_claims(machine); visited.append(tab)
        for _ in range(2):
            before, _ = frame_text(machine)
            if not machine.dismiss_reward_popup(): break
            machine.wait_for_change(before, timeout=3.0, description="reward popup dismissal")
    if not visited:
        raise RuntimeError(
            "[mail_no_tab_visited] [mail_tabs_unverified] Mail destination "
            "proven but no "
            f"configured tab could be opened; observed [{_observed(regions)}].")
    if options.get("return_to_nest", True) and not exit_nest(machine):
        text, regions = frame_text(machine)
        raise RuntimeError(
            "[mail_return_to_nest_unverified] Mail routine could not verify "
            f"return to nest HUD; observed [{_observed(regions)}].")
    return {"success": True, "tabs_visited": visited, "gold_claims": total,
            "destination_proof": {"tabs_present": tabs_present},
            "returned_to_nest": True}
