"""Shared helpers for launching child processes without flashing Windows consoles."""
from __future__ import annotations

import os
import subprocess
from functools import wraps
from types import SimpleNamespace
from typing import Any


def hidden_subprocess_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return subprocess kwargs with both Windows console-hiding mechanisms enabled."""
    options = dict(kwargs)
    if os.name != "nt":
        return options

    options["creationflags"] = (
        int(options.get("creationflags", 0) or 0)
        | int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    )

    startupinfo = options.get("startupinfo")
    if startupinfo is None:
        factory = getattr(subprocess, "STARTUPINFO", None)
        startupinfo = factory() if factory else SimpleNamespace(dwFlags=0, wShowWindow=0)
    startupinfo.dwFlags = int(getattr(startupinfo, "dwFlags", 0)) | int(
        getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
    )
    startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
    options["startupinfo"] = startupinfo
    return options


def run_hidden(*popenargs: Any, **kwargs: Any) -> subprocess.CompletedProcess:
    """Run a child process using hidden Windows console and startup-window flags."""
    return subprocess.run(*popenargs, **hidden_subprocess_kwargs(kwargs))


def popen_hidden(*popenargs: Any, **kwargs: Any) -> subprocess.Popen:
    """Start a child process using hidden Windows console and startup-window flags."""
    return subprocess.Popen(*popenargs, **hidden_subprocess_kwargs(kwargs))


def _install_windows_popen_hook() -> None:
    """Make every subprocess.Popen caller inherit hidden Windows startup flags."""
    if os.name != "nt":
        return
    current_popen = subprocess.Popen
    if getattr(current_popen, "_monkeybot_hidden_console_hook", False):
        return

    @wraps(current_popen)
    def _popen_without_console(*popenargs: Any, **kwargs: Any) -> subprocess.Popen:
        return current_popen(*popenargs, **hidden_subprocess_kwargs(kwargs))

    _popen_without_console._monkeybot_hidden_console_hook = True  # type: ignore[attr-defined]
    _popen_without_console._monkeybot_original_popen = current_popen  # type: ignore[attr-defined]
    subprocess.Popen = _popen_without_console  # type: ignore[assignment]


_install_windows_popen_hook()
