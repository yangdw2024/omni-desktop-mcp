"""Locate FFmpeg, pick a working hardware encoder, run commands safely, probe and inspect outputs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from fractions import Fraction
from pathlib import Path
from typing import Any

FFMPEG_ENV = "OMNI_DESKTOP_FFMPEG"
FFPROBE_ENV = "OMNI_DESKTOP_FFPROBE"
ENCODER_ENV = "OMNI_DESKTOP_ENCODER"

# Fastest first. Each candidate is live-tested once per FFmpeg binary: an encoder that is compiled in
# can still fail at runtime (e.g. FFmpeg 9.x NVENC needs NVIDIA driver >= 610; no iGPU for QSV).
H264_CANDIDATES: tuple[str, ...] = ("h264_nvenc", "h264_amf", "h264_qsv", "libx264")
REQUIRED_FILTERS: tuple[str, ...] = ("scale", "pad", "palettegen", "paletteuse", "tile", "boxblur", "overlay", "fps")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_encoder_cache: dict[str, str] = {}
_encoder_probe_log: dict[str, dict[str, bool]] = {}
_cache_lock = threading.Lock()


def find_ffmpeg() -> str | None:
    env = os.environ.get(FFMPEG_ENV, "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    return shutil.which("ffmpeg")


def find_ffprobe(ffmpeg: str | None = None) -> str | None:
    env = os.environ.get(FFPROBE_ENV, "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    ff = ffmpeg or find_ffmpeg()
    if ff:
        ff_path = Path(ff)
        sibling = ff_path.with_name("ffprobe" + ff_path.suffix)
        if sibling.is_file():
            return str(sibling)
    return shutil.which("ffprobe")


def run_ffmpeg(args: list[str], *, timeout: float = 300.0, dry_run: bool = False) -> dict[str, Any]:
    """Run an FFmpeg/FFprobe command (args[0] is the binary). A hung process is killed and reported."""
    if dry_run:
        return {"ok": True, "dry_run": True, "cmd": args}
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout_after_{int(timeout)}s", "cmd": args}
    except OSError as exc:
        return {"ok": False, "error": f"spawn_failed: {exc}", "cmd": args}
    tail = (proc.stderr or "").strip().splitlines()[-6:]
    return {"ok": proc.returncode == 0, "returncode": proc.returncode, "stderr_tail": tail, "stdout": proc.stdout, "cmd": args}


def probe_encoder(ffmpeg: str, encoder: str, timeout: float = 20.0) -> bool:
    res = run_ffmpeg(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=c=black:s=640x360:r=30:d=0.2", "-c:v", encoder, "-f", "null", "-",
        ],
        timeout=timeout,
    )
    return bool(res.get("ok"))


def pick_h264_encoder(ffmpeg: str) -> str:
    """Return the fastest H.264 encoder that actually works with this FFmpeg binary on this machine."""
    forced = os.environ.get(ENCODER_ENV, "").strip()
    if forced:
        return forced
    with _cache_lock:
        if ffmpeg in _encoder_cache:
            return _encoder_cache[ffmpeg]
    results: dict[str, bool] = {}
    chosen = "libx264"
    for enc in H264_CANDIDATES:
        ok = probe_encoder(ffmpeg, enc)
        results[enc] = ok
        if ok:
            chosen = enc
            break
    with _cache_lock:
        _encoder_cache[ffmpeg] = chosen
        _encoder_probe_log[ffmpeg] = results
    return chosen


def encoder_args(encoder: str, *, quality: str = "delivery", bitrate_bps: int | None = None) -> list[str]:
    """Encoder flags. quality='master' keeps near-lossless intermediates; 'delivery' targets publishable size."""
    master = quality == "master"
    if bitrate_bps:
        kbps = max(200, int(bitrate_bps / 1000))
        rate = ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.5)}k", "-bufsize", f"{kbps * 2}k"]
        if encoder == "libx264":
            return ["-c:v", "libx264", "-preset", "medium", *rate]
        if encoder == "h264_nvenc":
            return ["-c:v", encoder, "-preset", "p5", "-rc", "vbr", *rate]
        return ["-c:v", encoder, *rate]
    if encoder == "h264_nvenc":
        return ["-c:v", encoder, "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "16" if master else "23", "-b:v", "0"]
    if encoder == "h264_amf":
        qp = "16" if master else "23"
        return ["-c:v", encoder, "-quality", "quality", "-rc", "cqp", "-qp_i", qp, "-qp_p", qp, "-qp_b", qp]
    if encoder == "h264_qsv":
        return ["-c:v", encoder, "-preset", "medium", "-global_quality", "18" if master else "24"]
    return ["-c:v", "libx264", "-preset", "veryfast" if master else "medium", "-crf", "16" if master else "22"]


def _parse_rate(raw: str | None) -> float | None:
    if not raw or raw in {"0/0", "N/A"}:
        return None
    try:
        return round(float(Fraction(raw)), 3)
    except (ValueError, ZeroDivisionError):
        return None


def ffprobe_info(path: str | Path, *, timeout: float = 60.0) -> dict[str, Any]:
    """Measure a media file: container duration/size and the first video stream's geometry, rate and codec."""
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "error": f"not_found: {p}"}
    probe = find_ffprobe()
    if not probe:
        return {"ok": False, "error": "ffprobe_not_found", "size_bytes": p.stat().st_size}
    res = run_ffmpeg(
        [probe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-select_streams", "v:0", str(p)],
        timeout=timeout,
    )
    if not res.get("ok"):
        return {"ok": False, "error": "ffprobe_failed", "stderr_tail": res.get("stderr_tail")}
    data = json.loads(res.get("stdout") or "{}")
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration") or stream.get("duration") or 0.0)
    return {
        "ok": True,
        "path": str(p),
        "format": fmt.get("format_name"),
        "codec": stream.get("codec_name"),
        "pix_fmt": stream.get("pix_fmt"),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "fps": _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate")),
        "duration_sec": round(duration, 3),
        "size_bytes": p.stat().st_size,
        "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
    }


def contact_sheet(
    video: str | Path,
    out_png: str | Path,
    *,
    cols: int = 4,
    rows: int = 3,
    tile_width: int = 320,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Tile evenly spaced frames into one PNG so a multimodal agent can look at the whole result at once."""
    ff = find_ffmpeg()
    if not ff:
        return {"ok": False, "error": "ffmpeg_not_found"}
    src, dst = Path(video), Path(out_png)
    if src.resolve() == dst.resolve():
        return {"ok": False, "error": "refusing_to_overwrite_input"}
    info = ffprobe_info(src)
    duration = float(info.get("duration_sec") or 0.0)
    n = max(1, cols * rows)
    rate = f"{n}/{duration:.3f}" if duration > 0.05 else "1"
    vf = f"fps={rate},scale={int(tile_width)}:-2:flags=bicubic,tile={int(cols)}x{int(rows)}:padding=4:margin=4:color=0x0d1117"
    res = run_ffmpeg(
        [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf", vf, "-frames:v", "1", "-update", "1", str(dst)],
        timeout=timeout,
    )
    if not res.get("ok") or not dst.is_file():
        return {"ok": False, "error": "contact_sheet_failed", "stderr_tail": res.get("stderr_tail")}
    return {"ok": True, "path": str(dst), "tiles": n}


def _list_names(ffmpeg: str, flag: str) -> set[str]:
    res = run_ffmpeg([ffmpeg, "-hide_banner", flag], timeout=30.0)
    names: set[str] = set()
    for line in (res.get("stdout") or "").splitlines():
        m = re.match(r"^\s*[A-Z.|]{2,8}\s+(\S+)\s", line)
        if m:
            names.add(m.group(1))
    return names


def detect_douyin_cli() -> dict[str, Any]:
    """Non-blocking probe for optional external douyin-open-cli / @open-dy/interest-card-cli."""
    douyin_bin = shutil.which("douyin-open-cli")
    card_bin = shutil.which("interest-card-cli")
    return {
        "douyin_open_cli": douyin_bin,
        "interest_card_cli": card_bin,
        "available": bool(douyin_bin or card_bin),
        "packages": ["douyin-open-cli", "@open-dy/interest-card-cli"],
    }


def doctor() -> dict[str, Any]:
    """Report what the media engine can do on this machine and how to fix what is missing."""
    ff = find_ffmpeg()
    report: dict[str, Any] = {
        "ffmpeg": ff,
        "ffprobe": find_ffprobe(ff),
        "fixes": [],
        "integrations": {"douyin_open_cli": detect_douyin_cli()},
    }
    if not ff:
        report["ok"] = False
        report["fixes"].append(
            f"Install FFmpeg (e.g. a gyan.dev full build) on a data drive and set the {FFMPEG_ENV} environment "
            "variable to its ffmpeg.exe, or put ffmpeg on PATH."
        )
        return report
    ver = run_ffmpeg([ff, "-hide_banner", "-version"], timeout=20.0)
    report["version"] = ((ver.get("stdout") or "").splitlines() or [""])[0]
    filters = _list_names(ff, "-filters")
    report["missing_filters"] = [f for f in REQUIRED_FILTERS if f not in filters]
    report["optional_filters"] = {f: f in filters for f in ("ddagrab", "subtitles", "drawtext", "zoompan", "mpdecimate")}
    chosen = pick_h264_encoder(ff)
    report["h264_encoder"] = chosen
    report["encoder_probe"] = _encoder_probe_log.get(ff, {})
    if report["encoder_probe"].get("h264_nvenc") is False:
        report["fixes"].append(
            "h264_nvenc is compiled in but failed to open; FFmpeg 9.x NVENC needs a newer NVIDIA driver (>= 610). "
            "Updating the driver enables GPU encoding; the engine falls back automatically meanwhile."
        )
    if not report["ffprobe"]:
        report["fixes"].append(f"ffprobe was not found next to ffmpeg; set {FFPROBE_ENV} so exports can be verified.")
    if report["missing_filters"]:
        report["fixes"].append("This FFmpeg build lacks required filters; use a 'full' build.")
    try:
        import windows_capture  # noqa: F401

        report["windows_graphics_capture"] = True
    except Exception:
        report["windows_graphics_capture"] = False
        report["fixes"].append('Optional: pip install "omni-desktop-mcp[capture]" for 30 fps GPU window capture (WGC).')
    report["ok"] = not report["missing_filters"] and bool(report["ffprobe"])
    return report
