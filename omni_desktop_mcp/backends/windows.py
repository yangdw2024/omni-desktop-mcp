"""Windows production desktop backend: Per-Monitor DPI v2, STA COM FindAllBuildCache, PrintWindow background capture, dual OCR, 3-tier delivery."""

from __future__ import annotations

import atexit
import collections
import ctypes
import ctypes.wintypes as wt
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any

from PIL import Image, ImageGrab

import win32clipboard
import win32con
import win32gui
import win32process
import win32ui

from omni_desktop_mcp.backends.base import DesktopBackend, normalize_capture_engine
from omni_desktop_mcp.backends.dpi import (
    crop_origin_region,
    fix_dpi_unaware_crop_box,
    list_monitors_windows,
    map_point_to_virtual_abs,
)
from omni_desktop_mcp.backends.ocr import OcrManager
from omni_desktop_mcp.media.capture import capture_window_wgc_once, wgc_available
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo


# --- DPI Awareness (Per-Monitor V2) ---
def _enable_dpi_awareness() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()


# --- Win32 SendInput structs ---
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

PW_RENDERFULLCONTENT = 0x00000002

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_dwmapi = ctypes.windll.dwmapi

_user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_user32.SendInput.restype = wt.UINT


VK_MAP: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
    "apps": 0x5D,
    "capslock": 0x14,
    "printscreen": 0x2C,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}

UIA_CONTROL_TYPE_MAP: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

INTERACTIVE_SHORT_TYPES = {
    "Button",
    "CheckBox",
    "ComboBox",
    "DataItem",
    "Document",
    "Edit",
    "Hyperlink",
    "ListItem",
    "MenuItem",
    "RadioButton",
    "ScrollBar",
    "Slider",
    "Spinner",
    "SplitButton",
    "TabItem",
    "TreeItem",
}

INTERACTIVE_CONTROL_TYPES = {f"{t}Control" for t in INTERACTIVE_SHORT_TYPES}

# UIA Property IDs
_PID_RUNTIME_ID = 30000
_PID_BOUNDING_RECT = 30001
_PID_CONTROL_TYPE = 30003
_PID_NAME = 30005
_PID_HAS_FOCUS = 30008
_PID_IS_ENABLED = 30010
_PID_AUTOMATION_ID = 30011
_PID_CLASS_NAME = 30012
_PID_IS_OFFSCREEN = 30022
_PID_IS_EXPAND = 30028
_PID_IS_INVOKE = 30031
_PID_IS_SELECT = 30036
_PID_IS_SCROLL = 30037
_PID_IS_TOGGLE = 30041
_PID_IS_VALUE = 30043
_PID_VALUE_VALUE = 30045
_PID_SELECT_IS_SELECTED = 30079
_PID_TOGGLE_STATE = 30086

# UIA Pattern IDs
_PAT_INVOKE = 10000
_PAT_VALUE = 10002
_PAT_SCROLL = 10004
_PAT_EXPAND_COLLAPSE = 10005
_PAT_SELECTION_ITEM = 10010
_PAT_TEXT = 10014
_PAT_TOGGLE = 10015


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


_user32.GetLastInputInfo.argtypes = (ctypes.POINTER(_LASTINPUTINFO),)
_user32.GetLastInputInfo.restype = wt.BOOL
_kernel32.GetTickCount.argtypes = ()
_kernel32.GetTickCount.restype = wt.DWORD


def _user_idle_ms() -> int:
    """Milliseconds since the last real mouse/keyboard event on this desktop session."""
    lii = _LASTINPUTINFO(cbSize=ctypes.sizeof(_LASTINPUTINFO), dwTime=0)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 10_000
    now = int(_kernel32.GetTickCount())
    return (now - int(lii.dwTime)) & 0xFFFFFFFF


def _polite_idle_threshold_ms() -> int:
    raw = os.environ.get("OMNI_DESKTOP_POLITE_IDLE_MS", "300").strip()
    try:
        return max(0, min(5000, int(raw)))
    except ValueError:
        return 300


def _wait_for_user_idle(max_wait_sec: float = 1.5) -> bool:
    """Wait briefly if the user is actively moving the mouse/typing, avoiding input fights."""
    min_idle = _polite_idle_threshold_ms()
    if min_idle <= 0:
        return True
    deadline = time.monotonic() + max_wait_sec
    while time.monotonic() < deadline:
        if _user_idle_ms() >= min_idle:
            return True
        time.sleep(0.035)
    return False


def _save_cursor_pos() -> tuple[int, int] | None:
    try:
        pt = win32gui.GetCursorPos()
        return int(pt[0]), int(pt[1])
    except Exception:
        return None


def _restore_cursor_pos(pos: tuple[int, int] | None) -> None:
    if pos is None:
        return
    try:
        win32gui.SetCursorPos(pos)
    except Exception:
        pass


def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _resolve_child_window_at(hwnd: int, screen_x: int, screen_y: int) -> tuple[int, int, int]:
    """Walk visible child windows to find the deepest HWND under (screen_x, screen_y) and its client coords."""
    cur = hwnd
    for _ in range(8):
        try:
            cx, cy = win32gui.ScreenToClient(cur, (int(screen_x), int(screen_y)))
            child = win32gui.ChildWindowFromPointEx(cur, (cx, cy), 0x0001 | 0x0002)  # skip invisible & disabled
            if not child or child == cur:
                return cur, cx, cy
            cur = child
        except Exception:
            break
    try:
        cx, cy = win32gui.ScreenToClient(cur, (int(screen_x), int(screen_y)))
    except Exception:
        cx, cy = 0, 0
    return cur, cx, cy


def _send_inputs(inputs: list[INPUT]) -> int:
    arr = (INPUT * len(inputs))(*inputs)
    return int(_user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def _virtual_desktop_bounds() -> tuple[int, int, int, int]:
    vx = _user32.GetSystemMetrics(76)
    vy = _user32.GetSystemMetrics(77)
    vw = _user32.GetSystemMetrics(78)
    vh = _user32.GetSystemMetrics(79)
    if vw <= 0 or vh <= 0:
        vw = _user32.GetSystemMetrics(0)
        vh = _user32.GetSystemMetrics(1)
        vx, vy = 0, 0
    return vx, vy, vw, vh


def _to_abs_coords(x: int, y: int) -> tuple[int, int]:
    return map_point_to_virtual_abs(x, y, _virtual_desktop_bounds())


def _is_window_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        res = _dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), wt.DWORD(14), ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return res == 0 and cloaked.value != 0
    except Exception:
        return False


def _get_window_dpi_scale(hwnd: int) -> float:
    try:
        dpi = _user32.GetDpiForWindow(wt.HWND(hwnd))
        if dpi > 0:
            return round(dpi / 96.0, 2)
    except Exception:
        pass
    return 1.0


