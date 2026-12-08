"""pytest tests for ``optiflow.uia.input`` -- the frozen Win32 background-input API.

Every Win32 wrapper (``PostMessage`` / ``SendInput`` / ``GetAsyncKeyState`` /
``MapVirtualKeyW``) and the module's ``sleep`` is monkeypatched per test, so this
file runs on any OS and needs no window.  Run from the repo root:
``PYTHONPATH=src python -m pytest tests/test_uia_input.py -v``
"""

from __future__ import annotations

import re

import pytest

import optiflow.uia.input as uia_input
from optiflow.uia.input import (
    Win32Input,
    is_extended,
    make_key_lparam,
    make_mouse_lparam,
)

# Documented Win32 values, redeclared so the asserts do not lean on module names.
WM_ACTIVATE, WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0006, 0x0100, 0x0101, 0x0102
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0205, 0x0001
MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEUP = 0x0004, 0x0010, 0x0040
WA_ACTIVE, VK_LBUTTON, VK_SHIFT, VK_LEFT, VK_A = 1, 0x01, 0x10, 0x25, 0x41
SCAN_LEFT, SCAN_A, SCAN_ENTER, HWND = 0x4B, 0x1E, 0x1C, 0x00012345
_SCANS = {VK_A: SCAN_A, VK_LEFT: SCAN_LEFT, 0x0D: SCAN_ENTER, VK_SHIFT: 0x2A}


def fake_map_virtual_key(code, map_type):
    """Stand-in for ``MapVirtualKeyW``: scan codes, and the VK as its own char."""
    return _SCANS.get(code, 0) if map_type == uia_input.MAPVK_VK_TO_VSC else code


class PostRecorder:
    """Stand-in for the module-level ``PostMessage``, optionally logging order."""

    def __init__(self, events=None):
        self.calls, self.events = [], events

    def __call__(self, hwnd, msg, wparam=0, lparam=0):
        self.calls.append((hwnd, msg, wparam, lparam))
        if self.events is not None:
            self.events.append(("post", msg))
        return 1

    @property
    def messages(self):
        return [call[1] for call in self.calls]


def patched_driver(monkeypatch, posts, events=None):
    """A Win32Input whose every Win32 dependency is a fake."""
    def fake_sleep(seconds):
        if events is not None:
            events.append(("sleep", round(seconds * 1000)))

    monkeypatch.setattr(uia_input, "MapVirtualKeyW", fake_map_virtual_key)
    monkeypatch.setattr(uia_input, "sleep", fake_sleep)
    monkeypatch.setattr(uia_input, "PostMessage", posts)
    return Win32Input(HWND)


def record_send_input(monkeypatch):
    """Capture every INPUT struct handed to the foreground send path."""
    sent = []
    monkeypatch.setattr(
        uia_input, "SendInput", lambda count, inputs, size: sent.append(inputs) or count
    )
    return sent



def patch_key_state(monkeypatch, held):
    """Make GetAsyncKeyState report exactly the vks in ``held`` as down."""
    monkeypatch.setattr(uia_input, "GetAsyncKeyState", lambda vk: -0x8000 if vk in held else 0)
    monkeypatch.setattr(uia_input, "MapVirtualKeyW", fake_map_virtual_key)


# --- 1-2: repeat count, scan-code placement ---------------------------------


@pytest.mark.parametrize("vk", [VK_A, VK_LEFT, 0x20, 0x0D])
@pytest.mark.parametrize("key_up", [False, True])
def test_lparam_repeat_count_is_one(vk, key_up):
    assert make_key_lparam(vk, key_up, 0x39) & 0xFFFF == 1


@pytest.mark.parametrize("scan", [0x00, 0x1E, 0x39, 0x4B, 0xFF])
def test_lparam_scan_code_lands_in_bits_16_to_23(scan):
    lparam = make_key_lparam(VK_A, False, scan)
    assert (lparam >> 16) & 0xFF == scan
    assert lparam >> 24 == 0  # a scan byte must not reach the extended bit


# --- 3-6: extended bit, key-up bits, exact integer --------------------------


def test_extended_bit_follows_is_extended():
    assert is_extended(VK_LEFT) is True
    assert make_key_lparam(VK_LEFT, False, SCAN_LEFT) & (1 << 24) != 0
    assert is_extended(VK_A) is False
    assert make_key_lparam(VK_A, False, SCAN_A) & (1 << 24) == 0


