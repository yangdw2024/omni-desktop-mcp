"""Regression tests for WGC single-window capture & Per-Monitor DPI coordinate alignment."""

from __future__ import annotations

import numpy as np
from PIL import Image

from omni_desktop_mcp.backends import dpi as dpi_mod
from omni_desktop_mcp.backends.dpi import (
    MonitorInfo,
    align_capture_origin,
    crop_origin_region,
    find_monitor_for_point,
    find_monitor_for_rect,
    fix_dpi_unaware_crop_box,
    map_capture_point_to_screen,
    map_point_to_virtual_abs,
    virtual_desktop_bounds_from_monitors,
)
from omni_desktop_mcp.media import capture as capture_mod
from omni_desktop_mcp.models import Rect, WindowInfo


def _sample_monitors() -> list[MonitorInfo]:
    # Left monitor: 1920x1080 @ 100% (96 DPI), negative X origin
    # Primary monitor: 2560x1440 @ 150% (144 DPI), origin (0, 0)
    return [
        MonitorInfo(index=1, x=-1920, y=180, width=1920, height=1080, dpi_x=96, dpi_y=96, is_primary=False),
        MonitorInfo(index=2, x=0, y=0, width=2560, height=1440, dpi_x=144, dpi_y=144, is_primary=True),
    ]


def _make_window(handle: int = 12345, x: int = -1500, y: int = 300, w: int = 800, h: int = 600) -> WindowInfo:
    return WindowInfo(
        ref="w1",
        handle=handle,
        title="Test Window",
        process_name="test.exe",
        pid=999,
        rect=Rect(x, y, w, h),
        is_foreground=False,
        is_minimized=False,
        is_maximized=False,
        is_visible=True,
        dpi_scale=1.0,
    )


def _textured_rgb(w: int = 100, h: int = 80) -> Image.Image:
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = (np.arange(w) % 256).astype(np.uint8)
    arr[:, :, 1] = (np.arange(h) % 256).astype(np.uint8)[:, None]
    arr[:, :, 2] = 128
    return Image.fromarray(arr)


def _textured_bgra(w: int = 100, h: int = 80) -> np.ndarray:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 64  # B
    arr[:, :, 1] = (np.arange(h) % 256).astype(np.uint8)[:, None]  # G
    arr[:, :, 2] = (np.arange(w) % 256).astype(np.uint8)  # R
    arr[:, :, 3] = 255  # A
    return arr


# --- Multi-Monitor & Per-Monitor DPI Geometry Tests ---


def test_virtual_desktop_bounds_negative_origin() -> None:
    mons = _sample_monitors()
    assert virtual_desktop_bounds_from_monitors(mons) == (-1920, 0, 4480, 1440)
    assert virtual_desktop_bounds_from_monitors([]) == (0, 0, 0, 0)


def test_find_monitor_for_point_and_rect() -> None:
    mons = _sample_monitors()
    assert find_monitor_for_point(-100, 500, mons).index == 1
    assert find_monitor_for_point(100, 500, mons).index == 2
    # Off-screen point picks nearest monitor center
    assert find_monitor_for_point(-3000, 500, mons).index == 1
    assert find_monitor_for_point(4000, 500, mons).index == 2

    # Window straddling both monitors: larger overlap wins
    mostly_left = Rect(-900, 300, 1000, 400)  # 900px left, 100px right
    mostly_right = Rect(-100, 300, 1000, 400)  # 100px left, 900px right
    assert find_monitor_for_rect(mostly_left, mons).index == 1
    assert find_monitor_for_rect(mostly_right, mons).index == 2
    assert find_monitor_for_rect(Rect(0, 0, 10, 10), []) is None


def test_map_point_to_virtual_abs_negative_origin_and_clamping() -> None:
    bounds = (-1920, 0, 4480, 1440)
    assert map_point_to_virtual_abs(-1920, 0, bounds) == (0, 0)
    assert map_point_to_virtual_abs(2559, 1439, bounds) == (65535, 65535)
    # Primary monitor origin (0, 0) should be at ~1920/4479 horizontally
    ax, ay = map_point_to_virtual_abs(0, 0, bounds)
    assert 28000 <= ax <= 28200
    assert ay == 0
    # Out-of-bounds clamps cleanly
    assert map_point_to_virtual_abs(-9999, -500, bounds) == (0, 0)
    assert map_point_to_virtual_abs(9999, 9999, bounds) == (65535, 65535)


