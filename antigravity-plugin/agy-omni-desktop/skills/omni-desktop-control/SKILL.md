---
name: omni-desktop-control
slug: omni-desktop-control
version: 0.5.0
displayName: Omni Desktop Control (Windows MCP)
summary: "Industrial Windows desktop GUI automation via Omni-Desktop-MCP: fast COM UIA diffs, PrintWindow background capture, dual RapidOCR+WinRT OCR, OpenCV icon template matching, SoM grid, wait_until_stable, Macro v2 conditional playbooks, CF_HDROP rich clipboard, HTTP Bearer auth, and JSONL audit logs."
description: "Industrial desktop GUI automation through the Omni-Desktop-MCP server (desktop_observe, desktop_act, desktop_status). Use when you must operate or inspect a native desktop application that has no CLI, API, or dedicated skill, using COM UIA trees, PrintWindow capture, dual OCR, OpenCV icon templates, SoM grid, Macro v2 playbooks, and rich clipboard."
tags: [desktop-automation, computer-use, mcp, windows, uiautomation, ocr, macros, vision]
license: MIT
homepage: https://github.com/yangdw2024/omni-desktop-mcp
---

# Omni-Desktop Control (v0.4)

## Setup (if `desktop_observe` is not yet registered)

Install the backing MCP server from PyPI (Windows 10/11, Python 3.10+):

```powershell
pip install omni-desktop-mcp           # core (zero-dependency WinRT OCR)
pip install "omni-desktop-mcp[full]"   # recommended: adds RapidOCR + OpenCV template matching
omni-desktop-mcp-install               # dry-run preview of detected clients
omni-desktop-mcp-install --apply       # registers with Antigravity / Codex / Trae CN (creates .bak backups)
```

For **DeepSeek Harness (DSH)**, install the npm bundle `@yangdw2024/omni-desktop-mcp` (requires `pip install "omni-desktop-mcp[full]"`).
For secure remote / Tailscale Streamable HTTP:
```powershell
omni-desktop-mcp --http --host 0.0.0.0 --port 8765 --token YOUR_SECRET --allow-ips 127.0.0.1,100.64.0.0/10
```

## Prefer an API when one exists

Before clicking pixels, check whether the target application has a scriptable interface or a dedicated skill or MCP server (for example COM automation for Origin or Visio, an application-specific MCP, a CLI, or a file format you can edit directly). Use desktop automation for GUIs without an API, confirmation dialogs, and visual verification.

## Industrial Workflow Rules

1. **One-shot semantic & template actions**:
   - Text/UIA controls: `desktop_act(action="find_and_act", window="Origin", query="Export", sub_action="click", observe_after="diff")`
   - Icon-only toolbars (no text, no UIA name): save once with `capture_template(region=..., template_name="export_icon")`, then click with `find_and_act(window="...", template_path="export_icon", threshold=0.82)` (~15–40 ms, 0 vision tokens).
   - Pure canvas / unknown layout: `desktop_observe(mode="screenshot", grid=true)` overlays an `A1..H6` Set-of-Mark grid, then click with `desktop_act(action="click", target="grid:C4")`. Use `zoom_scale=2.0` with `region` for tiny controls.
2. **Wait for renders instead of sleeping blindly**:
   - `desktop_act(action="wait_until_stable", window="...", stable_ms=800, timeout_sec=15)` polls background `PrintWindow` frame hashes until rendering finishes.
3. **Rich clipboard file & image transfer (`CF_HDROP` / `CF_DIB`)**:
   - Put multiple files onto the system clipboard with `desktop_act(action="clipboard", clipboard_op="set_files", files=[...])`, then paste with `hotkey(["ctrl", "v"])` into WeChat, Explorer, Origin, or Blender — skipping file-picker dialogs.
4. **Macro v2 Playbooks (conditions, retries, error tolerance)**:
   - Steps inside `macro_save` / `batch` support `condition` (`exists_window`, `exists_query`, `not_exists_query`), `retries` + `retry_delay_ms`, and `on_error: "stop" | "continue"`, plus `{{var}}` placeholders and `dry_run=true`.
   - Record live flows via `macro_record_start` → actions → `macro_record_stop` (transient refs auto-generalize to semantic `find_and_act`).
5. **Demo Studio (window-scoped GIF/MP4 + keyframe PNGs for GitHub READMEs)**:
   - Start background window recording (0 focus steal, static-frame dedup): `desktop_act(action="record_start", window="...", fps=6, max_width=1280, record_format="both", output_dir="docs/screenshots")`
   - Save keyframe screenshots during a walkthrough: `desktop_act(action="record_keyframe", window="...", label="01_main_ui", caption=true)`
   - Stop & export GIF + MP4 (when `ffmpeg` is on PATH) + `README_SNIPPET.md`: `desktop_act(action="record_stop")`; list past runs via `desktop_status(command="recordings")`.
6. **Audit & safety**:
   - Inspect recent operations and metrics via `desktop_status(command="audit")` (rotating JSONL under `~/.omni-desktop/audit/actions.jsonl`; typed text is length-masked, never logged raw).
   - Dangerous hotkeys (`Ctrl+Alt+Del`, `Win+L`, `Shift+Del`, `Alt+F4`) and closing protected windows remain blocked unless `allow_dangerous=true` is explicitly authorized. Holding `Esc` aborts between steps.
