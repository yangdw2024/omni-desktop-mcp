"""Unit tests for SafetyGuard: hotkey blocking, protected window checks, and 5s repeat suppression."""

from __future__ import annotations

from omni_desktop_mcp.safety import SafetyGuard


def test_dangerous_hotkeys_blocked_by_default():
    g = SafetyGuard()
    assert g.check_hotkey(["ctrl", "alt", "del"]) is not None
    assert g.check_hotkey(["Win", "L"]) is not None
    assert g.check_hotkey(["shift", "delete"]) is not None
    assert g.check_hotkey(["Alt", "F4"]) is not None
    assert g.check_hotkey(["ctrl", "s"]) is None
    # Explicit override allowed
    assert g.check_hotkey(["Alt", "F4"], allow_dangerous=True) is None


def test_protected_window_close_blocked():
    g = SafetyGuard()
    assert g.check_window_close("DeepSeek Harness.exe", "DeepSeek Harness") is not None
    assert g.check_window_close("explorer.exe", "Program Manager") is not None
    assert g.check_window_close("notepad.exe", "Untitled - Notepad") is None
    assert g.check_window_close("DeepSeek Harness.exe", "DeepSeek Harness", allow_dangerous=True) is None


def test_repeat_suppression_clears_on_observation_change():
    g = SafetyGuard(repeat_window_sec=5.0)
    assert g.check_repeat("click", "w1:e1", "auto", "s1") is None
    # Immediate identical retry on same snapshot should be suppressed
    err = g.check_repeat("click", "w1:e1", "auto", "s1")
    assert err is not None and err.startswith("repeat_suppressed")
    # double_click is never suppressed
    assert g.check_repeat("double_click", "w1:e1", "auto", "s1") is None
    # New observation with UI change clears guard
    g.notify_observation("s2", changed=True)
    assert g.check_repeat("click", "w1:e1", "auto", "s2") is None
