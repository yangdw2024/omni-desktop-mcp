# Omni-Desktop-MCP

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24932744.svg)](https://doi.org/10.5281/zenodo.24932744)
[![Release](https://img.shields.io/github/v/release/yangdw2024/omni-desktop-mcp?style=flat-square&color=2563eb&label=Release)](https://github.com/yangdw2024/omni-desktop-mcp/releases) [![CI](https://img.shields.io/github/actions/workflow/status/yangdw2024/omni-desktop-mcp/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI)](https://github.com/yangdw2024/omni-desktop-mcp/actions/workflows/ci.yml) [![Website](https://img.shields.io/badge/Website-Live_Portal-2563eb?style=flat-square&logo=githubpages&logoColor=white)](https://yangdw2024.github.io/omni-desktop-mcp/) [![License](https://img.shields.io/github/license/yangdw2024/omni-desktop-mcp?style=flat-square)](LICENSE) [![Platform](https://img.shields.io/badge/platform-Windows_(macOS/Linux_exp.)-475569?style=flat-square)](https://yangdw2024.github.io/omni-desktop-mcp/) [![MCP](https://img.shields.io/badge/MCP-Compatible-10b981?style=flat-square)](glama.json)

**Windows-first desktop automation MCP server** — built around **COM UIA Tree Diffs**, **Background `PrintWindow` Capture**, **Dual Adaptive OCR (RapidOCR + WinRT)**, and **Hardened Safety Guardrails**, exposed through **three stable tools** (`desktop_observe`, `desktop_act`, `desktop_status`) to keep prompt KV caches intact across **DeepSeek Harness (DSH)**, **Antigravity (`agy`)**, **Codex**, **Trae CN**, and **Doubao**.

> **Production Support Scope (Important)**
>
> | Platform | Production Support | Verification |
> |---|---|---|
> | **Windows 10 / 11 (x64)** | **Supported (Primary Target)** | **25/25 live Windows benchmark tasks** + **20/20 headless CI unit/auth tests** + live E2E |
> | macOS | Experimental stub only | Window listing & `screencapture` only; input actions return `unsupported_on_current_host`. Not tested on macOS hardware. |
> | Linux | Experimental stub only | Basic `wmctrl`/`xdotool` wrapper; not tested on a Linux desktop. |

![Omni-Desktop-MCP v0.6.0 Sidecar & Demo Studio v2 (Synthetic Virtual Cursor + Click Ripples)](docs/media/demo.gif)

![Background UIA Operation Demo (0 focus steal)](assets/demo-background-op.gif)

---

## Verified Windows Efficiency Benchmark (Reproducible)

All figures below were measured directly on **Windows 10/11** across **25 standardized desktop subtasks** (`benchmarks/run_windows_benchmark.py` → `benchmarks/results_windows.json`), covering a 35-control WinForms app, a DPI-unaware bilingual CN/EN Tkinter window across **dual monitors (`3840×1200`, PerMonitorV2)**, an always-on-top occluding foreground cover window, and injected fault recovery.

![Windows 10/11 25-Task Benchmark Chart](assets/benchmark-uia-diff.png)

| Metric | Measured Result | Scope / Notes |
|---|---|---|
| **Task Success Rate** | **100.0% (25 / 25)** | All 5 categories: UIA & Diff, High-DPI/Multi-Monitor, CN/EN OCR, Obscured Background Ops, Fault Recovery |
| **UIA Tree Diff Token Savings** | **71.4% avg** *(48.6% – 83.8%)* | Full 35-control snapshot (`877` est. tokens) vs `observe_after="diff"` (`142 / 451 / 160` est. tokens) |
| **L1 Background Input (`0` focus steal)** | **5.0 ms** (Invoke) · **13.6 ms** (Type) | Cached STA COM handles + auto focus preservation even on focus-grabbing WinForms buttons |
| **Dual-Engine OCR Latency** | **0.2 ms** (cache hit) · **140.4 ms** (WinRT) · **1024.1 ms** (RapidOCR warm) | RapidOCR achieves exact CN/EN small-font recognition (`CLICKED:实验数据_Test_2026`); frame-hash cache skips redundant OCR |
| **Mean Single-Step Latency** | **306.1 ms** | Average across UIA L1, cross-monitor physical click (`138.3 ms`), Unicode CN/EN typing (`281.8 ms`), `find_and_act` + OCR |
| **Failure Recovery Rate** | **100.0% (4 / 4)** | `stale_snapshot` re-observe, Macro v2 `retries=2`, `condition` skip + `on_error="continue"`, `ESC` / guard recovery |

> **Complex Electron / Browser UIA Speedup**: On larger accessibility trees outside the 35-control WinForms harness, single-RPC COM `IUIAutomation.FindAllBuildCache` measured **129.8 ms vs 404.9 ms (3.1×)** on Microsoft Edge and **417.1 ms (213 elements) vs 1538.3 ms (truncated at 78, 3.7×)** on DeepSeek Harness (`Electron`).

Reproduce on your own Windows 10/11 desktop:

```powershell
python benchmarks/run_windows_benchmark.py
python benchmarks/generate_assets.py
```

---

## Core Capabilities

- **3 Stable Tools (KV-Cache Friendly)** + **Zero-Schema-Tax `omni-desktop` CLI**: `desktop_observe`, `desktop_act`, `desktop_status`, plus first-class `omni-desktop --json` CLI & stateful REPL (`windows`, `observe`, `act`, `record`, `media`, `doctor`, `ghost-cursor`).
- **Preview Protocol (`trajectory.json`)**: Producer (`record`) and Consumer (`media inspect / diff / latest`) decoupling with step-to-frame mapping, `contact_sheet.png`, and `ffprobe` metadata.
- **Fast COM UIA + Incremental Tree Diffs**: Single-RPC `IUIAutomation.FindAllBuildCache` on a dedicated STA thread (with BFS fallback) + `diff=true` returning only `+` / `~` / `-` changes.
- **Background `PrintWindow` + WGC Single-Window Capture (`capture_engine`)**: Defaults to `auto` (`PrintWindow` first for zero overhead/border, falling back to occlusion-free **Windows Graphics Capture** single-window, then screen grab), with explicit `capture_engine=auto|wgc|printwindow|screen` across MCP, CLI (`--capture-engine`), and recorder keyframes.
- **Per-Monitor DPI v2 Multi-Monitor Alignment**: Pure multi-monitor geometry helpers (`omni_desktop_mcp.backends.dpi`) preserving negative virtual-screen origins, DPI-unaware scaling correction, and accurate `MOUSEEVENTF_VIRTUALDESK` coordinate mapping.
- **Visual Local Workbench (`omni-desktop ui`)**: Zero-dependency WaveCraft-inspired workbench (`http://127.0.0.1:8780`) with **Deep Space / Emerald Aurora / Light** themes, **ZH/EN** toggle, live multi-monitor DPI map, `capture_engine` test studio, copy-ready MCP client snippets, Macro/Recorder viewer, JSONL audit filters, and plain-language Safety Policy editor.
- **Adaptive Dual-Engine OCR + Frame-Hash Micro-Cache**: Offline **RapidOCR** (`pip install "omni-desktop-mcp[full]"`) with zero-dependency **WinRT OCR** (`zh-Hans-CN` + `en-US`) fallback.
- **Icon & Canvas Grounding**: OpenCV multi-scale icon template matching (`capture_template` + `template_path`, ~15–40 ms), Set-of-Mark (`grid=true` → `target="grid:C4"`), localized `zoom_scale`, and `wait_until_stable`.
- **Macro v2 Playbooks & Rich Clipboard**: Parameterized JSON playbooks (`{{var}}`, `condition`, `retries`, `on_error="continue"`), plus `CF_HDROP` multi-file and `CF_DIB` image clipboard paste (`Ctrl+V`).
- **Remote HTTP Auth & Rotating JSONL Audit**: Streamable HTTP enforces **Bearer Token** auth + **CIDR IP allowlist** (`--allow-ips 127.0.0.1,100.64.0.0/10` for Tailscale); `~/.omni-desktop/audit/actions.jsonl` logs actions with typed text length-masked.

---

## Install

```powershell
# Core (zero-dependency Windows WinRT OCR)
pip install omni-desktop-mcp

# Recommended: full bundle (RapidOCR + OpenCV icon template matching)
pip install "omni-desktop-mcp[full]"
```

Requires **Windows 10/11**, **Python 3.10+**, and `mcp` 2.x (installed automatically along with `pywin32` and `uiautomation`).

Run directly:

```powershell
# stdio (default for local clients)
omni-desktop-mcp

# Streamable HTTP with Bearer token + Tailscale CIDR allowlist
omni-desktop-mcp --http --host 0.0.0.0 --port 8765 --token YOUR_SECRET --allow-ips 127.0.0.1,100.64.0.0/10
```

### Register with Your Clients

```powershell
omni-desktop-mcp-install          # dry-run preview (nothing written)
omni-desktop-mcp-install --apply  # backs up existing configs (*.bak-*) before writing
```

Supports Antigravity (`~/.gemini`), Codex (`~/.codex/config.toml`), Trae CN, and installs the bundled `omni-desktop-control` skill. Generic snippets are in [`clients/doubao-mcp.json`](clients/doubao-mcp.json).

### Antigravity 2.0 Native Plugin (`agy-omni-desktop`)

A full Antigravity 2.0 Sidecar + MCP + Skill plugin lives in [`antigravity-plugin/`](antigravity-plugin/README.md) (no CDP flags required):

```powershell
.\antigravity-plugin\install.bat
```

Includes a live Auxiliary Pane for background `PrintWindow` window inspection, COM UIA tree + SoM grid preview, Macro v2 dry-run/execution, and real-time JSONL safety audit logs.

### DeepSeek Harness (DSH) Bundle

Install the companion npm bundle `@yangdw2024/omni-desktop-mcp` (zero external npm runtime dependencies; includes a native Plugins configuration card using DSH theme tokens):

```powershell
pip install -U "omni-desktop-mcp[full]"
dsh plugin add @yangdw2024/omni-desktop-mcp
```

If `python` on DSH's PATH is not the environment you installed into, set `command` in the MCP client row to the absolute path of that `python.exe`.

---

## Safety Guardrails & CI

This server drives real OS input on the logged-in desktop session — treat it accordingly:

- **Dangerous Hotkey & Command Blocklist**: `Ctrl+Alt+Del`, `Ctrl+Alt+End`, `Ctrl+Shift+Esc`, `Win+L`, `Win+R`, `Win+X`, `Shift+Del`, `Alt+F4`, power/sleep single keys, and destructive `launch_app` commands (`format`, `diskpart`, `bcdedit`, `shutdown`, `regedit`) are refused by default unless `allow_dangerous=true` is explicitly provided.
- **Protected Windows & OS Security Surfaces**: Closing critical host/system processes (`DeepSeek Harness`, `explorer.exe`, `taskmgr.exe`, `svchost.exe`, `csrss.exe`, `dwm.exe`) and sending automated inputs to UAC/Credential/Logon surfaces (`consent.exe`, `CredentialUIBroker.exe`, `LogonUI.exe`) are blocked by default.
- **Sliding-Window Rate Limiter & 5s Repeat Suppression**: Throttles runaway bursts (`30` mutating actions / `10 s` by default, returning `rate_limited`) and suppresses identical blind click loops (`repeat_suppressed`).
- **Hook-Free Emergency Abort (`Esc`)**: Polls `GetAsyncKeyState(VK_ESCAPE)` at dispatch and between `batch`, `macro_run`, `drag`, and `wait_until_stable` steps — immune to wireless mouse zero-delta `WM_MOUSEMOVE` lockups.
- **Windows UIPI & HTTP Auth**: Non-elevated servers fail closed (`foreground_unavailable`) on elevated targets; `--http` enables Bearer token verification by default.

### Testing & CI

GitHub Actions (`.github/workflows/ci.yml`) runs on `windows-latest` across Python `3.11`, `3.12`, and `3.13`:

```powershell
ruff check omni_desktop_mcp tests benchmarks
pytest -v -m "not live_desktop"   # 20 headless unit, safety, macro, vision, and HTTP auth tests
pytest -v                         # full 21 tests (includes live interactive desktop E2E)
```

## License

MIT. See [LICENSE](LICENSE).

---

## Governance & Resources

- **Interactive Website**: [https://yangdw2024.github.io/omni-desktop-mcp/](https://yangdw2024.github.io/omni-desktop-mcp/)
- **Trust & Policies**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Changelog](CHANGELOG.md)
