"""Abstract cross-platform backend contract for Omni-Desktop-MCP."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from PIL import Image

from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, WindowInfo

VALID_CAPTURE_ENGINES: tuple[str, ...] = ("auto", "wgc", "printwindow", "screen")


def normalize_capture_engine(value: str | None) -> str:
    """Validate and normalize capture_engine enum value; raises ValueError if invalid."""
    eng = (value or "auto").strip().lower()
    if eng not in VALID_CAPTURE_ENGINES:
        raise ValueError(
            f"Invalid capture_engine {value!r}; expected one of: {', '.join(VALID_CAPTURE_ENGINES)}"
        )
    return eng


def backend_supports_capture_engine(backend: Any) -> bool:
    """Return True if backend.capture_image accepts a capture_engine keyword argument."""
    import inspect

    fn = getattr(backend, "capture_image", None)
    if fn is None:
        return False
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "capture_engine" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


class DesktopBackend(ABC):
    platform_name: str = "unknown"

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return backend readiness, DPI/screen info, OCR capabilities."""

    @abstractmethod
    def is_emergency_stop_pressed(self) -> bool:
        """Instantaneous check for ESC kill-switch without installing a global mouse hook."""

    @abstractmethod
    def get_screen_size(self) -> tuple[int, int]:
        """Return primary/virtual screen physical pixel dimensions."""

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]:
        """Enumerate visible top-level windows with handles, rects, process names."""

    @abstractmethod
    def get_foreground_window(self) -> WindowInfo | None:
        """Return currently active foreground window."""

    @abstractmethod
    def resolve_window(self, query: str | int | None, alias_resolver: Any) -> WindowInfo | None:
        """Resolve a window by alias (w1), hwnd int, title/process regex, or active window if None."""

    @abstractmethod
    def inspect_ui_tree(
        self, window: WindowInfo, max_elements: int = 120, timeout_sec: float = 2.0
    ) -> tuple[list[ElementNode], bool, str]:
        """Inspect interactive UI controls of a window. Returns (elements, truncated, note)."""

    @abstractmethod
    def capture_image(
        self,
        window: WindowInfo | None = None,
        region: Rect | None = None,
        background_capture: bool = True,
    ) -> tuple[Image.Image, Rect]:
        """Capture PNG-ready PIL image and return (image, screen_physical_origin_rect)."""

    @abstractmethod
    def run_ocr(
        self,
        image: Image.Image,
        origin_rect: Rect,
        window_ref: str,
        lang: str = "auto",
        engine: str = "auto",
    ) -> list[OcrItem]:
        """Run OCR over image and map boxes back into physical screen coordinates."""

    @abstractmethod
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
        """Perform click/double_click/right_click using 3-tier delivery."""

    @abstractmethod
    def move_mouse(self, x: int, y: int) -> ActionResult:
        """Move cursor to physical pixel coordinates."""

    @abstractmethod
    def drag(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        duration_ms: int = 250,
    ) -> ActionResult:
        """Drag from start to end."""

    @abstractmethod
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
        """Scroll at element or point."""

    @abstractmethod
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
        """Input Unicode/Chinese-safe text with optional UIA ValuePattern readback."""

    @abstractmethod
    def press_key(
        self,
        window: WindowInfo | None,
        key: str,
        restore_focus: bool = True,
    ) -> ActionResult:
        """Press a single named key."""

    @abstractmethod
    def hotkey(
        self,
        window: WindowInfo | None,
        keys: list[str],
        restore_focus: bool = True,
    ) -> ActionResult:
        """Press a key combination."""

    @abstractmethod
    def focus_window(self, window: WindowInfo) -> ActionResult:
        """Bring a window to foreground."""

    @abstractmethod
    def set_window_state(self, window: WindowInfo, state: str) -> ActionResult:
        """Minimize, maximize, restore, or close a window."""

    @abstractmethod
    def launch_app(self, command: str, args: list[str] | None = None) -> ActionResult:
        """Launch a desktop application."""
