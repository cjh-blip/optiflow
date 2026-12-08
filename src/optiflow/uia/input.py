"""Dependency-free Win32 input layer: foreground ``SendInput`` + background ``PostMessage``.

Why two mechanisms
------------------
* **Foreground** (``SendInput``) injects through the system input queue: the target must
  be focused, and it fights with the human.  Kept for what only the real queue can do --
  moving the physical cursor, releasing keys left logically "down".
* **Background** (``PostMessage``) drops a message straight into the target window's
  queue: nothing gets focused, nothing is stolen, several windows can be driven at once.
  A window which does not consider itself active ignores synthetic input, which is why
  every background click posts ``WM_ACTIVATE`` (``WA_ACTIVE``) first -- skip it and the
  click is a silent no-op: no error, no click.

Two holes, not one
------------------
``release_all()`` injects real releases from ``GetAsyncKeyState`` -- the OS input table.
A ``PostMessage`` click never touches that table: its down and up live only in the
target window's queue.  A click() killed between its posted down and up is therefore
invisible to release_all and needs ``cancel_posted_click()``, which posts the matching
up into the same hwnd.  KEY ``lParam``: 1 | scan << 16 | 1<<24 (extended) |
(1<<30|1<<31) on key-up; MOUSE ``lParam``: (y << 16) | x, client coordinates.

Provenance
----------
This is an independent reimplementation of a documented Win32 pattern -- scan code in
bits 16-23, the extended-key bit, the key-up bits 30/31, and posting ``WM_ACTIVATE``
before synthetic input -- written from the public Microsoft Win32 API reference
(message numbers, flag values, lParam layout), not copied from any GPL project.  Only
``ctypes`` and ``time`` are imported: no pywin32, no pyautogui, no third-party package.

Platform rules
--------------
Importing this module and constructing ``Win32Input(hwnd)`` never touch Win32, so both
work on Linux/macOS and on Windows with no target window.  Only the actual PostMessage /
SendInput calls need ``user32``; those wrappers are lazily loaded, replaceable globals.
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from time import sleep
from typing import Any, Final

# ---------------------------------------------------------------------------
# Message and flag constants (winuser.h values)
# ---------------------------------------------------------------------------

WM_ACTIVATE: Final = 0x0006
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONUP, WM_XBUTTONUP = 0x0207, 0x020C

WA_ACTIVE, MK_LBUTTON, MK_RBUTTON = 1, 0x0001, 0x0002

MAPVK_VK_TO_VSC, MAPVK_VK_TO_CHAR = 0, 2

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x0001, 0x8000, 0x4000
# down/up pairs: 0x02/0x04 left, 0x08/0x10 right, 0x20/0x40 middle, 0x80/0x100 x-button.
MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP = 0x0004, 0x0010
MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_XUP = 0x0040, 0x0100
XBUTTON1, XBUTTON2 = 0x0001, 0x0002

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

# Virtual-key codes that live on the "extended" scan-code prefix (0xE0) of a PC
# keyboard.  This explicit set is the primary and only source of truth for
# is_extended(); there is no heuristic fallback.
_EXTENDED_VKS: Final[frozenset[int]] = frozenset(
    {
        # VK_RMENU, VK_RCONTROL, VK_INSERT, VK_DELETE, VK_HOME, VK_END, VK_PRIOR, VK_NEXT
        0xA5, 0xA3, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22,
        # VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN, VK_NUMLOCK, VK_DIVIDE, VK_SNAPSHOT, VK_APPS
        0x25, 0x27, 0x26, 0x28, 0x90, 0x6F, 0x2C, 0x5D,
        # VK_LWIN, VK_RWIN, VK_MEDIA_NEXT_TRACK, _PREV_TRACK, _STOP, _PLAY_PAUSE
        0x5B, 0x5C, 0xB0, 0xB1, 0xB2, 0xB3,
        # VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP
        0xAD, 0xAE, 0xAF,
        # VK_BROWSER_BACK, _FORWARD, _REFRESH, _STOP, _SEARCH, _FAVORITES, _HOME
        0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xAB, 0xAC,
    }
)

# Mouse buttons, as (virtual-key, release flag, mouseData): released by release_all()
# only when GetAsyncKeyState reports them held down.  VK_CANCEL (0x03) is Ctrl+Break.
_MOUSE_UPS: Final[tuple[tuple[int, int, int], ...]] = (
    (0x01, MOUSEEVENTF_LEFTUP, 0), (0x02, MOUSEEVENTF_RIGHTUP, 0),  # VK_LBUTTON/RBUTTON
    (0x04, MOUSEEVENTF_MIDDLEUP, 0),  # VK_MBUTTON
    (0x05, MOUSEEVENTF_XUP, XBUTTON1), (0x06, MOUSEEVENTF_XUP, XBUTTON2),  # VK_XBUTTON1/2
)

# cancel_posted_click() button-ups as (message, wParam); only WM_XBUTTONUP carries the id.
_POSTED_UPS: Final[dict[str, tuple[int, int]]] = {
    "left": (WM_LBUTTONUP, 0), "right": (WM_RBUTTONUP, 0), "middle": (WM_MBUTTONUP, 0),
    "x1": (WM_XBUTTONUP, XBUTTON1 << 16), "x2": (WM_XBUTTONUP, XBUTTON2 << 16),
}
_BUTTON_ALIASES: Final[dict[str, str]] = {"xbutton1": "x1", "xbutton2": "x2"}


# ---------------------------------------------------------------------------
# Pure helpers -- no ctypes calls except the explicit MapVirtualKeyW lookup when
# scan_code is omitted; pass scan_code yourself and these run on any OS.
# ---------------------------------------------------------------------------


def is_extended(vk: int) -> bool:
    """Return True when ``vk`` carries the 0xE0 extended scan-code prefix.

    The explicit ``_EXTENDED_VKS`` set above is the primary source of truth for this
    predicate; it is deliberately a fixed table and not derived from a scan-code
    guess, so the answer is identical on every machine and every layout.
    """
    return vk in _EXTENDED_VKS


def make_key_lparam(vk: int, key_up: bool, scan_code: int | None = None) -> int:
    """Build the ``lParam`` of a WM_KEYDOWN / WM_KEYUP / WM_CHAR message.

    Layout: 1 (repeat count) | scan << 16 | 1 << 24 (extended) |
    (1 << 30 | 1 << 31) on key up.  ``scan_code=None`` asks the OS for the scan code
    (MapVirtualKeyW, MAPVK_VK_TO_VSC, low byte); passing an explicit scan code keeps
    the function pure, which is what the tests rely on.
    """
    if scan_code is None:
        scan_code = MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFF
    lparam = 1 | ((scan_code & 0xFF) << 16)
    if is_extended(vk):
        lparam |= 1 << 24
    if key_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def make_mouse_lparam(x: int, y: int) -> int:
    """Build the ``lParam`` of a client-area mouse message: ``(y << 16) | x``.

    Both coordinates are masked to 16 bits, so negative values are encoded as the
    matching 16-bit two's-complement pattern (``-10`` -> ``0xFFF6``) and Windows
    decodes them back to the same negative client coordinate.  Nothing is raised and
    nothing is clamped: values outside a 16-bit range simply wrap, exactly like the
    Win32 message itself does.
    """
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


# ---------------------------------------------------------------------------
# ctypes plumbing: INPUT structures with pointer-sized dwExtraInfo so the struct
# is 40 bytes on x64 and 28 bytes on x86 (the cbSize SendInput validates).
# ---------------------------------------------------------------------------

_WORD = ctypes.c_uint16
_DWORD = ctypes.c_uint32
_ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    """Keyboard half of the INPUT union."""

    _fields_ = [("wVk", _WORD), ("wScan", _WORD), ("dwFlags", _DWORD),
                ("time", _DWORD), ("dwExtraInfo", _ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    """Mouse half of the INPUT union."""

    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", _DWORD),
                ("dwFlags", _DWORD), ("time", _DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    # The HARDWAREINPUT arm is omitted on purpose: it is smaller than MOUSEINPUT on
    # both x86 and x64, so it can never decide the union's size.
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    """Win32 ``INPUT``: a type tag plus the union it discriminates."""

    _fields_ = [("type", _DWORD), ("u", _INPUTUNION)]


@lru_cache(maxsize=1)
def _user32() -> Any:
    """Load user32 once.  Only PostMessageW needs prototypes: pointer-sized hwnd."""
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.PostMessageW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
    ]
    dll.PostMessageW.restype = ctypes.c_int
    # No argtypes for SendInput: ctypes then passes a Structure instance by reference
    # on its own, which is the documented INPUT* idiom.  Declaring c_void_p would make
    # ctypes reject the struct and force callers into byref().
    dll.SendInput.restype = ctypes.c_uint
    dll.GetAsyncKeyState.restype = ctypes.c_short
    return dll


# Module-level wrappers.  Everything else in this file calls these global names, so
# tests can replace them with plain functions and no Win32 is involved.


def PostMessage(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    """``user32.PostMessageW`` -- asynchronous, returns non-zero on success."""
    return int(_user32().PostMessageW(hwnd, msg, wparam, lparam))


def SendInput(n_inputs: int, inputs: Any, size: int) -> int:
    """``user32.SendInput`` -- returns how many INPUT structs were injected."""
    return int(_user32().SendInput(n_inputs, inputs, size))


def GetAsyncKeyState(vk: int) -> int:
    """``user32.GetAsyncKeyState`` -- bit 0x8000 is set while ``vk`` is held down."""
    return int(_user32().GetAsyncKeyState(vk))


def MapVirtualKeyW(code: int, map_type: int) -> int:
    """``user32.MapVirtualKeyW`` -- VK <-> scan code / character translation."""
    return int(_user32().MapVirtualKeyW(code, map_type))


def GetSystemMetrics(index: int) -> int:
    """``user32.GetSystemMetrics`` -- virtual desktop geometry for absolute moves."""
    return int(_user32().GetSystemMetrics(index))


# ---------------------------------------------------------------------------
# Internal senders
# ---------------------------------------------------------------------------


def _send_keyboard(vk: int, key_up: bool) -> None:
    """Inject one real keyboard event through SendInput (foreground)."""
    flags = KEYEVENTF_KEYUP if key_up else 0
    if is_extended(vk):
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFF
    inp = INPUT(
        type=INPUT_KEYBOARD,
        u=_INPUTUNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
    )
    SendInput(1, inp, ctypes.sizeof(INPUT))


def _send_mouse_button_up(flags: int, mouse_data: int) -> None:
    """Inject one real button-up event through SendInput (foreground)."""
    mi = MOUSEINPUT(dx=0, dy=0, mouseData=mouse_data, dwFlags=flags, time=0, dwExtraInfo=0)
    inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))
    SendInput(1, inp, ctypes.sizeof(INPUT))


def _send_absolute_move(x: int, y: int) -> None:
    """Inject an absolute cursor move over the whole virtual desktop (foreground)."""
    left = GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = GetSystemMetrics(SM_YVIRTUALSCREEN)
    width = max(GetSystemMetrics(SM_CXVIRTUALSCREEN), 1)
    height = max(GetSystemMetrics(SM_CYVIRTUALSCREEN), 1)
    # MOUSEEVENTF_ABSOLUTE expects a 0..65535 proportion of the screen, not pixels.
    nx = int(round((x - left) * 65535 / max(width - 1, 1)))
    ny = int(round((y - top) * 65535 / max(height - 1, 1)))
    flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    mi = MOUSEINPUT(dx=max(0, min(nx, 65535)), dy=max(0, min(ny, 65535)),
                    mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    SendInput(1, INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi)), ctypes.sizeof(INPUT))


def _vk_to_char(vk: int) -> int:
    """Character code for WM_CHAR's wParam; falls back to the VK if unavailable."""
    try:
        return MapVirtualKeyW(vk, MAPVK_VK_TO_CHAR) & 0xFFFF or vk
    except (OSError, AttributeError):
        return vk


