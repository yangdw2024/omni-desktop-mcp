---
name: omni-desktop-control
description: "Desktop GUI automation through the Omni-Desktop-MCP server (desktop_observe, desktop_act, desktop_status). Use when you must operate or inspect a native desktop application that has no CLI, API, or dedicated skill, using compact UI Automation trees, Windows OCR (Chinese and English), and background-first input delivery."
---

# Omni-Desktop control

## Prefer an API when one exists

Before clicking pixels, check whether the target application has a scriptable interface or a dedicated skill or MCP server (for example COM automation for Origin or Visio, an application-specific MCP, a CLI, or a file format you can edit directly). Those are faster and repeatable. Use the desktop tools for GUIs with no such path, for confirmation dialogs, and for checking what is actually on screen.

## Loop

1. **List windows** (no image cost): `desktop_observe(mode="windows")`.
2. **Inspect the target**:
   - Standard Win32/WPF/WinUI/Electron apps: `desktop_observe(mode="tree", window="w1")`.
   - After an action, ask only for changes: `desktop_observe(mode="tree", window="w1", diff=true)`.
   - Custom-drawn UIs (canvas, OpenGL, Qt panels, many scientific/creative tools): `mode="hybrid"` or `mode="ocr"` returns clickable `[w1:oN]` text refs.
   - When layout matters: `mode="screenshot"` with `annotate=true`.
3. **Act**: `desktop_act(action=..., target="w1:e3", snapshot_id=<latest>)`.
   - `delivery="auto"` tries a background UIA pattern first (no cursor movement, no focus change), then foreground input, then a foreground-lock workaround, and restores the previous foreground window unless `restore_focus=false`.
   - Chain dependent steps with `action="batch"`; it stops at the first failure and reports which steps completed.
   - `type` uses UIA ValuePattern when it works and verifies by reading the value back; otherwise it sends Unicode input or a clipboard paste (the clipboard is restored afterwards).
4. **Verify**: observe again. Do not assume a click worked; OCR can misread text, so compare against several tokens rather than one exact string.

## Error handling

- `stale_snapshot`, `stale_element_token`, `unknown_ref`: the UI changed or the ref expired. Call `desktop_observe` again; do not retry the old ref.
- `repeat_suppressed`: the same action was repeated within 5 s with no observed change. Observe, then change the target or delivery.
- `blocked_dangerous_hotkey`, `blocked_protected_window`: blocked by default (`Ctrl+Alt+Del`, `Win+L`, `Shift+Del`, `Alt+F4`, closing system or harness windows). Pass `allow_dangerous=true` only when the user has explicitly asked for that exact action.
- `foreground_unavailable`: Windows refused to focus the window, often because the target runs elevated and the server does not.
- Holding `Esc` aborts the action in progress; it is checked at dispatch and between steps, not inside a single OS call.
