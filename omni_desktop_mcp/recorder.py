"""Demo Studio recorder: streaming window capture, synthetic cursor overlay, preset exports, keyframes.

Pipeline (FFmpeg available):
    capture (Windows Graphics Capture, or PrintWindow fallback) at a constant frame rate
      -> raw frames piped into FFmpeg -> master.mp4          (constant memory, hardware encoder)
    stop -> overlay pass: synthetic cursor / clicks / keys / captions from events.jsonl -> demo.mp4
         -> exports: demo GIF (palettegen) and any requested platform presets, each probed + checked
         -> contact_sheet.png, captions.srt, README_SNIPPET.md

Without FFmpeg the worker falls back to an in-memory, de-duplicated PIL GIF.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from omni_desktop_mcp.action_events import emit_action_event
from omni_desktop_mcp.backends import create_backend
from omni_desktop_mcp.backends.base import backend_supports_capture_engine, normalize_capture_engine
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.backends.ocr import compute_frame_hash
from omni_desktop_mcp.backends.vision import draw_som_grid
from omni_desktop_mcp.media.capture import open_source, to_image
from omni_desktop_mcp.media.ffmpeg_tools import contact_sheet, detect_douyin_cli, ffprobe_info, find_ffmpeg
from omni_desktop_mcp.media.overlay import OverlayRenderer, OverlayStyle, Timeline, load_events, write_srt
from omni_desktop_mcp.media.pipeline import RawStreamEncoder, compose, export_preset, fit_size, legacy_frames_to_mp4
from omni_desktop_mcp.media.presets import check as check_preset, get_preset, parse_preset_list
from omni_desktop_mcp.models import Rect, WindowInfo

SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
VALID_FORMATS = {"gif", "mp4", "both"}
VALID_CAPTURE = {"auto", "window", "screen", "printwindow"}
MAX_FPS = 30


def default_recordings_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_RECORDINGS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "recordings"


def sanitize_slug(raw: str | None, fallback: str = "demo") -> str:
    cleaned = SLUG_RE.sub("_", (raw or "").strip()).strip("_")
    return cleaned[:48] if cleaned else fallback


def ffmpeg_available() -> str | None:
    return find_ffmpeg()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _active_pointer_path(base_dir: Path | None = None) -> Path:
    return (base_dir or default_recordings_dir()) / "active_session.json"


def _is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not handle:
                return False
            try:
                res = kernel32.WaitForSingleObject(handle, 0)
                return res == 0x00000102  # WAIT_TIMEOUT => still running
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def resize_for_demo(img: Image.Image, max_width: int = 1280) -> Image.Image:
    rgb = img.convert("RGB")
    if max_width > 0 and rgb.width > max_width:
        scale = max_width / float(rgb.width)
        new_h = max(2, int(round(rgb.height * scale)))
        rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
    return rgb


def draw_caption_badge(img: Image.Image, label: str) -> Image.Image:
    clean = (label or "").strip()
    if not clean:
        return img
    canvas = img.convert("RGBA")
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    text = clean[:80]
    bbox = draw.textbbox((0, 0), text)
    tw = max(20, bbox[2] - bbox[0])
    th = max(14, bbox[3] - bbox[1])
    pad_x, pad_y = 12, 7
    margin = 14
    x1 = margin
    y2 = max(th + pad_y * 2 + margin, canvas.height - margin)
    y1 = max(0, y2 - th - pad_y * 2)
    x2 = min(canvas.width - margin, x1 + tw + pad_x * 2)
    draw.rounded_rectangle([x1, y1, x2, y2], radius=8, fill=(13, 17, 23, 210), outline=(59, 130, 246, 220), width=1)
    draw.text((x1 + pad_x, y1 + pad_y), text, fill=(240, 246, 252, 255))
    return Image.alpha_composite(canvas, overlay).convert("RGB")


def deduplicate_frames(
    raw_frames: list[tuple[Image.Image, int]],
    max_frame_duration_ms: int = 2500,
) -> list[tuple[Image.Image, int]]:
    """Collapse consecutive identical frames by summing their durations up to max_frame_duration_ms."""
    if not raw_frames:
        return []
    out: list[tuple[Image.Image, int]] = []
    last_hash: str | None = None
    for img, dur_ms in raw_frames:
        dur = max(40, int(dur_ms))
        h = compute_frame_hash(img)
        if last_hash is not None and h == last_hash and out:
            prev_img, prev_dur = out[-1]
            out[-1] = (prev_img, min(max_frame_duration_ms, prev_dur + dur))
        else:
            out.append((img, dur))
            last_hash = h
    return out


def export_gif(frames: list[tuple[Image.Image, int]], out_path: Path) -> dict[str, Any]:
    """PIL GIF writer used when FFmpeg is unavailable (the FFmpeg path uses palettegen instead)."""
    if not frames:
        return {"ok": False, "error": "no_frames"}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    paletted: list[Image.Image] = []
    durations: list[int] = []
    for img, dur_ms in frames:
        paletted.append(img.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT))
        durations.append(max(40, int(dur_ms)))
    paletted[0].save(out_path, format="GIF", save_all=True, append_images=paletted[1:], duration=durations, loop=0, optimize=True)
    size_bytes = out_path.stat().st_size
    return {
        "ok": True,
        "path": str(out_path),
        "frames": len(paletted),
        "width": frames[0][0].width,
        "height": frames[0][0].height,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }


def export_mp4(frames: list[tuple[Image.Image, int]], out_path: Path) -> dict[str, Any]:
    """Encode in-memory frames to MP4 (compatibility helper; the recorder streams instead)."""
    if not frames:
        return {"ok": False, "error": "no_frames"}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return legacy_frames_to_mp4(frames, out_path)


def write_readme_snippet(
    session_dir: Path,
    gif_info: dict[str, Any] | None,
    mp4_info: dict[str, Any] | None,
    keyframes: list[dict[str, Any]],
) -> Path:
    def meta(info: dict[str, Any]) -> str:
        probe = info.get("probe") or info
        return f"<!-- {probe.get('width')}x{probe.get('height')}, {probe.get('size_mb')} MB -->"

    lines = ["# Demo Assets Snippet", ""]
    if gif_info and gif_info.get("path") and Path(gif_info["path"]).is_file():
        lines += ["## Animated Demo (GIF)", f"![Demo]({Path(gif_info['path']).name})", meta(gif_info), ""]
    if mp4_info and mp4_info.get("path") and Path(mp4_info["path"]).is_file():
        probe = mp4_info.get("probe") or mp4_info
        lines += [
            "## HD Video (MP4)",
            f"Drag `{Path(mp4_info['path']).name}` ({probe.get('size_mb')} MB) into the GitHub README / PR / Release editor.",
            "",
        ]
    if keyframes:
        lines.append("## Keyframe Screenshots")
        for kf in keyframes:
            fname = Path(kf["path"]).name
            lines.append(f"![{kf.get('label') or fname}]({fname})")
        lines.append("")
    snippet_path = session_dir / "README_SNIPPET.md"
    snippet_path.write_text("\n".join(lines), encoding="utf-8")
    return snippet_path


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_keyframes_jsonl(session_dir: Path) -> list[dict[str, Any]]:
    kf_log = session_dir / "keyframes.jsonl"
    if not kf_log.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw in kf_log.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and obj.get("path"):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def capture_keyframe_image(
    *,
    backend: DesktopBackend | None = None,
    window: str | int | None = None,
    label: str = "keyframe",
    output_dir: Path | None = None,
    max_width: int = 1600,
    grid: bool = False,
    caption: bool = False,
    capture_engine: str = "auto",
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Capture a crisp background PrintWindow / WGC keyframe PNG without stealing focus."""
    try:
        engine = normalize_capture_engine(capture_engine)
    except ValueError as exc:
        return {"ok": False, "error": f"invalid_capture_engine: {exc}"}
    be = backend or create_backend()
    win: WindowInfo | None = None
    if window is not None:
        win = be.resolve_window(window, lambda _r: None)
        if win is None:
            return {"ok": False, "error": f"window_not_found: could not match '{window}'"}
    else:
        win = be.get_foreground_window()

    if backend_supports_capture_engine(be):
        img, origin = be.capture_image(window=win, region=None, background_capture=True, capture_engine=engine)
    else:
        img, origin = be.capture_image(window=win, region=None, background_capture=True)
    if grid:
        img = draw_som_grid(img, cols=8, rows=6)
    img = resize_for_demo(img, max_width=max_width)
    if caption and label:
        img = draw_caption_badge(img, label)

    target_dir = output_dir
    active = get_recording_status(base_dir=base_dir)
    if target_dir is None:
        if active.get("recording") and active.get("session_dir"):
            target_dir = Path(active["session_dir"])
        else:
            target_dir = (base_dir or default_recordings_dir()) / "keyframes"
    target_dir.mkdir(parents=True, exist_ok=True)

    slug = sanitize_slug(label, fallback="keyframe")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    idx = len(list(target_dir.glob("kf_*.png"))) + 1
    out_path = target_dir / f"kf_{idx:02d}_{slug}_{ts}.png"
    img.save(out_path, format="PNG", optimize=True)
    size_bytes = out_path.stat().st_size

    record = {
        "index": idx,
        "label": label,
        "path": str(out_path),
        "width": img.width,
        "height": img.height,
        "size_bytes": size_bytes,
        "size_kb": round(size_bytes / 1024, 1),
        "window": (win.process_name or win.title) if win else "desktop",
        "origin": origin.to_dict() if isinstance(origin, Rect) else None,
        "created_at": _utc_now(),
    }
    with (target_dir / "keyframes.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True, "keyframe": record}


def get_recording_status(base_dir: Path | None = None) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    ptr = _read_json(_active_pointer_path(root))
    if not ptr:
        return {"ok": True, "recording": False, "ffmpeg_available": bool(ffmpeg_available()), "recordings_dir": str(root)}

    session_dir = Path(ptr.get("session_dir", ""))
    state = _read_json(session_dir / "state.json") or {}
    pid = ptr.get("pid") or state.get("pid")
    status = state.get("status", "unknown")
    alive = _is_pid_alive(pid)
    is_recording = status in {"recording", "encoding"} and alive
    return {
        "ok": True,
        "recording": is_recording,
        "status": status if (alive or status in {"completed", "error"}) else "stopped",
        "session_id": ptr.get("session_id"),
        "session_dir": str(session_dir),
        "pid": pid,
        "window": state.get("window") or ptr.get("window"),
        "fps": state.get("fps") or ptr.get("fps"),
        "format": state.get("format") or ptr.get("format"),
        "capture": state.get("capture"),
        "capture_fallback": state.get("capture_fallback"),
        "encoder": state.get("encoder"),
        "frames_captured": state.get("frames_captured", 0),
        "unique_frames": state.get("unique_frames", 0),
        "elapsed_sec": state.get("elapsed_sec", 0.0),
        "keyframes": _read_keyframes_jsonl(session_dir),
        "outputs": state.get("outputs", {}),
        "error": state.get("error"),
        "ffmpeg_available": bool(ffmpeg_available()),
        "recordings_dir": str(root),
    }


def start_recording_worker(
    *,
    window: str | int | None = None,
    handle: int | None = None,
    fps: int = 15,
    max_width: int = 1280,
    fmt: str = "both",
    name: str | None = None,
    output_dir: str | None = None,
    max_duration_sec: int = 180,
    base_dir: Path | None = None,
    capture: str = "auto",
    overlay: bool = True,
    zoom: bool = False,
    presets: str | list[str] | None = None,
) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    root.mkdir(parents=True, exist_ok=True)

    cur = get_recording_status(base_dir=root)
    if cur.get("recording"):
        return {
            "ok": False,
            "error": f"already_recording: session '{cur.get('session_id')}' is active (pid={cur.get('pid')}). Stop it first.",
            "active": cur,
        }

    clean_fmt = (fmt or "both").strip().lower()
    if clean_fmt not in VALID_FORMATS:
        return {"ok": False, "error": f"invalid_format: '{fmt}' must be gif, mp4, or both"}
    clean_capture = (capture or "auto").strip().lower()
    if clean_capture not in VALID_CAPTURE:
        return {"ok": False, "error": f"invalid_capture: '{capture}' must be one of {sorted(VALID_CAPTURE)}"}
    try:
        preset_names = [p.name for p in parse_preset_list(presets)]
    except KeyError as exc:
        return {"ok": False, "error": f"invalid_preset: {exc}"}

    clamped_fps = max(1, min(MAX_FPS, int(fps)))
    clamped_width = max(320, min(3840, int(max_width)))
    clamped_dur = max(5, min(1800, int(max_duration_sec)))

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = sanitize_slug(name or (str(window) if window else "demo"), fallback="demo")
    session_id = f"{ts}_{slug}"
    if output_dir and str(output_dir).strip():
        session_dir = Path(str(output_dir).strip()).expanduser().resolve() / session_id
    else:
        session_dir = root / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    initial_state = {
        "status": "recording",
        "session_id": session_id,
        "session_dir": str(session_dir),
        "window": str(window) if window is not None else (f"hwnd={handle}" if handle else "foreground"),
        "handle": handle,
        "fps": clamped_fps,
        "max_width": clamped_width,
        "format": clean_fmt,
        "capture_requested": clean_capture,
        "overlay": bool(overlay),
        "zoom": bool(zoom),
        "presets": preset_names,
        "max_duration_sec": clamped_dur,
        "frames_captured": 0,
        "unique_frames": 0,
        "elapsed_sec": 0.0,
        "started_at": _utc_now(),
        "outputs": {},
        "error": None,
    }
    _write_json(session_dir / "state.json", initial_state)

    cmd = [
        sys.executable, "-m", "omni_desktop_mcp.recorder",
        "--session-dir", str(session_dir),
        "--fps", str(clamped_fps),
        "--max-width", str(clamped_width),
        "--format", clean_fmt,
        "--max-duration", str(clamped_dur),
        "--capture", clean_capture,
    ]
    if not overlay:
        cmd.append("--no-overlay")
    if zoom:
        cmd.append("--zoom")
    if preset_names:
        cmd.extend(["--presets", ",".join(preset_names)])
    if handle is not None:
        cmd.extend(["--handle", str(int(handle))])
    elif window is not None and str(window).strip():
        cmd.extend(["--window", str(window).strip()])

    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["OMNI_DESKTOP_RECORDINGS_DIR"] = str(root)

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=creationflags,
        start_new_session=(os.name != "nt"),
    )

    pointer = {
        "session_id": session_id,
        "session_dir": str(session_dir),
        "pid": proc.pid,
        "window": initial_state["window"],
        "handle": handle,
        "fps": clamped_fps,
        "format": clean_fmt,
        "started_at": initial_state["started_at"],
    }
    _write_json(_active_pointer_path(root), pointer)
    initial_state["pid"] = proc.pid
    _write_json(session_dir / "state.json", initial_state)

    return {
        "ok": True,
        "session_id": session_id,
        "session_dir": str(session_dir),
        "pid": proc.pid,
        "fps": clamped_fps,
        "max_width": clamped_width,
        "format": clean_fmt,
        "capture_requested": clean_capture,
        "overlay": bool(overlay),
        "presets": preset_names,
        "ffmpeg_available": bool(ffmpeg_available()),
    }