def test_fix_dpi_unaware_crop_box() -> None:
    # 100% (96 DPI) window on 150% (144 DPI) monitor
    assert fix_dpi_unaware_crop_box((1500, 900), 96, 144) == (0, 0, 1000, 600)
    # 100% (96 DPI) window on 200% (192 DPI) monitor
    assert fix_dpi_unaware_crop_box((1600, 1000), 96, 192) == (0, 0, 800, 500)
    # Matching or higher window DPI -> no crop
    assert fix_dpi_unaware_crop_box((1600, 1000), 144, 144) is None
    assert fix_dpi_unaware_crop_box((1600, 1000), 144, 96) is None
    assert fix_dpi_unaware_crop_box((0, 0), 96, 144) is None


def test_align_capture_origin_and_point_mapping() -> None:
    # Prefers DWM extended bounds over GetWindowRect, preserves negative multi-monitor origin
    origin = align_capture_origin(
        capture_size=(800, 600),
        dwm_bounds=(-1500, 300, 800, 600),
        window_rect=(-1507, 300, 814, 607),
        win_dpi=96,
        mon_dpi=96,
    )
    assert origin == Rect(-1500, 300, 800, 600)

    # Falls back to GetWindowRect when DWM bounds unavailable
    origin_fb = align_capture_origin(
        capture_size=(800, 600),
        dwm_bounds=None,
        window_rect=(-1200, 200, 800, 600),
    )
    assert origin_fb == Rect(-1200, 200, 800, 600)

    # Mixed-DPI mismatch preserves physical rect extent so points scale accurately
    origin_dpi = align_capture_origin(
        capture_size=(800, 600),
        dwm_bounds=(0, 0, 1200, 900),
        window_rect=(0, 0, 1200, 900),
        win_dpi=96,
        mon_dpi=144,
    )
    assert origin_dpi == Rect(0, 0, 1200, 900)
    assert map_capture_point_to_screen(400, 300, (800, 600), origin_dpi) == (600, 450)
    assert map_capture_point_to_screen(200, 100, (800, 600), origin) == (-1300, 400)


def test_crop_origin_region_negative_and_scaled() -> None:
    origin = Rect(-1000, 200, 800, 600)
    # 1:1 crop with negative origin
    res = crop_origin_region((800, 600), origin, Rect(-900, 250, 200, 150))
    assert res == ((100, 50, 300, 200), Rect(-900, 250, 200, 150))

    # Scaled capture (1200x900 pixels covering 800x600 physical rect)
    scaled_res = crop_origin_region((1200, 900), origin, Rect(-800, 300, 200, 100))
    assert scaled_res == ((300, 150, 600, 300), Rect(-800, 300, 200, 100))

    # Disjoint region returns None
    assert crop_origin_region((800, 600), origin, Rect(500, 500, 100, 100)) is None


def test_monitor_info_to_dict() -> None:
    m = _sample_monitors()[1]
    d = m.to_dict()
    assert d["scale"] == 1.5
    assert d["is_primary"] is True
    assert d["dpi_x"] == 144


# --- WGC Single-Window Capture Tests ---


def test_wgc_source_grab_aligns_negative_origin(monkeypatch) -> None:
    src = capture_mod.WgcSource.__new__(capture_mod.WgcSource)
    import threading

    src.hwnd = 42
    src.mode = "window"
    src.name = "wgc_window"
    src._lock = threading.Lock()
    src._latest = _textured_bgra(120, 90)
    src._closed = threading.Event()
    src._crop = None
    src._monitor_origin = (0, 0)

    monkeypatch.setattr(capture_mod, "_extended_frame_bounds", lambda _hwnd: (-1500, 240, 120, 90))
    monkeypatch.setattr(capture_mod, "_window_rect", lambda _hwnd: (-1507, 240, 134, 97))
    monkeypatch.setattr(capture_mod, "_window_and_monitor_dpi", lambda _hwnd: (96, 96))

    grabbed = src.grab()
    assert grabbed is not None
    raw, pix_fmt, w, h, origin = grabbed
    assert pix_fmt == "bgra"
    assert (w, h) == (120, 90)
    assert len(raw) == 120 * 90 * 4
    assert origin == (-1500, 240, 120, 90)


