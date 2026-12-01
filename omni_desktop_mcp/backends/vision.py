"""Visual grounding helpers: multi-scale OpenCV icon template matching, Set-of-Mark (SoM) grid overlay, and zoom."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from omni_desktop_mcp.models import Rect

TEMPLATE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GRID_REF_RE = re.compile(r"^grid:([A-Za-z])(\d+)$", re.IGNORECASE)


def default_template_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_TEMPLATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "templates"


def validate_template_name(name: str) -> str:
    clean = (name or "").strip()
    if not TEMPLATE_NAME_RE.fullmatch(clean):
        raise ValueError(f"invalid_template_name: '{name}' must match ^[A-Za-z0-9_-]{{1,64}}$.")
    return clean


def resolve_template_path(template_path: str, template_dir: Path | None = None) -> Path:
    p = Path(template_path)
    if p.is_file():
        return p
    base = template_dir or default_template_dir()
    if TEMPLATE_NAME_RE.fullmatch(template_path.strip()):
        cand = base / f"{template_path.strip()}.png"
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"template_not_found: '{template_path}' does not exist.")


def save_template_crop(
    image: Image.Image,
    origin: Rect,
    region: Rect,
    name: str,
    template_dir: Path | None = None,
) -> Path:
    safe = validate_template_name(name)
    x1 = max(0, region.x - origin.x)
    y1 = max(0, region.y - origin.y)
    x2 = min(image.width, region.right - origin.x)
    y2 = min(image.height, region.bottom - origin.y)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("invalid_region: template crop lies outside the captured image.")
    crop = image.crop((x1, y1, x2, y2))
    out_dir = template_dir or default_template_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{safe}.png"
    crop.save(out_path, format="PNG")
    return out_path


def _nms_matches(matches: list[dict[str, Any]], iou_threshold: float = 0.35) -> list[dict[str, Any]]:
    ordered = sorted(matches, key=lambda m: m["score"], reverse=True)
    kept: list[dict[str, Any]] = []
    for cand in ordered:
        cx1, cy1 = cand["x"], cand["y"]
        cx2, cy2 = cx1 + cand["w"], cy1 + cand["h"]
        overlap = False
        for k in kept:
            kx1, ky1 = k["x"], k["y"]
            kx2, ky2 = kx1 + k["w"], ky1 + k["h"]
            ix1, iy1 = max(cx1, kx1), max(cy1, ky1)
            ix2, iy2 = min(cx2, kx2), min(cy2, ky2)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                union = (cand["w"] * cand["h"]) + (k["w"] * k["h"]) - inter
                if union > 0 and (inter / union) > iou_threshold:
                    overlap = True
                    break
        if not overlap:
            kept.append(cand)
    return kept


def match_template_multiscale(
    screen_img: Image.Image,
    origin: Rect,
    template_img: Image.Image,
    threshold: float = 0.82,
    scales: tuple[float, ...] = (0.8, 0.9, 1.0, 1.1, 1.25),
    max_matches: int = 8,
) -> list[dict[str, Any]]:
    """Find icon template occurrences across multiple scales, returning physical screen rects."""
    import cv2
    import numpy as np

    hay = cv2.cvtColor(np.array(screen_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    tmpl_base = cv2.cvtColor(np.array(template_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    th0, tw0 = tmpl_base.shape[:2]
    hh, hw = hay.shape[:2]

    raw_hits: list[dict[str, Any]] = []
    for scale in scales:
        nw = max(4, int(round(tw0 * scale)))
        nh = max(4, int(round(th0 * scale)))
        if nw > hw or nh > hh:
            continue
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        resized = tmpl_base if scale == 1.0 else cv2.resize(tmpl_base, (nw, nh), interpolation=interp)
        res = cv2.matchTemplate(hay, resized, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
            raw_hits.append(
                {
                    "x": origin.x + int(x),
                    "y": origin.y + int(y),
                    "w": int(nw),
                    "h": int(nh),
                    "score": round(float(res[y, x]), 4),
                    "scale": scale,
                }
            )
            if len(raw_hits) >= 200:
                break

    kept = _nms_matches(raw_hits)[:max_matches]
    for idx, item in enumerate(kept, start=1):
        item["ref"] = f"t{idx}"
    return kept


def draw_som_grid(
    img: Image.Image,
    cols: int = 8,
    rows: int = 6,
) -> Image.Image:
    """Overlay a lightweight Set-of-Mark coordinate grid (A1..H6) onto a screenshot."""
    cols = max(2, min(26, cols))
    rows = max(2, min(20, rows))
    canvas = img.copy()
    draw = ImageDraw.Draw(canvas, "RGBA")
    w, h = canvas.size
    cw = w / cols
    ch = h / rows

    for c in range(1, cols):
        x = int(round(c * cw))
        draw.line([(x, 0), (x, h)], fill=(24, 144, 255, 110), width=1)
    for r in range(1, rows):
        y = int(round(r * ch))
        draw.line([(0, y), (w, y)], fill=(24, 144, 255, 110), width=1)

    for r in range(rows):
        for c in range(cols):
            label = f"{chr(65 + c)}{r + 1}"
            lx = int(round(c * cw)) + 4
            ly = int(round(r * ch)) + 3
            draw.rectangle([lx - 2, ly - 1, lx + len(label) * 7 + 3, ly + 12], fill=(24, 144, 255, 175))
            draw.text((lx, ly), label, fill=(255, 255, 255, 255))

    return canvas


def resolve_grid_point(
    target: str,
    origin: Rect,
    cols: int = 8,
    rows: int = 6,
) -> tuple[int, int] | None:
    """Resolve 'grid:C4' to physical screen coordinates inside origin."""
    m = GRID_REF_RE.fullmatch(target.strip())
    if not m:
        return None
    col_idx = ord(m.group(1).upper()) - ord("A")
    row_idx = int(m.group(2)) - 1
    if not (0 <= col_idx < cols and 0 <= row_idx < rows):
        raise ValueError(
            f"invalid_grid_ref: '{target}' out of bounds for {cols}x{rows} grid (A1..{chr(64+cols)}{rows})."
        )
    cx = origin.x + int(round((col_idx + 0.5) * origin.width / cols))
    cy = origin.y + int(round((row_idx + 0.5) * origin.height / rows))
    return (cx, cy)
