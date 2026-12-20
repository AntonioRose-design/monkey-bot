"""Auto Shield & Defense uses owned Bag inventory only; never buys shields."""
from __future__ import annotations
import re, time
from .flyer_common import tap_label, frame_text, exit_nest
def run(machine, options=None):
    options=options or {}; threshold=max(1,int(options.get("below_minutes",30)))
    text,_=frame_text(machine)
    timer=re.search(r"(\d+)\s*(?:min|minutes?)",text,re.I)
    remaining=int(timer.group(1)) if timer else options.get("remaining_shield_minutes")
    if remaining is not None and int(remaining)>=threshold:
        return {"success":True,"shield_applied":False,"reason":"existing shield above threshold","remaining_minutes":int(remaining)}
    if remaining is None and re.search(r"peace\s+shield|shield\s+remaining",text,re.I):
        return {"success":False,"shield_applied":False,"reason":"Peace Shield is visible but its remaining timer could not be read; no action taken."}
    machine.tap_normalized(.545,.945,"Bag bottom navigation"); time.sleep(.45)
    text,_=frame_text(machine)
    if "bag" not in text.casefold(): raise RuntimeError("Bag screen was not verified before shield inventory navigation.")
    if tap_label(machine,("War",),min_conf=45) is None: raise RuntimeError("Bag War tab was not found.")
    time.sleep(.3)
    if tap_label(machine,("Peace Shield","Shield"),min_conf=45) is None: raise RuntimeError("Peace Shield inventory category was not found.")
    time.sleep(.3); text,regions=frame_text(machine)
    candidates=("24-Hour Peace Shield","8-Hour Charged Peace Shield","8-Hour Peace Shield") if options.get("prefer_24h") else ("8-Hour Charged Peace Shield","8-Hour Peace Shield","24-Hour Peace Shield")
    duration=next((item for item in candidates if item.casefold() in text.casefold()),None)
    if duration is None: raise RuntimeError("No owned 8h/24h Peace Shield was verified in inventory.")
    if re.search(r"diamond|💎|\$|buy|purchase|top.?up",text,re.I): raise RuntimeError("Shield action blocked by Diamond or purchase evidence.")
    if tap_label(machine,("Use",),min_conf=50) is None: raise RuntimeError("Owned Peace Shield Use button was not verified.")
    time.sleep(.35)
    text,_=frame_text(machine)
    if re.search(r"diamond|💎|\$|buy|purchase|top.?up",text,re.I): raise RuntimeError("Shield confirmation blocked by purchase evidence.")
    if tap_label(machine,("Use","Confirm"),min_conf=55) is None: raise RuntimeError("Shield activation confirmation was not verified.")
    time.sleep(.4)
    if not exit_nest(machine): raise RuntimeError("Auto Shield could not verify return to nest HUD.")
    return {"success":True,"shield_applied":True,"duration":duration,"inventory_only":True,"returned_to_nest":True}
