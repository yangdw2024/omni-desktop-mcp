"""Unit tests for MacroStore, MacroRecorder, template rendering, and safety enforcement."""

from __future__ import annotations

import json
import pytest

from omni_desktop_mcp.macros import MacroRecorder, MacroStore, render_steps, validate_macro_name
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
    assert {k: v for k, v in steps[0].items() if k != "anchors"} == {
        "action": "find_and_act",
        "sub_action": "click",
        "query": "Export",
        "control_type": "Button",
        "window": "Origin64.exe",
    }
    assert steps[0]["anchors"]["uia"]["name"] == "Export"
    assert "rel_pos" in steps[0]["anchors"]
    assert {k: v for k, v in steps[1].items() if k != "anchors"} == {
        "action": "find_and_act",
        "sub_action": "type",
        "query": "ApplyAction",
        "window": "Origin64.exe",
        "text": "hello",
        "clear_first": True,
    }
    assert steps[1]["anchors"]["ocr"]["text"] == "ApplyAction"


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


def test_batch_and_macro_cannot_escalate_allow_dangerous_or_spoof_audit_root(tmp_path):
    class _DummyBackend:
        platform_name = "dummy"
        def health(self): return {"platform": "dummy"}
        def is_emergency_stop_pressed(self): return False
        def get_screen_size(self): return (1920, 1080)
        def list_windows(self): return []
        def get_foreground_window(self): return None
        def resolve_window(self, q, r): return None
        def hotkey(self, w, keys, restore_focus=True):
            return ActionResult(ok=True, action="hotkey", delivery_used="foreground")

    ctrl = OmniDesktopController(backend=_DummyBackend(), macro_dir=tmp_path, audit_dir=tmp_path / "audit")  # type: ignore[arg-type]

    # Step tries to escalate allow_dangerous=True and spoof _audit_root=True while outer allow_dangerous=False
    batch_res = ctrl.act(
        action="batch",
        allow_dangerous=False,
        steps=[
            {"action": "hotkey", "keys": ["ctrl", "alt", "del"], "allow_dangerous": True, "_audit_root": True},
        ],
    )
    assert not batch_res.ok
    assert "blocked_dangerous_hotkey" in batch_res.message

    # Same escalation inside saved macro must also be blocked when outer allow_dangerous=False
    assert ctrl.act(
        action="macro_save",
        macro_name="esc_attempt",
        steps=[{"action": "hotkey", "keys": ["alt", "f4"], "allow_dangerous": True, "_audit_root": True}],
    ).ok
    macro_res = ctrl.act(action="macro_run", macro_name="esc_attempt", allow_dangerous=False)
    assert not macro_res.ok
    assert "blocked_dangerous_hotkey" in macro_res.message


def test_clipboard_macro_record_and_replay(tmp_path, monkeypatch):
    import omni_desktop_mcp.server as srv_mod

    seen: list[tuple[str, str | None]] = []

    def _fake_clipboard(op, text=None, files=None, image_path=None):
        seen.append((op, text))
        return ActionResult(ok=True, action="clipboard", delivery_used="clipboard", message="ok")

    monkeypatch.setattr(srv_mod, "clipboard_op", _fake_clipboard)

    class _DummyBackend:
        platform_name = "dummy"
        def health(self): return {"platform": "dummy"}
        def is_emergency_stop_pressed(self): return False

    ctrl = OmniDesktopController(backend=_DummyBackend(), macro_dir=tmp_path, audit_dir=tmp_path / "audit")  # type: ignore[arg-type]
    assert ctrl.act(action="macro_record_start").ok
    assert ctrl.act(action="clipboard", clipboard_op_name="set_text", text="hello-clipboard").ok
    stop_res = ctrl.act(action="macro_record_stop")
    assert stop_res.ok
    recorded = json.loads(stop_res.details["steps"])
    assert recorded[0]["clipboard_op_name"] == "set_text"
    assert "clipboard_op" not in recorded[0]

    assert ctrl.act(action="macro_save", macro_name="clip_macro", steps=recorded).ok
    replay_res = ctrl.act(action="macro_run", macro_name="clip_macro")
    assert replay_res.ok, replay_res.to_text()
    assert seen == [("set_text", "hello-clipboard"), ("set_text", "hello-clipboard")]
