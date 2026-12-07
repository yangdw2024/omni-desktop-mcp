"""Virtual cursor, click ripples, keystroke HUD, step captions and follow-zoom for demo videos.

Background (UIA / message-based) actions never move the real mouse, so a raw recording shows UI
changing with no visible cause. The worker therefore logs every action (screen coordinates, keys,
text) to events.jsonl, and this module paints a synthetic cursor and annotations onto each frame
from that log. Because the whole log is known at render time, the cursor glides to each target and
arrives exactly when the action fires, which a live overlay could not do.
"""

from __future__ import annotations

import bisect
import json
import math
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

POINTER_KINDS = {"click", "double_click", "right_click", "move", "drag", "scroll", "type"}
CLICK_KINDS = {"click", "double_click", "right_click"}
KEY_KINDS = {"type", "press_key", "hotkey"}

ACCENT = (59, 130, 246)
RIGHT_ACCENT = (245, 158, 11)


# --------------------------------------------------------------------------------------------
# Geometry: screen coordinates -> frame pixels
# --------------------------------------------------------------------------------------------


@dataclass
class Timeline:
    """Maps wall-clock time and screen coordinates onto master-frame pixels.

    `geometry` holds (frame_index, origin_x, origin_y, source_w, source_h) entries written whenever
    the captured area moved or resized; source_* are the captured area's size in screen pixels.
    """

    t0: float
    fps: float
    frame_w: int
    frame_h: int
    geometry: list[tuple[int, int, int, int, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.geometry.sort(key=lambda g: g[0])
        self._idx = [g[0] for g in self.geometry]

    def frame_index(self, t: float) -> int:
        return max(0, int(round((t - self.t0) * self.fps)))

    def time_of(self, i: int) -> float:
        return self.t0 + i / self.fps

    def to_frame(self, i: int, x: float, y: float) -> tuple[float, float]:
        if not self.geometry:
            return float(x), float(y)
        k = max(0, bisect.bisect_right(self._idx, i) - 1)
        _, ox, oy, sw, sh = self.geometry[k]
        sx = self.frame_w / max(1, sw)
        sy = self.frame_h / max(1, sh)
        return (x - ox) * sx, (y - oy) * sy

    def source_size(self, i: int) -> tuple[int, int]:
        if not self.geometry:
            return self.frame_w, self.frame_h
        k = max(0, bisect.bisect_right(self._idx, i) - 1)
        return self.geometry[k][3], self.geometry[k][4]

    @classmethod
    def load(cls, session_dir: Path) -> Timeline | None:
        meta_path = session_dir / "timeline.json"
        if not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        geometry: list[tuple[int, int, int, int, int]] = []
        frames_path = session_dir / "frames.jsonl"
        if frames_path.is_file():
            for raw in frames_path.read_text(encoding="utf-8").splitlines():
                if raw.strip():
                    g = json.loads(raw)
                    geometry.append((int(g["i"]), int(g["ox"]), int(g["oy"]), int(g["w"]), int(g["h"])))
        return cls(t0=float(meta["t0"]), fps=float(meta["fps"]), frame_w=int(meta["frame_w"]), frame_h=int(meta["frame_h"]), geometry=geometry)


def load_events(session_dir: Path) -> list[dict[str, Any]]:
    path = session_dir / "events.jsonl"
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and "t" in ev and "kind" in ev:
            out.append(ev)
    out.sort(key=lambda e: float(e["t"]))
    return out


# --------------------------------------------------------------------------------------------
# Fonts and sprites
# --------------------------------------------------------------------------------------------


def _font_candidates(bold: bool) -> list[Path]:
    names = (
        ["msyhbd.ttc", "seguisb.ttf", "simhei.ttf", "arialbd.ttf"] if bold else ["msyh.ttc", "segoeui.ttf", "simhei.ttf", "arial.ttf"]
    )
    dirs: list[Path] = []
    windir = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT")
    if windir:
        dirs.append(Path(windir) / "Fonts")
    dirs += [Path("/usr/share/fonts/opentype/noto"), Path("/usr/share/fonts/truetype/dejavu"), Path("/System/Library/Fonts")]
    found = [d / n for d in dirs for n in names]
    found += [Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
    return found


@lru_cache(maxsize=32)
def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _font_candidates(bold):
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


@lru_cache(maxsize=8)
def cursor_sprite(height: int, pressed: bool = False) -> Image.Image:
    """Classic arrow pointer with a soft shadow and an accent dot marking the AI cursor."""
    s = 4  # supersample for smooth edges
    h = max(12, int(height * (0.86 if pressed else 1.0)))
    unit = h * s / 22.0
    pts = [(0, 0), (0, 17), (4.2, 13.2), (7.2, 20), (10, 18.8), (7, 12.2), (12.6, 12.2)]
    poly = [(2 * s + x * unit, 2 * s + y * unit) for x, y in pts]
    w_img = int(14 * unit + 8 * s)
    h_img = int(22 * unit + 8 * s)
    shadow = Image.new("RGBA", (w_img, h_img), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon([(x + 1.5 * s, y + 2 * s) for x, y in poly], fill=(0, 0, 0, 90))
    img = Image.new("RGBA", (w_img, h_img), (0, 0, 0, 0))
    img.alpha_composite(shadow)
    d = ImageDraw.Draw(img)
    d.polygon(poly, fill=(255, 255, 255, 255), outline=(17, 24, 39, 255), width=max(1, int(1.4 * s)))
    r = 2.6 * unit
    cx, cy = poly[0][0] + 9.6 * unit, poly[0][1] + 16.6 * unit
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*ACCENT, 255), outline=(255, 255, 255, 255), width=max(1, s))
    return img.resize((max(1, w_img // s), max(1, h_img // s)), Image.Resampling.LANCZOS)


def _pill(text: str, font_size: int, *, tag: str | None = None, bg=(13, 17, 23, 220), fg=(240, 246, 252, 255)) -> Image.Image:
    font = load_font(font_size, bold=False)
    tag_font = load_font(max(9, int(font_size * 0.72)), bold=True)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    tb = probe.textbbox((0, 0), text, font=font)
    tw, th = tb[2] - tb[0], max(tb[3] - tb[1], font_size)
    tag_w = 0
    if tag:
        gb = probe.textbbox((0, 0), tag, font=tag_font)
        tag_w = gb[2] - gb[0] + int(font_size * 0.9)
    pad_x, pad_y = int(font_size * 0.7), int(font_size * 0.45)
    w, h = tw + tag_w + pad_x * 2, th + pad_y * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=int(h * 0.35), fill=bg, outline=(*ACCENT, 230), width=max(1, font_size // 12))
    x = pad_x
    if tag:
        gb = d.textbbox((0, 0), tag, font=tag_font)
        gh = gb[3] - gb[1]
        d.rounded_rectangle([x - 4, h // 2 - gh, x + tag_w - int(font_size * 0.5), h // 2 + gh], radius=4, fill=(*ACCENT, 255))
        d.text((x, h // 2), tag, font=tag_font, fill=(255, 255, 255, 255), anchor="lm")
        x += tag_w
    d.text((x, h // 2), text, font=font, fill=fg, anchor="lm")
    return img


def _wrap(text: str, font, max_w: int) -> list[str]:
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        cur = ""
        for ch in para:
            trial = cur + ch
            if probe.textlength(trial, font=font) > max_w and cur:
                # break on the last space for Latin text, anywhere for CJK
                cut = cur.rfind(" ")
                if cut > len(cur) * 0.5:
                    lines.append(cur[:cut])
                    cur = cur[cut + 1 :] + ch
                else:
                    lines.append(cur)
                    cur = ch
            else:
                cur = trial
        lines.append(cur)
    return lines[:3]


def _caption_box(text: str, font_size: int, max_w: int) -> Image.Image:
    font = load_font(font_size, bold=True)
    lines = _wrap(text, font, max_w)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    widths = [probe.textlength(ln, font=font) for ln in lines]
    line_h = int(font_size * 1.35)
    pad_x, pad_y = int(font_size * 0.9), int(font_size * 0.5)
    w = int(max(widths or [0])) + pad_x * 2
    h = line_h * len(lines) + pad_y * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=int(font_size * 0.5), fill=(10, 14, 22, 205))
    for k, ln in enumerate(lines):
        d.text((w // 2, pad_y + line_h * k + line_h // 2), ln, font=font, fill=(255, 255, 255, 255), anchor="mm")
    return img


def _ease(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return 4 * u * u * u if u < 0.5 else 1 - math.pow(-2 * u + 2, 3) / 2


def _alpha(img: Image.Image, a: float) -> Image.Image:
    if a >= 0.999:
        return img
    out = img.copy()
    out.putalpha(out.getchannel("A").point(lambda v: int(v * max(0.0, a))))
    return out


# --------------------------------------------------------------------------------------------
# Renderer
# --------------------------------------------------------------------------------------------


@dataclass
class OverlayStyle:
    cursor: bool = True
    ripples: bool = True
    keys: bool = True
    captions: bool = True
    zoom: bool = False
    zoom_factor: float = 1.6
    cursor_scale: float = 1.0


@dataclass
class _Keyframe:
    t: float
    x: float
    y: float
    kind: str
    zoomable: bool = False


class OverlayRenderer:
    """Paints the synthetic cursor and annotations onto frames of size (out_w, out_h)."""

    def __init__(self, events: list[dict[str, Any]], timeline: Timeline, out_w: int, out_h: int, style: OverlayStyle | None = None) -> None:
        self.tl = timeline
        self.w, self.h = out_w, out_h
        self.k = out_w / max(1, timeline.frame_w)
        self.style = style or OverlayStyle()
        self.keys_ev = [e for e in events if e["kind"] in KEY_KINDS and (e.get("text") or e.get("keys"))]
        self.captions = [e for e in events if e["kind"] == "caption" and e.get("text")]
        self.clicks: list[_Keyframe] = []
        self.path: list[_Keyframe] = []
        for e in events:
            if e["kind"] not in POINTER_KINDS or e.get("x") is None or e.get("y") is None:
                continue
            t = float(e["t"])
            if e["kind"] == "drag" and e.get("to_x") is not None:
                dur = max(0.1, float(e.get("duration_ms") or 250) / 1000.0)
                self.path.append(self._kf(t - dur, e["x"], e["y"], "press"))
                self.path.append(self._kf(t, e["to_x"], e["to_y"], "drag"))
                continue
            kf = self._kf(t, e["x"], e["y"], e["kind"])
            if e["kind"] in CLICK_KINDS or e["kind"] == "type":
                # Zoom only onto small targets; zooming into a large text area shows empty space.
                sw, sh = self.tl.source_size(self.tl.frame_index(t))
                tw, th = e.get("tw"), e.get("th")
                kf.zoomable = tw is None or (tw / max(1, sw) < 0.45 and th / max(1, sh) < 0.45)
            self.path.append(kf)
            if e["kind"] in CLICK_KINDS:
                self.clicks.append(kf)
        self.path.sort(key=lambda p: p.t)
        self._path_t = [p.t for p in self.path]
        base = max(16, int(out_h / 34 * self.style.cursor_scale))
        self.cursor_h = base
        self.font_size = max(12, int(out_h / 40))

    def _kf(self, t: float, x: float, y: float, kind: str) -> _Keyframe:
        fx, fy = self.tl.to_frame(self.tl.frame_index(t), float(x), float(y))
        return _Keyframe(t, fx * self.k, fy * self.k, kind)

    # ---- cursor path -------------------------------------------------------------------
    def cursor_at(self, t: float) -> tuple[float, float] | None:
        if not self.path:
            return None
        n = bisect.bisect_left(self._path_t, t)
        if n >= len(self.path):
            last = self.path[-1]
            return last.x, last.y
        nxt = self.path[n]
        prev = _Keyframe(self.tl.t0, self.w / 2, self.h / 2, "start") if n == 0 else self.path[n - 1]
        dist = math.hypot(nxt.x - prev.x, nxt.y - prev.y)
        glide = min(0.75, max(0.25, dist / max(1.0, self.w) * 0.9 + 0.18))
        glide = min(glide, max(0.05, nxt.t - prev.t - 0.03)) if prev.kind != "press" else max(0.05, nxt.t - prev.t)
        start = nxt.t - glide
        if t <= start:
            return prev.x, prev.y
        u = _ease((t - start) / glide)
        return prev.x + (nxt.x - prev.x) * u, prev.y + (nxt.y - prev.y) * u

    def _pressed(self, t: float) -> bool:
        return any(-0.06 <= t - c.t <= 0.12 for c in self.clicks)

    # ---- zoom ------------------------------------------------------------------------------
    def zoom_at(self, t: float) -> float:
        if not self.style.zoom or not self.path:
            return 1.0
        z = 0.0
        for p in self.path:
            if not p.zoomable:
                continue
            a, b = p.t - 0.55, p.t + 1.3
            if t < a or t > b:
                continue
            w = min(1.0, (t - a) / 0.35, (b - t) / 0.35)
            z = max(z, _ease(w))
        return 1.0 + (self.style.zoom_factor - 1.0) * z

    # ---- painting --------------------------------------------------------------------------
    def render(self, img: Image.Image, t: float) -> Image.Image:
        st = self.style
        if st.ripples:
            for c in self.clicks:
                u = (t - c.t) / 0.5
                if 0.0 <= u <= 1.0:
                    self._ripple(img, c, u)
        pos = self.cursor_at(t) if st.cursor else None
        if pos is not None:
            spr = cursor_sprite(self.cursor_h, self._pressed(t))
            img.paste(spr, (int(pos[0]) - 2, int(pos[1]) - 2), spr)
        if st.keys:
            self._key_hud(img, t)
        if st.captions:
            self._caption(img, t)
        z = self.zoom_at(t)
        if z > 1.001 and pos is not None:
            cw, ch = self.w / z, self.h / z
            cx = min(max(pos[0], cw / 2), self.w - cw / 2)
            cy = min(max(pos[1], ch / 2), self.h - ch / 2)
            box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
            img = img.resize((self.w, self.h), Image.Resampling.BILINEAR, box=box)
        return img

    def _ripple(self, img: Image.Image, c: _Keyframe, u: float) -> None:
        color = RIGHT_ACCENT if c.kind == "right_click" else ACCENT
        r_max = self.cursor_h * 1.6
        size = int(r_max * 2 + 8)
        patch = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(patch)
        rings = 2 if c.kind == "double_click" else 1
        for k in range(rings):
            uu = u - k * 0.25
            if uu < 0:
                continue
            r = 4 + (r_max - 4) * _ease(uu)
            a = int(220 * (1 - uu))
            cx = cy = size / 2
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*color, a), width=max(2, self.cursor_h // 8))
            d.ellipse([cx - r * 0.35, cy - r * 0.35, cx + r * 0.35, cy + r * 0.35], fill=(*color, int(a * 0.35)))
        img.paste(patch, (int(c.x - size / 2), int(c.y - size / 2)), patch)

    def _key_hud(self, img: Image.Image, t: float) -> None:
        active = None
        for e in self.keys_ev:
            dt = t - float(e["t"])
            if -0.1 <= dt <= 1.6:
                active = (e, dt)
        if active is None:
            return
        e, dt = active
        if e["kind"] == "type":
            text = str(e.get("text") or "").replace("\n", " ⏎ ")
            text = text if len(text) <= 42 else text[:41] + "…"
            pill = _pill(text, self.font_size, tag="TYPE")
        else:
            keys = e.get("keys") or [e.get("text")]
            pill = _pill(" + ".join(str(k).capitalize() if len(str(k)) > 1 else str(k).upper() for k in keys), self.font_size, tag="KEY")
        fade = min(1.0, (1.6 - dt) / 0.3, (dt + 0.1) / 0.1)
        pill = _alpha(pill, fade)
        margin = int(self.font_size * 1.2)
        img.paste(pill, (self.w - pill.width - margin, margin), pill)

    def _caption(self, img: Image.Image, t: float) -> None:
        for n, e in enumerate(self.captions):
            start = float(e["t"])
            end = float(self.captions[n + 1]["t"]) if n + 1 < len(self.captions) else start + max(3.0, len(str(e["text"])) / 8.0)
            if start <= t < end:
                box = _caption_box(str(e["text"]), int(self.font_size * 1.15), int(self.w * 0.8))
                fade = min(1.0, (t - start) / 0.2, (end - t) / 0.25)
                box = _alpha(box, fade)
                img.paste(box, ((self.w - box.width) // 2, self.h - box.height - int(self.font_size * 1.5)), box)
                return


def write_srt(events: list[dict[str, Any]], t0: float, out_path: Path, duration_sec: float | None = None) -> Path | None:
    """Export step captions as SRT so platforms with their own subtitle tracks can use them."""
    caps = [e for e in events if e["kind"] == "caption" and e.get("text")]
    if not caps:
        return None

    def ts(sec: float) -> str:
        sec = max(0.0, sec)
        h, rem = divmod(int(sec * 1000), 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    lines: list[str] = []
    for n, e in enumerate(caps):
        start = float(e["t"]) - t0
        end = float(caps[n + 1]["t"]) - t0 if n + 1 < len(caps) else start + max(3.0, len(str(e["text"])) / 8.0)
        if duration_sec:
            end = min(end, duration_sec)
        lines += [str(n + 1), f"{ts(start)} --> {ts(end)}", str(e["text"]), ""]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
