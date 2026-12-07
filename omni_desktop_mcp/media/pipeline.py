"""Streaming encode, overlay compositing and preset exports.

Frames are piped straight into FFmpeg (constant memory, no temporary PNGs). The overlay pass decodes
the master, paints the synthetic cursor/annotations in Python, and re-encodes on the fastest working
H.264 encoder. Exports are probed and checked against their preset; size-capped presets retry with
lower bitrate / fps / width until they fit.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from omni_desktop_mcp.media.ffmpeg_tools import (
    contact_sheet,
    encoder_args,
    ffprobe_info,
    find_ffmpeg,
    pick_h264_encoder,
    run_ffmpeg,
)
from omni_desktop_mcp.media.overlay import OverlayRenderer
from omni_desktop_mcp.media.presets import Preset, check

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _even(n: int) -> int:
    return max(2, int(n) - (int(n) % 2))


def fit_size(w: int, h: int, max_w: int, max_h: int) -> tuple[int, int]:
    scale = min(1.0, max_w / max(1, w), max_h / max(1, h))
    return _even(round(w * scale)), _even(round(h * scale))


class RawStreamEncoder:
    """Pipe fixed-size raw frames into FFmpeg and encode an H.264 MP4 at a constant frame rate."""

    def __init__(
        self,
        out_path: Path,
        width: int,
        height: int,
        fps: float,
        *,
        pix_fmt: str = "rgb24",
        quality: str = "master",
        out_size: tuple[int, int] | None = None,
        ffmpeg: str | None = None,
        encoder: str | None = None,
    ) -> None:
        ff = ffmpeg or find_ffmpeg()
        if not ff:
            raise RuntimeError("ffmpeg_not_found")
        self.width, self.height = width, height
        self.frame_bytes = width * height * (4 if pix_fmt == "bgra" else 3)
        self.encoder = encoder or pick_h264_encoder(ff)
        ow, oh = out_size or (_even(width), _even(height))
        vf = f"scale={ow}:{oh}:flags=bicubic,format=yuv420p"
        self.out_path = out_path
        self.log_path = out_path.with_suffix(out_path.suffix + ".ffmpeg.log")
        cmd = [
            ff, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", pix_fmt, "-s", f"{width}x{height}", "-r", f"{fps:g}", "-i", "-",
            "-vf", vf, *encoder_args(self.encoder, quality=quality), "-movflags", "+faststart", str(out_path),
        ]
        self.cmd = cmd
        self._log = self.log_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._log, creationflags=_NO_WINDOW)
        self.frames = 0

    def write(self, raw: bytes) -> None:
        if len(raw) != self.frame_bytes:
            raise ValueError(f"frame has {len(raw)} bytes, expected {self.frame_bytes}")
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw)
        self.frames += 1

    def close(self, timeout: float = 600.0) -> dict[str, Any]:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            rc = -9
        finally:
            self._log.close()
        log_tail = self.log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:] if self.log_path.is_file() else []
        ok = rc == 0 and self.out_path.is_file()
        if ok:
            self.log_path.unlink(missing_ok=True)
        return {"ok": ok, "returncode": rc, "frames": self.frames, "encoder": self.encoder, "path": str(self.out_path), "stderr_tail": log_tail}


def compose(
    master: Path,
    out_path: Path,
    renderer: OverlayRenderer | None,
    *,
    fps: float,
    out_size: tuple[int, int],
    t0: float,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Decode `master`, paint the overlay on every frame, encode the delivery MP4."""
    ff = find_ffmpeg()
    if not ff:
        return {"ok": False, "error": "ffmpeg_not_found"}
    if master.resolve() == out_path.resolve():
        return {"ok": False, "error": "refusing_to_overwrite_input"}
    ow, oh = out_size
    if renderer is None:
        enc = pick_h264_encoder(ff)
        res = run_ffmpeg(
            [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(master),
             "-vf", f"scale={ow}:{oh}:flags=lanczos,format=yuv420p", *encoder_args(enc), "-movflags", "+faststart", str(out_path)],
            timeout=timeout,
        )
        return {"ok": bool(res.get("ok")) and out_path.is_file(), "encoder": enc, "path": str(out_path), "stderr_tail": res.get("stderr_tail"), "overlay": False}

    dec_cmd = [ff, "-hide_banner", "-loglevel", "error", "-i", str(master), "-vf", f"scale={ow}:{oh}:flags=lanczos", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    encoder = RawStreamEncoder(out_path, ow, oh, fps, pix_fmt="rgb24", quality="delivery", ffmpeg=ff)
    frame_bytes = ow * oh * 3
    i = 0
    try:
        assert dec.stdout is not None
        while True:
            buf = dec.stdout.read(frame_bytes)
            if not buf or len(buf) < frame_bytes:
                break
            img = Image.frombuffer("RGB", (ow, oh), buf, "raw", "RGB", 0, 1).copy()
            img = renderer.render(img, t0 + i / fps)
            encoder.write(img.tobytes())
            i += 1
    finally:
        if dec.stdout:
            dec.stdout.close()
        dec.wait(timeout=60)
        res = encoder.close(timeout=timeout)
    res["overlay"] = True
    res["frames"] = i
    return res


def _size_target_bitrate(preset: Preset, duration: float) -> int | None:
    if not preset.max_bytes or duration <= 0:
        return None
    return int(preset.max_bytes * 8 * 0.9 / duration)


def export_preset(
    src: Path,
    preset: Preset,
    out_dir: Path | None = None,
    *,
    dry_run: bool = False,
    sheet: bool = True,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Render `src` for `preset`, then probe + check it (and write a contact sheet for MP4 outputs)."""
    ff = find_ffmpeg()
    if not ff:
        return {"ok": False, "preset": preset.name, "error": "ffmpeg_not_found"}
    src = Path(src)
    info = ffprobe_info(src)
    if not info.get("ok"):
        return {"ok": False, "preset": preset.name, "error": f"source_probe_failed: {info.get('error')}"}
    out_dir = Path(out_dir) if out_dir else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = {"mp4": "mp4", "gif": "gif", "webp": "webp"}[preset.kind]
    out = out_dir / f"{src.stem}.{preset.name}.{ext}"
    if out.resolve() == src.resolve():
        return {"ok": False, "preset": preset.name, "error": "refusing_to_overwrite_input"}

    sw, sh = int(info["width"]), int(info["height"])
    duration = float(info.get("duration_sec") or 0.0)
    if preset.max_duration_sec and duration > preset.max_duration_sec:
        duration = preset.max_duration_sec
    trim = ["-t", f"{preset.max_duration_sec:.3f}"] if preset.max_duration_sec else []

    attempts: list[dict[str, Any]] = []
    if preset.kind == "mp4":
        enc = pick_h264_encoder(ff)
        fps = min(preset.fps, int(round(info.get("fps") or preset.fps)))
        bitrate = _size_target_bitrate(preset, duration)
        for _attempt in range(3):
            if preset.canvas:
                cw, ch = preset.canvas
                fg_w, fg_h = fit_size(sw, sh, cw, ch)
                graph = (
                    f"[0:v]fps={fps},split=2[a][b];"
                    f"[a]scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch},boxblur=24:2,eq=brightness=-0.08[bg];"
                    f"[b]scale={fg_w}:{fg_h}:flags=lanczos[fg];"
                    f"[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]"
                )
                vargs = ["-filter_complex", graph, "-map", "[v]"]
            else:
                ow, oh = fit_size(sw, sh, preset.max_width, preset.max_height)
                vargs = ["-vf", f"fps={fps},scale={ow}:{oh}:flags=lanczos,format=yuv420p"]
            cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *trim, *vargs,
                   *encoder_args(enc, bitrate_bps=bitrate), "-an", "-movflags", "+faststart", str(out)]
            res = run_ffmpeg(cmd, timeout=timeout, dry_run=dry_run)
            attempts.append({"cmd": cmd, "ok": res.get("ok"), "bitrate": bitrate, "stderr_tail": res.get("stderr_tail")})
            if dry_run or not res.get("ok"):
                break
            if not preset.max_bytes or out.stat().st_size <= preset.max_bytes or bitrate is None:
                break
            bitrate = int(bitrate * 0.75)
    else:
        steps = [(preset.fps, preset.max_width), (10, int(preset.max_width * 0.85)), (8, int(preset.max_width * 0.72)), (6, int(preset.max_width * 0.6))]
        for fps, width in steps:
            ow, _ = fit_size(sw, sh, width, preset.max_height)
            if preset.kind == "gif":
                graph = (
                    f"fps={fps},scale={ow}:-2:flags=lanczos,split[a][b];"
                    f"[a]palettegen=stats_mode=diff:max_colors=256[p];[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle"
                )
                cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *trim, "-filter_complex", graph, "-loop", "0", str(out)]
            else:
                cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *trim,
                       "-vf", f"fps={fps},scale={ow}:-2:flags=lanczos", "-c:v", "libwebp_anim", "-q:v", "70",
                       "-compression_level", "5", "-loop", "0", "-an", str(out)]
            res = run_ffmpeg(cmd, timeout=timeout, dry_run=dry_run)
            attempts.append({"cmd": cmd, "ok": res.get("ok"), "fps": fps, "width": ow, "stderr_tail": res.get("stderr_tail")})
            if dry_run or not res.get("ok"):
                break
            if not preset.max_bytes or out.stat().st_size <= preset.max_bytes:
                break

    if dry_run:
        return {"ok": True, "dry_run": True, "preset": preset.name, "output": str(out), "commands": [a["cmd"] for a in attempts]}
    if not out.is_file() or not attempts or not attempts[-1].get("ok"):
        return {"ok": False, "preset": preset.name, "error": "encode_failed", "attempts": attempts}

    out_info = ffprobe_info(out)
    if preset.kind == "webp" and not out_info.get("ok"):
        # FFmpeg cannot demux animated WebP; fall back to a size-only check rather than a false failure.
        out_info = {"ok": True, "path": str(out), "codec": "webp", "size_bytes": out.stat().st_size,
                    "size_mb": round(out.stat().st_size / (1024 * 1024), 2), "note": "animated webp is not probeable by ffprobe"}
    issues = check(out_info, preset)
    result: dict[str, Any] = {
        "ok": not issues,
        "preset": preset.name,
        "path": str(out),
        "probe": out_info,
        "issues": issues,
        "attempts": len(attempts),
    }
    if sheet and preset.kind == "mp4":
        cs = contact_sheet(out, out.with_suffix(".sheet.png"))
        if cs.get("ok"):
            result["contact_sheet"] = cs["path"]
    return result


def legacy_frames_to_mp4(frames: list[tuple[Image.Image, int]], out_path: Path) -> dict[str, Any]:
    """Encode in-memory (image, duration_ms) frames as a VFR MP4 through a concat list (compatibility path)."""
    ff = find_ffmpeg()
    if not ff:
        return {"ok": False, "skipped": True, "reason": "ffmpeg_not_found"}
    base_w, base_h = frames[0][0].width, frames[0][0].height
    ew, eh = base_w + (base_w % 2), base_h + (base_h % 2)
    enc = pick_h264_encoder(ff)
    with tempfile.TemporaryDirectory(prefix="omni-mp4-") as tmp:
        tmp_path = Path(tmp)
        lines: list[str] = []
        last: Path | None = None
        for idx, (img, dur_ms) in enumerate(frames):
            rgb = img.convert("RGB")
            if rgb.size != (ew, eh):
                canvas = Image.new("RGB", (ew, eh), (13, 17, 23))
                canvas.paste(rgb.crop((0, 0, min(rgb.width, ew), min(rgb.height, eh))), (0, 0))
                rgb = canvas
            f = tmp_path / f"f_{idx:05d}.png"
            rgb.save(f, format="PNG", compress_level=1)
            esc = f.as_posix().replace("'", "'\\''")
            lines += [f"file '{esc}'", f"duration {max(0.04, dur_ms / 1000.0):.3f}"]
            last = f
        if last is not None:
            lines.append(f"file '{last.as_posix()}'")
        concat = tmp_path / "concat.txt"
        concat.write_text("\n".join(lines) + "\n", encoding="utf-8")
        res = run_ffmpeg(
            [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
             "-fps_mode", "vfr", "-pix_fmt", "yuv420p", *encoder_args(enc), "-movflags", "+faststart", str(out_path)],
            timeout=180,
        )
    if not res.get("ok") or not out_path.is_file():
        return {"ok": False, "error": " ".join(res.get("stderr_tail") or ["ffmpeg_failed"])[:300]}
    size = out_path.stat().st_size
    return {"ok": True, "path": str(out_path), "frames": len(frames), "width": ew, "height": eh, "encoder": enc,
            "size_bytes": size, "size_mb": round(size / (1024 * 1024), 2)}
