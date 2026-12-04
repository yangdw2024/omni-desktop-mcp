"""Window-scoped background Demo Studio recorder (animated GIF, optional ffmpeg MP4, and keyframe PNGs)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from omni_desktop_mcp.backends import create_backend
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.backends.ocr import compute_frame_hash
from omni_desktop_mcp.backends.vision import draw_som_grid
from omni_desktop_mcp.models import Rect, WindowInfo


SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
VALID_FORMATS = {"gif", "mp4", "both"}


def default_recordings_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_RECORDINGS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "recordings"


def sanitize_slug(raw: str | None, fallback: str = "demo") -> str:
    cleaned = SLUG_RE.sub("_", (raw or "").strip()).strip("_")
    return (cleaned[:48] if cleaned else fallback)


def ffmpeg_available() -> str | None:
    return shutil.which("ffmpeg")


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
    if not frames:
        return {"ok": False, "error": "no_frames"}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    paletted: list[Image.Image] = []
    durations: list[int] = []
    for img, dur_ms in frames:
        p = img.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT)
        paletted.append(p)
        durations.append(max(40, int(dur_ms)))

    paletted[0].save(
        out_path,
        format="GIF",
        save_all=True,
        append_images=paletted[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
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
    if not frames:
        return {"ok": False, "error": "no_frames"}
    ff = ffmpeg_available()
    if not ff:
        return {"ok": False, "skipped": True, "reason": "ffmpeg_not_found"}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    base_w, base_h = frames[0][0].width, frames[0][0].height
    even_w = base_w if base_w % 2 == 0 else base_w + 1
    even_h = base_h if base_h % 2 == 0 else base_h + 1

    with tempfile.TemporaryDirectory(prefix="omni-mp4-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        concat_lines: list[str] = []
        last_frame_file: Path | None = None
        for idx, (img, dur_ms) in enumerate(frames):
            rgb = img.convert("RGB")
            if rgb.size != (even_w, even_h):
                padded = Image.new("RGB", (even_w, even_h), (13, 17, 23))
                padded.paste(rgb.crop((0, 0, min(rgb.width, even_w), min(rgb.height, even_h))), (0, 0))
                rgb = padded
            frame_file = tmp_path / f"frame_{idx:05d}.png"
            rgb.save(frame_file, format="PNG")
            sec = max(0.04, dur_ms / 1000.0)
            posix_path = frame_file.as_posix().replace("'", "'\\''")
            concat_lines.append(f"file '{posix_path}'")
            concat_lines.append(f"duration {sec:.3f}")
            last_frame_file = frame_file

        if last_frame_file is not None:
            posix_last = last_frame_file.as_posix().replace("'", "'\\''")
            concat_lines.append(f"file '{posix_last}'")

        concat_file = tmp_path / "concat.txt"
        concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        cmd = [
            ff,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_file),
            "-vsync",
            "vfr",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "22",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not out_path.is_file():
            return {"ok": False, "error": (proc.stderr or proc.stdout or "ffmpeg_failed").strip()[:300]}

    size_bytes = out_path.stat().st_size
    return {
        "ok": True,
        "path": str(out_path),
        "frames": len(frames),
        "width": even_w,
        "height": even_h,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }


def write_readme_snippet(
    session_dir: Path,
    gif_info: dict[str, Any] | None,
    mp4_info: dict[str, Any] | None,
    keyframes: list[dict[str, Any]],
) -> Path:
    lines = ["# Demo Assets Snippet", ""]
    if gif_info and gif_info.get("ok"):
        gif_name = Path(gif_info["path"]).name
        lines.append("## Animated Demo (GIF)")
        lines.append(f"![Demo]({gif_name})")
        lines.append(
            f"<!-- {gif_info.get('width')}x{gif_info.get('height')}, {gif_info.get('frames')} frames, {gif_info.get('size_mb')} MB -->"
        )
        lines.append("")
    if mp4_info and mp4_info.get("ok"):
        mp4_name = Path(mp4_info["path"]).name
        lines.append("## HD Video (MP4)")
        lines.append(f"Drag `{mp4_name}` ({mp4_info.get('size_mb')} MB) directly into GitHub README / PR / Release editor.")
        lines.append("")
    if keyframes:
        lines.append("## Keyframe Screenshots")
        for kf in keyframes:
            fname = Path(kf["path"]).name
            label = kf.get("label") or fname
            lines.append(f"![{label}]({fname})")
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
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Capture a crisp background PrintWindow keyframe PNG without stealing focus."""
    be = backend or create_backend()
    win: WindowInfo | None = None
    if window is not None:
        win = be.resolve_window(window, lambda _r: None)
        if win is None:
            return {"ok": False, "error": f"window_not_found: could not match '{window}'"}
    else:
        win = be.get_foreground_window()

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
    existing = list(target_dir.glob("kf_*.png"))
    idx = len(existing) + 1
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
    kf_log = target_dir / "keyframes.jsonl"
    with kf_log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    return {"ok": True, "keyframe": record}


