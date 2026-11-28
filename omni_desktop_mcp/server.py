"""Omni-Desktop-MCP Server: 3 stable tools (desktop_observe, desktop_act, desktop_status)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import time
from typing import Any, Literal

from PIL import Image, ImageDraw
import mcp.types as types
from mcp.server.mcpserver import MCPServer

from omni_desktop_mcp import __version__
from omni_desktop_mcp.backends import create_backend
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, Snapshot, WindowInfo
from omni_desktop_mcp.safety import SafetyGuard
from omni_desktop_mcp.snapshot_store import SnapshotStore


MAX_IMG_WIDTH = 1920
MAX_IMG_HEIGHT = 1080


class OmniDesktopController:
    """Orchestrates observation, snapshot tracking, safety guardrails, and desktop actions."""

    def __init__(self, backend: DesktopBackend | None = None) -> None:
        self.backend = backend or create_backend()
        self.store = SnapshotStore()
        self.guard = SafetyGuard()

    def _assign_ref(self, win: WindowInfo) -> WindowInfo:
        win.ref = self.store.get_or_assign_window_ref(win.handle)
        return win

    @staticmethod
    def _annotate_and_encode_png(
        img: Image.Image,
        origin: Rect,
        elements: list[ElementNode] | None = None,
        ocr_items: list[OcrItem] | None = None,
    ) -> tuple[str, tuple[int, int], float]:
        canvas = img.copy()
        if elements or ocr_items:
            draw = ImageDraw.Draw(canvas)
            for el in (elements or [])[:60]:
                x1 = el.rect.x - origin.x
                y1 = el.rect.y - origin.y
                x2 = el.rect.right - origin.x
                y2 = el.rect.bottom - origin.y
                if x2 > 0 and y2 > 0 and x1 < canvas.width and y1 < canvas.height:
                    draw.rectangle([x1, y1, x2, y2], outline=(24, 144, 255), width=2)
                    tag = el.ref.split(":")[-1]
                    draw.rectangle([x1, max(0, y1 - 14), x1 + len(tag) * 7 + 6, max(14, y1)], fill=(24, 144, 255))
                    draw.text((x1 + 3, max(0, y1 - 13)), tag, fill=(255, 255, 255))
            for item in (ocr_items or [])[:60]:
                x1 = item.rect.x - origin.x
                y1 = item.rect.y - origin.y
                x2 = item.rect.right - origin.x
                y2 = item.rect.bottom - origin.y
                if x2 > 0 and y2 > 0 and x1 < canvas.width and y1 < canvas.height:
                    draw.rectangle([x1, y1, x2, y2], outline=(250, 140, 22), width=2)
                    tag = item.ref.split(":")[-1]
                    draw.rectangle([x1, max(0, y1 - 14), x1 + len(tag) * 7 + 6, max(14, y1)], fill=(250, 140, 22))
                    draw.text((x1 + 3, max(0, y1 - 13)), tag, fill=(255, 255, 255))

        scale = 1.0
        w, h = canvas.size
        if w > MAX_IMG_WIDTH or h > MAX_IMG_HEIGHT:
            scale = min(MAX_IMG_WIDTH / w, MAX_IMG_HEIGHT / h)
            canvas = canvas.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        canvas.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return b64, canvas.size, round(scale, 4)

    def observe(
        self,
        mode: str = "tree",
        window: str | int | None = None,
        diff: bool = False,
        max_elements: int = 120,
        ocr_lang: str = "auto",
        include_image: bool = False,
        annotate: bool = True,
        region: dict[str, int] | None = None,
    ) -> list[types.TextContent | types.ImageContent]:
        mode = mode.strip().lower()
        if mode == "windows":
            wins = [self._assign_ref(w) for w in self.backend.list_windows()]
            lines = [f"=== WINDOWS ({len(wins)} visible, platform={self.backend.platform_name}) ==="]
            for w in wins:
                lines.append(w.to_compact_line())
            return [types.TextContent(type="text", text="\n".join(lines))]

        win = self.backend.resolve_window(window, self.store.resolve_window_ref)
        if win is None:
            return [
                types.TextContent(
                    type="text",
                    text=f"[ERROR(window_not_found)] Could not match window '{window}'. Call desktop_observe(mode='windows') to list available windows.",
                )
            ]
        self._assign_ref(win)

        reg: Rect | None = None
        if region:
            reg = Rect(
                int(region["x"]),
                int(region["y"]),
                int(region["width"]),
                int(region["height"]),
            )

        elements: list[ElementNode] = []
        ocr_items: list[OcrItem] = []
        truncated = False
        note_parts: list[str] = []
        captured_img: Image.Image | None = None
        captured_origin: Rect = win.rect

        if mode in {"tree", "hybrid"}:
            elements, truncated, note = self.backend.inspect_ui_tree(win, max_elements=max_elements)
            if note:
                note_parts.append(note)
            # Automatic OCR fallback if UIA tree yielded 0 interactive controls on custom-drawn apps
            if mode == "tree" and len(elements) == 0:
                note_parts.append("UIA returned 0 interactive controls; auto-running WinRT OCR fallback.")
                mode_effective = "hybrid"
            else:
                mode_effective = mode
        else:
            mode_effective = mode

        if mode_effective in {"ocr", "hybrid", "screenshot"} or include_image:
            captured_img, captured_origin = self.backend.capture_image(window=win, region=reg)
            if mode_effective in {"ocr", "hybrid"}:
                try:
                    ocr_items = self.backend.run_ocr(captured_img, captured_origin, win.ref, lang=ocr_lang)
                except Exception as exc:
                    note_parts.append(f"OCR unavailable: {exc}")

        snap_id = self.store.new_snapshot_id()
        snap = Snapshot(
            snapshot_id=snap_id,
            created_at=time.monotonic(),
            window=win,
            mode=mode_effective,
            elements={e.ref: e for e in elements},
            ocr_items={o.ref: o for o in ocr_items},
            truncated=truncated,
            dpi_scale=win.dpi_scale,
            screen_size=self.backend.get_screen_size(),
            note="; ".join(note_parts),
        )
        diff_report = self.store.save(snap)
        changed = True if diff_report is None else diff_report.has_changes
        self.guard.notify_observation(snap_id, changed=changed)

        lines = [
            f"<<<DESKTOP_SNAPSHOT id={snap_id} mode={mode_effective} dpi={win.dpi_scale} screen={snap.screen_size[0]}x{snap.screen_size[1]}>>>",
            f"WINDOW: {win.to_compact_line()}",
        ]
        if snap.note:
            lines.append(f"NOTE: {snap.note}")

        if mode_effective in {"tree", "hybrid"}:
            if diff and diff_report is not None:
                lines.append(f"--- UI_TREE_DIFF (total={len(elements)}, truncated={truncated}) ---")
                lines.extend(diff_report.format_lines())
            else:
                lines.append(f"--- UI_TREE ({len(elements)} elements, truncated={truncated}) ---")
                for el in elements:
                    lines.append(el.to_compact_line())

        if mode_effective in {"ocr", "hybrid"}:
            lines.append(f"--- OCR_TEXT ({len(ocr_items)} lines, physical screen coords) ---")
            for item in ocr_items[:120]:
                lines.append(item.to_compact_line())

        out: list[types.TextContent | types.ImageContent] = []
        if (mode_effective == "screenshot" or include_image) and captured_img is not None:
            b64, img_size, scale = self._annotate_and_encode_png(
                captured_img,
                captured_origin,
                elements=elements if annotate else None,
                ocr_items=ocr_items if annotate else None,
            )
            lines.append(
                f"IMAGE: {img_size[0]}x{img_size[1]} PNG (origin={captured_origin.to_compact()}, scale={scale}, coords_are_physical_screen_pixels)"
            )
            lines.append("<<<END_DESKTOP_SNAPSHOT>>>")
            out.append(types.TextContent(type="text", text="\n".join(lines)))
            out.append(types.ImageContent(type="image", data=b64, mime_type="image/png"))
            return out

        lines.append("<<<END_DESKTOP_SNAPSHOT>>>")
        return [types.TextContent(type="text", text="\n".join(lines))]

    def _resolve_target_for_action(
        self,
        target: str | dict[str, int] | None,
        window: str | int | None,
        snapshot_id: str | None,
    ) -> tuple[WindowInfo | None, ElementNode | None, tuple[int, int] | None, str | None, str | None]:
        """Returns (window, element, point, resolved_snapshot_id, error_msg)."""
        if isinstance(target, dict):
            x, y = int(target["x"]), int(target["y"])
            win = self.backend.resolve_window(window, self.store.resolve_window_ref) if window is not None else None
            if win:
                self._assign_ref(win)
            return win, None, (x, y), snapshot_id, None

        if isinstance(target, str) and target.strip():
            snap, obj, err = self.store.resolve_target(target.strip(), snapshot_id=snapshot_id)
            if err:
                return None, None, None, None, err
            assert snap is not None and obj is not None
            if isinstance(obj, ElementNode):
                return snap.window, obj, obj.rect.center, snap.snapshot_id, None
            if isinstance(obj, OcrItem):
                return snap.window, None, obj.rect.center, snap.snapshot_id, None

        win = self.backend.resolve_window(window, self.store.resolve_window_ref) if window is not None else self.backend.get_foreground_window()
        if win:
            self._assign_ref(win)
        return win, None, None, snapshot_id, None

    def act(
        self,
        action: str,
        target: str | dict[str, int] | None = None,
        window: str | int | None = None,
        snapshot_id: str | None = None,
        delivery: str = "auto",
        restore_focus: bool = True,
        text: str | None = None,
        clear_first: bool = False,
        keys: list[str] | None = None,
        key: str | None = None,
        delta: int = -3,
        horizontal: bool = False,
        to: dict[str, int] | None = None,
        duration_ms: int = 250,
        state: str | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        query: str | None = None,
        timeout_sec: float = 10.0,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
    ) -> ActionResult:
        act_name = action.strip().lower()

        if self.backend.is_emergency_stop_pressed():
            return ActionResult(
                ok=False,
                action=act_name,
                error_code="emergency_stop",
                message="Aborted: ESC emergency stop key is currently pressed.",
            )

        # Batch execution
        if act_name == "batch":
            if not steps:
                return ActionResult(ok=False, action="batch", error_code="invalid_args", message="Provide non-empty 'steps' list.")
            logs: list[str] = []
            for idx, step in enumerate(steps):
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(
                        ok=False,
                        action="batch",
                        error_code="emergency_stop",
                        message=f"Batch aborted at step {idx}: ESC pressed.",
                        details={"completed_steps": idx, "logs": logs},
                    )
                res = self.act(**step)
                logs.append(f"step[{idx}] {step.get('action')}: {'OK' if res.ok else res.error_code} ({res.delivery_used})")
                if not res.ok:
                    return ActionResult(
                        ok=False,
                        action="batch",
                        delivery_used=res.delivery_used,
                        error_code=res.error_code or "batch_step_failed",
                        message=f"Batch stopped at step {idx}: {res.message}",
                        details={"completed_steps": idx, "logs": logs},
                    )
            return ActionResult(
                ok=True,
                action="batch",
                delivery_used="mixed",
                message=f"Completed all {len(steps)} steps.",
                details={"logs": logs},
            )

        # Launch app
        if act_name == "launch_app":
            if not command:
                return ActionResult(ok=False, action="launch_app", error_code="invalid_args", message="Missing 'command' for launch_app.")
            return self.backend.launch_app(command, args=args)

        # Wait for window/element/OCR text
        if act_name == "wait_for":
            needle = (query or text or "").strip()
            if not needle:
                return ActionResult(ok=False, action="wait_for", error_code="invalid_args", message="Provide 'query' (window title, control name, or OCR text) for wait_for.")
            deadline = time.monotonic() + max(0.5, min(60.0, timeout_sec))
            needle_compact = "".join(needle.lower().split())
            while time.monotonic() < deadline:
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(ok=False, action="wait_for", error_code="emergency_stop", message="Aborted wait_for: ESC pressed.")
                # Check window titles first
                for w in self.backend.list_windows():
                    if needle.lower() in w.title.lower() or needle.lower() in w.process_name.lower():
                        self._assign_ref(w)
                        return ActionResult(ok=True, action="wait_for", delivery_used="background", message=f"Matched window {w.to_compact_line()}")
                # Check UIA elements in target window
                win = self.backend.resolve_window(window, self.store.resolve_window_ref)
                if win:
                    self._assign_ref(win)
                    els, _, _ = self.backend.inspect_ui_tree(win, max_elements=100, timeout_sec=1.5)
                    for el in els:
                        hay = f"{el.name} {el.value}".lower()
                        if needle.lower() in hay or needle_compact in "".join(hay.split()):
                            return ActionResult(ok=True, action="wait_for", delivery_used="background", message=f"Matched UI element: {el.to_compact_line()}")
                time.sleep(0.4)
            return ActionResult(ok=False, action="wait_for", error_code="timeout", message=f"Timed out after {timeout_sec}s waiting for '{needle}'.")

        # Resolve window/target
        win, el, pt, snap_id, err = self._resolve_target_for_action(target, window, snapshot_id)
        if err:
            return ActionResult(ok=False, action=act_name, error_code=err.split(":", 1)[0], message=err)

        # Repeat suppression check
        target_sig = str(target) if target is not None else (win.ref if win else "screen")
        rep_err = self.guard.check_repeat(act_name, target_sig, delivery, snap_id)
        if rep_err:
            return ActionResult(ok=False, action=act_name, error_code="repeat_suppressed", message=rep_err)

        if act_name in {"click", "double_click", "right_click"}:
            button = "right" if act_name == "right_click" else "left"
            clicks = 2 if act_name == "double_click" else 1
            res = self.backend.click(win, el, pt, button=button, clicks=clicks, delivery=delivery, restore_focus=restore_focus)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            return res

        if act_name == "move":
            if pt is None:
                return ActionResult(ok=False, action="move", error_code="invalid_args", message="Provide target ref or {x,y} for move.")
            return self.backend.move_mouse(pt[0], pt[1])

        if act_name == "drag":
            if pt is None or not to:
                return ActionResult(ok=False, action="drag", error_code="invalid_args", message="Provide start 'target' and destination 'to': {x, y}.")
            return self.backend.drag(pt, (int(to["x"]), int(to["y"])), duration_ms=duration_ms)

        if act_name == "scroll":
            return self.backend.scroll(win, el, pt, delta=delta, horizontal=horizontal, delivery=delivery, restore_focus=restore_focus)

        if act_name == "type":
            if text is None:
                return ActionResult(ok=False, action="type", error_code="invalid_args", message="Provide 'text' for type action.")
            res = self.backend.type_text(win, el, text=text, clear_first=clear_first, delivery=delivery, restore_focus=restore_focus, verify=verify)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            return res

        if act_name == "press_key":
            k = key or (keys[0] if keys else None)
            if not k:
                return ActionResult(ok=False, action="press_key", error_code="invalid_args", message="Provide 'key' for press_key.")
            return self.backend.press_key(win, key=k, restore_focus=restore_focus)

        if act_name == "hotkey":
            if not keys or len(keys) == 0:
                return ActionResult(ok=False, action="hotkey", error_code="invalid_args", message="Provide 'keys' list for hotkey (e.g. ['ctrl', 's']).")
            blk = self.guard.check_hotkey(keys, allow_dangerous=allow_dangerous)
            if blk:
                return ActionResult(ok=False, action="hotkey", error_code="blocked_dangerous_hotkey", message=blk)
            return self.backend.hotkey(win, keys=keys, restore_focus=restore_focus)

        if act_name == "window_focus":
            if win is None:
                return ActionResult(ok=False, action="window_focus", error_code="window_not_found", message="Specify 'window' to focus.")
            return self.backend.focus_window(win)

        if act_name == "window_state":
            if win is None or not state:
                return ActionResult(ok=False, action="window_state", error_code="invalid_args", message="Specify 'window' and 'state' (minimize|maximize|restore|close).")
            if state.strip().lower() == "close":
                blk = self.guard.check_window_close(win.process_name, win.title, allow_dangerous=allow_dangerous)
                if blk:
                    return ActionResult(ok=False, action="window_state", error_code="blocked_protected_window", message=blk)
            res = self.backend.set_window_state(win, state=state)
            if res.ok and state.strip().lower() == "close":
                self.store.invalidate_window(win.handle)
            return res

        return ActionResult(
            ok=False,
            action=act_name,
            error_code="unknown_action",
            message=(
                f"Unknown action '{action}'. Supported: click, double_click, right_click, move, drag, "
                "scroll, type, press_key, hotkey, window_focus, window_state, launch_app, wait_for, batch."
            ),
        )

    def status(self, command: str = "health") -> str:
        cmd = command.strip().lower()
        if cmd == "reset_guard":
            self.guard.reset()
            return json.dumps({"ok": True, "message": "Repeat guard cleared."}, ensure_ascii=False, indent=2)
        if cmd == "clear_snapshots":
            n = self.store.clear()
            return json.dumps({"ok": True, "cleared_snapshots": n}, ensure_ascii=False, indent=2)
        if cmd == "policy":
            return json.dumps(self.guard.describe_policy(), ensure_ascii=False, indent=2)
        payload = {
            "backend": self.backend.health(),
            "snapshots": self.store.summary(),
            "safety": self.guard.describe_policy(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def build_mcp_server() -> MCPServer:
    controller = OmniDesktopController()
    server = MCPServer(
        name="omni-desktop-mcp",
        version=__version__,
        instructions=(
            "Cross-platform desktop automation with 3 stable tools: desktop_observe, desktop_act, desktop_status. "
            "Always observe first (mode='windows' or 'tree' with diff=true on follow-ups). "
            "Prefer background UIA refs ([w1:eN]) before OCR ([w1:oN]) or raw coordinates. "
            "Use mode='ocr' or 'hybrid' for custom-drawn scientific/creative apps (Origin, MolForge, Blender, DaVinci). "
            "If a dedicated API/Skill exists (e.g. Origin COM, MolForge workbench, Visio COM), prefer that over GUI clicks."
        ),
    )

    @server.tool(
        name="desktop_observe",
        description=(
            "Observe desktop state: list visible windows (mode='windows'), inspect compact UIA control tree "
            "(mode='tree', supports incremental diff=true), run native WinRT Chinese+English OCR (mode='ocr'), "
            "combine UIA+OCR (mode='hybrid'), or capture an annotated screenshot (mode='screenshot' or include_image=true)."
        ),
    )
    def desktop_observe(
        mode: Literal["windows", "tree", "ocr", "screenshot", "hybrid"] = "tree",
        window: str | int | None = None,
        diff: bool = False,
        max_elements: int = 120,
        ocr_lang: Literal["auto", "zh-Hans-CN", "en-US"] = "auto",
        include_image: bool = False,
        annotate: bool = True,
        region: dict[str, int] | None = None,
    ) -> list[types.TextContent | types.ImageContent]:
        return controller.observe(
            mode=mode,
            window=window,
            diff=diff,
            max_elements=max_elements,
            ocr_lang=ocr_lang,
            include_image=include_image,
            annotate=annotate,
            region=region,
        )

    @server.tool(
        name="desktop_act",
        description=(
            "Perform a desktop action using 3-tier smart hybrid delivery (L1 background UIA -> L2 foreground -> "
            "L3 foreground-lock bypass with focus restore). Actions: click, double_click, right_click, move, drag, "
            "scroll, type, press_key, hotkey, window_focus, window_state, launch_app, wait_for, batch."
        ),
    )
    def desktop_act(
        action: Literal[
            "click",
            "double_click",
            "right_click",
            "move",
            "drag",
            "scroll",
            "type",
            "press_key",
            "hotkey",
            "window_focus",
            "window_state",
            "launch_app",
            "wait_for",
            "batch",
        ],
        target: str | dict[str, int] | None = None,
        window: str | int | None = None,
        snapshot_id: str | None = None,
        delivery: Literal["auto", "background", "foreground"] = "auto",
        restore_focus: bool = True,
        text: str | None = None,
        clear_first: bool = False,
        keys: list[str] | None = None,
        key: str | None = None,
        delta: int = -3,
        horizontal: bool = False,
        to: dict[str, int] | None = None,
        duration_ms: int = 250,
        state: Literal["minimize", "maximize", "restore", "close"] | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        query: str | None = None,
        timeout_sec: float = 10.0,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
    ) -> str:
        res = controller.act(
            action=action,
            target=target,
            window=window,
            snapshot_id=snapshot_id,
            delivery=delivery,
            restore_focus=restore_focus,
            text=text,
            clear_first=clear_first,
            keys=keys,
            key=key,
            delta=delta,
            horizontal=horizontal,
            to=to,
            duration_ms=duration_ms,
            state=state,
            command=command,
            args=args,
            query=query,
            timeout_sec=timeout_sec,
            steps=steps,
            verify=verify,
            allow_dangerous=allow_dangerous,
        )
        return res.to_text()

    @server.tool(
        name="desktop_status",
        description="Inspect Omni-Desktop-MCP health, DPI/OCR capabilities, active snapshots, safety policy, or reset guards.",
    )
    def desktop_status(
        command: Literal["health", "policy", "reset_guard", "clear_snapshots"] = "health",
    ) -> str:
        return controller.status(command=command)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Omni-Desktop-MCP cross-platform desktop control server")
    parser.add_argument("--http", action="store_true", help="Serve over Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port (default: 8765)")
    args = parser.parse_args()

    srv = build_mcp_server()
    if args.http:
        srv.run(transport="streamable-http", host=args.host, port=args.port, streamable_http_path="/mcp")
    else:
        srv.run(transport="stdio")


if __name__ == "__main__":
    main()
