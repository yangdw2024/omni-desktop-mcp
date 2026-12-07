"""Unit tests for Ghost Cursor settings/rendering and polite/PostMessage input helpers."""

from __future__ import annotations

import sys
from pathlib import Path

from omni_desktop_mcp import ghost_cursor


def test_ghost_cursor_settings_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OMNI_DESKTOP_GHOST_CURSOR", raising=False)
    assert ghost_cursor.get_ghost_cursor_enabled(base_dir=tmp_path) is False
    res_on = ghost_cursor.set_ghost_cursor_enabled(True, base_dir=tmp_path)
    assert res_on["ok"] is True and res_on["ghost_cursor"] is True
    assert ghost_cursor.get_ghost_cursor_enabled(base_dir=tmp_path) is True
    res_off = ghost_cursor.set_ghost_cursor_enabled(False, base_dir=tmp_path)
    assert res_off["ghost_cursor"] is False
    assert ghost_cursor.get_ghost_cursor_enabled(base_dir=tmp_path) is False


def test_ghost_cursor_frame_and_premultiply() -> None:
    img = ghost_cursor.render_ghost_frame(96, ripple_progress=0.35, right_click=False)
    assert img.size == (96, 96) and img.mode == "RGBA"
    buf = ghost_cursor._premultiply_bgra(img)
    assert len(buf) == 96 * 96 * 4
    assert any(b > 0 for b in buf)


def test_windows_polite_and_lparam_helpers() -> None:
    if sys.platform != "win32":
        return
    from omni_desktop_mcp.backends import windows as wb

    assert wb._make_lparam(120, 45) == ((45 << 16) | 120)
    assert wb._user_idle_ms() >= 0
    assert wb._polite_idle_threshold_ms() >= 0
    pos = wb._save_cursor_pos()
    assert pos is None or (isinstance(pos[0], int) and isinstance(pos[1], int))
