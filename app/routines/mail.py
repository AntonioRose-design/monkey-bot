"""Mail sweep: System, Alliance and Reports; claim only active gold controls."""
from __future__ import annotations
import time
from .flyer_common import tap_label, gold_claims, exit_nest, frame_text
def run(machine, options=None):
    options=options or {}; time.sleep(.2)
    machine.tap_normalized(.68,.945,"Mail bottom navigation")
    time.sleep(.45)
    text,_=frame_text(machine)
    if "mail" not in text.casefold(): raise RuntimeError("Mail screen header was not verified.")
    total=0; visited=[]
    for tab in ("System","Alliance","Reports"):
        if tap_label(machine,(tab,),y_range=(.08,.28),min_conf=45) is None: continue
        time.sleep(.3); total += gold_claims(machine); visited.append(tab)
        for _ in range(2):
            if not machine.dismiss_reward_popup(): break
            time.sleep(.25)
    if not exit_nest(machine): raise RuntimeError("Mail routine could not verify return to nest HUD.")
    return {"success":True,"tabs_visited":visited,"gold_claims":total,"returned_to_nest":True}
