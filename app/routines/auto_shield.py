"""Auto Shield & Defense uses owned Bag inventory only; never buys shields."""
from __future__ import annotations
import re
from .flyer_common import tap_label, frame_text, exit_nest, _nest_ready
def run(machine, options=None):
    options=options or {}
    if options.get("auto_shield") is False:
        return {"success":True,"shield_applied":False,"shield_activations":0,
                "skipped":"auto_shield_disabled","tap_count":0,
                "reason":"Auto Shield toggle is off; no shield action taken."}
    threshold=max(1,int(options.get("below_minutes",30)))
    text,regions=frame_text(machine)
    # Same-line shield timer in full: "Shield 1h 20m" is 80 minutes, not
    # 20 -- reading only the minutes part re-applied a shield from
    # inventory while one was already above threshold.
    remaining=None
    for line in text.splitlines() or [text]:
        if not re.search(r"shield|peace protection",line,re.I): continue
        clock=re.search(r"\b(\d{1,3}):(\d{2})(?::(\d{2}))?\b",line)
        if clock:
            seconds=(int(clock.group(1))*3600+int(clock.group(2))*60
                     +int(clock.group(3))) if clock.group(3) else \
                    int(clock.group(1))*60+int(clock.group(2))
            remaining=(seconds+59)//60; break
        days=re.search(r"\b(\d+)\s*d(?:ays?)?\b",line,re.I)
        hours=re.search(r"\b(\d+)\s*h(?:ours?)?\b",line,re.I)
        minutes=re.search(r"\b(\d+)\s*m(?:in(?:ute)?s?)?\b",line,re.I)
        if days or hours or minutes:
            remaining=((int(days.group(1))*1440 if days else 0)
                       +(int(hours.group(1))*60 if hours else 0)
                       +(int(minutes.group(1)) if minutes else 0)); break
    if remaining is None: remaining=options.get("remaining_shield_minutes")
    if remaining is not None and int(remaining)>=threshold:
        return {"success":True,"shield_applied":False,"shield_activations":0,"skipped":"shield above threshold","reason":"existing shield above threshold","remaining_minutes":int(remaining),"tap_count":0}
    if remaining is None and re.search(r"peace\s+shield|shield\s+remaining",text,re.I):
        return {"success":False,"shield_applied":False,"failure_code":"shield_timer_unreadable","reason":"[shield_timer_unreadable] Peace Shield is visible but its remaining timer could not be read (scene unknown/0.0 is not proof); no action taken. Shielding is never gated -- retry on a proven frame."}
    # Shield starts only from the verified Nest HUD; a stranded
    # unknown screen parks named with zero taps (isolation recovers
    # proven screens before this body runs).
    if not _nest_ready(machine, text, regions):
        raise RuntimeError("[shield_hud_unverified] Auto Shield: the Nest HUD was not verified; no tap was issued. Shielding remains ungated on retry from the verified HUD.")
    # OCR-only Bag entry, fail closed (#222): no blind/coordinate
    # bottom-nav fallback for shield, shielding itself never gated.
    if tap_label(machine,("Bag",),y_range=(.82,1.0),min_conf=45) is None:
        raise RuntimeError("[shield_entry_not_found] No OCR-confirmed Bag bottom-nav control; no blind tap issued. Shielding remains ungated on retry.")
    if tap_label(machine,("War",),min_conf=45) is None: raise RuntimeError("Bag War tab was not found.")
    machine.wait_until(lambda text,regions: "shield" in text.casefold(),
        timeout=4.0,description="Bag War tab shield category",raise_on_timeout=False)
    if tap_label(machine,("Peace Shield","Shield"),min_conf=45) is None: raise RuntimeError("Peace Shield inventory category was not found.")
    text,regions=machine.wait_until(
        lambda text,regions: "peace shield" in text.casefold(),
        timeout=4.0,description="Peace Shield inventory",raise_on_timeout=False)
    candidates=("24-Hour Peace Shield","8-Hour Charged Peace Shield","8-Hour Peace Shield") if options.get("prefer_24h") else ("8-Hour Charged Peace Shield","8-Hour Peace Shield","24-Hour Peace Shield")
    duration=next((item for item in candidates if item.casefold() in text.casefold()),None)
    if duration is None: raise RuntimeError("No owned 8h/24h Peace Shield was verified in inventory.")
    if re.search(r"diamond|💎|\$|buy|purchase|top.?up",text,re.I): raise RuntimeError("Shield action blocked by Diamond or purchase evidence.")
    before,_=frame_text(machine)
    if tap_label(machine,("Use",),min_conf=50) is None: raise RuntimeError("Owned Peace Shield Use button was not verified.")
    text,_=machine.wait_for_change(before,timeout=4.0,description="Shield activation confirmation")
    if re.search(r"diamond|💎|\$|buy|purchase|top.?up",text,re.I): raise RuntimeError("Shield confirmation blocked by purchase evidence.")
    # Manual capture: one Use tap, toast, count drops, NO confirm
    # dialog.  Tapping "Use" again here would consume a second
    # owned shield, so only an explicit Confirm dialog is tapped;
    # otherwise outcome evidence (toast / timer) is required.
    outcome=bool(re.search(r"(?:peace shield|shield|protection).{0,40}(?:activated|applied|in effect|successfully)|(?:activated|applied).{0,40}(?:peace shield|shield)",text,re.I))
    if not outcome and re.search(r"confirm",text,re.I) and re.search(r"shield",text,re.I):
        before,_=frame_text(machine)
        if tap_label(machine,("Confirm",),min_conf=55) is None: raise RuntimeError("Shield activation confirmation was not verified.")
        text,_=machine.wait_for_change(before,timeout=4.0,description="Shield activation result")
        outcome=bool(re.search(r"(?:peace shield|shield|protection).{0,40}(?:activated|applied|in effect|successfully)|(?:activated|applied).{0,40}(?:peace shield|shield)",text,re.I))
    if not outcome and not _nest_ready(machine,text,frame_text(machine)[1]):
        raise RuntimeError("[shield_outcome_unverified] Auto Shield Use was tapped but no activation outcome was verified; Use was not tapped again and no diamond spend was issued.")
    if not exit_nest(machine): raise RuntimeError("Auto Shield could not verify return to nest HUD.")
    return {"success":True,"shield_applied":True,"shield_activations":1,"outcome_evidence":["shield_activation_toast"],"duration":duration,"inventory_only":True,"returned_to_nest":True}
