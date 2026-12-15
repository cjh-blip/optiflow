"""Regression test for missing pywin32/win32gui in packaged environments."""
from __future__ import annotations

import sys

from src.executor.uia.driver import cancel_file_dialogs


def test_cancel_file_dialogs_skips_when_win32gui_missing(monkeypatch) -> None:
    """When pywin32 is absent, cancel_file_dialogs must return 0 without crashing."""
    monkeypatch.setitem(sys.modules, "win32gui", None)
    assert cancel_file_dialogs() == 0