def test_capture_window_wgc_once_lifecycle_and_uniform_rejection(monkeypatch) -> None:
    events: list[str] = []

    class FakeWgc:
        def __init__(self, hwnd: int, mode: str = "window") -> None:
            events.append(f"init:{hwnd}:{mode}")
            self._closed = type("E", (), {"is_set": lambda _s: False})()
            self._frame = _textured_bgra(64, 48)

        def start(self) -> None:
            events.append("start")

        def grab(self):
            events.append("grab")
            return self._frame.tobytes(), "bgra", 64, 48, (-1000, 100, 64, 48)

        def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr(capture_mod, "wgc_available", lambda: True)
    monkeypatch.setattr(capture_mod, "WgcSource", FakeWgc)

    res = capture_mod.capture_window_wgc_once(777, timeout_sec=0.5)
    assert res is not None
    img, origin = res
    assert img.mode == "RGB"
    assert img.size == (64, 48)
    assert origin == Rect(-1000, 100, 64, 48)
    assert events == ["init:777:window", "start", "grab", "stop"]

    # Blank/black uniform frame must be rejected cleanly and still stop()
    events.clear()

    class BlackWgc(FakeWgc):
        def grab(self):
            events.append("grab_black")
            black = np.zeros((48, 64, 4), dtype=np.uint8)
            return black.tobytes(), "bgra", 64, 48, (0, 0, 64, 48)

    monkeypatch.setattr(capture_mod, "WgcSource", BlackWgc)
    assert capture_mod.capture_window_wgc_once(777, timeout_sec=0.5) is None
    assert "stop" in events


# --- WindowsBackend.capture_image Routing Tests ---


def test_windows_backend_capture_image_routing(monkeypatch) -> None:
    import sys

    if sys.platform != "win32":
        return

    from omni_desktop_mcp.backends import windows as win_mod

    backend = win_mod.WindowsDesktopBackend.__new__(win_mod.WindowsDesktopBackend)
    backend.last_capture_note = ""

    win = _make_window()
    pw_img = _textured_rgb(win.rect.width, win.rect.height)
    wgc_img = _textured_rgb(win.rect.width, win.rect.height)
    grab_img = _textured_rgb(win.rect.width, win.rect.height)

    calls: list[str] = []

    monkeypatch.setattr(win_mod, "_virtual_desktop_bounds", lambda: (-1920, 0, 4480, 1440))
    monkeypatch.setattr(win_mod.ImageGrab, "grab", lambda **_kw: (calls.append("screen"), grab_img)[1])

    # 1. auto: PrintWindow succeeds -> WGC and screen grab are NOT called
    monkeypatch.setattr(backend, "_capture_window_printwindow", lambda _h: (calls.append("pw"), (pw_img, win.rect))[1])
    monkeypatch.setattr(backend, "_capture_window_wgc", lambda _h: (calls.append("wgc"), (wgc_img, win.rect))[1])
    img, origin = backend.capture_image(window=win, capture_engine="auto")
    assert calls == ["pw"]
    assert backend.last_capture_note == "printwindow_background"
    assert origin == win.rect
    assert img.size == (win.rect.width, win.rect.height)

    # 2. auto: PrintWindow fails -> WGC single-window succeeds -> screen grab NOT called
    calls.clear()
    monkeypatch.setattr(backend, "_capture_window_printwindow", lambda _h: (calls.append("pw"), None)[1])
    img, origin = backend.capture_image(window=win, capture_engine="auto")
    assert calls == ["pw", "wgc"]
    assert backend.last_capture_note == "wgc_single_window"
    assert origin == win.rect

    # 3. auto: PrintWindow fails + WGC succeeds with negative-origin crop
    calls.clear()
    crop_reg = Rect(win.rect.x + 10, win.rect.y + 20, 50, 40)
    img, origin = backend.capture_image(window=win, region=crop_reg, capture_engine="auto")
    assert calls == ["pw", "wgc"]
    assert backend.last_capture_note == "wgc_single_window_crop"
    assert origin == crop_reg
    assert img.size == (50, 40)

    # 4. auto: both PrintWindow and WGC fail -> screen grab fallback
    calls.clear()
    monkeypatch.setattr(backend, "_capture_window_wgc", lambda _h: (calls.append("wgc"), None)[1])
    img, origin = backend.capture_image(window=win, capture_engine="auto")
    assert calls == ["pw", "wgc", "screen"]
    assert backend.last_capture_note == "fallback_screen_grab"

    # 5. wgc: prefers WGC first (PrintWindow not called when WGC succeeds)
    calls.clear()
    monkeypatch.setattr(backend, "_capture_window_wgc", lambda _h: (calls.append("wgc"), (wgc_img, win.rect))[1])
    img, origin = backend.capture_image(window=win, capture_engine="wgc")
    assert calls == ["wgc"]
    assert backend.last_capture_note == "wgc_single_window"

    # 6. printwindow: skips WGC even when PrintWindow fails
    calls.clear()
    monkeypatch.setattr(backend, "_capture_window_printwindow", lambda _h: (calls.append("pw"), None)[1])
    img, origin = backend.capture_image(window=win, capture_engine="printwindow")
    assert calls == ["pw", "screen"]
    assert backend.last_capture_note == "fallback_screen_grab"

    # Sanity check that dpi_mod exported cleanly
    assert hasattr(dpi_mod, "list_monitors_windows")


