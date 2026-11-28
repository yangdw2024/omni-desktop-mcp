"""Windows production desktop backend: Per-Monitor DPI v2, UIA BFS, WinRT OCR, 3-tier delivery."""

from __future__ import annotations

import atexit
import collections
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any

from PIL import Image, ImageGrab

import win32api
import win32clipboard
import win32con
import win32gui
import win32process

from omni_desktop_mcp.backends.base import DesktopBackend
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

INTERACTIVE_CONTROL_TYPES = {
    "ButtonControl",
    "CheckBoxControl",
    "ComboBoxControl",
    "DataItemControl",
    "DocumentControl",
    "EditControl",
    "HyperlinkControl",
    "ListItemControl",
    "MenuItemControl",
    "RadioButtonControl",
    "ScrollBarControl",
    "SliderControl",
    "SpinnerControl",
    "SplitButtonControl",
    "TabItemControl",
    "TreeItemControl",
}

CONTAINER_ONLY_TYPES = {
    "PaneControl",
    "GroupControl",
    "CustomControl",
    "WindowControl",
    "ToolBarControl",
    "MenuBarControl",
    "MenuControl",
    "TabControl",
    "ListControl",
    "TreeControl",
    "TableControl",
    "DataGridControl",
    "HeaderControl",
    "StatusBarControl",
    "TitleBarControl",
}


