"""Frame sources for the recorder: Windows Graphics Capture (GPU, 30+ fps) with a PrintWindow fallback.

Each source returns (raw_bytes, pix_fmt, width, height, origin) where origin = (x, y, w, h) is the
captured area in screen pixels, used to map logged action coordinates onto frame pixels.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any, Protocol

from PIL import Image

from omni_desktop_mcp.models import Rect, WindowInfo

Origin = tuple[int, int, int, int]


class FrameSource(Protocol):
    name: str

    def start(self) -> None: ...

    def grab(self) -> tuple[bytes, str, int, int, Origin] | None: ...

    def stop(self) -> None: ...


def _extended_frame_bounds(hwnd: int) -> Origin | None:
    """Visible window bounds (excludes the invisible resize border), which is what WGC captures."""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes as wt

        rect = wt.RECT()
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), wt.DWORD(9), ctypes.byref(rect), ctypes.sizeof(rect))
        if res == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        return None
    return None


class PrintWindowSource:
    """Portable fallback: one backend.capture_image() call per frame (works for any backend, incl. mocks)."""

    name = "printwindow"

    def __init__(self, backend: Any, window: WindowInfo | None) -> None:
        self.backend = backend
        self.window = window

    def start(self) -> None:
        return None

    def grab(self) -> tuple[bytes, str, int, int, Origin] | None:
        img, origin = self.backend.capture_image(window=self.window, region=None, background_capture=True)
        rgb = img.convert("RGB")
        o = origin if isinstance(origin, Rect) else Rect(0, 0, rgb.width, rgb.height)
        return rgb.tobytes(), "rgb24", rgb.width, rgb.height, (o.x, o.y, o.width, o.height)

    def stop(self) -> None:
        return None


class WgcSource:
    """Windows.Graphics.Capture via the `windows-capture` package.

    mode='window' captures one HWND even when it is covered by other windows (but not its popup menus
    or dialogs, which are separate windows). mode='screen' captures the monitor and crops to the
    window's area at start, so menus and dialogs appear as the user would see them.
    """

    def __init__(self, hwnd: int, mode: str = "window", monitor_index: int | None = None) -> None:
        import windows_capture  # noqa: F401  (optional dependency; fail early if missing)

        self.hwnd = int(hwnd)
        self.mode = mode
        self.name = f"wgc_{mode}"
        self._lock = threading.Lock()
        self._latest: Any = None
        self._closed = threading.Event()
        self._error: str | None = None
        self._control: Any = None
        self._crop: Origin | None = None
        self._monitor_origin: tuple[int, int] = (0, 0)

        kwargs: dict[str, Any] = {"cursor_capture": False}
        if mode == "window":
            kwargs["window_hwnd"] = self.hwnd
        else:
            idx, mon_origin = _monitor_for_window(self.hwnd)
            kwargs["monitor_index"] = monitor_index if monitor_index is not None else idx
            self._monitor_origin = mon_origin
            bounds = _extended_frame_bounds(self.hwnd)
            if bounds:
                self._crop = bounds
        self._kwargs = kwargs
        self._cap: Any = None

    def _build(self, draw_border: bool | None, min_interval: int | None) -> None:
        from windows_capture import WindowsCapture

        cap = WindowsCapture(draw_border=draw_border, minimum_update_interval=min_interval, **self._kwargs)

        @cap.event
        def on_frame_arrived(frame: Any, control: Any) -> None:  # noqa: ANN401
            buf = frame.frame_buffer
            with self._lock:
                self._latest = buf.copy()  # the native buffer is only valid inside this callback

        @cap.event
        def on_closed() -> None:
            self._closed.set()

        self._cap = cap

    def start(self) -> None:
        # Hiding the yellow capture border and capping the update interval need Windows 11; Windows 10
        # rejects those options when the session starts, so retry with platform defaults.
        try:
            self._build(False, 10)
            self._control = self._cap.start_free_threaded()
        except Exception as exc:
            if "not supported" not in str(exc).lower():
                raise
            self._build(None, None)
            self._control = self._cap.start_free_threaded()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with self._lock:
                if self._latest is not None:
                    return
            if self._closed.is_set():
                break
            time.sleep(0.02)
        raise RuntimeError("wgc_no_frames: Windows Graphics Capture delivered no frame within 3 s")

    def grab(self) -> tuple[bytes, str, int, int, Origin] | None:
        with self._lock:
            arr = self._latest
        if arr is None:
            return None
        if self.mode == "window":
            h, w = arr.shape[0], arr.shape[1]
            bounds = _extended_frame_bounds(self.hwnd) or (0, 0, w, h)
            return arr.tobytes(), "bgra", w, h, bounds
        mx, my = self._monitor_origin
        if self._crop:
            x, y, cw, ch = self._crop
            lx, ly = max(0, x - mx), max(0, y - my)
            sub = arr[ly : ly + ch, lx : lx + cw]
            h, w = sub.shape[0], sub.shape[1]
            return sub.tobytes(), "bgra", w, h, (mx + lx, my + ly, w, h)
        h, w = arr.shape[0], arr.shape[1]
        return arr.tobytes(), "bgra", w, h, (mx, my, w, h)

    def stop(self) -> None:
        try:
            if self._control is not None:
                self._control.stop()
        except Exception:
            pass


def _monitor_for_window(hwnd: int) -> tuple[int, tuple[int, int]]:
    """1-based monitor index (EnumDisplayMonitors order, as windows-capture expects) and its origin."""
    try:
        import win32api

        target = win32api.MonitorFromWindow(hwnd, 2)
        for n, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors(), start=1):
            if int(hmon) == int(target):
                return n, (rect[0], rect[1])
    except Exception:
        pass
    return 1, (0, 0)


def wgc_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import windows_capture  # noqa: F401
    except Exception:
        return False
    return True


def open_source(backend: Any, window: WindowInfo | None, capture: str = "auto") -> tuple[FrameSource, str | None]:
    """Pick the best working source; returns (source, fallback_reason).

    'auto' / 'window' / 'screen' use Windows Graphics Capture when available and fall back to
    PrintWindow (reporting why); 'printwindow' forces the fallback.
    """
    mode = (capture or "auto").strip().lower()
    reason: str | None = None
    if mode != "printwindow":
        if window is None:
            reason = "no_target_window"
        elif getattr(backend, "platform_name", "") != "windows":
            reason = "non_windows_backend"
        elif not wgc_available():
            reason = "windows_capture_not_installed"
        else:
            try:
                src = WgcSource(window.handle, mode="screen" if mode == "screen" else "window")
                src.start()
                return src, None
            except Exception as exc:
                reason = f"wgc_failed: {exc}"[:200]
    src = PrintWindowSource(backend, window)
    src.start()
    return src, reason


def to_image(raw: bytes, pix_fmt: str, w: int, h: int) -> Image.Image:
    if pix_fmt == "bgra":
        return Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).convert("RGB")
    return Image.frombuffer("RGB", (w, h), raw, "raw", "RGB", 0, 1)
