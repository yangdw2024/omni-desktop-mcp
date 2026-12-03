"""Unit tests for SafetyGuard: hotkey/command/window blocklists, sliding-window rate limiting, repeat suppression, and emergency stop."""

from __future__ import annotations

import json

from omni_desktop_mcp.models import ActionResult, Rect, WindowInfo
from omni_desktop_mcp.safety import SafetyGuard
from omni_desktop_mcp.server import OmniDesktopController


def test_dangerous_hotkeys_and_keys_blocked_by_default():
    g = SafetyGuard()
    for hk in (
        ["ctrl", "alt", "del"],
        ["Control", "Menu", "Delete"],
        ["ctrl", "alt", "end"],
        ["ctrl", "shift", "esc"],
        ["Win", "L"],
        ["win", "r"],
        ["meta", "x"],
        ["shift", "delete"],
        ["Alt", "F4"],
    ):
        assert g.check_hotkey(hk) is not None, f"expected block for {hk}"
        assert g.check_hotkey(hk, allow_dangerous=True) is None

    assert g.check_hotkey(["ctrl", "s"]) is None
    assert g.check_key("sleep") is not None
    assert g.check_key("power") is not None
    assert g.check_key("enter") is None
    assert g.check_key("sleep", allow_dangerous=True) is None


def test_protected_window_close_and_security_surfaces_blocked():
    g = SafetyGuard()
    for proc, title in (
        ("DeepSeek Harness.exe", "DeepSeek Harness"),
        ("explorer.exe", "Program Manager"),
        ("taskmgr.exe", "Task Manager"),
        ("consent.exe", "User Account Control"),
        ("svchost.exe", "System Host"),
    ):
        assert g.check_window_close(proc, title) is not None
        assert g.check_window_close(proc, title, allow_dangerous=True) is None

    assert g.check_window_close("notepad.exe", "Untitled - Notepad") is None

    # Security / credential surfaces block even click/type interaction
    assert g.check_protected_interaction("consent.exe", "User Account Control") is not None
    assert g.check_protected_interaction("CredentialUIBroker.exe", "Windows Security") is not None
    assert g.check_protected_interaction("LogonUI.exe", "Windows Logon") is not None
    assert g.check_protected_interaction("notepad.exe", "Untitled - Notepad") is None


def test_dangerous_launch_commands_blocked():
    g = SafetyGuard()
    for cmd in ("shutdown", r"C:\Windows\System32\diskpart.exe", "format.com", "regedit"):
        assert g.check_launch_command(cmd) is not None
        assert g.check_launch_command(cmd, allow_dangerous=True) is None
    assert g.check_launch_command("notepad.exe") is None


def test_rate_limit_sliding_window_and_reset():
    g = SafetyGuard(rate_limit_max_actions=3, rate_limit_window_sec=10.0)
    assert g.check_rate_limit("click", now=100.0) is None
    assert g.check_rate_limit("type", now=100.5) is None
    assert g.check_rate_limit("hotkey", now=101.0) is None
    # 4th action inside 10s window is throttled
    err = g.check_rate_limit("click", now=102.0)
    assert err is not None and err.startswith("rate_limited")
    # Passive/meta actions bypass burst counter
    assert g.check_rate_limit("wait_until_stable", now=102.1) is None
    # Advancing past the 10s window permits new actions
    assert g.check_rate_limit("click", now=111.0) is None
    # Explicit reset clears timestamps immediately
    assert g.check_rate_limit("click", now=111.1) is None
    assert g.check_rate_limit("click", now=111.2) is None
    assert g.check_rate_limit("click", now=111.3) is not None
    g.reset()
    assert g.check_rate_limit("click", now=111.4) is None


def test_repeat_suppression_clears_on_observation_change():
    g = SafetyGuard(repeat_window_sec=5.0)
    assert g.check_repeat("click", "w1:e1", "auto", "s1") is None
    err = g.check_repeat("click", "w1:e1", "auto", "s1")
    assert err is not None and err.startswith("repeat_suppressed")
    assert g.check_repeat("double_click", "w1:e1", "auto", "s1") is None
    g.notify_observation("s2", changed=True)
    assert g.check_repeat("click", "w1:e1", "auto", "s2") is None


