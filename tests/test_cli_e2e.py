"""E2E and unit tests for the Agent-First `omni-desktop` CLI, stateful REPL, Preview Protocol, and guarded Douyin CLI handoff."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from omni_desktop_mcp import __version__, cli, recorder
from omni_desktop_mcp.media import ffmpeg_tools
from omni_desktop_mcp.models import Rect, WindowInfo

HAS_FFMPEG = bool(ffmpeg_tools.find_ffmpeg() and ffmpeg_tools.find_ffprobe())
FORCE_INSTALLED = os.environ.get("CLI_ANYTHING_FORCE_INSTALLED", "").strip() == "1"


def _resolve_cli_cmd() -> list[str]:
    exe = shutil.which("omni-desktop")
    if exe:
        return [exe]
    if FORCE_INSTALLED:
        raise AssertionError("CLI_ANYTHING_FORCE_INSTALLED=1 is set, but 'omni-desktop' was not found on PATH.")
    return [sys.executable, "-m", "omni_desktop_mcp.cli"]


def _make_frame(color: tuple[int, int, int], text: str, size: tuple[int, int] = (320, 200)) -> Image.Image:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 140, 96], fill=(255, 255, 255))
    draw.text((24, 38), text, fill=(10, 20, 40))
    return img


class _MockPreviewBackend:
    platform_name = "mock"

    def __init__(self, stop_flag: Path | None = None) -> None:
        self.calls = 0
        self.stop_flag = stop_flag
        self.win = WindowInfo(
            ref="w1",
            handle=777,
            title="Preview Test App",
            process_name="preview.exe",
            pid=888,
            rect=Rect(100, 50, 320, 200),
            is_foreground=True,
        )

    def health(self):
        return {"platform": "mock"}

    def is_emergency_stop_pressed(self):
        return False

    def get_screen_size(self):
        return (1920, 1080)

    def get_foreground_window(self):
        return self.win

    def resolve_window(self, q, r):
        return self.win

    def capture_image(self, window=None, region=None, background_capture=True):
        self.calls += 1
        img = _make_frame((30 * self.calls % 255, 70, 140), f"Step {self.calls}")
        if self.stop_flag is not None and self.calls >= 4:
            self.stop_flag.write_text("stop\n", encoding="utf-8")
        return img, Rect(100, 50, 320, 200)


def test_cli_json_contract_and_safety_dry_run(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("OMNI_DESKTOP_RECORDINGS_DIR", str(tmp_path / "rec"))

    code, doc = cli.execute_argv(["doctor", "--json"])
    assert code == 0
    assert doc["ok"] is True
    assert doc["data"]["version"] == __version__
    assert "douyin_open_cli" in doc["data"]["media"]["integrations"]

    code_dry, dry_ok = cli.execute_argv(["act", "click", "--window", "Demo", "--target", "grid:C4", "--dry-run", "--json"])
    assert code_dry == 0
    assert dry_ok["ok"] is True
    assert dry_ok["data"]["dry_run"] is True

    code_blk, dry_blk = cli.execute_argv(["act", "hotkey", "--keys", "ctrl,alt,del", "--dry-run", "--json"])
    assert code_blk == 1
    assert dry_blk["ok"] is False
    assert dry_blk["error"]["code"] == "safety_blocked"
    assert dry_blk["error"]["hint"]

    code_gc, gc_on = cli.execute_argv(["ghost-cursor", "on", "--json"])
    assert code_gc == 0
    assert gc_on["data"]["ghost_cursor"] is True


def test_preview_protocol_producer_consumer_and_diff(tmp_path: Path, monkeypatch) -> None:
    rec_root = tmp_path / "recordings"
    monkeypatch.setenv("OMNI_DESKTOP_RECORDINGS_DIR", str(rec_root))

    sessions = []
    for idx in (1, 2):
        sdir = rec_root / f"20261208_00000{idx}_demo_{idx}"
        sdir.mkdir(parents=True)
        stop_flag = sdir / "stop.flag"
        be = _MockPreviewBackend(stop_flag=stop_flag)

        # Simulate action events aligned with the recording timeline
        t_ev = time.time() + 0.05
        events = [
            {"t": t_ev, "kind": "caption", "text": f"Session {idx} click"},
            {"t": t_ev + 0.1, "kind": "click", "x": 200, "y": 130, "window": "preview.exe"},
        ]
        if idx == 2:
            events.append({"t": t_ev + 0.2, "kind": "hotkey", "keys": ["ctrl", "s"]})
        (sdir / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

        kf = recorder.capture_keyframe_image(
            backend=be, window="preview.exe", label=f"kf_{idx}", output_dir=sdir, base_dir=rec_root
        )
        assert kf["ok"] is True

        state = recorder.run_worker_loop(
            session_dir=sdir,
            window="preview.exe",
            fps=8,
            max_width=320,
            fmt="both",
            max_duration_sec=5,
            backend=be,
            overlay=True,
        )
        assert state["status"] == "completed"
        traj_path = sdir / "trajectory.json"
        assert traj_path.is_file()
        traj = json.loads(traj_path.read_text(encoding="utf-8"))
        assert traj["protocol"] == "omni-desktop.preview.v1"
        assert len(traj["steps"]) == len(events)
        assert len(traj["keyframes"]) == 1
        if HAS_FFMPEG:
            assert Path(traj["bundle"]["demo_mp4"]).is_file()
            assert Path(traj["bundle"]["demo_gif"]).is_file()
            assert Path(traj["bundle"]["contact_sheet_png"]).is_file()
            probe = traj["bundle"]["ffprobe"]["demo_mp4"]
            assert probe["ok"] is True
            assert probe["width"] > 0 and probe["height"] > 0
            # Verify real PNG/GIF/MP4 magic headers
            assert Path(traj["bundle"]["contact_sheet_png"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
            assert Path(traj["bundle"]["demo_gif"]).read_bytes()[:6] in (b"GIF87a", b"GIF89a")
        sessions.append(sdir)

    code_latest, latest_res = cli.execute_argv(["media", "latest", "--recordings-dir", str(rec_root), "--json"])
    assert code_latest == 0
    assert latest_res["ok"] is True
    assert latest_res["data"]["trajectory"]["session"]["session_id"] == sessions[1].name

    code_diff, diff_res = cli.execute_argv(["media", "diff", str(sessions[0]), str(sessions[1]), "--json"])
    assert code_diff == 0
    assert diff_res["ok"] is True
    assert diff_res["data"]["summary"]["steps_delta"] == 1


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for douyin preset compliance probe")
def test_douyin_delivery_guardrails_dry_run_and_yes_gate(tmp_path: Path) -> None:
    vid = tmp_path / "sample.mp4"
    frames = [(_make_frame((20, 40, 80), "Douyin Frame 1", size=(320, 200)), 200)] * 3
    mp4 = recorder.export_mp4(frames, vid)
    assert mp4["ok"] is True

    # 1. Default export --deliver-douyin stays in dry-run preview
    code, res = cli.execute_argv([
        "media", "export", "--preset", "douyin", "--input", str(vid), "--output-dir", str(tmp_path / "out"),
        "--deliver-douyin", "--json",
    ])
    assert code == 0
    assert res["ok"] is True
    douyin_file = Path(res["data"]["exports"][0]["path"])
    assert douyin_file.is_file()
    probe = ffmpeg_tools.ffprobe_info(douyin_file)
    assert probe["ok"] is True
    assert (probe["width"], probe["height"]) == (1080, 1920)
    assert res["data"]["douyin_delivery"]["dry_run"] is True
    assert res["data"]["douyin_delivery"]["compliant"] is True

    # 2. --no-dry-run without --yes must fail closed
    code_fail, res_fail = cli.execute_argv([
        "media", "export", "--preset", "douyin", "--input", str(vid), "--output-dir", str(tmp_path / "out2"),
        "--deliver-douyin", "--no-dry-run", "--json",
    ])
    assert code_fail == 1
    assert res_fail["ok"] is False
    assert res_fail["error"]["code"] == "douyin_delivery_blocked"


def test_real_cli_subprocess_and_repl_e2e(tmp_path: Path) -> None:
    cmd = _resolve_cli_cmd()
    env = {
        **os.environ,
        "OMNI_DESKTOP_SETTINGS_DIR": str(tmp_path / "settings"),
        "OMNI_DESKTOP_RECORDINGS_DIR": str(tmp_path / "rec"),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }

    # 1. Doctor --json subprocess: pure JSON on stdout, exit 0
    proc = subprocess.run([*cmd, "doctor", "--json"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["ok"] is True
    assert parsed["data"]["version"] == __version__

    # 2. Error --json subprocess: pure JSON error envelope, exit != 0
    err_proc = subprocess.run(
        [*cmd, "media", "inspect", str(tmp_path / "nonexistent_session"), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=30,
    )
    assert err_proc.returncode != 0
    err_json = json.loads(err_proc.stdout)
    assert err_json["ok"] is False
    assert err_json["error"]["code"] == "not_found"

    # 3. Stateful REPL subprocess: bind -> context -> act --dry-run -> exit
    repl_input = "bind Notepad\ncontext\nact click --target grid:B2 --dry-run\nunbind\ncontext\nexit\n"
    repl_proc = subprocess.run(
        [*cmd, "--json"],
        input=repl_input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert repl_proc.returncode == 0, repl_proc.stderr
    lines = [json.loads(line) for line in repl_proc.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 5
    assert lines[0]["data"]["bound_window"] == "Notepad"
    assert lines[1]["data"]["bound_window"] == "Notepad"
    assert lines[2]["data"]["dry_run"] is True
    assert lines[2]["data"]["window"] == "Notepad"
    assert lines[3]["data"]["bound_window"] is None
    assert lines[4]["data"]["bound_window"] is None
