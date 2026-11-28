"""Real Windows E2E tests: COM FindAllBuildCache, obscured PrintWindow capture, RapidOCR accuracy, find_and_act + observe_after, and macros."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time

import pytest

from omni_desktop_mcp.server import OmniDesktopController


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live E2E test")
def test_windows_v02_full_pipeline(tmp_path):
    """Test COM UIA, PrintWindow background capture, find_and_act + observe_after, RapidOCR exact match, and macro playback."""
    fixture_code = textwrap.dedent(
        """
        import tkinter as tk

        root = tk.Tk()
        root.title("OmniDesktopE2EFixture")
        root.geometry("580x270+180+180")
        root.configure(bg="white")

        status_var = tk.StringVar(value="READY")
        tk.Label(root, text="OmniFixture Header", font=("Microsoft YaHei", 16), bg="white", fg="black").pack(pady=8)
        entry = tk.Entry(root, font=("Microsoft YaHei", 14), width=36)
        entry.pack(pady=10)
        entry.focus_set()

        def on_click():
            status_var.set("CLICKED:" + entry.get())

        btn = tk.Button(root, text="ApplyAction", font=("Microsoft YaHei", 12), command=on_click)
        btn.pack(pady=8)
        tk.Label(root, textvariable=status_var, font=("Microsoft YaHei", 13), bg="white", fg="blue").pack(pady=8)
        root.mainloop()
        """
    )
    tmp = tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w", encoding="utf-8")
    tmp.write(fixture_code)
    tmp.close()

    # Second window placed directly ON TOP of fixture to verify background PrintWindow capture!
    cover_code = textwrap.dedent(
        """
        import tkinter as tk
        root = tk.Tk()
        root.title("OmniCoverWindow")
        root.geometry("620x310+160+160")
        root.configure(bg="black")
        tk.Label(root, text="COVERING EVERYTHING", font=("Arial", 22), bg="black", fg="white").pack(expand=True)
        root.attributes("-topmost", True)
        root.mainloop()
        """
    )
    tmp_cover = tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w", encoding="utf-8")
    tmp_cover.write(cover_code)
    tmp_cover.close()

    proc = subprocess.Popen([sys.executable, tmp.name])
    cover_proc: subprocess.Popen[bytes] | None = None
    ctrl = OmniDesktopController(macro_dir=tmp_path)
    try:
        # 1. Wait for fixture window
        wait_res = ctrl.act(action="wait_for", query="OmniDesktopE2EFixture", timeout_sec=10.0)
        assert wait_res.ok, wait_res.to_text()

        # 2. Verify fast COM UIA inspect runs cleanly
        tree_blocks = ctrl.observe(mode="tree", window="OmniDesktopE2EFixture")
        assert "<<<DESKTOP_SNAPSHOT" in tree_blocks[0].text
        assert ctrl.backend.last_uia_engine == "com_cache_request"  # type: ignore[attr-defined]

        # 3. Verify background PrintWindow capture reads obscured window WITHOUT stealing focus!
        cover_proc = subprocess.Popen([sys.executable, tmp_cover.name])
        assert ctrl.act(action="wait_for", query="OmniCoverWindow", timeout_sec=8.0).ok
        time.sleep(0.25)
        bg_obs = ctrl.observe(mode="ocr", window="OmniDesktopE2EFixture", background_capture=True)
        bg_text = bg_obs[0].text
        assert "capture=printwindow_background" in bg_text, bg_text
        assert "ApplyAction" in bg_text or "OmniFixture" in bg_text, bg_text
        assert "COVERING EVERYTHING" not in bg_text, bg_text

        # Close cover window before foreground interaction test
        cover_proc.terminate()
        cover_proc.wait(timeout=3)
        cover_proc = None
        time.sleep(0.2)

        # 4. Type mixed English + Chinese into the entry
        snap = ctrl.store.latest_for_handle(
            ctrl.backend.resolve_window("OmniDesktopE2EFixture", ctrl.store.resolve_window_ref).handle  # type: ignore[union-attr]
        )
        edit_ref = None
        if snap:
            edit_ref = next((ref for ref, el in snap.elements.items() if el.control_type in {"Edit", "Document"}), None)
        type_res = ctrl.act(
            action="type",
            target=edit_ref,
            window="OmniDesktopE2EFixture",
            text="OmniDesktop 测试 2026",
            clear_first=True,
            delivery="auto",
            restore_focus=True,
        )
        assert type_res.ok, type_res.to_text()

        # 5. One-shot find_and_act + observe_after="ocr": find ApplyAction, click it, AND return OCR in ONE call!
        merged = ctrl.act_and_observe(
            observe_after="ocr",
            settle_ms=300,
            action="find_and_act",
            window="OmniDesktopE2EFixture",
            query="ApplyAction",
            sub_action="click",
            delivery="auto",
            restore_focus=True,
        )
        merged_text = merged[0].text
        assert "[OK]" in merged_text, merged_text
        assert "<<<DESKTOP_SNAPSHOT" in merged_text, merged_text
        merged_compact = "".join(merged_text.split())
        # With RapidOCR installed, expect FULL exact recognition (not degraded CL℃KED!)
        ocr_caps = ctrl.backend.health().get("ocr_engines", {})
        if ocr_caps.get("rapidocr_installed"):
            assert "CLICKED:OmniDesktop测试2026" in merged_compact, merged_text
        else:
            assert "OmniDesktop测试2026" in merged_compact, merged_text

        # 6. Verify parameterized macro save + playback in 1 call!
        save_res = ctrl.act(
            action="macro_save",
            macro_name="fill_and_apply",
            macro_description="Fill entry with payload and click ApplyAction",
            steps=[
                {"action": "type", "window": "OmniDesktopE2EFixture", "text": "{{payload}}", "clear_first": True},
                {"action": "find_and_act", "window": "OmniDesktopE2EFixture", "query": "ApplyAction", "sub_action": "click"},
            ],
        )
        assert save_res.ok, save_res.to_text()

        # Focus entry first so macro type lands in entry
        ctrl.act(action="click", target=edit_ref, window="OmniDesktopE2EFixture", restore_focus=False)
        macro_out = ctrl.act_and_observe(
            observe_after="ocr",
            settle_ms=300,
            action="macro_run",
            macro_name="fill_and_apply",
            vars={"payload": "MacroOK 888"},
        )
        macro_compact = "".join(macro_out[0].text.split())
        assert "[OK] action=macro_run" in macro_out[0].text, macro_out[0].text
        assert "MacroOK888" in macro_compact, macro_out[0].text

        # 7. Screenshot returns valid ImageContent <= 1920x1080
        shot_blocks = ctrl.observe(mode="screenshot", window="OmniDesktopE2EFixture")
        assert len(shot_blocks) == 2 and shot_blocks[1].type == "image" and len(shot_blocks[1].data) > 500

        # 8. Safety guard still blocks dangerous hotkey
        blk = ctrl.act(action="hotkey", keys=["ctrl", "alt", "del"])
        assert not blk.ok and blk.error_code == "blocked_dangerous_hotkey"
    finally:
        for p in (cover_proc, proc):
            if p is not None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except Exception:
                    p.kill()
        for path in (tmp.name, tmp_cover.name):
            try:
                os.unlink(path)
            except OSError:
                pass
