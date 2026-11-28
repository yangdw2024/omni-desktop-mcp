"""Omni-Desktop-MCP Server: 3 stable tools (desktop_observe, desktop_act, desktop_status)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw
import mcp.types as types
from mcp.server.mcpserver import MCPServer

from omni_desktop_mcp import __version__
from omni_desktop_mcp.backends import create_backend
from omni_desktop_mcp.backends.base import DesktopBackend
from omni_desktop_mcp.macros import MacroRecorder, MacroStore, render_steps
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, Snapshot, WindowInfo
from omni_desktop_mcp.safety import SafetyGuard
from omni_desktop_mcp.snapshot_store import SnapshotStore


MAX_IMG_WIDTH = 1920
MAX_IMG_HEIGHT = 1080


def _compact_norm(s: str) -> str:
    return "".join(s.lower().split())


def _match_score(needle: str, candidate: str) -> int:
    """Return match priority (3=exact, 2=substring/compact, 1=regex, 0=none)."""
    if not candidate:
        return 0
    nl = needle.strip().lower()
    cl = candidate.strip().lower()
    if nl == cl:
        return 3
    nc = _compact_norm(needle)
    cc = _compact_norm(candidate)
    if nc and nc == cc:
        return 3
    if nl in cl or (nc and nc in cc):
        return 2
    try:
        if re.search(needle, candidate, re.IGNORECASE):
            return 1
    except re.error:
        pass
    return 0


class OmniDesktopController:
    """Orchestrates observation, snapshot tracking, semantic find_and_act, macro playbooks, and safety guardrails."""

    def __init__(
        self,
        backend: DesktopBackend | None = None,
        macro_dir: Path | None = None,
    ) -> None:
        self.backend = backend or create_backend()
        self.store = SnapshotStore()
        self.guard = SafetyGuard()
        self.macros = MacroStore(directory=macro_dir)
        self.recorder = MacroRecorder()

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
        ocr_engine: str = "auto",
        include_image: bool = False,
        annotate: bool = True,
        background_capture: bool = True,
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
            if mode == "tree" and len(elements) == 0:
                note_parts.append("UIA returned 0 interactive controls; auto-running OCR fallback.")
                mode_effective = "hybrid"
            else:
                mode_effective = mode
        else:
            mode_effective = mode

        if mode_effective in {"ocr", "hybrid", "screenshot"} or include_image:
            captured_img, captured_origin = self.backend.capture_image(
                window=win, region=reg, background_capture=background_capture
            )
            cap_note = getattr(self.backend, "last_capture_note", "")
            if cap_note:
                note_parts.append(f"capture={cap_note}")
            if mode_effective in {"ocr", "hybrid"}:
                try:
                    ocr_items = self.backend.run_ocr(
                        captured_img, captured_origin, win.ref, lang=ocr_lang, engine=ocr_engine
                    )
                    ocr_meta = getattr(self.backend, "last_ocr_meta", None) or {}
                    if ocr_meta:
                        eng = ocr_meta.get("engine", "unknown")
                        hit = "cached" if ocr_meta.get("cache_hit") else "fresh"
                        note_parts.append(f"ocr={eng}({hit})")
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
        prev_snap = self.store.latest_for_handle(win.handle)
        diff_report = self.store.save(snap)
        ocr_did_change = self.store.ocr_changed(prev_snap, snap) if snap.ocr_items else False
        changed = True if diff_report is None else (diff_report.has_changes or ocr_did_change)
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
    ) -> tuple[WindowInfo | None, ElementNode | None, OcrItem | None, tuple[int, int] | None, str | None, str | None]:
        """Returns (window, element, ocr_item, point, resolved_snapshot_id, error_msg)."""
        if isinstance(target, dict):
            x, y = int(target["x"]), int(target["y"])
            win = self.backend.resolve_window(window, self.store.resolve_window_ref) if window is not None else None
            if win:
                self._assign_ref(win)
            return win, None, None, (x, y), snapshot_id, None

        if isinstance(target, str) and target.strip():
            snap, obj, err = self.store.resolve_target(target.strip(), snapshot_id=snapshot_id)
            if err:
                return None, None, None, None, None, err
            assert snap is not None and obj is not None
            if isinstance(obj, ElementNode):
                return snap.window, obj, None, obj.rect.center, snap.snapshot_id, None
            if isinstance(obj, OcrItem):
                return snap.window, None, obj, obj.rect.center, snap.snapshot_id, None

        win = (
            self.backend.resolve_window(window, self.store.resolve_window_ref)
            if window is not None
            else self.backend.get_foreground_window()
        )
        if win:
            self._assign_ref(win)
        return win, None, None, None, snapshot_id, None

    def _execute_find_and_act(
        self,
        window: str | int | None,
        query: str | None,
        control_type: str | None,
        match_index: int,
        sub_action: str,
        delivery: str,
        restore_focus: bool,
        text: str | None,
        clear_first: bool,
        delta: int,
        horizontal: bool,
        verify: bool,
        ocr_engine: str = "auto",
    ) -> tuple[ActionResult, WindowInfo | None, ElementNode | None, OcrItem | None]:
        needle = (query or "").strip()
        if not needle:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="invalid_args", message="Provide 'query' for find_and_act."),
                None,
                None,
                None,
            )

        win = self.backend.resolve_window(window, self.store.resolve_window_ref)
        if win is None:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="window_not_found", message=f"Could not match window '{window}'."),
                None,
                None,
                None,
            )
        self._assign_ref(win)

        # Reuse recent snapshot (<3s) for this window if available, else fast UIA scan
        snap = self.store.latest_for_handle(win.handle)
        if snap is None or (time.monotonic() - snap.created_at) > 3.0:
            self.observe(mode="tree", window=win.handle)
            snap = self.store.latest_for_handle(win.handle)

        # 1. Search UIA elements
        ct_filter = (control_type or "").strip().lower()
        uia_matches: list[tuple[int, ElementNode]] = []
        if snap is not None:
            for el in snap.elements.values():
                if ct_filter and el.control_type.lower() != ct_filter:
                    continue
                score = max(_match_score(needle, el.name), _match_score(needle, el.automation_id))
                if score > 0:
                    uia_matches.append((score, el))
        uia_matches.sort(key=lambda pair: (-pair[0], pair[1].rect.y, pair[1].rect.x))

        chosen_el: ElementNode | None = None
        chosen_ocr: OcrItem | None = None
        total_matches = 0
        matched_via = ""

        if uia_matches:
            total_matches = len(uia_matches)
            idx = max(0, min(match_index, total_matches - 1))
            chosen_el = uia_matches[idx][1]
            matched_via = "uia"
        else:
            # 2. Fallback to background PrintWindow + OCR
            self.observe(mode="ocr", window=win.handle, ocr_engine=ocr_engine, background_capture=True)
            snap_ocr = self.store.latest_for_handle(win.handle)
            ocr_matches: list[tuple[int, OcrItem]] = []
            if snap_ocr is not None:
                for item in snap_ocr.ocr_items.values():
                    score = _match_score(needle, item.text)
                    if score > 0:
                        ocr_matches.append((score, item))
            ocr_matches.sort(key=lambda pair: (-pair[0], pair[1].rect.y, pair[1].rect.x))
            if ocr_matches:
                total_matches = len(ocr_matches)
                idx = max(0, min(match_index, total_matches - 1))
                chosen_ocr = ocr_matches[idx][1]
                matched_via = "ocr"

        if chosen_el is None and chosen_ocr is None:
            return (
                ActionResult(
                    ok=False,
                    action="find_and_act",
                    error_code="target_not_found",
                    message=f"Could not find UIA element or OCR text matching '{needle}' in [{win.ref}] '{win.title}'.",
                ),
                win,
                None,
                None,
            )

        pt = chosen_el.rect.center if chosen_el is not None else chosen_ocr.rect.center  # type: ignore[union-attr]
        sub = sub_action.strip().lower()

        if sub in {"click", "double_click", "right_click"}:
            button = "right" if sub == "right_click" else "left"
            clicks = 2 if sub == "double_click" else 1
            res = self.backend.click(win, chosen_el, pt, button=button, clicks=clicks, delivery=delivery, restore_focus=restore_focus)
        elif sub == "type":
            if text is None:
                return (
                    ActionResult(ok=False, action="find_and_act", error_code="invalid_args", message="Provide 'text' for find_and_act(sub_action='type')."),
                    win,
                    chosen_el,
                    chosen_ocr,
                )
            res = self.backend.type_text(win, chosen_el, text=text, clear_first=clear_first, delivery=delivery, restore_focus=restore_focus, verify=verify)
        elif sub == "scroll":
            res = self.backend.scroll(win, chosen_el, pt, delta=delta, horizontal=horizontal, delivery=delivery, restore_focus=restore_focus)
        elif sub == "move":
            res = self.backend.move_mouse(pt[0], pt[1])
        else:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="invalid_args", message=f"Unsupported sub_action '{sub_action}'."),
                win,
                chosen_el,
                chosen_ocr,
            )

        res.details["matched_via"] = matched_via
        res.details["matched_ref"] = chosen_el.ref if chosen_el is not None else chosen_ocr.ref  # type: ignore[union-attr]
        res.details["matched_label"] = chosen_el.name if chosen_el is not None else chosen_ocr.text  # type: ignore[union-attr]
        if total_matches > 1:
            res.details["total_matches"] = total_matches
            res.details["match_index_used"] = max(0, min(match_index, total_matches - 1))
        return res, win, chosen_el, chosen_ocr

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
        control_type: str | None = None,
        match_index: int = 0,
        sub_action: str = "click",
        timeout_sec: float = 10.0,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
        macro_name: str | None = None,
        macro_description: str = "",
        macro_params: list[str] | None = None,
        vars: dict[str, Any] | None = None,
        dry_run: bool = False,
        ocr_engine: str = "auto",
    ) -> ActionResult:
        act_name = action.strip().lower()

        if self.backend.is_emergency_stop_pressed():
            return ActionResult(
                ok=False,
                action=act_name,
                error_code="emergency_stop",
                message="Aborted: ESC emergency stop key is currently pressed.",
            )

        # --- Macro management actions ---
        if act_name == "macro_record_start":
            self.recorder.start()
            return ActionResult(
                ok=True,
                action="macro_record_start",
                delivery_used="none",
                message="Macro recording started. Subsequent successful actions will be generalized and recorded until macro_record_stop.",
            )

        if act_name == "macro_record_stop":
            recorded = self.recorder.stop()
            if not recorded:
                return ActionResult(
                    ok=False,
                    action="macro_record_stop",
                    error_code="empty_recording",
                    message="Recording stopped, but 0 actions were recorded.",
                )
            if macro_name:
                try:
                    doc = self.macros.save(
                        name=macro_name,
                        steps=recorded,
                        description=macro_description,
                        params=macro_params,
                    )
                except ValueError as exc:
                    return ActionResult(ok=False, action="macro_record_stop", error_code="invalid_args", message=str(exc))
                return ActionResult(
                    ok=True,
                    action="macro_record_stop",
                    delivery_used="none",
                    message=f"Saved macro '{doc['name']}' with {len(recorded)} steps.",
                    details={"macro": doc["name"], "params": doc["params"], "steps": json.dumps(recorded, ensure_ascii=False)},
                )
            return ActionResult(
                ok=True,
                action="macro_record_stop",
                delivery_used="none",
                message=f"Recording stopped ({len(recorded)} steps captured; pass macro_name to save).",
                details={"steps": json.dumps(recorded, ensure_ascii=False)},
            )

        if act_name == "macro_save":
            if not macro_name or not steps:
                return ActionResult(
                    ok=False,
                    action="macro_save",
                    error_code="invalid_args",
                    message="Provide 'macro_name' and non-empty 'steps' list for macro_save.",
                )
            try:
                doc = self.macros.save(
                    name=macro_name,
                    steps=steps,
                    description=macro_description,
                    params=macro_params,
                )
            except ValueError as exc:
                return ActionResult(ok=False, action="macro_save", error_code="invalid_args", message=str(exc))
            return ActionResult(
                ok=True,
                action="macro_save",
                delivery_used="none",
                message=f"Saved macro '{doc['name']}' ({len(doc['steps'])} steps).",
                details={"macro": doc["name"], "params": doc["params"], "path": str(self.macros.directory / f"{doc['name']}.json")},
            )

        if act_name == "macro_delete":
            if not macro_name:
                return ActionResult(ok=False, action="macro_delete", error_code="invalid_args", message="Provide 'macro_name' for macro_delete.")
            try:
                deleted = self.macros.delete(macro_name)
            except ValueError as exc:
                return ActionResult(ok=False, action="macro_delete", error_code="invalid_args", message=str(exc))
            if not deleted:
                return ActionResult(ok=False, action="macro_delete", error_code="macro_not_found", message=f"Macro '{macro_name}' not found.")
            return ActionResult(ok=True, action="macro_delete", delivery_used="none", message=f"Deleted macro '{macro_name}'.")

        if act_name == "macro_run":
            if not macro_name:
                return ActionResult(ok=False, action="macro_run", error_code="invalid_args", message="Provide 'macro_name' for macro_run.")
            try:
                doc = self.macros.load(macro_name)
                rendered = render_steps(doc.get("steps", []), variables=vars, required_params=doc.get("params", []))
            except (FileNotFoundError, ValueError) as exc:
                code = str(exc).split(":", 1)[0] if ":" in str(exc) else "macro_error"
                return ActionResult(ok=False, action="macro_run", error_code=code, message=str(exc))

            if dry_run:
                return ActionResult(
                    ok=True,
                    action="macro_run",
                    delivery_used="none",
                    message=f"[DRY-RUN] Macro '{macro_name}' expanded to {len(rendered)} steps (nothing executed).",
                    details={"rendered_steps": json.dumps(rendered, ensure_ascii=False)},
                )

            logs: list[str] = []
            for idx, step in enumerate(rendered):
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(
                        ok=False,
                        action="macro_run",
                        error_code="emergency_stop",
                        message=f"Macro '{macro_name}' aborted at step {idx}: ESC pressed.",
                        details={"completed_steps": idx, "logs": logs},
                    )
                step_kwargs = dict(step)
                step_kwargs.setdefault("allow_dangerous", allow_dangerous)
                step_kwargs.setdefault("ocr_engine", ocr_engine)
                step_res = self.act(**step_kwargs)
                logs.append(f"step[{idx}] {step.get('action')}: {'OK' if step_res.ok else step_res.error_code} ({step_res.delivery_used})")
                if not step_res.ok:
                    return ActionResult(
                        ok=False,
                        action="macro_run",
                        delivery_used=step_res.delivery_used,
                        error_code=step_res.error_code or "macro_step_failed",
                        message=f"Macro '{macro_name}' stopped at step {idx}: {step_res.message}",
                        details={"completed_steps": idx, "logs": logs},
                    )
            return ActionResult(
                ok=True,
                action="macro_run",
                delivery_used="mixed",
                message=f"Macro '{macro_name}' completed all {len(rendered)} steps.",
                details={"logs": logs},
            )

        # --- Batch execution ---
        if act_name == "batch":
            if not steps:
                return ActionResult(ok=False, action="batch", error_code="invalid_args", message="Provide non-empty 'steps' list.")
            logs = []
            for idx, step in enumerate(steps):
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(
                        ok=False,
                        action="batch",
                        error_code="emergency_stop",
                        message=f"Batch aborted at step {idx}: ESC pressed.",
                        details={"completed_steps": idx, "logs": logs},
                    )
                step_kwargs = dict(step)
                step_kwargs.setdefault("ocr_engine", ocr_engine)
                res = self.act(**step_kwargs)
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

        # --- One-shot semantic find_and_act ---
        if act_name == "find_and_act":
            target_sig = f"find:{window}|{query}|{control_type}|{sub_action}"
            rep_err = self.guard.check_repeat("find_and_act", target_sig, delivery, None)
            if rep_err:
                return ActionResult(ok=False, action="find_and_act", error_code="repeat_suppressed", message=rep_err)
            res, win_f, el_f, ocr_f = self._execute_find_and_act(
                window=window,
                query=query,
                control_type=control_type,
                match_index=match_index,
                sub_action=sub_action,
                delivery=delivery,
                restore_focus=restore_focus,
                text=text,
                clear_first=clear_first,
                delta=delta,
                horizontal=horizontal,
                verify=verify,
                ocr_engine=ocr_engine,
            )
            if res.ok:
                self.recorder.record_step(
                    "find_and_act",
                    {
                        "sub_action": sub_action,
                        "query": query,
                        "control_type": control_type,
                        "match_index": match_index if match_index else None,
                        "text": text,
                        "clear_first": clear_first,
                        "delta": delta if sub_action == "scroll" else None,
                        "horizontal": horizontal,
                    },
                    window=win_f,
                    element=el_f,
                    ocr_item=ocr_f,
                )
            return res

        # --- Launch app ---
        if act_name == "launch_app":
            if not command:
                return ActionResult(ok=False, action="launch_app", error_code="invalid_args", message="Missing 'command' for launch_app.")
            res = self.backend.launch_app(command, args=args)
            if res.ok:
                self.recorder.record_step("launch_app", {"command": command, "args": args})
            return res

        # --- Wait for window / UIA element / OCR text ---
        if act_name == "wait_for":
            needle = (query or text or "").strip()
            if not needle:
                return ActionResult(ok=False, action="wait_for", error_code="invalid_args", message="Provide 'query' (window title, control name, or OCR text) for wait_for.")
            deadline = time.monotonic() + max(0.5, min(60.0, timeout_sec))
            needle_compact = _compact_norm(needle)
            iteration = 0
            while time.monotonic() < deadline:
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(ok=False, action="wait_for", error_code="emergency_stop", message="Aborted wait_for: ESC pressed.")
                for w in self.backend.list_windows():
                    if needle.lower() in w.title.lower() or needle.lower() in w.process_name.lower():
                        self._assign_ref(w)
                        res = ActionResult(ok=True, action="wait_for", delivery_used="background", message=f"Matched window {w.to_compact_line()}")
                        self.recorder.record_step("wait_for", {"query": needle, "timeout_sec": timeout_sec}, window=w)
                        return res
                win = self.backend.resolve_window(window, self.store.resolve_window_ref)
                if win:
                    self._assign_ref(win)
                    els, _, _ = self.backend.inspect_ui_tree(win, max_elements=100, timeout_sec=1.5)
                    for el in els:
                        hay = f"{el.name} {el.value}".lower()
                        if needle.lower() in hay or needle_compact in _compact_norm(hay):
                            res = ActionResult(ok=True, action="wait_for", delivery_used="background", message=f"Matched UI element: {el.to_compact_line()}")
                            self.recorder.record_step("wait_for", {"query": needle, "timeout_sec": timeout_sec}, window=win)
                            return res
                    # OCR fallback on every 2nd poll if UIA did not match (helps self-drawn apps)
                    if iteration % 2 == 1 and not win.is_minimized:
                        try:
                            img, origin = self.backend.capture_image(window=win, background_capture=True)
                            ocr_items = self.backend.run_ocr(img, origin, win.ref, engine=ocr_engine)
                            for item in ocr_items:
                                if needle.lower() in item.text.lower() or needle_compact in _compact_norm(item.text):
                                    res = ActionResult(ok=True, action="wait_for", delivery_used="background", message=f"Matched OCR text: {item.to_compact_line()}")
                                    self.recorder.record_step("wait_for", {"query": needle, "timeout_sec": timeout_sec}, window=win)
                                    return res
                        except Exception:
                            pass
                iteration += 1
                time.sleep(0.4)
            return ActionResult(ok=False, action="wait_for", error_code="timeout", message=f"Timed out after {timeout_sec}s waiting for '{needle}'.")

        # --- Resolve window/target ---
        win, el, ocr_item, pt, snap_id, err = self._resolve_target_for_action(target, window, snapshot_id)
        if err:
            return ActionResult(ok=False, action=act_name, error_code=err.split(":", 1)[0], message=err)

        target_sig = str(target) if target is not None else (win.ref if win else "screen")
        if act_name == "type" and text is not None:
            target_sig = f"{target_sig}|text={text[:64]}"
        rep_err = self.guard.check_repeat(act_name, target_sig, delivery, snap_id)
        if rep_err:
            return ActionResult(ok=False, action=act_name, error_code="repeat_suppressed", message=rep_err)

        raw_params = {
            "target": target if isinstance(target, dict) else None,
            "text": text,
            "clear_first": clear_first,
            "keys": keys,
            "key": key,
            "delta": delta,
            "horizontal": horizontal,
            "to": to,
            "duration_ms": duration_ms if duration_ms != 250 else None,
            "state": state,
        }

        if act_name in {"click", "double_click", "right_click"}:
            button = "right" if act_name == "right_click" else "left"
            clicks = 2 if act_name == "double_click" else 1
            res = self.backend.click(win, el, pt, button=button, clicks=clicks, delivery=delivery, restore_focus=restore_focus)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            elif res.ok:
                self.recorder.record_step(act_name, raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "move":
            if pt is None:
                return ActionResult(ok=False, action="move", error_code="invalid_args", message="Provide target ref or {x,y} for move.")
            res = self.backend.move_mouse(pt[0], pt[1])
            if res.ok:
                self.recorder.record_step("move", raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "drag":
            if pt is None or not to:
                return ActionResult(ok=False, action="drag", error_code="invalid_args", message="Provide start 'target' and destination 'to': {x, y}.")
            res = self.backend.drag(pt, (int(to["x"]), int(to["y"])), duration_ms=duration_ms)
            if res.ok:
                self.recorder.record_step("drag", raw_params, window=win)
            return res

        if act_name == "scroll":
            res = self.backend.scroll(win, el, pt, delta=delta, horizontal=horizontal, delivery=delivery, restore_focus=restore_focus)
            if res.ok:
                self.recorder.record_step("scroll", raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "type":
            if text is None:
                return ActionResult(ok=False, action="type", error_code="invalid_args", message="Provide 'text' for type action.")
            res = self.backend.type_text(win, el, text=text, clear_first=clear_first, delivery=delivery, restore_focus=restore_focus, verify=verify)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            elif res.ok:
                self.recorder.record_step("type", raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "press_key":
            k = key or (keys[0] if keys else None)
            if not k:
                return ActionResult(ok=False, action="press_key", error_code="invalid_args", message="Provide 'key' for press_key.")
            res = self.backend.press_key(win, key=k, restore_focus=restore_focus)
            if res.ok:
                self.recorder.record_step("press_key", {"key": k}, window=win)
            return res

        if act_name == "hotkey":
            if not keys or len(keys) == 0:
                return ActionResult(ok=False, action="hotkey", error_code="invalid_args", message="Provide 'keys' list for hotkey (e.g. ['ctrl', 's']).")
            blk = self.guard.check_hotkey(keys, allow_dangerous=allow_dangerous)
            if blk:
                return ActionResult(ok=False, action="hotkey", error_code="blocked_dangerous_hotkey", message=blk)
            res = self.backend.hotkey(win, keys=keys, restore_focus=restore_focus)
            if res.ok:
                self.recorder.record_step("hotkey", {"keys": keys}, window=win)
            return res

        if act_name == "window_focus":
            if win is None:
                return ActionResult(ok=False, action="window_focus", error_code="window_not_found", message="Specify 'window' to focus.")
            res = self.backend.focus_window(win)
            if res.ok:
                self.recorder.record_step("window_focus", {}, window=win)
            return res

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
            elif res.ok:
                self.recorder.record_step("window_state", {"state": state}, window=win)
            return res

        return ActionResult(
            ok=False,
            action=act_name,
            error_code="unknown_action",
            message=(
                f"Unknown action '{action}'. Supported: click, double_click, right_click, move, drag, "
                "scroll, type, press_key, hotkey, window_focus, window_state, launch_app, wait_for, "
                "find_and_act, batch, macro_record_start, macro_record_stop, macro_save, macro_run, macro_delete."
            ),
        )

    def act_and_observe(
        self,
        *,
        observe_after: str = "none",
        settle_ms: int = 250,
        background_capture: bool = True,
        **act_kwargs: Any,
    ) -> list[types.TextContent | types.ImageContent]:
        """Run act() and optionally append a post-action observation to cut LLM round-trips in half."""
        res = self.act(**act_kwargs)
        obs_mode = (observe_after or "none").strip().lower()
        if not res.ok or obs_mode == "none":
            return [types.TextContent(type="text", text=res.to_text())]

        wait_sec = max(0.0, min(5.0, settle_ms / 1000.0))
        if wait_sec > 0:
            time.sleep(wait_sec)

        obs_window = act_kwargs.get("window")
        if obs_window is None and isinstance(act_kwargs.get("target"), str) and ":" in act_kwargs["target"]:
            obs_window = act_kwargs["target"].split(":", 1)[0]

        use_diff = obs_mode == "diff"
        real_mode = "tree" if use_diff else obs_mode
        ocr_eng = act_kwargs.get("ocr_engine", "auto")

        obs_blocks = self.observe(
            mode=real_mode,
            window=obs_window,
            diff=use_diff,
            ocr_engine=ocr_eng,
            background_capture=background_capture,
        )
        # Merge text blocks cleanly, preserve ImageContent if screenshot
        first_text = res.to_text()
        out: list[types.TextContent | types.ImageContent] = []
        if obs_blocks and obs_blocks[0].type == "text":
            out.append(types.TextContent(type="text", text=f"{first_text}\n\n{obs_blocks[0].text}"))
            out.extend(obs_blocks[1:])
        else:
            out.append(types.TextContent(type="text", text=first_text))
            out.extend(obs_blocks)
        return out

    def status(self, command: str = "health") -> str:
        cmd = command.strip().lower()
        if cmd == "reset_guard":
            self.guard.reset()
            return json.dumps({"ok": True, "message": "Repeat guard cleared."}, ensure_ascii=False, indent=2)
        if cmd == "clear_snapshots":
            n = self.store.clear()
            if hasattr(self.backend, "_ocr") and hasattr(self.backend._ocr, "clear_cache"):
                self.backend._ocr.clear_cache()
            return json.dumps({"ok": True, "cleared_snapshots": n}, ensure_ascii=False, indent=2)
        if cmd == "policy":
            return json.dumps(self.guard.describe_policy(), ensure_ascii=False, indent=2)
        if cmd == "macros":
            items = self.macros.list_macros()
            return json.dumps(
                {
                    "macro_dir": str(self.macros.directory),
                    "recording": self.recorder.is_recording,
                    "count": len(items),
                    "macros": items,
                },
                ensure_ascii=False,
                indent=2,
            )
        macro_list = self.macros.list_macros()
        payload = {
            "version": __version__,
            "backend": self.backend.health(),
            "snapshots": self.store.summary(),
            "macros": {
                "count": len(macro_list),
                "recording": self.recorder.is_recording,
                "directory": str(self.macros.directory),
            },
            "safety": self.guard.describe_policy(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def build_mcp_server() -> MCPServer:
    controller = OmniDesktopController()
    server = MCPServer(
        name="omni-desktop-mcp",
        version=__version__,
        instructions=(
            "High-efficiency desktop automation with 3 stable tools: desktop_observe, desktop_act, desktop_status. "
            "Minimize round-trips: use desktop_act(action='find_and_act', window=..., query=..., observe_after='diff') "
            "or action='batch' to execute multi-step workflows in a single tool call, and save repetitive workflows as macros "
            "(macro_save / macro_run). On Windows, background PrintWindow capture lets you observe obscured windows without "
            "stealing focus, and dual OCR (RapidOCR + WinRT fallback) handles custom-drawn apps (Origin, MolForge, Blender, DaVinci). "
            "Always prefer a dedicated API/Skill (Origin COM, MolForge workbench, Visio COM) when one exists."
        ),
    )

    @server.tool(
        name="desktop_observe",
        description=(
            "Observe desktop state: list visible windows (mode='windows'), inspect fast COM UIA control tree "
            "(mode='tree', supports incremental diff=true), run adaptive RapidOCR/WinRT OCR (mode='ocr'), "
            "combine UIA+OCR (mode='hybrid'), or capture an annotated screenshot (mode='screenshot' or include_image=true). "
            "Uses background PrintWindow capture by default so obscured Windows apps can be read without stealing focus."
        ),
    )
    def desktop_observe(
        mode: Literal["windows", "tree", "ocr", "screenshot", "hybrid"] = "tree",
        window: str | int | None = None,
        diff: bool = False,
        max_elements: int = 120,
        ocr_lang: Literal["auto", "zh-Hans-CN", "en-US"] = "auto",
        ocr_engine: Literal["auto", "rapidocr", "winrt"] = "auto",
        include_image: bool = False,
        annotate: bool = True,
        background_capture: bool = True,
        region: dict[str, int] | None = None,
    ) -> list[types.TextContent | types.ImageContent]:
        return controller.observe(
            mode=mode,
            window=window,
            diff=diff,
            max_elements=max_elements,
            ocr_lang=ocr_lang,
            ocr_engine=ocr_engine,
            include_image=include_image,
            annotate=annotate,
            background_capture=background_capture,
            region=region,
        )

    @server.tool(
        name="desktop_act",
        description=(
            "Perform a desktop action using 3-tier smart hybrid delivery (L1 background UIA -> L2 foreground -> "
            "L3 foreground-lock bypass with focus restore). Supports one-shot semantic 'find_and_act', multi-step 'batch', "
            "post-action merged observation via observe_after='diff|tree|ocr|hybrid|screenshot', and reusable parameterized "
            "macro playbooks (macro_record_start, macro_record_stop, macro_save, macro_run, macro_delete)."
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
            "find_and_act",
            "batch",
            "macro_record_start",
            "macro_record_stop",
            "macro_save",
            "macro_run",
            "macro_delete",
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
        control_type: str | None = None,
        match_index: int = 0,
        sub_action: Literal["click", "double_click", "right_click", "type", "scroll", "move"] = "click",
        timeout_sec: float = 10.0,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
        observe_after: Literal["none", "diff", "tree", "ocr", "hybrid", "screenshot"] = "none",
        settle_ms: int = 250,
        background_capture: bool = True,
        ocr_engine: Literal["auto", "rapidocr", "winrt"] = "auto",
        macro_name: str | None = None,
        macro_description: str = "",
        macro_params: list[str] | None = None,
        vars: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> list[types.TextContent | types.ImageContent]:
        return controller.act_and_observe(
            observe_after=observe_after,
            settle_ms=settle_ms,
            background_capture=background_capture,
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
            control_type=control_type,
            match_index=match_index,
            sub_action=sub_action,
            timeout_sec=timeout_sec,
            steps=steps,
            verify=verify,
            allow_dangerous=allow_dangerous,
            ocr_engine=ocr_engine,
            macro_name=macro_name,
            macro_description=macro_description,
            macro_params=macro_params,
            vars=vars,
            dry_run=dry_run,
        )

    @server.tool(
        name="desktop_status",
        description="Inspect Omni-Desktop-MCP health, COM UIA / OCR capabilities, saved macros (command='macros'), active snapshots, safety policy, or reset guards.",
    )
    def desktop_status(
        command: Literal["health", "policy", "macros", "reset_guard", "clear_snapshots"] = "health",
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