def get_recording_status(base_dir: Path | None = None) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    ptr = _read_json(_active_pointer_path(root))
    if not ptr:
        return {
            "ok": True,
            "recording": False,
            "ffmpeg_available": bool(ffmpeg_available()),
            "recordings_dir": str(root),
        }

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
    fps: int = 6,
    max_width: int = 1280,
    fmt: str = "both",
    name: str | None = None,
    output_dir: str | None = None,
    max_duration_sec: int = 180,
    base_dir: Path | None = None,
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

    clamped_fps = max(1, min(15, int(fps)))
    clamped_width = max(320, min(2560, int(max_width)))
    clamped_dur = max(5, min(600, int(max_duration_sec)))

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
        sys.executable,
        "-m",
        "omni_desktop_mcp.recorder",
        "--session-dir",
        str(session_dir),
        "--fps",
        str(clamped_fps),
        "--max-width",
        str(clamped_width),
        "--format",
        clean_fmt,
        "--max-duration",
        str(clamped_dur),
    ]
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
        "ffmpeg_available": bool(ffmpeg_available()),
    }


def stop_recording_worker(wait_timeout_sec: float = 45.0, base_dir: Path | None = None) -> dict[str, Any]:
    root = base_dir or default_recordings_dir()
    ptr = _read_json(_active_pointer_path(root))
    if not ptr:
        return {"ok": False, "error": "no_active_recording"}

    session_dir = Path(ptr.get("session_dir", ""))
    stop_flag = session_dir / "stop.flag"
    if session_dir.is_dir():
        stop_flag.write_text(_utc_now() + "\n", encoding="utf-8")

    deadline = time.monotonic() + max(2.0, wait_timeout_sec)
    while time.monotonic() < deadline:
        state = _read_json(session_dir / "state.json") or {}
        if state.get("status") in {"completed", "error"}:
            return {
                "ok": state.get("status") == "completed",
                "session_id": ptr.get("session_id"),
                "session_dir": str(session_dir),
                "status": state.get("status"),
                "frames_captured": state.get("frames_captured", 0),
                "unique_frames": state.get("unique_frames", 0),
                "elapsed_sec": state.get("elapsed_sec", 0.0),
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

    return {
        "ok": True,
        "recordings_dir": str(root),
        "count": len(sessions),
        "sessions": sessions,
        "ffmpeg_available": bool(ffmpeg_available()),
    }


def run_worker_loop(
    *,
    session_dir: Path,
    window: str | None = None,
    handle: int | None = None,
    fps: int = 6,
    max_width: int = 1280,
    fmt: str = "both",
    max_duration_sec: int = 180,
    backend: DesktopBackend | None = None,
) -> dict[str, Any]:
    """Capture loop executed inside the detached worker process until stop.flag or max_duration_sec."""
    be = backend or create_backend()
    state_path = session_dir / "state.json"
    stop_flag = session_dir / "stop.flag"
    state = _read_json(state_path) or {"session_id": session_dir.name, "session_dir": str(session_dir)}
    state["pid"] = os.getpid()
    state["status"] = "recording"

    target: str | int | None = handle if handle is not None else window
    win: WindowInfo | None = None
    if target is not None:
        win = be.resolve_window(target, lambda _r: None)
        if win is None:
            state["status"] = "error"
            state["error"] = f"window_not_found: could not match '{target}'"
            _write_json(state_path, state)
            return state
        state["window"] = win.process_name or win.title
        state["handle"] = win.handle
    else:
        win = be.get_foreground_window()
        if win is not None:
            state["window"] = win.process_name or win.title
            state["handle"] = win.handle

    _write_json(state_path, state)

    interval = 1.0 / max(1, fps)
    t_start = time.monotonic()
    last_state_flush = t_start
    raw_frames: list[tuple[Image.Image, int]] = []
    frames_captured = 0

    try:
        while True:
            if stop_flag.exists():
                break
            elapsed = time.monotonic() - t_start
            if elapsed >= max_duration_sec:
                break

            tick_start = time.monotonic()
            img, _origin = be.capture_image(window=win, region=None, background_capture=True)
            resized = resize_for_demo(img, max_width=max_width)
            frame_dur_ms = int(round(interval * 1000))
            raw_frames.append((resized, frame_dur_ms))
            frames_captured += 1

            now = time.monotonic()
            if now - last_state_flush >= 0.5:
                state["frames_captured"] = frames_captured
                state["elapsed_sec"] = round(now - t_start, 1)
                _write_json(state_path, state)
                last_state_flush = now

            sleep_sec = interval - (time.monotonic() - tick_start)
            if sleep_sec > 0.005:
                time.sleep(sleep_sec)

        state["status"] = "encoding"
        state["frames_captured"] = frames_captured
        state["elapsed_sec"] = round(time.monotonic() - t_start, 1)
        _write_json(state_path, state)

        deduped = deduplicate_frames(raw_frames)
        state["unique_frames"] = len(deduped)

        outputs: dict[str, Any] = {}
        gif_info: dict[str, Any] | None = None
        mp4_info: dict[str, Any] | None = None

        if deduped:
            if fmt in {"gif", "both"}:
                gif_info = export_gif(deduped, session_dir / "demo.gif")
                outputs["gif"] = gif_info
            if fmt in {"mp4", "both"}:
                mp4_info = export_mp4(deduped, session_dir / "demo.mp4")
                outputs["mp4"] = mp4_info

        keyframes = _read_keyframes_jsonl(session_dir)
        snippet = write_readme_snippet(session_dir, gif_info, mp4_info, keyframes)
        outputs["readme_snippet"] = str(snippet)
        outputs["keyframes_count"] = len(keyframes)

        state["outputs"] = outputs
        state["status"] = "completed"
        state["finished_at"] = _utc_now()
        _write_json(state_path, state)
        return state
    except Exception as exc:
        state["status"] = "error"
        state["error"] = str(exc)
        _write_json(state_path, state)
        return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Omni-Desktop Demo Studio background recorder worker.")
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--window", default=None)
    parser.add_argument("--handle", type=int, default=None)
    parser.add_argument("--fps", type=int, default=6)
    parser.add_argument("--max-width", type=int, default=1280)
    parser.add_argument("--format", dest="fmt", choices=["gif", "mp4", "both"], default="both")
    parser.add_argument("--max-duration", type=int, default=180)
    args = parser.parse_args(argv)

    run_worker_loop(
        session_dir=Path(args.session_dir),
        window=args.window,
        handle=args.handle,
        fps=args.fps,
        max_width=args.max_width,
        fmt=args.fmt,
        max_duration_sec=args.max_duration,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
