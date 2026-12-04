"""Headless tests for Sidecar JSON CLI bridge, Antigravity safety guard, and client installer."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from omni_desktop_mcp.install_clients import plan_json
from omni_desktop_mcp.safety import PROTECTED_PROCESS_KEYWORDS, SafetyGuard
from omni_desktop_mcp.sidecar_bridge import main as bridge_main
from omni_desktop_mcp.sidecar_bridge import run_cli


def test_antigravity_host_process_is_protected() -> None:
    assert "antigravity.exe" in PROTECTED_PROCESS_KEYWORDS
    guard = SafetyGuard()
    err = guard.check_window_close("Antigravity.exe", "Antigravity")
    assert err is not None
    assert "protected" in err.lower()


def test_sidecar_bridge_health_outputs_valid_json(capsys) -> None:
    rc = bridge_main(["health"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    data = json.loads(out)
    assert data["ok"] is True
    assert "health" in data
    assert "policy" in data
    assert data["python_version"] == sys.version.split()[0]
    assert "antigravity.exe" in data["policy"]["protected_processes"]


def test_sidecar_bridge_rejects_macro_path_traversal(capsys) -> None:
    rc = bridge_main(["macro-run", "--name", "../evil"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    data = json.loads(out)
    assert data["ok"] is False
    assert "invalid_macro_name" in data["error"]


def test_sidecar_bridge_macro_dry_run_and_delete(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_MACRO_DIR", str(tmp_path / "macros"))
    monkeypatch.setenv("OMNI_DESKTOP_AUDIT_DIR", str(tmp_path / "audit"))
    macro_file = tmp_path / "macros" / "demo_flow.json"
    macro_file.parent.mkdir(parents=True, exist_ok=True)
    macro_file.write_text(
        json.dumps(
            {
                "name": "demo_flow",
                "description": "Test flow",
                "params": ["target_win"],
                "steps": [{"action": "wait_for", "window": "{{target_win}}", "timeout_sec": 1}],
            }
        ),
        encoding="utf-8",
    )

    dry_res = run_cli(["macro-run", "--name", "demo_flow", "--vars-json", '{"target_win":"Notepad"}'])
    assert dry_res["ok"] is True
    rendered = json.loads(dry_res["result"]["details"]["rendered_steps"])
    assert rendered[0]["window"] == "Notepad"

    del_res = run_cli(["macro-delete", "--name", "demo_flow"])
    assert del_res["ok"] is True
    assert not macro_file.exists()


def test_install_clients_plan_json_targets_gemini_config(tmp_path: Path) -> None:
    cfg_dir = tmp_path / ".gemini" / "config"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "mcp_config.json"
    status, data = plan_json(cfg_file)
    assert status == "update"
    assert data is not None
    assert "omni-desktop" in data["mcpServers"]
