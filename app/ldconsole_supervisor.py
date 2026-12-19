"""Read-only discovery and explicit lifecycle control for LDPlayer VMs."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence


@dataclass(frozen=True)
class LDInstanceInfo:
    index: int
    name: str
    top_hwnd: str = ""
    bind_hwnd: str = ""
    is_running: bool = False
    pid: int | None = None
    vbox_pid: int | None = None


def _int_or_none(value: str) -> int | None:
    try:
        number = int(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def parse_list2(output: str) -> list[LDInstanceInfo]:
    rows = []
    for line in (output or "").splitlines():
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 5:
            continue
        index = _int_or_none(fields[0])
        if index is None or not fields[1]:
            continue
        # ldconsole list2: index,name,top HWND,bind HWND,started,pid,vbox pid,...
        rows.append(LDInstanceInfo(
            index=index, name=fields[1], top_hwnd=fields[2] if len(fields)>2 else "",
            bind_hwnd=fields[3] if len(fields)>3 else "",
            is_running=fields[4] == "1",
            pid=_int_or_none(fields[5]) if len(fields)>5 else None,
            vbox_pid=_int_or_none(fields[6]) if len(fields)>6 else None,
        ))
    return rows


def parse_runninglist(output: str) -> set[str]:
    return {line.strip().strip('"').casefold() for line in (output or "").splitlines()
            if line.strip() and not line.strip().casefold().startswith(("index", "name"))}


class LDConsoleSupervisor:
    def __init__(self, console_path: str | Path | None = None, *,
                 runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 adb_shell: Callable[[LDInstanceInfo,str], str] | None = None,
                 hud_ready: Callable[[LDInstanceInfo], bool] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.console_path = str(console_path or self.discover_console() or "")
        self.runner, self.adb_shell, self.hud_ready, self.sleep = runner, adb_shell, hud_ready, sleep

    @staticmethod
    def discover_console(configured: str | None = None) -> str | None:
        candidates = [configured, os.getenv("LDPLAYER_LDCONSOLE"), shutil.which("ldconsole.exe"), shutil.which("ldconsole")]
        roots = [os.getenv("PROGRAMFILES"), os.getenv("PROGRAMFILES(X86)"), os.getenv("LOCALAPPDATA")]
        for root in roots:
            if root:
                candidates.extend(str(Path(root)/"LDPlayer"/folder/"ldconsole.exe") for folder in ("LDPlayer9","LDPlayer",""))
        for item in candidates:
            if item and Path(item).is_file():
                return str(Path(item))
        return None

    def _run(self, *args: str, timeout=20) -> str:
        if not self.console_path:
            raise FileNotFoundError("ldconsole.exe was not discovered; configure LDPLAYER_LDCONSOLE.")
        result = self.runner([self.console_path, *map(str,args)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=timeout, check=False,
                             creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0) if os.name=="nt" else 0)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or "ldconsole command failed").strip())
        return (result.stdout or "").strip()

    def list_instances(self) -> list[LDInstanceInfo]:
        rows = parse_list2(self._run("list2"))
        try:
            running = parse_runninglist(self._run("runninglist"))
        except (RuntimeError, subprocess.TimeoutExpired):
            return rows
        return [LDInstanceInfo(**{**row.__dict__, "is_running": row.is_running or row.name.casefold() in running}) for row in rows]

    def resolve(self, index_or_name: int | str) -> LDInstanceInfo:
        rows = self.list_instances()
        for row in rows:
            if (isinstance(index_or_name,int) and row.index == index_or_name) or row.name.casefold() == str(index_or_name).casefold():
                return row
        raise LookupError(f"LDPlayer instance not found: {index_or_name}")

    def launch_instance(self, index_or_name: int | str) -> str:
        row = self.resolve(index_or_name)
        return self._run("launch", "--index", str(row.index))

    def quit_instance(self, index_or_name: int | str) -> str:
        row = self.resolve(index_or_name)
        return self._run("quit", "--index", str(row.index))

    def reboot_instance(self, index_or_name: int | str, boot_timeout_s=60) -> LDInstanceInfo:
        row = self.resolve(index_or_name)
        self._run("quit", "--index", str(row.index))
        self.sleep(1.0)
        self._run("launch", "--index", str(row.index))
        deadline = time.monotonic() + max(1,int(boot_timeout_s))
        while time.monotonic() < deadline:
            refreshed = self.resolve(row.index)
            booted = bool(self.adb_shell and self.adb_shell(refreshed,"getprop sys.boot_completed").strip() == "1")
            hud = bool(self.hud_ready and self.hud_ready(refreshed))
            if refreshed.is_running and booted and hud:
                return refreshed
            self.sleep(2.0)
        raise TimeoutError(f"LDPlayer {row.name} did not finish Android boot and nest HUD readiness.")

    def arrange_windows(self) -> str:
        return self._run("sortWnd")

    def recover_after_failures(self, index_or_name: int | str, *, consecutive_failures: int,
                               threshold=3, boot_timeout_s=90,
                               resume_queue: Callable[[LDInstanceInfo], None] | None = None) -> LDInstanceInfo | None:
        """Recover only the named VM; queue resumes only after Android + HUD checks pass."""
        if int(consecutive_failures) < max(1,int(threshold)):
            return None
        recovered = self.reboot_instance(index_or_name, boot_timeout_s=boot_timeout_s)
        if resume_queue:
            resume_queue(recovered)
        return recovered
