"""Real Windows E2E test using a temporary Tkinter test window (clean, deterministic, zero orphan apps)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import textwrap
import time
import os

import pytest

from omni_desktop_mcp.server import OmniDesktopController


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live E2E test")
def test_windows_live_uia_ocr_type_and_screenshot():
    """Launch a clean temporary Win32/Tk window with Entry + Button, test UIA, OCR, typing, click, screenshot."""
    fixture_code = textwrap.dedent(
        """
        import tkinter as tk

        root = tk.Tk()
        root.title("OmniDesktopE2EFixture")
        root.geometry("560x260+180+180")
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

    proc = subprocess.Popen([sys.executable, tmp.name])
    ctrl = OmniDesktopController()
    try:
        # 1. Wait for fixture window to appear
        wait_res = ctrl.act(action="wait_for", query="OmniDesktopE2EFixture", timeout_sec=10.0)
        assert wait_res.ok, wait_res.to_text()

        # 2. List windows and verify match
        win_blocks = ctrl.observe(mode="windows")
        assert "OmniDesktopE2EFixture" in win_blocks[0].text

        # 3. Inspect UIA tree
        tree_blocks = ctrl.observe(mode="tree", window="OmniDesktopE2EFixture")
        tree_text = tree_blocks[0].text
        assert "<<<DESKTOP_SNAPSHOT" in tree_text

        # 4. Observe with hybrid (UIA + WinRT OCR) and verify OCR finds our label
        hybrid_blocks = ctrl.observe(mode="hybrid", window="OmniDesktopE2EFixture")
        hybrid_text = hybrid_blocks[0].text
        assert "OCR_TEXT" in hybrid_text
        assert "ApplyAction" in hybrid_text or "OmniFixture" in hybrid_text

        # 5. Type mixed English + Chinese into the window (foreground Unicode delivery + restore focus)
        snap = ctrl.store.latest()
        assert snap is not None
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
        time.sleep(0.25)

        # 6. Click ApplyAction via its OCR ref so label updates to "CLICKED:OmniDesktop 测试 2026"
        ocr_blocks = ctrl.observe(mode="ocr", window="OmniDesktopE2EFixture")
        snap_ocr = ctrl.store.latest()
        assert snap_ocr is not None
        apply_ref = next((ref for ref, item in snap_ocr.ocr_items.items() if "ApplyAction" in item.text), None)
        assert apply_ref is not None, ocr_blocks[0].text
        click_res = ctrl.act(
            action="click",
            target=apply_ref,
            snapshot_id=snap_ocr.snapshot_id,
            delivery="auto",
            restore_focus=True,
        )
        assert click_res.ok, click_res.to_text()
        time.sleep(0.25)

        # 7. Verify typed Chinese+English text & click effect via WinRT OCR!
        ocr_after = ctrl.observe(mode="ocr", window="OmniDesktopE2EFixture")
        ocr_compact = "".join(ocr_after[0].text.split())
        assert "READY" not in ocr_compact, ocr_after[0].text
        assert "OmniDesktop测试2026" in ocr_compact, ocr_after[0].text
        assert "KED:OmniDesktop测试2026" in ocr_compact, ocr_after[0].text

        # 8. Verify screenshot returns valid ImageContent <= 1920x1080
        shot_blocks = ctrl.observe(mode="screenshot", window="OmniDesktopE2EFixture")
        assert len(shot_blocks) == 2
        assert shot_blocks[1].type == "image"
        assert len(shot_blocks[1].data) > 500

        # 9. Verify safety guard blocks dangerous hotkey
        blk = ctrl.act(action="hotkey", keys=["ctrl", "alt", "del"])
        assert not blk.ok and blk.error_code == "blocked_dangerous_hotkey"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
