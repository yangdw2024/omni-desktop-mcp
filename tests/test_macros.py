"""Unit tests for MacroStore, MacroRecorder, template rendering, and safety enforcement."""

from __future__ import annotations

import json
import pytest

from omni_desktop_mcp.macros import MacroRecorder, MacroStore, extract_placeholders, render_steps, validate_macro_name
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo
from omni_desktop_mcp.server import OmniDesktopController


def test_macro_name_validation_blocks_path_traversal():
    assert validate_macro_name("origin_export-01") == "origin_export-01"
    for bad in ("", "../evil", "a/b", "a\\b", "has space", "a.json"):
        with pytest.raises(ValueError, match="invalid_macro_name"):
            validate_macro_name(bad)


def test_macro_store_crud_and_placeholders(tmp_path):
    store = MacroStore(directory=tmp_path)
    steps = [
        {"action": "find_and_act", "window": "Origin", "query": "File Name", "sub_action": "type", "text": "{{output_path}}"},
        {"action": "find_and_act", "window": "Origin", "query": "{{btn_label}}", "sub_action": "click"},
    ]
    doc = store.save("export_fig", steps, description="Export figure")
    assert doc["params"] == ["output_path", "btn_label"]
    assert len(store.list_macros()) == 1

    loaded = store.load("export_fig")
    rendered = render_steps(loaded["steps"], variables={"output_path": "C:/out.png", "btn_label": "OK"})
    assert rendered[0]["text"] == "C:/out.png"
    assert rendered[1]["query"] == "OK"

    with pytest.raises(ValueError, match="missing_macro_params"):
        render_steps(loaded["steps"], variables={"output_path": "C:/out.png"})

    assert store.delete("export_fig") is True
    assert store.delete("export_fig") is False
    assert store.list_macros() == []


def test_recorder_generalizes_refs_to_find_and_act():
    rec = MacroRecorder()
    win = WindowInfo(ref="w1", handle=1, title="Origin 2026", process_name="Origin64.exe", pid=10, rect=Rect(0, 0, 800, 600))
    btn = ElementNode(ref="w1:e5", control_type="Button", name="Export", rect=Rect(10, 10, 80, 30), patterns=["Invoke"])
    ocr_lbl = OcrItem(ref="w1:o2", text="ApplyAction", rect=Rect(20, 40, 90, 20))

    rec.start()
    rec.record_step("click", {}, window=win, element=btn)
    rec.record_step("type", {"text": "hello", "clear_first": True}, window=win, ocr_item=ocr_lbl)
    rec.record_step("macro_save", {})  # ignored
    steps = rec.stop()

    assert len(steps) == 2
    assert steps[0] == {
        "action": "find_and_act",
        "sub_action": "click",
        "query": "Export",
        "control_type": "Button",
        "window": "Origin64.exe",
    }
    assert steps[1] == {
        "action": "find_and_act",
        "sub_action": "type",
        "query": "ApplyAction",
        "window": "Origin64.exe",
        "text": "hello",
        "clear_first": True,
    }


def test_macro_run_dry_run_and_safety_guard(tmp_path):
    class _DummyBackend:
        platform_name = "dummy"
        def health(self): return {"platform": "dummy"}
        def is_emergency_stop_pressed(self): return False
        def get_screen_size(self): return (1920, 1080)
        def get_foreground_window(self): return None
        def resolve_window(self, q, r): return None
        def hotkey(self, w, keys, restore_focus=True):
            return ActionResult(ok=True, action="hotkey", delivery_used="foreground")

    ctrl = OmniDesktopController(backend=_DummyBackend(), macro_dir=tmp_path)  # type: ignore[arg-type]
    save_res = ctrl.act(
        action="macro_save",
        macro_name="danger_test",
        steps=[{"action": "hotkey", "keys": ["ctrl", "alt", "{{k}}"]}],
    )
    assert save_res.ok

    # dry_run expands variables without running
    dry = ctrl.act(action="macro_run", macro_name="danger_test", vars={"k": "del"}, dry_run=True)
    assert dry.ok
    expanded = json.loads(dry.details["rendered_steps"])
    assert expanded[0]["keys"] == ["ctrl", "alt", "del"]

    # real run still hits SafetyGuard!
    real = ctrl.act(action="macro_run", macro_name="danger_test", vars={"k": "del"})
    assert not real.ok
    assert real.error_code == "blocked_dangerous_hotkey"

    # desktop_status(command="macros") lists the saved macro
    status = json.loads(ctrl.status(command="macros"))
    assert status["count"] == 1
    assert status["macros"][0]["name"] == "danger_test"


def test_macro_v2_conditions_retries_and_continue(tmp_path):
    class _FlakyBackend:
        platform_name = "dummy"
        def __init__(self):
            self.clicks = 0
        def health(self): return {"platform": "dummy"}
        def is_emergency_stop_pressed(self): return False
        def get_screen_size(self): return (1920, 1080)
        def list_windows(self): return []
        def get_foreground_window(self): return None
        def resolve_window(self, q, r): return None
        def hotkey(self, w, keys, restore_focus=True):
            self.clicks += 1
            if self.clicks < 2:
                return ActionResult(ok=False, action="hotkey", error_code="transient", message="busy")
            return ActionResult(ok=True, action="hotkey", delivery_used="foreground")

    backend = _FlakyBackend()
    ctrl = OmniDesktopController(backend=backend, macro_dir=tmp_path, audit_dir=tmp_path / "audit")  # type: ignore[arg-type]
    save_res = ctrl.act(
        action="macro_save",
        macro_name="v2_flow",
        steps=[
            # Condition false -> skipped gracefully
            {"action": "hotkey", "keys": ["ctrl", "s"], "condition": {"exists_window": "NoSuchWindowXYZ"}},
            # Fails once then succeeds on retry!
            {"action": "hotkey", "keys": ["ctrl", "s"], "retries": 2, "retry_delay_ms": 50},
            # Fails but on_error='continue' does not abort
            {"action": "window_focus", "window": "MissingWindow", "on_error": "continue"},
        ],
    )
    assert save_res.ok and "v2" in save_res.message

    run_res = ctrl.act(action="macro_run", macro_name="v2_flow")
    assert run_res.ok, run_res.to_text()
    logs = run_res.details["logs"]
    assert "skipped" in logs[0]
    assert "OK" in logs[1] and backend.clicks == 2
    assert "ignored_error:window_not_found" in logs[2]
