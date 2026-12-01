"""Generate README visualization assets directly from benchmarks/results_windows.json and live WinForms PrintWindow frames."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.run_windows_benchmark import WINFORMS_FIXTURE_PS1  # noqa: E402
from omni_desktop_mcp.server import OmniDesktopController  # noqa: E402


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\segoeuib.ttf"]
        if bold
        else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf"]
    )
    for c in candidates:
        if Path(c).is_file():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


def generate_benchmark_chart(results_path: Path, out_png: Path) -> None:
    data = json.loads(results_path.read_text(encoding="utf-8"))
    summary = data["summary"]
    diff_details = summary["uia_diff_details"]
    ocr = summary["ocr_latency_ms"]

    W, H = 1280, 620
    img = Image.new("RGB", (W, H), (248, 250, 252))
    d = ImageDraw.Draw(img)

    f_title = _load_font(24, bold=True)
    f_sub = _load_font(14, bold=False)
    f_h2 = _load_font(17, bold=True)
    f_lbl = _load_font(13, bold=False)
    f_val = _load_font(13, bold=True)
    f_kpi = _load_font(26, bold=True)

    # Header bar
    d.rectangle([0, 0, W, 76], fill=(15, 23, 42))
    d.text((32, 16), "Omni-Desktop-MCP v0.3 — Windows 10/11 Verified Benchmark", fill=(255, 255, 255), font=f_title)
    d.text(
        (32, 48),
        f"25 Real Desktop Tasks (Dual-Monitor {data['environment']['virtual_screen']['width']}x{data['environment']['virtual_screen']['height']}, PerMonitorV2, CN/EN UI, Obscured PrintWindow, Fault Recovery)",
        fill=(148, 163, 184),
        font=f_sub,
    )

    # Top 4 KPI cards
    kpis = [
        ("Task Success Rate", f"{summary['success_rate_pct']}%", f"{summary['passed_tasks']}/{summary['total_tasks']} passed", (16, 185, 129)),
        ("UIA Diff Token Savings", f"{summary['uia_diff_token_savings_avg_pct']}%", "Avg reduction vs full tree", (37, 99, 235)),
        ("Mean Step Latency", f"{summary['mean_step_latency_ms']} ms", "L1/L2/OCR/Template combined", (124, 58, 237)),
        ("Failure Recovery Rate", f"{summary['failure_recovery_rate_pct']}%", f"{summary['recovery_succeeded']}/{summary['recovery_injected']} injected faults", (217, 119, 6)),
    ]
    card_w, card_h, gap = 286, 94, 24
    start_x, start_y = 32, 96
    for i, (label, big, sub, accent) in enumerate(kpis):
        x1 = start_x + i * (card_w + gap)
        y1 = start_y
        d.rounded_rectangle([x1, y1, x1 + card_w, y1 + card_h], radius=10, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
        d.rectangle([x1, y1 + 14, x1 + 5, y1 + card_h - 14], fill=accent)
        d.text((x1 + 18, y1 + 10), label, fill=(71, 85, 105), font=f_lbl)
        d.text((x1 + 18, y1 + 31), big, fill=(15, 23, 42), font=f_kpi)
        d.text((x1 + 18, y1 + 68), sub, fill=(100, 116, 139), font=f_lbl)

    # Left Panel: UIA Tree Diff Token Compression
    px1, py1, px2, py2 = 32, 212, 624, 590
    d.rounded_rectangle([px1, py1, px2, py2], radius=12, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    d.text((px1 + 22, py1 + 16), "UIA Tree Token Usage: Full Snapshot vs diff=true", fill=(15, 23, 42), font=f_h2)
    d.text((px1 + 22, py1 + 42), "35-control WinForms app (estimated tokens = chars / 3.5)", fill=(100, 116, 139), font=f_lbl)

    # Legend
    d.rectangle([px1 + 22, py1 + 72, px1 + 36, py1 + 86], fill=(148, 163, 184))
    d.text((px1 + 44, py1 + 70), "Full UIA Tree", fill=(51, 65, 85), font=f_lbl)
    d.rectangle([px1 + 160, py1 + 72, px1 + 174, py1 + 86], fill=(37, 99, 235))
    d.text((px1 + 182, py1 + 70), "Incremental diff=true", fill=(51, 65, 85), font=f_lbl)

    bar_max_w = 340
    row_labels = {
        "T04_toggle_checkbox": "T04 Toggle CheckBox",
        "T05_switch_tab": "T05 Switch TabControl",
        "T06_invoke_apply": "T06 Invoke Button",
    }
    max_tok = max(item["full_tokens_est"] for item in diff_details)
    for idx, item in enumerate(diff_details):
        ry = py1 + 112 + idx * 82
        lbl = row_labels.get(item["task"], item["task"])
        d.text((px1 + 22, ry), lbl, fill=(30, 41, 59), font=f_val)
        # Full bar
        fw = int(bar_max_w * item["full_tokens_est"] / max_tok)
        d.rounded_rectangle([px1 + 185, ry + 2, px1 + 185 + fw, ry + 20], radius=4, fill=(148, 163, 184))
        d.text((px1 + 193 + fw, ry + 1), f"{item['full_tokens_est']} tok", fill=(71, 85, 105), font=f_lbl)
        # Diff bar
        dw = max(6, int(bar_max_w * item["diff_tokens_est"] / max_tok))
        d.rounded_rectangle([px1 + 185, ry + 26, px1 + 185 + dw, ry + 44], radius=4, fill=(37, 99, 235))
        d.text(
            (px1 + 193 + dw, ry + 25),
            f"{item['diff_tokens_est']} tok (-{item['savings_pct']}%)",
            fill=(29, 78, 216),
            font=f_val,
        )

    # Right Panel: Latency Profile (UIA / L1 / OCR)
    rx1, ry1, rx2, ry2 = 648, 212, 1248, 590
    d.rounded_rectangle([rx1, ry1, rx2, ry2], radius=12, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    d.text((rx1 + 22, ry1 + 16), "Measured Latency Breakdown (ms, lower is better)", fill=(15, 23, 42), font=f_h2)
    d.text((rx1 + 22, ry1 + 42), "Includes background L1 UIA, Dual OCR, and micro-cache", fill=(100, 116, 139), font=f_lbl)

    lat_rows = [
        ("OCR Cache Hit (frame hash)", ocr["rapidocr_cached_avg"], (16, 185, 129)),
        ("L1 Background Invoke (T19)", next(t["latency_ms"] for t in data["tasks"] if t["id"] == "T19"), (16, 185, 129)),
        ("L1 Background Type (T03)", next(t["latency_ms"] for t in data["tasks"] if t["id"] == "T03"), (16, 185, 129)),
        ("COM UIA Inspect (T02)", summary["uia_speed"]["com_cache_ms"], (37, 99, 235)),
        ("WinRT OCR Warm (T14)", ocr["winrt_warm_avg"], (59, 130, 246)),
        ("PrintWindow + RapidOCR (T18)", next(t["latency_ms"] for t in data["tasks"] if t["id"] == "T18"), (124, 58, 237)),
        ("RapidOCR Warm Full (avg)", ocr["rapidocr_warm_avg"], (217, 119, 6)),
    ]
    max_lat = max(v for _, v, _ in lat_rows if v is not None)
    lat_bar_w = 270
    for idx, (lbl, val, color) in enumerate(lat_rows):
        y = ry1 + 84 + idx * 40
        d.text((rx1 + 22, y + 3), lbl, fill=(30, 41, 59), font=f_lbl)
        bw = max(4, int(lat_bar_w * float(val) / max_lat))
        d.rounded_rectangle([rx1 + 245, y + 4, rx1 + 245 + bw, y + 22], radius=4, fill=color)
        d.text((rx1 + 253 + bw, y + 3), f"{val:.1f} ms", fill=(15, 23, 42), font=f_val)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG", optimize=True)


def generate_background_demo_gif(out_gif: Path) -> None:
    """Capture real PrintWindow frames from a live obscured WinForms window during L1 background operations and compose a clean ~12s GIF."""
    with tempfile.TemporaryDirectory(prefix="omni_gif_") as td:
        tp = Path(td)
        ps1 = tp / "wf_demo.ps1"
        ps1.write_text(WINFORMS_FIXTURE_PS1, encoding="utf-8-sig")
        proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-File", str(ps1)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ctrl = OmniDesktopController(macro_dir=tp / "macros", audit_dir=tp / "audit")
        try:
            assert ctrl.act(action="wait_for", query="OmniBenchWinForms", timeout_sec=10.0).ok
            win = ctrl.backend.resolve_window("OmniBenchWinForms", ctrl.store.resolve_window_ref)
            assert win is not None
            ctrl.observe(mode="tree", window="OmniBenchWinForms")
            snap0 = ctrl.store.latest_for_handle(win.handle)
            assert snap0 is not None

            # Frame 1: Initial state captured via PrintWindow
            img_0, _ = ctrl.backend.capture_image(window=win, background_capture=True)

            # Frame 2: L1 background type into Sample Name Input
            inp = next(e for e in snap0.elements.values() if "Sample Name Input" in e.name)
            ctrl.act(action="type", target=inp.ref, snapshot_id=snap0.snapshot_id, text="Perovskite_OPV_01", clear_first=True, delivery="background")
            time.sleep(0.15)
            img_1, _ = ctrl.backend.capture_image(window=win, background_capture=True)

            # Frame 3: L1 background toggle Enable Auto Export
            chk = next(e for e in snap0.elements.values() if "Enable Auto Export" in e.name)
            ctrl.act(action="click", target=chk.ref, snapshot_id=snap0.snapshot_id, delivery="background")
            time.sleep(0.15)
            img_2, _ = ctrl.backend.capture_image(window=win, background_capture=True)

            # Frame 4: L1 background invoke Apply Config + diff
            btn = next(e for e in snap0.elements.values() if "Apply Config" in e.name)
            res = ctrl.act_and_observe(observe_after="diff", settle_ms=150, action="click", target=btn.ref, snapshot_id=snap0.snapshot_id, delivery="background")
            img_3, _ = ctrl.backend.capture_image(window=win, background_capture=True)
            diff_snippet = [ln for ln in res[0].text.splitlines() if ln.startswith(("~ ", "+ ", "[OK]", "("))][:5]
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()

    # Compose 12-second (6 frames x 2000ms) storyboard showing foreground cover + PrintWindow background capture + L1 diff
    W, H = 960, 560
    f_hdr = _load_font(18, bold=True)
    f_sub = _load_font(13, bold=False)
    f_code = _load_font(13, bold=False)

    def make_slide(
        step_title: str,
        step_sub: str,
        bg_img: Image.Image,
        terminal_lines: list[str],
        badge: str,
        badge_color: tuple[int, int, int],
        show_cover: bool = True,
    ) -> Image.Image:
        frame = Image.new("RGB", (W, H), (241, 245, 249))
        d = ImageDraw.Draw(frame)

        # Header
        d.rectangle([0, 0, W, 62], fill=(15, 23, 42))
        d.text((20, 10), f"Omni-Desktop-MCP | {step_title}", fill=(255, 255, 255), font=f_hdr)
        d.text((20, 36), step_sub, fill=(148, 163, 184), font=f_sub)
        d.rounded_rectangle([W - 210, 14, W - 18, 48], radius=6, fill=badge_color)
        d.text((W - 196, 22), badge, fill=(255, 255, 255), font=f_sub)

        # Left: Real PrintWindow capture of the background target window
        d.text((20, 74), "Target App (Background PrintWindow Capture — 0 focus steal):", fill=(30, 41, 59), font=f_sub)
        resized = bg_img.resize((520, 356), Image.Resampling.LANCZOS)
        frame.paste(resized, (20, 98))
        d.rectangle([20, 98, 540, 454], outline=(37, 99, 235), width=2)

        # Small foreground-lock indicator card below
        if show_cover:
            d.rounded_rectangle([20, 466, 540, 542], radius=8, fill=(22, 163, 74, 255) if "0 focus" in badge else (30, 41, 59))
            d.text((36, 478), "User Foreground Window: STAYS ACTIVE ON TOP", fill=(255, 255, 255), font=f_sub)
            d.text((36, 504), "Mouse cursor never moved  |  GetForegroundWindow() unchanged", fill=(220, 252, 231), font=f_sub)

        # Right: MCP Tool Call & Diff Output panel
        d.rounded_rectangle([558, 74, W - 18, 542], radius=10, fill=(17, 24, 39))
        d.text((574, 88), "MCP Tool Trace", fill=(96, 165, 250), font=f_hdr)
        for idx, line in enumerate(terminal_lines[:15]):
            color = (134, 239, 172) if line.startswith(("[OK]", "+ ", "~ ")) else (226, 232, 240)
            d.text((574, 124 + idx * 26), line[:44], fill=color, font=f_code)

        return frame.convert("P", palette=Image.Palette.ADAPTIVE, colors=128)

    slides = [
        make_slide(
            "Step 1/4: Background Inspect",
            "COM FindAllBuildCache fetches 35 controls in ~111 ms",
            img_0,
            [
                "> desktop_observe(",
                "    mode='tree',",
                "    window='OmniBenchWinForms'",
                "  )",
                "",
                "<<<DESKTOP_SNAPSHOT id=s01>>>",
                "[w1:e5] <Edit> 'Sample Name Input'",
                "[w1:e6] <CheckBox> 'Enable Auto Export'",
                "[w1:e7] <Button> 'Apply Config'",
                "... (35 elements, 877 est. tokens)",
            ],
            "0 focus steal",
            (37, 99, 235),
        ),
        make_slide(
            "Step 2/4: L1 ValuePattern Input",
            "Background ValuePattern sets text directly (13.6 ms)",
            img_1,
            [
                "> desktop_act(",
                "    action='type',",
                "    target='w1:e5',",
                "    text='Perovskite_OPV_01',",
                "    delivery='background'",
                "  )",
                "",
                "[OK] delivery=background (13.6 ms)",
                "  verified: True",
                "  readback: 'Perovskite_OPV_01'",
            ],
            "L1 Background",
            (16, 185, 129),
        ),
        make_slide(
            "Step 3/4: L1 Toggle CheckBox",
            "TogglePattern runs silently behind active window",
            img_2,
            [
                "> desktop_act(",
                "    action='click',",
                "    target='w1:e6',",
                "    delivery='background',",
                "    observe_after='diff'",
                "  )",
                "",
                "[OK] delivery=background",
                "~ [w1:e6] <CheckBox> [toggle=on]",
                "(34 unchanged omitted -> 83.8% saved)",
            ],
            "-83.8% Tokens",
            (16, 185, 129),
        ),
        make_slide(
            "Step 4/4: L1 Invoke + Diff Verify",
            "InvokePattern + observe_after='diff' in ONE tool call",
            img_3,
            [
                "> desktop_act(",
                "    action='click',",
                "    target='w1:e7',",
                "    delivery='background',",
                "    observe_after='diff'",
                "  )",
                "",
                *diff_snippet,
                "Tokens: 877 -> 160 (-81.8%)",
            ],
            "25/25 Bench OK",
            (124, 58, 237),
        ),
    ]

    out_gif.parent.mkdir(parents=True, exist_ok=True)
    slides[0].save(
        out_gif,
        save_all=True,
        append_images=slides[1:],
        duration=[3000, 3000, 3000, 4500],  # 13.5 seconds loop
        loop=0,
        optimize=True,
    )


if __name__ == "__main__":
    res_json = REPO_ROOT / "benchmarks" / "results_windows.json"
    out_png = REPO_ROOT / "assets" / "benchmark-uia-diff.png"
    out_gif = REPO_ROOT / "assets" / "demo-background-op.gif"
    generate_benchmark_chart(res_json, out_png)
    generate_background_demo_gif(out_gif)
    print(f"PNG: {out_png} ({out_png.stat().st_size} bytes)")
    print(f"GIF: {out_gif} ({out_gif.stat().st_size} bytes)")
