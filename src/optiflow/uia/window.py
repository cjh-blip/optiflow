"""Resolve which DIALux window the input layer should drive.

Match by window class, not by process name: ``DIALux.exe`` is a windowless launcher and
the real UI is ``DIALux_x64.exe``; a missing window is ``(0, reason)``, never an exception.
"""

from __future__ import annotations

import ctypes
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

HWND, DWORD, LONG, BOOL = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_int
CLASS_PREFIX = "HwndWrapper[DIALux_x64"
PROCESS_NAMES = frozenset({"dialux_x64.exe"})
GWL_EXSTYLE, WS_EX_TOPMOST, MAX_TEXT, TH32CS_SNAPPROCESS = -20, 0x00000008, 512, 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", DWORD),
                ("cntThreads", DWORD), ("th32ParentProcessID", DWORD),
                ("pcPriClassBase", LONG), ("dwFlags", DWORD), ("szExeFile", ctypes.c_wchar * 260)]


WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, ctypes.c_ssize_t)


@lru_cache(maxsize=1)
def _libs() -> tuple[Any, Any]:
    """Load user32/kernel32 once, with the prototypes these queries need."""
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    u.EnumWindows.argtypes, u.EnumWindows.restype = [WNDENUMPROC, ctypes.c_ssize_t], BOOL
    u.IsWindowVisible.argtypes = [HWND]
    u.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
    u.GetClassNameW.argtypes = [HWND, ctypes.c_wchar_p, ctypes.c_int]
    u.GetWindowTextW.argtypes = [HWND, ctypes.c_wchar_p, ctypes.c_int]
    k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = [DWORD, DWORD], ctypes.c_void_p
    k.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    k.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    return u, k


def _text(getter: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(MAX_TEXT)
    getter(hwnd, buf, MAX_TEXT)
    return buf.value


def _candidates() -> list[tuple[int, str]]:
    """Visible, non-topmost windows of DIALux's main class: (hwnd, title)."""
    user32, _ = _libs()
    found: list[tuple[int, str]] = []

    def _visit(hwnd: int, _lparam: int) -> bool:
        topmost = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST
        if not user32.IsWindowVisible(hwnd) or topmost:
            return True  # invisible, or our own overlay rather than the application
        if _text(user32.GetClassNameW, hwnd).startswith(CLASS_PREFIX):
            found.append((hwnd, _text(user32.GetWindowTextW, hwnd)))
        return True

    user32.EnumWindows(WNDENUMPROC(_visit), 0)
    return found


def _dialux_process_alive() -> bool:
    """True when DIALux_x64.exe runs (toolhelp scan; no pywin32, no shelling out)."""
    _, kernel32 = _libs()
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return False
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        more = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() in PROCESS_NAMES:
                return True
            more = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return False


def find_dialux_hwnd(evo: str | None = None) -> tuple[int, str]:
    """Return ``(hwnd, reason)`` for the DIALux main window; hwnd is 0 unless "found".

    reason: "found" | "no-process" | "no-window" (running, mid-restart) | "no-evo-match" |
    "ambiguous" (2+ candidates -> 0, never picked: driving the wrong document is worse than
    failing).  ``evo`` must appear in the title as a whole file name, boundaries included --
    ``a.evo`` must never match ``data.evo``.
    """
    candidates = _candidates()
    if not candidates:
        return (0, "no-window") if _dialux_process_alive() else (0, "no-process")
    if evo:
        pattern = re.compile(rf"(?<![\w.\-]){re.escape(Path(evo).name.lower())}(?![\w.\-])")
        candidates = [c for c in candidates if pattern.search(c[1].lower())]
        if not candidates:
            return 0, "no-evo-match"
    if len(candidates) > 1:
        return 0, "ambiguous"
    return candidates[0][0], "found"
