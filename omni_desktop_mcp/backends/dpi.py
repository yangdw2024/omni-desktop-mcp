"""Pure, cross-platform Per-Monitor DPI & multi-monitor coordinate alignment helpers.

All geometry functions operate on explicit tuples/dataclasses so they remain
deterministic and regression-testable without requiring a live Win32 desktop.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from typing import Any

from omni_desktop_mcp.models import Rect

STANDARD_DPI = 96


@dataclass(frozen=True)
class MonitorInfo:
    """Physical pixel bounds and effective DPI of a single display monitor."""

    index: int  # 1-based (EnumDisplayMonitors order, matching windows-capture)
    x: int
    y: int
    width: int
    height: int
    dpi_x: int = STANDARD_DPI
    dpi_y: int = STANDARD_DPI
    is_primary: bool = False

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def scale_x(self) -> float:
        return round(self.dpi_x / STANDARD_DPI, 2) if self.dpi_x > 0 else 1.0

    @property
    def scale_y(self) -> float:
        return round(self.dpi_y / STANDARD_DPI, 2) if self.dpi_y > 0 else 1.0

    @property
    def rect(self) -> Rect:
        return Rect(self.x, self.y, self.width, self.height)

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "dpi_x": self.dpi_x,
            "dpi_y": self.dpi_y,
            "scale": self.scale_x,
            "is_primary": self.is_primary,
        }


def virtual_desktop_bounds_from_monitors(monitors: list[MonitorInfo]) -> tuple[int, int, int, int]:
    """Compute (vx, vy, vw, vh) spanning all monitors, preserving negative origins."""
    valid = [m for m in monitors if m.width > 0 and m.height > 0]
    if not valid:
        return 0, 0, 0, 0
    vx = min(m.x for m in valid)
    vy = min(m.y for m in valid)
    vr = max(m.right for m in valid)
    vb = max(m.bottom for m in valid)
    return vx, vy, max(0, vr - vx), max(0, vb - vy)


def find_monitor_for_point(x: int, y: int, monitors: list[MonitorInfo]) -> MonitorInfo | None:
    """Return the monitor containing (x, y), or the nearest monitor by center distance."""
    valid = [m for m in monitors if m.width > 0 and m.height > 0]
    if not valid:
        return None
    for m in valid:
        if m.contains(x, y):
            return m
    return min(valid, key=lambda m: (x - m.center[0]) ** 2 + (y - m.center[1]) ** 2)


def find_monitor_for_rect(rect: Rect, monitors: list[MonitorInfo]) -> MonitorInfo | None:
    """Return the monitor with the largest intersection area for rect, or nearest center."""
    valid = [m for m in monitors if m.width > 0 and m.height > 0]
    if not valid:
        return None

    best_mon: MonitorInfo | None = None
    best_area = 0
    for m in valid:
        ix1 = max(rect.x, m.x)
        iy1 = max(rect.y, m.y)
        ix2 = min(rect.right, m.right)
        iy2 = min(rect.bottom, m.bottom)
        area = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if area > best_area:
            best_area = area
            best_mon = m

    if best_mon is not None:
        return best_mon
    cx, cy = rect.center
    return find_monitor_for_point(cx, cy, valid)


def map_point_to_virtual_abs(
    x: int,
    y: int,
    bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Map physical virtual-desktop (x, y) into [0, 65535] SendInput MOUSEEVENTF_VIRTUALDESK space."""
    vx, vy, vw, vh = bounds
    if vw <= 1 or vh <= 1:
        return 0, 0
    ax = int(round((x - vx) * 65535 / (vw - 1)))
    ay = int(round((y - vy) * 65535 / (vh - 1)))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def fix_dpi_unaware_crop_box(
    img_size: tuple[int, int],
    win_dpi: int,
    mon_dpi: int,
) -> tuple[int, int, int, int] | None:
    """Return the top-left logical crop box (0, 0, lw, lh) for DPI-unaware PrintWindow padding.

    When a DPI-unaware window (e.g. 96 DPI) is captured on a scaled monitor (e.g. 144/192 DPI),
    PrintWindow renders the logical surface into the top-left sub-rect and leaves blank padding
    on the right/bottom. Returns None when no DPI mismatch crop applies.
    """
    width, height = img_size
    if width <= 0 or height <= 0:
        return None
    if not (0 < win_dpi < mon_dpi):
        return None
    lw = max(1, int(round(width * win_dpi / mon_dpi)))
    lh = max(1, int(round(height * win_dpi / mon_dpi)))
    if lw < width - 4 and lh < height - 4:
        return (0, 0, lw, lh)
    return None


