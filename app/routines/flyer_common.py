"""Shared conservative helpers for membership flyer routines."""
from __future__ import annotations
import re, time

def frame_text(machine):
    machine._frame()
    regions = machine.inspect_callback() if machine.inspect_callback else []
    return " ".join(str(r.get("label") or r.get("text") or "") for r in regions or []), regions or []

def tap_label(machine, terms, *, y_range=(0.0,1.0), x_range=(0.0,1.0), min_conf=45):
    machine._frame()
    return machine.tap_ocr_target(terms, y_range=y_range, x_range=x_range, minimum_confidence=min_conf)

def gold_claims(machine, max_claims=12):
    from ..template_matcher import button_is_gold_active
    tapped = 0
    for _ in range(max_claims):
        text, regions = frame_text(machine)
        image = machine.last_frame
        candidate = None
        for region in regions:
            label = str(region.get("label") or "").casefold()
            if not any(word in label for word in ("claim", "read & claim", "chest")): continue
            try:
                x,y,w,h = (int(region[k]) for k in ("left","top","width","height"))
                if button_is_gold_active(image,(x,y,x+w,y+h)):
                    candidate=(x,y,w,h,label); break
            except (KeyError,TypeError,ValueError): continue
        if candidate is None: break
        x,y,w,h,label=candidate
        machine.tap_normalized((x+w/2)/image.width,(y+h/2)/image.height,label,ocr_text=text)
        time.sleep(.35); tapped += 1
    return tapped

def exit_nest(machine):
    for attempt in range(3):
        text, regions = frame_text(machine)
        bottom=set()
        for region in regions:
            try:
                y=(float(region.get("top",0))+float(region.get("height",0))/2)/max(1,machine.last_frame.height)
            except (TypeError,ValueError): continue
            if y < .88: continue
            label=re.sub(r"[^a-z]","",str(region.get("label") or "").casefold())
            if label in {"queen","quests","quest","alliance","mail","bag"}: bottom.add(label)
        if len(bottom)>=2 and not re.search(r"commander|power|peace shield|resource and speed|gift center",text,re.I): return True
        if attempt==2 or not machine.press_back_callback: break
        machine.press_back_callback(.92,.045); time.sleep(.35)
    return False