def stop_recording_worker(wait_timeout_sec: float = 300.0, base_dir: Path | None = None) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    ptr = _read_json(_active_pointer_path(root))
    if not ptr:
        return {"ok": False, "error": "no_active_recording"}

    session_dir = Path(ptr.get("session_dir", ""))
    if session_dir.is_dir():
        (session_dir / "stop.flag").write_text(_utc_now() + "\n", encoding="utf-8")

    deadline = time.monotonic() + max(2.0, wait_timeout_sec)
    while time.monotonic() < deadline:
        state = _read_json(session_dir / "state.json") or {}
        if state.get("status") in {"completed", "error"}:
            return {
                "ok": state.get("status") == "completed",
                "session_id": ptr.get("session_id"),
                "session_dir": str(session_dir),
                "status": state.get("status"),
                "capture": state.get("capture"),
                "capture_fallback": state.get("capture_fallback"),
                "encoder": state.get("encoder"),
                "frames_captured": state.get("frames_captured", 0),
                "grabs": state.get("grabs"),
                "unique_frames": state.get("unique_frames", 0),
                "elapsed_sec": state.get("elapsed_sec", 0.0),
                "timing_ms": state.get("timing_ms"),
                "keyframes": _read_keyframes_jsonl(session_dir),
                "outputs": state.get("outputs", {}),
                "error": state.get("error"),
            }
        if not _is_pid_alive(ptr.get("pid")):
            break
        time.sleep(0.2)

    final_state = _read_json(session_dir / "state.json") or {}
    return {
        "ok": final_state.get("status") == "completed",
        "session_id": ptr.get("session_id"),
        "session_dir": str(session_dir),
        "status": final_state.get("status", "timeout"),
        "keyframes": _read_keyframes_jsonl(session_dir),
        "outputs": final_state.get("outputs", {}),
        "error": final_state.get("error") or "recording_stop_timeout",
    }


