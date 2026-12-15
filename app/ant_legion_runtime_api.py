"""Authenticated API adapter for the independent Ant Legion Monkey Emulator CLI."""
import json,os,shutil,subprocess
from fastapi import APIRouter,HTTPException
router=APIRouter()
def _cli():
    candidate=os.environ.get("MONKEY_EMU_CLI","").strip() or shutil.which("monkey-emu")
    if not candidate: raise HTTPException(503,"Install the Ant Legion Monkey Emulator CLI on this host first.")
    return candidate
def _run(*args,timeout=180):
    try:
        result=subprocess.run([_cli(),*map(str,args)],capture_output=True,text=True,timeout=timeout,check=False)
    except subprocess.TimeoutExpired as exc: raise HTTPException(504,"Monkey Emulator operation timed out.") from exc
    except OSError as exc: raise HTTPException(503,"Monkey Emulator CLI could not be started.") from exc
    try: payload=json.loads(result.stdout or "{}")
    except ValueError: payload={"error":"CLI returned invalid JSON"}
    if result.returncode: raise HTTPException(409,str(payload.get("error") or result.stderr or "Runtime operation failed")[:400])
    return payload
@router.get("/api/monkey-emulator/status")
def status():
    try: data=_run("status",timeout=15)
    except HTTPException as exc:
        if exc.status_code==503:return {"provider":"MonkeyEmu","runtime_status":"CLI unavailable","runtime_verified":False,"instance_controls_enabled":False,"browser_bridge_ready":False,"message":exc.detail}
        raise
    # A verified host image enables profile lifecycle calls, not a claim that
    # Android boot, Ant Legion install, or browser authentication has passed.
    data["runtime_verified"]=bool(data.get("guest_boot_verified") and data.get("ant_legion_package_verified"))
    data["instance_controls_enabled"]=bool(data.get("qemu") and data.get("qemu_img") and data.get("base_image_verified"))
    data["browser_bridge_ready"]=False
    data["message"]="Browser Bridge stays disabled until an authenticated, origin-bound local-agent session is established."
    return data
@router.post("/api/monkey-emulator/create")
def create(payload:dict):
    name=str(payload.get("name") or "").strip()
    if not name: raise HTTPException(422,"Instance name is required")
    port=payload.get("adb_port",5555)
    if type(port) is not int or not 1024<=port<=65535: raise HTTPException(422,"ADB port must be 1024–65535")
    caps=status()
    if not caps.get("instance_controls_enabled"): raise HTTPException(503,"Verified QEMU, qemu-img and Ant Legion base image are required.")
    return _run("create",name,"--adb-port",port)
@router.post("/api/monkey-emulator/clone")
def clone(payload:dict):
    source=str(payload.get("instance_id") or "").strip();name=str(payload.get("name") or "").strip()
    if not source or not name: raise HTTPException(422,"Source instance ID and clone name are required")
    port=payload.get("adb_port",5556)
    if type(port) is not int or not 1024<=port<=65535: raise HTTPException(422,"ADB port must be 1024–65535")
    if not status().get("instance_controls_enabled"): raise HTTPException(503,"Verified Ant Legion base image is required.")
    return _run("clone",source,name,"--adb-port",port)
@router.post("/api/monkey-emulator/start")
def start(payload:dict):
    key=str(payload.get("instance_id") or "").strip()
    if not key: raise HTTPException(422,"Instance ID is required")
    if not status().get("instance_controls_enabled"): raise HTTPException(503,"Verified runtime prerequisites are missing.")
    return _run("start",key)
@router.post("/api/monkey-emulator/stop")
def stop(payload:dict):
    key=str(payload.get("instance_id") or "").strip()
    if not key: raise HTTPException(422,"Instance ID is required")
    return _run("stop",key,timeout=45)
@router.post("/api/monkey-emulator/install-apk")
def install_apk(payload:dict):
    key=str(payload.get("instance_id") or "").strip();apk=str(payload.get("apk_path") or "").strip()
    if not key or not apk: raise HTTPException(422,"Instance ID and host-local APK path are required")
    return _run("install-apk",key,apk,timeout=240)
