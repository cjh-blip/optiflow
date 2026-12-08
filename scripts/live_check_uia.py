"""Live end-to-end check for ``optiflow.uia.input``: real user32, real messages, no mocks.

The pytest suite monkeypatches every Win32 wrapper, so it cannot catch a ctypes regression
in the real ``PostMessage`` path.  This closes that gap: it creates its OWN hidden
message-only window, drives it through ``Win32Input``, and reads back what the window
procedure received.  It only ever posts to that window -- nothing is typed into another
app, no focus and no screen coordinate is touched.  Run by hand, never under pytest.
Exit codes: 0 all checks passed, 1 a check failed, 2 window creation failed (Win32 error).
"""

from __future__ import annotations

import ctypes
import time

from optiflow.uia.input import (
    MAPVK_VK_TO_CHAR, MAPVK_VK_TO_VSC, WM_ACTIVATE, WM_CHAR, WM_KEYDOWN, WM_KEYUP,
    WM_LBUTTONDOWN, WM_LBUTTONUP, Win32Input,
)

HWND = HINSTANCE = HANDLE = ctypes.c_void_p
LPCWSTR, ATOM = ctypes.c_wchar_p, ctypes.c_ushort
UINT, DWORD, LONG, WPARAM, LPARAM, LRESULT = (ctypes.c_uint, ctypes.c_uint32, ctypes.c_int32,
                                              ctypes.c_size_t, ctypes.c_ssize_t,
                                              ctypes.c_ssize_t)
HWND_MESSAGE, PM_REMOVE, CLASS = ctypes.c_void_p(-3), 0x0001, "LiveCheckWindowClass"

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]

class MSG(ctypes.Structure):
    _fields_ = [("hwnd", HWND), ("message", UINT), ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", DWORD), ("pt", POINT), ("lPrivate", DWORD)]

class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", HINSTANCE), ("hIcon", HANDLE),
                ("hCursor", HANDLE), ("hbrBackground", HANDLE), ("lpszMenuName", LPCWSTR),
                ("lpszClassName", LPCWSTR)]


user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [DWORD, LPCWSTR, LPCWSTR, DWORD, LONG, LONG, LONG, LONG,
                                   HWND, HANDLE, HINSTANCE, HANDLE]
user32.CreateWindowExW.restype = HWND
user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), HWND, UINT, UINT, UINT]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DestroyWindow.argtypes = [HWND]
kernel32.GetModuleHandleW.restype = HINSTANCE
# What our wndproc received, in arrival order: (message, wParam, lParam).
RECEIVED: list[tuple[int, int, int]] = []
FAILS: list[str] = []


@WNDPROC
def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    RECEIVED.append((msg, wparam, lparam))
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def find(msg_id: int) -> tuple[int, int, int] | None:
    """(position, wParam, lParam) of the first message with this id, or None."""
    return next(((i, wp, lp) for i, (m, wp, lp) in enumerate(RECEIVED) if m == msg_id), None)


def pump(hwnd: int, want: int, timeout_ms: int = 500) -> None:
    """Dispatch our messages until ``want`` DRIVER messages arrived, or the deadline."""
    driver = {WM_ACTIVATE, WM_KEYDOWN, WM_CHAR, WM_KEYUP, WM_LBUTTONDOWN, WM_LBUTTONUP}
    deadline, msg = time.monotonic() + timeout_ms / 1000.0, MSG()
    while True:
        while user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, PM_REMOVE):
            user32.DispatchMessageW(ctypes.byref(msg))
        if sum(m in driver for m, _, _ in RECEIVED) >= want or time.monotonic() >= deadline:
            return
        time.sleep(0.005)


def create_window() -> int:
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW(0, _wndproc, 0, 0, hinst, None, None, None, None, CLASS)
    if not user32.RegisterClassW(ctypes.byref(wc)):
        print(f"FAIL  RegisterClassW, GetLastError={ctypes.get_last_error()}")
        raise SystemExit(2)
    hwnd = user32.CreateWindowExW(0, CLASS, "live_check", 0, 0, 0, 0, 0,
                                  HWND_MESSAGE, None, hinst, None)
    if not hwnd:
        print(f"FAIL  CreateWindowExW, GetLastError={ctypes.get_last_error()}")
        raise SystemExit(2)
    return hwnd