def align_capture_origin(
    capture_size: tuple[int, int],
    dwm_bounds: tuple[int, int, int, int] | None = None,
    window_rect: tuple[int, int, int, int] | None = None,
    win_dpi: int = STANDARD_DPI,
    mon_dpi: int = STANDARD_DPI,
) -> Rect:
    """Compute physical screen origin Rect matching a captured WGC/PrintWindow frame.

    Prefers DWM extended frame bounds (excludes invisible resize borders, matching WGC output),
    then falls back to GetWindowRect, preserving negative multi-monitor origins. If a captured
    frame's dimensions differ slightly from the reported rect (e.g. border or mixed-DPI scaling),
    the origin top-left is anchored to the window's physical top-left and dimensions track the
    effective frame span so downstream OCR/SoM mapping stays accurate.
    """
    fw, fh = max(0, int(capture_size[0])), max(0, int(capture_size[1]))

    src: tuple[int, int, int, int] | None = None
    if dwm_bounds is not None and dwm_bounds[2] > 0 and dwm_bounds[3] > 0:
        src = dwm_bounds
    elif window_rect is not None and window_rect[2] > 0 and window_rect[3] > 0:
        src = window_rect

    if src is None:
        return Rect(0, 0, fw, fh)

    ox, oy, ow, oh = int(src[0]), int(src[1]), int(src[2]), int(src[3])

    # Keep the reported physical width/height when DWM/window rect is valid and DPI-scaled
    # frames match within rounding noise; otherwise preserve physical rect extent so
    # map_capture_point_to_screen can scale frame pixels onto the exact physical window area.
    if fw > 0 and fh > 0 and abs(fw - ow) <= 2 and abs(fh - oh) <= 2:
        return Rect(ox, oy, ow, oh)
    if ow > 0 and oh > 0 and win_dpi > 0 and mon_dpi > 0 and win_dpi != mon_dpi:
        return Rect(ox, oy, ow, oh)
    return Rect(ox, oy, fw or ow, fh or oh)


def map_capture_point_to_screen(
    cx: float,
    cy: float,
    capture_size: tuple[int, int],
    origin_rect: Rect,
) -> tuple[int, int]:
    """Map capture-image pixel coordinates (cx, cy) into physical virtual-desktop coordinates."""
    fw, fh = capture_size
    if fw <= 0 or fh <= 0 or origin_rect.width <= 0 or origin_rect.height <= 0:
        return int(round(origin_rect.x + cx)), int(round(origin_rect.y + cy))
    sx = origin_rect.x + cx * (origin_rect.width / fw)
    sy = origin_rect.y + cy * (origin_rect.height / fh)
    return int(round(sx)), int(round(sy))


def crop_origin_region(
    img_size: tuple[int, int],
    origin_rect: Rect,
    region: Rect,
) -> tuple[tuple[int, int, int, int], Rect] | None:
    """Compute (crop_box, cropped_origin_rect) for region inside an origin-anchored frame.

    Handles negative multi-monitor coordinates and scales region boundaries when capture_size
    differs from origin_rect dimensions (e.g. mixed-DPI capture surfaces).
    """
    iw, ih = img_size
    if iw <= 0 or ih <= 0 or origin_rect.width <= 0 or origin_rect.height <= 0:
        return None
    scale_x = iw / origin_rect.width
    scale_y = ih / origin_rect.height
    cx1 = max(0, int(round((region.x - origin_rect.x) * scale_x)))
    cy1 = max(0, int(round((region.y - origin_rect.y) * scale_y)))
    cx2 = min(iw, int(round((region.right - origin_rect.x) * scale_x)))
    cy2 = min(ih, int(round((region.bottom - origin_rect.y) * scale_y)))
    if cx2 <= cx1 or cy2 <= cy1:
        return None

    ox = origin_rect.x + int(round(cx1 / scale_x))
    oy = origin_rect.y + int(round(cy1 / scale_y))
    ow = max(1, int(round((cx2 - cx1) / scale_x)))
    oh = max(1, int(round((cy2 - cy1) / scale_y)))
    return (cx1, cy1, cx2, cy2), Rect(ox, oy, ow, oh)


def list_monitors_windows() -> list[MonitorInfo]:
    """Enumerate live Windows monitors with per-monitor effective DPI (empty off-Windows)."""
    if sys.platform != "win32":
        return []
    monitors: list[MonitorInfo] = []
    try:
        from ctypes import wintypes as wt
        import win32api

        for idx, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors(), start=1):
            left, top, right, bottom = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
            dpi_x, dpi_y = STANDARD_DPI, STANDARD_DPI
            is_primary = False
            try:
                info = win32api.GetMonitorInfo(hmon)
                is_primary = bool(info.get("Flags", 0) & 1)  # MONITORINFOF_PRIMARY
            except Exception:
                pass
            try:
                mdx = wt.UINT(0)
                mdy = wt.UINT(0)
                res = ctypes.windll.shcore.GetDpiForMonitor(
                    wt.HMONITOR(int(hmon)), 0, ctypes.byref(mdx), ctypes.byref(mdy)
                )
                if res == 0 and mdx.value > 0:
                    dpi_x = int(mdx.value)
                    dpi_y = int(mdy.value or mdx.value)
            except Exception:
                pass
            monitors.append(
                MonitorInfo(
                    index=idx,
                    x=left,
                    y=top,
                    width=max(0, right - left),
                    height=max(0, bottom - top),
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                    is_primary=is_primary,
                )
            )
    except Exception:
        return []
    return monitors
