"""Optional live desktop Ghost Cursor: translucent, click-through AI pointer on Windows.

Never steals focus (WS_EX_NOACTIVATE) and never intercepts mouse events (WS_EX_TRANSPARENT).
Controlled by ~/.omni-desktop/settings.json (`ghost_cursor: true|false`) so the Antigravity
Sidecar UI toggle and the MCP server stay in sync. Auto-hides after 2.5 s of inactivity.
"""

from __future__ import annotations

import json
import math
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from omni_desktop_mcp.media.overlay import ACCENT, CLICK_KINDS, RIGHT_ACCENT, cursor_sprite

_settings_cache: dict[str, Any] = {"mtime": None, "enabled": False, "hud_enabled": False, "checked": 0.0}
_cache_lock = threading.Lock()


def settings_path(base_dir: Path | None = None) -> Path:
    if base_dir is not None:
        return base_dir / "settings.json"
    env = os.environ.get("OMNI_DESKTOP_SETTINGS_DIR", "").strip()
    root = Path(env) if env else (Path.home() / ".omni-desktop")
    return root / "settings.json"


def _read_settings_flags(base_dir: Path | None = None) -> tuple[bool, bool]:
    path = settings_path(base_dir)
    now = time.monotonic()
    with _cache_lock:
        if base_dir is None and now - _settings_cache["checked"] < 0.5:
            return bool(_settings_cache["enabled"]), bool(_settings_cache["hud_enabled"])
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    ghost_on = False
    hud_on = False
    if mtime is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                ghost_on = bool(data.get("ghost_cursor", False))
                hud_on = bool(data.get("hud_overlay", False))
        except Exception:
            ghost_on = False
            hud_on = False
    if base_dir is None:
        with _cache_lock:
            _settings_cache.update(mtime=mtime, enabled=ghost_on, hud_enabled=hud_on, checked=now)
    return ghost_on, hud_on


def get_ghost_cursor_enabled(base_dir: Path | None = None) -> bool:
    """Read the persisted ghost_cursor preference (cached for 0.5 s by file mtime)."""
    env_override = os.environ.get("OMNI_DESKTOP_GHOST_CURSOR", "").strip().lower()
    if env_override in {"1", "true", "on", "yes"}:
        return True
    if env_override in {"0", "false", "off", "no"}:
        return False
    ghost_on, _ = _read_settings_flags(base_dir)
    return ghost_on


def get_hud_enabled(base_dir: Path | None = None) -> bool:
    """Read the persisted hud_overlay preference (default False, 0 idle CPU)."""
    env_override = os.environ.get("OMNI_DESKTOP_HUD", "").strip().lower()
    if env_override in {"1", "true", "on", "yes"}:
        return True
    if env_override in {"0", "false", "off", "no"}:
        return False
    _, hud_on = _read_settings_flags(base_dir)
    return hud_on


def set_hud_enabled(enabled: bool, base_dir: Path | None = None) -> dict[str, Any]:
    path = settings_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["hud_overlay"] = bool(enabled)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    if base_dir is None:
        with _cache_lock:
            _settings_cache.update(
                mtime=path.stat().st_mtime,
                hud_enabled=bool(enabled),
                checked=time.monotonic(),
            )
    return {"ok": True, "hud_overlay": bool(enabled), "settings_path": str(path)}


def set_ghost_cursor_enabled(enabled: bool, base_dir: Path | None = None) -> dict[str, Any]:
    path = settings_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["ghost_cursor"] = bool(enabled)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    if base_dir is None:
        with _cache_lock:
            _settings_cache.update(mtime=path.stat().st_mtime, enabled=bool(enabled), checked=time.monotonic())
        if not enabled:
            _stop_overlay()
    return {"ok": True, "ghost_cursor": bool(enabled), "settings_path": str(path)}