def test_emergency_stop_aborts_single_batch_and_macro(tmp_path):
    class _AbortingBackend:
        platform_name = "dummy"

        def __init__(self):
            self.abort_now = False
            self.executed: list[str] = []

        def health(self):
            return {"platform": "dummy"}

        def is_emergency_stop_pressed(self):
            return self.abort_now

        def get_screen_size(self):
            return (1920, 1080)

        def list_windows(self):
            return [WindowInfo(ref="w1", handle=101, title="Editor", process_name="editor.exe", pid=1, rect=Rect(0, 0, 800, 600))]

        def get_foreground_window(self):
            return self.list_windows()[0]

        def resolve_window(self, q, r):
            if q and "uac" in str(q).lower():
                return WindowInfo(ref="w2", handle=202, title="User Account Control", process_name="consent.exe", pid=2, rect=Rect(0, 0, 400, 300))
            return self.list_windows()[0]

        def hotkey(self, w, keys, restore_focus=True):
            self.executed.append("+".join(keys))
            if keys == ["ctrl", "a"]:
                # Simulate user holding ESC right after step 0
                self.abort_now = True
            return ActionResult(ok=True, action="hotkey", delivery_used="foreground")

    backend = _AbortingBackend()
    ctrl = OmniDesktopController(backend=backend, macro_dir=tmp_path / "macros", audit_dir=tmp_path / "audit")  # type: ignore[arg-type]

    # Protected OS security surface blocks interaction via controller
    uac_res = ctrl.act(action="hotkey", window="uac", keys=["ctrl", "s"])
    assert not uac_res.ok and uac_res.error_code == "blocked_protected_window"

    # Rate limit triggers cleanly through controller
    ctrl.guard.reset()
    ctrl.guard.rate_limit_max_actions = 2
    assert ctrl.act(action="hotkey", keys=["ctrl", "1"]).ok
    assert ctrl.act(action="hotkey", keys=["ctrl", "2"]).ok
    rl = ctrl.act(action="hotkey", keys=["ctrl", "3"])
    assert not rl.ok and rl.error_code == "rate_limited"
    assert json.loads(ctrl.status(command="reset_guard"))["ok"] is True
    ctrl.guard.rate_limit_max_actions = 30

    # Batch aborts cleanly at step 1 when ESC is pressed after step 0
    backend.executed.clear()
    batch_res = ctrl.act(
        action="batch",
        steps=[
            {"action": "hotkey", "keys": ["ctrl", "a"]},
            {"action": "hotkey", "keys": ["ctrl", "c"]},
        ],
    )
    assert not batch_res.ok and batch_res.error_code == "emergency_stop"
    assert batch_res.details["completed_steps"] == 1
    assert backend.executed == ["ctrl+a"]

    # Immediate single dispatch while ESC held also aborts
    single_res = ctrl.act(action="hotkey", keys=["ctrl", "s"])
    assert not single_res.ok and single_res.error_code == "emergency_stop"

    # Macro run also aborts mid-flight when ESC triggers
    backend.abort_now = False
    backend.executed.clear()
    ctrl.guard.reset()
    assert ctrl.act(
        action="macro_save",
        macro_name="esc_macro",
        steps=[
            {"action": "hotkey", "keys": ["ctrl", "a"]},
            {"action": "hotkey", "keys": ["ctrl", "v"]},
        ],
    ).ok
    macro_res = ctrl.act(action="macro_run", macro_name="esc_macro")
    assert not macro_res.ok and macro_res.error_code == "emergency_stop"
    assert macro_res.details["completed_steps"] == 1
    assert backend.executed == ["ctrl+a"]

    # launch_app is gated by default in MCP mode unless allow_dangerous=True or OMNI_DESKTOP_ALLOW_LAUNCH=1
    backend.abort_now = False
    ctrl.guard.reset()
    launch_res = ctrl.act(action="launch_app", command="notepad.exe", allow_dangerous=False)
    assert not launch_res.ok and launch_res.error_code == "launch_disabled"

    # Password managers are protected interaction surfaces
    assert ctrl.guard.check_protected_interaction("1Password.exe", "1Password") is not None
    assert ctrl.guard.check_protected_interaction("Bitwarden.exe", "Bitwarden") is not None
