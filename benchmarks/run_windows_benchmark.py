"""Reproducible 25-task Windows Desktop Benchmark Suite for Omni-Desktop-MCP.

Measures real execution metrics on Windows 10/11 across 5 categories:
  1. WinForms/UIA controls & incremental UIA tree diff token compression
  2. High-DPI / DPI-unaware scaling & multi-monitor / SoM geometry
  3. Bilingual CN/EN UI & dual-engine OCR latency (RapidOCR vs WinRT + cache)
  4. Obscured background window capture (PrintWindow) & L1 background actions
  5. Failure injection & recovery rate (stale snapshot, retries, conditional/on_error, safety guard)

Usage:
  python benchmarks/run_windows_benchmark.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from omni_desktop_mcp.backends.clipboard import clipboard_op  # noqa: E402
from omni_desktop_mcp.models import ActionResult  # noqa: E402
from omni_desktop_mcp.server import OmniDesktopController  # noqa: E402


WINFORMS_FIXTURE_PS1 = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = "OmniBenchWinForms"
$form.Size = New-Object System.Drawing.Size(760, 520)
$form.StartPosition = "Manual"
$form.Location = New-Object System.Drawing.Point(120, 100)
$form.BackColor = [System.Drawing.Color]::White

$status = New-Object System.Windows.Forms.Label
$status.Name = "StatusLabel"
$status.Text = "STATUS:READY"
$status.Font = New-Object System.Drawing.Font("Microsoft YaHei", 11)
$status.Location = New-Object System.Drawing.Point(20, 15)
$status.Size = New-Object System.Drawing.Size(700, 28)
$form.Controls.Add($status)

$inputBox = New-Object System.Windows.Forms.TextBox
$inputBox.Name = "SampleNameInput"
$inputBox.AccessibleName = "Sample Name Input"
$inputBox.Location = New-Object System.Drawing.Point(20, 52)
$inputBox.Size = New-Object System.Drawing.Size(340, 28)
$form.Controls.Add($inputBox)

$chkExport = New-Object System.Windows.Forms.CheckBox
$chkExport.Text = "Enable Auto Export"
$chkExport.Location = New-Object System.Drawing.Point(380, 54)
$chkExport.Size = New-Object System.Drawing.Size(180, 24)
$form.Controls.Add($chkExport)

$btnApply = New-Object System.Windows.Forms.Button
$btnApply.Text = "Apply Config"
$btnApply.Location = New-Object System.Drawing.Point(575, 50)
$btnApply.Size = New-Object System.Drawing.Size(140, 30)
$btnApply.Add_Click({
    $chkState = if ($chkExport.Checked) { "ON" } else { "OFF" }
    $status.Text = "APPLIED:" + $inputBox.Text + "|EXP=" + $chkState
})
$form.Controls.Add($btnApply)

$btnAnim = New-Object System.Windows.Forms.Button
$btnAnim.Text = "Run Render Job"
$btnAnim.Location = New-Object System.Drawing.Point(575, 90)
$btnAnim.Size = New-Object System.Drawing.Size(140, 30)
$form.Controls.Add($btnAnim)

# Populate 24 realistic controls inside a TabControl to benchmark UIA tree size & diff compression
$tabs = New-Object System.Windows.Forms.TabControl
$tabs.Location = New-Object System.Drawing.Point(20, 95)
$tabs.Size = New-Object System.Drawing.Size(535, 360)

$tab1 = New-Object System.Windows.Forms.TabPage
$tab1.Text = "Parameters"
for ($i = 0; $i -lt 12; $i++) {
    $rowY = 12 + ($i % 6) * 48
    $colX = if ($i -lt 6) { 12 } else { 265 }
    $cb = New-Object System.Windows.Forms.CheckBox
    $cb.Text = "Option_$i"
    $cb.Location = New-Object System.Drawing.Point($colX, $rowY)
    $cb.Size = New-Object System.Drawing.Size(110, 24)
    $tab1.Controls.Add($cb)

    $tb = New-Object System.Windows.Forms.TextBox
    $tb.AccessibleName = "ParamBox_$i"
    $tb.Text = "val_$i"
    $tb.Location = New-Object System.Drawing.Point(($colX + 115), $rowY)
    $tb.Size = New-Object System.Drawing.Size(120, 24)
    $tab1.Controls.Add($tb)
}
$tabs.TabPages.Add($tab1)

$tab2 = New-Object System.Windows.Forms.TabPage
$tab2.Text = "Presets"
$listBox = New-Object System.Windows.Forms.ListBox
$listBox.Location = New-Object System.Drawing.Point(16, 16)
$listBox.Size = New-Object System.Drawing.Size(220, 180)
@("Preset_Fast", "Preset_Publication", "Preset_HighDPI") | ForEach-Object { [void]$listBox.Items.Add($_) }
$tab2.Controls.Add($listBox)
$tabs.TabPages.Add($tab2)
$form.Controls.Add($tabs)

# Animated progress label for wait_until_stable benchmark
$animTicks = 0
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 120
$timer.Add_Tick({
    $script:animTicks++
    $status.Text = "RENDERING_FRAME_" + $script:animTicks
    if ($script:animTicks -ge 4) {
        $timer.Stop()
        $status.Text = "RENDER_COMPLETE"
    }
})
$btnAnim.Add_Click({
    $script:animTicks = 0
    $timer.Start()
})

[void]$form.ShowDialog()
"""