def render_ghost_frame(size: int = 96, *, ripple_progress: float | None = None, right_click: bool = False) -> Image.Image:
    """Render one RGBA frame (size x size) with the cursor hotspot at the center (size//2, size//2)."""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cx = cy = size // 2
    if ripple_progress is not None and 0.0 <= ripple_progress <= 1.0:
        color = RIGHT_ACCENT if right_click else ACCENT
        r_max = size * 0.44
        r = 4 + (r_max - 4) * (1.0 - (1.0 - ripple_progress) ** 3)
        alpha = int(210 * (1.0 - ripple_progress))
        draw = ImageDraw.Draw(canvas)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*color, alpha), width=3)
        draw.ellipse([cx - r * 0.35, cy - r * 0.35, cx + r * 0.35, cy + r * 0.35], fill=(*color, int(alpha * 0.35)))
    spr = cursor_sprite(28, pressed=(ripple_progress is not None and ripple_progress < 0.25))
    # Slightly translucent so the user always distinguishes the AI ghost cursor from their own pointer
    alpha_ch = spr.getchannel("A").point(lambda v: int(v * 0.88))
    spr_t = spr.copy()
    spr_t.putalpha(alpha_ch)
    canvas.paste(spr_t, (cx - 2, cy - 2), spr_t)
    return canvas


def _premultiply_bgra(img: Image.Image) -> bytes:
    """Convert RGBA PIL image to premultiplied BGRA bytes required by Win32 UpdateLayeredWindow."""
    rgba = img.convert("RGBA")
    raw = bytearray(rgba.tobytes("raw", "BGRA"))
    for i in range(0, len(raw), 4):
        a = raw[i + 3]
        if a < 255:
            raw[i] = (raw[i] * a) // 255
            raw[i + 1] = (raw[i + 1] * a) // 255
            raw[i + 2] = (raw[i + 2] * a) // 255
    return bytes(raw)


class _Win32GhostOverlay:
    """Background daemon thread hosting a click-through Win32 layered window."""

    SIZE = 96
    HIDE_AFTER_SEC = 2.5

    def __init__(self) -> None:
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._run, name="omni-ghost-cursor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    def push(self, event: dict[str, Any]) -> None:
        if sys.platform != "win32":
            return
        self.start()
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            pass

    def _run(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes as wt

            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            kernel32 = ctypes.windll.kernel32

            WS_POPUP = 0x80000000
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            SW_SHOWNOACTIVATE = 4
            SW_HIDE = 0
            ULW_ALPHA = 0x00000002
            AC_SRC_OVER = 0
            AC_SRC_ALPHA = 1

            WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                    ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
                ]

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
                ]

            class BLENDFUNCTION(ctypes.Structure):
                _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte), ("SourceConstantAlpha", ctypes.c_byte), ("AlphaFormat", ctypes.c_byte)]

            user32.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
            user32.DefWindowProcW.restype = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

            @WNDPROC
            def wndproc(hwnd, msg, wp, lp):
                return user32.DefWindowProcW(hwnd, msg, wp, lp)

            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"OmniGhostCursor_{os.getpid()}_{threading.get_ident()}"
            wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=wndproc, hInstance=hinst, lpszClassName=cls_name)
            user32.RegisterClassExW(ctypes.byref(wc))

            ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            hwnd = user32.CreateWindowExW(ex_style, cls_name, "", WS_POPUP, 0, 0, self.SIZE, self.SIZE, None, None, hinst, None)
            if not hwnd:
                return

            size = self.SIZE
            half = size // 2
            screen_dc = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            bmi = BITMAPINFOHEADER(
                biSize=ctypes.sizeof(BITMAPINFOHEADER),
                biWidth=size,
                biHeight=-size,  # top-down DIB
                biPlanes=1,
                biBitCount=32,
                biCompression=0,
            )
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            old_bmp = gdi32.SelectObject(mem_dc, hbmp)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            pt_src = wt.POINT(0, 0)
            sz = wt.SIZE(size, size)

            def paint(x: float, y: float, ripple: float | None = None, right: bool = False) -> None:
                frame = render_ghost_frame(size, ripple_progress=ripple, right_click=right)
                buf = _premultiply_bgra(frame)
                ctypes.memmove(bits, buf, len(buf))
                pt_dst = wt.POINT(int(round(x)) - half, int(round(y)) - half)
                user32.UpdateLayeredWindow(hwnd, screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz), mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)

            cur_x, cur_y = 200.0, 200.0
            visible = False
            last_active = 0.0
            msg = wt.MSG()

            try:
                while not self._stop_ev.is_set():
                    while user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, 1):
                        user32.DispatchMessageW(ctypes.byref(msg))
                    try:
                        ev = self._queue.get(timeout=0.1)
                    except queue.Empty:
                        if visible and time.monotonic() - last_active >= self.HIDE_AFTER_SEC:
                            user32.ShowWindow(hwnd, SW_HIDE)
                            visible = False
                        continue
                    if ev is None:
                        break
                    tx, ty = ev.get("x"), ev.get("y")
                    if tx is None or ty is None:
                        continue
                    tx, ty = float(tx), float(ty)
                    if not visible:
                        cur_x, cur_y = tx, ty
                        paint(cur_x, cur_y)
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        visible = True
                    else:
                        dist = math.hypot(tx - cur_x, ty - cur_y)
                        steps = min(14, max(4, int(dist / 50)))
                        sx, sy = cur_x, cur_y
                        for k in range(1, steps + 1):
                            u = k / steps
                            e = 4 * u * u * u if u < 0.5 else 1 - ((-2 * u + 2) ** 3) / 2
                            paint(sx + (tx - sx) * e, sy + (ty - sy) * e)
                            time.sleep(0.014)
                        cur_x, cur_y = tx, ty
                    if ev.get("kind") in CLICK_KINDS:
                        right = ev.get("kind") == "right_click"
                        for k in range(10):
                            paint(cur_x, cur_y, ripple=k / 9.0, right=right)
                            time.sleep(0.025)
                        paint(cur_x, cur_y)
                    last_active = time.monotonic()
            finally:
                gdi32.SelectObject(mem_dc, old_bmp)
                gdi32.DeleteObject(hbmp)
                gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(None, screen_dc)
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass


