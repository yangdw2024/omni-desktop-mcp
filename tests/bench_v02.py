"""Non-destructive local benchmark comparing v0.2 COM UIA, PrintWindow, RapidOCR vs WinRT, and cache hits."""

from __future__ import annotations

import time

from omni_desktop_mcp.backends.windows import WindowsDesktopBackend


def main() -> None:
    b = WindowsDesktopBackend()
    wins = [w for w in b.list_windows() if not w.is_minimized]
    print(f"=== Omni-Desktop-MCP v0.2 Benchmark ({len(wins)} visible non-minimized windows) ===")
    for w in wins[:5]:
        t0 = time.perf_counter()
        els_fast, trunc_fast, _ = b.inspect_ui_tree(w, max_elements=120, timeout_sec=2.0)
        dt_fast = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        els_bfs, trunc_bfs, _ = b._inspect_ui_tree_bfs(w.handle, w.ref or "w1", max_elements=120, timeout_sec=1.5)
        dt_bfs = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        img, origin = b.capture_image(window=w, background_capture=True)
        dt_cap = (time.perf_counter() - t0) * 1000
        cap_mode = b.last_capture_note

        print(
            f"- {w.process_name:22s} | COM={dt_fast:6.1f}ms ({len(els_fast):3d} els) vs BFS={dt_bfs:6.1f}ms ({len(els_bfs):3d} els)"
            f" | Capture={dt_cap:5.1f}ms ({cap_mode}, {img.size[0]}x{img.size[1]})"
        )

    if wins:
        w = wins[0]
        img, origin = b.capture_image(window=w, background_capture=True)
        b._ocr.clear_cache()
        t0 = time.perf_counter()
        r_rapid = b.run_ocr(img, origin, "w1", engine="rapidocr")
        dt_rapid_cold = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        r_rapid_hit = b.run_ocr(img, origin, "w1", engine="rapidocr")
        dt_rapid_hit = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        r_winrt = b.run_ocr(img, origin, "w1", engine="winrt")
        dt_winrt = (time.perf_counter() - t0) * 1000

        print("\n=== OCR Comparison on first window ===")
        print(f"  RapidOCR fresh:  {dt_rapid_cold:6.1f}ms ({len(r_rapid)} lines)")
        print(f"  RapidOCR cached: {dt_rapid_hit:6.1f}ms ({len(r_rapid_hit)} lines)")
        print(f"  WinRT fresh:     {dt_winrt:6.1f}ms ({len(r_winrt)} lines)")


if __name__ == "__main__":
    main()
