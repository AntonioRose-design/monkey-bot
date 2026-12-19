"""Read-only discovery and explicit lifecycle control for LDPlayer VMs."""
from __future__ import annotations
import os, shutil, subprocess, time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

@dataclass(frozen=True)
class LDInstanceInfo:
    index: int
    name: str
    top_hwnd: str = ""
    bind_hwnd: str = ""
    is_running: bool = False
    pid: int | None = None
    vbox_pid: int | None = None

def _positive_pid(value):
    try:
        number=int(value); return number if number>0 else None
    except (TypeError,ValueError): return None

def parse_list2(output: str) -> list[LDInstanceInfo]:
    rows=[]
    for line in (output or "").splitlines():
        fields=[part.strip() for part in line.split(",")]
        if len(fields)<5 or not fields[0].isdigit() or not fields[1]: continue
        rows.append(LDInstanceInfo(index=int(fields[0]),name=fields[1],
            top_hwnd=fields[2] if len(fields)>2 else "",
            bind_hwnd=fields[3] if len(fields)>3 else "",
            is_running=fields[4]=="1",
            pid=_positive_pid(fields[5]) if len(fields)>5 else None,
            vbox_pid=_positive_pid(fields[6]) if len(fields)>6 else None))
    return rows

def parse_runninglist(output: str) -> set[str]:
    result=set()
    for line in (output or "").splitlines():
        value=line.strip().strip('"')
        if not value or value.casefold().startswith(("index","name")): continue
        fields=[part.strip().strip('"') for part in value.split(",")]
        result.update(part.casefold() for part in fields if part)
    return result

class LDConsoleSupervisor:
    def __init__(self, console_path: str | Path | None=None, *, runner: Callable= subprocess.run,
                 adb_shell: Callable | None=None, hud_ready: Callable | None=None,
                 sleep: Callable[[float],None]=time.sleep):
        self.console_path=str(console_path or self.discover_console() or "")
        self.runner,self.adb_shell,self.hud_ready,self.sleep=runner,adb_shell,hud_ready,sleep

    @staticmethod
    def discover_console(configured: str | None=None) -> str | None:
        candidates=[configured,os.getenv("LDPLAYER_LDCONSOLE"),shutil.which("ldconsole.exe"),shutil.which("ldconsole")]
        for root in (os.getenv("PROGRAMFILES"),os.getenv("PROGRAMFILES(X86)"),os.getenv("LOCALAPPDATA")):
            if root:
                candidates.extend(str(Path(root)/"LDPlayer"/folder/"ldconsole.exe") for folder in ("LDPlayer9","LDPlayer",""))
        return next((str(Path(p)) for p in candidates if p and Path(p).is_file()),None)

    def _run(self,*args,timeout=20):
        if not self.console_path: raise FileNotFoundError("ldconsole.exe was not discovered; configure LDPLAYER_LDCONSOLE.")
        result=self.runner([self.console_path,*map(str,args)],capture_output=True,text=True,encoding="utf-8",
            errors="replace",timeout=timeout,check=False,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0) if os.name=="nt" else 0)
        if result.returncode: raise RuntimeError((result.stderr or result.stdout or "ldconsole command failed").strip())
        return (result.stdout or "").strip()

    def list_instances(self):
        rows=parse_list2(self._run("list2"))
        try: running=parse_runninglist(self._run("runninglist"))
        except (RuntimeError,subprocess.TimeoutExpired): return rows
        return [LDInstanceInfo(**{**r.__dict__,"is_running":r.is_running or str(r.index) in running or r.name.casefold() in running}) for r in rows]

    def resolve(self,index_or_name):
        for row in self.list_instances():
            if (isinstance(index_or_name,int) and row.index==index_or_name) or row.name.casefold()==str(index_or_name).casefold(): return row
        raise LookupError(f"LDPlayer instance not found: {index_or_name}")

    def launch_instance(self,index_or_name):
        row=self.resolve(index_or_name); return self._run("launch","--index",str(row.index))

    def quit_instance(self,index_or_name):
        row=self.resolve(index_or_name); return self._run("quit","--index",str(row.index))

    def reboot_instance(self,index_or_name,boot_timeout_s=60):
        row=self.resolve(index_or_name)
        self._run("quit","--index",str(row.index)); self.sleep(1)
        self._run("launch","--index",str(row.index))
        deadline=time.monotonic()+max(1,int(boot_timeout_s))
        while time.monotonic()<deadline:
            current=self.resolve(row.index)
            booted=bool(self.adb_shell and self.adb_shell(current,"getprop sys.boot_completed").strip()=="1")
            hud=bool(self.hud_ready and self.hud_ready(current))
            if current.is_running and booted and hud: return current
            self.sleep(2)
        raise TimeoutError(f"LDPlayer {row.name} did not finish Android boot and nest HUD readiness.")

    def arrange_windows(self): return self._run("sortWnd")

    def recover_after_failures(self,index_or_name,*,consecutive_failures,threshold=3,boot_timeout_s=90,resume_queue=None):
        if int(consecutive_failures)<max(1,int(threshold)): return None
        recovered=self.reboot_instance(index_or_name,boot_timeout_s=boot_timeout_s)
        if resume_queue: resume_queue(recovered)
        return recovered
