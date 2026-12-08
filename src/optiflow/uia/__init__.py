"""``optiflow.uia`` -- Win32 input layer for driving the DIALux GUI.

Two channels stay separate on purpose:

* ``Win32Input`` posts messages with ``PostMessage`` so a background window is driven
  without stealing focus, and injects with ``SendInput`` only for what the real input
  queue alone can do: absolute cursor moves, and releasing keys that are genuinely held.
* ``optiflow.uia.window.find_dialux_hwnd`` resolves *which* window to drive and returns
  ``(hwnd, reason)``, so a missing window can never be mistaken for "nothing to do".

Inside ``Win32Input``, ``release_all()`` reads OS state while ``cancel_posted_click()``
closes a half-posted click; they fix different holes and a cancel path needs both.

Pure ctypes, no pywin32, no third-party imports.  Importing this package touches no Win32
API, so it imports on any OS.
"""

from optiflow.uia.input import (
    Win32Input,
    is_extended,
    make_key_lparam,
    make_mouse_lparam,
)

__all__ = ["Win32Input", "is_extended", "make_key_lparam", "make_mouse_lparam"]
