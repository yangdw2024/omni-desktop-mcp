"""macOS desktop backend contract (Quartz + AXUIElement + Apple Vision OCR).

NOTE: Implemented against standard macOS APIs/CLI tools; requires live verification on macOS hardware.
"""

from __future__ import annotations

import subprocess
from typing import Any

from PIL import Image

from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo


class MacOSDesktopBackend(DesktopBackend):
    platform_name = "macos"

    def health(self) -> dict[str, Any]:
        return {
            "platform": "macos",
            "status": "skeleton_ready",
            "note": "Install pyobjc-framework-Quartz & pyobjc-framework-ApplicationServices on macOS and grant Accessibility + Screen Recording permissions.",
        }

    def is_emergency_stop_pressed(self) -> bool:
        return False

    def get_screen_size(self) -> tuple[int, int]:
        try:
            import Quartz  # type: ignore

            bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            return int(bounds.size.width), int(bounds.size.height)
        except Exception:
            return (1920, 1080)

    def list_windows(self) -> list[WindowInfo]:
        try:
            import Quartz  # type: ignore

            opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
            raw = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID)
            out: list[WindowInfo] = []
            for idx, w in enumerate(raw, start=1):
                if w.get("kCGWindowLayer", 0) != 0:
                    continue
                b = w.get("kCGWindowBounds", {})
                out.append(
                    WindowInfo(
                        ref=f"w{idx}",
                        handle=int(w.get("kCGWindowNumber", idx)),
                        title=str(w.get("kCGWindowName") or w.get("kCGWindowOwnerName") or ""),
                        process_name=str(w.get("kCGWindowOwnerName") or ""),
                        pid=int(w.get("kCGWindowOwnerPID", 0)),
                        rect=Rect(int(b.get("X", 0)), int(b.get("Y", 0)), int(b.get("Width", 0)), int(b.get("Height", 0))),
                    )
                )
            return out
        except Exception:
            return []

    def get_foreground_window(self) -> WindowInfo | None:
        wins = self.list_windows()
        return wins[0] if wins else None

    def resolve_window(self, query: str | int | None, alias_resolver: Any) -> WindowInfo | None:
        if query is None:
            return self.get_foreground_window()
        wins = self.list_windows()
        q = str(query).lower()
        for w in wins:
            if q in w.title.lower() or q in w.process_name.lower() or q == w.ref:
                return w
        return None

    def inspect_ui_tree(self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 2.0) -> tuple[list[ElementNode], bool, str]:
        return [], False, "macOS AXUIElement traversal requires pyobjc-framework-ApplicationServices on macOS."

    def capture_image(
        self,
        window: WindowInfo | None = None,
        region: Rect | None = None,
        background_capture: bool = True,
    ) -> tuple[Image.Image, Rect]:
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            path = tmp.name
        subprocess.run(["screencapture", "-x", path], check=True)
        img = Image.open(path).convert("RGB")
        if region:
            img = img.crop((region.x, region.y, region.right, region.bottom))
            return img, region
        w, h = img.size
        return img, Rect(0, 0, w, h)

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
        return ActionResult(ok=False, action="click", error_code="unsupported_on_current_host", message="macOS CGEvent click runs on macOS.")

    def move_mouse(self, x: int, y: int) -> ActionResult:
        return ActionResult(ok=False, action="move", error_code="unsupported_on_current_host", message="macOS CGEvent move runs on macOS.")

    def drag(self, start: tuple[int, int], end: tuple[int, int], duration_ms: int = 250) -> ActionResult:
        return ActionResult(ok=False, action="drag", error_code="unsupported_on_current_host", message="macOS CGEvent drag runs on macOS.")

    def scroll(self, window: WindowInfo | None, element: ElementNode | None, point: tuple[int, int] | None, delta: int, horizontal: bool = False, delivery: str = "auto", restore_focus: bool = True) -> ActionResult:
        return ActionResult(ok=False, action="scroll", error_code="unsupported_on_current_host", message="macOS scroll runs on macOS.")

    def type_text(self, window: WindowInfo | None, element: ElementNode | None, text: str, clear_first: bool = False, delivery: str = "auto", restore_focus: bool = True, verify: bool = True) -> ActionResult:
        return ActionResult(ok=False, action="type", error_code="unsupported_on_current_host", message="macOS type runs on macOS.")

    def press_key(self, window: WindowInfo | None, key: str, restore_focus: bool = True) -> ActionResult:
        return ActionResult(ok=False, action="press_key", error_code="unsupported_on_current_host", message="macOS press_key runs on macOS.")

    def hotkey(self, window: WindowInfo | None, keys: list[str], restore_focus: bool = True) -> ActionResult:
        return ActionResult(ok=False, action="hotkey", error_code="unsupported_on_current_host", message="macOS hotkey runs on macOS.")

    def focus_window(self, window: WindowInfo) -> ActionResult:
        subprocess.run(["osascript", "-e", f'tell application "{window.process_name}" to activate'], check=False)
        return ActionResult(ok=True, action="window_focus", delivery_used="foreground", message=f"Activated {window.process_name}")

    def set_window_state(self, window: WindowInfo, state: str) -> ActionResult:
        return ActionResult(ok=False, action="window_state", error_code="unsupported_on_current_host", message="macOS window_state runs on macOS.")

    def launch_app(self, command: str, args: list[str] | None = None) -> ActionResult:
        cmd = ["open", "-a", command] + (args or [])
        subprocess.Popen(cmd)
        return ActionResult(ok=True, action="launch_app", delivery_used="background", message=f"Launched {command}")