def test_key_up_sets_previous_and_transition_bits():
    down = make_key_lparam(VK_A, False, SCAN_A)
    up = make_key_lparam(VK_A, True, SCAN_A)
    assert down & (1 << 30) == 0 and down & (1 << 31) == 0
    assert up & (1 << 30) != 0 and up & (1 << 31) != 0
    assert up == down | (1 << 30) | (1 << 31)


def test_exact_integer_for_extended_key_up():
    expected = 1 | (SCAN_LEFT << 16) | (1 << 24) | (1 << 30) | (1 << 31)
    assert expected == 0xC14B0001
    assert make_key_lparam(VK_LEFT, True, SCAN_LEFT) == expected


# --- 7: mouse lParam, including the documented negative behaviour -----------


def test_mouse_lparam_packs_x_low_and_y_high():
    assert make_mouse_lparam(100, 200) == ((200 << 16) | 100)
    assert make_mouse_lparam(0, 0) == 0
    assert make_mouse_lparam(0x1234, 0x5678) == ((0x5678 << 16) | 0x1234)


def test_mouse_lparam_negative_values_wrap_to_twos_complement():
    """Docstring: negatives are masked to 16 bits (-10 -> 0xFFF6), nothing raised."""
    lparam = make_mouse_lparam(-10, -20)
    assert lparam & 0xFFFF == 0xFFF6 and (lparam >> 16) & 0xFFFF == 0xFFEC
    assert (lparam & 0xFFFF) - 0x10000 == -10
    assert ((lparam >> 16) & 0xFFFF) - 0x10000 == -20
    assert make_mouse_lparam(70000, 0) == (70000 & 0xFFFF)  # wraps, never raises


# --- 8: click() activates first, then down, sleep, up ----------------------


def test_click_posts_activate_then_down_then_up(monkeypatch):
    events = []
    posts = PostRecorder(events)
    patched_driver(monkeypatch, posts, events).click(300, 400, "left", hold_ms=100)

    point = make_mouse_lparam(300, 400)
    assert posts.calls == [
        (HWND, WM_ACTIVATE, WA_ACTIVE, 0),
        (HWND, WM_LBUTTONDOWN, MK_LBUTTON, point),
        (HWND, WM_LBUTTONUP, 0, point),
    ]
    down_at = events.index(("post", WM_LBUTTONDOWN))
    up_at = events.index(("post", WM_LBUTTONUP))
    sleeps = [i for i, event in enumerate(events) if event[0] == "sleep"]
    assert sleeps and events[sleeps[0]] == ("sleep", 100)
    assert down_at < sleeps[0] < up_at


# --- 9: key_press() posts DOWN, CHAR, UP with a consistent lParam ----------


def test_key_press_posts_down_char_up_in_order(monkeypatch):
    posts = PostRecorder()
    patched_driver(monkeypatch, posts).key_press(VK_A)

    assert posts.messages == [WM_KEYDOWN, WM_CHAR, WM_KEYUP]
    (_, _, down_vk, down_lparam), (_, _, char_code, char_lparam) = posts.calls[:2]
    _, _, up_vk, up_lparam = posts.calls[2]
    assert (down_vk, up_vk) == (VK_A, VK_A)
    assert char_code == VK_A  # whatever MapVirtualKeyW returned; faked here
    assert char_lparam == down_lparam
    assert down_lparam == make_key_lparam(VK_A, False, SCAN_A)
    assert up_lparam == make_key_lparam(VK_A, True, SCAN_A)


def test_release_all_sends_keyup_only_for_held_keyboard_keys(monkeypatch):
    patch_key_state(monkeypatch, {VK_A, VK_SHIFT})
    sent = record_send_input(monkeypatch)

    Win32Input(HWND).release_all()

    injected = [inp for inp in sent if inp.type == uia_input.INPUT_KEYBOARD]
    assert sorted(inp.u.ki.wVk for inp in injected) == sorted([VK_A, VK_SHIFT])
    assert all(inp.u.ki.dwFlags & uia_input.KEYEVENTF_KEYUP for inp in injected)


# --- 10-11: release_all() works on OS state, for keys and mouse buttons ----


