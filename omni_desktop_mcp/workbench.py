"""Zero-dependency local web workbench server for Omni-Desktop-MCP (`omni-desktop ui`).

Binds to loopback (127.0.0.1) by default and serves a WaveCraft-inspired visual control
workbench backed by real OmniDesktopController / backend / audit / macro / policy APIs.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from omni_desktop_mcp import __version__
from omni_desktop_mcp.backends.base import (
    VALID_CAPTURE_ENGINES,
    backend_supports_capture_engine,
    normalize_capture_engine,
)
from omni_desktop_mcp.install_clients import server_entry
from omni_desktop_mcp.media.ffmpeg_tools import doctor as media_doctor
from omni_desktop_mcp.models import Rect
from omni_desktop_mcp.recorder import get_recording_status, list_recordings
from omni_desktop_mcp.safety import SafetyGuard, UserPolicyConfig, load_user_policy, save_user_policy
from omni_desktop_mcp.server import OmniDesktopController

UI_DIR = Path(__file__).resolve().parent / "ui"
INDEX_HTML = UI_DIR / "index.html"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def build_client_snippets() -> list[dict[str, Any]]:
    """Build copy-ready MCP config snippets using the real detected Python/CLI entrypoints."""
    entry = server_entry()
    cmd = entry["command"]
    args = entry["args"]
    env = entry.get("env", {})

    mcp_json = json.dumps({"mcpServers": {"omni-desktop": entry}}, ensure_ascii=False, indent=2)
    opencode_json = json.dumps(
        {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "omni-desktop": {
                    "type": "local",
                    "command": [cmd, *args],
                    "enabled": True,
                    "environment": env,
                }
            },
        },
        ensure_ascii=False,
        indent=2,
    )
    args_toml = ", ".join(f'"{a}"' for a in args)
    env_toml = "\n".join(f'{k} = "{v}"' for k, v in env.items())
    codex_toml = (
        "[mcp_servers.omni_desktop]\n"
        f'command = "{cmd}"\n'
        f"args = [{args_toml}]\n"
        "startup_timeout_sec = 30\n"
        "\n[mcp_servers.omni_desktop.env]\n"
        f"{env_toml}"
    )

    return [
        {
            "id": "antigravity",
            "name": "Antigravity",
            "configPath": "~/.gemini/config/mcp_config.json",
            "format": "json",
            "snippet": mcp_json,
            "note_en": "Also supports native sidecar plugin via install.bat.",
            "note_zh": "也支持通过 install.bat 安装原生 Sidecar 插件。",
        },
        {
            "id": "claude",
            "name": "Claude Desktop",
            "configPath": "%APPDATA%\\Claude\\claude_desktop_config.json",
            "format": "json",
            "snippet": mcp_json,
            "note_en": "Restart Claude Desktop after saving.",
            "note_zh": "保存后重启 Claude Desktop 生效。",
        },
        {
            "id": "cursor",
            "name": "Cursor",
            "configPath": "~/.cursor/mcp.json",
            "format": "json",
            "snippet": mcp_json,
            "note_en": "Reload MCP servers in Cursor Settings.",
            "note_zh": "在 Cursor 设置中重新加载 MCP 服务。",
        },
        {
            "id": "gemini",
            "name": "Gemini CLI",
            "configPath": "~/.gemini/settings.json",
            "format": "json",
            "snippet": mcp_json,
            "note_en": "Works out of the box with stdio transport.",
            "note_zh": "默认通过 stdio 传输即插即用。",
        },
        {
            "id": "opencode",
            "name": "OpenCode",
            "configPath": "opencode.json",
            "format": "json",
            "snippet": opencode_json,
            "note_en": "Uses OpenCode's local array command schema.",
            "note_zh": "使用 OpenCode 的本地命令数组配置格式。",
        },
        {
            "id": "dsh",
            "name": "DSH",
            "configPath": "Plugins -> @yangdw2024/omni-desktop-mcp",
            "format": "json",
            "snippet": mcp_json,
            "note_en": "Or install via DSH plugin bundle.",
            "note_zh": "也可直接通过 DSH 插件包一键安装。",
        },
        {
            "id": "codex",
            "name": "Codex CLI",
            "configPath": "~/.codex/config.toml",
            "format": "toml",
            "snippet": codex_toml,
            "note_en": "TOML section with UTF-8 env enforced.",
            "note_zh": "TOML 配置段，已自动开启 UTF-8 编码。",
        },
    ]


class WorkbenchState:
    """Thread-safe container holding the controller backing the workbench HTTP routes."""

    def __init__(self, controller: OmniDesktopController | None = None) -> None:
        self.controller = controller or OmniDesktopController()
        self.lock = threading.Lock()

    def health_payload(self) -> dict[str, Any]:
        health = self.controller.backend.health()
        try:
            media = media_doctor()
        except Exception as exc:
            media = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "version": __version__,
            "python": sys.executable,
            "platform": self.controller.backend.platform_name,
            "valid_capture_engines": list(VALID_CAPTURE_ENGINES),
            "backend": health,
            "media": media,
        }

    def windows_payload(self) -> dict[str, Any]:
        wins = self.controller.backend.list_windows()
        items = []
        for idx, w in enumerate(wins, start=1):
            items.append(
                {
                    "ref": w.ref or f"w{idx}",
                    "handle": w.handle,
                    "title": w.title,
                    "process_name": w.process_name,
                    "pid": w.pid,
                    "rect": w.rect.to_dict(),
                    "dpi_scale": w.dpi_scale,
                    "is_foreground": w.is_foreground,
                    "is_minimized": w.is_minimized,
                    "is_maximized": w.is_maximized,
                }
            )
        return {"ok": True, "count": len(items), "windows": items}

    def capture_payload(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raw_engine = body.get("capture_engine", "auto")
        try:
            engine = normalize_capture_engine(raw_engine)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "invalid_capture_engine", "error": str(exc)}

        handle = body.get("handle")
        window_query = body.get("window")
        target = int(handle) if handle is not None and str(handle).strip() != "" else window_query
        win = None
        if target is not None and str(target).strip() != "":
            win = self.controller.backend.resolve_window(target, self.controller.store.resolve_window_ref)
            if win is None:
                return HTTPStatus.NOT_FOUND, {
                    "ok": False,
                    "error_code": "window_not_found",
                    "error": f"Could not match window '{target}'.",
                }
        elif engine != "screen":
            wins = [w for w in self.controller.backend.list_windows() if not w.is_minimized]
            win = wins[0] if wins else None

        reg: Rect | None = None
        raw_reg = body.get("region")
        if isinstance(raw_reg, dict) and all(k in raw_reg for k in ("x", "y", "width", "height")):
            reg = Rect(int(raw_reg["x"]), int(raw_reg["y"]), int(raw_reg["width"]), int(raw_reg["height"]))

        max_width = max(320, min(2560, int(body.get("max_width", 1440))))
        t0 = time.perf_counter()
        with self.lock:
            if backend_supports_capture_engine(self.controller.backend):
                img, origin = self.controller.backend.capture_image(
                    window=win,
                    region=reg,
                    background_capture=(engine != "screen"),
                    capture_engine=engine,
                )
            else:
                img, origin = self.controller.backend.capture_image(
                    window=win,
                    region=reg,
                    background_capture=(engine != "screen"),
                )
            capture_note = getattr(self.controller.backend, "last_capture_note", "")
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        orig_size = [img.width, img.height]
        preview = img
        if preview.width > max_width:
            ratio = max_width / preview.width
            preview = preview.resize((max_width, max(1, int(round(preview.height * ratio)))))
        buf = io.BytesIO()
        preview.save(buf, format="PNG", optimize=False)
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        return HTTPStatus.OK, {
            "ok": True,
            "capture_engine": engine,
            "capture_note": capture_note or engine,
            "elapsed_ms": elapsed_ms,
            "image_size": orig_size,
            "preview_size": [preview.width, preview.height],
            "origin": origin.to_dict(),
            "window": (
                {
                    "handle": win.handle,
                    "title": win.title,
                    "process_name": win.process_name,
                    "dpi_scale": win.dpi_scale,
                }
                if win is not None
                else None
            ),
            "data_url": data_url,
        }

    def policy_payload(self) -> dict[str, Any]:
        cfg = load_user_policy()
        return {
            "ok": True,
            "user_policy": cfg.to_dict(),
            "effective_policy": self.controller.guard.describe_policy(),
        }

    def update_policy(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if body.get("reset"):
            cfg = UserPolicyConfig()
        else:
            cfg = load_user_policy()
            if "confirm_text_input" in body:
                cfg.confirm_text_input = bool(body["confirm_text_input"])
            for key in ("blocked_processes", "allowed_processes", "sensitive_button_keywords"):
                if key in body:
                    val = body[key]
                    if isinstance(val, str):
                        setattr(cfg, key, [s.strip() for s in val.split(",") if s.strip()])
                    elif isinstance(val, list):
                        setattr(cfg, key, [str(s).strip() for s in val if str(s).strip()])
                    else:
                        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid type for {key}"}
        saved_path = save_user_policy(cfg)
        self.controller.guard = SafetyGuard()
        return HTTPStatus.OK, {
            "ok": True,
            "saved_path": str(saved_path),
            "user_policy": cfg.to_dict(),
            "effective_policy": self.controller.guard.describe_policy(),
        }


def make_handler(state: WorkbenchState) -> type[BaseHTTPRequestHandler]:
    class WorkbenchHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ValueError("Request body too large.")
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("JSON object expected.")
            return data

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            try:
                if path in {"/", "/index.html"}:
                    if not INDEX_HTML.exists():
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "UI template missing."})
                        return
                    self._send_html(INDEX_HTML.read_text(encoding="utf-8"))
                    return
                if path == "/api/health":
                    self._send_json(HTTPStatus.OK, state.health_payload())
                    return
                if path == "/api/windows":
                    self._send_json(HTTPStatus.OK, state.windows_payload())
                    return
                if path == "/api/clients":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "server_entry": server_entry(),
                            "clients": build_client_snippets(),
                        },
                    )
                    return
                if path == "/api/audit":
                    try:
                        limit = max(1, min(200, int((qs.get("limit") or ["50"])[0])))
                    except ValueError:
                        limit = 50
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "entries": state.controller.audit.recent(limit=limit)},
                    )
                    return
                if path == "/api/macros":
                    items = state.controller.macros.list_macros()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "macro_dir": str(state.controller.macros.directory),
                            "count": len(items),
                            "macros": items,
                        },
                    )
                    return
                if path == "/api/recordings":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "active": get_recording_status(), **list_recordings()},
                    )
                    return
                if path == "/api/policy":
                    self._send_json(HTTPStatus.OK, state.policy_payload())
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            try:
                body = self._read_json()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            try:
                if path == "/api/capture":
                    code, payload = state.capture_payload(body)
                    self._send_json(code, payload)
                    return
                if path == "/api/policy":
                    code, payload = state.update_policy(body)
                    self._send_json(code, payload)
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    return WorkbenchHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8780,
    controller: OmniDesktopController | None = None,
) -> ThreadingHTTPServer:
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"Workbench UI binds to loopback only; refused host {host!r}.")
    state = WorkbenchState(controller=controller)
    return ThreadingHTTPServer((host, int(port)), make_handler(state))


def serve_workbench(host: str = "127.0.0.1", port: int = 8780, open_browser: bool = True) -> int:
    server = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"Omni-Desktop Workbench running at {url} (Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Launch the local Omni-Desktop-MCP visual workbench UI.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8780)
    p.add_argument("--no-open", action="store_true", help="Do not auto-open browser.")
    args = p.parse_args(argv)
    return serve_workbench(host=args.host, port=args.port, open_browser=not args.no_open)


if __name__ == "__main__":
    raise SystemExit(main())
