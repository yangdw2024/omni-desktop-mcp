"""Delivery presets for the places demo media gets published, and a checker for each.

Limits reflect each platform's published upload rules at the time of writing; they are plain data so
they can be adjusted without touching the encoder code.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

MB = 1024 * 1024


@dataclass(frozen=True)
class Preset:
    name: str
    kind: str  # "mp4" | "gif" | "webp"
    description: str
    max_width: int
    max_height: int
    fps: int
    max_bytes: int | None = None
    max_duration_sec: float | None = None
    canvas: tuple[int, int] | None = None  # fixed output canvas (vertical platforms); content is letterboxed on a blurred copy

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


PRESETS: dict[str, Preset] = {
    p.name: p
    for p in (
        Preset("github-gif", "gif", "GitHub README / issue GIF (10 MB upload limit)", 960, 1080, 12, max_bytes=10 * MB),
        Preset("github-mp4", "mp4", "GitHub README / PR / release video (10 MB limit on free plans)", 1920, 1080, 30, max_bytes=10 * MB),
        Preset("webp-docs", "webp", "Animated WebP for docs sites (smaller than GIF)", 960, 1080, 12, max_bytes=5 * MB),
        Preset("bilibili", "mp4", "Bilibili 1080p upload", 1920, 1080, 30),
        Preset("youtube", "mp4", "YouTube 1440p upload", 2560, 1440, 30),
        Preset("x", "mp4", "X (Twitter) video: <= 1920x1200, <= 140 s, <= 512 MB", 1920, 1200, 30, max_bytes=512 * MB, max_duration_sec=140),
        Preset("douyin", "mp4", "Douyin / TikTok / Shorts vertical 9:16", 1080, 1920, 30, max_duration_sec=900, canvas=(1080, 1920)),
        Preset("xiaohongshu", "mp4", "Xiaohongshu 3:4 portrait feed video", 1080, 1440, 30, max_duration_sec=900, canvas=(1080, 1440)),
    )
}


def get_preset(name: str) -> Preset:
    key = (name or "").strip().lower()
    if key not in PRESETS:
        raise KeyError(f"unknown preset '{name}'. Available: {', '.join(sorted(PRESETS))}")
    return PRESETS[key]


def parse_preset_list(raw: str | list[str] | None) -> list[Preset]:
    if not raw:
        return []
    names = raw if isinstance(raw, list) else [s for s in str(raw).replace(";", ",").split(",")]
    out: list[Preset] = []
    for n in names:
        n = n.strip()
        if n:
            p = get_preset(n)
            if p not in out:
                out.append(p)
    return out


def check(info: dict[str, Any], preset: Preset) -> list[str]:
    """Return human-readable violations of `preset` for a probed file (empty list = compliant)."""
    if not info.get("ok"):
        return [f"probe_failed: {info.get('error')}"]
    issues: list[str] = []
    w, h = int(info.get("width") or 0), int(info.get("height") or 0)
    if preset.canvas:
        if (w, h) != preset.canvas:
            issues.append(f"frame {w}x{h} != required canvas {preset.canvas[0]}x{preset.canvas[1]}")
    elif w > preset.max_width or h > preset.max_height:
        issues.append(f"frame {w}x{h} exceeds {preset.max_width}x{preset.max_height}")
    fps = info.get("fps")
    if fps and fps > preset.fps + 0.5:
        issues.append(f"fps {fps} exceeds {preset.fps}")
    size = int(info.get("size_bytes") or 0)
    if preset.max_bytes and size > preset.max_bytes:
        issues.append(f"size {size / MB:.2f} MB exceeds {preset.max_bytes / MB:.0f} MB")
    dur = float(info.get("duration_sec") or 0.0)
    if preset.max_duration_sec and dur > preset.max_duration_sec + 0.05:
        issues.append(f"duration {dur:.1f}s exceeds {preset.max_duration_sec:.0f}s")
    if preset.kind == "mp4":
        if info.get("codec") != "h264":
            issues.append(f"codec {info.get('codec')} is not h264")
        if info.get("pix_fmt") not in {"yuv420p", "nv12"}:
            issues.append(f"pix_fmt {info.get('pix_fmt')} is not yuv420p")
        if w % 2 or h % 2:
            issues.append("odd frame dimensions are not playable everywhere")
    elif preset.kind == "gif" and info.get("codec") != "gif":
        issues.append(f"codec {info.get('codec')} is not gif")
    elif preset.kind == "webp" and info.get("codec") not in {"webp", None}:
        issues.append(f"codec {info.get('codec')} is not webp")
    return issues