# ---------------------------------------------------------------------------
# Public driver
# ---------------------------------------------------------------------------


class Win32Input:
    """Drive one window: background messages for speed, SendInput for the cursor.

    ``hwnd`` is stored untouched; an invalid or stale handle is not detected here.
    Every method that touches Win32 does so at call time, so construction is always
    safe, including on a machine where the target window never existed.
    """

    def __init__(self, hwnd: int) -> None:
        self.hwnd = hwnd
        self._last_down: dict[str, int] = {}

    # -- background ---------------------------------------------------------

    def activate(self) -> None:
        """Tell the window it is active (WM_ACTIVATE / WA_ACTIVE).

        Background windows routinely drop synthetic input while they believe they are
        inactive, so this has to land before the rest of the messages.
        """
        PostMessage(self.hwnd, WM_ACTIVATE, WA_ACTIVE, 0)

    def key_down(self, vk: int) -> None:
        """Post WM_KEYDOWN for ``vk``."""
        PostMessage(self.hwnd, WM_KEYDOWN, vk, make_key_lparam(vk, key_up=False))

    def key_up(self, vk: int) -> None:
        """Post WM_KEYUP for ``vk`` (bits 30 and 31 set in lParam)."""
        PostMessage(self.hwnd, WM_KEYUP, vk, make_key_lparam(vk, key_up=True))

    def key_press(self, vk: int, hold_ms: int = 0) -> None:
        """Post WM_KEYDOWN, WM_CHAR, WM_KEYUP for a single keystroke.

        WM_CHAR reuses the key-down lParam, as the Win32 reference describes; ``hold_ms``
        is spent between the key going down and the character being emitted.
        """
        lparam_down = make_key_lparam(vk, key_up=False)
        PostMessage(self.hwnd, WM_KEYDOWN, vk, lparam_down)
        if hold_ms > 0:
            sleep(hold_ms / 1000.0)
        PostMessage(self.hwnd, WM_CHAR, _vk_to_char(vk), lparam_down)
        PostMessage(self.hwnd, WM_KEYUP, vk, make_key_lparam(vk, key_up=True))

    def click(self, x: int, y: int, button: str = "left", hold_ms: int = 100) -> None:
        """Background click at client coordinates ``(x, y)``, ``"left"`` or ``"right"``.

        Posts WM_ACTIVATE first, then the button-down / button-up pair, both with the
        lParam from :func:`make_mouse_lparam`; ``hold_ms`` is the pressed duration.  The
        down's lParam is remembered so :meth:`cancel_posted_click` can reuse it.
        """
        if button == "left":
            down_msg, up_msg, down_wparam = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON
        elif button == "right":
            down_msg, up_msg, down_wparam = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
        else:
            raise ValueError(f"click() supports 'left' and 'right', not {button!r}")
        lparam = make_mouse_lparam(x, y)
        self._last_down[button] = lparam
        self.activate()
        PostMessage(self.hwnd, down_msg, down_wparam, lparam)
        if hold_ms > 0:
            sleep(hold_ms / 1000.0)
        PostMessage(self.hwnd, up_msg, 0, lparam)

    def cancel_posted_click(self, button: str = "left") -> bool:
        """Post the matching button-up, closing a half-sent :meth:`click`. Returns success.

        A cancel landing between click()'s button-down and button-up leaves the target's
        window proc holding a press that nothing else clears; the button-up must be posted
        to the same hwnd, reusing the down's lParam (client (0, 0) if this button was never
        clicked).  ``button`` is left / right / middle / x1 / x2.

        True only if PostMessage reported success.  False means the posted click was NOT
        cleared and the caller must surface it: the hwnd is 0/None (window 0 is never
        posted to, no call is made) or the post failed.  click() does not observe its own
        PostMessage results -- a known, deliberate limitation, not fixed here.
        """
        if not self.hwnd:
            return False
        name = _BUTTON_ALIASES.get(button.lower(), button.lower())
        if name not in _POSTED_UPS:
            raise ValueError(f"unsupported mouse button: {button!r}")
        msg, wparam = _POSTED_UPS[name]
        lparam = self._last_down.get(name)
        return bool(
            PostMessage(
                self.hwnd, msg, wparam, make_mouse_lparam(0, 0) if lparam is None else lparam
            )
        )

    # -- foreground ---------------------------------------------------------

    def move(self, x: int, y: int) -> None:
        """Move the real cursor to screen coordinates ``(x, y)`` via SendInput."""
        _send_absolute_move(x, y)

    def release_all(self) -> None:
        """SendInput releases for everything the OS input table reports as held down.

        Cleanup for a crashed or cancelled job: a stuck Shift/Ctrl/W changes the meaning
        of every later keystroke, and a cancel landing between a button-down and its
        button-up leaves a press behind.  Mouse buttons are included -- but only ones
        actually reported down, because an orphan button-up is a real event: WM_RBUTTONUP
        on a focused window makes DefWindowProc raise WM_CONTEXTMENU and pop a menu.

        Boundary: this reads GetAsyncKeyState, i.e. the OS input table, while click() is
        PostMessage-based and never touches that table.  A click() interrupted between
        its posted down and up is therefore invisible here; :meth:`cancel_posted_click`
        is the message that closes that hole.
        """
        for vk, flag, data in _MOUSE_UPS:
            if GetAsyncKeyState(vk) & 0x8000:
                _send_mouse_button_up(flag, data)
        for vk in (0x03, *range(0x07, 0xFF)):  # 0x03 is VK_CANCEL: a key, not a button
            if GetAsyncKeyState(vk) & 0x8000:
                _send_keyboard(vk, key_up=True)
