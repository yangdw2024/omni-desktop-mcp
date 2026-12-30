# Changelog

All notable changes to **omni-desktop-mcp** are documented in this file.

## [Unreleased]

- Added **WGC single-window capture** alongside `PrintWindow` with strict `capture_engine` enum (`auto` | `wgc` | `printwindow` | `screen`) wired across `WindowsDesktopBackend`, `desktop_observe` / `desktop_act`, `omni-desktop observe --capture-engine`, and `capture_keyframe_image`.
- Added **Per-Monitor DPI v2** multi-monitor coordinate alignment module (`omni_desktop_mcp/backends/dpi.py`) with negative-origin bounds, DWM extended bounds alignment, DPI-unaware crop correction, and `monitors` + `wgc_single_window` reporting in `health()`.
- Added zero-dependency local **Visual Workbench UI** (`omni-desktop ui`, `omni_desktop_mcp/workbench.py` + `omni_desktop_mcp/ui/index.html`) inspired by WaveCraft, featuring ZH/EN toggle, 3 themes, live multi-monitor DPI topology map, capture test studio, MCP client config snippets, Macro/Recorder panel, JSONL audit viewer, and Safety Policy editor.
- Added automated regression tests in `tests/test_wgc_and_dpi.py` and `tests/test_workbench_ui.py`.

## [v0.6.1]

- Initial / latest documented release of **omni-desktop-mcp**: MCP server for desktop automation: compact UIA tree diffs, Windows OCR (zh/en), background-first input, safety guardrails. Windows supported; macOS/Linux experimental.
- Deployed interactive project portal at https://yangdw2024.github.io/omni-desktop-mcp/
- Standardized CI verification, redlines audit compliance, and OSS governance files.