TK_BILINGUAL_FIXTURE = textwrap.dedent(
    """
    import tkinter as tk
    import sys

    x_pos = int(sys.argv[1]) if len(sys.argv) > 1 else 160
    y_pos = int(sys.argv[2]) if len(sys.argv) > 2 else 140

    root = tk.Tk()
    root.title("OmniBenchBilingual")
    root.geometry(f"620x320+{x_pos}+{y_pos}")
    root.configure(bg="white")

    status_var = tk.StringVar(value="READY")
    tk.Label(root, text="实验控制面板 Control Panel", font=("Microsoft YaHei", 15), bg="white", fg="black").pack(pady=6)
    entry = tk.Entry(root, font=("Microsoft YaHei", 13), width=36)
    entry.pack(pady=8)
    entry.focus_set()

    def on_click():
        status_var.set("CLICKED:" + entry.get())

    tk.Button(root, text="确认导出 Apply", font=("Microsoft YaHei", 12), command=on_click).pack(pady=6)

    canvas_btn = tk.Canvas(root, width=64, height=44, bg="#1890ff", highlightthickness=0)
    canvas_btn.create_polygon(22, 10, 48, 22, 22, 34, fill="white")
    canvas_btn.pack(pady=6)
    canvas_btn.bind("<Button-1>", lambda _e: status_var.set("ICON_TRIGGERED"))

    tk.Label(root, textvariable=status_var, font=("Microsoft YaHei", 13), bg="white", fg="blue").pack(pady=6)
    root.mainloop()
    """
)


COVER_FIXTURE = textwrap.dedent(
    """
    import tkinter as tk
    import sys
    x_pos = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    y_pos = int(sys.argv[2]) if len(sys.argv) > 2 else 70
    root = tk.Tk()
    root.title("OmniBenchCover")
    root.geometry(f"840x580+{x_pos}+{y_pos}")
    root.configure(bg="#111827")
    tk.Label(root, text="FOREGROUND COVER WINDOW", font=("Arial", 22), bg="#111827", fg="white").pack(expand=True)
    root.attributes("-topmost", True)
    root.mainloop()
    """
)


def estimate_tokens(text: str) -> int:
    # Conservative token estimate (~3.5 chars/token for compact structured UI trees)
    return max(1, round(len(text) / 3.5))


def get_monitor_rects() -> list[tuple[int, int, int, int]]:
    rects: list[tuple[int, int, int, int]] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM
    )

    def _cb(_hmon, _hdc, lprect, _lparam):
        r = lprect.contents
        rects.append((r.left, r.top, r.right, r.bottom))
        return True

    ctypes.windll.user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    return rects