# --- capture_engine Validation & Wiring Tests ---


def test_capture_engine_validation_and_detection() -> None:
    import pytest

    from omni_desktop_mcp.backends.base import (
        VALID_CAPTURE_ENGINES,
        backend_supports_capture_engine,
        normalize_capture_engine,
    )

    assert VALID_CAPTURE_ENGINES == ("auto", "wgc", "printwindow", "screen")
    assert normalize_capture_engine(None) == "auto"
    assert normalize_capture_engine("  WGC ") == "wgc"
    assert normalize_capture_engine("PrintWindow") == "printwindow"
    assert normalize_capture_engine("screen") == "screen"

    with pytest.raises(ValueError, match="Invalid capture_engine"):
        normalize_capture_engine("invalid_engine")

    class LegacyBackend:
        def capture_image(self, window=None, region=None, background_capture=True):
            return _textured_rgb(10, 10), Rect(0, 0, 10, 10)

    class ModernBackend:
        def capture_image(self, window=None, region=None, background_capture=True, capture_engine="auto"):
            return _textured_rgb(10, 10), Rect(0, 0, 10, 10)

    assert backend_supports_capture_engine(LegacyBackend()) is False
    assert backend_supports_capture_engine(ModernBackend()) is True


def test_server_observe_validates_and_forwards_capture_engine(tmp_path) -> None:
    from omni_desktop_mcp.server import OmniDesktopController

    seen: list[str | None] = []
    win = _make_window(handle=555, x=0, y=0, w=200, h=120)

    class StubBackend:
        platform_name = "windows"
        last_capture_note = "wgc_single_window"
        last_ocr_meta = {}

        def resolve_window(self, query, alias_resolver):
            return win

        def list_windows(self):
            return [win]

        def get_screen_size(self):
            return (1920, 1080)

        def inspect_ui_tree(self, window, max_elements=120):
            return [], False, ""

        def capture_image(self, window=None, region=None, background_capture=True, capture_engine="auto"):
            seen.append(capture_engine)
            return _textured_rgb(200, 120), win.rect

        def run_ocr(self, image, origin_rect, window_ref, lang="auto", engine="auto"):
            return []

    ctrl = OmniDesktopController(backend=StubBackend(), audit_dir=tmp_path)

    err = ctrl.observe(mode="screenshot", window="w1", capture_engine="bogus")
    assert len(err) == 1
    assert "[ERROR(invalid_capture_engine)]" in err[0].text
    assert seen == []

    ctrl.observe(mode="screenshot", window="w1", capture_engine="wgc")
    assert seen == ["wgc"]


def test_cli_observe_capture_engine_validation_and_forwarding(monkeypatch) -> None:
    import pytest

    from omni_desktop_mcp import cli

    captured_kwargs: dict[str, object] = {}

    class FakeCtrl:
        def observe(self, **kwargs):
            captured_kwargs.update(kwargs)
            return [type("B", (), {"type": "text", "text": "ok"})()]

    parser = cli.build_parser()
    args = parser.parse_args(["observe", "--mode", "screenshot", "--capture-engine", "wgc"])
    assert args.capture_engine == "wgc"
    code, payload = cli.execute_argv(["observe", "--mode", "screenshot", "--capture-engine", "wgc"], controller=FakeCtrl())
    assert code == 0
    assert payload["ok"] is True
    assert captured_kwargs["capture_engine"] == "wgc"

    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["observe", "--capture-engine", "not_real"])
    assert exc.value.code == 2


def test_recorder_capture_keyframe_capture_engine(tmp_path) -> None:
    from omni_desktop_mcp.recorder import capture_keyframe_image

    seen: list[str] = []
    win = _make_window(handle=888, x=0, y=0, w=120, h=80)

    class RecBackend:
        def resolve_window(self, query, alias_resolver):
            return win

        def get_foreground_window(self):
            return win

        def capture_image(self, window=None, region=None, background_capture=True, capture_engine="auto"):
            seen.append(capture_engine)
            return _textured_rgb(120, 80), win.rect

    bad = capture_keyframe_image(backend=RecBackend(), capture_engine="bad", output_dir=tmp_path)
    assert bad["ok"] is False
    assert "invalid_capture_engine" in bad["error"]
    assert seen == []

    good = capture_keyframe_image(backend=RecBackend(), capture_engine="wgc", output_dir=tmp_path)
    assert good["ok"] is True
    assert seen == ["wgc"]

