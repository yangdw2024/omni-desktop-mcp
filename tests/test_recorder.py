"""Headless unit tests for Demo Studio window recording, dedup, GIF/MP4 export, and keyframes."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from omni_desktop_mcp.models import Rect, WindowInfo
from omni_desktop_mcp.recorder import (
    capture_keyframe_image,
    deduplicate_frames,
    export_gif,
    export_mp4,
    ffmpeg_available,
    list_recordings,
    run_worker_loop,
    write_readme_snippet,
)
from omni_desktop_mcp.server import OmniDesktopController


def _make_frame(color: tuple[int, int, int], text: str, size: tuple[int, int] = (321, 201)) -> Image.Image:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 120, 90], fill=(255, 255, 255))
    draw.text((28, 36), text, fill=(0, 0, 0))
    return img


def test_deduplicate_frames_merges_static_and_caps_duration() -> None:
    f1 = _make_frame((10, 20, 30), "A")
    f2 = _make_frame((10, 20, 30), "A")
    f3 = _make_frame((40, 80, 120), "B")
    deduped = deduplicate_frames([(f1, 200), (f2, 200), (f3, 200)], max_frame_duration_ms=350)
    assert len(deduped) == 2
    assert deduped[0][1] == 350
    assert deduped[1][1] == 200


def test_export_gif_mp4_and_readme_snippet(tmp_path: Path) -> None:
    frames = [(_make_frame((15, 25, 45), "Step 1"), 250), (_make_frame((35, 90, 140), "Step 2"), 250)]
    gif_info = export_gif(frames, tmp_path / "demo.gif")
    assert gif_info["ok"] is True
    assert Path(gif_info["path"]).is_file()
    assert gif_info["frames"] == 2

    mp4_info = export_mp4(frames, tmp_path / "demo.mp4")
    if ffmpeg_available():
        assert mp4_info["ok"] is True
        assert Path(mp4_info["path"]).is_file()
        assert mp4_info["width"] % 2 == 0
        assert mp4_info["height"] % 2 == 0
    else:
        assert mp4_info.get("skipped") is True

    snippet = write_readme_snippet(tmp_path, gif_info, mp4_info, [{"path": str(tmp_path / "kf_01.png"), "label": "Main"}])
    txt = snippet.read_text(encoding="utf-8")
    assert "![Demo](demo.gif)" in txt
    assert "![Main](kf_01.png)" in txt


class _MockCaptureBackend:
    platform_name = "mock"

    def __init__(self, stop_flag: Path | None = None) -> None:
        self.calls = 0
        self.stop_flag = stop_flag
        self.win = WindowInfo(
            ref="w1",
            handle=4242,
            title="Demo App",
            process_name="demo.exe",
            pid=999,
            rect=Rect(0, 0, 320, 200),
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
        img = _make_frame((20 * self.calls % 255, 60, 120), f"F{self.calls}", size=(320, 200))
        if self.stop_flag is not None and self.calls >= 3:
            self.stop_flag.write_text("stop\n", encoding="utf-8")
        return img, Rect(0, 0, 320, 200)


def test_worker_loop_and_keyframe_and_controller(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OMNI_DESKTOP_RECORDINGS_DIR", str(tmp_path))
    session_dir = tmp_path / "20261204_test_demo"
    session_dir.mkdir(parents=True)
    stop_flag = session_dir / "stop.flag"
    be = _MockCaptureBackend(stop_flag=stop_flag)

    kf = capture_keyframe_image(
        backend=be,
        window="demo.exe",
        label="01_overview",
        output_dir=session_dir,
        grid=True,
        caption=True,
        base_dir=tmp_path,
    )
    assert kf["ok"] is True
    assert Path(kf["keyframe"]["path"]).is_file()

    state = run_worker_loop(
        session_dir=session_dir,
        window="demo.exe",
        fps=15,
        max_width=640,
        fmt="gif",
        max_duration_sec=10,
        backend=be,
    )
    assert state["status"] == "completed"
    assert state["outputs"]["gif"]["ok"] is True
    assert Path(state["outputs"]["readme_snippet"]).is_file()

    listing = list_recordings(base_dir=tmp_path)
    assert listing["count"] == 1
    assert listing["sessions"][0]["session_id"] == "20261204_test_demo"

    ctrl = OmniDesktopController(backend=_MockCaptureBackend(), macro_dir=tmp_path / "m", audit_dir=tmp_path / "a")  # type: ignore[arg-type]
    act_res = ctrl.act(action="record_keyframe", window="demo.exe", label="ctrl_kf", output_dir=str(session_dir))
    assert act_res.ok is True
    status_rec = json.loads(ctrl.status("recordings"))
    assert status_rec["count"] >= 1
