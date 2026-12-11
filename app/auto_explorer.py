"""OCR-grounded exploration helpers for Ant Legion's colony and HUD."""
from __future__ import annotations
import re
from typing import Any
HUD_EXPLORATION_TARGETS=("World Map","Alliance","Ants","Bag","Mail","Quest","Events")
BUILDING_EXPLORATION_TARGETS=("Queen","Hatchery","Daisy","Snail","Peanut","Healing Pool","Melee Barracks","Ranged Barracks","Haste Barracks","Mover Barracks","Evolution Cave","Alliance Center","Resource Silos")
EXPLORE_TARGETS=HUD_EXPLORATION_TARGETS+BUILDING_EXPLORATION_TARGETS
DRAWER_OPENERS=("Building","Construction","Queue")
UNSAFE_EXPLORATION_LABELS=frozenset({"Diamond","Purchase","Spend","Confirm"})
RETURN_LABELS=("Back","Close X")
def normalize_label(value:str)->str:
 return re.sub(r"[^a-z0-9]","",str(value or "").casefold())
def normalized_anchor(region:dict[str,Any],image_width:int,image_height:int)->dict[str,float]|None:
 if image_width<=0 or image_height<=0:return None
 left,top=int(region.get("left",0)),int(region.get("top",0));width,height=int(region.get("width",0)),int(region.get("height",0))
 if width<=0 or height<=0:return None
 x=max(0,min(image_width-1,left+width//2));y=max(0,min(image_height-1,top+height//2))
 return {"x_pct":x/image_width,"y_pct":y/image_height}
def anchor_to_pixel(anchor:dict[str,float],image_width:int,image_height:int)->tuple[int,int]:
 return (max(0,min(image_width-1,round(anchor["x_pct"]*image_width))),max(0,min(image_height-1,round(anchor["y_pct"]*image_height))))
def has_spend_hazard(text:str,regions:list[dict[str,Any]])->bool:
 content=str(text or "").casefold()
 if re.search(r"\b(diamond|diamonds|gem|gems)\b|💎",content) and re.search(r"\b(confirm|purchase|buy|spend|cost|pay|insufficient)\b",content):return True
 return any(str(x.get("label") or "") in {"Purchase", "Spend", "Confirm"} for x in regions)
def _overlaps_hazard(candidate:dict[str,Any],regions:list[dict[str,Any]],margin:int=8)->bool:
 l,t=int(candidate.get("left",0)),int(candidate.get("top",0));r=l+int(candidate.get("width",0));b=t+int(candidate.get("height",0))
 for h in regions:
  if str(h.get("label") or "") not in UNSAFE_EXPLORATION_LABELS:continue
  hl,ht=int(h.get("left",0))-margin,int(h.get("top",0))-margin
  hr=int(h.get("left",0))+int(h.get("width",0))+margin;hb=int(h.get("top",0))+int(h.get("height",0))+margin
  if l<hr and r>hl and t<hb and b>ht:return True
 return False
def safe_ocr_region(image_width:int,image_height:int,regions:list[dict[str,Any]],labels:tuple[str,...],minimum_confidence:float=70.0)->dict[str,Any]|None:
 wanted={normalize_label(x) for x in labels}
 if has_spend_hazard(" ".join(str(x.get("label") or "") for x in regions),regions):return None
 candidates=[x for x in regions if normalize_label(str(x.get("label") or "")) in wanted and float(x.get("confidence") or 0)>=minimum_confidence and 4<=int(x.get("width",0))<=image_width*.45 and 4<=int(x.get("height",0))<=image_height*.25 and not _overlaps_hazard(x,regions)]
 return max(candidates,key=lambda x:float(x.get("confidence") or 0),default=None)
def building_go_region(image_width:int,image_height:int,regions:list[dict[str,Any]],building:str)->dict[str,Any]|None:
 target=normalize_label(building)
 labels=[x for x in regions if normalize_label(str(x.get("label") or ""))==target and float(x.get("confidence") or 0)>=70]
 buttons=[x for x in regions if normalize_label(str(x.get("label") or ""))=="go" and float(x.get("confidence") or 0)>=70];pairs=[]
 for label in labels:
  lx=int(label.get("left",0))+int(label.get("width",0))/2;ly=int(label.get("top",0))+int(label.get("height",0))/2;tolerance=max(18,int(max(label.get("height",0),1)*.8))
  for button in buttons:
   gx=int(button.get("left",0))+int(button.get("width",0))/2;gy=int(button.get("top",0))+int(button.get("height",0))/2
   if gx>lx and abs(gy-ly)<=tolerance and not _overlaps_hazard(button,regions):pairs.append((abs(gy-ly)+(gx-lx)*.001,button))
 return min(pairs,key=lambda x:x[0])[1] if pairs else None
def building_drawer_visible(image_width:int,image_height:int,regions:list[dict[str,Any]])->bool:
 return any(building_go_region(image_width,image_height,regions,n) is not None for n in BUILDING_EXPLORATION_TARGETS)
