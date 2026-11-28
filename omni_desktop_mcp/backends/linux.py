"""Linux desktop backend contract (X11/xdotool/wmctrl + AT-SPI2).

NOTE: Implemented against standard Linux CLI/X11 APIs; requires live verification on a Linux desktop session.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from PIL import Image

from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo


class LinuxDesktopBackend(DesktopBackend):
    platform_name = "linux"

    def health(self) -> dict[str, Any]:
        return {
            "platform": "linux",
            "status": "skeleton_ready",
            "xdotool": bool(shutil.which("xdotool")),
            "wmctrl": bool(shutil.which("wmctrl")),
            "note": "Requires X11 (xdotool/wmctrl) or Wayland AT-SPI2 environment.",
        }

    def is_emergency_stop_pressed(self) -> bool:
        return False

    def get_screen_size(self) -> tuple[int, int]:
        return (1920, 1080)

    def list_windows(self) -> list[WindowInfo]:
        if not shutil.which("wmctrl"):
            return []
        res = subprocess.run(["wmctrl", "-lpG"], capture_output=True, text=True, check=False)
        wins: list[WindowInfo] = []
        for idx, line in enumerate(res.stdout.splitlines(), start=1):
            parts = line.split(None, 7)
            if len(parts) < 8:
                continue
            hwnd = int(parts[0], 16)
            pid = int(parts[2])
            x, y, w, h = int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])
            title = parts[7]
            wins.append(WindowInfo(ref=f"w{idx}", handle=hwnd, title=title, process_name="", pid=pid, rect=Rect(x, y, w, h)))
        return wins

    def get_foreground_window(self) -> WindowInfo | None:
        wins = self.list_windows()
        return wins[0] if wins else None

    def resolve_window(self, query: str | int | None, alias_resolver: Any) -> WindowInfo | None:
        if query is None:
            return self.get_foreground_window()
        q = str(query).lower()
        for w in self.list_windows():
            if q in w.title.lower() or q == w.ref:
                return w
        return None

    def inspect_ui_tree(self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 2.0) -> tuple[list[ElementNode], bool, str]:
        return [], False, "Linux AT-SPI2 traversal requires pyatspi on a Linux desktop."

    def capture_image(
        self,
        window: WindowInfo | None = None,
        region: Rect | None = None,
        background_capture: bool = True,
    ) -> tuple[Image.Image, Rect]:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        if region:
            img = img.crop((region.x, region.y, region.right, region.bottom))
            return img, region
        return img, Rect(0, 0, img.width, img.height)

    def run_ocr(
        self,
        image: Image.Image,
        origin_rect: Rect,
        window_ref: str,
        lang: str = "auto",
        engine: str = "auto",
    ) -> list[OcrItem]:
        return []

    def click(self, window: WindowInfo | None, element: ElementNode | None, point: tuple[int, int] | None, button: str = "left", clicks: int = 1, delivery: str = "auto", restore_focus: bool = True) -> ActionResult:
        if not point and element:
            point = element.rect.center
        if not point or not shutil.which("xdotool"):
            return ActionResult(ok=False, action="click", error_code="unavailable", message="Requires xdotool and point coordinates.")
        btn = {"left": "1", "middle": "2", "right": "3"}.get(button, "1")
        subprocess.run(["xdotool", "mousemove", str(point[0]), str(point[1]), "click", "--repeat", str(clicks), btn], check=False)
        return ActionResult(ok=True, action="click", delivery_used="foreground", message=f"Clicked {point}")

    def move_mouse(self, x: int, y: int) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(ok=False, action="move", error_code="unavailable", message="xdotool not found.")
        subprocess.run(["xdotool", "mousemove", str(x), str(y)], check=False)
        return ActionResult(ok=True, action="move", delivery_used="foreground")

    def drag(self, start: tuple[int, int], end: tuple[int, int], duration_ms: int = 250) -> ActionResult:
        return ActionResult(ok=False, action="drag", error_code="unsupported_on_current_host", message="Linux drag requires xdotool session.")

    def scroll(self, window: WindowInfo | None, element: ElementNode | None, point: tuple[int, int] | None, delta: int, horizontal: bool = False, delivery: str = "auto", restore_focus: bool = True) -> ActionResult:
        return ActionResult(ok=False, action="scroll", error_code="unsupported_on_current_host", message="Linux scroll requires xdotool session.")

    def type_text(self, window: WindowInfo | None, element: ElementNode | None, text: str, clear_first: bool = False, delivery: str = "auto", restore_focus: bool = True, verify: bool = True) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(ok=False, action="type", error_code="unavailable", message="xdotool not found.")
        subprocess.run(["xdotool", "type", "--delay", "10", text], check=False)
        return ActionResult(ok=True, action="type", delivery_used="foreground")

    def press_key(self, window: WindowInfo | None, key: str, restore_focus: bool = True) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(ok=False, action="press_key", error_code="unavailable", message="xdotool not found.")
        subprocess.run(["xdotool", "key", key], check=False)
        return ActionResult(ok=True, action="press_key", delivery_used="foreground")

    def hotkey(self, window: WindowInfo | None, keys: list[str], restore_focus: bool = True) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(ok=False, action="hotkey", error_code="unavailable", message="xdotool not found.")
        subprocess.run(["xdotool", "key", "+".join(keys)], check=False)
        return ActionResult(ok=True, action="hotkey", delivery_used="foreground")

    def focus_window(self, window: WindowInfo) -> ActionResult:
        if shutil.which("wmctrl"):
            subprocess.run(["wmctrl", "-ia", hex(window.handle)], check=False)
            return ActionResult(ok=True, action="window_focus", delivery_used="foreground")
        return ActionResult(ok=False, action="window_focus", error_code="unavailable", message="wmctrl not found.")

    def set_window_state(self, window: WindowInfo, state: str) -> ActionResult:
        return ActionResult(ok=False, action="window_state", error_code="unsupported_on_current_host", message="Requires wmctrl session.")

    def launch_app(self, command: str, args: list[str] | None = None) -> ActionResult:
        subprocess.Popen([command] + (args or []))
        return ActionResult(ok=True, action="launch_app", delivery_used="background", message=f"Launched {command}")
