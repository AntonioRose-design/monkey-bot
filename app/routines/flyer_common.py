"""Shared conservative helpers for membership flyer routines."""
from __future__ import annotations
import re

def frame_text(machine):
    machine._frame()
    regions = machine.inspect_callback() if machine.inspect_callback else []
    return " ".join(str(r.get("label") or r.get("text") or "") for r in regions or []), regions or []

def tap_label(machine, terms, *, y_range=(0.0,1.0), x_range=(0.0,1.0), min_conf=45):
    machine._frame()
    return machine.tap_ocr_target(terms, y_range=y_range, x_range=x_range, minimum_confidence=min_conf)

def tap_bottom_nav(machine, labels, fallback_xy, name):
    """OCR-first bottom navigation; coordinate only as nest-proven fallback.

    Bundle 2026-12-24: blind bottom-nav coordinates missed (Alliance
    tap landed nest_overview; Quests HUD OCR). Tap the exact OCR label
    in the bottom band first; the legacy coordinate is used only when
    the nest HUD bottom labels prove we are home.
    """
    if tap_label(machine, labels, y_range=(0.88, 1.0), min_conf=45) is not None:
        return "ocr"
    text, regions = frame_text(machine)
    bottom = {str(r.get("label") or "").strip().casefold()
              for r in regions or [] if isinstance(r, dict)}
    if len(bottom & {"queen", "quests", "quest", "bag", "mail",
                     "alliance"}) >= 2:
        machine.tap_normalized(fallback_xy[0], fallback_xy[1], name)
        return "coordinate_nest_proven"
    raise RuntimeError(
        f"[bottom_nav_unverified] {name}: OCR label {labels} not found "
        "in the bottom band and nest HUD is not proven; no blind tap.")


def _nest_ready(machine, text, regions):
    bottom=set()
    for region in regions or []:
        try:
            y=(float(region.get("top",0))+float(region.get("height",0))/2)/max(1,machine.last_frame.height)
        except (TypeError,ValueError): continue
        if y < .88: continue
        label=re.sub(r"[^a-z]","",str(region.get("label") or "").casefold())
        if label in {"queen","quests","quest","alliance","mail","bag","world","more"}: bottom.add(label)
    # Nest HUD shows Commander *with* Power, so vetoing both made Mail
    # return unverifiable (bundle 2026-12-24). A bare Commander header
    # is the Commander profile overlay and still vetoes, as do the
    # profile-only tabs and other true overlay surfaces.
    if len(bottom)<2: return False
    if re.search(r"resource and speed|gift center|system\s+alliance\s+reports",text,re.I): return False
    if re.search(r"commander",text,re.I) and not re.search(r"power",text,re.I): return False
    return not re.search(r"\b(gear|gene|cell|talent)\b",text,re.I)

def gold_claims(machine, max_claims=12):
    from ..template_matcher import button_is_gold_active
    tapped = 0
    tapped_points = set()
    for _ in range(max_claims):
        text, regions = frame_text(machine)
        image = machine.last_frame
        candidate = None
        for region in regions:
            label = str(region.get("label") or "").casefold()
            if not any(word in label for word in ("claim", "read & claim")): continue
            if re.search(r"diamond|gem|buy|purchase|\$", label): continue
            try:
                x,y,w,h = (int(region[k]) for k in ("left","top","width","height"))
                if button_is_gold_active(image,(x,y,x+w,y+h)):
                    candidate=(x,y,w,h,label); break
            except (KeyError,TypeError,ValueError): continue
        if candidate is None: break
        x,y,w,h,label=candidate
        point = (round((x+w/2)/12), round((y+h/2)/12))
        if point in tapped_points:
            break  # same gold control re-read: badge/claim loop guard
        tapped_points.add(point)
        machine.tap_normalized((x+w/2)/image.width,(y+h/2)/image.height,label,ocr_text=text)
        # Wait for the claim result/reward frame instead of a fixed
        # sleep; timeout is non-fatal, the next loop re-reads fresh.
        machine.wait_for_change(text, timeout=3.0, description="gold claim result")
        tapped += 1
    return tapped

def exit_nest(machine):
    for attempt in range(3):
        text, regions = frame_text(machine)
        if _nest_ready(machine, text, regions): return True
        if attempt==2 or not machine.press_back_callback: break
        machine.press_back_callback(.075,.042)  # in-game back arrow, not top-right close/Entrance zone
        # Poll for nest anchors instead of sleeping a fixed 0.35s.
        machine.wait_until(
            lambda t, r: _nest_ready(machine, t, r),
            timeout=3.0, description="return to nest HUD",
            raise_on_timeout=False)
    text, regions = frame_text(machine)
    return _nest_ready(machine, text, regions)
