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

def gold_claims(machine):
    from ..template_matcher import button_is_gold_active
    text, regions = frame_text(machine)
    image = machine.last_frame
    tapped = 0
    for region in regions:
        label = str(region.get("label") or "").casefold()
        if not any(word in label for word in ("claim", "claim all", "read & claim", "chest")): continue
        try:
            x,y,w,h = (int(region[k]) for k in ("left","top","width","height"))
            if not button_is_gold_active(image,(x,y,x+w,y+h)): continue
            machine.tap_normalized((x+w/2)/image.width,(y+h/2)/image.height,label,ocr_text=text)
            time.sleep(.35); machine._frame(); tapped += 1
        except (KeyError,TypeError,ValueError): continue
    return tapped

def exit_nest(machine):
    text,_=frame_text(machine)
    if re.search(r"queen|quests|alliance|mail|bag",text,re.I): return True
    for _ in range(2):
        machine.press_back_callback(.92,.045) if machine.press_back_callback else None
        time.sleep(.35)
        text,_=frame_text(machine)
        if re.search(r"queen|quests|alliance|mail|bag",text,re.I): return True
    return False
