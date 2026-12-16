"""Tests for v0.7.0 Policy Gate, universal dry_run, verify_after, zero-idle HUD, and CLI commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from omni_desktop_mcp.audit import AuditLogger
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.cli import execute_argv
from omni_desktop_mcp.ghost_cursor import get_hud_enabled, set_hud_enabled
from omni_desktop_mcp.models import ActionResult, ElementNode, Rect, WindowInfo
from omni_desktop_mcp.safety import UserPolicyConfig, save_user_policy
from omni_desktop_mcp.server import OmniDesktopController


class _MockPolicyBackend(DesktopBackend):
    platform_name = "mock"

    def __init__(self, *, process_name: str = "demoapp.exe", elements: list[ElementNode] | None = None) -> None:
        self._win = WindowInfo(
            ref="w1",
            handle=5001,
            title="DemoApp",
            process_name=process_name,
            pid=777,
            rect=Rect(0, 0, 640, 480),
            is_foreground=True,
            is_visible=True,
        )
        self._elements = elements or []
        self.click_count = 0
        self.type_count = 0
        self._color = (10, 10, 10)

    def health(self) -> dict[str, Any]:
        return {"platform": "mock", "ok": True}

    def list_windows(self) -> list[WindowInfo]:
        return [self._win]

    def get_foreground_window(self) -> WindowInfo | None:
        return self._win

    def get_screen_size(self) -> tuple[int, int]:
        return (1920, 1080)

    def is_emergency_stop_pressed(self) -> bool:
        return False

    def resolve_window(self, window, ref_resolver=None) -> WindowInfo | None:
        return self._win

    def inspect_ui_tree(self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 3.0):
        return list(self._elements), False, ""

    def capture_image(self, window=None, region=None, background_capture: bool = True):
        return Image.new("RGB", (640, 480), self._color), (0, 0)

    def run_ocr(self, image, origin, window_ref, lang="auto", engine="auto"):
        return []

    def click(self, window, element, point, button="left", clicks=1, delivery="auto", restore_focus=True):
        self.click_count += 1
        self._color = (220, 40, 40)
        return ActionResult(ok=True, action="click", delivery_used="background", message="Clicked")

    def move_mouse(self, x: int, y: int):
        return ActionResult(ok=True, action="move", delivery_used="foreground", message="Moved")

    def drag(self, start, end, duration_ms=250):
        return ActionResult(ok=True, action="drag", delivery_used="foreground", message="Dragged")

    def scroll(self, window, element, point, delta=-3, horizontal=False, delivery="auto", restore_focus=True):
        return ActionResult(ok=True, action="scroll", delivery_used="background", message="Scrolled")

    def type_text(self, window, element, text: str, clear_first=False, delivery="auto", restore_focus=True, verify=True):
        self.type_count += 1
        self._color = (40, 220, 40)
        return ActionResult(ok=True, action="type", delivery_used="background", message="Typed")

    def press_key(self, window, key: str, restore_focus=True):
        return ActionResult(ok=True, action="press_key", delivery_used="foreground", message="Key")

    def hotkey(self, window, keys: list[str], restore_focus=True):
        return ActionResult(ok=True, action="hotkey", delivery_used="foreground", message="Hotkey")

    def focus_window(self, window):
        return ActionResult(ok=True, action="window_focus", delivery_used="foreground", message="Focused")

    def set_window_state(self, window, state: str):
        return ActionResult(ok=True, action="window_state", delivery_used="background", message="State")

    def launch_app(self, command: str, args=None):
        return ActionResult(ok=True, action="launch_app", delivery_used="background", message="Launched")


def test_policy_gate_blocks_sensitive_button_and_allows_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_POLICY_PATH", str(tmp_path / "policy.json"))
    del_btn = ElementNode(ref="w1:e1", control_type="Button", name="Delete Permanently", rect=Rect(100, 100, 120, 30))
    backend = _MockPolicyBackend(elements=[del_btn])
    ctrl = OmniDesktopController(backend=backend)
    ctrl.audit = AuditLogger(directory=tmp_path / "audit")

    blocked = ctrl.act(action="find_and_act", window="DemoApp", query="Delete Permanently", sub_action="click")
    assert not blocked.ok
    assert blocked.error_code == "blocked_sensitive_target"
    assert backend.click_count == 0

    allowed = ctrl.act(
        action="find_and_act",
        window="DemoApp",
        query="Delete Permanently",
        sub_action="click",
        allow_dangerous=True,
    )
    assert allowed.ok
    assert backend.click_count == 1


def test_policy_gate_custom_process_blocklist_and_confirm_text_input(tmp_path: Path, monkeypatch) -> None:
    pol_path = tmp_path / "policy.json"
    monkeypatch.setenv("OMNI_DESKTOP_POLICY_PATH", str(pol_path))
    save_user_policy(
        UserPolicyConfig(
            blocked_processes=["bankapp.exe"],
            confirm_text_input=True,
        ),
        path=pol_path,
    )

    backend_bank = _MockPolicyBackend(process_name="bankapp.exe")
    ctrl_bank = OmniDesktopController(backend=backend_bank)
    ctrl_bank.audit = AuditLogger(directory=tmp_path / "audit")
    res_proc = ctrl_bank.act(action="click", window="DemoApp", target={"x": 50, "y": 50})
    assert not res_proc.ok
    assert res_proc.error_code == "blocked_policy_process"

    backend_ok = _MockPolicyBackend(process_name="notepad.exe")
    ctrl_ok = OmniDesktopController(backend=backend_ok)
    ctrl_ok.audit = AuditLogger(directory=tmp_path / "audit")
    res_txt = ctrl_ok.act(action="type", window="DemoApp", text="hello")
    assert not res_txt.ok
    assert res_txt.error_code == "blocked_policy_text_input"
    assert backend_ok.type_count == 0


def test_universal_dry_run_sends_zero_os_input_and_verify_after_detects_change(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_POLICY_PATH", str(tmp_path / "policy.json"))
    monkeypatch.setenv("OMNI_DESKTOP_SETTINGS_PATH", str(tmp_path / "settings.json"))
    ok_btn = ElementNode(ref="w1:e1", control_type="Button", name="Save Draft", rect=Rect(100, 100, 100, 30))
    backend = _MockPolicyBackend(elements=[ok_btn])
    ctrl = OmniDesktopController(backend=backend)
    ctrl.audit = AuditLogger(directory=tmp_path / "audit")

    dry = ctrl.act(action="find_and_act", window="DemoApp", query="Save Draft", sub_action="click", dry_run=True)
    assert dry.ok
    assert dry.delivery_used == "dry_run"
    assert dry.details.get("dry_run") is True
    assert backend.click_count == 0

    real = ctrl.act(action="find_and_act", window="DemoApp", query="Save Draft", sub_action="click", verify_after=True)
    assert real.ok
    assert backend.click_count == 1
    assert real.details.get("ui_changed") is True


def test_hud_toggle_and_cli_v07_subcommands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setenv("OMNI_DESKTOP_POLICY_PATH", str(tmp_path / "policy.json"))

    assert get_hud_enabled() is False
    set_hud_enabled(True)
    assert get_hud_enabled() is True

    code, payload = execute_argv(["hud", "off", "--json"])
    assert code == 0
    assert payload["ok"] is True
    assert payload["data"]["hud_overlay"] is False

    code_p, payload_p = execute_argv(["policy", "set", "--confirm-text-input", "true", "--blocked-processes", "evil.exe", "--json"])
    assert code_p == 0
    assert payload_p["data"]["policy"]["confirm_text_input"] is True
    assert payload_p["data"]["policy"]["blocked_processes"] == ["evil.exe"]