def test_release_all_sends_left_up_only_when_left_button_is_held(monkeypatch):
    """(a) left held -> exactly one left-up.  (b) right NOT held -> no orphan right-up,
    which DefWindowProc would turn into WM_CONTEXTMENU on the focused window."""
    patch_key_state(monkeypatch, {VK_LBUTTON})
    sent = record_send_input(monkeypatch)

    Win32Input(HWND).release_all()

    mouse = [inp for inp in sent if inp.type == uia_input.INPUT_MOUSE]
    assert len(mouse) == 1, f"expected one foreground mouse-up, got {len(mouse)}"
    assert mouse[0].u.mi.dwFlags & MOUSEEVENTF_LEFTUP
    assert not any(inp.u.mi.dwFlags & MOUSEEVENTF_RIGHTUP for inp in mouse)
    assert not [inp for inp in sent if inp.type == uia_input.INPUT_KEYBOARD]


def test_mouse_up_flag_constants_match_winuser_h():
    """0x0008 is RIGHTDOWN and 0x0010 is RIGHTUP -- a swapped pair presses, not releases."""
    assert uia_input.MOUSEEVENTF_LEFTUP == 0x0004
    assert uia_input.MOUSEEVENTF_RIGHTUP == 0x0010
    assert uia_input.MOUSEEVENTF_MIDDLEUP == 0x0040


# --- 12: cancel_posted_click() re-posts the UP into the posted queue --------

_POSTED_CLICK_CLAIM = re.compile(
    r"(?<!never )(?<!not )(?<!cannot )(recovers?|clears?|removes?|fixes?)"
    r"\s+(a\s+|the\s+)?(half[- ]?s[ae]nt|cancell?ed|posted)\s+click")


def test_cancel_posted_click_reuses_the_down_lparam(monkeypatch):
    posts = PostRecorder()
    driver = patched_driver(monkeypatch, posts)
    driver.click(100, 200, button="left")
    down_lparam = posts.calls[1][3]
    assert down_lparam == make_mouse_lparam(100, 200)
    del posts.calls[:]

    driver.cancel_posted_click()

    assert posts.calls == [(HWND, WM_LBUTTONUP, 0, down_lparam)]


def test_cancel_posted_click_falls_back_to_origin_before_any_click(monkeypatch):
    posts = PostRecorder()
    patched_driver(monkeypatch, posts).cancel_posted_click()

    assert posts.calls == [(HWND, WM_LBUTTONUP, 0, make_mouse_lparam(0, 0))]


def test_cancel_posted_click_right_button_posts_right_up(monkeypatch):
    posts = PostRecorder()
    driver = patched_driver(monkeypatch, posts)
    driver.click(7, 8, button="right")
    down_lparam = posts.calls[1][3]
    del posts.calls[:]

    driver.cancel_posted_click("right")

    assert posts.calls == [(HWND, WM_RBUTTONUP, 0, down_lparam)]


def test_release_all_does_not_claim_to_clear_a_posted_click():
    """GetAsyncKeyState reads OS state; a posted click never touches it."""
    doc = " ".join((Win32Input.release_all.__doc__ or "").lower().split())
    assert doc, "release_all has no docstring to check"
    assert not _POSTED_CLICK_CLAIM.search(doc), doc


# --- 13: cancel_posted_click() reports whether the posted UP was accepted ---


def test_cancel_posted_click_refuses_a_zero_hwnd_without_posting(monkeypatch):
    posts = PostRecorder()
    driver = patched_driver(monkeypatch, posts)
    driver.hwnd = 0
    assert driver.cancel_posted_click() is False
    assert posts.calls == [], "posted to window 0 instead of refusing"


def test_cancel_posted_click_returns_what_post_message_reported(monkeypatch):
    result, posts = [0], PostRecorder()

    def fake_post(*args):
        posts(*args)
        return result[0]

    monkeypatch.setattr(uia_input, "PostMessage", fake_post)
    assert Win32Input(HWND).cancel_posted_click() is False  # PostMessage reported 0

    ok = PostRecorder()
    monkeypatch.setattr(uia_input, "PostMessage", ok)
    assert Win32Input(HWND).cancel_posted_click() is True
    assert ok.messages == [WM_LBUTTONUP]  # exactly one UP on success



def test_cancel_posted_click_docstring_does_not_claim_click_detects_failure():
    doc = " ".join((Win32Input.cancel_posted_click.__doc__ or "").lower().split())
    assert "click()" in doc, "docstring must name click()'s unobserved result"
    for verb in ("detects", "surfaces", "reports", "checks", "verifies"):
        assert f"click() {verb}" not in doc, doc