def _send_inputs(inputs: list[INPUT]) -> int:
    arr = (INPUT * len(inputs))(*inputs)
    return int(_user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def _virtual_desktop_bounds() -> tuple[int, int, int, int]:
    vx = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    vy = _user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
    vw = _user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
    vh = _user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
    if vw <= 0 or vh <= 0:
        vw = _user32.GetSystemMetrics(0)
        vh = _user32.GetSystemMetrics(1)
        vx, vy = 0, 0
    return vx, vy, vw, vh


def _to_abs_coords(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = _virtual_desktop_bounds()
    ax = int(round((x - vx) * 65535 / max(1, vw - 1)))
    ay = int(round((y - vy) * 65535 / max(1, vh - 1)))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def _is_window_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        # DWMWA_CLOAKED = 14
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


class _WinRTOcrClient:
    """Persistent PowerShell WinRT OCR subprocess (~50-150ms after lazy warm-up)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._languages: list[str] = []
        self._script = Path(__file__).with_name("winrt_ocr_worker.ps1")
        atexit.register(self.close)

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self._script),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline().strip()
        if not ready_line:
            raise RuntimeError("WinRT OCR worker exited before reporting ready.")
        info = json.loads(ready_line)
        self._languages = list(info.get("languages") or [])

    def available_languages(self) -> list[str]:
        with self._lock:
            try:
                self._ensure_started()
                return list(self._languages)
            except Exception:
                return []

    def recognize(self, image: Image.Image, lang: str = "auto") -> list[dict[str, Any]]:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp_path = tmp.name
        tmp.close()
        try:
            image.save(tmp_path, format="PNG")
            with self._lock:
                self._ensure_started()
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                req = json.dumps({"path": tmp_path, "lang": lang}, ensure_ascii=False)
                self._proc.stdin.write(req + "\n")
                self._proc.stdin.flush()
                resp_line = self._proc.stdout.readline().strip()
                if not resp_line:
                    self.close()
                    raise RuntimeError("WinRT OCR worker returned empty response.")
                data = json.loads(resp_line)
                if not data.get("ok"):
                    raise RuntimeError(data.get("error") or "WinRT OCR failed")
                return list(data.get("lines") or [])
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write('{"cmd":"quit"}\n')
                    self._proc.stdin.flush()
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None


class WindowsDesktopBackend(DesktopBackend):
    platform_name = "windows"

    def __init__(self) -> None:
        self._ocr = _WinRTOcrClient()
        self._uia_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="omni-uia")
        atexit.register(self._uia_pool.shutdown, False)

    def health(self) -> dict[str, Any]:
        vx, vy, vw, vh = _virtual_desktop_bounds()
        fg = self.get_foreground_window()
        return {
            "platform": "windows",
            "status": "ready",
            "dpi_awareness": "PerMonitorV2",
            "virtual_screen": {"x": vx, "y": vy, "width": vw, "height": vh},
            "foreground_window": fg.to_compact_line() if fg else None,
            "winrt_ocr_languages": self._ocr.available_languages(),
            "delivery_modes": ["auto (L1 background -> L2 foreground -> L3 bypass)", "background", "foreground"],
        }

    def is_emergency_stop_pressed(self) -> bool:
        try:
            # VK_ESCAPE = 0x1B, high bit = currently held down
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
        # Keep foreground first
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
        # 1. Alias like "w1"
        if re.fullmatch(r"w\d+", q, re.IGNORECASE):
            hwnd = alias_resolver(q.lower())
            if hwnd:
                return self._window_info_from_hwnd(hwnd, ref=q.lower(), fg_hwnd=fg_hwnd)
        # 2. Numeric hwnd string
        if q.isdigit():
            return self._window_info_from_hwnd(int(q), fg_hwnd=fg_hwnd)
        # 3. Title / process regex or substring match
        wins = self.list_windows()
        try:
            pat = re.compile(q, re.IGNORECASE)
        except re.error:
            pat = re.compile(re.escape(q), re.IGNORECASE)
        for w in wins:
            if pat.search(w.title) or pat.search(w.process_name):
                return w
        return None

    # --- UIA Inspection (timeout-isolated COM thread) ---
    def inspect_ui_tree(
        self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 2.0
    ) -> tuple[list[ElementNode], bool, str]:
        if window.unresponsive:
            return [], False, "Window reported as unresponsive by Windows; skipped UIA walk."

        future = self._uia_pool.submit(
            self._inspect_ui_tree_worker, window.handle, window.ref or "w1", max_elements, timeout_sec
        )
        try:
            return future.result(timeout=timeout_sec + 0.5)
        except FuturesTimeout:
            return [], True, f"UIA walk timed out after {timeout_sec:.1f}s; try mode='ocr' or mode='screenshot'."
        except Exception as exc:
            return [], False, f"UIA walk error: {exc}"

    @staticmethod
    def _inspect_ui_tree_worker(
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

            # BFS traversal: avoids deep-subtree starvation (cua #3960)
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

                # Enqueue children
                if depth < 14:
                    try:
                        children = ctrl.GetChildren()
                        for ch in children:
                            queue.append((ch, depth + 1))
                    except Exception:
                        pass

            if queue and len(elements) >= max_elements:
                truncated = True

        return elements, truncated, note

    def _find_uia_control(self, hwnd: int, element: ElementNode, timeout_sec: float = 1.5) -> Any:
        """Locate live UIA control by runtime_id (primary) or automation_id+name+rect (fallback)."""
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

    # --- Capture & OCR ---
    def capture_image(
        self, window: WindowInfo | None = None, region: Rect | None = None
    ) -> tuple[Image.Image, Rect]:
        vx, vy, vw, vh = _virtual_desktop_bounds()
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
    ) -> list[OcrItem]:
        lines = self._ocr.recognize(image, lang=lang)
        items: list[OcrItem] = []
        for idx, line in enumerate(lines, start=1):
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            rx = origin_rect.x + int(line.get("x", 0))
            ry = origin_rect.y + int(line.get("y", 0))
            rw = int(line.get("w", 0))
            rh = int(line.get("h", 0))
            items.append(OcrItem(ref=f"{window_ref}:o{idx}", text=text, rect=Rect(rx, ry, rw, rh)))
        return items

    # --- Focus management (L2 / L3 foreground-lock bypass) ---
    def _bring_to_front(self, hwnd: int) -> tuple[bool, str, int]:
        """Try L2 SetForegroundWindow, then L3 AttachThreadInput bypass. Returns (ok, tier, prev_hwnd)."""
        prev_hwnd = win32gui.GetForegroundWindow()
        if prev_hwnd == hwnd:
            return True, "foreground", prev_hwnd

        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.08)
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.05)
            if win32gui.GetForegroundWindow() == hwnd:
                return True, "foreground", prev_hwnd
        except Exception:
            pass

        # L3: ForegroundLockTimeout bypass via AttachThreadInput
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
            time.sleep(0.06)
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
        time.sleep(0.02)
        for i in range(max(1, clicks)):
            down = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=down_flag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))
            up = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=up_flag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))
            _send_inputs([down, up])
            if i + 1 < clicks:
                time.sleep(0.06)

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

            cls._send_vk_combo([0x11, ord("V")])  # Ctrl+V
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

    # --- Public Action Methods ---
    def _try_l1_click(self, hwnd: int, element: ElementNode) -> tuple[bool, str]:
        def _worker() -> tuple[bool, str]:
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread():
                ctrl = self._find_uia_control(hwnd, element)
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
            return self._uia_pool.submit(_worker).result(timeout=2.5)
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

        # L1: Background UIA pattern click (no mouse move, no focus steal)
        if (
            delivery in {"auto", "background"}
            and element is not None
            and window is not None
            and button == "left"
            and clicks == 1
        ):
            ok, note = self._try_l1_click(window.handle, element)
            if ok:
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

        # L2 / L3: Foreground physical click
        target_pt = point or (element.rect.center if element else None)
        if target_pt is None:
            return ActionResult(ok=False, action=action_name, error_code="missing_target", message="Provide target ref or {x, y} coordinates.")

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
            if restore_focus and window is not None:
                time.sleep(0.05)
                self._restore_focus(prev_hwnd, window.handle)

        return ActionResult(
            ok=True,
            action=action_name,
            delivery_used=tier,
            message=f"Clicked physical pixel {target_pt} ({button} x{clicks}).",
            details={"point": list(target_pt), "target": element.ref if element else None},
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
        # L1: Try UIA ScrollPattern
        if delivery in {"auto", "background"} and window is not None and element is not None:
            def _scroll_l1() -> bool:
                import uiautomation as auto

                with auto.UIAutomationInitializerInThread():
                    ctrl = self._find_uia_control(window.handle, element)
                    if ctrl is None:
                        return False
                    sp = ctrl.GetScrollPattern()
                    if sp is None:
                        return False
                    # ScrollAmount: SmallDecrement=1, SmallIncrement=4
                    amt = 1 if delta > 0 else 4
                    if horizontal:
                        sp.Scroll(amt, 2)  # NoAmount=2
                    else:
                        sp.Scroll(2, amt)
                    return True

            try:
                if self._uia_pool.submit(_scroll_l1).result(timeout=2.0):
                    return ActionResult(ok=True, action="scroll", delivery_used="background", message=f"Scrolled via UIA ScrollPattern (delta={delta}).")
            except Exception:
                pass
            if delivery == "background":
                return ActionResult(ok=False, action="scroll", error_code="background_unavailable", message="UIA ScrollPattern unavailable.")

        target_pt = point or (element.rect.center if element else (window.rect.center if window else None))
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            if target_pt:
                ax, ay = _to_abs_coords(target_pt[0], target_pt[1])
                _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=0))])
                time.sleep(0.02)
            wheel_flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
            wheel_data = ctypes.c_uint32(int(delta) * 120).value
            _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=wheel_data, dwFlags=wheel_flag, time=0, dwExtraInfo=0))])
        finally:
            if restore_focus and window is not None:
                time.sleep(0.04)
                self._restore_focus(prev_hwnd, window.handle)
        return ActionResult(ok=True, action="scroll", delivery_used=tier, message=f"Scrolled {'horizontally' if horizontal else 'vertically'} by {delta} notches.")

    def _readback_value(self, hwnd: int, element: ElementNode) -> str | None:
        def _worker() -> str | None:
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread():
                ctrl = self._find_uia_control(hwnd, element)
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
            return self._uia_pool.submit(_worker).result(timeout=2.0)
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
        # L1: Try UIA ValuePattern.SetValue (works completely in background!)
        if delivery in {"auto", "background"} and window is not None and element is not None:
            def _l1_set_value() -> tuple[bool, str, str | None]:
                import uiautomation as auto

                with auto.UIAutomationInitializerInThread():
                    ctrl = self._find_uia_control(window.handle, element)
                    if ctrl is None:
                        return False, "stale_element_token", None
                    vp = ctrl.GetValuePattern()
                    if vp is None:
                        return False, "background_unavailable", None
                    try:
                        if getattr(vp, "IsReadOnly", False):
                            return False, "readonly_value_pattern", None
                        existing = "" if clear_first else (vp.Value or "")
                        new_val = existing + text
                        vp.SetValue(new_val)
                        readback = vp.Value
                        return True, "Set via UIA ValuePattern (background)", readback
                    except Exception as exc:
                        return False, f"value_pattern_failed: {exc}", None

            try:
                ok, note, readback = self._uia_pool.submit(_l1_set_value).result(timeout=2.5)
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
                # ValuePattern silently ignored text (common on Win11 Notepad RichEditD2DPT): fall through to L2!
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

        # L2 / L3: Foreground Unicode / Clipboard-preserving input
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
                time.sleep(0.05)
            if clear_first:
                self._send_vk_combo([0x11, ord("A")])
                time.sleep(0.03)
                self._send_vk_combo([0x08])
                time.sleep(0.03)

            if len(text) > 80 or "\n" in text:
                self._paste_text_preserving_clipboard(text)
                method = "clipboard_paste_preserved"
            else:
                self._send_unicode_text(text)
                method = "sendinput_unicode"

            time.sleep(0.06)
            readback_val = self._readback_value(window.handle, element) if (verify and window and element) else None
        finally:
            if restore_focus and window is not None:
                time.sleep(0.05)
                self._restore_focus(prev_hwnd, window.handle)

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
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            self._send_vk_combo([vk])
        finally:
            if restore_focus and window is not None:
                time.sleep(0.04)
                self._restore_focus(prev_hwnd, window.handle)
        return ActionResult(ok=True, action="press_key", delivery_used=tier, message=f"Pressed key '{key}'.")

    def hotkey(self, window: WindowInfo | None, keys: list[str], restore_focus: bool = True) -> ActionResult:
        vks: list[int] = []
        for k in keys:
            vk = _resolve_vk(k)
            if vk is None:
                return ActionResult(ok=False, action="hotkey", error_code="unknown_key", message=f"Unrecognized key in hotkey: '{k}'")
            vks.append(vk)
        prev_hwnd = win32gui.GetForegroundWindow()
        tier = "foreground"
        if window is not None:
            _, tier, prev_hwnd = self._bring_to_front(window.handle)
        try:
            self._send_vk_combo(vks)
        finally:
            if restore_focus and window is not None:
                time.sleep(0.05)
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
            # Fallback to os.startfile for registered apps / protocols
            try:
                os.startfile(command)  # type: ignore[attr-defined]
                return ActionResult(ok=True, action="launch_app", delivery_used="background", message=f"Started '{command}' via ShellExecute.")
            except Exception as exc:
                return ActionResult(ok=False, action="launch_app", error_code="launch_failed", message=f"Failed to launch '{command}': {exc}")
        except Exception as exc:
            return ActionResult(ok=False, action="launch_app", error_code="launch_failed", message=f"Failed to launch '{command}': {exc}")
