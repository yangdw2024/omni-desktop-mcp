"""Core data models for Omni-Desktop-MCP."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    def to_compact(self) -> str:
        return f"({self.x},{self.y},{self.width},{self.height})"

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass
class WindowInfo:
    ref: str  # e.g. "w1"
    handle: int
    title: str
    process_name: str
    pid: int
    rect: Rect
    is_foreground: bool = False
    is_minimized: bool = False
    is_maximized: bool = False
    is_visible: bool = True
    dpi_scale: float = 1.0
    unresponsive: bool = False

    def to_compact_line(self) -> str:
        flags: list[str] = []
        if self.is_foreground:
            flags.append("ACTIVE")
        if self.is_minimized:
            flags.append("MIN")
        if self.is_maximized:
            flags.append("MAX")
        if self.unresponsive:
            flags.append("UNRESPONSIVE")
        flag_str = f" [{','.join(flags)}]" if flags else ""
        title_clean = self.title.replace("\n", " ").strip()
        prefix = f"[{self.ref}] " if self.ref else ""
        return (
            f"{prefix}hwnd={self.handle} pid={self.pid} "
            f"proc={self.process_name} rect={self.rect.to_compact()}{flag_str} "
            f'"{title_clean}"'
        )


@dataclass
class ElementNode:
    ref: str  # e.g. "w1:e1"
    control_type: str
    name: str
    rect: Rect
    value: str = ""
    automation_id: str = ""
    class_name: str = ""
    enabled: bool = True
    focused: bool = False
    toggle_state: str | None = None  # "on" | "off" | "indeterminate"
    selected: bool | None = None
    patterns: list[str] = field(default_factory=list)
    runtime_id: tuple[int, ...] | None = None
    depth: int = 0

    def fingerprint(self) -> str:
        return f"{self.control_type}|{self.automation_id}|{self.name}|{self.rect.x // 4},{self.rect.y // 4}"

    def state_signature(self) -> str:
        return (
            f"{self.name}|{self.value}|{self.enabled}|{self.focused}|"
            f"{self.toggle_state}|{self.selected}|{self.rect.to_compact()}"
        )

    def to_compact_line(self) -> str:
        parts = [f"[{self.ref}]", f"<{self.control_type}>"]
        clean_name = self.name.replace("\n", " ").replace("\r", " ").strip()
        if clean_name:
            if len(clean_name) > 80:
                clean_name = clean_name[:77] + "..."
            parts.append(f'"{clean_name}"')
        if self.value:
            clean_val = self.value.replace("\n", "\\n").replace("\r", "")
            if len(clean_val) > 60:
                clean_val = clean_val[:57] + "..."
            parts.append(f'val="{clean_val}"')
        flags: list[str] = []
        if not self.enabled:
            flags.append("disabled")
        if self.focused:
            flags.append("focused")
        if self.toggle_state is not None:
            flags.append(f"toggle={self.toggle_state}")
        if self.selected is True:
            flags.append("selected")
        if flags:
            parts.append(f"[{','.join(flags)}]")
        parts.append(f"rect={self.rect.to_compact()}")
        if self.patterns:
            parts.append(f"patterns=[{','.join(self.patterns)}]")
        return " ".join(parts)


@dataclass
class OcrItem:
    ref: str  # e.g. "w1:o1"
    text: str
    rect: Rect  # always physical screen coordinates

    def to_compact_line(self) -> str:
        clean = self.text.replace("\n", " ").strip()
        return f'[{self.ref}] "{clean}" rect={self.rect.to_compact()}'


@dataclass
class Snapshot:
    snapshot_id: str
    created_at: float
    window: WindowInfo
    mode: str
    elements: dict[str, ElementNode] = field(default_factory=dict)
    ocr_items: dict[str, OcrItem] = field(default_factory=dict)
    truncated: bool = False
    dpi_scale: float = 1.0
    screen_size: tuple[int, int] = (1920, 1080)
    note: str = ""
    capture_origin: Rect | None = None
    grid_cols: int = 8
    grid_rows: int = 6


@dataclass
class ActionResult:
    ok: bool
    action: str
    delivery_used: str = "none"  # "background" | "foreground" | "foreground_bypass" | "none"
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None

    def to_text(self) -> str:
        status = "OK" if self.ok else f"ERROR({self.error_code or 'failed'})"
        lines = [f"[{status}] action={self.action} delivery={self.delivery_used}"]
        if self.message:
            lines.append(self.message)
        for k, v in self.details.items():
            if v is not None and v != "":
                lines.append(f"  {k}: {v}")
        return "\n".join(lines)
