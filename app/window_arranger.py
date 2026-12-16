"""Arrange visible Monkey Emulator portrait windows using native host tools.

The module never starts or stops guests. It only repositions windows whose native
titles begin with "Monkey Emulator".
"""
from __future__ import annotations

import math
import platform
import re
import shutil
import subprocess
from typing import Any


WINDOW_TITLE_PREFIX = "Monkey Emulator"


def _grid(count: int, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Choose the largest evenly spaced 3:4 portrait tiles that fit the screen."""
    if count <= 0 or width <= 0 or height <= 0:
        return []
    best: tuple[int, int, int, int] | None = None
    max_columns = min(count, max(1, width // 200))
    for columns in range(1, max_columns + 1):
        rows = math.ceil(count / columns)
        available_width = max(1, width // columns)
        available_height = max(1, height // rows)
        cell_width = min(720, available_width, int(available_height * 0.75))
        if cell_width < 160:
            continue
        cell_height = int(round(cell_width / 0.75))
        score = cell_width * cell_height
        candidate = (score, columns, cell_width, cell_height)
        if best is None or candidate >= best:
            best = candidate
    if best is None:
        columns = max_columns
        rows = math.ceil(count / columns)
        cell_width = max(1, min(width // columns, int((height // rows) * 0.75)))
        cell_height = max(1, int(round(cell_width / 0.75)))
    else:
        _, columns, cell_width, cell_height = best
    return [
        ((index % columns) * cell_width, (index // columns) * cell_height, cell_width, cell_height)
        for index in range(count)
    ]

def _arrange_windows() -> dict[str, Any]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    visible: list[tuple[int, str]] = []
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    def collect(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if title.startswith(WINDOW_TITLE_PREFIX):
            visible.append((int(hwnd), title))
        return True

    callback = enum_proc(collect)
    user32.EnumWindows(callback, 0)
    if not visible:
        return {"supported": True, "arranged": 0, "message": "No visible Monkey Emulator portrait windows were found."}

    rect = wintypes.RECT()
    SPI_GETWORKAREA = 0x0030
    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        width, height = rect.right - rect.left, rect.bottom - rect.top
        origin_x, origin_y = rect.left, rect.top
    else:
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        origin_x = origin_y = 0

    placements = _grid(len(visible), int(width), int(height))
    flags = 0x0004 | 0x0010  # SWP_NOZORDER | SWP_NOACTIVATE
    arranged = 0
    for (hwnd, _title), (x, y, w, h) in zip(visible, placements):
        if user32.SetWindowPos(hwnd, None, origin_x + x, origin_y + y, w, h, flags):
            arranged += 1
    failed = len(visible) - arranged
    message = f"Arranged {arranged} Monkey Emulator portrait window(s)."
    if failed:
        message += f" {failed} window(s) could not be repositioned."
    return {"supported": True, "arranged": arranged, "failed": failed, "message": message}


def _parse_desktop_size(output: str) -> tuple[int, int]:
    match = re.search(r"\bDG:\s*(\d+)x(\d+)", output)
    if match:
        return int(match.group(1)), int(match.group(2))
    return 1920, 1080


def _arrange_linux() -> dict[str, Any]:
    wmctrl = shutil.which("wmctrl")
    xdotool = shutil.which("xdotool")
    if wmctrl:
        listing = subprocess.run([wmctrl, "-l"], capture_output=True, text=True, timeout=8, check=False)
        if listing.returncode:
            return {"supported": False, "arranged": 0, "message": "wmctrl could not inspect the current desktop."}
        windows = []
        for line in (listing.stdout or "").splitlines():
            fields = line.split(None, 3)
            if len(fields) == 4 and fields[3].strip().startswith(WINDOW_TITLE_PREFIX):
                windows.append(fields[0])
        if not windows:
            return {"supported": True, "arranged": 0, "message": "No visible Monkey Emulator portrait windows were found."}
        desktop = subprocess.run([wmctrl, "-d"], capture_output=True, text=True, timeout=8, check=False)
        width, height = _parse_desktop_size(desktop.stdout or "")
        placements = _grid(len(windows), width, height)
        failures = []
        for window_id, (x, y, w, h) in zip(windows, placements):
            result = subprocess.run(
                [wmctrl, "-ir", window_id, "-e", f"0,{x},{y},{w},{h}"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            if result.returncode:
                failures.append(window_id)
        arranged = len(windows) - len(failures)
        return {
            "supported": True,
            "arranged": arranged,
            "failed": len(failures),
            "message": f"Arranged {arranged} Monkey Emulator portrait window(s)." if not failures else
                       f"Arranged {arranged} window(s); {len(failures)} could not be repositioned.",
        }

    if xdotool:
        search = subprocess.run(
            [xdotool, "search", "--onlyvisible", "--name", WINDOW_TITLE_PREFIX],
            capture_output=True, text=True, timeout=8, check=False,
        )
        window_ids = [value.strip() for value in (search.stdout or "").splitlines() if value.strip()]
        matching = []
        for window_id in window_ids:
            title = subprocess.run([xdotool, "getwindowname", window_id],
                                   capture_output=True, text=True, timeout=5, check=False)
            if title.returncode == 0 and title.stdout.strip().startswith(WINDOW_TITLE_PREFIX):
                matching.append(window_id)
        if not matching:
            return {"supported": True, "arranged": 0, "message": "No visible Monkey Emulator portrait windows were found."}
        placements = _grid(len(matching), 1920, 1080)
        arranged = 0
        for window_id, (x, y, w, h) in zip(matching, placements):
            moved = subprocess.run([xdotool, "windowmove", window_id, str(x), str(y)],
                                   capture_output=True, text=True, timeout=5, check=False)
            sized = subprocess.run([xdotool, "windowsize", window_id, str(w), str(h)],
                                   capture_output=True, text=True, timeout=5, check=False)
            if moved.returncode == 0 and sized.returncode == 0:
                arranged += 1
        return {"supported": True, "arranged": arranged,
                "message": f"Arranged {arranged} Monkey Emulator portrait window(s)."}

    return {
        "supported": False,
        "arranged": 0,
        "message": "Window arrangement on Linux requires wmctrl or xdotool. Install either host utility, then retry.",
    }


def arrange_windows() -> dict[str, Any]:
    """Arrange only visible Monkey Emulator windows, returning a safe status."""
    host = platform.system()
    if host == "Windows":
        return _arrange_windows()
    if host == "Linux":
        return _arrange_linux()
    return {"supported": False, "arranged": 0, "message": f"Window arrangement is not supported on {host}."}


if __name__ == "__main__":
    import json
    print(json.dumps(arrange_windows(), ensure_ascii=False))
