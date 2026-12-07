"""Unit tests for the Demo Studio v2 media engine: presets, overlay, action events, streaming encode, exports."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from omni_desktop_mcp import action_events, recorder
from omni_desktop_mcp.media import ffmpeg_tools
from omni_desktop_mcp.media.overlay import OverlayRenderer, OverlayStyle, Timeline, load_events, write_srt
from omni_desktop_mcp.media.pipeline import RawStreamEncoder, compose, export_preset, fit_size
from omni_desktop_mcp.media.presets import PRESETS, check, get_preset, parse_preset_list

HAS_FFMPEG = bool(ffmpeg_tools.find_ffmpeg() and ffmpeg_tools.find_ffprobe())
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")


# ----------------------------------------------------------------------------------- presets


def test_preset_lookup_and_parsing() -> None:
    assert get_preset("GitHub-GIF").kind == "gif"
    assert [p.name for p in parse_preset_list("github-gif, douyin;github-gif")] == ["github-gif", "douyin"]
    with pytest.raises(KeyError):
        get_preset("myspace")


def test_check_reports_each_violation() -> None:
    p = PRESETS["github-mp4"]
    good = {"ok": True, "width": 1280, "height": 720, "fps": 30.0, "size_bytes": 2_000_000, "duration_sec": 12.0, "codec": "h264", "pix_fmt": "yuv420p"}
    assert check(good, p) == []
    bad = dict(good, width=2561, fps=60.0, size_bytes=20 * 1024 * 1024, codec="hevc", pix_fmt="yuv444p")
    issues = " | ".join(check(bad, p))
    for needle in ("exceeds 1920x1080", "fps 60.0", "MB exceeds 10 MB", "not h264", "not yuv420p", "odd frame"):
        assert needle in issues
    vertical = PRESETS["douyin"]
    assert check(dict(good, width=1080, height=1920), vertical) == []
    assert "canvas" in check(good, vertical)[0]


def test_fit_size_keeps_even_dimensions() -> None:
    assert fit_size(1919, 1081, 960, 2000) == (960, 540)
    assert fit_size(641, 361, 4000, 4000) == (640, 360)


# ----------------------------------------------------------------------------------- overlay


def _timeline(t0: float = 1000.0) -> Timeline:
    # captured area: screen (100, 50) size 800x600, frames 400x300 (scale 0.5); window moves at frame 30
    return Timeline(t0=t0, fps=10, frame_w=400, frame_h=300, geometry=[(0, 100, 50, 800, 600), (30, 300, 50, 800, 600)])


def test_timeline_maps_screen_to_frame_and_follows_window_moves() -> None:
    tl = _timeline()
    assert tl.to_frame(0, 500, 350) == (200.0, 150.0)
    assert tl.to_frame(29, 500, 350) == (200.0, 150.0)
    assert tl.to_frame(30, 500, 350) == (100.0, 150.0)
    assert tl.frame_index(1001.0) == 10
    assert tl.source_size(31) == (800, 600)


def test_cursor_glides_and_arrives_on_time() -> None:
    tl = _timeline()
    events = [{"t": 1001.0, "kind": "click", "x": 500, "y": 350}, {"t": 1002.0, "kind": "click", "x": 260, "y": 130, "tw": 40, "th": 20}]
    r = OverlayRenderer(events, tl, 400, 300, OverlayStyle(zoom=True))
    assert r.cursor_at(1001.0) == pytest.approx((200.0, 150.0))
    assert r.cursor_at(1002.0) == pytest.approx((80.0, 40.0))
    mid = r.cursor_at(1001.85)
    assert 80.0 < mid[0] < 200.0  # gliding between the two targets
    assert r.cursor_at(1005.0) == pytest.approx((80.0, 40.0))
    assert r.zoom_at(1002.0) > 1.5
    assert r.zoom_at(1010.0) == 1.0


def test_large_type_targets_do_not_zoom() -> None:
    tl = _timeline()
    events = [{"t": 1001.0, "kind": "type", "x": 300, "y": 200, "text": "hello", "tw": 700, "th": 500}]
    r = OverlayRenderer(events, tl, 400, 300, OverlayStyle(zoom=True))
    assert r.zoom_at(1001.0) == 1.0


def test_render_paints_cursor_ripple_keys_and_caption() -> None:
    tl = _timeline()
    events = [
        {"t": 1000.5, "kind": "caption", "text": "Step 1 · 打开设置"},
        {"t": 1001.0, "kind": "click", "x": 500, "y": 350},
        {"t": 1001.1, "kind": "hotkey", "keys": ["ctrl", "s"]},
    ]
    r = OverlayRenderer(events, tl, 400, 300)
    blank = Image.new("RGB", (400, 300), (255, 255, 255))
    out = r.render(blank.copy(), 1001.2)
    diff = [(x, y) for x in range(0, 400, 4) for y in range(0, 300, 4) if out.getpixel((x, y)) != (255, 255, 255)]
    assert any(abs(x - 200) < 30 and abs(y - 150) < 30 for x, y in diff), "cursor/ripple missing near click"
    assert any(y > 230 for _, y in diff), "caption missing at bottom"
    assert any(x > 280 and y < 60 for x, y in diff), "key HUD missing at top-right"


def test_events_and_srt_roundtrip(tmp_path: Path) -> None:
    lines = [{"t": 1001.0, "kind": "caption", "text": "First"}, {"t": 1003.5, "kind": "caption", "text": "Second"}, {"kind": "broken"}]
    (tmp_path / "events.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    events = load_events(tmp_path)
    assert [e["text"] for e in events] == ["First", "Second"]
    srt = write_srt(events, 1000.0, tmp_path / "c.srt", duration_sec=5.0)
    text = srt.read_text(encoding="utf-8")
    assert "00:00:01,000 --> 00:00:03,500" in text
    assert "00:00:03,500 --> 00:00:05,000" in text


# ----------------------------------------------------------------------------------- action events


def test_emit_writes_only_while_recording(tmp_path: Path) -> None:
    session = tmp_path / "s1"
    session.mkdir()
    (tmp_path / "active_session.json").write_text(json.dumps({"session_dir": str(session)}), encoding="utf-8")
    (session / "state.json").write_text(json.dumps({"status": "recording"}), encoding="utf-8")
    action_events._session_cache.update(ptr_mtime=None, session_dir=None, checked=0.0)
    seen: list[dict] = []
    action_events.add_listener(seen.append)
    try:
        ev = action_events.emit_action_event("click", point=(10, 20), delivery="background", target_size=(30, 12), base_dir=tmp_path)
        assert ev is not None and seen and seen[-1]["kind"] == "click"
        logged = [json.loads(x) for x in (session / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert logged[0]["x"] == 10 and logged[0]["tw"] == 30 and logged[0]["delivery"] == "background"

        (session / "state.json").write_text(json.dumps({"status": "encoding"}), encoding="utf-8")
        action_events._session_cache.update(ptr_mtime=None, session_dir=None, checked=0.0)
        action_events.emit_action_event("click", point=(1, 1), base_dir=tmp_path)
        assert len((session / "events.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    finally:
        action_events.remove_listener(seen.append)


# ----------------------------------------------------------------------------------- encode + export


def _frame(i: int, w: int = 320, h: int = 240) -> bytes:
    img = Image.new("RGB", (w, h), (20 + i * 7 % 200, 40, 90))
    ImageDraw.Draw(img).rectangle([10 + i * 3, 20, 60 + i * 3, 70], fill=(255, 255, 255))
    return img.tobytes()


@needs_ffmpeg
def test_stream_compose_and_presets(tmp_path: Path) -> None:
    master = tmp_path / "master.mp4"
    enc = RawStreamEncoder(master, 320, 240, 10, pix_fmt="rgb24", quality="master")
    for i in range(30):
        enc.write(_frame(i))
    res = enc.close()
    assert res["ok"], res
    info = ffmpeg_tools.ffprobe_info(master)
    assert (info["width"], info["height"]) == (320, 240)
    assert info["duration_sec"] == pytest.approx(3.0, abs=0.15)

    tl = Timeline(t0=500.0, fps=10, frame_w=320, frame_h=240, geometry=[(0, 0, 0, 320, 240)])
    events = [{"t": 501.0, "kind": "click", "x": 160, "y": 120}, {"t": 501.5, "kind": "caption", "text": "Hello"}]
    demo = tmp_path / "demo.mp4"
    comp = compose(master, demo, OverlayRenderer(events, tl, 320, 240), fps=10, out_size=(320, 240), t0=500.0)
    assert comp["ok"] and comp["frames"] == 30, comp
    assert compose(demo, demo, None, fps=10, out_size=(320, 240), t0=0)["error"] == "refusing_to_overwrite_input"

    gif = export_preset(demo, get_preset("github-gif"), tmp_path, sheet=False)
    assert gif["ok"], gif
    assert gif["probe"]["codec"] == "gif"
    vertical = export_preset(demo, get_preset("douyin"), tmp_path)
    assert vertical["ok"], vertical
    assert (vertical["probe"]["width"], vertical["probe"]["height"]) == (1080, 1920)
    assert Path(vertical["contact_sheet"]).is_file()
    dry = export_preset(demo, get_preset("bilibili"), tmp_path, dry_run=True)
    assert dry["dry_run"] and not Path(dry["output"]).exists()


def test_doctor_reports_without_crashing() -> None:
    rep = ffmpeg_tools.doctor()
    assert "fixes" in rep and "ffmpeg" in rep


# ----------------------------------------------------------------------------------- recorder integration


class _Backend:
    platform_name = "mock"

    def __init__(self, stop_flag: Path, frames: int = 4) -> None:
        from omni_desktop_mcp.models import Rect, WindowInfo

        self.calls, self.stop_flag, self.frames = 0, stop_flag, frames
        self.win = WindowInfo(ref="w1", handle=1, title="Mock", process_name="mock.exe", pid=1, rect=Rect(0, 0, 320, 240))
        self._rect = Rect

    def resolve_window(self, q, r):
        return self.win

    def get_foreground_window(self):
        return self.win

    def capture_image(self, window=None, region=None, background_capture=True):
        self.calls += 1
        if self.calls >= self.frames:
            self.stop_flag.write_text("stop", encoding="utf-8")
        img = Image.frombytes("RGB", (320, 240), _frame(self.calls))
        return img, self._rect(0, 0, 320, 240)


def test_worker_without_ffmpeg_falls_back_to_pil_gif(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(recorder, "ffmpeg_available", lambda: None)
    session = tmp_path / "sess"
    session.mkdir()
    state = recorder.run_worker_loop(session_dir=session, window="mock", fps=10, fmt="both", backend=_Backend(session / "stop.flag"))
    assert state["status"] == "completed", state
    assert state["outputs"]["gif"]["ok"] is True
    assert state["outputs"]["mp4"]["skipped"] is True


@needs_ffmpeg
def test_worker_streams_and_overlays_logged_actions(tmp_path: Path) -> None:
    session = tmp_path / "sess"
    session.mkdir()
    (session / "events.jsonl").write_text(json.dumps({"t": time.time() + 0.05, "kind": "click", "x": 100, "y": 100}) + "\n", encoding="utf-8")
    state = recorder.run_worker_loop(
        session_dir=session, window="mock", fps=20, fmt="both", backend=_Backend(session / "stop.flag", frames=12),
        presets=["github-mp4"],
    )
    assert state["status"] == "completed", state
    outs = state["outputs"]
    assert outs["mp4"]["overlay"] is True and outs["mp4"]["events"] == 1
    assert outs["gif"]["ok"] and outs["exports"][0]["ok"]
    assert Path(outs["contact_sheet"]).is_file()
    timeline = json.loads((session / "timeline.json").read_text(encoding="utf-8"))
    assert timeline["fps"] == 20 and timeline["frame_w"] == 320


def test_export_session_and_caption_errors(tmp_path: Path) -> None:
    assert recorder.export_session("nope", base_dir=tmp_path)["error"].startswith("invalid_preset")
    assert recorder.export_session("github-gif", base_dir=tmp_path)["error"] == "no_recording_found"
    action_events._session_cache.update(ptr_mtime=None, session_dir=None, checked=0.0)
    assert recorder.add_caption("hi", base_dir=tmp_path)["error"] == "no_active_recording"
    assert recorder.add_caption("  ", base_dir=tmp_path)["error"] == "empty_caption"