_overlay_singleton: _Win32GhostOverlay | None = None
_overlay_lock = threading.Lock()


def _stop_overlay() -> None:
    global _overlay_singleton
    with _overlay_lock:
        if _overlay_singleton is not None:
            _overlay_singleton.stop()
            _overlay_singleton = None


def render_dry_run_frame(size: int = 96) -> Image.Image:
    """Render a translucent click-through target crosshair frame for dry_run=True visual preview."""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    pad = 10
    color = (52, 211, 153, 220)
    fill = (52, 211, 153, 45)
    draw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=10, fill=fill, outline=color, width=3)
    cx = cy = size // 2
    draw.line([(cx - 12, cy), (cx + 12, cy)], fill=color, width=2)
    draw.line([(cx, cy - 12), (cx, cy + 12)], fill=color, width=2)
    return canvas


def notify_ghost_cursor(event: dict[str, Any]) -> None:
    """Push an action event to the live ghost cursor overlay if enabled."""
    if not get_ghost_cursor_enabled():
        return
    if event.get("x") is None or event.get("y") is None:
        return
    global _overlay_singleton
    with _overlay_lock:
        if _overlay_singleton is None:
            _overlay_singleton = _Win32GhostOverlay()
        _overlay_singleton.push(event)


def notify_dry_run_preview(x: int | float, y: int | float, label: str = "") -> None:
    """Flash a non-interactive target preview at (x, y) when ghost_cursor or hud_overlay is enabled."""
    if not (get_ghost_cursor_enabled() or get_hud_enabled()):
        return
    global _overlay_singleton
    with _overlay_lock:
        if _overlay_singleton is None:
            _overlay_singleton = _Win32GhostOverlay()
        _overlay_singleton.push({"kind": "click", "x": float(x), "y": float(y), "dry_run": True, "label": label})
