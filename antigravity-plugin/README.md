# Omni Desktop Control (`agy-omni-desktop`) for Antigravity 2.0

Native **Antigravity 2.0** plugin for [Omni-Desktop-MCP](../README.md): combines the `agy-omni-desktop` MCP server (`desktop_observe`, `desktop_act`, `desktop_status`), the `omni-desktop-control` skill, and an authenticated loopback **Sidecar Auxiliary Pane** (`Omni Desktop`) with:

- **Windows & Background Visual Inspector**: list visible windows and inspect COM UIA trees, OCR lines, SoM grids (`A1..H6`), and `0`-focus-steal `PrintWindow` background screenshots; click any UIA/OCR row to copy its `desktop_act` call.
- **Demo Studio (Window-Scoped GIF / MP4 & Keyframe PNG Recorder)**: record any single window in the background without exposing your desktop, auto-deduplicate static frames for compact GitHub README GIFs + optional H.264 MP4 (when `ffmpeg` is on `PATH`), capture captioned keyframe PNGs directly into your active workspace's `docs/screenshots/`, and copy ready-to-paste Markdown snippets.
- **Macro v2 Playbook Runner**: list saved JSON playbooks from `~/.omni-desktop/macros/`, fill template parameters (`{{var}}`), run safe **Dry-Run** previews, or execute with confirmation.
- **Real-Time Safety Audit & Guardrails**: inspect the rotating JSONL log (`~/.omni-desktop/audit/actions.jsonl`) and active safety policy (including `antigravity.exe` close protection and dangerous hotkey blocking).
- **Zero Idle Python RAM**: the Sidecar Web UI runs in lightweight Node.js and invokes `python -m omni_desktop_mcp.sidecar_bridge` only on demand.

## Prerequisites

1. **Windows 10 / 11** with **Python 3.10+** and `omni-desktop-mcp`:
   ```powershell
   pip install "omni-desktop-mcp[full]"
   ```
2. **Antigravity 2.0** (no `--remote-debugging-port` / CDP patching required!).

## Quick Install (Windows)

From the cloned repository root:

```powershell
.\antigravity-plugin\install.bat
```

Or specify a custom Python environment explicitly:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\antigravity-plugin\install.ps1 -Action install -PythonPath "C:\Path\To\python.exe"
```

To uninstall:

```powershell
.\antigravity-plugin\uninstall.bat
```

## Security Design

- **Fail-closed Sidecar UI**: `server.mjs` refuses to bind/listen unless `ANTIGRAVITY_SIDECAR_UI_TOKEN` is supplied by the Antigravity host.
- **Loopback + POST-only API**: `GET /api/*` routes return `405 Method Not Allowed`; mutating/inspection endpoints require `POST` authenticated with `X-Sidecar-Token`.
- **Host Process Protection**: `antigravity.exe` is protected in `SafetyGuard` against automated `window_state(close)` actions.

## Running Plugin Tests

```bash
node --test antigravity-plugin/test/sidecar.test.mjs
```
