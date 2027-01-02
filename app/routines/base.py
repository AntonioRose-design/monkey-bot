"""Reusable, fail-closed state-machine primitives for Ant Legion routines."""
from __future__ import annotations
import json, logging, re, time, traceback
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from PIL import Image
from ..template_matcher import (button_is_gold_active, match_template_multiscale,
    region_has_red_badge, reinforce_learned_anchor, select_anchor_tier, save_template_crop)

PAID_PASS_BLOCKLIST=("growth weekly pass","golden monthly pass","silver weekly pass","cell weekly pass",
 "queen fund","supply monthly card","permanent worker queue","first top-up","1st top-up","top-up",
 "adv. supply","monthly card","weekly pass")
_PRICE_RE=re.compile(r"(?:\$|\b(?:usd|eur|gbp)\s*\d)",re.I)

class UnsafeTapError(RuntimeError): pass

class BaseRoutineStateMachine:
    """Deterministic base; all emulator I/O is injected and imports are inert."""
    def __init__(self,routine_key,*,capture:Callable[[],Image.Image],tap:Callable[[int,int,str],Any],
      swipe:Callable[...,Any],inspect:Callable[[],list[dict]]|None=None,
      press_back:Callable[[float,float],Any]|None=None,logs:Iterable[str]=(),
      failure_dir="logs/failures",scene_key="unknown",freeze_reset=None,ocr=None,
      template_names:Iterable[str]=(),yolo_detector=None,paid_tap_allowlist:Iterable[str]=(),
      stop_event=None,clock=None,sleeper=None,event_callback=None,deadline_context=None):
        self.routine_key=re.sub(r"[^a-zA-Z0-9_-]+","_",str(routine_key)).strip("_") or "routine"
        self.capture,self.tap_callback,self.swipe_callback=capture,tap,swipe
        self.inspect_callback,self.press_back_callback=inspect,press_back
        self.failure_dir=Path(failure_dir); self.scene_key=str(scene_key); self.freeze_reset=freeze_reset
        self.ocr_callback=ocr; self.template_names=tuple(template_names); self.yolo_detector=yolo_detector
        self.paid_tap_allowlist={str(x).casefold().strip() for x in paid_tap_allowlist}
        self.last_frame=None; self._last_frame_at=None; self.logs=deque((str(x) for x in logs),maxlen=15); self.state="ready"; self.step=0
        self.stop_event=stop_event; self._clock=clock or time.monotonic; self._sleep=sleeper or time.sleep
        self.event_callback=event_callback; self.deadline_context=deadline_context

    def log(self,message): self.logs.append(str(message))
    def _emit_event(self,event_type,**kwargs):
        # Structured telemetry is best-effort; never break a routine.
        if self.event_callback is None:return
        try:self.event_callback(event_type,**kwargs)
        except Exception:logging.getLogger(__name__).debug("telemetry event callback failed",exc_info=True)
    def _check_deadline(self,where=""):
        if self.deadline_context is not None:
            self.deadline_context.check(where)
        elif self.stop_event is not None and self.stop_event.is_set():
            raise RuntimeError("Direct execution stopped by operator.")
    def invalidate_frame(self):
        # A tap/swipe/back changed the scene: the held frame may no
        # longer authorize or dimension the next action.
        self._last_frame_at=None

    def _frame(self,fresh=False):
        self._check_deadline("capture")
        # Frame reuse: a <=0.6s frame with no tap since serves repeat
        # reads (dimensions, anchors) without a recapture. Every tap
        # invalidates and waits poll fresh, so reuse never authorizes
        # an action from a pre-tap frame.
        if (not fresh and self.last_frame is not None
                and self._last_frame_at is not None
                and self._clock()-self._last_frame_at<=0.6):
            return self.last_frame
        frame=self.capture()
        if not isinstance(frame,Image.Image): raise TypeError("capture() must return a PIL.Image.Image")
        self.last_frame=frame; self._last_frame_at=self._clock(); return frame

    def _text_regions(self):
        self._frame(fresh=True)
        regions=self.inspect_callback() if self.inspect_callback else []
        text=" ".join(str(r.get("label") or r.get("text") or "") for r in regions or [])
        return text,regions or []

    def wait_until(self,predicate,*,timeout=8.0,description="condition",raise_on_timeout=True):
        """Poll fresh frames until predicate(text,regions); no sleep floor.

        Replaces fixed sleep + single OCR check after navigation taps.
        Capture goes through the injected fast-inspection path, so the
        popup interrupter handles/park popups during the wait.  Timeout
        raises WaitTimeoutError (transient) unless raise_on_timeout is
        False, in which case the freshest (text,regions) is returned.
        """
        from ..wait_for_condition import WaitTimeoutError,wait_for_condition
        started=self._clock()
        try:
            result=wait_for_condition(
                self._text_regions,
                lambda pair: bool(predicate(pair[0],pair[1])),
                timeout=timeout,stop_event=self.stop_event,
                deadline=self.deadline_context,
                clock=self._clock,sleep=self._sleep,description=description)
            self._emit_event("wait",step_name=description,
                duration_ms=max(0,int((self._clock()-started)*1000)),
                detail={"success":True,"polls":result.polls,"timeout_seconds":float(timeout)})
            return result.inspection
        except WaitTimeoutError as exc:
            self.log(f"wait timed out: {description} ({exc.polls} polls)")
            self._emit_event("wait_timeout",step_name=description,
                duration_ms=int(float(timeout)*1000),
                detail={"success":False,"polls":exc.polls,
                        "timeout_seconds":float(timeout),
                        "failure_code":"wait_timeout",
                        "raise_on_timeout":bool(raise_on_timeout)})
            if raise_on_timeout: raise
            return exc.last_inspection or ("",[])

    def wait_for_text(self,terms,*,timeout=8.0,description=None,before_text=None):
        # before_text guards against bottom-nav labels that already
        # contain the term on the pre-tap screen (Mail/Alliance/Bag):
        # the screen must both show the term and have changed.
        wanted=tuple(str(t).casefold() for t in terms)
        before=str(before_text).casefold() if before_text is not None else None
        return self.wait_until(
            lambda text,regions: any(t in text.casefold() for t in wanted)
                and (before is None or text.casefold()!=before),
            timeout=timeout,
            description=description or f"screen text {wanted!r}")

    def wait_for_change(self,before_text,*,timeout=3.0,description="screen change"):
        """Wait for OCR text to differ from before_text; never raises on timeout."""
        before=str(before_text or "").casefold()
        return self.wait_until(
            lambda text,regions: text.casefold()!=before,
            timeout=timeout,description=description,raise_on_timeout=False)

    def resolve_anchor(self,target,*,regions=None,template_names=None,search_region_norm=(0,0,1,1),threshold=.78):
        """YOLO candidate, OpenCV multiscale, OCR+learned anchor, then HSV cues."""
        frame=self._frame()
        if self.yolo_detector is not None:
            try:
                hits=self.yolo_detector.candidates(frame)
                matches=[r for r in hits if target.casefold().replace(" ","_") in str(r.get("label","")).casefold()]
                if matches: return {**max(matches,key=lambda r:float(r.get("confidence",0))),"anchor_tier":0}
            except (RuntimeError,ValueError,ImportError): logging.getLogger(__name__).exception("YOLO HUD detection unavailable")
        for name in tuple(template_names or self.template_names):
            hit=match_template_multiscale(frame,name,search_region_norm=search_region_norm,threshold=threshold)
            if hit: return {**hit.to_target_dict(target),"anchor_tier":1}
        live=regions if regions is not None else (self.inspect_callback() if self.inspect_callback else [])
        if not live and self.ocr_callback: live=self.ocr_callback(frame) or []
        candidate=select_anchor_tier(frame,self.scene_key,target,live or [])
        if candidate: return candidate
        for region in live or []:
            try:
                left,top=int(region.get("left",0)),int(region.get("top",0))
                width,height=int(region.get("width",0)),int(region.get("height",0))
                if width<=0 or height<=0: continue
                box=(left/frame.width,top/frame.height,(left+width)/frame.width,(top+height)/frame.height)
                if region_has_red_badge(frame,box): return {**region,"anchor_tier":3,"detector":"red_badge"}
                if button_is_gold_active(frame,(left,top,left+width,top+height)): return {**region,"anchor_tier":3,"detector":"gold_button"}
            except (TypeError,ValueError,ZeroDivisionError): continue
        return None

    def _guard_target(self,label,*,ocr_text="",paid_whitelisted=False):
        normalized=str(label or "").casefold().strip(); combined=f"{normalized} {ocr_text}".casefold()
        if paid_whitelisted or normalized in self.paid_tap_allowlist: return
        if _PRICE_RE.search(combined): raise UnsafeTapError("Tap blocked: visible currency price detected.")
        if any(term in combined for term in PAID_PASS_BLOCKLIST): raise UnsafeTapError("Tap blocked: paid-pass or monetization surface detected.")

    def tap_normalized(self,x_norm,y_norm,label,*,ocr_text="",paid_whitelisted=False):
        self._check_deadline("tap")
        self._guard_target(label,ocr_text=ocr_text,paid_whitelisted=paid_whitelisted)
        # Dimensions come from the held frame only while it is no
        # older than 0.6s; after expiry or invalidation a fresh
        # capture is required, never stale size.
        frame=(self.last_frame if self.last_frame is not None
               and self._last_frame_at is not None
               and self._clock()-self._last_frame_at<=0.6
               else self._frame())
        x,y=float(x_norm),float(y_norm)
        if not(0<=x<=1 and 0<=y<=1): raise ValueError("Normalized tap coordinates must be within 0..1.")
        result=self.tap_callback(round(x*(frame.width-1)),round(y*(frame.height-1)),str(label))
        self.invalidate_frame()
        self.log(f"tap: {label}"); return result

    def tap_ocr_target(self,terms,*,blocklist=(),y_range=(0.,1.),x_range=(0.,1.),minimum_confidence=65.):
        regions=self.inspect_callback() if self.inspect_callback else []
        wanted=tuple(str(x).casefold() for x in terms); blocked=tuple(str(x).casefold() for x in blocklist)+PAID_PASS_BLOCKLIST
        frame=self.last_frame or self._frame(); candidates=[]
        for region in regions or []:
            label=str(region.get("label") or region.get("text") or "").casefold()
            try:
                x=float(region.get("x_norm",(float(region.get("left",0))+float(region.get("width",0))/2)/frame.width))
                y=float(region.get("y_norm",(float(region.get("top",0))+float(region.get("height",0))/2)/frame.height))
                confidence=float(region.get("confidence") or 0)
            except (TypeError,ValueError,ZeroDivisionError): continue
            if any(term in label for term in wanted) and not any(term in label for term in blocked) and x_range[0]<=x<=x_range[1] and y_range[0]<=y<=y_range[1] and confidence>=minimum_confidence:
                candidates.append((confidence,x,y,label))
        if not candidates:return None
        _,x,y,label=max(candidates); self.tap_normalized(x,y,label,ocr_text=label)
        # Success sentinel: tap callback may return None; callers key
        # OCR-hit vs miss off this return, never the callback value.
        return {"label":label,"x_norm":x,"y_norm":y}

    def swipe_normalized(self,x1,y1,x2,y2,duration_ms=350,label="swipe"):
        self._check_deadline("swipe")
        values=(x1,y1,x2,y2)
        if any(not 0<=float(v)<=1 for v in values): raise ValueError("Normalized swipe coordinates must be within 0..1.")
        frame=self._frame()
        points=tuple(round(float(v)*((frame.width if i%2==0 else frame.height)-1)) for i,v in enumerate(values))
        result=self.swipe_callback(*points,duration_ms=int(duration_ms)); self.invalidate_frame(); self.log(f"swipe: {label}"); return result

    def press_in_game_back_to(self,predicate,max_presses=3):
        if not self.press_back_callback: raise RuntimeError("No in-game back-arrow callback is configured.")
        for _ in range(max(0,min(3,int(max_presses)))):
            self._check_deadline("back")
            if predicate(): return True
            self.press_back_callback(.075,.042); self.invalidate_frame(); self._suppress_static_menu_freeze(); self.log("pressed in-game back arrow")
        return bool(predicate())

    def dismiss_reward_popup(self):
        """Dismiss a reward popup via the global popup policy only.

        Exact Close / Tap-to-continue labels at >=80 confidence; the old
        substring match (including "ok" anywhere in a label) is gone.
        The dismissal is verified by recapture: the popup class must be
        gone afterwards.  Returns False when no safe dismissal exists --
        the caller then fails closed / parks transient, never guesses.
        """
        from ..popup_interrupter import classify_popup, decide_popup
        regions=self.inspect_callback() if self.inspect_callback else []
        frame=self.last_frame
        inspection={"text":" ".join(str(r.get("label") or r.get("text") or "") for r in regions or []),
                    "regions":regions or [],"image":frame,
                    "scene":"modal_dialog"}
        if classify_popup(inspection)=="none":
            return False
        decision=decide_popup(inspection)
        if decision.action!="dismiss" or decision.control is None:
            self.log(f"popup parked: class={decision.popup_class} reason={decision.reason}")
            self._emit_event("popup",step_name=decision.popup_class,
                detail={"action":"park","success":False,"reason":decision.reason})
            return False
        control=decision.control
        try:
            frame=frame or self._frame()
            x=float(control.get("x_norm",(float(control.get("left",0))+float(control.get("width",0))/2)/frame.width))
            y=float(control.get("y_norm",(float(control.get("top",0))+float(control.get("height",0))/2)/frame.height))
        except (TypeError,ValueError,ZeroDivisionError):
            return False
        self.tap_normalized(x,y,decision.control_label)
        self.log(f"popup dismissed: class={decision.popup_class} control={decision.control_label}")
        # Verify by recapture when an inspect path exists.
        try:
            after_frame=self._frame()
            after_regions=self.inspect_callback() if self.inspect_callback else []
            after={"text":" ".join(str(r.get("label") or r.get("text") or "") for r in after_regions or []),
                   "regions":after_regions or [],"image":after_frame,"scene":"unknown"}
            dismissed=classify_popup(after)=="none"
            self._emit_event("popup",step_name=decision.popup_class,
                detail={"action":"dismiss","success":bool(dismissed),
                        "control":decision.control_label})
            return dismissed
        except Exception:
            self._emit_event("popup",step_name=decision.popup_class,
                detail={"action":"dismiss","success":False,
                        "control":decision.control_label})
            return False

    def _suppress_static_menu_freeze(self):
        if self.freeze_reset:self.freeze_reset()

    def confirmed_transition(self,before,target_name,crop_norm=(0.,0.,1.,1.)):
        """Persist a template and learned anchor only after caller confirms the new scene."""
        self._suppress_static_menu_freeze()
        try:
            frame=self._frame()
            path=save_template_crop(frame,target_name,crop_norm)
            x1,y1,x2,y2=crop_norm
            try:
                reinforce_learned_anchor(self.scene_key,target_name,(float(x1)+float(x2))/2,
                                         (float(y1)+float(y2))/2,verified=True)
            except Exception:
                logging.getLogger(__name__).exception("Learned-anchor reinforcement unavailable")
            return path
        except (OSError,ValueError):
            logging.getLogger(__name__).exception("Template auto-crop failed")
            return None

    def save_failure_bundle(self,exc):
        self.failure_dir.mkdir(parents=True,exist_ok=True)
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        png=self.failure_dir/f"{self.routine_key}_{stamp}.png"; meta=self.failure_dir/f"{self.routine_key}_{stamp}.json"
        frame=self.last_frame
        if frame is None:
            try:frame=self._frame()
            except Exception:frame=None
        if frame is not None:frame.save(png,format="PNG")
        payload={"routine":self.routine_key,"timestamp":stamp,"error":repr(exc),
          "traceback":traceback.format_exc(),"last_logs":list(self.logs)[-15:],"screenshot":png.name if png.exists() else None}
        meta.write_text(json.dumps(payload,indent=2),encoding="utf-8")
        return {"json":str(meta),"png":str(png) if png.exists() else ""}

    def run_guarded(self,operation):
        try:self.state="running"; return operation()
        except Exception as exc:self.state="failed"; self.save_failure_bundle(exc); raise
        finally:
            if self.state=="running":self.state="completed"
