"""Daily Quests: claim verified gold rewards and available milestone chests."""
from __future__ import annotations
import time
from .flyer_common import gold_claims, exit_nest, frame_text
def run(machine, options=None):
    time.sleep(.2); machine.tap_normalized(.41,.945,"Quests bottom navigation"); time.sleep(.45)
    text,_=frame_text(machine)
    if not ("quest" in text.casefold()): raise RuntimeError("Daily Quests screen was not OCR-verified.")
    claims=gold_claims(machine)
    if not exit_nest(machine): raise RuntimeError("Daily Quests could not verify return to nest HUD.")
    return {"success":True,"gold_claims":claims,"milestone_chests_scanned":True,"returned_to_nest":True}
