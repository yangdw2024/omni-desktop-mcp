"""Tests for the zero-dependency local visual workbench UI (`omni-desktop ui`)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from omni_desktop_mcp import cli
from omni_desktop_mcp.models import Rect, WindowInfo
from omni_desktop_mcp.server import OmniDesktopController
from omni_desktop_mcp.workbench import create_server


def _sample_img(w: int = 320, h: int = 180) -> Image.Image:
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = (np.arange(w) % 256).astype(np.uint8)
    arr[:, :, 1] = (np.arange(h) % 256).astype(np.uint8)[:, None]
    arr[:, :, 2] = 160
    return Image.fromarray(arr)


def _sample_window() -> WindowInfo:
    return WindowInfo(
        ref="w1",
        handle=1001,
        title="Workbench Test Window",
        process_name="demo.exe",
        pid=42,
        rect=Rect(0, 0, 320, 180),
        is_foreground=True,
        is_minimized=False,
        is_maximized=False,
        is_visible=True,
        dpi_scale=1.25,
    )


class _StubBackend:
    platform_name = "windows"
    last_capture_note = "wgc_single_window"
    last_ocr_meta: dict[str, object] = {}

    def __init__(self) -> None:
        self.win = _sample_window()
        self.seen_engines: list[str] = []

    def health(self) -> dict[str, object]:
        return {
            "platform": "windows",
            "status": "ready",
            "dpi_awareness": "PerMonitorV2",
            "virtual_screen": {"x": 0, "y": 0, "width": 3840, "height": 1200},
            "monitors": [
                {"index": 1, "x": 0, "y": 0, "width": 1920, "height": 1080, "dpi_x": 96, "dpi_y": 96, "scale": 1.0, "is_primary": True},
                {"index": 2, "x": 1920, "y": 0, "width": 1920, "height": 1200, "dpi_x": 120, "dpi_y": 120, "scale": 1.25, "is_primary": False},
            ],
            "wgc_single_window": True,
            "background_capture": "PrintWindow + WGC single-window",
            "ocr_engines": {"rapidocr": True, "winrt": True},
            "vision_template_matching": True,
            "rich_clipboard": True,
        }

    def list_windows(self) -> list[WindowInfo]:
        return [self.win]

    def resolve_window(self, query, alias_resolver):
        if str(query) in {"1001", "w1", "demo"}:
            return self.win
        return None

    def capture_image(self, window=None, region=None, background_capture=True, capture_engine="auto"):
        self.seen_engines.append(capture_engine)
        return _sample_img(320, 180), self.win.rect


def _http_get(url: str) -> tuple[int, str, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read().decode("utf-8")


def _http_post(url: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_workbench_refuses_non_loopback_host() -> None:
    with pytest.raises(ValueError, match="loopback"):
        create_server(host="0.0.0.0", port=0)


def test_workbench_endpoints_and_capture_validation(tmp_path: Path, monkeypatch) -> None:
    # Isolate user policy file inside tmp_path so tests never touch ~/.omni-desktop
    monkeypatch.setattr("omni_desktop_mcp.safety.default_policy_path", lambda: tmp_path / "policy.json")
    monkeypatch.setattr("omni_desktop_mcp.workbench.load_user_policy", __import__("omni_desktop_mcp.safety", fromlist=["load_user_policy"]).load_user_policy)
    monkeypatch.setattr("omni_desktop_mcp.workbench.save_user_policy", __import__("omni_desktop_mcp.safety", fromlist=["save_user_policy"]).save_user_policy)

    backend = _StubBackend()
    ctrl = OmniDesktopController(backend=backend, macro_dir=tmp_path / "macros", audit_dir=tmp_path / "audit")
    server = create_server(host="127.0.0.1", port=0, controller=ctrl)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        # 1. HTML index
        code, ctype, html = _http_get(f"{base}/")
        assert code == 200
        assert "text/html" in ctype
        assert "Omni-Desktop" in html
        assert "capture_engine" in html

        # 2. Health
        code, _, raw = _http_get(f"{base}/api/health")
        assert code == 200
        health = json.loads(raw)
        assert health["ok"] is True
        assert health["backend"]["wgc_single_window"] is True
        assert len(health["backend"]["monitors"]) == 2
        assert health["valid_capture_engines"] == ["auto", "wgc", "printwindow", "screen"]

        # 3. Windows
        code, _, raw = _http_get(f"{base}/api/windows")
        assert code == 200
        wins = json.loads(raw)
        assert wins["count"] == 1
        assert wins["windows"][0]["dpi_scale"] == 1.25

        # 4. Clients
        code, _, raw = _http_get(f"{base}/api/clients")
        assert code == 200
        clients = json.loads(raw)
        ids = {c["id"] for c in clients["clients"]}
        assert {"antigravity", "claude", "cursor", "opencode", "dsh", "gemini", "codex"} <= ids

        # 5. Audit / Macros / Recordings
        for route in ("/api/audit?limit=10", "/api/macros", "/api/recordings"):
            code, _, raw = _http_get(f"{base}{route}")
            assert code == 200
            assert json.loads(raw)["ok"] is True

        # 6. Capture validation + real success
        code, err = _http_post(f"{base}/api/capture", {"capture_engine": "bogus"})
        assert code == 400
        assert err["error_code"] == "invalid_capture_engine"

        code, err = _http_post(f"{base}/api/capture", {"capture_engine": "wgc", "handle": 999999})
        assert code == 404
        assert err["error_code"] == "window_not_found"

        code, cap = _http_post(f"{base}/api/capture", {"capture_engine": "wgc", "handle": 1001})
        assert code == 200
        assert cap["ok"] is True
        assert cap["capture_engine"] == "wgc"
        assert cap["capture_note"] == "wgc_single_window"
        assert cap["data_url"].startswith("data:image/png;base64,")
        assert backend.seen_engines == ["wgc"]

        # 7. Policy GET + POST roundtrip
        code, _, raw = _http_get(f"{base}/api/policy")
        assert code == 200
        code, updated = _http_post(
            f"{base}/api/policy",
            {
                "confirm_text_input": True,
                "blocked_processes": "keepass.exe, 1password.exe",
                "sensitive_button_keywords": "delete, 支付",
            },
        )
        assert code == 200
        assert updated["user_policy"]["confirm_text_input"] is True
        assert updated["user_policy"]["blocked_processes"] == ["keepass.exe", "1password.exe"]

        # 8. Unknown route -> 404
        code, _, _ = _http_get(f"{base}/api/does-not-exist")
        assert code == 404
    finally:
        server.shutdown()
        server.server_close()
        th.join(timeout=2)


def test_cli_ui_subcommand_parses() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["ui", "--port", "9123", "--no-open"])
    assert args._subcmd == "ui"
    assert args.host == "127.0.0.1"
    assert args.port == 9123
    assert args.no_open is True