def run_benchmark() -> dict[str, Any]:
    if sys.platform != "win32":
        raise RuntimeError("Windows benchmark requires Windows 10/11.")

    with tempfile.TemporaryDirectory(prefix="omni_bench_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        ps1_path = tmp_path / "winforms_bench.ps1"
        tk_path = tmp_path / "tk_bench.py"
        cov_path = tmp_path / "cover_bench.py"
        ps1_path.write_text(WINFORMS_FIXTURE_PS1, encoding="utf-8-sig")
        tk_path.write_text(TK_BILINGUAL_FIXTURE, encoding="utf-8")
        cov_path.write_text(COVER_FIXTURE, encoding="utf-8")

        ctrl = OmniDesktopController(
            macro_dir=tmp_path / "macros",
            audit_dir=tmp_path / "audit",
            template_dir=tmp_path / "templates",
        )
        ctrl.guard.rate_limit_max_actions = 200  # Do not throttle benchmark runner itself

        monitors = get_monitor_rects()
        health = ctrl.backend.health()
        results: list[dict[str, Any]] = []
        step_latencies_ms: list[float] = []
        uia_token_comparisons: list[dict[str, Any]] = []
        ocr_latencies: dict[str, list[float]] = {
            "rapidocr_cold_ms": [],
            "rapidocr_warm_ms": [],
            "rapidocr_cached_ms": [],
            "winrt_warm_ms": [],
        }
        recovery_stats = {"injected": 0, "recovered": 0}
        uia_speed_comparison: dict[str, float] = {}

        def record_task(tid: str, category: str, name: str, ok: bool, latency_ms: float, detail: str = "") -> None:
            results.append(
                {
                    "id": tid,
                    "category": category,
                    "name": name,
                    "ok": ok,
                    "latency_ms": round(latency_ms, 1),
                    "detail": detail,
                }
            )
            status_tag = "PASS" if ok else "FAIL"
            print(f"[{status_tag}] {tid} ({category}) {name} - {latency_ms:.1f} ms | {detail}")

        wf_proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-File", str(ps1_path)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        tk_proc = None
        cov_proc = None
        try:
            # --- GROUP A: WinForms UIA Tree & Diff Token Compression ---
            # T01: Enumerate windows & wait for WinForms
            t0 = time.perf_counter()
            w_res = ctrl.act(action="wait_for", query="OmniBenchWinForms", timeout_sec=12.0)
            wins_obs = ctrl.observe(mode="windows")
            dt = (time.perf_counter() - t0) * 1000
            ok_01 = w_res.ok and "OmniBenchWinForms" in wins_obs[0].text
            record_task("T01", "UIA & Diff", "Enumerate windows & locate WinForms target", ok_01, dt)

            # T02: COM FindAllBuildCache vs BFS comparison
            wf_win = ctrl.backend.resolve_window("OmniBenchWinForms", ctrl.store.resolve_window_ref)
            assert wf_win is not None
            t0 = time.perf_counter()
            tree_obs = ctrl.observe(mode="tree", window="OmniBenchWinForms", max_elements=120)
            dt_com = (time.perf_counter() - t0) * 1000
            t0_bfs = time.perf_counter()
            els_bfs, _, _ = ctrl.backend._inspect_ui_tree_bfs(wf_win.handle, "w1", max_elements=120, timeout_sec=2.0)  # type: ignore[attr-defined]
            dt_bfs = (time.perf_counter() - t0_bfs) * 1000
            full_tree_text = tree_obs[0].text
            full_tokens = estimate_tokens(full_tree_text)
            uia_speed_comparison = {
                "com_cache_ms": round(dt_com, 1),
                "bfs_fallback_ms": round(dt_bfs, 1),
                "speedup_x": round(dt_bfs / max(0.1, dt_com), 2),
                "com_elements": len(ctrl.store.latest_for_handle(wf_win.handle).elements),  # type: ignore[union-attr]
                "bfs_elements": len(els_bfs),
            }
            record_task(
                "T02",
                "UIA & Diff",
                "COM FindAllBuildCache UIA inspection",
                "<<<DESKTOP_SNAPSHOT" in full_tree_text,
                dt_com,
                f"{uia_speed_comparison['com_elements']} els (COM {dt_com:.1f}ms vs BFS {dt_bfs:.1f}ms, {uia_speed_comparison['speedup_x']}x)",
            )

            # T03: Background L1 ValuePattern text entry
            snap_wf = ctrl.store.latest_for_handle(wf_win.handle)
            assert snap_wf is not None
            sample_box = next(e for e in snap_wf.elements.values() if "Sample Name Input" in e.name)
            t0 = time.perf_counter()
            r03 = ctrl.act(
                action="type",
                target=sample_box.ref,
                snapshot_id=snap_wf.snapshot_id,
                text="Perovskite_OPV_01",
                clear_first=True,
                delivery="background",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            record_task("T03", "UIA & Diff", "L1 background ValuePattern input + readback", r03.ok and r03.delivery_used == "background", dt, r03.delivery_used)

            # T04: Background L1 TogglePattern + UIA diff token compression
            chk_el = next(e for e in snap_wf.elements.values() if "Enable Auto Export" in e.name)
            t0 = time.perf_counter()
            r04 = ctrl.act_and_observe(
                observe_after="diff",
                settle_ms=100,
                action="click",
                target=chk_el.ref,
                snapshot_id=snap_wf.snapshot_id,
                delivery="background",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            diff_text_04 = r04[0].text
            diff_part_04 = diff_text_04[diff_text_04.find("<<<DESKTOP_SNAPSHOT"):]
            diff_tokens_04 = estimate_tokens(diff_part_04)
            uia_token_comparisons.append(
                {
                    "task": "T04_toggle_checkbox",
                    "full_chars": len(full_tree_text),
                    "diff_chars": len(diff_part_04),
                    "full_tokens_est": full_tokens,
                    "diff_tokens_est": diff_tokens_04,
                    "savings_pct": round((1 - diff_tokens_04 / full_tokens) * 100, 1),
                }
            )
            record_task(
                "T04",
                "UIA & Diff",
                "L1 TogglePattern + incremental UIA diff",
                "[OK]" in diff_text_04 and "toggle=on" in diff_text_04,
                dt,
                f"tokens {full_tokens}->{diff_tokens_04} ({uia_token_comparisons[-1]['savings_pct']}% saved)",
            )

            # T05: Background L1 SelectionItemPattern (Tab switch to Presets) + diff
            snap_cur = ctrl.store.latest_for_handle(wf_win.handle)
            assert snap_cur is not None
            tab_presets = next(e for e in snap_cur.elements.values() if e.name == "Presets" and e.control_type == "TabItem")
            t0 = time.perf_counter()
            r05 = ctrl.act_and_observe(
                observe_after="diff",
                settle_ms=120,
                action="click",
                target=tab_presets.ref,
                snapshot_id=snap_cur.snapshot_id,
                delivery="background",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            diff_part_05 = r05[0].text[r05[0].text.find("<<<DESKTOP_SNAPSHOT"):]
            diff_tokens_05 = estimate_tokens(diff_part_05)
            uia_token_comparisons.append(
                {
                    "task": "T05_switch_tab",
                    "full_chars": len(full_tree_text),
                    "diff_chars": len(diff_part_05),
                    "full_tokens_est": full_tokens,
                    "diff_tokens_est": diff_tokens_05,
                    "savings_pct": round((1 - diff_tokens_05 / full_tokens) * 100, 1),
                }
            )
            record_task(
                "T05",
                "UIA & Diff",
                "L1 SelectionItemPattern tab switch + diff",
                "[OK]" in r05[0].text and "Preset_Fast" in r05[0].text,
                dt,
                f"tokens {full_tokens}->{diff_tokens_05} ({uia_token_comparisons[-1]['savings_pct']}% saved)",
            )

            # T06: Background L1 InvokePattern (Apply Config) + diff
            snap_cur = ctrl.store.latest_for_handle(wf_win.handle)
            assert snap_cur is not None
            btn_apply = next(e for e in snap_cur.elements.values() if "Apply Config" in e.name)
            t0 = time.perf_counter()
            r06 = ctrl.act_and_observe(
                observe_after="diff",
                settle_ms=120,
                action="click",
                target=btn_apply.ref,
                snapshot_id=snap_cur.snapshot_id,
                delivery="background",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            diff_part_06 = r06[0].text[r06[0].text.find("<<<DESKTOP_SNAPSHOT"):]
            diff_tokens_06 = estimate_tokens(diff_part_06)
            uia_token_comparisons.append(
                {
                    "task": "T06_invoke_apply",
                    "full_chars": len(full_tree_text),
                    "diff_chars": len(diff_part_06),
                    "full_tokens_est": full_tokens,
                    "diff_tokens_est": diff_tokens_06,
                    "savings_pct": round((1 - diff_tokens_06 / full_tokens) * 100, 1),
                }
            )
            record_task(
                "T06",
                "UIA & Diff",
                "L1 InvokePattern Apply + diff",
                "APPLIED:Perovskite_OPV_01|EXP=ON" in r06[0].text,
                dt,
                f"tokens {full_tokens}->{diff_tokens_06} ({uia_token_comparisons[-1]['savings_pct']}% saved)",
            )

            # --- GROUP B: High-DPI & Multi-Monitor Geometry ---
            # T07: Per-Monitor DPI v2 & virtual screen topology
            t0 = time.perf_counter()
            st_json = json.loads(ctrl.status(command="health"))
            dt = (time.perf_counter() - t0) * 1000
            ok_07 = st_json["backend"]["dpi_awareness"] == "PerMonitorV2" and st_json["backend"]["virtual_screen"]["width"] > 0
            record_task("T07", "DPI & Multi-Monitor", "PerMonitorV2 & virtual screen check", ok_07, dt, f"monitors={len(monitors)}, virtual={st_json['backend']['virtual_screen']}")

            # Launch bilingual Tkinter (DPI-unaware) window, placed on secondary monitor if available
            if len(monitors) >= 2:
                sec = monitors[1]
                tk_x = sec[0] + 120
                tk_y = sec[1] + 120
            else:
                vx, vy, vw = (
                    st_json["backend"]["virtual_screen"]["x"],
                    st_json["backend"]["virtual_screen"]["y"],
                    st_json["backend"]["virtual_screen"]["width"],
                )
                tk_x = vx + max(100, vw - 700)
                tk_y = vy + 120

            tk_proc = subprocess.Popen([sys.executable, str(tk_path), str(tk_x), str(tk_y)])
            assert ctrl.act(action="wait_for", query="OmniBenchBilingual", timeout_sec=10.0).ok

            # T08: DPI-unaware window PrintWindow capture + coordinate scaling alignment
            t0 = time.perf_counter()
            tk_obs = ctrl.observe(mode="ocr", window="OmniBenchBilingual", background_capture=True)
            dt = (time.perf_counter() - t0) * 1000
            ocr_latencies["rapidocr_cold_ms"].append(dt)
            ok_08 = "capture=printwindow_background" in tk_obs[0].text and "Control Panel" in tk_obs[0].text
            record_task("T08", "DPI & Multi-Monitor", "DPI-unaware PrintWindow capture + scaling fix", ok_08, dt)

            # T09: Cross-monitor / far-edge physical coordinate click via OCR ref
            snap_tk = ctrl.store.latest_for_handle(
                ctrl.backend.resolve_window("OmniBenchBilingual", ctrl.store.resolve_window_ref).handle  # type: ignore[union-attr]
            )
            assert snap_tk is not None
            btn_ocr = next((o for o in snap_tk.ocr_items.values() if "Apply" in o.text or "确认导出" in o.text), None)
            t0 = time.perf_counter()
            r09 = ctrl.act(action="click", target=btn_ocr.ref if btn_ocr else None, snapshot_id=snap_tk.snapshot_id, restore_focus=True)
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            record_task("T09", "DPI & Multi-Monitor", "Cross-monitor / virtual-screen physical click", r09.ok, dt, f"pt={btn_ocr.rect.center if btn_ocr else None}")

            # T10: SoM 8x6 grid overlay + grid:D4 click
            t0 = time.perf_counter()
            grid_obs = ctrl.observe(mode="screenshot", window="OmniBenchBilingual", grid=True, grid_cols=8, grid_rows=6)
            grid_click = ctrl.act(action="click", target="grid:D4", snapshot_id=ctrl.store.latest().snapshot_id)  # type: ignore[union-attr]
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            record_task("T10", "DPI & Multi-Monitor", "SoM 8x6 grid overlay & grid:D4 click", ("SOM_GRID" in grid_obs[0].text) and grid_click.ok, dt)

            # T11: Localized zoom_scale=2.0 screenshot crop
            tk_win = ctrl.backend.resolve_window("OmniBenchBilingual", ctrl.store.resolve_window_ref)
            assert tk_win is not None
            crop_reg = {"x": tk_win.rect.x + 20, "y": tk_win.rect.y + 40, "width": 260, "height": 120}
            t0 = time.perf_counter()
            zoom_obs = ctrl.observe(mode="screenshot", window="OmniBenchBilingual", region=crop_reg, zoom_scale=2.0, annotate=False)
            dt = (time.perf_counter() - t0) * 1000
            record_task("T11", "DPI & Multi-Monitor", "Localized 2x zoom region capture", "scale=2.0" in zoom_obs[0].text and len(zoom_obs) == 2, dt)

            # --- GROUP C: Bilingual CN/EN UI & Dual-Engine OCR Latency ---
            # T12: Synthetic crisp small-font bilingual benchmark for RapidOCR warm vs WinRT warm
            bimg = Image.new("RGB", (520, 90), "white")
            bdraw = ImageDraw.Draw(bimg)
            try:
                bfont = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 14)
            except Exception:
                bfont = ImageFont.load_default()
            bdraw.text((16, 28), "CLICKED:实验数据_Test_2026 | Export PNG", fill="black", font=bfont)
            from omni_desktop_mcp.models import Rect

            ctrl.backend._ocr.clear_cache()  # type: ignore[attr-defined]
            t0 = time.perf_counter()
            r_rapid = ctrl.backend.run_ocr(bimg, Rect(0, 0, 520, 90), "wb", engine="rapidocr")
            dt_rapid_warm = (time.perf_counter() - t0) * 1000
            ocr_latencies["rapidocr_warm_ms"].append(dt_rapid_warm)
            rapid_txt = "".join(x.text for x in r_rapid)
            record_task(
                "T12",
                "CN/EN Dual OCR",
                "RapidOCR warm bilingual accuracy & latency",
                "实验数据" in rapid_txt and "Test" in rapid_txt and "2026" in rapid_txt,
                dt_rapid_warm,
                rapid_txt,
            )

            # T13: RapidOCR frame-hash micro-cache hit
            t0 = time.perf_counter()
            r_cached = ctrl.backend.run_ocr(bimg, Rect(0, 0, 520, 90), "wb", engine="rapidocr")
            dt_cached = (time.perf_counter() - t0) * 1000
            ocr_latencies["rapidocr_cached_ms"].append(dt_cached)
            record_task("T13", "CN/EN Dual OCR", "RapidOCR frame-hash micro-cache hit", len(r_cached) == len(r_rapid) and dt_cached < 25.0, dt_cached)

            # T14: WinRT zero-dependency bilingual OCR latency
            t0 = time.perf_counter()
            r_winrt = ctrl.backend.run_ocr(bimg, Rect(0, 0, 520, 90), "wb", engine="winrt")
            dt_winrt = (time.perf_counter() - t0) * 1000
            ocr_latencies["winrt_warm_ms"].append(dt_winrt)
            winrt_txt = "".join(x.text for x in r_winrt)
            record_task("T14", "CN/EN Dual OCR", "WinRT fallback bilingual OCR latency", "2026" in winrt_txt and "Export" in winrt_txt, dt_winrt, winrt_txt)

            # T15: Unicode SendInput mixed CN/EN typing into DPI-unaware window + find_and_act verify
            snap_tk2 = ctrl.store.latest_for_handle(tk_win.handle)
            edit_tk = next((e for e in snap_tk2.elements.values() if e.control_type == "Edit"), None) if snap_tk2 else None
            t0 = time.perf_counter()
            t_res = ctrl.act(
                action="type",
                target=edit_tk.ref if edit_tk else None,
                window="OmniBenchBilingual",
                text="实验数据_Test_2026",
                clear_first=True,
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            record_task("T15", "CN/EN Dual OCR", "Unicode SendInput mixed CN/EN typing", t_res.ok, dt)

            # T16: One-shot find_and_act(query="确认导出", observe_after="ocr")
            t0 = time.perf_counter()
            m16 = ctrl.act_and_observe(
                observe_after="ocr",
                settle_ms=250,
                action="find_and_act",
                window="OmniBenchBilingual",
                query="确认导出",
                sub_action="click",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            m16_txt = "".join(m16[0].text.split())
            ocr_latencies["rapidocr_warm_ms"].append(dt)
            record_task("T16", "CN/EN Dual OCR", "find_and_act CN button + observe_after='ocr'", "CLICKED:实验数据" in m16_txt and "2026" in m16_txt, dt)

            # T17: OpenCV multi-scale icon template capture & click on canvas-only icon
            snap_now = ctrl.store.latest_for_handle(tk_win.handle)
            assert snap_now is not None
            btn_rect_ocr = next(o for o in snap_now.ocr_items.values() if "确认导出" in o.text or "Apply" in o.text)
            icon_reg = {
                "x": tk_win.rect.x + tk_win.rect.width // 2 - 28,
                "y": btn_rect_ocr.rect.bottom + 10,
                "width": 56,
                "height": 40,
            }
            t0 = time.perf_counter()
            cap_t = ctrl.act(action="capture_template", window="OmniBenchBilingual", region=icon_reg, template_name="bench_play")
            click_t = ctrl.act_and_observe(
                observe_after="ocr",
                settle_ms=220,
                action="find_and_act",
                window="OmniBenchBilingual",
                template_path="bench_play",
                threshold=0.80,
                sub_action="click",
            )
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            ok_17 = cap_t.ok and "matched_via: template" in click_t[0].text and "ICONTRIGGERED" in "".join(click_t[0].text.replace("_", "").split())
            record_task("T17", "CN/EN Dual OCR", "OpenCV template capture + icon click", ok_17, dt, "" if ok_17 else click_t[0].text[:180].replace("\n", " | "))

            # --- GROUP D: Obscured Background Window Operations (Zero Focus Steal) ---
            cov_proc = subprocess.Popen([sys.executable, str(cov_path), str(wf_win.rect.x - 20), str(wf_win.rect.y - 20)])
            assert ctrl.act(action="wait_for", query="OmniBenchCover", timeout_sec=8.0).ok
            time.sleep(0.25)
            fg_before = ctrl.backend.get_foreground_window()

            # T18: PrintWindow OCR on completely obscured WinForms window
            t0 = time.perf_counter()
            bg_ocr = ctrl.observe(mode="ocr", window="OmniBenchWinForms", background_capture=True)
            dt = (time.perf_counter() - t0) * 1000
            fg_after_18 = ctrl.backend.get_foreground_window()
            ok_18 = (
                "capture=printwindow_background" in bg_ocr[0].text
                and "FOREGROUND COVER" not in bg_ocr[0].text
                and (fg_before and fg_after_18 and fg_before.handle == fg_after_18.handle)
            )
            record_task("T18", "Background Ops", "Obscured PrintWindow OCR (0 focus steal)", bool(ok_18), dt)

            # T19: Obscured L1 background Invoke button while cover stays foreground
            ctrl.observe(mode="tree", window="OmniBenchWinForms")
            snap_bg = ctrl.store.latest_for_handle(wf_win.handle)
            assert snap_bg is not None
            btn_anim = next(e for e in snap_bg.elements.values() if "Run Render Job" in e.name)
            t0 = time.perf_counter()
            r19 = ctrl.act(action="click", target=btn_anim.ref, snapshot_id=snap_bg.snapshot_id, delivery="background")
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            fg_after_19 = ctrl.backend.get_foreground_window()
            ok_19 = r19.ok and r19.delivery_used == "background" and (fg_before and fg_after_19 and fg_before.handle == fg_after_19.handle)
            record_task(
                "T19",
                "Background Ops",
                "Obscured L1 UIA Invoke (0 focus steal)",
                bool(ok_19),
                dt,
                f"fg_before={fg_before.handle if fg_before else None}, fg_after={fg_after_19.handle if fg_after_19 else None}",
            )

            # T20: Background wait_until_stable detects animation finish while obscured
            t0 = time.perf_counter()
            r20 = ctrl.act(action="wait_until_stable", window="OmniBenchWinForms", stable_ms=400, timeout_sec=6.0)
            obs_after_20 = ctrl.observe(mode="ocr", window="OmniBenchWinForms", background_capture=True)
            dt = (time.perf_counter() - t0) * 1000
            ok_20 = r20.ok and "RENDER" in "".join(obs_after_20[0].text.split())
            record_task("T20", "Background Ops", "Background wait_until_stable on animated UI", ok_20, dt)

            # T21: Rich clipboard CF_HDROP multi-file staging in background
            f1 = tmp_path / "bench_data_1.csv"
            f2 = tmp_path / "bench_data_2.png"
            f1.write_text("x,y\n1,2\n", encoding="utf-8")
            f2.write_bytes(b"\x89PNG\r\n\x1a\n")
            t0 = time.perf_counter()
            r21 = ctrl.act(action="clipboard", clipboard_op_name="set_files", files=[str(f1), str(f2)])
            g21 = clipboard_op("get_files")
            dt = (time.perf_counter() - t0) * 1000
            step_latencies_ms.append(dt)
            ok_21 = r21.ok and g21.ok and len(g21.details.get("files", [])) == 2
            record_task("T21", "Background Ops", "CF_HDROP multi-file clipboard round-trip", ok_21, dt)

            # --- GROUP E: Failure Injection & Recovery ---
            # T22: Stale snapshot rejection -> re-observe & recover
            recovery_stats["injected"] += 1
            t0 = time.perf_counter()
            stale_err = ctrl.act(action="click", target="w1:e1", snapshot_id="s_expired_999")
            recovered_22 = False
            if not stale_err.ok and stale_err.error_code == "stale_snapshot":
                fresh = ctrl.observe(mode="tree", window="OmniBenchWinForms")
                snap_rec = ctrl.store.latest_for_handle(wf_win.handle)
                if snap_rec and "<<<DESKTOP_SNAPSHOT" in fresh[0].text:
                    chk_rec = next(e for e in snap_rec.elements.values() if "Enable Auto Export" in e.name)
                    rec_click = ctrl.act(action="click", target=chk_rec.ref, snapshot_id=snap_rec.snapshot_id, delivery="background")
                    recovered_22 = rec_click.ok
            dt = (time.perf_counter() - t0) * 1000
            if recovered_22:
                recovery_stats["recovered"] += 1
            record_task("T22", "Fault Recovery", "stale_snapshot reject -> re-observe recover", recovered_22, dt)

            # T23: Macro v2 transient failure recovery via retries=2
            recovery_stats["injected"] += 1
            t0 = time.perf_counter()
            orig_click = ctrl.backend.click
            attempts = {"n": 0}

            def flaky_click(*args: Any, **kwargs: Any) -> ActionResult:
                attempts["n"] += 1
                if attempts["n"] < 2:
                    return ActionResult(ok=False, action="click", error_code="transient_busy", message="simulated transient failure")
                return orig_click(*args, **kwargs)

            ctrl.backend.click = flaky_click  # type: ignore[method-assign]
            try:
                assert ctrl.act(
                    action="macro_save",
                    macro_name="retry_recover",
                    steps=[
                        {"action": "click", "target": chk_el.ref, "snapshot_id": ctrl.store.latest_for_handle(wf_win.handle).snapshot_id, "delivery": "background", "retries": 2, "retry_delay_ms": 50},  # type: ignore[union-attr]
                    ],
                ).ok
                r23 = ctrl.act(action="macro_run", macro_name="retry_recover")
            finally:
                ctrl.backend.click = orig_click  # type: ignore[method-assign]
            dt = (time.perf_counter() - t0) * 1000
            if r23.ok and attempts["n"] == 2:
                recovery_stats["recovered"] += 1
            record_task("T23", "Fault Recovery", "Macro v2 transient failure retries=2", r23.ok and attempts["n"] == 2, dt)

            # T24: Macro v2 conditional skip + non-fatal on_error='continue'
            recovery_stats["injected"] += 1
            t0 = time.perf_counter()
            assert ctrl.act(
                action="macro_save",
                macro_name="cond_recover",
                steps=[
                    {"action": "click", "window": "NonExistentPopup", "condition": {"exists_window": "NonExistentPopup"}},
                    {"action": "window_focus", "window": "NonExistentPopup", "on_error": "continue"},
                ],
            ).ok
            r24 = ctrl.act(action="macro_run", macro_name="cond_recover")
            dt = (time.perf_counter() - t0) * 1000
            ok_24 = r24.ok and len(r24.details.get("logs", [])) == 2
            if ok_24:
                recovery_stats["recovered"] += 1
            record_task("T24", "Fault Recovery", "Macro v2 conditional skip + on_error=continue", ok_24, dt)

            # T25: Dangerous hotkey block & ESC abort + guard reset recovery
            recovery_stats["injected"] += 1
            t0 = time.perf_counter()
            blk = ctrl.act(action="hotkey", keys=["ctrl", "alt", "del"])
            orig_esc = ctrl.backend.is_emergency_stop_pressed
            ctrl.backend.is_emergency_stop_pressed = lambda: True  # type: ignore[method-assign]
            esc_res = ctrl.act(action="hotkey", keys=["ctrl", "s"])
            ctrl.backend.is_emergency_stop_pressed = orig_esc  # type: ignore[method-assign]
            rst = json.loads(ctrl.status(command="reset_guard"))
            dt = (time.perf_counter() - t0) * 1000
            ok_25 = (not blk.ok and blk.error_code == "blocked_dangerous_hotkey") and (not esc_res.ok and esc_res.error_code == "emergency_stop") and rst.get("ok") is True
            if ok_25:
                recovery_stats["recovered"] += 1
            record_task("T25", "Fault Recovery", "Safety block + ESC abort + guard reset", ok_25, dt)

        finally:
            for p in (cov_proc, tk_proc, wf_proc):
                if p is not None:
                    p.terminate()
                    try:
                        p.wait(timeout=3)
                    except Exception:
                        p.kill()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    avg_diff_saving = round(
        sum(x["savings_pct"] for x in uia_token_comparisons) / max(1, len(uia_token_comparisons)),
        1,
    )
    mean_step_ms = round(sum(step_latencies_ms) / max(1, len(step_latencies_ms)), 1)
    recovery_rate = round(recovery_stats["recovered"] / max(1, recovery_stats["injected"]) * 100, 1)

    def _mean(vals: list[float]) -> float | None:
        return round(sum(vals) / len(vals), 1) if vals else None

    summary = {
        "total_tasks": total,
        "passed_tasks": passed,
        "success_rate_pct": round(passed / max(1, total) * 100, 1),
        "uia_speed": uia_speed_comparison,
        "uia_diff_token_savings_avg_pct": avg_diff_saving,
        "uia_diff_details": uia_token_comparisons,
        "ocr_latency_ms": {
            "rapidocr_cold_avg": _mean(ocr_latencies["rapidocr_cold_ms"]),
            "rapidocr_warm_avg": _mean(ocr_latencies["rapidocr_warm_ms"]),
            "rapidocr_cached_avg": _mean(ocr_latencies["rapidocr_cached_ms"]),
            "winrt_warm_avg": _mean(ocr_latencies["winrt_warm_ms"]),
        },
        "mean_step_latency_ms": mean_step_ms,
        "recovery_injected": recovery_stats["injected"],
        "recovery_succeeded": recovery_stats["recovered"],
        "failure_recovery_rate_pct": recovery_rate,
    }

    report = {
        "environment": {
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "monitor_count": len(monitors),
            "virtual_screen": health["virtual_screen"],
            "dpi_awareness": health["dpi_awareness"],
            "rapidocr_installed": health["ocr_engines"]["rapidocr_installed"],
            "winrt_languages": health["winrt_ocr_languages"],
        },
        "summary": summary,
        "tasks": results,
    }

    out_path = REPO_ROOT / "benchmarks" / "results_windows.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print("\n=== BENCHMARK SUMMARY ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return report


if __name__ == "__main__":
    rep = run_benchmark()
    if rep["summary"]["passed_tasks"] != rep["summary"]["total_tasks"]:
        sys.exit(1)
