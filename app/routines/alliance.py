"""Alliance Help and free-resource Alliance Tech donations."""
from __future__ import annotations
import re
from .flyer_common import tap_label, exit_nest, frame_text
def run(machine, options=None):
    options=options or {}
    before,_=frame_text(machine)
    machine.tap_normalized(.82,.945,"Alliance bottom navigation")
    machine.wait_for_text(("alliance",),description="Alliance screen",before_text=before)
    help_count=0
    if tap_label(machine,("Alliance Help","Help"),min_conf=45) is not None:
        machine.wait_until(lambda text,regions: "help all" in text.casefold(),
            timeout=4.0,description="Alliance Help All control",raise_on_timeout=False)
        if tap_label(machine,("Help All",),min_conf=45) is not None: help_count=1
    tech_count=0
    if tap_label(machine,("Alliance Tech","Tech"),min_conf=45) is not None:
        machine.wait_until(lambda text,regions: "recommended" in text.casefold() or "donat" in text.casefold(),
            timeout=4.0,description="Alliance Tech screen",raise_on_timeout=False)
        before,_=frame_text(machine)
        tap_label(machine,("Recommended",),min_conf=45)
        machine.wait_for_change(before,timeout=3.0,description="Alliance Tech Recommended tab")
        text,regions=frame_text(machine)
        if re.search(r"\bfree\b",text,re.I) and not re.search(r"diamond|💎|\$",text,re.I):
            for region in regions:
                label=str(region.get("label") or "")
                if not re.search(r"donat|contribute",label,re.I): continue
                try:
                    x,y,w,h=(int(region[k]) for k in ("left","top","width","height"))
                    if re.search(r"diamond|💎|\$",label,re.I): continue
                    machine.tap_normalized((x+w/2)/machine.last_frame.width,(y+h/2)/machine.last_frame.height,label,ocr_text=text)
                    machine.wait_for_change(text,timeout=3.0,description="Alliance Tech donation result")
                    tech_count+=1
                except (KeyError,TypeError,ValueError): continue
    if not exit_nest(machine): raise RuntimeError("Alliance routine could not verify return to nest HUD.")
    return {"success":True,"help_all":help_count,"free_tech_donations":tech_count,"returned_to_nest":True}
