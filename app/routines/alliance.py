"""Alliance Help and free-resource Alliance Tech donations."""
from __future__ import annotations
import re, time
from .flyer_common import tap_label, exit_nest, frame_text
def run(machine, options=None):
    options=options or {}; time.sleep(.2)
    machine.tap_normalized(.82,.945,"Alliance bottom navigation")
    time.sleep(.45)
    text,_=frame_text(machine)
    if "alliance" not in text.casefold(): raise RuntimeError("Alliance screen was not OCR-verified.")
    help_count=0
    if tap_label(machine,("Alliance Help","Help"),min_conf=45) is not None:
        time.sleep(.3)
        if tap_label(machine,("Help All",),min_conf=45) is not None: help_count=1
    tech_count=0
    if tap_label(machine,("Alliance Tech","Tech"),min_conf=45) is not None:
        time.sleep(.35)
        tap_label(machine,("Recommended",),min_conf=45); time.sleep(.25)
        text,regions=frame_text(machine)
        if re.search(r"\bfree\b",text,re.I) and not re.search(r"diamond|💎|\$",text,re.I):
            for region in regions:
                label=str(region.get("label") or "")
                if not re.search(r"donat|contribute",label,re.I): continue
                try:
                    x,y,w,h=(int(region[k]) for k in ("left","top","width","height"))
                    if re.search(r"diamond|💎|\$",label,re.I): continue
                    machine.tap_normalized((x+w/2)/machine.last_frame.width,(y+h/2)/machine.last_frame.height,label,ocr_text=text)
                    time.sleep(.3); tech_count+=1
                except (KeyError,TypeError,ValueError): continue
    if not exit_nest(machine): raise RuntimeError("Alliance routine could not verify return to nest HUD.")
    return {"success":True,"help_all":help_count,"free_tech_donations":tech_count,"returned_to_nest":True}