def _get_monitor_dpi_for_window(hwnd: int) -> int:
    try:
        hmon = _user32.MonitorFromWindow(wt.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
        mdx = wt.UINT(0)
        mdy = wt.UINT(0)
        res = ctypes.windll.shcore.GetDpiForMonitor(wt.HMONITOR(hmon), 0, ctypes.byref(mdx), ctypes.byref(mdy))
        if res == 0 and mdx.value > 0:
            return int(mdx.value)
    except Exception:
        pass
    return 96


def _get_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wt.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    except Exception:
        pass
    finally:
        _kernel32.CloseHandle(handle)
    return ""


def _resolve_vk(key: str) -> int | None:
    k = key.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1:
        vk = _user32.VkKeyScanW(ord(k))
        if vk != -1:
            return vk & 0xFF
    return None


def _is_blank_or_black_frame(img: Image.Image) -> bool:
    """Detect all-black or completely uniform PrintWindow frames (e.g. exclusive OpenGL/DX)."""
    try:
        extrema = img.getextrema()
        # RGB returns ((rmin, rmax), (gmin, gmax), (bmin, bmax))
        if all(lo == hi for lo, hi in extrema):
            return True
    except Exception:
        return False
    return False


class _STAUiaSession:
    """Dedicated single-threaded STA COM runner for fast UIA CacheRequest + direct element handles."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omni-uia-sta")
        self._initialized = False
        self._com_ready = False
        self._uia_mod: Any = None
        self._uia: Any = None
        self._cache_req: Any = None
        self._cond_visible: Any = None
        # Live COM element cache keyed by (hwnd, runtime_id) — ONLY touched on the STA thread!
        self._el_cache: dict[int, dict[tuple[int, ...], Any]] = {}
        atexit.register(self._pool.shutdown, False)

    def _ensure_com_on_sta(self) -> bool:
        if self._initialized:
            return self._com_ready
        self._initialized = True
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            mod = comtypes.client.GetModule("UIAutomationCore.dll")
            uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=mod.IUIAutomation
            )
            req = uia.CreateCacheRequest()
            for pid in (
                _PID_RUNTIME_ID,
                _PID_BOUNDING_RECT,
                _PID_CONTROL_TYPE,
                _PID_NAME,
                _PID_HAS_FOCUS,
                _PID_IS_ENABLED,
                _PID_AUTOMATION_ID,
                _PID_CLASS_NAME,
                _PID_IS_OFFSCREEN,
                _PID_IS_EXPAND,
                _PID_IS_INVOKE,
                _PID_IS_SELECT,
                _PID_IS_SCROLL,
                _PID_IS_TOGGLE,
                _PID_IS_VALUE,
                _PID_VALUE_VALUE,
                _PID_SELECT_IS_SELECTED,
                _PID_TOGGLE_STATE,
            ):
                req.AddProperty(pid)
            self._uia_mod = mod
            self._uia = uia
            self._cache_req = req
            self._cond_visible = uia.CreatePropertyCondition(_PID_IS_OFFSCREEN, False)
            self._com_ready = True
        except Exception:
            self._com_ready = False
        return self._com_ready

    def run(self, fn: Any, timeout: float = 2.5) -> Any:
        return self._pool.submit(fn).result(timeout=timeout)

    def inspect_fast(
        self, hwnd: int, window_ref: str, max_elements: int
    ) -> tuple[list[ElementNode], bool, str]:
        """Fast single-RPC COM FindAllBuildCache traversal on STA thread."""
        if not self._ensure_com_on_sta():
            raise RuntimeError("com_uia_unavailable")

        root = self._uia.ElementFromHandle(hwnd)
        if root is None:
            return [], False, "Unable to attach UIA root to window handle."

        # TreeScope_Descendants = 4
        arr = root.FindAllBuildCache(4, self._cond_visible, self._cache_req)
        total = int(arr.Length)

        interactive: list[tuple[int, int, ElementNode, Any]] = []
        texts: list[tuple[int, int, ElementNode, Any]] = []

        for i in range(total):
            try:
                el = arr.GetElement(i)
                r = el.CachedBoundingRectangle
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w <= 0 or h <= 0:
                    continue
                ctype_id = int(el.CachedControlType)
                short_type = UIA_CONTROL_TYPE_MAP.get(ctype_id, f"Type{ctype_id}")
                name = str(el.CachedName or "")
                is_interactive = short_type in INTERACTIVE_SHORT_TYPES
                is_useful_text = short_type == "Text" and bool(name.strip())
                if not is_interactive and not is_useful_text:
                    continue

                patterns: list[str] = []
                value = ""
                toggle_state: str | None = None
                selected: bool | None = None

                if bool(el.GetCachedPropertyValue(_PID_IS_INVOKE)):
                    patterns.append("Invoke")
                if bool(el.GetCachedPropertyValue(_PID_IS_VALUE)):
                    patterns.append("Value")
                    v = el.GetCachedPropertyValue(_PID_VALUE_VALUE)
                    if isinstance(v, str):
                        value = v
                if bool(el.GetCachedPropertyValue(_PID_IS_TOGGLE)):
                    patterns.append("Toggle")
                    ts = el.GetCachedPropertyValue(_PID_TOGGLE_STATE)
                    if isinstance(ts, int):
                        toggle_state = {0: "off", 1: "on", 2: "indeterminate"}.get(ts)
                if bool(el.GetCachedPropertyValue(_PID_IS_SELECT)):
                    patterns.append("Select")
                    sv = el.GetCachedPropertyValue(_PID_SELECT_IS_SELECTED)
                    if isinstance(sv, (bool, int)):
                        selected = bool(sv)
                if bool(el.GetCachedPropertyValue(_PID_IS_EXPAND)):
                    patterns.append("Expand")
                if bool(el.GetCachedPropertyValue(_PID_IS_SCROLL)):
                    patterns.append("Scroll")

                rid: tuple[int, ...] | None = None
                try:
                    raw_rid = el.GetCachedPropertyValue(_PID_RUNTIME_ID)
                    if not raw_rid:
                        raw_rid = el.GetRuntimeId()
                    if raw_rid:
                        rid = tuple(int(x) for x in raw_rid)
                except Exception:
                    pass

                node = ElementNode(
                    ref="",
                    control_type=short_type,
                    name=name,
                    rect=Rect(int(r.left), int(r.top), w, h),
                    value=value,
                    automation_id=str(el.CachedAutomationId or ""),
                    class_name=str(el.CachedClassName or ""),
                    enabled=bool(el.CachedIsEnabled),
                    focused=bool(el.CachedHasKeyboardFocus),
                    toggle_state=toggle_state,
                    selected=selected,
                    patterns=patterns,
                    runtime_id=rid,
                    depth=0,
                )
                entry = (int(r.top) // 16, int(r.left), node, el)
                if is_interactive:
                    interactive.append(entry)
                else:
                    texts.append(entry)
            except Exception:
                continue

        # Prioritize interactive controls, fill remaining slots with text labels up to max_elements
        interactive.sort(key=lambda t: (t[0], t[1]))
        texts.sort(key=lambda t: (t[0], t[1]))

        budget_text = max(0, min(max_elements // 3, max_elements - len(interactive)))
        combined = interactive[:max_elements] + texts[:budget_text]
        truncated = (len(interactive) > max_elements) or (len(interactive) + len(texts) > len(combined))

        # Populate live COM cache for this hwnd so L1 actions skip tree re-walks
        handle_map: dict[tuple[int, ...], Any] = {}
        out: list[ElementNode] = []
        for idx, (_, _, node, com_el) in enumerate(combined, start=1):
            node.ref = f"{window_ref}:e{idx}"
            out.append(node)
            if node.runtime_id is not None:
                handle_map[node.runtime_id] = com_el
        self._el_cache[hwnd] = handle_map
        # Bound cached windows
        if len(self._el_cache) > 12:
            oldest = next(iter(self._el_cache))
            if oldest != hwnd:
                self._el_cache.pop(oldest, None)

        return out, truncated, ""

    def get_cached_com_element(self, hwnd: int, element: ElementNode) -> Any | None:
        if element.runtime_id is None:
            return None
        return self._el_cache.get(hwnd, {}).get(element.runtime_id)

    def try_com_l1_click(self, hwnd: int, element: ElementNode) -> tuple[bool, str] | None:
        """Fast COM L1 invoke using cached element handle. Returns None if cache miss."""
        if not self._com_ready:
            return None
        el = self.get_cached_com_element(hwnd, element)
        if el is None:
            return None
        mod = self._uia_mod
        # Verify element still alive
        try:
            _ = el.CurrentBoundingRectangle
        except Exception:
            return False, "stale_element_token"

        order = (
            (
                (_PAT_TOGGLE, mod.IUIAutomationTogglePattern, "Toggle", "Toggled via COM UIA TogglePattern (cached background)"),
                (_PAT_INVOKE, mod.IUIAutomationInvokePattern, "Invoke", "Invoked via COM UIA InvokePattern (cached background)"),
                (_PAT_SELECTION_ITEM, mod.IUIAutomationSelectionItemPattern, "Select", "Selected via COM UIA SelectionItemPattern (cached background)"),
            )
            if element.control_type == "CheckBox"
            else (
                (_PAT_INVOKE, mod.IUIAutomationInvokePattern, "Invoke", "Invoked via COM UIA InvokePattern (cached background)"),
                (_PAT_TOGGLE, mod.IUIAutomationTogglePattern, "Toggle", "Toggled via COM UIA TogglePattern (cached background)"),
                (_PAT_SELECTION_ITEM, mod.IUIAutomationSelectionItemPattern, "Select", "Selected via COM UIA SelectionItemPattern (cached background)"),
            )
        )
        for pat_id, iface, fn_name, msg in order:
            try:
                pat = el.GetCurrentPattern(pat_id)
                if pat:
                    getattr(pat.QueryInterface(iface), fn_name)()
                    return True, msg
            except Exception:
                pass
        try:
            pat = el.GetCurrentPattern(_PAT_EXPAND_COLLAPSE)
            if pat:
                exp = pat.QueryInterface(mod.IUIAutomationExpandCollapsePattern)
                if exp.CurrentExpandCollapseState == 0:
                    exp.Expand()
                else:
                    exp.Collapse()
                return True, "Toggled via COM UIA ExpandCollapsePattern (cached background)"
        except Exception:
            pass
        return False, "background_unavailable"

    def try_com_l1_set_value(
        self, hwnd: int, element: ElementNode, text: str, clear_first: bool
    ) -> tuple[bool, str, str | None] | None:
        if not self._com_ready:
            return None
        el = self.get_cached_com_element(hwnd, element)
        if el is None:
            return None
        mod = self._uia_mod
        try:
            _ = el.CurrentBoundingRectangle
        except Exception:
            return False, "stale_element_token", None
        try:
            pat = el.GetCurrentPattern(_PAT_VALUE)
            if not pat:
                return False, "background_unavailable", None
            vp = pat.QueryInterface(mod.IUIAutomationValuePattern)
            if bool(vp.CurrentIsReadOnly):
                return False, "readonly_value_pattern", None
            existing = "" if clear_first else (vp.CurrentValue or "")
            vp.SetValue(existing + text)
            readback = vp.CurrentValue
            return True, "Set via COM UIA ValuePattern (cached background)", readback
        except Exception as exc:
            return False, f"value_pattern_failed: {exc}", None

    def try_com_readback(self, hwnd: int, element: ElementNode) -> str | None:
        if not self._com_ready:
            return None
        el = self.get_cached_com_element(hwnd, element)
        if el is None:
            return None
        mod = self._uia_mod
        try:
            pat = el.GetCurrentPattern(_PAT_VALUE)
            if pat:
                return pat.QueryInterface(mod.IUIAutomationValuePattern).CurrentValue
        except Exception:
            pass
        try:
            pat = el.GetCurrentPattern(_PAT_TEXT)
            if pat:
                return pat.QueryInterface(mod.IUIAutomationTextPattern).DocumentRange.GetText(400)
        except Exception:
            pass
        return None

    def try_com_scroll(self, hwnd: int, element: ElementNode, delta: int, horizontal: bool) -> bool | None:
        if not self._com_ready:
            return None
        el = self.get_cached_com_element(hwnd, element)
        if el is None:
            return None
        mod = self._uia_mod
        try:
            pat = el.GetCurrentPattern(_PAT_SCROLL)
            if not pat:
                return False
            sp = pat.QueryInterface(mod.IUIAutomationScrollPattern)
            amt = 1 if delta > 0 else 4
            if horizontal:
                sp.Scroll(amt, 2)
            else:
                sp.Scroll(2, amt)
            return True
        except Exception:
            return False


class WindowsDesktopBackend(DesktopBackend):
    platform_name = "windows"

    def __init__(self, ocr_manager: OcrManager | None = None) -> None:
        self._ocr = ocr_manager if ocr_manager is not None else OcrManager()
        self._sta = _STAUiaSession()
        self.last_capture_note: str = ""
        self.last_ocr_meta: dict[str, Any] = {}
        self.last_uia_engine: str = "com_cache_request"

    def health(self) -> dict[str, Any]:
        vx, vy, vw, vh = _virtual_desktop_bounds()
        fg = self.get_foreground_window()
        ocr_caps = self._ocr.capabilities()
        try:
            import cv2  # noqa: F401
            cv2_ok = True
        except Exception:
            cv2_ok = False
        monitors = list_monitors_windows()
        wgc_ok = wgc_available()
        return {
            "platform": "windows",
            "status": "ready",
            "dpi_awareness": "PerMonitorV2",
            "virtual_screen": {"x": vx, "y": vy, "width": vw, "height": vh},
            "monitors": [m.to_dict() for m in monitors],
            "foreground_window": fg.to_compact_line() if fg else None,
            "uia_engine": "COM IUIAutomation.FindAllBuildCache (STA) + BFS fallback",
            "background_capture": "PrintWindow(PW_RENDERFULLCONTENT) + WGC single-window fallback + screen fallback",
            "wgc_single_window": wgc_ok,
            "vision_template_matching": cv2_ok,
            "rich_clipboard": True,
            "ocr_engines": ocr_caps,
            "winrt_ocr_languages": ocr_caps.get("winrt_languages", []),
            "delivery_modes": ["auto (L1 background -> L2 foreground -> L3 bypass)", "background", "foreground"],
        }

    def is_emergency_stop_pressed(self) -> bool:
        try:
            return bool(_user32.GetAsyncKeyState(0x1B) & 0x8000)
        except Exception:
            return False

    def get_screen_size(self) -> tuple[int, int]:
        _, _, vw, vh = _virtual_desktop_bounds()
        return vw, vh

    def _window_info_from_hwnd(self, hwnd: int, ref: str = "", fg_hwnd: int = 0) -> WindowInfo | None:
        if not hwnd or not win32gui.IsWindow(hwnd):
            return None
        try:
            title = win32gui.GetWindowText(hwnd) or ""
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            w, h = max(0, right - left), max(0, bottom - top)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc = _get_process_name(pid)
            is_min = bool(win32gui.IsIconic(hwnd))
            is_max = bool(_user32.IsZoomed(wt.HWND(hwnd)))
            is_vis = bool(win32gui.IsWindowVisible(hwnd))
            unresp = bool(_user32.IsHungAppWindow(wt.HWND(hwnd)))
            dpi = _get_window_dpi_scale(hwnd)
            return WindowInfo(
                ref=ref,
                handle=hwnd,
                title=title,
                process_name=proc,
                pid=pid,
                rect=Rect(left, top, w, h),
                is_foreground=(hwnd == fg_hwnd),
                is_minimized=is_min,
                is_maximized=is_max,
                is_visible=is_vis,
                dpi_scale=dpi,
                unresponsive=unresp,
            )
        except Exception:
            return None

    def list_windows(self) -> list[WindowInfo]:
        fg_hwnd = win32gui.GetForegroundWindow()
        results: list[WindowInfo] = []

        def _enum_cb(hwnd: int, _extra: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if _is_window_cloaked(hwnd):
                return True
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if ex_style & win32con.WS_EX_TOOLWINDOW:
                return True
            title = win32gui.GetWindowText(hwnd)
            if not title or not title.strip():
                return True
            info = self._window_info_from_hwnd(hwnd, fg_hwnd=fg_hwnd)
            if info and (info.rect.width >= 30 and info.rect.height >= 20 or info.is_minimized):
                results.append(info)
            return True

        win32gui.EnumWindows(_enum_cb, None)
        results.sort(key=lambda w: (not w.is_foreground, w.is_minimized, w.title.lower()))
        return results

    def get_foreground_window(self) -> WindowInfo | None:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        return self._window_info_from_hwnd(hwnd, fg_hwnd=hwnd)

    def resolve_window(self, query: str | int | None, alias_resolver: Any) -> WindowInfo | None:
        fg_hwnd = win32gui.GetForegroundWindow()
        if query is None or (isinstance(query, str) and not query.strip()):
            return self.get_foreground_window()
        if isinstance(query, int):
            return self._window_info_from_hwnd(query, fg_hwnd=fg_hwnd)
        q = str(query).strip()
        if re.fullmatch(r"w\d+", q, re.IGNORECASE):
            hwnd = alias_resolver(q.lower())
            if hwnd:
                return self._window_info_from_hwnd(hwnd, ref=q.lower(), fg_hwnd=fg_hwnd)
        if q.isdigit():
            return self._window_info_from_hwnd(int(q), fg_hwnd=fg_hwnd)
        wins = self.list_windows()
        try:
            pat = re.compile(q, re.IGNORECASE)
        except re.error:
            pat = re.compile(re.escape(q), re.IGNORECASE)
        for w in wins:
            if pat.search(w.title) or pat.search(w.process_name):
                return w
        return None

    # --- UIA Inspection (Fast STA COM CacheRequest with BFS fallback) ---
    def inspect_ui_tree(
        self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 2.0
    ) -> tuple[list[ElementNode], bool, str]:
        if window.unresponsive:
            return [], False, "Window reported as unresponsive by Windows; skipped UIA walk."

        def _run_inspect() -> tuple[list[ElementNode], bool, str]:
            try:
                els, trunc, note = self._sta.inspect_fast(window.handle, window.ref or "w1", max_elements)
                self.last_uia_engine = "com_cache_request"
                return els, trunc, note
            except Exception as exc:
                self.last_uia_engine = "bfs_fallback"
                els, trunc, note = self._inspect_ui_tree_bfs(window.handle, window.ref or "w1", max_elements, timeout_sec)
                prefix = f"COM UIA fallback ({exc})"
                return els, trunc, f"{prefix}; {note}" if note else prefix

        try:
            return self._sta.run(_run_inspect, timeout=timeout_sec + 0.6)
        except FuturesTimeout:
            return [], True, f"UIA walk timed out after {timeout_sec:.1f}s; try mode='ocr' or mode='screenshot'."
        except Exception as exc:
            return [], False, f"UIA walk error: {exc}"

    @staticmethod
    def _inspect_ui_tree_bfs(
        hwnd: int, window_ref: str, max_elements: int, timeout_sec: float
    ) -> tuple[list[ElementNode], bool, str]:
        import uiautomation as auto

        deadline = time.monotonic() + timeout_sec
        elements: list[ElementNode] = []
        truncated = False
        note = ""

        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return [], False, "Unable to attach UIA root to window handle."

            queue: collections.deque[tuple[Any, int]] = collections.deque([(root, 0)])
            visited = 0
            max_visit = max(max_elements * 8, 600)
            idx = 1

            while queue and len(elements) < max_elements and visited < max_visit:
                if time.monotonic() > deadline:
                    truncated = True
                    note = f"UIA walk hit {timeout_sec:.1f}s time budget; partial tree returned."
                    break
                ctrl, depth = queue.popleft()
                visited += 1
                if depth > 14:
                    continue

                try:
                    ctype = ctrl.ControlTypeName or "Control"
                    rect_obj = ctrl.BoundingRectangle
                    w = rect_obj.right - rect_obj.left
                    h = rect_obj.bottom - rect_obj.top
                    is_offscreen = bool(ctrl.IsOffscreen)
                except Exception:
                    continue

                if depth > 0 and not is_offscreen and w > 0 and h > 0:
                    try:
                        name = ctrl.Name or ""
                        auto_id = ctrl.AutomationId or ""
                        cls_name = ctrl.ClassName or ""
                        enabled = bool(ctrl.IsEnabled)
                        focused = bool(ctrl.HasKeyboardFocus)
                    except Exception:
                        name, auto_id, cls_name, enabled, focused = "", "", "", True, False

                    is_interactive = ctype in INTERACTIVE_CONTROL_TYPES
                    is_useful_text = ctype == "TextControl" and bool(name.strip()) and len(elements) < max_elements // 2

                    if is_interactive or is_useful_text:
                        patterns: list[str] = []
                        value = ""
                        toggle_state: str | None = None
                        selected: bool | None = None
                        try:
                            if ctrl.GetInvokePattern() is not None:
                                patterns.append("Invoke")
                        except Exception:
                            pass
                        try:
                            vp = ctrl.GetValuePattern()
                            if vp is not None:
                                patterns.append("Value")
                                value = vp.Value or ""
                        except Exception:
                            pass
                        try:
                            tp = ctrl.GetTogglePattern()
                            if tp is not None:
                                patterns.append("Toggle")
                                toggle_state = {0: "off", 1: "on", 2: "indeterminate"}.get(tp.ToggleState)
                        except Exception:
                            pass
                        try:
                            sp = ctrl.GetSelectionItemPattern()
                            if sp is not None:
                                patterns.append("Select")
                                selected = bool(sp.IsSelected)
                        except Exception:
                            pass
                        try:
                            if ctrl.GetExpandCollapsePattern() is not None:
                                patterns.append("Expand")
                        except Exception:
                            pass
                        try:
                            if ctrl.GetScrollPattern() is not None:
                                patterns.append("Scroll")
                        except Exception:
                            pass

                        runtime_id: tuple[int, ...] | None = None
                        try:
                            rid = ctrl.GetRuntimeId()
                            if rid:
                                runtime_id = tuple(int(x) for x in rid)
                        except Exception:
                            pass

                        short_type = ctype[:-7] if ctype.endswith("Control") else ctype
                        elements.append(
                            ElementNode(
                                ref=f"{window_ref}:e{idx}",
                                control_type=short_type,
                                name=name,
                                rect=Rect(int(rect_obj.left), int(rect_obj.top), int(w), int(h)),
                                value=value,
                                automation_id=auto_id,
                                class_name=cls_name,
                                enabled=enabled,
                                focused=focused,
                                toggle_state=toggle_state,
                                selected=selected,
                                patterns=patterns,
                                runtime_id=runtime_id,
                                depth=depth,
                            )
                        )
                        idx += 1

                if depth < 14:
                    try:
                        for ch in ctrl.GetChildren():
                            queue.append((ch, depth + 1))
                    except Exception:
                        pass

            if queue and len(elements) >= max_elements:
                truncated = True

        return elements, truncated, note

    def _find_uia_control_bfs(self, hwnd: int, element: ElementNode, timeout_sec: float = 1.5) -> Any:
        import uiautomation as auto

        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return None

        deadline = time.monotonic() + timeout_sec
        queue: collections.deque[tuple[Any, int]] = collections.deque([(root, 0)])
        best_fallback = None

        while queue and time.monotonic() < deadline:
            ctrl, depth = queue.popleft()
            if depth > 14:
                continue
            try:
                if element.runtime_id is not None:
                    rid = ctrl.GetRuntimeId()
                    if rid and tuple(int(x) for x in rid) == element.runtime_id:
                        return ctrl
                ctype = ctrl.ControlTypeName or ""
                short = ctype[:-7] if ctype.endswith("Control") else ctype
                if short == element.control_type:
                    aid = ctrl.AutomationId or ""
                    name = ctrl.Name or ""
                    r = ctrl.BoundingRectangle
                    if (
                        (element.automation_id and aid == element.automation_id)
                        or (name == element.name and abs(r.left - element.rect.x) <= 10 and abs(r.top - element.rect.y) <= 10)
                    ):
                        best_fallback = ctrl
                        if element.runtime_id is None:
                            return ctrl
            except Exception:
                pass
            try:
                for ch in ctrl.GetChildren():
                    queue.append((ch, depth + 1))
            except Exception:
                pass
        return best_fallback

    # --- Capture (PrintWindow background capture + screen fallback) & Dual OCR ---
    @staticmethod
    def _capture_window_printwindow(hwnd: int) -> tuple[Image.Image, Rect] | None:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            return None

        hdc_w = None
        mfc_dc = None
        save_dc = None
        bmp = None
        try:
            hdc_w = win32gui.GetWindowDC(hwnd)
            if not hdc_w:
                return None
            mfc_dc = win32ui.CreateDCFromHandle(hdc_w)
            save_dc = mfc_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bmp)
            ok = _user32.PrintWindow(wt.HWND(hwnd), wt.HDC(save_dc.GetSafeHdc()), wt.UINT(PW_RENDERFULLCONTENT))
            if not ok:
                return None
            bmpinfo = bmp.GetInfo()
            bmpstr = bmp.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                bmpstr,
                "raw",
                "BGRX",
                0,
                1,
            ).copy()
            if _is_blank_or_black_frame(img):
                return None

            # Fix DPI-unaware windows under >100% Windows scaling: PrintWindow renders the
            # logical surface into the top-left (width * win_dpi / mon_dpi) sub-rect and leaves
            # black padding on the right/bottom. Crop and scale back to exact physical window rect
            # so OCR and screenshot coordinates stay 1:1 with physical screen pixels.
            try:
                win_dpi = int(_user32.GetDpiForWindow(wt.HWND(hwnd)) or 0)
                mon_dpi = _get_monitor_dpi_for_window(hwnd)
                crop_box = fix_dpi_unaware_crop_box((width, height), win_dpi, mon_dpi)
                if crop_box is not None:
                    _, _, lw, lh = crop_box
                    right_strip = img.crop((lw + 2, 0, width, lh))
                    if _is_blank_or_black_frame(right_strip):
                        img = img.crop(crop_box).resize((width, height), Image.Resampling.LANCZOS)
            except Exception:
                pass

            return img, Rect(left, top, width, height)
        except Exception:
            return None
        finally:
            try:
                if bmp is not None:
                    win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
            try:
                if save_dc is not None:
                    save_dc.DeleteDC()
            except Exception:
                pass
            try:
                if mfc_dc is not None:
                    mfc_dc.DeleteDC()
            except Exception:
                pass
            try:
                if hdc_w:
                    win32gui.ReleaseDC(hwnd, hdc_w)
            except Exception:
                pass

    @staticmethod
    def _capture_window_wgc(hwnd: int, timeout_sec: float = 1.5) -> tuple[Image.Image, Rect] | None:
        return capture_window_wgc_once(hwnd, timeout_sec=timeout_sec)

    def _apply_region_crop(
        self,
        img: Image.Image,
        origin: Rect,
        region: Rect | None,
        note_base: str,
    ) -> tuple[Image.Image, Rect]:
        if region is not None:
            cropped_meta = crop_origin_region((img.width, img.height), origin, region)
            if cropped_meta is not None:
                crop_box, cropped_origin = cropped_meta
                self.last_capture_note = f"{note_base}_crop"
                return img.crop(crop_box), cropped_origin
        self.last_capture_note = note_base
        return img, origin

    def capture_image(
        self,
        window: WindowInfo | None = None,
        region: Rect | None = None,
        background_capture: bool = True,
        capture_engine: str = "auto",
    ) -> tuple[Image.Image, Rect]:
        self.last_capture_note = ""
        vx, vy, vw, vh = _virtual_desktop_bounds()
        engine = normalize_capture_engine(capture_engine)

        if window is not None and window.is_minimized:
            self.last_capture_note = "window_minimized_screen_fallback"

        can_bg_window = (
            background_capture
            and engine != "screen"
            and window is not None
            and not window.is_minimized
            and window.rect.width > 0
            and window.rect.height > 0
        )

        if can_bg_window and window is not None:
            # 'auto' prefers zero-overhead PrintWindow first, then occlusion-free WGC single-window.
            # 'wgc' prefers WGC single-window first, then PrintWindow.
            # 'printwindow' tries PrintWindow only before screen fallback.
            order = (
                ("wgc", "printwindow")
                if engine == "wgc"
                else (("printwindow",) if engine == "printwindow" else ("printwindow", "wgc"))
            )
            for method in order:
                if method == "printwindow":
                    pw = self._capture_window_printwindow(window.handle)
                    if pw is not None:
                        return self._apply_region_crop(pw[0], pw[1], region, "printwindow_background")
                elif method == "wgc":
                    wgc = self._capture_window_wgc(window.handle)
                    if wgc is not None:
                        return self._apply_region_crop(wgc[0], wgc[1], region, "wgc_single_window")
            self.last_capture_note = "fallback_screen_grab"
        elif engine == "screen":
            self.last_capture_note = "screen_grab"

        if region is not None:
            bbox = (region.x, region.y, region.right, region.bottom)
            origin = region
        elif window is not None and not window.is_minimized and window.rect.width > 0 and window.rect.height > 0:
            x1 = max(vx, window.rect.x)
            y1 = max(vy, window.rect.y)
            x2 = min(vx + vw, window.rect.right)
            y2 = min(vy + vh, window.rect.bottom)
            if x2 <= x1 or y2 <= y1:
                bbox = (vx, vy, vx + vw, vy + vh)
                origin = Rect(vx, vy, vw, vh)
            else:
                bbox = (x1, y1, x2, y2)
                origin = Rect(x1, y1, x2 - x1, y2 - y1)
        else:
            bbox = (vx, vy, vx + vw, vy + vh)
            origin = Rect(vx, vy, vw, vh)

        img = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
        return img, origin

    def run_ocr(
        self,
        image: Image.Image,
        origin_rect: Rect,
        window_ref: str,
        lang: str = "auto",
        engine: str = "auto",
    ) -> list[OcrItem]:
        items, eng_used, cache_hit = self._ocr.recognize(
            image, origin_rect, window_ref, lang=lang, engine=engine
        )
        self.last_ocr_meta = {"engine": eng_used, "cache_hit": cache_hit}
        return items

    # --- Focus management (L2 / L3 foreground-lock bypass) ---
    def _bring_to_front(self, hwnd: int) -> tuple[bool, str, int]:
        prev_hwnd = win32gui.GetForegroundWindow()
        if prev_hwnd == hwnd:
            return True, "foreground", prev_hwnd

        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.04)
            win32gui.SetForegroundWindow(hwnd)
            for _ in range(5):
                if win32gui.GetForegroundWindow() == hwnd:
                    return True, "foreground", prev_hwnd
                time.sleep(0.01)
        except Exception:
            pass

        try:
            fg_tid = win32process.GetWindowThreadProcessId(prev_hwnd)[0] if prev_hwnd else 0
            target_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
            cur_tid = _kernel32.GetCurrentThreadId()
            attached_fg = False
            attached_tgt = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
                if target_tid and target_tid != cur_tid:
                    attached_tgt = bool(_user32.AttachThreadInput(cur_tid, target_tid, True))
                win32gui.BringWindowToTop(hwnd)
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
                win32gui.SetForegroundWindow(hwnd)
            finally:
                if attached_tgt:
                    _user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    _user32.AttachThreadInput(cur_tid, fg_tid, False)
            for _ in range(5):
                if win32gui.GetForegroundWindow() == hwnd:
                    return True, "foreground_bypass", prev_hwnd
                time.sleep(0.01)
            return (win32gui.GetForegroundWindow() == hwnd), "foreground_bypass", prev_hwnd
        except Exception:
            return False, "foreground_bypass", prev_hwnd

    def _restore_focus(self, prev_hwnd: int, target_hwnd: int) -> None:
        if not prev_hwnd or prev_hwnd == target_hwnd or not win32gui.IsWindow(prev_hwnd):
            return
        try:
            win32gui.SetForegroundWindow(prev_hwnd)
        except Exception:
            pass

    # --- Low-level input primitives ---
    @staticmethod
    def _send_mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        ax, ay = _to_abs_coords(x, y)
        down_flag, up_flag = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(button, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))

        move_in = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0),
        )
        _send_inputs([move_in])
        time.sleep(0.01)
        for i in range(max(1, clicks)):
            down = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=down_flag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))
            up = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=up_flag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))
            _send_inputs([down, up])
            if i + 1 < clicks:
                time.sleep(0.04)

    @staticmethod
    def _send_unicode_text(text: str) -> None:
        inputs: list[INPUT] = []
        for ch in text:
            if ch == "\n":
                inputs.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)))
                inputs.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
                continue
            if ch == "\r":
                continue
            utf16 = ch.encode("utf-16-le")
            for i in range(0, len(utf16), 2):
                scan = int.from_bytes(utf16[i : i + 2], "little")
                inputs.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=scan, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)))
                inputs.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=scan, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
        if inputs:
            _send_inputs(inputs)

    @staticmethod
    def _send_vk_combo(vks: list[int]) -> None:
        downs = []
        ups = []
        for vk in vks:
            ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
            downs.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=ext, time=0, dwExtraInfo=0)))
            ups.insert(0, INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=ext | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
        _send_inputs(downs)
        time.sleep(0.025)
        _send_inputs(ups)

    @classmethod
    def _paste_text_preserving_clipboard(cls, text: str) -> None:
        old_text: str | None = None
        had_text = False
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    old_text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    had_text = True
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()

            cls._send_vk_combo([0x11, ord("V")])
            time.sleep(0.06)
        finally:
            if had_text and old_text is not None:
                try:
                    win32clipboard.OpenClipboard()
                    try:
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, old_text)
                    finally:
                        win32clipboard.CloseClipboard()
                except Exception:
                    pass

    # --- Tier 2: Win32 PostMessage background delivery (zero mouse move, zero focus steal) ---
    @staticmethod
    def _try_l2_postmessage_click(hwnd: int, point: tuple[int, int], button: str = "left", clicks: int = 1) -> tuple[bool, str]:
        if not win32gui.IsWindow(hwnd):
            return False, "invalid_hwnd"
        target_hwnd, cx, cy = _resolve_child_window_at(hwnd, point[0], point[1])
        lparam = _make_lparam(cx, cy)
        msg_map = {
            "left": (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK, win32con.MK_LBUTTON),
            "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.WM_RBUTTONDBLCLK, win32con.MK_RBUTTON),
            "middle": (win32con.WM_MBUTTONDOWN, win32con.WM_MBUTTONUP, win32con.WM_MBUTTONDBLCLK, win32con.MK_MBUTTON),
        }
        down_msg, up_msg, dbl_msg, mk = msg_map.get(button, msg_map["left"])
        try:
            win32gui.PostMessage(target_hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
            if clicks >= 2:
                win32gui.PostMessage(target_hwnd, down_msg, mk, lparam)
                win32gui.PostMessage(target_hwnd, up_msg, 0, lparam)
                win32gui.PostMessage(target_hwnd, dbl_msg, mk, lparam)
                win32gui.PostMessage(target_hwnd, up_msg, 0, lparam)
            else:
                win32gui.PostMessage(target_hwnd, down_msg, mk, lparam)
                win32gui.PostMessage(target_hwnd, up_msg, 0, lparam)
            return True, f"Posted {button} click x{clicks} via Win32 PostMessage to hwnd={target_hwnd} client=({cx},{cy}) (background)"
        except Exception as exc:
            return False, f"postmessage_failed: {exc}"

    @staticmethod
    def _try_l2_postmessage_scroll(hwnd: int, point: tuple[int, int], delta: int, horizontal: bool = False) -> tuple[bool, str]:
        if not win32gui.IsWindow(hwnd):
            return False, "invalid_hwnd"
        target_hwnd, _, _ = _resolve_child_window_at(hwnd, point[0], point[1])
        # WM_MOUSEWHEEL uses screen coordinates in lParam and (delta * 120) << 16 in wParam
        wparam = ((int(delta) * 120) & 0xFFFF) << 16
        lparam = _make_lparam(point[0], point[1])
        msg = getattr(win32con, "WM_MOUSEHWHEEL", 0x020E) if horizontal else win32con.WM_MOUSEWHEEL
        try:
            win32gui.PostMessage(target_hwnd, msg, wparam, lparam)
            return True, f"Posted scroll (delta={delta}) via Win32 PostMessage to hwnd={target_hwnd} (background)"
        except Exception as exc:
            return False, f"postmessage_scroll_failed: {exc}"

    @staticmethod
    def _try_l2_postmessage_type(hwnd: int, point: tuple[int, int] | None, text: str) -> tuple[bool, str]:
        if not win32gui.IsWindow(hwnd):
            return False, "invalid_hwnd"
        target_hwnd = _resolve_child_window_at(hwnd, point[0], point[1])[0] if point else hwnd
        try:
            for ch in text:
                if ch == "\r":
                    continue
                if ch == "\n":
                    win32gui.PostMessage(target_hwnd, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
                    win32gui.PostMessage(target_hwnd, win32con.WM_KEYUP, win32con.VK_RETURN, 0)
                else:
                    win32gui.PostMessage(target_hwnd, win32con.WM_CHAR, ord(ch), 0)
            return True, f"Posted {len(text)} chars via Win32 WM_CHAR to hwnd={target_hwnd} (background)"
        except Exception as exc:
            return False, f"postmessage_type_failed: {exc}"

    # --- Public Action Methods ---
    def _try_l1_click(self, hwnd: int, element: ElementNode) -> tuple[bool, str]:
        def _worker() -> tuple[bool, str]:
            fast = self._sta.try_com_l1_click(hwnd, element)
            if fast is not None:
                return fast
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread():
                ctrl = self._find_uia_control_bfs(hwnd, element)
                if ctrl is None:
                    return False, "stale_element_token"
                try:
                    inv = ctrl.GetInvokePattern()
                    if inv is not None:
                        inv.Invoke()
                        return True, "Invoked via UIA InvokePattern (background)"
                except Exception:
                    pass
                try:
                    tog = ctrl.GetTogglePattern()
                    if tog is not None:
                        tog.Toggle()
                        return True, "Toggled via UIA TogglePattern (background)"
                except Exception:
                    pass
                try:
                    sel = ctrl.GetSelectionItemPattern()
                    if sel is not None:
                        sel.Select()
                        return True, "Selected via UIA SelectionItemPattern (background)"
                except Exception:
                    pass
                try:
                    exp = ctrl.GetExpandCollapsePattern()
                    if exp is not None:
                        if exp.ExpandCollapseState == 0:
                            exp.Expand()
                        else:
                            exp.Collapse()
                        return True, "Toggled via UIA ExpandCollapsePattern (background)"
                except Exception:
                    pass
                return False, "background_unavailable"

        try:
            return self._sta.run(_worker, timeout=2.5)
        except Exception as exc:
            return False, f"background_error: {exc}"

    def click(
        self,
        window: WindowInfo | None,
        element: ElementNode | None,
        point: tuple[int, int] | None,
        button: str = "left",
        clicks: int = 1,
        delivery: str = "auto",
        restore_focus: bool = True,
    ) -> ActionResult:
        action_name = "double_click" if clicks == 2 else ("right_click" if button == "right" else "click")

        if (
            delivery in {"auto", "background"}
            and element is not None
            and window is not None
            and button == "left"
            and clicks == 1
        ):
            prev_hwnd_l1 = win32gui.GetForegroundWindow()
            ok, note = self._try_l1_click(window.handle, element)
            if ok:
                # Some Win32/WinForms controls internally call .Focus() during InvokePattern.Invoke();
                # if restore_focus=True and foreground shifted away from user's active window, restore it.
                if restore_focus and prev_hwnd_l1 and win32gui.GetForegroundWindow() != prev_hwnd_l1:
                    self._restore_focus(prev_hwnd_l1, window.handle)
                return ActionResult(
                    ok=True,
                    action=action_name,
                    delivery_used="background",
                    message=note,
                    details={"target": element.ref, "control": element.name},
                )
            if note == "stale_element_token":
                return ActionResult(
                    ok=False,
                    action=action_name,
                    error_code="stale_element_token",
                    message="Element token is no longer present in the live UIA tree. Call desktop_observe to refresh.",
                )
            if delivery == "background":
                return ActionResult(
                    ok=False,
                    action=action_name,
                    error_code="background_unavailable",
                    message=f"Element '{element.ref}' has no background click pattern ({note}). Retry with delivery='auto' or delivery='foreground'.",
                )

        target_pt = point or (element.rect.center if element else None)
        if target_pt is None:
            return ActionResult(ok=False, action=action_name, error_code="missing_target", message="Provide target ref or {x, y} coordinates.")

        if delivery == "postmessage" and window is not None:
            ok_pm, note_pm = self._try_l2_postmessage_click(window.handle, target_pt, button=button, clicks=clicks)
            if ok_pm:
                return ActionResult(
                    ok=True,
                    action=action_name,
                    delivery_used="postmessage",
                    message=note_pm,
                    details={"point": list(target_pt), "target": element.ref if element else None},
                )
            return ActionResult(ok=False, action=action_name, error_code="postmessage_unavailable", message=note_pm)

        _wait_for_user_idle()
        saved_cursor = _save_cursor_pos() if restore_focus else None
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            ok_focus, tier, prev_hwnd = self._bring_to_front(window.handle)
            if not ok_focus:
                return ActionResult(
                    ok=False,
                    action=action_name,
                    error_code="foreground_unavailable",
                    message=f"Could not bring window '{window.title}' to foreground (possible UIPI elevation mismatch).",
                )

        try:
            self._send_mouse_click(target_pt[0], target_pt[1], button=button, clicks=clicks)
        finally:
            if restore_focus:
                if window is not None:
                    time.sleep(0.02)
                    self._restore_focus(prev_hwnd, window.handle)
                _restore_cursor_pos(saved_cursor)

        return ActionResult(
            ok=True,
            action=action_name,
            delivery_used=tier,
            message=f"Clicked physical pixel {target_pt} ({button} x{clicks}).",
            details={"point": list(target_pt), "target": element.ref if element else None, "cursor_restored": saved_cursor is not None},
        )

    def move_mouse(self, x: int, y: int) -> ActionResult:
        ax, ay = _to_abs_coords(x, y)
        _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))])
        return ActionResult(ok=True, action="move", delivery_used="foreground", message=f"Moved cursor to ({x}, {y}).")

    def drag(self, start: tuple[int, int], end: tuple[int, int], duration_ms: int = 250) -> ActionResult:
        steps = max(4, min(30, duration_ms // 15))
        ax0, ay0 = _to_abs_coords(start[0], start[1])
        _send_inputs([
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax0, dy=ay0, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0)),
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax0, dy=ay0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0)),
        ])
        for i in range(1, steps + 1):
            if self.is_emergency_stop_pressed():
                _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=0))])
                return ActionResult(ok=False, action="drag", error_code="emergency_stop", message="Aborted drag: ESC pressed.")
            nx = int(start[0] + (end[0] - start[0]) * i / steps)
            ny = int(start[1] + (end[1] - start[1]) * i / steps)
            ax, ay = _to_abs_coords(nx, ny)
            _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))])
            time.sleep(duration_ms / 1000.0 / steps)
        ax1, ay1 = _to_abs_coords(end[0], end[1])
        _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax1, dy=ay1, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))])
        return ActionResult(ok=True, action="drag", delivery_used="foreground", message=f"Dragged {start} -> {end}.")

    def scroll(
        self,
        window: WindowInfo | None,
        element: ElementNode | None,
        point: tuple[int, int] | None,
        delta: int,
        horizontal: bool = False,
        delivery: str = "auto",
        restore_focus: bool = True,
    ) -> ActionResult:
        if delivery in {"auto", "background"} and window is not None and element is not None:
            def _scroll_l1() -> bool:
                fast = self._sta.try_com_scroll(window.handle, element, delta, horizontal)
                if fast is not None:
                    return fast
                import uiautomation as auto

                with auto.UIAutomationInitializerInThread():
                    ctrl = self._find_uia_control_bfs(window.handle, element)
                    if ctrl is None:
                        return False
                    sp = ctrl.GetScrollPattern()
                    if sp is None:
                        return False
                    amt = 1 if delta > 0 else 4
                    if horizontal:
                        sp.Scroll(amt, 2)
                    else:
                        sp.Scroll(2, amt)
                    return True

            try:
                if self._sta.run(_scroll_l1, timeout=2.0):
                    return ActionResult(ok=True, action="scroll", delivery_used="background", message=f"Scrolled via UIA ScrollPattern (delta={delta}).")
            except Exception:
                pass
            if delivery == "background":
                return ActionResult(ok=False, action="scroll", error_code="background_unavailable", message="UIA ScrollPattern unavailable.")

        target_pt = point or (element.rect.center if element else (window.rect.center if window else None))
        if delivery == "postmessage" and window is not None and target_pt is not None:
            ok_pm, note_pm = self._try_l2_postmessage_scroll(window.handle, target_pt, delta, horizontal=horizontal)
            if ok_pm:
                return ActionResult(ok=True, action="scroll", delivery_used="postmessage", message=note_pm)
            return ActionResult(ok=False, action="scroll", error_code="postmessage_unavailable", message=note_pm)

        _wait_for_user_idle()
        saved_cursor = _save_cursor_pos() if restore_focus else None
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            if target_pt:
                ax, ay = _to_abs_coords(target_pt[0], target_pt[1])
                _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))])
                time.sleep(0.01)
            wheel_flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
            wheel_data = ctypes.c_uint32(int(delta) * 120).value
            _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=wheel_data, dwFlags=wheel_flag, time=0, dwExtraInfo=0))])
        finally:
            if restore_focus:
                if window is not None:
                    time.sleep(0.02)
                    self._restore_focus(prev_hwnd, window.handle)
                _restore_cursor_pos(saved_cursor)
        return ActionResult(ok=True, action="scroll", delivery_used=tier, message=f"Scrolled {'horizontally' if horizontal else 'vertically'} by {delta} notches.")

    def _readback_value(self, hwnd: int, element: ElementNode) -> str | None:
        def _worker() -> str | None:
            fast = self._sta.try_com_readback(hwnd, element)
            if fast is not None:
                return fast
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread():
                ctrl = self._find_uia_control_bfs(hwnd, element)
                if ctrl is None:
                    return None
                try:
                    vp = ctrl.GetValuePattern()
                    if vp is not None:
                        return vp.Value
                except Exception:
                    pass
                try:
                    tp = ctrl.GetTextPattern()
                    if tp is not None:
                        return tp.DocumentRange.GetText(400)
                except Exception:
                    pass
                return None

        try:
            return self._sta.run(_worker, timeout=2.0)
        except Exception:
            return None

    def type_text(
        self,
        window: WindowInfo | None,
        element: ElementNode | None,
        text: str,
        clear_first: bool = False,
        delivery: str = "auto",
        restore_focus: bool = True,
        verify: bool = True,
    ) -> ActionResult:
        if delivery in {"auto", "background"} and window is not None and element is not None:
            def _l1_set_value() -> tuple[bool, str, str | None]:
                fast = self._sta.try_com_l1_set_value(window.handle, element, text, clear_first)
                if fast is not None:
                    return fast
                import uiautomation as auto

                with auto.UIAutomationInitializerInThread():
                    ctrl = self._find_uia_control_bfs(window.handle, element)
                    if ctrl is None:
                        return False, "stale_element_token", None
                    vp = ctrl.GetValuePattern()
                    if vp is None:
                        return False, "background_unavailable", None
                    try:
                        if getattr(vp, "IsReadOnly", False):
                            return False, "readonly_value_pattern", None
                        existing = "" if clear_first else (vp.Value or "")
                        vp.SetValue(existing + text)
                        readback = vp.Value
                        return True, "Set via UIA ValuePattern (background)", readback
                    except Exception as exc:
                        return False, f"value_pattern_failed: {exc}", None

            try:
                ok, note, readback = self._sta.run(_l1_set_value, timeout=2.5)
            except Exception as exc:
                ok, note, readback = False, str(exc), None

            if ok:
                verified = (readback is not None) and (text in readback)
                if verified or not verify:
                    return ActionResult(
                        ok=True,
                        action="type",
                        delivery_used="background",
                        message=note,
                        details={"verified": verified, "readback_preview": (readback or "")[:120]},
                    )
                if delivery == "background":
                    return ActionResult(
                        ok=False,
                        action="type",
                        error_code="readback_mismatch",
                        message="UIA ValuePattern.SetValue did not persist text; retry with delivery='auto' or 'foreground'.",
                    )
            elif note == "stale_element_token":
                return ActionResult(ok=False, action="type", error_code="stale_element_token", message="Element stale; call desktop_observe first.")
            elif delivery == "background":
                return ActionResult(ok=False, action="type", error_code="background_unavailable", message=f"Background typing unavailable ({note}).")

        if delivery == "postmessage" and window is not None:
            pt_pm = element.rect.center if element is not None else None
            ok_pm, note_pm = self._try_l2_postmessage_type(window.handle, pt_pm, text)
            if ok_pm:
                return ActionResult(ok=True, action="type", delivery_used="postmessage", message=note_pm, details={"chars": len(text)})
            return ActionResult(ok=False, action="type", error_code="postmessage_unavailable", message=note_pm)

        _wait_for_user_idle()
        saved_cursor = _save_cursor_pos() if (restore_focus and element is not None) else None
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            ok_focus, tier, prev_hwnd = self._bring_to_front(window.handle)
            if not ok_focus:
                return ActionResult(
                    ok=False,
                    action="type",
                    error_code="foreground_unavailable",
                    message=f"Could not focus '{window.title}' for typing.",
                )

        try:
            if element is not None:
                cx, cy = element.rect.center
                self._send_mouse_click(cx, cy, button="left", clicks=1)
                time.sleep(0.025)
            if clear_first:
                self._send_vk_combo([0x11, ord("A")])
                time.sleep(0.02)
                self._send_vk_combo([0x08])
                time.sleep(0.02)

            if len(text) > 80 or "\n" in text:
                self._paste_text_preserving_clipboard(text)
                method = "clipboard_paste_preserved"
            else:
                self._send_unicode_text(text)
                method = "sendinput_unicode"

            time.sleep(0.03)
            readback_val = self._readback_value(window.handle, element) if (verify and window and element) else None
        finally:
            if restore_focus:
                if window is not None:
                    time.sleep(0.02)
                    self._restore_focus(prev_hwnd, window.handle)
                _restore_cursor_pos(saved_cursor)

        details: dict[str, Any] = {"input_method": method, "chars": len(text)}
        if readback_val is not None:
            details["verified"] = text in readback_val or text.replace("\r", "") in readback_val.replace("\r", "")
            details["readback_preview"] = readback_val[:120]
        return ActionResult(
            ok=True,
            action="type",
            delivery_used=tier,
            message=f"Typed {len(text)} chars via {method}.",
            details=details,
        )

    def press_key(self, window: WindowInfo | None, key: str, restore_focus: bool = True) -> ActionResult:
        vk = _resolve_vk(key)
        if vk is None:
            return ActionResult(ok=False, action="press_key", error_code="unknown_key", message=f"Unrecognized key: '{key}'")
        _wait_for_user_idle()
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            self._send_vk_combo([vk])
        finally:
            if restore_focus and window is not None:
                time.sleep(0.02)
                self._restore_focus(prev_hwnd, window.handle)
        return ActionResult(ok=True, action="press_key", delivery_used=tier, message=f"Pressed key '{key}'.")

    def hotkey(self, window: WindowInfo | None, keys: list[str], restore_focus: bool = True) -> ActionResult:
        vks: list[int] = []
        for k in keys:
            vk = _resolve_vk(k)
            if vk is None:
                return ActionResult(ok=False, action="hotkey", error_code="unknown_key", message=f"Unrecognized key in hotkey: '{k}'")
            vks.append(vk)
        _wait_for_user_idle()
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            self._send_vk_combo(vks)
        finally:
            if restore_focus and window is not None:
                time.sleep(0.02)
                self._restore_focus(prev_hwnd, window.handle)
        return ActionResult(ok=True, action="hotkey", delivery_used=tier, message=f"Sent hotkey {'+'.join(keys)}.")

    def focus_window(self, window: WindowInfo) -> ActionResult:
        ok, tier, _ = self._bring_to_front(window.handle)
        if not ok:
            return ActionResult(ok=False, action="window_focus", error_code="foreground_unavailable", message=f"Failed to focus '{window.title}'.")
        return ActionResult(ok=True, action="window_focus", delivery_used=tier, message=f"Focused [{window.ref}] '{window.title}'.")

    def set_window_state(self, window: WindowInfo, state: str) -> ActionResult:
        st = state.strip().lower()
        if st == "minimize":
            win32gui.ShowWindow(window.handle, win32con.SW_MINIMIZE)
        elif st == "maximize":
            win32gui.ShowWindow(window.handle, win32con.SW_MAXIMIZE)
        elif st == "restore":
            win32gui.ShowWindow(window.handle, win32con.SW_RESTORE)
        elif st == "close":
            win32gui.PostMessage(window.handle, win32con.WM_CLOSE, 0, 0)
        else:
            return ActionResult(ok=False, action="window_state", error_code="invalid_state", message=f"Unsupported state '{state}'. Use minimize|maximize|restore|close.")
        return ActionResult(ok=True, action="window_state", delivery_used="background", message=f"Sent '{st}' to [{window.ref}] '{window.title}'.")

    def launch_app(self, command: str, args: list[str] | None = None) -> ActionResult:
        try:
            proc = subprocess.Popen([command] + (args or []), shell=False)
            return ActionResult(
                ok=True,
                action="launch_app",
                delivery_used="background",
                message=f"Launched '{command}' (pid={proc.pid}).",
                details={"pid": proc.pid, "command": command},
            )
        except FileNotFoundError:
            # Disallow URI scheme handlers (e.g. ms-msdt:, file:, http:) in ShellExecute fallback when args are given or URI looks unsafe
            if args or "://" in command or command.lower().startswith(("ms-", "shell:")):
                return ActionResult(ok=False, action="launch_app", error_code="launch_failed", message=f"Executable '{command}' not found on PATH.")
            try:
                os.startfile(command)  # type: ignore[attr-defined]
                return ActionResult(ok=True, action="launch_app", delivery_used="background", message=f"Started '{command}' via ShellExecute.")
            except Exception as exc:
                return ActionResult(ok=False, action="launch_app", error_code="launch_failed", message=f"Failed to launch '{command}': {exc}")
        except Exception as exc:
            return ActionResult(ok=False, action="launch_app", error_code="launch_failed", message=f"Failed to launch '{command}': {exc}")
