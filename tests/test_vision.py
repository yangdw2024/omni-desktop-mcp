"""Unit tests for OpenCV multi-scale template matching, NMS deduplication, and SoM grid grounding."""

from __future__ import annotations

from PIL import Image, ImageDraw

from omni_desktop_mcp.backends.vision import (
    draw_som_grid,
    match_template_multiscale,
    resolve_grid_point,
    save_template_crop,
)
from omni_desktop_mcp.models import Rect


def test_multiscale_template_matching_and_save(tmp_path):
    # Create synthetic desktop canvas with two distinct colored icon shapes
    canvas = Image.new("RGB", (400, 300), (240, 240, 240))
    d = ImageDraw.Draw(canvas)
    # Icon at (120, 90, 36x36)
    d.rectangle([120, 90, 156, 126], fill=(30, 110, 200))
    d.polygon([(128, 98), (148, 108), (128, 118)], fill=(255, 255, 255))
    d.ellipse([260, 190, 300, 230], fill=(220, 80, 60))

    origin = Rect(1000, 500, 400, 300)
    saved = save_template_crop(canvas, origin, Rect(1120, 590, 36, 36), "play_btn", template_dir=tmp_path)
    assert saved.is_file()

    tmpl = Image.open(saved)
    hits = match_template_multiscale(canvas, origin, tmpl, threshold=0.85)
    assert len(hits) >= 1
    top = hits[0]
    assert top["ref"] == "t1"
    assert abs(top["x"] - 1120) <= 2 and abs(top["y"] - 590) <= 2
    assert top["score"] >= 0.95


def test_som_grid_draw_and_resolve():
    img = Image.new("RGB", (800, 600), "white")
    out = draw_som_grid(img, cols=8, rows=6)
    assert out.size == (800, 600)

    pt = resolve_grid_point("grid:A1", Rect(100, 200, 800, 600), cols=8, rows=6)
    assert pt == (150, 250)

    pt2 = resolve_grid_point("grid:h6", Rect(0, 0, 800, 600), cols=8, rows=6)
    assert pt2 == (750, 550)
