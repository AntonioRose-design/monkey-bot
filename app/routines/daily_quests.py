"""Daily Quests: claim verified gold rewards and available milestone chests."""
from __future__ import annotations
from .flyer_common import gold_claims, exit_nest, frame_text, tap_bottom_nav
def run(machine, options=None):
    before,_=frame_text(machine)
    tap_bottom_nav(machine, ("Quests","Quest"), (.41,.945),
                   "Quests bottom navigation")
    machine.wait_for_text(("quest",),description="Daily Quests screen",before_text=before)
    claims=gold_claims(machine)
    if not exit_nest(machine): raise RuntimeError("Daily Quests could not verify return to nest HUD.")
    return {"success":True,"gold_claims":claims,"milestone_chests_scanned":True,"returned_to_nest":True}