def main() -> int:
    hwnd = create_window()
    print(f"window 0x{hwnd:08X} created (message-only, hidden, ours)")
    RECEIVED.clear()
    driver = Win32Input(hwnd)
    driver.activate()
    driver.key_press(0x41)      # WM_KEYDOWN, WM_CHAR, WM_KEYUP
    driver.click(10, 20)        # WM_ACTIVATE again, then WM_LBUTTONDOWN/UP (100 ms hold)
    pump(hwnd, want=7)
    user32.DestroyWindow(hwnd)

    print("received: " + ", ".join(f"0x{m:04X}(w={wp:#x},l={lp:#x})" for m, wp, lp in RECEIVED))
    scan = user32.MapVirtualKeyW(0x41, MAPVK_VK_TO_VSC) & 0xFF
    char = user32.MapVirtualKeyW(0x41, MAPVK_VK_TO_CHAR) & 0xFFFF or 0x41
    act, down, ch, up = find(WM_ACTIVATE), find(WM_KEYDOWN), find(WM_CHAR), find(WM_KEYUP)
    lb_down, lb_up = find(WM_LBUTTONDOWN), find(WM_LBUTTONUP)
    mouse_lp = (20 << 16) | 10
    expected_down = 1 | (scan << 16)

    checks = [
        ("WM_ACTIVATE arrived with wParam=1", bool(act) and act[1] == 1, f"{act}"),
        ("WM_KEYDOWN arrived", down is not None, "missing"),
        ("WM_CHAR arrived", ch is not None, "missing"),
        ("WM_KEYUP arrived", up is not None, "missing"),
        (f"KEYDOWN lParam == 1|scan<<16 = 0x{expected_down:08X}",
         bool(down) and down[2] == expected_down, f"got 0x{down[2]:08X}" if down else "missing"),
        ("KEYDOWN wParam == VK 0x41", bool(down) and down[1] == 0x41, f"{down}"),
        ("KEYDOWN bits 24/30/31 clear",
         bool(down) and not down[2] & ((1 << 24) | (1 << 30) | (1 << 31)),
         f"got 0x{down[2]:08X}" if down else "missing"),
        ("WM_CHAR reuses the KEYDOWN lParam", bool(down and ch) and ch[2] == down[2],
         f"char={ch} down={down}"),
        (f"WM_CHAR wParam == char lookup (0x{char:02X})", bool(ch) and ch[1] == char, f"{ch}"),
        ("KEYUP lParam == KEYDOWN | bits 30|31",
         bool(down and up) and up[2] == down[2] | (1 << 30) | (1 << 31), f"{up}"),
        ("KEYUP wParam == VK 0x41", bool(up) and up[1] == 0x41, f"{up}"),
        ("order KEYDOWN -> CHAR -> KEYUP", bool(down and ch and up) and down[0] < ch[0] < up[0],
         "wrong order"),
        ("WM_ACTIVATE received before the keys", bool(act and down) and act[0] < down[0],
         "wrong order"),
        (f"LBUTTONDOWN wParam=1 lParam=0x{mouse_lp:08X}",
         bool(lb_down) and lb_down[1] == 1 and lb_down[2] == mouse_lp, f"{lb_down}"),
        ("LBUTTONUP wParam=0, same lParam",
         bool(lb_up) and lb_up[1] == 0 and lb_up[2] == mouse_lp, f"{lb_up}"),
        ("left button DOWN before UP", bool(lb_down and lb_up) and lb_down[0] < lb_up[0],
         "wrong order"),
    ]
    for label, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"   [{detail}]"))
        if not ok:
            FAILS.append(label)

    print(f"\n{len(FAILS)} failed, {len(RECEIVED)} messages received")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