def add_caption(text: str, base_dir: Path | None = None) -> dict[str, Any]:
    """Add a step caption at the current moment of the active recording (shown as a subtitle)."""
    clean = (text or "").strip()
    if not clean:
        return {"ok": False, "error": "empty_caption"}
    ev = emit_action_event("caption", text=clean, base_dir=base_dir)
    status = get_recording_status(base_dir=base_dir)
    if not status.get("recording"):
        return {"ok": False, "error": "no_active_recording"}
    return {"ok": True, "caption": clean, "t": ev.get("t") if ev else None, "session_dir": status.get("session_dir")}


def _probe_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    info = ffprobe_info(path)
    if info.get("ok"):
        return info
    return {"ok": False, "path": str(path), "size_bytes": path.stat().st_size, "error": info.get("error")}


def build_trajectory(
    session_dir: Path,
    *,
    state: dict[str, Any] | None = None,
    cap: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build Preview Protocol v1 trajectory.json decoupling Producer (record) from Consumer (inspect/diff)."""
    sdir = Path(session_dir)
    st = dict(state if state is not None else (_read_json(sdir / "state.json") or {}))
    out_map = dict(outputs if outputs is not None else (st.get("outputs") or {}))
    tl = Timeline.load(sdir)
    events = load_events(sdir)
    keyframes_raw = _read_keyframes_jsonl(sdir)

    t0 = float(cap["t0"]) if (cap and cap.get("t0") is not None) else (tl.t0 if tl else None)
    fps = float(tl.fps if tl else (st.get("fps") or 15))
    frame_w = int(cap["frame_w"]) if (cap and cap.get("frame_w") is not None) else (tl.frame_w if tl else 0)
    frame_h = int(cap["frame_h"]) if (cap and cap.get("frame_h") is not None) else (tl.frame_h if tl else 0)

    steps: list[dict[str, Any]] = []
    for idx, ev in enumerate(events):
        t_val = float(ev["t"])
        rel_sec = round(t_val - t0, 3) if t0 is not None else None
        frame_idx = tl.frame_index(t_val) if tl else (max(0, int(round((t_val - t0) * fps))) if t0 is not None else None)
        x = ev.get("x")
        y = ev.get("y")
        fx = fy = None
        if tl is not None and frame_idx is not None and x is not None and y is not None:
            try:
                fx_v, fy_v = tl.to_frame(frame_idx, float(x), float(y))
                fx, fy = round(fx_v, 1), round(fy_v, 1)
            except Exception:
                pass
        steps.append(
            {
                "step_index": idx,
                "t": t_val,
                "rel_sec": rel_sec,
                "frame_index": frame_idx,
                "kind": ev.get("kind"),
                "x": x,
                "y": y,
                "frame_x": fx,
                "frame_y": fy,
                "text": ev.get("text"),
                "keys": ev.get("keys"),
                "window": ev.get("window"),
            }
        )

    keyframes: list[dict[str, Any]] = []
    for kf in keyframes_raw:
        kpath = Path(str(kf.get("path", "")))
        entry = dict(kf)
        entry["exists"] = kpath.is_file()
        keyframes.append(entry)

    demo_mp4_raw = (out_map.get("mp4") or {}).get("path") if isinstance(out_map.get("mp4"), dict) else None
    demo_gif_raw = (out_map.get("gif") or {}).get("path") if isinstance(out_map.get("gif"), dict) else None
    demo_mp4 = Path(demo_mp4_raw) if demo_mp4_raw else (sdir / "demo.mp4")
    master_mp4 = Path(out_map["master"]) if isinstance(out_map.get("master"), str) else (sdir / "master.mp4")
    if demo_gif_raw:
        demo_gif = Path(demo_gif_raw)
    elif (sdir / "demo_github-gif.gif").is_file():
        demo_gif = sdir / "demo_github-gif.gif"
    else:
        demo_gif = sdir / "demo.gif"
    sheet_png = Path(out_map["contact_sheet"]) if isinstance(out_map.get("contact_sheet"), str) else (sdir / "contact_sheet.png")
    captions_srt = Path(out_map["captions_srt"]) if isinstance(out_map.get("captions_srt"), str) else (sdir / "captions.srt")
    readme_md = Path(out_map["readme_snippet"]) if isinstance(out_map.get("readme_snippet"), str) else (sdir / "README_SNIPPET.md")

    ffprobe_map: dict[str, Any] = {}
    demo_probe = _probe_if_exists(demo_mp4)
    if demo_probe:
        ffprobe_map["demo_mp4"] = demo_probe
    master_probe = _probe_if_exists(master_mp4)
    if master_probe:
        ffprobe_map["master_mp4"] = master_probe
    if demo_gif.is_file():
        ffprobe_map["demo_gif"] = _probe_if_exists(demo_gif)

    duration_sec = (
        (demo_probe or {}).get("duration_sec")
        or (master_probe or {}).get("duration_sec")
        or st.get("elapsed_sec")
        or 0.0
    )
    if (not frame_w or not frame_h) and demo_probe and demo_probe.get("ok"):
        frame_w = int(demo_probe.get("width") or 0)
        frame_h = int(demo_probe.get("height") or 0)

    exports = out_map.get("exports") or []
    return {
        "schema_version": "1.0",
        "protocol": "omni-desktop.preview.v1",
        "generated_at": _utc_now(),
        "session": {
            "session_id": st.get("session_id") or sdir.name,
            "session_dir": str(sdir),
            "status": st.get("status", "unknown"),
            "window": st.get("window"),
            "handle": st.get("handle"),
            "started_at": st.get("started_at"),
            "finished_at": st.get("finished_at"),
            "capture": st.get("capture"),
            "capture_fallback": st.get("capture_fallback"),
            "encoder": st.get("encoder"),
            "fps": fps,
            "max_width": st.get("max_width"),
            "format": st.get("format"),
            "elapsed_sec": st.get("elapsed_sec", 0.0),
            "frames_captured": st.get("frames_captured", 0),
            "unique_frames": st.get("unique_frames", 0),
        },
        "timeline": {
            "t0": t0,
            "fps": fps,
            "frame_w": frame_w,
            "frame_h": frame_h,
            "duration_sec": duration_sec,
        },
        "steps": steps,
        "keyframes": keyframes,
        "bundle": {
            "master_mp4": str(master_mp4) if master_mp4.is_file() else None,
            "demo_mp4": str(demo_mp4) if demo_mp4.is_file() else None,
            "demo_gif": str(demo_gif) if demo_gif.is_file() else None,
            "contact_sheet_png": str(sheet_png) if sheet_png.is_file() else None,
            "captions_srt": str(captions_srt) if captions_srt.is_file() else None,
            "readme_snippet_md": str(readme_md) if readme_md.is_file() else None,
            "exports": exports,
            "ffprobe": ffprobe_map,
        },
    }


def write_trajectory(
    session_dir: Path,
    *,
    state: dict[str, Any] | None = None,
    cap: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
) -> Path:
    traj = build_trajectory(session_dir, state=state, cap=cap, outputs=outputs)
    out_path = Path(session_dir) / "trajectory.json"
    _write_json(out_path, traj)
    return out_path


def _latest_session(base_dir: Path | None = None) -> Path | None:
    root = base_dir or default_recordings_dir()
    if not root.is_dir():
        return None
    for child in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if child.is_dir() and (
            (child / "trajectory.json").is_file()
            or (child / "demo.mp4").is_file()
            or (child / "master.mp4").is_file()
            or (child / "demo.gif").is_file()
            or (child / "state.json").is_file()
        ):
            return child
    return None


def inspect_recording(session_dir: str | Path | None = None, *, base_dir: Path | None = None) -> dict[str, Any]:
    """Consumer API: inspect a recording session via Preview Protocol trajectory.json."""
    if session_dir:
        sdir = Path(str(session_dir)).expanduser().resolve()
    else:
        found = _latest_session(base_dir)
        if found is None:
            return {"ok": False, "error": "no_recording_found"}
        sdir = found
    if not sdir.is_dir():
        return {"ok": False, "error": f"session_not_found: {sdir}"}
    traj_path = sdir / "trajectory.json"
    traj = _read_json(traj_path)
    if traj is None or traj.get("protocol") != "omni-desktop.preview.v1":
        traj = build_trajectory(sdir)
    return {"ok": True, "session_dir": str(sdir), "trajectory_path": str(traj_path) if traj_path.is_file() else None, "trajectory": traj}


def diff_recordings(session_a: str | Path, session_b: str | Path) -> dict[str, Any]:
    """Compare two recording sessions across timeline, steps, keyframes, and bundle artifacts."""
    a_res = inspect_recording(session_a)
    if not a_res.get("ok"):
        return {"ok": False, "error": f"session_a: {a_res.get('error')}"}
    b_res = inspect_recording(session_b)
    if not b_res.get("ok"):
        return {"ok": False, "error": f"session_b: {b_res.get('error')}"}

    ta = a_res["trajectory"]
    tb = b_res["trajectory"]
    sa, sb = ta.get("session") or {}, tb.get("session") or {}
    tla, tlb = ta.get("timeline") or {}, tb.get("timeline") or {}
    ba, bb = ta.get("bundle") or {}, tb.get("bundle") or {}

    files_a = {k for k in ("master_mp4", "demo_mp4", "demo_gif", "contact_sheet_png", "captions_srt", "readme_snippet_md") if ba.get(k)}
    files_b = {k for k in ("master_mp4", "demo_mp4", "demo_gif", "contact_sheet_png", "captions_srt", "readme_snippet_md") if bb.get(k)}

    steps_a = ta.get("steps") or []
    steps_b = tb.get("steps") or []
    return {
        "ok": True,
        "session_a": sa.get("session_id"),
        "session_b": sb.get("session_id"),
        "summary": {
            "duration_delta_sec": round(float(tlb.get("duration_sec") or 0.0) - float(tla.get("duration_sec") or 0.0), 3),
            "frames_delta": int(sb.get("frames_captured") or 0) - int(sa.get("frames_captured") or 0),
            "unique_frames_delta": int(sb.get("unique_frames") or 0) - int(sa.get("unique_frames") or 0),
            "steps_delta": len(steps_b) - len(steps_a),
            "keyframes_delta": len(tb.get("keyframes") or []) - len(ta.get("keyframes") or []),
            "resolution_a": f"{tla.get('frame_w', 0)}x{tla.get('frame_h', 0)}",
            "resolution_b": f"{tlb.get('frame_w', 0)}x{tlb.get('frame_h', 0)}",
            "bundle_added": sorted(files_b - files_a),
            "bundle_removed": sorted(files_a - files_b),
        },
        "a": {"session": sa, "timeline": tla, "steps_count": len(steps_a), "keyframes_count": len(ta.get("keyframes") or [])},
        "b": {"session": sb, "timeline": tlb, "steps_count": len(steps_b), "keyframes_count": len(tb.get("keyframes") or [])},
    }


def prepare_douyin_delivery(
    video_path: str | Path,
    *,
    dry_run: bool = True,
    yes: bool = False,
    title: str | None = None,
) -> dict[str, Any]:
    """Guarded Douyin preset handoff to optional douyin-open-cli (defaults to dry-run, requires --yes)."""
    p = Path(str(video_path)).expanduser()
    cli = detect_douyin_cli()
    if not p.is_file():
        return {"ok": False, "error": f"video_not_found: {p}", "cli": cli}

    probe = ffprobe_info(p)
    issues = check_preset(probe, get_preset("douyin"))
    planned_cmd = [cli.get("douyin_open_cli") or "douyin-open-cli", "video", "create", "--file", str(p)]
    if title:
        planned_cmd.extend(["--title", str(title)])

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_yes": True,
            "compliant": len(issues) == 0,
            "issues": issues,
            "probe": probe,
            "cli": cli,
            "planned_cmd": planned_cmd,
            "note": "Preview only. Pass --no-dry-run --yes to confirm explicit human authorization; never auto-publishes without consent.",
        }
    if not yes:
        return {
            "ok": False,
            "error": "human_authorization_required: pass --yes explicitly to authorize external douyin-open-cli handoff",
            "compliant": len(issues) == 0,
            "issues": issues,
            "cli": cli,
            "planned_cmd": planned_cmd,
        }
    if not cli.get("douyin_open_cli"):
        return {
            "ok": False,
            "error": "douyin_open_cli_not_found: install douyin-open-cli before live handoff",
            "cli": cli,
            "planned_cmd": planned_cmd,
        }
    if issues:
        return {
            "ok": False,
            "error": f"douyin_preset_noncompliant: {'; '.join(issues)}",
            "issues": issues,
            "probe": probe,
            "planned_cmd": planned_cmd,
        }
    try:
        proc = subprocess.run(
            planned_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-2000:],
            "stderr": (proc.stderr or "")[-2000:],
            "planned_cmd": planned_cmd,
        }
    except OSError as exc:
        return {"ok": False, "error": f"douyin_cli_spawn_failed: {exc}", "planned_cmd": planned_cmd}


def export_session(
    presets: str | list[str],
    *,
    session_dir: str | Path | None = None,
    input_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    dry_run: bool = False,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Re-export a finished recording (or any video file) for one or more platform presets."""
    try:
        chosen = parse_preset_list(presets)
    except KeyError as exc:
        return {"ok": False, "error": f"invalid_preset: {exc}"}
    if not chosen:
        return {"ok": False, "error": "no_preset: pass e.g. 'github-gif,bilibili'"}
    if input_path:
        src = Path(str(input_path)).expanduser()
    else:
        sdir = Path(str(session_dir)).expanduser() if session_dir else _latest_session(base_dir)
        if sdir is None:
            return {"ok": False, "error": "no_recording_found"}
        src = sdir / "demo.mp4" if (sdir / "demo.mp4").is_file() else sdir / "master.mp4"
    if not src.is_file():
        return {"ok": False, "error": f"input_not_found: {src}"}
    out_dir = Path(str(output_dir)).expanduser() if output_dir else src.parent
    results = [export_preset(src, p, out_dir, dry_run=dry_run) for p in chosen]
    return {"ok": all(r.get("ok") for r in results), "input": str(src), "exports": results}


def list_recordings(base_dir: Path | None = None, limit: int = 20) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    if not root.is_dir():
        return {"ok": True, "recordings_dir": str(root), "count": 0, "sessions": [], "ffmpeg_available": bool(ffmpeg_available())}

    sessions: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not child.is_dir():
            continue
        state = _read_json(child / "state.json")
        keyframes = _read_keyframes_jsonl(child)
        if not state and not keyframes:
            continue
        sessions.append(
            {
                "session_id": (state or {}).get("session_id") or child.name,
                "session_dir": str(child),
                "status": (state or {}).get("status", "keyframes_only"),
                "window": (state or {}).get("window", ""),
                "started_at": (state or {}).get("started_at", ""),
                "elapsed_sec": (state or {}).get("elapsed_sec", 0.0),
                "unique_frames": (state or {}).get("unique_frames", 0),
                "outputs": (state or {}).get("outputs", {}),
                "keyframes": keyframes,
            }
        )
        if len(sessions) >= max(1, min(50, limit)):
            break
    return {"ok": True, "recordings_dir": str(root), "count": len(sessions), "sessions": sessions, "ffmpeg_available": bool(ffmpeg_available())}


# ---------------------------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------------------------


def _resolve_target(be: DesktopBackend, window: str | None, handle: int | None) -> tuple[WindowInfo | None, str | None]:
    target: str | int | None = handle if handle is not None else window
    if target is not None:
        win = be.resolve_window(target, lambda _r: None)
        if win is None:
            return None, f"window_not_found: could not match '{target}'"
        return win, None
    return be.get_foreground_window(), None


def _conform(raw: bytes, pix: str, w: int, h: int, tw: int, th: int) -> bytes:
    """Resize a frame to the stream's fixed size when the window was resized mid-recording."""
    img = to_image(raw, pix, w, h).resize((tw, th), Image.Resampling.BILINEAR)
    if pix == "bgra":
        return img.convert("RGBA").tobytes("raw", "BGRA")
    return img.tobytes()


def _stream_capture(
    *,
    be: DesktopBackend,
    win: WindowInfo | None,
    session_dir: Path,
    state: dict[str, Any],
    fps: int,
    max_duration_sec: int,
    capture: str,
) -> dict[str, Any]:
    """Capture at a constant frame rate into master.mp4. Missed ticks repeat the last frame, keeping
    frame i exactly at t0 + i/fps so logged actions line up with the video."""
    state_path = session_dir / "state.json"
    stop_flag = session_dir / "stop.flag"
    source, fallback = open_source(be, win, capture)
    state["capture"] = source.name
    state["capture_fallback"] = fallback
    first = None
    for _ in range(20):
        first = source.grab()
        if first is not None:
            break
        time.sleep(0.05)
    if first is None:
        source.stop()
        raise RuntimeError("capture_failed: no frame from source")
    raw, pix, w, h, origin = first
    encoder = RawStreamEncoder(session_dir / "master.mp4", w, h, fps, pix_fmt=pix, quality="master")
    state["encoder"] = encoder.encoder
    t0_wall = time.time()
    t0 = time.monotonic()
    _write_json(session_dir / "timeline.json", {"t0": t0_wall, "fps": fps, "frame_w": w, "frame_h": h, "pix_fmt": pix})
    frames_log = (session_dir / "frames.jsonl").open("w", encoding="utf-8")
    frames_log.write(json.dumps({"i": 0, "ox": origin[0], "oy": origin[1], "w": origin[2], "h": origin[3]}) + "\n")
    last_origin = origin
    last_raw = raw
    written = 0
    grabs = 1
    unique = 1
    last_flush = t0
    try:
        while True:
            if stop_flag.exists():
                break
            now = time.monotonic()
            if now - t0 >= max_duration_sec:
                break
            due = int((now - t0) * fps) + 1
            if written < due:
                if written > 0:
                    g = source.grab()
                    grabs += 1
                    if g is not None:
                        r2, p2, w2, h2, o2 = g
                        if (w2, h2) != (w, h):
                            r2 = _conform(r2, p2, w2, h2, w, h)
                        if r2 != last_raw:
                            unique += 1
                        last_raw = r2
                        if o2 != last_origin:
                            frames_log.write(json.dumps({"i": written, "ox": o2[0], "oy": o2[1], "w": o2[2], "h": o2[3]}) + "\n")
                            last_origin = o2
                while written < due:
                    encoder.write(last_raw)
                    written += 1
            if now - last_flush >= 0.5:
                state.update(frames_captured=written, unique_frames=unique, elapsed_sec=round(now - t0, 1))
                _write_json(state_path, state)
                last_flush = now
            sleep_for = t0 + written / fps - time.monotonic()
            if sleep_for > 0.002:
                time.sleep(sleep_for)
    finally:
        source.stop()
        frames_log.close()
        enc_res = encoder.close()
    state.update(frames_captured=written, unique_frames=unique, grabs=grabs, elapsed_sec=round(time.monotonic() - t0, 1))
    if not enc_res.get("ok"):
        raise RuntimeError(f"master_encode_failed: {enc_res.get('stderr_tail')}")
    return {"t0": t0_wall, "frame_w": w, "frame_h": h, "master": enc_res}


def _finish_with_ffmpeg(
    *,
    session_dir: Path,
    state: dict[str, Any],
    cap: dict[str, Any],
    fps: int,
    max_width: int,
    fmt: str,
    overlay: bool,
    zoom: bool,
    presets: list[str],
) -> dict[str, Any]:
    timing: dict[str, float] = {}
    outputs: dict[str, Any] = {"master": str(session_dir / "master.mp4")}
    events = load_events(session_dir)
    timeline = Timeline.load(session_dir)
    out_w, out_h = fit_size(cap["frame_w"], cap["frame_h"], max_width, 4096)

    renderer = None
    if overlay and timeline is not None and events:
        renderer = OverlayRenderer(events, timeline, out_w, out_h, OverlayStyle(zoom=zoom))
    t = time.perf_counter()
    demo = session_dir / "demo.mp4"
    comp = compose(session_dir / "master.mp4", demo, renderer, fps=fps, out_size=(out_w, out_h), t0=cap["t0"])
    timing["compose"] = round((time.perf_counter() - t) * 1000)
    if not comp.get("ok"):
        raise RuntimeError(f"compose_failed: {comp.get('stderr_tail') or comp.get('error')}")
    mp4_info = {"ok": True, "path": str(demo), "encoder": comp.get("encoder"), "overlay": comp.get("overlay"),
                "events": len(events), "probe": ffprobe_info(demo)}
    outputs["mp4"] = mp4_info

    gif_info = None
    if fmt in {"gif", "both"}:
        t = time.perf_counter()
        gif_info = export_preset(demo, get_preset("github-gif"), session_dir, sheet=False)
        timing["gif"] = round((time.perf_counter() - t) * 1000)
        outputs["gif"] = gif_info
    exports = []
    for name in presets:
        t = time.perf_counter()
        exports.append(export_preset(demo, get_preset(name), session_dir))
        timing[f"preset:{name}"] = round((time.perf_counter() - t) * 1000)
    if exports:
        outputs["exports"] = exports

    sheet = contact_sheet(demo, session_dir / "contact_sheet.png")
    if sheet.get("ok"):
        outputs["contact_sheet"] = sheet["path"]
    srt = write_srt(events, cap["t0"], session_dir / "captions.srt", (mp4_info["probe"] or {}).get("duration_sec"))
    if srt:
        outputs["captions_srt"] = str(srt)

    keyframes = _read_keyframes_jsonl(session_dir)
    outputs["readme_snippet"] = str(write_readme_snippet(session_dir, gif_info, mp4_info, keyframes))
    outputs["keyframes_count"] = len(keyframes)
    state["timing_ms"] = timing
    traj_path = write_trajectory(session_dir, state=state, cap=cap, outputs=outputs)
    outputs["trajectory"] = str(traj_path)
    return outputs


def _legacy_capture(
    *, be: DesktopBackend, win: WindowInfo | None, session_dir: Path, state: dict[str, Any],
    fps: int, max_width: int, max_duration_sec: int,
) -> dict[str, Any]:
    """No-FFmpeg path: keep only changed frames in memory (bounded) and write a PIL GIF."""
    state_path, stop_flag = session_dir / "state.json", session_dir / "stop.flag"
    interval = 1.0 / max(1, fps)
    t0 = time.monotonic()
    frames: list[tuple[Image.Image, int]] = []
    last_hash: str | None = None
    captured = 0
    last_flush = t0
    state["capture"] = "printwindow"
    state["encoder"] = "pil_gif"
    while not stop_flag.exists() and time.monotonic() - t0 < max_duration_sec:
        tick = time.monotonic()
        img, _origin = be.capture_image(window=win, region=None, background_capture=True)
        small = resize_for_demo(img, max_width=max_width)
        h = compute_frame_hash(small)
        dur = int(round(interval * 1000))
        if frames and h == last_hash:
            prev, prev_dur = frames[-1]
            frames[-1] = (prev, min(2500, prev_dur + dur))
        else:
            frames.append((small, dur))
            last_hash = h
        captured += 1
        if time.monotonic() - last_flush >= 0.5:
            state.update(frames_captured=captured, unique_frames=len(frames), elapsed_sec=round(time.monotonic() - t0, 1))
            _write_json(state_path, state)
            last_flush = time.monotonic()
        rest = interval - (time.monotonic() - tick)
        if rest > 0.005:
            time.sleep(rest)
    state.update(frames_captured=captured, unique_frames=len(frames), elapsed_sec=round(time.monotonic() - t0, 1))
    gif_info = export_gif(frames, session_dir / "demo.gif") if frames else {"ok": False, "error": "no_frames"}
    keyframes = _read_keyframes_jsonl(session_dir)
    outputs = {
        "gif": gif_info,
        "mp4": {"ok": False, "skipped": True, "reason": "ffmpeg_not_found"},
        "readme_snippet": str(write_readme_snippet(session_dir, gif_info, None, keyframes)),
        "keyframes_count": len(keyframes),
    }
    traj_path = write_trajectory(session_dir, state=state, outputs=outputs)
    outputs["trajectory"] = str(traj_path)
    return outputs


def run_worker_loop(
    *,
    session_dir: Path,
    window: str | None = None,
    handle: int | None = None,
    fps: int = 15,
    max_width: int = 1280,
    fmt: str = "both",
    max_duration_sec: int = 180,
    backend: DesktopBackend | None = None,
    capture: str = "auto",
    overlay: bool = True,
    zoom: bool = False,
    presets: list[str] | None = None,
) -> dict[str, Any]:
    """Capture until stop.flag or max_duration_sec, then encode and export (runs in the detached worker)."""
    be = backend or create_backend()
    state_path = session_dir / "state.json"
    state = _read_json(state_path) or {"session_id": session_dir.name, "session_dir": str(session_dir)}
    state["pid"] = os.getpid()
    state["status"] = "recording"

    win, err = _resolve_target(be, window, handle)
    if err:
        state.update(status="error", error=err)
        _write_json(state_path, state)
        return state
    if win is not None:
        state["window"] = win.process_name or win.title
        state["handle"] = win.handle
    _write_json(state_path, state)

    try:
        if ffmpeg_available():
            cap = _stream_capture(be=be, win=win, session_dir=session_dir, state=state, fps=fps,
                                  max_duration_sec=max_duration_sec, capture=capture)
            state["status"] = "encoding"
            _write_json(state_path, state)
            outputs = _finish_with_ffmpeg(session_dir=session_dir, state=state, cap=cap, fps=fps, max_width=max_width,
                                          fmt=fmt, overlay=overlay, zoom=zoom, presets=presets or [])
        else:
            outputs = _legacy_capture(be=be, win=win, session_dir=session_dir, state=state, fps=fps,
                                      max_width=max_width, max_duration_sec=max_duration_sec)
        state["outputs"] = outputs
        state["status"] = "completed"
        state["finished_at"] = _utc_now()
        _write_json(state_path, state)
        write_trajectory(session_dir, state=state, outputs=outputs)
        return state
    except Exception as exc:
        state["status"] = "error"
        state["error"] = str(exc)[:500]
        _write_json(state_path, state)
        return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Omni-Desktop Demo Studio background recorder worker.")
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--window", default=None)
    parser.add_argument("--handle", type=int, default=None)
    parser.add_argument("--fps", type=int, default=15)
    parser.add_argument("--max-width", type=int, default=1280)
    parser.add_argument("--format", dest="fmt", choices=sorted(VALID_FORMATS), default="both")
    parser.add_argument("--max-duration", type=int, default=180)
    parser.add_argument("--capture", choices=sorted(VALID_CAPTURE), default="auto")
    parser.add_argument("--no-overlay", action="store_true")
    parser.add_argument("--zoom", action="store_true")
    parser.add_argument("--presets", default="")
    args = parser.parse_args(argv)

    run_worker_loop(
        session_dir=Path(args.session_dir),
        window=args.window,
        handle=args.handle,
        fps=args.fps,
        max_width=args.max_width,
        fmt=args.fmt,
        max_duration_sec=args.max_duration,
        capture=args.capture,
        overlay=not args.no_overlay,
        zoom=args.zoom,
        presets=[p for p in args.presets.split(",") if p.strip()],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
