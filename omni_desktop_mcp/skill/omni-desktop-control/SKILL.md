---
name: omni-desktop-control
slug: omni-desktop-control
version: 0.6.1
displayName: Omni Desktop Control (Windows MCP + Agent CLI)
summary: "Industrial Windows desktop GUI automation & Demo Studio via Omni-Desktop-MCP: Agent-first `omni-desktop --json` CLI & stateful REPL (0 MCP schema tax), fast COM UIA diffs, PrintWindow background capture, Preview Protocol (`trajectory.json`), dual RapidOCR+WinRT OCR, OpenCV icon templates, SoM grid, Macro v2 playbooks, CF_HDROP rich clipboard, HTTP Bearer auth, and JSONL audit logs."
description: "Industrial desktop GUI automation through either the zero-schema-tax `omni-desktop` CLI (`--json` / REPL) or the Omni-Desktop-MCP server (`desktop_observe`, `desktop_act`, `desktop_status`). Use when you must operate, inspect, or record a native desktop application that has no dedicated API, using COM UIA trees, PrintWindow capture, Preview Protocol trajectories, dual OCR, OpenCV icon templates, SoM grid, Macro v2 playbooks, and rich clipboard."
tags: [desktop-automation, computer-use, cli, mcp, windows, uiautomation, ocr, macros, vision]
license: MIT
homepage: https://github.com/yangdw2024/omni-desktop-mcp
---

# Omni-Desktop Control (v0.6.1)

## Zero-Schema-Tax Agent-First CLI (`omni-desktop`)

When running from a terminal agent (Codex, Claude Code, Gemini CLI, DSH shell) without loading MCP schemas, call `omni-desktop` directly with `--json`:

```powershell
# Inspect environment, FFmpeg, OCR, and optional douyin-open-cli integration
omni-desktop doctor --json

# List visible windows and inspect a background window (0 focus steal)
omni-desktop windows --json
omni-desktop observe --mode hybrid --window "Origin" --grid --out-image preview.png --json

# Dry-run safety validation before live UI actions
omni-desktop act click --window "Notepad" --target "grid:C4" --dry-run --json
omni-desktop act find_and_act --window "Origin" --query "Export" --sub-action click --observe-after diff --json

# Stateful REPL with persistent window context (`bind` / `unbind` / `context`)
omni-desktop
```

Every `--json` command emits pure UTF-8 JSON to `stdout` (`{"ok": true, "data": ...}` or `{"ok": false, "error": {"code", "message", "hint"}}`) and routes diagnostics strictly to `stderr`.

### Demo Studio & Preview Protocol (`trajectory.json`)

```powershell
# Producer: record a window session and export presets + trajectory.json + contact_sheet.png
omni-desktop record start --window "Code" --fps 15 --format both --presets github-gif --json
omni-desktop record caption "Step 1: Open panel" --json
omni-desktop record keyframe --label main_ui --caption --json
omni-desktop record stop --json

# Consumer: decoupled inspection & regression diffing across sessions
omni-desktop media latest --json
omni-desktop media inspect path\to\session_dir --json
omni-desktop media diff path\to\session_a path\to\session_b --json

# Optional guarded Douyin 9:16 preset preview (defaults to --dry-run; requires explicit --no-dry-run --yes)
omni-desktop media export --preset douyin --session-dir path\to\session_dir --deliver-douyin --json
```

## MCP Setup (if `desktop_observe` is not yet registered)

Install from PyPI (Windows 10/11, Python 3.10+):

```powershell
pip install omni-desktop-mcp           # core (zero-dependency WinRT OCR + omni-desktop CLI)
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
5. **Audit & safety**:
   - Inspect recent operations and metrics via `desktop_status(command="audit")` or `omni-desktop status audit --json`.
   - Dangerous hotkeys (`Ctrl+Alt+Del`, `Win+L`, `Shift+Del`, `Alt+F4`) and closing protected windows remain blocked unless `allow_dangerous=true` is explicitly authorized. Holding `Esc` aborts between steps.
   - External `douyin-open-cli` handoff is strictly opt-in (`--dry-run` by default; requires explicit `--no-dry-run --yes`, never auto-publishes).
