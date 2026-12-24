"""Mail sweep: System, Alliance and Reports; claim only active gold controls."""
from __future__ import annotations
from .flyer_common import tap_label, gold_claims, exit_nest, frame_text, tap_bottom_nav
def run(machine, options=None):
    options=options or {}
    before,_=frame_text(machine)
    tap_bottom_nav(machine, ("Mail",), (.68,.945), "Mail bottom navigation")
    machine.wait_for_text(("mail",),description="Mail screen header",before_text=before)
    total=0; visited=[]
    for tab in ("System","Alliance","Reports"):
        before,_=frame_text(machine)
        if tap_label(machine,(tab,),y_range=(.08,.28),min_conf=45) is None: continue
        machine.wait_for_change(before,timeout=3.0,description=f"Mail {tab} tab")
        total += gold_claims(machine); visited.append(tab)
        for _ in range(2):
            before,_=frame_text(machine)
            if not machine.dismiss_reward_popup(): break
            machine.wait_for_change(before,timeout=3.0,description="reward popup dismissal")
    if not visited:
        raise RuntimeError("[mail_tabs_unverified] Mail opened but no System/Alliance/Reports tab was OCR-verified; not counting SUCCESS.")
    if not exit_nest(machine): raise RuntimeError("Mail routine could not verify return to nest HUD.")
    return {"success":True,"tabs_visited":visited,"gold_claims":total,"returned_to_nest":True}
