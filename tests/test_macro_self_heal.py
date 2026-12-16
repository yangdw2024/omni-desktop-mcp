"""Tests for v0.7.0 multi-anchor Macro v2 self-healing, breakpoint resume, and Audit-to-Macro compiler."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image

from omni_desktop_mcp.audit import AuditLogger
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.macros import MacroStore, compile_macro_from_audit
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo
from omni_desktop_mcp.server import OmniDesktopController


class _MockHealBackend(DesktopBackend):
    platform_name = "mock"

    def __init__(self, *, uia_elements: list[ElementNode] | None = None, ocr_items: list[OcrItem] | None = None) -> None:
        self._win = WindowInfo(
            ref="w1",
            handle=4001,
            title="DemoApp - Main",
            process_name="demoapp.exe",
            pid=999,
            rect=Rect(100, 100, 800, 600),
            is_foreground=True,
            is_visible=True,
        )
        self._uia_elements = uia_elements if uia_elements is not None else []
        self._ocr_items = ocr_items if ocr_items is not None else []
        self.clicks: list[tuple[int, int]] = []
        self.typed: list[str] = []
        self._frame_color = (20, 30, 40)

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
        return list(self._uia_elements), False, ""

    def capture_image(self, window=None, region=None, background_capture: bool = True):
        img = Image.new("RGB", (800, 600), self._frame_color)
        return img, (100, 100)

    def run_ocr(self, image: Image.Image, origin: tuple[int, int], window_ref: str, lang: str = "auto", engine: str = "auto"):
        return list(self._ocr_items)

    def click(self, window, element, point, button="left", clicks=1, delivery="auto", restore_focus=True):
        if point is not None:
            self.clicks.append(point)
        self._frame_color = (80, 90, 100)
        return ActionResult(ok=True, action="click", delivery_used="background", message=f"Clicked {point}")

    def move_mouse(self, x: int, y: int):
        return ActionResult(ok=True, action="move", delivery_used="foreground", message=f"Moved to ({x},{y})")

    def drag(self, start, end, duration_ms=250):
        return ActionResult(ok=True, action="drag", delivery_used="foreground", message="Dragged")

    def scroll(self, window, element, point, delta=-3, horizontal=False, delivery="auto", restore_focus=True):
        return ActionResult(ok=True, action="scroll", delivery_used="background", message="Scrolled")

    def type_text(self, window, element, text: str, clear_first=False, delivery="auto", restore_focus=True, verify=True):
        self.typed.append(text)
        return ActionResult(ok=True, action="type", delivery_used="background", message=f"Typed {len(text)} chars")

    def press_key(self, window, key: str, restore_focus=True):
        return ActionResult(ok=True, action="press_key", delivery_used="foreground", message=f"Pressed {key}")

    def hotkey(self, window, keys: list[str], restore_focus=True):
        return ActionResult(ok=True, action="hotkey", delivery_used="foreground", message=f"Hotkey {keys}")

    def focus_window(self, window):
        return ActionResult(ok=True, action="window_focus", delivery_used="foreground", message="Focused")

    def set_window_state(self, window, state: str):
        return ActionResult(ok=True, action="window_state", delivery_used="background", message=f"State {state}")

    def launch_app(self, command: str, args=None):
        return ActionResult(ok=True, action="launch_app", delivery_used="background", message=f"Launched {command}")


def _make_controller(tmp_path: Path, backend: DesktopBackend) -> OmniDesktopController:
    ctrl = OmniDesktopController(backend=backend)
    ctrl.macros = MacroStore(directory=tmp_path / "macros")
    ctrl.audit = AuditLogger(directory=tmp_path / "audit")
    return ctrl


def test_find_and_act_self_heals_via_ocr_when_uia_missing(tmp_path: Path) -> None:
    ocr_btn = OcrItem(ref="w1:o1", text="Export Report", rect=Rect(300, 250, 120, 32))
    backend = _MockHealBackend(uia_elements=[], ocr_items=[ocr_btn])
    ctrl = _make_controller(tmp_path, backend)

    res = ctrl.act(
        action="find_and_act",
        window="DemoApp",
        query="Export Report",
        sub_action="click",
        anchors={
            "uia": {"name": "Export Report", "control_type": "Button"},
            "ocr": {"text": "Export Report"},
            "rel_pos": {"rx": 0.45, "ry": 0.28},
        },
    )
    assert res.ok
    assert res.details["matched_via"] == "ocr"
    assert res.details["healed_via"] == "ocr"
    assert backend.clicks == [(360, 266)]


def test_find_and_act_self_heals_via_rel_pos_when_uia_and_ocr_miss(tmp_path: Path) -> None:
    backend = _MockHealBackend(uia_elements=[], ocr_items=[])
    ctrl = _make_controller(tmp_path, backend)

    res = ctrl.act(
        action="find_and_act",
        window="DemoApp",
        query="Renamed Button",
        sub_action="click",
        anchors={
            "uia": {"name": "Old Button", "control_type": "Button"},
            "rel_pos": {"rx": 0.5, "ry": 0.5},
        },
    )
    assert res.ok
    assert res.details["matched_via"] == "rel_pos"
    assert res.details["healed_via"] == "rel_pos"
    # Window rect is (100, 100, 800, 600) -> 50%, 50% = (500, 400)
    assert backend.clicks == [(500, 400)]


def test_macro_run_breakpoint_handoff_and_start_step_resume(tmp_path: Path) -> None:
    el_ok = ElementNode(ref="w1:e1", control_type="Button", name="Step One", rect=Rect(150, 150, 80, 30))
    el_three = ElementNode(ref="w1:e3", control_type="Button", name="Step Three", rect=Rect(250, 150, 80, 30))
    backend = _MockHealBackend(uia_elements=[el_ok, el_three])
    ctrl = _make_controller(tmp_path, backend)

    ctrl.macros.save(
        name="resume_demo",
        steps=[
            {"action": "find_and_act", "window": "DemoApp", "query": "Step One", "sub_action": "click"},
            {"action": "find_and_act", "window": "DemoApp", "query": "Missing Step", "sub_action": "click"},
            {"action": "find_and_act", "window": "DemoApp", "query": "Step Three", "sub_action": "click"},
        ],
    )

    fail_res = ctrl.act(action="macro_run", macro_name="resume_demo")
    assert not fail_res.ok
    bp = fail_res.details.get("breakpoint")
    assert isinstance(bp, dict)
    assert bp["failed_step"] == 1
    assert bp["next_start_step"] == 1
    assert "start_step=1" in bp["resume_hint"]

    # Now resume from step 2 after manually handling step 1
    resume_res = ctrl.act(action="macro_run", macro_name="resume_demo", start_step=2)
    assert resume_res.ok
    assert resume_res.details["start_step"] == 2
    assert len(backend.clicks) == 2


def test_audit_to_macro_compiler_and_orphan_anchor_cleanup(tmp_path: Path, monkeypatch) -> None:
    anchor_dir = tmp_path / "anchors"
    anchor_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OMNI_DESKTOP_ANCHOR_DIR", str(anchor_dir))
    crop_file = anchor_dir / "crop_btn.png"
    crop_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    el_btn = ElementNode(ref="w1:e1", control_type="Button", name="Run Simulation", rect=Rect(200, 200, 100, 30))
    el_inp = ElementNode(ref="w1:e2", control_type="Edit", name="Output Name", rect=Rect(200, 250, 180, 28))
    backend = _MockHealBackend(uia_elements=[el_btn, el_inp])
    ctrl = _make_controller(tmp_path, backend)

    # Perform real actions so AuditLogger captures replay_step automatically (without raw text!)
    r1 = ctrl.act(action="find_and_act", window="DemoApp", query="Run Simulation", sub_action="click")
    r2 = ctrl.act(action="find_and_act", window="DemoApp", query="Output Name", sub_action="type", text="super_secret_val")
    assert r1.ok and r2.ok

    # Verify audit never stored raw secret text
    raw_log = (tmp_path / "audit" / "actions.jsonl").read_text(encoding="utf-8")
    assert "super_secret_val" not in raw_log

    # Compile audit into a parameterized Macro v2
    comp_res = ctrl.act(action="macro_compile", macro_name="compiled_flow", dry_run=False)
    assert comp_res.ok
    doc = ctrl.macros.load("compiled_flow")
    assert len(doc["steps"]) == 2
    assert "input_1" in doc["params"]
    assert doc["steps"][0].get("anchors", {}).get("rel_pos") is not None
    assert doc["steps"][1].get("text") == "{{input_1}}"

    # Verify orphan anchor cleanup when deleting a macro referencing anchor_dir
    ctrl.macros.save(
        name="with_crop",
        steps=[{"action": "find_and_act", "window": "DemoApp", "anchors": {"template_path": str(crop_file)}}],
    )
    assert crop_file.exists()
    assert ctrl.macros.delete("with_crop") is True
    assert not crop_file.exists()


def test_compile_macro_from_audit_deduplicates_and_parameterizes() -> None:
    entries = [
        {"ok": True, "dry_run": False, "replay_step": {"action": "find_and_act", "window": "App", "query": "Open", "sub_action": "click"}},
        {"ok": True, "dry_run": False, "replay_step": {"action": "find_and_act", "window": "App", "query": "Open", "sub_action": "click"}},
        {"ok": True, "dry_run": False, "replay_step": {"action": "type", "window": "App", "has_text_input": True}},
    ]
    steps, params = compile_macro_from_audit(entries, parameterize=True)
    assert len(steps) == 2
    assert params == ["input_1"]
    assert steps[1]["text"] == "{{input_1}}"
    assert "has_text_input" not in steps[1]
    assert json.dumps(steps)
