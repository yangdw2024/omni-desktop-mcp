---
name: omni-desktop-control
slug: omni-desktop-control
version: 0.2.0
displayName: Omni Desktop Control (Windows MCP)
summary: "High-efficiency Windows desktop GUI automation via Omni-Desktop-MCP: fast COM UIA diffs, background PrintWindow capture, dual RapidOCR + WinRT OCR, one-shot find_and_act + observe_after, and reusable parameterized macro playbooks."
description: "High-efficiency desktop GUI automation through the Omni-Desktop-MCP server (desktop_observe, desktop_act, desktop_status). Use when you must operate or inspect a native desktop application that has no CLI, API, or dedicated skill, using fast COM UIA trees, background PrintWindow capture, dual RapidOCR/WinRT OCR, one-shot find_and_act, and macro playbooks."
tags: [desktop-automation, computer-use, mcp, windows, uiautomation, ocr, macros]
license: MIT
homepage: https://github.com/yangdw2024/omni-desktop-mcp
---

# Omni-Desktop Control (v0.2)

## Setup (if `desktop_observe` is not yet registered)

Install the backing MCP server from PyPI (Windows 10/11, Python 3.10+):

```powershell
pip install omni-desktop-mcp          # core (zero-dependency WinRT OCR)
pip install "omni-desktop-mcp[ocr]"   # recommended: adds high-accuracy offline RapidOCR
omni-desktop-mcp-install              # dry-run preview of detected clients
omni-desktop-mcp-install --apply      # registers with Antigravity / Codex / Trae CN (creates .bak backups)
```

Or mount `python -m omni_desktop_mcp` over MCP `stdio` (or `omni-desktop-mcp --http --host 127.0.0.1 --port 8765` for local Streamable HTTP). Source & DSH bundle: https://github.com/yangdw2024/omni-desktop-mcp

## Prefer an API when one exists

Before clicking pixels, check whether the target application has a scriptable interface or a dedicated skill or MCP server (for example COM automation for Origin or Visio, an application-specific MCP, a CLI, or a file format you can edit directly). Those are faster and repeatable. Use the desktop tools for GUIs with no such path, for confirmation dialogs, and for checking what is actually on screen.

## Fast Workflow Rules (Minimize LLM Round-Trips)

1. **Use `find_and_act` + `observe_after="diff"` instead of separate observe → act → observe turns**:
   - Example: `desktop_act(action="find_and_act", window="Origin", query="Export", sub_action="click", observe_after="diff")`
   - Internally searches fast COM UIA elements first and automatically falls back to background `PrintWindow` + OCR (`RapidOCR` if installed, else `WinRT`) on custom-drawn apps.
2. **Use `action="batch"` for known multi-step sequences**:
   - Executes all steps server-side in a single tool call, stops on first error, and reports completed step indices.
3. **Turn repetitive workflows into parameterized Macro Playbooks**:
   - Save once: `desktop_act(action="macro_save", macro_name="origin_export", steps=[...])` with `{{param}}` placeholders (or record live via `macro_record_start` → actions → `macro_record_stop`, which automatically generalizes transient `[w1:eN]` refs into semantic `find_and_act` steps).
   - Replay in 1 call: `desktop_act(action="macro_run", macro_name="origin_export", vars={"output_path": "..."}, observe_after="ocr")` (use `dry_run=true` to preview expanded steps).
   - List saved macros: `desktop_status(command="macros")`.
4. **Inspect obscured background windows without stealing focus**:
   - `desktop_observe(mode="ocr" | "hybrid" | "screenshot", window="w2", background_capture=true)` uses Win32 `PrintWindow(PW_RENDERFULLCONTENT)` with automatic DPI-unaware scaling correction and black-frame fallback.
   - Identical frames hit the built-in frame-hash micro-cache (~1–2 ms).

## Error handling

- `stale_snapshot`, `stale_element_token`, `unknown_ref`: the UI changed or the ref expired. Call `desktop_observe` again or switch to `find_and_act`.
- `repeat_suppressed`: the same action was repeated within 5 s with no observed UI/OCR change. Observe, or adjust target/delivery.
- `blocked_dangerous_hotkey`, `blocked_protected_window`: blocked by default (`Ctrl+Alt+Del`, `Win+L`, `Shift+Del`, `Alt+F4`, closing system or harness windows) — enforced inside `batch` and `macro_run` as well. Pass `allow_dangerous=true` only when the user explicitly requests it.
- `foreground_unavailable`: Windows refused to focus the window, often because the target runs elevated and the server does not.
- Holding `Esc` aborts the current action, drag, batch, or macro between steps.
