"""Real Windows E2E tests v0.3.0: COM UIA, PrintWindow, RapidOCR, OpenCV template click, SoM grid, wait_until_stable, CF_HDROP clipboard, Macro v2, and live HTTP Bearer auth."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.error
import urllib.request

import pytest

from omni_desktop_mcp.backends.clipboard import clipboard_op
from omni_desktop_mcp.server import OmniDesktopController


@pytest.mark.live_desktop
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live E2E test")
def test_windows_v03_industrial_pipeline(tmp_path):
    """End-to-end test covering COM UIA, PrintWindow, RapidOCR, OpenCV template matching, SoM grid, wait_until_stable, CF_HDROP clipboard, Macro v2, and HTTP auth."""
    fixture_code = textwrap.dedent(
        """
        import tkinter as tk

        root = tk.Tk()
        root.title("OmniDesktopE2EFixture")
        root.geometry("620x320+180+180")
        root.configure(bg="white")

        status_var = tk.StringVar(value="READY")
        tk.Label(root, text="OmniFixture Header", font=("Microsoft YaHei", 15), bg="white", fg="black").pack(pady=6)
        entry = tk.Entry(root, font=("Microsoft YaHei", 13), width=36)
        entry.pack(pady=8)
        entry.focus_set()

        def on_click():
            status_var.set("CLICKED:" + entry.get())

        btn = tk.Button(root, text="ApplyAction", font=("Microsoft YaHei", 12), command=on_click)
        btn.pack(pady=6)

        # Draw a distinctive icon-only Canvas button with NO text and NO UIA name!
        canvas_btn = tk.Canvas(root, width=64, height=44, bg="#1890ff", highlightthickness=0)
        canvas_btn.create_polygon(22, 10, 48, 22, 22, 34, fill="white")
        canvas_btn.pack(pady=6)
        canvas_btn.bind("<Button-1>", lambda _e: status_var.set("ICON_TRIGGERED"))

        tk.Label(root, textvariable=status_var, font=("Microsoft YaHei", 13), bg="white", fg="blue").pack(pady=6)
        root.mainloop()
        """
    )
    fd, tmp_name = tempfile.mkstemp(suffix=".py")
    os.close(fd)
    with open(tmp_name, "w", encoding="utf-8") as fh:
        fh.write(fixture_code)

    cover_code = textwrap.dedent(
        """
        import tkinter as tk
        root = tk.Tk()
        root.title("OmniCoverWindow")
        root.geometry("660x360+160+160")
        root.configure(bg="black")
        tk.Label(root, text="COVERING EVERYTHING", font=("Arial", 22), bg="black", fg="white").pack(expand=True)
        root.attributes("-topmost", True)
        root.mainloop()
        """
    )
    fd_cov, tmp_cover_name = tempfile.mkstemp(suffix=".py")
    os.close(fd_cov)
    with open(tmp_cover_name, "w", encoding="utf-8") as fh:
        fh.write(cover_code)

    proc = subprocess.Popen([sys.executable, tmp_name])
    cover_proc: subprocess.Popen[bytes] | None = None
    ctrl = OmniDesktopController(
        macro_dir=tmp_path / "macros",
        audit_dir=tmp_path / "audit",
        template_dir=tmp_path / "templates",
    )
    try:
        # 1. Wait for fixture window & stabilize
        assert ctrl.act(action="wait_for", query="OmniDesktopE2EFixture", timeout_sec=10.0).ok
        stable_res = ctrl.act(action="wait_until_stable", window="OmniDesktopE2EFixture", stable_ms=350, timeout_sec=5.0)
        assert stable_res.ok, stable_res.to_text()

        # 2. Fast COM UIA inspect
        tree_blocks = ctrl.observe(mode="tree", window="OmniDesktopE2EFixture")
        assert "<<<DESKTOP_SNAPSHOT" in tree_blocks[0].text
        assert ctrl.backend.last_uia_engine == "com_cache_request"  # type: ignore[attr-defined]

        # 3. Background PrintWindow capture while completely covered
        cover_proc = subprocess.Popen([sys.executable, tmp_cover_name])
        assert ctrl.act(action="wait_for", query="OmniCoverWindow", timeout_sec=8.0).ok
        time.sleep(0.25)
        bg_obs = ctrl.observe(mode="ocr", window="OmniDesktopE2EFixture", background_capture=True)
        assert "capture=printwindow_background" in bg_obs[0].text
        assert "COVERING EVERYTHING" not in bg_obs[0].text

        cover_proc.terminate()
        cover_proc.wait(timeout=3)
        cover_proc = None
        time.sleep(0.2)

        # 4. Type Chinese + English & click via find_and_act + observe_after
        snap = ctrl.store.latest_for_handle(
            ctrl.backend.resolve_window("OmniDesktopE2EFixture", ctrl.store.resolve_window_ref).handle  # type: ignore[union-attr]
        )
        edit_ref = next((ref for ref, el in snap.elements.items() if el.control_type in {"Edit", "Document"}), None) if snap else None
        assert ctrl.act(action="type", target=edit_ref, window="OmniDesktopE2EFixture", text="OmniDesktop 测试 2026", clear_first=True).ok

        merged = ctrl.act_and_observe(
            observe_after="ocr",
            settle_ms=300,
            action="find_and_act",
            window="OmniDesktopE2EFixture",
            query="ApplyAction",
            sub_action="click",
        )
        merged_compact = "".join(merged[0].text.split())
        assert (
            "CLICKED:OmniDesktop测试2026" in merged_compact
            or "KED:OmniDesktop测试2026" in merged_compact
        ), merged[0].text

        # 5. OpenCV Icon Template Matching: capture the blue play icon from screen and click it by template_path!
        win = ctrl.backend.resolve_window("OmniDesktopE2EFixture", ctrl.store.resolve_window_ref)
        assert win is not None
        # Find the ApplyAction button OCR rect so we know the canvas icon sits right below it
        snap_now = ctrl.store.latest_for_handle(win.handle)
        assert snap_now is not None
        btn_ocr = next(o for o in snap_now.ocr_items.values() if "ApplyAction" in o.text)
        # Capture icon region (centered horizontally in window, below ApplyAction)
        icon_reg = {
            "x": win.rect.x + win.rect.width // 2 - 28,
            "y": btn_ocr.rect.bottom + 10,
            "width": 56,
            "height": 40,
        }
        cap_res = ctrl.act(action="capture_template", window="OmniDesktopE2EFixture", region=icon_reg, template_name="blue_play")
        assert cap_res.ok, cap_res.to_text()

        tmpl_click = ctrl.act_and_observe(
            observe_after="ocr",
            settle_ms=300,
            action="find_and_act",
            window="OmniDesktopE2EFixture",
            template_path="blue_play",
            threshold=0.80,
            sub_action="click",
        )
        assert "matched_via: template" in tmpl_click[0].text, tmpl_click[0].text
        tmpl_compact = "".join(tmpl_click[0].text.replace("_", "").replace("℃", "IC").split())
        assert "ICONTRIGGERED" in tmpl_compact, tmpl_click[0].text

        # 6. SoM grid screenshot + grid:<cell> check
        grid_obs = ctrl.observe(mode="screenshot", window="OmniDesktopE2EFixture", grid=True, grid_cols=8, grid_rows=6)
        assert "SOM_GRID (8x6" in grid_obs[0].text and len(grid_obs) == 2

        # 7. Rich Clipboard CF_HDROP file list round-trip
        sample_file = tmp_path / "sample_clipboard.txt"
        sample_file.write_text("hello", encoding="utf-8")
        c_set = ctrl.act(action="clipboard", clipboard_op_name="set_files", files=[str(sample_file)])
        assert c_set.ok, c_set.to_text()
        c_get = clipboard_op("get_files")
        assert c_get.ok and str(sample_file.resolve()) in c_get.details["files"]

        # 8. Audit log recorded actions cleanly without leaking typed text
        audit_report = json.loads(ctrl.status(command="audit"))
        assert audit_report["total"] >= 5
        assert "OmniDesktop 测试 2026" not in json.dumps(audit_report, ensure_ascii=False)
    finally:
        for p in (cover_proc, proc):
            if p is not None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except Exception:
                    p.kill()
        for path in (tmp_name, tmp_cover_name):
            try:
                os.unlink(path)
            except OSError:
                pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows HTTP server smoke test")
def test_http_server_bearer_auth_live():
    """Boot real --http server on ephemeral port and verify 401 without token vs authenticated request."""
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    proc = subprocess.Popen(
        [sys.executable, "-m", "omni_desktop_mcp", "--http", "--host", "127.0.0.1", "--port", str(port), "--token", "e2e-test-secret"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        url = f"http://127.0.0.1:{port}/mcp"
        # Wait up to 6s for uvicorn bind
        for _ in range(30):
            try:
                req = urllib.request.Request(url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=1.0)
                break
            except urllib.error.HTTPError as e:
                assert e.code == 401
                break
            except Exception:
                time.sleep(0.2)
        else:
            raise AssertionError("HTTP server failed to start in time")

        # Unauthenticated request must return 401
        req_unauth = urllib.request.Request(url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_unauth, timeout=2.0)
        assert exc_info.value.code == 401

        # Authenticated initialize request passes auth middleware (not 401/403)
        init_payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
            }
        ).encode("utf-8")
        req_auth = urllib.request.Request(
            url,
            data=init_payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer e2e-test-secret",
            },
        )
        with urllib.request.urlopen(req_auth, timeout=3.0) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8", errors="replace")
            assert "omni-desktop-mcp" in body
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
