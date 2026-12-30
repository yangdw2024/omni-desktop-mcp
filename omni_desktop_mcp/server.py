"""Omni-Desktop-MCP Server v0.4.0: 3 stable tools (desktop_observe, desktop_act, desktop_status)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw
import mcp.types as types
from mcp.server.mcpserver import MCPServer

from omni_desktop_mcp import __version__
from omni_desktop_mcp.action_events import emit_action_event
from omni_desktop_mcp.audit import AuditLogger
from omni_desktop_mcp.ghost_cursor import (
    get_ghost_cursor_enabled,
    get_hud_enabled,
    notify_dry_run_preview,
    notify_ghost_cursor,
    set_ghost_cursor_enabled,
    set_hud_enabled,
)
from omni_desktop_mcp.auth import resolve_http_auth_config, wrap_asgi_with_auth
from omni_desktop_mcp.backends import create_backend
from omni_desktop_mcp.backends.base import (
    DesktopBackend,
    backend_supports_capture_engine,
    normalize_capture_engine,
)
from omni_desktop_mcp.backends.clipboard import clipboard_op
from omni_desktop_mcp.backends.ocr import compute_frame_hash
from omni_desktop_mcp.backends.vision import (
    GRID_REF_RE,
    draw_som_grid,
    match_template_multiscale,
    resolve_grid_point,
    resolve_template_path,
    save_template_crop,
)
from omni_desktop_mcp.macros import MacroRecorder, MacroStore, compile_macro_from_audit, render_steps
from omni_desktop_mcp.models import ActionResult, ElementNode, OcrItem, Rect, Snapshot, WindowInfo
from omni_desktop_mcp.media.ffmpeg_tools import doctor as media_doctor
from omni_desktop_mcp.media.presets import PRESETS
from omni_desktop_mcp.recorder import (
    add_caption,
    capture_keyframe_image,
    export_session,
    get_recording_status,
    list_recordings,
    start_recording_worker,
    stop_recording_worker,
)
from omni_desktop_mcp.safety import SafetyGuard
from omni_desktop_mcp.snapshot_store import SnapshotStore


MAX_IMG_WIDTH = 1920
MAX_IMG_HEIGHT = 1080


def _compact_norm(s: str) -> str:
    return "".join(s.lower().split())


def _match_score(needle: str, candidate: str) -> int:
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
    """Orchestrates observation, visual/UIA grounding, Macro v2, clipboard, audit, and safety guardrails."""

    def __init__(
        self,
        backend: DesktopBackend | None = None,
        macro_dir: Path | None = None,
        audit_dir: Path | None = None,
        template_dir: Path | None = None,
    ) -> None:
        self.backend = backend or create_backend()
        self.store = SnapshotStore()
        self.guard = SafetyGuard()
        self.macros = MacroStore(directory=macro_dir)
        self.audit = AuditLogger(directory=audit_dir)
        self.template_dir = template_dir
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
        template_hits: list[dict[str, Any]] | None = None,
        grid: bool = False,
        grid_cols: int = 8,
        grid_rows: int = 6,
        zoom_scale: float = 1.0,
    ) -> tuple[str, tuple[int, int], float]:
        canvas = img.copy()
        if zoom_scale > 1.0 and max(canvas.width, canvas.height) <= 960:
            z = min(3.0, zoom_scale)
            canvas = canvas.resize(
                (int(round(canvas.width * z)), int(round(canvas.height * z))),
                Image.Resampling.LANCZOS,
            )
            eff_zoom = z
        else:
            eff_zoom = 1.0

        if elements or ocr_items or template_hits:
            draw = ImageDraw.Draw(canvas)
            for el in (elements or [])[:60]:
                x1 = int((el.rect.x - origin.x) * eff_zoom)
                y1 = int((el.rect.y - origin.y) * eff_zoom)
                x2 = int((el.rect.right - origin.x) * eff_zoom)
                y2 = int((el.rect.bottom - origin.y) * eff_zoom)
                if x2 > 0 and y2 > 0 and x1 < canvas.width and y1 < canvas.height:
                    draw.rectangle([x1, y1, x2, y2], outline=(24, 144, 255), width=2)
                    tag = el.ref.split(":")[-1]
                    draw.rectangle([x1, max(0, y1 - 14), x1 + len(tag) * 7 + 6, max(14, y1)], fill=(24, 144, 255))
                    draw.text((x1 + 3, max(0, y1 - 13)), tag, fill=(255, 255, 255))
            for item in (ocr_items or [])[:60]:
                x1 = int((item.rect.x - origin.x) * eff_zoom)
                y1 = int((item.rect.y - origin.y) * eff_zoom)
                x2 = int((item.rect.right - origin.x) * eff_zoom)
                y2 = int((item.rect.bottom - origin.y) * eff_zoom)
                if x2 > 0 and y2 > 0 and x1 < canvas.width and y1 < canvas.height:
                    draw.rectangle([x1, y1, x2, y2], outline=(250, 140, 22), width=2)
                    tag = item.ref.split(":")[-1]
                    draw.rectangle([x1, max(0, y1 - 14), x1 + len(tag) * 7 + 6, max(14, y1)], fill=(250, 140, 22))
                    draw.text((x1 + 3, max(0, y1 - 13)), tag, fill=(255, 255, 255))
            for hit in (template_hits or [])[:12]:
                x1 = int((hit["x"] - origin.x) * eff_zoom)
                y1 = int((hit["y"] - origin.y) * eff_zoom)
                x2 = int((hit["x"] + hit["w"] - origin.x) * eff_zoom)
                y2 = int((hit["y"] + hit["h"] - origin.y) * eff_zoom)
                if x2 > 0 and y2 > 0 and x1 < canvas.width and y1 < canvas.height:
                    draw.rectangle([x1, y1, x2, y2], outline=(46, 204, 113), width=3)
                    tag = hit.get("ref", "t1")
                    draw.rectangle([x1, max(0, y1 - 14), x1 + len(tag) * 7 + 6, max(14, y1)], fill=(46, 204, 113))
                    draw.text((x1 + 3, max(0, y1 - 13)), tag, fill=(255, 255, 255))

        if grid:
            canvas = draw_som_grid(canvas, cols=grid_cols, rows=grid_rows)

        scale = eff_zoom
        w, h = canvas.size
        if w > MAX_IMG_WIDTH or h > MAX_IMG_HEIGHT:
            down = min(MAX_IMG_WIDTH / w, MAX_IMG_HEIGHT / h)
            canvas = canvas.resize((max(1, int(w * down)), max(1, int(h * down))), Image.Resampling.LANCZOS)
            scale = round(eff_zoom * down, 4)

        buf = io.BytesIO()
        canvas.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return b64, canvas.size, round(scale, 4)

    def _capture_image(
        self,
        window: WindowInfo | None = None,
        region: Rect | None = None,
        background_capture: bool = True,
        capture_engine: str = "auto",
    ) -> tuple[Image.Image, Rect]:
        if backend_supports_capture_engine(self.backend):
            return self.backend.capture_image(
                window=window,
                region=region,
                background_capture=background_capture,
                capture_engine=capture_engine,
            )
        return self.backend.capture_image(
            window=window,
            region=region,
            background_capture=background_capture,
        )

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
        capture_engine: str = "auto",
        region: dict[str, int] | None = None,
        template_path: str | None = None,
        threshold: float = 0.82,
        grid: bool = False,
        grid_cols: int = 8,
        grid_rows: int = 6,
        zoom_scale: float = 1.0,
    ) -> list[types.TextContent | types.ImageContent]:
        t_start = time.perf_counter()
        mode = mode.strip().lower()
        try:
            capture_engine = normalize_capture_engine(capture_engine)
        except ValueError as exc:
            self.audit.record(
                tool="desktop_observe",
                action=mode,
                ok=False,
                window=str(window) if window is not None else None,
                error_code="invalid_capture_engine",
                duration_ms=(time.perf_counter() - t_start) * 1000,
            )
            return [types.TextContent(type="text", text=f"[ERROR(invalid_capture_engine)] {exc}")]
        if mode == "windows":
            wins = [self._assign_ref(w) for w in self.backend.list_windows()]
            lines = [f"=== WINDOWS ({len(wins)} visible, platform={self.backend.platform_name}) ==="]
            for w in wins:
                lines.append(w.to_compact_line())
            self.audit.record(
                tool="desktop_observe",
                action="windows",
                ok=True,
                duration_ms=(time.perf_counter() - t_start) * 1000,
            )
            return [types.TextContent(type="text", text="\n".join(lines))]

        win = self.backend.resolve_window(window, self.store.resolve_window_ref)
        if win is None:
            self.audit.record(
                tool="desktop_observe",
                action=mode,
                ok=False,
                window=str(window) if window is not None else None,
                error_code="window_not_found",
                duration_ms=(time.perf_counter() - t_start) * 1000,
            )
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
        template_hits: list[dict[str, Any]] = []
        truncated = False
        note_parts: list[str] = []
        captured_img: Image.Image | None = None
        captured_origin: Rect = win.rect

        pre_need_capture = mode == "hybrid" or include_image or bool(template_path) or grid
        cap_future = None
        cap_pool: ThreadPoolExecutor | None = None
        if mode in {"tree", "hybrid"}:
            if pre_need_capture:
                cap_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omni-cap")
                cap_future = cap_pool.submit(
                    self._capture_image,
                    window=win,
                    region=reg,
                    background_capture=background_capture,
                    capture_engine=capture_engine,
                )
            try:
                elements, truncated, note = self.backend.inspect_ui_tree(win, max_elements=max_elements)
            finally:
                if cap_future is not None:
                    try:
                        captured_img, captured_origin = cap_future.result(timeout=10.0)
                    finally:
                        assert cap_pool is not None
                        cap_pool.shutdown(wait=False)
            if note:
                note_parts.append(note)
            if mode == "tree" and len(elements) == 0 and not template_path:
                note_parts.append("UIA returned 0 interactive controls; auto-running OCR fallback.")
                mode_effective = "hybrid"
            else:
                mode_effective = mode
        else:
            mode_effective = mode

        need_capture = (
            mode_effective in {"ocr", "hybrid", "screenshot"}
            or include_image
            or bool(template_path)
            or grid
        )
        if need_capture:
            if captured_img is None:
                captured_img, captured_origin = self._capture_image(
                    window=win,
                    region=reg,
                    background_capture=background_capture,
                    capture_engine=capture_engine,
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

            if template_path:
                try:
                    tpath = resolve_template_path(template_path, template_dir=self.template_dir)
                    tmpl_img = Image.open(tpath)
                    template_hits = match_template_multiscale(
                        captured_img, captured_origin, tmpl_img, threshold=threshold
                    )
                    note_parts.append(f"template={tpath.name}({len(template_hits)} hits)")
                except Exception as exc:
                    note_parts.append(f"template_error: {exc}")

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
            capture_origin=captured_origin,
            grid_cols=grid_cols,
            grid_rows=grid_rows,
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

        if template_path:
            lines.append(f"--- TEMPLATE_MATCHES ({len(template_hits)}) ---")
            for hit in template_hits:
                lines.append(
                    f"[{hit['ref']}] rect=({hit['x']},{hit['y']},{hit['w']},{hit['h']}) score={hit['score']} scale={hit['scale']}"
                )

        if grid:
            lines.append(
                f"--- SOM_GRID ({grid_cols}x{grid_rows}, origin={captured_origin.to_compact()}) ---"
            )
            lines.append("Use target='grid:A1' .. 'grid:" + f"{chr(64 + grid_cols)}{grid_rows}' in desktop_act.")

        self.audit.record(
            tool="desktop_observe",
            action=mode_effective,
            ok=True,
            window=win.process_name or win.title,
            duration_ms=(time.perf_counter() - t_start) * 1000,
        )

        out: list[types.TextContent | types.ImageContent] = []
        if (mode_effective == "screenshot" or include_image) and captured_img is not None:
            b64, img_size, scale = self._annotate_and_encode_png(
                captured_img,
                captured_origin,
                elements=elements if annotate else None,
                ocr_items=ocr_items if annotate else None,
                template_hits=template_hits if annotate else None,
                grid=grid,
                grid_cols=grid_cols,
                grid_rows=grid_rows,
                zoom_scale=zoom_scale,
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

    def _emit(
        self,
        kind: str,
        t_act: float,
        res: ActionResult,
        element: ElementNode | None,
        point: tuple[int, int] | None,
        *,
        text: str | None = None,
        keys: list[str] | None = None,
        to: tuple[int, int] | None = None,
        duration_ms: int | None = None,
    ) -> None:
        """Log a successful action for the recorder's synthetic cursor and the live ghost cursor."""
        pt = point
        size: tuple[int, int] | None = None
        if element is not None:
            r = element.rect
            size = (r.width, r.height)
            if pt is None:
                pt = r.center
                if kind == "type" and (r.width > 320 or r.height > 120):
                    # A big text area: point at where text starts rather than its empty middle.
                    pt = (r.x + min(36, r.width // 4), r.y + min(22, r.height // 2))
        ev = emit_action_event(kind, t=t_act, point=pt, to=to, text=text, keys=keys, delivery=res.delivery_used,
                               duration_ms=duration_ms, target_size=size)
        if ev is not None:
            notify_ghost_cursor(ev)
        elif pt is not None:
            notify_ghost_cursor({"t": t_act, "kind": kind, "x": int(pt[0]), "y": int(pt[1])})

    def _resolve_target_for_action(
        self,
        target: str | dict[str, int] | None,
        window: str | int | None,
        snapshot_id: str | None,
    ) -> tuple[WindowInfo | None, ElementNode | None, OcrItem | None, tuple[int, int] | None, str | None, str | None]:
        if isinstance(target, dict):
            x, y = int(target["x"]), int(target["y"])
            win = self.backend.resolve_window(window, self.store.resolve_window_ref) if window is not None else None
            if win:
                self._assign_ref(win)
            return win, None, None, (x, y), snapshot_id, None

        if isinstance(target, str) and target.strip():
            tstr = target.strip()
            # Support Set-of-Mark grid:C4 references!
            if GRID_REF_RE.fullmatch(tstr):
                snap = self.store.get(snapshot_id) if snapshot_id else self.store.latest()
                if snap is None and window is not None:
                    win = self.backend.resolve_window(window, self.store.resolve_window_ref)
                    if win:
                        self._assign_ref(win)
                        try:
                            pt = resolve_grid_point(tstr, win.rect)
                            return win, None, None, pt, None, None
                        except ValueError as exc:
                            return None, None, None, None, None, str(exc)
                if snap is None:
                    return None, None, None, None, None, "no_snapshot: call desktop_observe(grid=true) before using grid:<cell>."
                origin = snap.capture_origin or snap.window.rect
                try:
                    pt = resolve_grid_point(tstr, origin, cols=snap.grid_cols, rows=snap.grid_rows)
                except ValueError as exc:
                    return None, None, None, None, None, str(exc)
                return snap.window, None, None, pt, snap.snapshot_id, None

            snap, obj, err = self.store.resolve_target(tstr, snapshot_id=snapshot_id)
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
        template_path: str | None = None,
        threshold: float = 0.82,
        allow_dangerous: bool = False,
        anchors: dict[str, Any] | None = None,
        dry_run: bool = False,
        verify_after: bool = False,
    ) -> tuple[ActionResult, WindowInfo | None, ElementNode | None, OcrItem | None]:
        anchors_dict = anchors if isinstance(anchors, dict) else {}
        uia_anchor = anchors_dict.get("uia") if isinstance(anchors_dict.get("uia"), dict) else {}
        ocr_anchor = anchors_dict.get("ocr") if isinstance(anchors_dict.get("ocr"), dict) else {}
        anchor_template = anchors_dict.get("template_path") if isinstance(anchors_dict.get("template_path"), str) else None
        rel_anchor = anchors_dict.get("rel_pos") if isinstance(anchors_dict.get("rel_pos"), dict) else None

        needle = (query or "").strip()
        if not needle:
            needle = str(uia_anchor.get("name") or uia_anchor.get("automation_id") or ocr_anchor.get("text") or "").strip()
        if not needle and not template_path and not anchor_template and not rel_anchor:
            return (
                ActionResult(
                    ok=False,
                    action="find_and_act",
                    error_code="invalid_args",
                    message="Provide 'query', 'template_path', or 'anchors' for find_and_act.",
                ),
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

        prot_err = self.guard.check_protected_interaction(win.process_name, win.title, allow_dangerous=allow_dangerous)
        if prot_err:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="blocked_protected_window", message=prot_err),
                win,
                None,
                None,
            )
        pol_proc_err = self.guard.check_process_policy(win.process_name, allow_dangerous=allow_dangerous)
        if pol_proc_err:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="blocked_policy_process", message=pol_proc_err),
                win,
                None,
                None,
            )

        chosen_el: ElementNode | None = None
        chosen_ocr: OcrItem | None = None
        chosen_tmpl: dict[str, Any] | None = None
        chosen_rel_pt: tuple[int, int] | None = None
        total_matches = 0
        matched_via = ""
        healed_via: str | None = None

        # 0. Explicit template matching path if template_path is supplied directly
        if template_path:
            try:
                tpath = resolve_template_path(template_path, template_dir=self.template_dir)
                tmpl_img = Image.open(tpath)
                img, origin = self.backend.capture_image(window=win, background_capture=True)
                hits = match_template_multiscale(img, origin, tmpl_img, threshold=threshold)
                if hits:
                    total_matches = len(hits)
                    idx = max(0, min(match_index, total_matches - 1))
                    chosen_tmpl = hits[idx]
                    matched_via = "template"
            except Exception as exc:
                return (
                    ActionResult(ok=False, action="find_and_act", error_code="template_error", message=str(exc)),
                    win,
                    None,
                    None,
                )

        # 1. UIA + OCR query lookup
        if chosen_tmpl is None and needle:
            snap = self.store.latest_for_handle(win.handle)
            if snap is None or not snap.elements or (time.monotonic() - snap.created_at) > 3.0:
                self.observe(mode="tree", window=win.handle)
                snap = self.store.latest_for_handle(win.handle)

            ct_filter = (control_type or str(uia_anchor.get("control_type") or "")).strip().lower()
            uia_matches: list[tuple[int, ElementNode]] = []
            if snap is not None:
                for el in snap.elements.values():
                    if ct_filter and el.control_type.lower() != ct_filter:
                        continue
                    score = max(_match_score(needle, el.name), _match_score(needle, el.automation_id))
                    if score > 0:
                        uia_matches.append((score, el))
            uia_matches.sort(key=lambda pair: (-pair[0], pair[1].rect.y, pair[1].rect.x))

            if uia_matches:
                total_matches = len(uia_matches)
                idx = max(0, min(match_index, total_matches - 1))
                chosen_el = uia_matches[idx][1]
                matched_via = "uia"
            else:
                ocr_needle = str(ocr_anchor.get("text") or needle).strip()
                self.observe(mode="ocr", window=win.handle, ocr_engine=ocr_engine, background_capture=True)
                snap_ocr = self.store.latest_for_handle(win.handle)
                ocr_matches: list[tuple[int, OcrItem]] = []
                if snap_ocr is not None:
                    for item in snap_ocr.ocr_items.values():
                        score = _match_score(ocr_needle, item.text)
                        if score > 0:
                            ocr_matches.append((score, item))
                ocr_matches.sort(key=lambda pair: (-pair[0], pair[1].rect.y, pair[1].rect.x))
                if ocr_matches:
                    total_matches = len(ocr_matches)
                    idx = max(0, min(match_index, total_matches - 1))
                    chosen_ocr = ocr_matches[idx][1]
                    matched_via = "ocr"
                    if uia_anchor:
                        healed_via = "ocr"

        # 2. Self-healing Tier 3: multi-anchor template fallback
        if chosen_el is None and chosen_ocr is None and chosen_tmpl is None and anchor_template:
            try:
                tpath = resolve_template_path(anchor_template, template_dir=self.template_dir)
                tmpl_img = Image.open(tpath)
                img, origin = self.backend.capture_image(window=win, background_capture=True)
                hits = match_template_multiscale(img, origin, tmpl_img, threshold=threshold)
                if hits:
                    total_matches = len(hits)
                    idx = max(0, min(match_index, total_matches - 1))
                    chosen_tmpl = hits[idx]
                    matched_via = "template"
                    healed_via = "template"
            except Exception:
                pass

        # 3. Self-healing Tier 4: relative window coordinate fallback
        if (
            chosen_el is None
            and chosen_ocr is None
            and chosen_tmpl is None
            and rel_anchor is not None
            and win.rect.width > 0
            and win.rect.height > 0
        ):
            try:
                rx = float(rel_anchor["rx"])
                ry = float(rel_anchor["ry"])
                if 0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0:
                    chosen_rel_pt = (
                        win.rect.x + int(round(win.rect.width * rx)),
                        win.rect.y + int(round(win.rect.height * ry)),
                    )
                    matched_via = "rel_pos"
                    healed_via = "rel_pos"
            except Exception:
                pass

        if chosen_el is None and chosen_ocr is None and chosen_tmpl is None and chosen_rel_pt is None:
            desc = template_path or needle or anchor_template or "anchors"
            return (
                ActionResult(
                    ok=False,
                    action="find_and_act",
                    error_code="target_not_found",
                    message=f"Could not find UIA element, OCR text, or template matching '{desc}' in [{win.ref}] '{win.title}'.",
                ),
                win,
                None,
                None,
            )

        if chosen_tmpl is not None:
            pt = (chosen_tmpl["x"] + chosen_tmpl["w"] // 2, chosen_tmpl["y"] + chosen_tmpl["h"] // 2)
        elif chosen_el is not None:
            pt = chosen_el.rect.center
        elif chosen_ocr is not None:
            pt = chosen_ocr.rect.center
        else:
            pt = chosen_rel_pt  # type: ignore[assignment]

        sub = sub_action.strip().lower()
        resolved_label = (
            chosen_el.name
            if chosen_el is not None
            else (chosen_ocr.text if chosen_ocr is not None else needle)
        )
        label_err = self.guard.check_target_label(resolved_label, action=sub, allow_dangerous=allow_dangerous)
        if label_err:
            return (
                ActionResult(ok=False, action="find_and_act", error_code="blocked_sensitive_target", message=label_err),
                win,
                chosen_el,
                chosen_ocr,
            )
        if sub == "type" and self.guard.get_user_policy().confirm_text_input and not allow_dangerous:
            return (
                ActionResult(
                    ok=False,
                    action="find_and_act",
                    error_code="blocked_policy_text_input",
                    message="Blocked text input by user policy (confirm_text_input=true). Pass allow_dangerous=true after confirmation.",
                ),
                win,
                chosen_el,
                chosen_ocr,
            )

        if dry_run:
            notify_dry_run_preview(pt[0], pt[1], label=f"DRY-RUN {sub}: {resolved_label or template_path or 'target'}")
            dry_details: dict[str, Any] = {
                "dry_run": True,
                "matched_via": matched_via,
                "point": {"x": pt[0], "y": pt[1]},
                "matched_label": resolved_label,
            }
            if healed_via:
                dry_details["healed_via"] = healed_via
            return (
                ActionResult(
                    ok=True,
                    action="find_and_act",
                    delivery_used="dry_run",
                    message=f"[DRY-RUN] Would {sub} '{resolved_label or template_path}' at ({pt[0]}, {pt[1]}) via {matched_via} (no OS input sent).",
                    details=dry_details,
                ),
                win,
                chosen_el,
                chosen_ocr,
            )

        pre_hash: str | None = None
        if verify_after:
            try:
                pre_img, _ = self.backend.capture_image(window=win, background_capture=True)
                pre_hash = compute_frame_hash(pre_img)
            except Exception:
                pre_hash = None

        t_act = time.time()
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
        if healed_via:
            res.details["healed_via"] = healed_via
        if verify_after and res.ok and pre_hash is not None:
            try:
                time.sleep(0.12)
                post_img, _ = self.backend.capture_image(window=win, background_capture=True)
                res.details["ui_changed"] = compute_frame_hash(post_img) != pre_hash
            except Exception:
                pass
        if res.ok:
            self._emit(sub, t_act, res, chosen_el, pt, text=text if sub == "type" else None)
        if chosen_tmpl is not None:
            res.details["matched_ref"] = chosen_tmpl["ref"]
            res.details["template_score"] = chosen_tmpl["score"]
        elif chosen_el is not None:
            res.details["matched_ref"] = chosen_el.ref
            res.details["matched_label"] = chosen_el.name
        elif chosen_ocr is not None:
            res.details["matched_ref"] = chosen_ocr.ref
            res.details["matched_label"] = chosen_ocr.text
        else:
            res.details["matched_ref"] = f"rel:{pt[0]},{pt[1]}"
            res.details["matched_label"] = resolved_label
        if total_matches > 1:
            res.details["total_matches"] = total_matches
            res.details["match_index_used"] = max(0, min(match_index, total_matches - 1))
        return res, win, chosen_el, chosen_ocr

    def _eval_condition(self, cond: dict[str, Any]) -> bool:
        """Evaluate Macro v2 step condition: exists_window | exists_query | not_exists_query."""
        if "exists_window" in cond:
            needle = str(cond["exists_window"]).lower()
            return any(needle in w.title.lower() or needle in w.process_name.lower() for w in self.backend.list_windows())

        if "exists_query" in cond or "not_exists_query" in cond:
            want_present = "exists_query" in cond
            needle = str(cond["exists_query"] if want_present else cond["not_exists_query"])
            win = self.backend.resolve_window(cond.get("window"), self.store.resolve_window_ref)
            found = False
            if win is not None:
                self._assign_ref(win)
                els, _, _ = self.backend.inspect_ui_tree(win, max_elements=100, timeout_sec=1.5)
                found = any(max(_match_score(needle, e.name), _match_score(needle, e.value)) > 0 for e in els)
                if not found and not win.is_minimized:
                    try:
                        img, origin = self.backend.capture_image(window=win, background_capture=True)
                        ocr_items = self.backend.run_ocr(img, origin, win.ref, engine="auto")
                        found = any(_match_score(needle, o.text) > 0 for o in ocr_items)
                    except Exception:
                        pass
            return found if want_present else (not found)

        return True

    _ALLOWED_STEP_FIELDS: frozenset[str] = frozenset({
        "action",
        "target",
        "window",
        "snapshot_id",
        "delivery",
        "restore_focus",
        "text",
        "clear_first",
        "keys",
        "key",
        "delta",
        "horizontal",
        "to",
        "duration_ms",
        "state",
        "command",
        "args",
        "query",
        "control_type",
        "match_index",
        "sub_action",
        "timeout_sec",
        "stable_ms",
        "region",
        "template_path",
        "template_name",
        "threshold",
        "clipboard_op_name",
        "clipboard_op",
        "files",
        "image_path",
        "verify",
        "ocr_engine",
        "anchors",
        "dry_run",
        "verify_after",
    })

    def _run_step_with_v2_controls(self, step: dict[str, Any], **overrides: Any) -> tuple[ActionResult, str]:
        """Execute a Macro v2 / Batch step supporting condition, retries, retry_delay_ms, and on_error."""
        if not isinstance(step, dict):
            return ActionResult(ok=False, action="step", error_code="invalid_args", message="Step must be an object."), "invalid_args"

        step_action = str(step.get("action", "")).strip().lower()
        if step_action in {"batch", "macro_run"}:
            return (
                ActionResult(
                    ok=False,
                    action=step_action,
                    error_code="blocked_nested_batch",
                    message=f"Nested '{step_action}' inside batch/macro_run is disallowed.",
                ),
                "blocked_nested_batch",
            )

        cond = step.get("condition")
        if isinstance(cond, dict) and cond and not self._eval_condition(cond):
            return ActionResult(ok=True, action=str(step.get("action")), delivery_used="none", message="Condition false; skipped."), "skipped"

        retries = max(0, int(step.get("retries", 0)))
        delay_ms = max(50, int(step.get("retry_delay_ms", 300)))
        on_error = str(step.get("on_error", "stop")).strip().lower()

        clean_step: dict[str, Any] = {
            k: v
            for k, v in step.items()
            if k in self._ALLOWED_STEP_FIELDS
        }
        # Normalize legacy recorded clipboard steps (`clipboard_op` -> `clipboard_op_name`)
        if "clipboard_op" in clean_step:
            clean_step.setdefault("clipboard_op_name", clean_step.pop("clipboard_op"))

        # Strict outer-bound enforcement: substeps can NEVER escalate allow_dangerous or spoof _audit_root.
        outer_allow = bool(overrides.get("allow_dangerous", False))
        step_allow = bool(step.get("allow_dangerous", True))
        clean_step["allow_dangerous"] = outer_allow and step_allow
        clean_step["_audit_root"] = False
        if "ocr_engine" in overrides:
            clean_step["ocr_engine"] = overrides["ocr_engine"]

        last_res: ActionResult | None = None
        for attempt in range(retries + 1):
            if attempt > 0:
                self.guard.reset()
            last_res = self.act(**clean_step)
            if last_res.ok or last_res.error_code in {
                "blocked_dangerous_hotkey",
                "blocked_dangerous_key",
                "blocked_dangerous_command",
                "blocked_protected_window",
                "launch_disabled",
                "rate_limited",
                "emergency_stop",
            }:
                break
            if attempt < retries:
                time.sleep(delay_ms / 1000.0)

        assert last_res is not None
        if not last_res.ok and on_error == "continue":
            return (
                ActionResult(
                    ok=True,
                    action=last_res.action,
                    delivery_used=last_res.delivery_used,
                    message=f"Continued after error ({last_res.error_code}): {last_res.message}",
                ),
                f"ignored_error:{last_res.error_code}",
            )
        return last_res, ("OK" if last_res.ok else (last_res.error_code or "failed"))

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
        stable_ms: int = 800,
        region: dict[str, int] | None = None,
        template_path: str | None = None,
        template_name: str | None = None,
        threshold: float = 0.82,
        clipboard_op_name: str | None = None,
        files: list[str] | None = None,
        image_path: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
        macro_name: str | None = None,
        macro_description: str = "",
        macro_params: list[str] | None = None,
        vars: dict[str, Any] | None = None,
        dry_run: bool = False,
        ocr_engine: str = "auto",
        fps: int = 15,
        max_width: int = 1280,
        record_format: str = "both",
        output_dir: str | None = None,
        label: str | None = None,
        caption: bool = False,
        grid: bool = False,
        preset: str | None = None,
        media_options: dict[str, Any] | None = None,
        anchors: dict[str, Any] | None = None,
        start_step: int = 0,
        verify_after: bool = False,
        audit_limit: int = 40,
        parameterize: bool = True,
        _audit_root: bool = True,
    ) -> ActionResult:
        t0 = time.perf_counter()
        res = self._act_impl(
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
            stable_ms=stable_ms,
            region=region,
            template_path=template_path,
            template_name=template_name,
            threshold=threshold,
            clipboard_op_name=clipboard_op_name,
            files=files,
            image_path=image_path,
            steps=steps,
            verify=verify,
            allow_dangerous=allow_dangerous,
            macro_name=macro_name,
            macro_description=macro_description,
            macro_params=macro_params,
            vars=vars,
            dry_run=dry_run,
            ocr_engine=ocr_engine,
            fps=fps,
            max_width=max_width,
            record_format=record_format,
            output_dir=output_dir,
            label=label,
            caption=caption,
            grid=grid,
            preset=preset,
            media_options=media_options,
            anchors=anchors,
            start_step=start_step,
            verify_after=verify_after,
            audit_limit=audit_limit,
            parameterize=parameterize,
        )
        replay_step = res.details.pop("_replay_step", None) if isinstance(res.details, dict) else None
        if _audit_root:
            self.audit.record(
                tool="desktop_act",
                action=action.strip().lower(),
                ok=res.ok,
                delivery=res.delivery_used,
                target=str(target)[:80] if target is not None else (query or template_path or macro_name),
                window=str(window) if window is not None else None,
                error_code=res.error_code,
                duration_ms=(time.perf_counter() - t0) * 1000,
                text_chars=len(text) if text is not None else None,
                replay_step=replay_step if isinstance(replay_step, dict) else None,
                dry_run=dry_run,
                healed_via=res.details.get("healed_via") if isinstance(res.details, dict) else None,
                ui_changed=res.details.get("ui_changed") if isinstance(res.details, dict) else None,
            )
        return res

    def _act_impl(
        self,
        *,
        action: str,
        target: str | dict[str, int] | None,
        window: str | int | None,
        snapshot_id: str | None,
        delivery: str,
        restore_focus: bool,
        text: str | None,
        clear_first: bool,
        keys: list[str] | None,
        key: str | None,
        delta: int,
        horizontal: bool,
        to: dict[str, int] | None,
        duration_ms: int,
        state: str | None,
        command: str | None,
        args: list[str] | None,
        query: str | None,
        control_type: str | None,
        match_index: int,
        sub_action: str,
        timeout_sec: float,
        stable_ms: int,
        region: dict[str, int] | None,
        template_path: str | None,
        template_name: str | None,
        threshold: float,
        clipboard_op_name: str | None,
        files: list[str] | None,
        image_path: str | None,
        steps: list[dict[str, Any]] | None,
        verify: bool,
        allow_dangerous: bool,
        macro_name: str | None,
        macro_description: str,
        macro_params: list[str] | None,
        vars: dict[str, Any] | None,
        dry_run: bool,
        ocr_engine: str,
        fps: int = 15,
        max_width: int = 1280,
        record_format: str = "both",
        output_dir: str | None = None,
        label: str | None = None,
        caption: bool = False,
        grid: bool = False,
        preset: str | None = None,
        media_options: dict[str, Any] | None = None,
        anchors: dict[str, Any] | None = None,
        start_step: int = 0,
        verify_after: bool = False,
        audit_limit: int = 40,
        parameterize: bool = True,
    ) -> ActionResult:
        act_name = action.strip().lower()
        mopts = dict(media_options or {})

        if act_name == "record_start":
            resolved_handle: int | None = None
            resolved_win_str: str | None = None
            if window is not None:
                w = self.backend.resolve_window(window, self.store.resolve_window_ref)
                if w is None:
                    return ActionResult(
                        ok=False,
                        action="record_start",
                        error_code="window_not_found",
                        message=f"Could not match window '{window}' to record.",
                    )
                resolved_handle = w.handle
                resolved_win_str = w.process_name or w.title
            res_rec = start_recording_worker(
                window=resolved_win_str,
                handle=resolved_handle,
                fps=fps,
                max_width=max_width,
                fmt=record_format,
                name=label or macro_name or resolved_win_str,
                output_dir=output_dir,
                max_duration_sec=int(mopts.get("max_duration_sec", 180)),
                capture=str(mopts.get("capture", "auto")),
                overlay=bool(mopts.get("overlay", True)),
                zoom=bool(mopts.get("zoom", False)),
                presets=preset,
            )
            return ActionResult(
                ok=bool(res_rec.get("ok")),
                action="record_start",
                delivery_used="background",
                message=(
                    f"Started Demo Studio recording session '{res_rec.get('session_id')}'."
                    if res_rec.get("ok")
                    else str(res_rec.get("error") or "record_start failed")
                ),
                details=res_rec,
                error_code=None if res_rec.get("ok") else "record_start_failed",
            )

        if act_name == "record_keyframe":
            out_path = Path(output_dir).expanduser().resolve() if output_dir else None
            res_kf = capture_keyframe_image(
                backend=self.backend,
                window=window,
                label=label or "keyframe",
                output_dir=out_path,
                max_width=max_width,
                grid=grid,
                caption=caption,
            )
            return ActionResult(
                ok=bool(res_kf.get("ok")),
                action="record_keyframe",
                delivery_used="background",
                message=(
                    f"Saved keyframe PNG: {res_kf['keyframe']['path']}"
                    if res_kf.get("ok")
                    else str(res_kf.get("error") or "record_keyframe failed")
                ),
                details=res_kf.get("keyframe", res_kf),
                error_code=None if res_kf.get("ok") else "record_keyframe_failed",
            )

        if act_name == "record_stop":
            res_stop = stop_recording_worker()
            return ActionResult(
                ok=bool(res_stop.get("ok")),
                action="record_stop",
                delivery_used="background",
                message=(
                    f"Recording finished: {res_stop.get('session_dir')}"
                    if res_stop.get("ok")
                    else str(res_stop.get("error") or "record_stop failed")
                ),
                details=res_stop,
                error_code=None if res_stop.get("ok") else "record_stop_failed",
            )

        if act_name == "record_caption":
            res_cap = add_caption(text or label or "")
            return ActionResult(
                ok=bool(res_cap.get("ok")),
                action="record_caption",
                delivery_used="background",
                message=f"Caption added: {res_cap.get('caption')}" if res_cap.get("ok") else str(res_cap.get("error")),
                details=res_cap,
                error_code=None if res_cap.get("ok") else str(res_cap.get("error")),
            )

        if act_name == "ghost_cursor":
            val = (state or text or "").strip().lower()
            if val in {"on", "true", "1", "enable"}:
                res_gc = set_ghost_cursor_enabled(True)
            elif val in {"off", "false", "0", "disable"}:
                res_gc = set_ghost_cursor_enabled(False)
            elif val == "toggle":
                res_gc = set_ghost_cursor_enabled(not get_ghost_cursor_enabled())
            else:
                res_gc = {"ok": True, "ghost_cursor": get_ghost_cursor_enabled()}
            return ActionResult(
                ok=True,
                action="ghost_cursor",
                delivery_used="background",
                message=f"Ghost cursor is {'ON' if res_gc['ghost_cursor'] else 'OFF'}.",
                details=res_gc,
            )

        if act_name == "hud_overlay":
            want = str(state or text or "").strip().lower()
            if want in {"on", "true", "1", "enable"}:
                res_hud = set_hud_enabled(True)
            elif want in {"off", "false", "0", "disable"}:
                res_hud = set_hud_enabled(False)
            else:
                res_hud = {"ok": True, "hud_overlay": get_hud_enabled()}
            return ActionResult(
                ok=True,
                action="hud_overlay",
                delivery_used="background",
                message=f"Click-through HUD overlay is {'ON' if res_hud['hud_overlay'] else 'OFF'} (zero idle CPU).",
                details=res_hud,
            )

        if act_name == "media_export":
            res_exp = export_session(
                preset or "github-gif",
                session_dir=mopts.get("session_dir"),
                input_path=mopts.get("input_path"),
                output_dir=output_dir,
                dry_run=dry_run,
            )
            summary = ", ".join(
                f"{e.get('preset')}: {'ok' if e.get('ok') else 'FAIL ' + '; '.join(e.get('issues') or [str(e.get('error'))])}"
                for e in res_exp.get("exports", [])
            )
            return ActionResult(
                ok=bool(res_exp.get("ok")),
                action="media_export",
                delivery_used="background",
                message=summary or str(res_exp.get("error")),
                details=res_exp,
                error_code=None if res_exp.get("ok") else "media_export_failed",
            )

        if self.backend.is_emergency_stop_pressed():
            return ActionResult(
                ok=False,
                action=act_name,
                error_code="emergency_stop",
                message="Aborted: ESC emergency stop key is currently pressed.",
            )

        rate_err = self.guard.check_rate_limit(act_name)
        if rate_err:
            return ActionResult(
                ok=False,
                action=act_name,
                error_code="rate_limited",
                message=rate_err,
            )

        # --- Rich Clipboard ---
        if act_name == "clipboard":
            op = clipboard_op_name or ("set_files" if files else ("set_image" if image_path else ("set_text" if text is not None else "get_text")))
            if op == "set_text" and self.guard.get_user_policy().confirm_text_input and not allow_dangerous:
                return ActionResult(
                    ok=False,
                    action="clipboard",
                    error_code="blocked_policy_text_input",
                    message="Blocked clipboard set_text by user policy (confirm_text_input=true). Pass allow_dangerous=true after confirmation.",
                )
            try:
                res = clipboard_op(op, text=text, files=files, image_path=image_path)
            except Exception as exc:
                return ActionResult(ok=False, action="clipboard", error_code="clipboard_error", message=str(exc))
            if res.ok and op in {"set_text", "set_files", "set_image"}:
                rec = self.recorder.record_step("clipboard", {"clipboard_op_name": op, "text": text, "files": files, "image_path": image_path})
                if rec:
                    res.details["_replay_step"] = rec
            return res

        # --- Capture Icon Template ---
        if act_name == "capture_template":
            if not template_name or not region:
                return ActionResult(
                    ok=False,
                    action="capture_template",
                    error_code="invalid_args",
                    message="Provide 'template_name' and 'region': {x, y, width, height} (physical screen pixels).",
                )
            reg = Rect(int(region["x"]), int(region["y"]), int(region["width"]), int(region["height"]))
            win = self.backend.resolve_window(window, self.store.resolve_window_ref) if window is not None else None
            if win:
                self._assign_ref(win)
            img, origin = self.backend.capture_image(window=win, region=reg, background_capture=True)
            try:
                saved = save_template_crop(img, origin, reg, template_name, template_dir=self.template_dir)
            except Exception as exc:
                return ActionResult(ok=False, action="capture_template", error_code="invalid_args", message=str(exc))
            return ActionResult(
                ok=True,
                action="capture_template",
                delivery_used="background",
                message=f"Saved template '{saved.name}' ({reg.width}x{reg.height}).",
                details={"template_path": str(saved), "template_name": saved.stem},
            )

        # --- Wait Until Frame Stable ---
        if act_name == "wait_until_stable":
            win = self.backend.resolve_window(window, self.store.resolve_window_ref)
            if win is None:
                return ActionResult(ok=False, action="wait_until_stable", error_code="window_not_found", message=f"Could not match window '{window}'.")
            self._assign_ref(win)
            reg = Rect(int(region["x"]), int(region["y"]), int(region["width"]), int(region["height"])) if region else None
            need_stable_sec = max(0.2, min(10.0, stable_ms / 1000.0))
            deadline = time.monotonic() + max(0.5, min(60.0, timeout_sec))
            t_start = time.monotonic()
            prev_hash: str | None = None
            stable_since: float | None = None
            samples = 0

            while time.monotonic() < deadline:
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(ok=False, action="wait_until_stable", error_code="emergency_stop", message="Aborted wait_until_stable: ESC pressed.")
                img, _ = self.backend.capture_image(window=win, region=reg, background_capture=True)
                cur_hash = compute_frame_hash(img)
                samples += 1
                now = time.monotonic()
                if cur_hash == prev_hash:
                    if stable_since is None:
                        stable_since = now
                    elif (now - stable_since) >= need_stable_sec:
                        elapsed_ms = round((now - t_start) * 1000, 1)
                        res = ActionResult(
                            ok=True,
                            action="wait_until_stable",
                            delivery_used="background",
                            message=f"Window [{win.ref}] stabilized for {stable_ms}ms (elapsed={elapsed_ms}ms, samples={samples}).",
                            details={"elapsed_ms": elapsed_ms, "samples": samples},
                        )
                        self.recorder.record_step("wait_until_stable", {"stable_ms": stable_ms, "timeout_sec": timeout_sec}, window=win)
                        return res
                else:
                    prev_hash = cur_hash
                    stable_since = now
                time.sleep(0.18)

            return ActionResult(
                ok=False,
                action="wait_until_stable",
                error_code="timeout",
                message=f"Window [{win.ref}] did not stabilize for {stable_ms}ms within {timeout_sec}s (samples={samples}).",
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
                    doc = self.macros.save(name=macro_name, steps=recorded, description=macro_description, params=macro_params)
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
                doc = self.macros.save(name=macro_name, steps=steps, description=macro_description, params=macro_params)
            except ValueError as exc:
                return ActionResult(ok=False, action="macro_save", error_code="invalid_args", message=str(exc))
            return ActionResult(
                ok=True,
                action="macro_save",
                delivery_used="none",
                message=f"Saved macro v{doc['version']} '{doc['name']}' ({len(doc['steps'])} steps).",
                details={"macro": doc["name"], "version": doc["version"], "params": doc["params"], "path": str(self.macros.directory / f"{doc['name']}.json")},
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

        if act_name == "macro_compile":
            entries = self.audit.query_replayable(limit=max(1, min(200, int(audit_limit))), window=str(window) if window is not None else None)
            c_steps, c_params = compile_macro_from_audit(entries, parameterize=parameterize)
            if not c_steps:
                return ActionResult(
                    ok=False,
                    action="macro_compile",
                    error_code="empty_compile",
                    message="No replayable successful actions found in recent audit log to compile.",
                )
            if dry_run or not macro_name:
                return ActionResult(
                    ok=True,
                    action="macro_compile",
                    delivery_used="none",
                    message=f"Compiled {len(c_steps)} step(s) from {len(entries)} audit entries (preview only; pass macro_name with dry_run=false to save).",
                    details={
                        "steps_count": len(c_steps),
                        "params": c_params,
                        "source_entries": len(entries),
                        "steps": json.dumps(c_steps, ensure_ascii=False),
                    },
                )
            try:
                doc = self.macros.save(
                    name=macro_name,
                    steps=c_steps,
                    description=macro_description or f"Compiled from {len(entries)} audit entries.",
                    params=macro_params if macro_params is not None else c_params,
                )
            except ValueError as exc:
                return ActionResult(ok=False, action="macro_compile", error_code="invalid_args", message=str(exc))
            return ActionResult(
                ok=True,
                action="macro_compile",
                delivery_used="none",
                message=f"Compiled and saved macro v{doc['version']} '{doc['name']}' ({len(doc['steps'])} steps).",
                details={
                    "macro": doc["name"],
                    "version": doc["version"],
                    "params": doc["params"],
                    "source_entries": len(entries),
                    "path": str(self.macros.directory / f"{doc['name']}.json"),
                },
            )

        if act_name == "macro_run":
            if not macro_name:
                return ActionResult(ok=False, action="macro_run", error_code="invalid_args", message="Provide 'macro_name' for macro_run.")
            try:
                doc = self.macros.load(macro_name)
                rendered = render_steps(doc.get("steps", []), variables=vars, required_params=doc.get("params", []))
            except (FileNotFoundError, ValueError) as exc:
                code = str(exc).split(":", 1)[0] if ":" in str(exc) else "macro_error"
                return ActionResult(ok=False, action="macro_run", error_code=code, message=str(exc))

            start_idx = max(0, int(start_step or 0))
            if start_idx > len(rendered):
                return ActionResult(
                    ok=False,
                    action="macro_run",
                    error_code="invalid_args",
                    message=f"start_step={start_idx} exceeds macro length ({len(rendered)} steps).",
                )

            if dry_run:
                return ActionResult(
                    ok=True,
                    action="macro_run",
                    delivery_used="dry_run",
                    message=f"[DRY-RUN] Macro '{macro_name}' expanded to {len(rendered)} steps (from step {start_idx}; nothing executed).",
                    details={
                        "dry_run": True,
                        "start_step": start_idx,
                        "rendered_steps": json.dumps(rendered[start_idx:], ensure_ascii=False),
                    },
                )

            logs: list[str] = []
            for idx in range(start_idx, len(rendered)):
                step = rendered[idx]
                if self.backend.is_emergency_stop_pressed():
                    return ActionResult(
                        ok=False,
                        action="macro_run",
                        error_code="emergency_stop",
                        message=f"Macro '{macro_name}' aborted at step {idx}: ESC pressed.",
                        details={"completed_steps": idx, "logs": logs},
                    )
                step_res, tag = self._run_step_with_v2_controls(
                    step,
                    allow_dangerous=allow_dangerous,
                    ocr_engine=ocr_engine,
                    _audit_root=False,
                )
                healed_note = f" [healed:{step_res.details['healed_via']}]" if isinstance(step_res.details, dict) and step_res.details.get("healed_via") else ""
                logs.append(f"step[{idx}] {step.get('action')}: {tag} ({step_res.delivery_used}){healed_note}")
                if not step_res.ok:
                    return ActionResult(
                        ok=False,
                        action="macro_run",
                        delivery_used=step_res.delivery_used,
                        error_code=step_res.error_code or "macro_step_failed",
                        message=f"Macro '{macro_name}' stopped at step {idx}: {step_res.message}",
                        details={
                            "completed_steps": idx,
                            "logs": logs,
                            "breakpoint": {
                                "macro_name": macro_name,
                                "failed_step": idx,
                                "next_start_step": idx,
                                "total_steps": len(rendered),
                                "step_action": step.get("action"),
                                "error_code": step_res.error_code or "macro_step_failed",
                                "message": step_res.message,
                                "resume_hint": f"Resolve step {idx} and resume with macro_run(macro_name='{macro_name}', start_step={idx}).",
                            },
                        },
                    )
            return ActionResult(
                ok=True,
                action="macro_run",
                delivery_used="mixed",
                message=f"Macro '{macro_name}' completed steps {start_idx}..{len(rendered) - 1} ({len(rendered)} total).",
                details={"start_step": start_idx, "logs": logs},
            )

        # --- Batch execution (also supports v2 condition/retries/on_error!) ---
        if act_name == "batch":
            if not steps:
                return ActionResult(ok=False, action="batch", error_code="invalid_args", message="Provide non-empty 'steps' list.")
            if dry_run:
                return ActionResult(
                    ok=True,
                    action="batch",
                    delivery_used="dry_run",
                    message=f"[DRY-RUN] Batch contains {len(steps)} step(s) (nothing executed).",
                    details={"dry_run": True, "steps_count": len(steps), "steps": json.dumps(steps, ensure_ascii=False)},
                )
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
                res, tag = self._run_step_with_v2_controls(
                    step,
                    allow_dangerous=allow_dangerous,
                    ocr_engine=ocr_engine,
                    _audit_root=False,
                )
                logs.append(f"step[{idx}] {step.get('action')}: {tag} ({res.delivery_used})")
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

        # --- One-shot semantic / template find_and_act ---
        if act_name == "find_and_act":
            target_sig = f"find:{window}|{query}|{template_path}|{control_type}|{sub_action}"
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
                template_path=template_path,
                threshold=threshold,
                allow_dangerous=allow_dangerous,
                anchors=anchors,
                dry_run=dry_run,
                verify_after=verify_after,
            )
            if res.ok and not dry_run:
                rec = self.recorder.record_step(
                    "find_and_act",
                    {
                        "sub_action": sub_action,
                        "query": query,
                        "template_path": template_path,
                        "threshold": threshold if template_path else None,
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
                if rec:
                    res.details["_replay_step"] = rec
            return res

        if act_name == "launch_app":
            if not command:
                return ActionResult(ok=False, action="launch_app", error_code="invalid_args", message="Missing 'command' for launch_app.")
            if os.environ.get("OMNI_DESKTOP_DISABLE_LAUNCH", "").strip().lower() in {"1", "true", "yes"}:
                return ActionResult(
                    ok=False,
                    action="launch_app",
                    error_code="launch_disabled",
                    message="launch_app is disabled by OMNI_DESKTOP_DISABLE_LAUNCH.",
                )
            allow_launch_env = os.environ.get("OMNI_DESKTOP_ALLOW_LAUNCH", "").strip().lower() in {"1", "true", "yes"}
            if not allow_dangerous and not allow_launch_env:
                return ActionResult(
                    ok=False,
                    action="launch_app",
                    error_code="launch_disabled",
                    message="launch_app is gated by default in MCP mode. Pass allow_dangerous=true or set OMNI_DESKTOP_ALLOW_LAUNCH=1 after user confirmation.",
                )
            cmd_blk = self.guard.check_launch_command(command, allow_dangerous=allow_dangerous)
            if cmd_blk:
                return ActionResult(ok=False, action="launch_app", error_code="blocked_dangerous_command", message=cmd_blk)
            res = self.backend.launch_app(command, args=args)
            if res.ok:
                self.recorder.record_step("launch_app", {"command": command, "args": args})
            return res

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

        win, el, ocr_item, pt, snap_id, err = self._resolve_target_for_action(target, window, snapshot_id)
        if err:
            return ActionResult(ok=False, action=act_name, error_code=err.split(":", 1)[0], message=err)

        if win is not None and act_name not in {"window_focus", "window_state"}:
            prot_err = self.guard.check_protected_interaction(win.process_name, win.title, allow_dangerous=allow_dangerous)
            if prot_err:
                return ActionResult(ok=False, action=act_name, error_code="blocked_protected_window", message=prot_err)
            pol_proc_err = self.guard.check_process_policy(win.process_name, allow_dangerous=allow_dangerous)
            if pol_proc_err:
                return ActionResult(ok=False, action=act_name, error_code="blocked_policy_process", message=pol_proc_err)

        target_sig = str(target) if target is not None else (win.ref if win else "screen")
        if act_name == "type" and text is not None:
            target_sig = f"{target_sig}|text={text[:64]}"
        elif act_name == "hotkey" and keys:
            target_sig = f"{target_sig}|keys={'+'.join(keys)}"
        elif act_name == "press_key" and (key or keys):
            target_sig = f"{target_sig}|key={key or keys[0]}"
        rep_err = self.guard.check_repeat(act_name, target_sig, delivery, snap_id)
        if rep_err:
            return ActionResult(ok=False, action=act_name, error_code="repeat_suppressed", message=rep_err)

        raw_params = {
            "target": target if isinstance(target, (dict, str)) and (isinstance(target, dict) or GRID_REF_RE.fullmatch(str(target).strip())) else None,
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
            target_label = el.name if el is not None else (ocr_item.text if ocr_item is not None else None)
            label_err = self.guard.check_target_label(target_label, action=act_name, allow_dangerous=allow_dangerous)
            if label_err:
                return ActionResult(ok=False, action=act_name, error_code="blocked_sensitive_target", message=label_err)
            if dry_run:
                click_pt = pt or (el.rect.center if el is not None else (ocr_item.rect.center if ocr_item is not None else (win.rect.center if win is not None else None)))
                if click_pt is not None:
                    notify_dry_run_preview(click_pt[0], click_pt[1], label=f"DRY-RUN {act_name}: {target_label or target}")
                return ActionResult(
                    ok=True,
                    action=act_name,
                    delivery_used="dry_run",
                    message=f"[DRY-RUN] Would {act_name} '{target_label or target}' at {click_pt} (no OS input sent).",
                    details={"dry_run": True, "point": {"x": click_pt[0], "y": click_pt[1]} if click_pt else None, "matched_label": target_label},
                )
            pre_hash = None
            if verify_after and win is not None:
                try:
                    pre_img, _ = self.backend.capture_image(window=win, background_capture=True)
                    pre_hash = compute_frame_hash(pre_img)
                except Exception:
                    pre_hash = None
            button = "right" if act_name == "right_click" else "left"
            clicks = 2 if act_name == "double_click" else 1
            t_act = time.time()
            res = self.backend.click(win, el, pt, button=button, clicks=clicks, delivery=delivery, restore_focus=restore_focus)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            elif res.ok:
                if verify_after and win is not None and pre_hash is not None:
                    try:
                        time.sleep(0.12)
                        post_img, _ = self.backend.capture_image(window=win, background_capture=True)
                        res.details["ui_changed"] = compute_frame_hash(post_img) != pre_hash
                    except Exception:
                        pass
                self._emit(act_name, t_act, res, el, pt)
                rec = self.recorder.record_step(act_name, raw_params, window=win, element=el, ocr_item=ocr_item)
                if rec:
                    res.details["_replay_step"] = rec
            return res

        if act_name == "move":
            if pt is None:
                return ActionResult(ok=False, action="move", error_code="invalid_args", message="Provide target ref or {x,y} for move.")
            t_act = time.time()
            res = self.backend.move_mouse(pt[0], pt[1])
            if res.ok:
                self._emit("move", t_act, res, el, pt)
                self.recorder.record_step("move", raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "drag":
            if pt is None or not to:
                return ActionResult(ok=False, action="drag", error_code="invalid_args", message="Provide start 'target' and destination 'to': {x, y}.")
            res = self.backend.drag(pt, (int(to["x"]), int(to["y"])), duration_ms=duration_ms)
            if res.ok:
                # drag events are stamped at release; the overlay back-dates the press by duration_ms
                self._emit("drag", time.time(), res, None, pt, to=(int(to["x"]), int(to["y"])), duration_ms=duration_ms)
                self.recorder.record_step("drag", raw_params, window=win)
            return res

        if act_name == "scroll":
            t_act = time.time()
            res = self.backend.scroll(win, el, pt, delta=delta, horizontal=horizontal, delivery=delivery, restore_focus=restore_focus)
            if res.ok:
                self._emit("scroll", t_act, res, el, pt or (win.rect.center if win else None))
                self.recorder.record_step("scroll", raw_params, window=win, element=el, ocr_item=ocr_item)
            return res

        if act_name == "type":
            if text is None:
                return ActionResult(ok=False, action="type", error_code="invalid_args", message="Provide 'text' for type action.")
            if self.guard.get_user_policy().confirm_text_input and not allow_dangerous:
                return ActionResult(
                    ok=False,
                    action="type",
                    error_code="blocked_policy_text_input",
                    message="Blocked text input by user policy (confirm_text_input=true). Pass allow_dangerous=true after confirmation.",
                )
            if dry_run:
                type_pt = pt or (el.rect.center if el is not None else (win.rect.center if win is not None else None))
                if type_pt is not None:
                    notify_dry_run_preview(type_pt[0], type_pt[1], label=f"DRY-RUN type ({len(text)} chars)")
                return ActionResult(
                    ok=True,
                    action="type",
                    delivery_used="dry_run",
                    message=f"[DRY-RUN] Would type {len(text)} char(s) into {target or (win.ref if win else 'active focus')} (no OS input sent).",
                    details={"dry_run": True, "text_chars": len(text)},
                )
            pre_hash = None
            if verify_after and win is not None:
                try:
                    pre_img, _ = self.backend.capture_image(window=win, background_capture=True)
                    pre_hash = compute_frame_hash(pre_img)
                except Exception:
                    pre_hash = None
            t_act = time.time()
            res = self.backend.type_text(win, el, text=text, clear_first=clear_first, delivery=delivery, restore_focus=restore_focus, verify=verify)
            if res.error_code == "stale_element_token" and win:
                self.store.invalidate_window(win.handle)
            elif res.ok:
                if verify_after and win is not None and pre_hash is not None:
                    try:
                        time.sleep(0.12)
                        post_img, _ = self.backend.capture_image(window=win, background_capture=True)
                        res.details["ui_changed"] = compute_frame_hash(post_img) != pre_hash
                    except Exception:
                        pass
                self._emit("type", t_act, res, el, pt, text=text)
                rec = self.recorder.record_step("type", raw_params, window=win, element=el, ocr_item=ocr_item)
                if rec:
                    res.details["_replay_step"] = rec
            return res

        if act_name == "press_key":
            k = key or (keys[0] if keys else None)
            if not k:
                return ActionResult(ok=False, action="press_key", error_code="invalid_args", message="Provide 'key' for press_key.")
            key_blk = self.guard.check_key(k, allow_dangerous=allow_dangerous)
            if key_blk:
                return ActionResult(ok=False, action="press_key", error_code="blocked_dangerous_key", message=key_blk)
            t_act = time.time()
            res = self.backend.press_key(win, key=k, restore_focus=restore_focus)
            if res.ok:
                self._emit("press_key", t_act, res, None, None, keys=[k])
                rec = self.recorder.record_step("press_key", {"key": k}, window=win)
                if rec:
                    res.details["_replay_step"] = rec
            return res

        if act_name == "hotkey":
            if not keys or len(keys) == 0:
                return ActionResult(ok=False, action="hotkey", error_code="invalid_args", message="Provide 'keys' list for hotkey (e.g. ['ctrl', 's']).")
            blk = self.guard.check_hotkey(keys, allow_dangerous=allow_dangerous)
            if blk:
                return ActionResult(ok=False, action="hotkey", error_code="blocked_dangerous_hotkey", message=blk)
            t_act = time.time()
            res = self.backend.hotkey(win, keys=keys, restore_focus=restore_focus)
            if res.ok:
                self._emit("hotkey", t_act, res, None, None, keys=list(keys))
                rec = self.recorder.record_step("hotkey", {"keys": keys}, window=win)
                if rec:
                    res.details["_replay_step"] = rec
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
                "wait_until_stable, find_and_act, capture_template, clipboard, batch, "
                "macro_record_start, macro_record_stop, macro_save, macro_run, macro_delete."
            ),
        )

    def act_and_observe(
        self,
        *,
        observe_after: str = "none",
        settle_ms: int = 250,
        background_capture: bool = True,
        capture_engine: str = "auto",
        **act_kwargs: Any,
    ) -> list[types.TextContent | types.ImageContent]:
        res = self.act(**act_kwargs)
        obs_mode = (observe_after or "none").strip().lower()
        if not res.ok or obs_mode == "none":
            return [types.TextContent(type="text", text=res.to_text())]

        wait_sec = max(0.0, min(5.0, settle_ms / 1000.0))
        if wait_sec > 0:
            time.sleep(wait_sec)

        obs_window = act_kwargs.get("window")
        if obs_window is None and isinstance(act_kwargs.get("target"), str) and ":" in act_kwargs["target"]:
            cand_prefix = act_kwargs["target"].split(":", 1)[0]
            if cand_prefix.lower() != "grid":
                obs_window = cand_prefix

        use_diff = obs_mode == "diff"
        real_mode = "tree" if use_diff else obs_mode
        ocr_eng = act_kwargs.get("ocr_engine", "auto")

        obs_blocks = self.observe(
            mode=real_mode,
            window=obs_window,
            diff=use_diff,
            ocr_engine=ocr_eng,
            background_capture=background_capture,
            capture_engine=capture_engine,
        )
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
        if cmd == "audit":
            return json.dumps(self.audit.recent(limit=20), ensure_ascii=False, indent=2)
        if cmd == "media_doctor":
            report = media_doctor()
            report["presets"] = {name: p.description for name, p in PRESETS.items()}
            return json.dumps(report, ensure_ascii=False, indent=2)
        if cmd == "recordings":
            return json.dumps(
                {
                    "active": get_recording_status(),
                    **list_recordings(),
                },
                ensure_ascii=False,
                indent=2,
            )

        macro_list = self.macros.list_macros()
        audit_summary = self.audit.recent(limit=5)
        payload = {
            "version": __version__,
            "backend": self.backend.health(),
            "snapshots": self.store.summary(),
            "macros": {
                "count": len(macro_list),
                "recording": self.recorder.is_recording,
                "directory": str(self.macros.directory),
            },
            "audit": {
                "log_path": audit_summary["log_path"],
                "total": audit_summary["total"],
                "ok_count": audit_summary["ok_count"],
                "error_count": audit_summary["error_count"],
            },
            "recording": get_recording_status(),
            "ghost_cursor": get_ghost_cursor_enabled(),
            "hud_overlay": get_hud_enabled(),
            "safety": self.guard.describe_policy(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def build_mcp_server(controller: OmniDesktopController | None = None) -> MCPServer:
    ctrl = controller or OmniDesktopController()
    server = MCPServer(
        name="omni-desktop-mcp",
        version=__version__,
        instructions=(
            "Industrial desktop automation with 3 stable tools: desktop_observe, desktop_act, desktop_status. "
            "Minimize round-trips: use desktop_act(action='find_and_act', window=..., query=..., observe_after='diff') "
            "or action='batch' / Macro v2 playbooks (macro_save / macro_run with condition/retries/on_error). "
            "For icon-only toolbars use template_path or grid=true ('grid:A1'); for slow renders use wait_until_stable; "
            "for multi-file paste into apps use action='clipboard' (set_files / set_image). "
            "Always prefer a dedicated CLI, API, or Skill when one exists for the target application."
        ),
    )

    @server.tool(
        name="desktop_observe",
        description=(
            "Observe desktop state: list windows (mode='windows'), fast COM UIA tree (mode='tree', diff=true), "
            "adaptive RapidOCR/WinRT OCR (mode='ocr'), UIA+OCR (mode='hybrid'), or annotated screenshot (mode='screenshot'). "
            "Supports background PrintWindow / WGC single-window capture (capture_engine=auto|wgc|printwindow|screen), OpenCV multi-scale template_path matching, SoM grid=true overlay, and zoom_scale."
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
        capture_engine: Literal["auto", "wgc", "printwindow", "screen"] = "auto",
        region: dict[str, int] | None = None,
        template_path: str | None = None,
        threshold: float = 0.82,
        grid: bool = False,
        grid_cols: int = 8,
        grid_rows: int = 6,
        zoom_scale: float = 1.0,
    ) -> list[types.TextContent | types.ImageContent]:
        return ctrl.observe(
            mode=mode,
            window=window,
            diff=diff,
            max_elements=max_elements,
            ocr_lang=ocr_lang,
            ocr_engine=ocr_engine,
            include_image=include_image,
            annotate=annotate,
            background_capture=background_capture,
            capture_engine=capture_engine,
            region=region,
            template_path=template_path,
            threshold=threshold,
            grid=grid,
            grid_cols=grid_cols,
            grid_rows=grid_rows,
            zoom_scale=zoom_scale,
        )

    @server.tool(
        name="desktop_act",
        description=(
            "Execute desktop actions with 3-tier smart hybrid delivery, Macro v2 playbooks, wait_until_stable, "
            "icon template_path matching, SoM grid:<cell> clicks, rich clipboard (set_files/set_image/get_text/set_text), "
            "and merged observe_after='diff|tree|ocr|hybrid|screenshot'. "
            "Demo Studio: record_start (fps<=30, WGC capture, synthetic cursor/click/key overlay; "
            "media_options={capture: auto|window|screen|printwindow, overlay, zoom, max_duration_sec}; "
            "preset='github-gif,bilibili,...'), record_caption(text), record_keyframe, record_stop, "
            "media_export(preset, media_options={session_dir|input_path})."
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
            "wait_until_stable",
            "find_and_act",
            "capture_template",
            "clipboard",
            "batch",
            "macro_record_start",
            "macro_record_stop",
            "macro_save",
            "macro_run",
            "macro_delete",
            "macro_compile",
            "record_start",
            "record_keyframe",
            "record_caption",
            "record_stop",
            "media_export",
            "ghost_cursor",
            "hud_overlay",
        ],
        target: str | dict[str, int] | None = None,
        window: str | int | None = None,
        snapshot_id: str | None = None,
        delivery: Literal["auto", "background", "postmessage", "foreground"] = "auto",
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
        stable_ms: int = 800,
        region: dict[str, int] | None = None,
        template_path: str | None = None,
        template_name: str | None = None,
        threshold: float = 0.82,
        clipboard_op: Literal["get_text", "set_text", "get_files", "set_files", "set_image"] | None = None,
        files: list[str] | None = None,
        image_path: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        verify: bool = True,
        allow_dangerous: bool = False,
        observe_after: Literal["none", "diff", "tree", "ocr", "hybrid", "screenshot"] = "none",
        settle_ms: int = 250,
        background_capture: bool = True,
        capture_engine: Literal["auto", "wgc", "printwindow", "screen"] = "auto",
        ocr_engine: Literal["auto", "rapidocr", "winrt"] = "auto",
        macro_name: str | None = None,
        macro_description: str = "",
        macro_params: list[str] | None = None,
        vars: dict[str, Any] | None = None,
        dry_run: bool = False,
        fps: int = 15,
        max_width: int = 1280,
        record_format: Literal["gif", "mp4", "both"] = "both",
        output_dir: str | None = None,
        label: str | None = None,
        caption: bool = False,
        grid: bool = False,
        preset: str | None = None,
        media_options: dict[str, Any] | None = None,
        anchors: dict[str, Any] | None = None,
        start_step: int = 0,
        verify_after: bool = False,
        audit_limit: int = 40,
        parameterize: bool = True,
    ) -> list[types.TextContent | types.ImageContent]:
        return ctrl.act_and_observe(
            observe_after=observe_after,
            settle_ms=settle_ms,
            background_capture=background_capture,
            capture_engine=capture_engine,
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
            stable_ms=stable_ms,
            region=region,
            template_path=template_path,
            template_name=template_name,
            threshold=threshold,
            clipboard_op_name=clipboard_op,
            files=files,
            image_path=image_path,
            steps=steps,
            verify=verify,
            allow_dangerous=allow_dangerous,
            ocr_engine=ocr_engine,
            macro_name=macro_name,
            macro_description=macro_description,
            macro_params=macro_params,
            vars=vars,
            dry_run=dry_run,
            fps=fps,
            max_width=max_width,
            record_format=record_format,
            output_dir=output_dir,
            label=label,
            caption=caption,
            grid=grid,
            preset=preset,
            media_options=media_options,
            anchors=anchors,
            start_step=start_step,
            verify_after=verify_after,
            audit_limit=audit_limit,
            parameterize=parameterize,
        )

    @server.tool(
        name="desktop_status",
        description="Inspect Omni-Desktop-MCP health, vision/OCR capabilities, saved macros ('macros'), Demo Studio recordings ('recordings'), FFmpeg/encoder/capture readiness and platform presets ('media_doctor'), JSONL audit log ('audit'), safety policy ('policy'), or reset guards.",
    )
    def desktop_status(
        command: Literal["health", "policy", "macros", "recordings", "media_doctor", "audit", "reset_guard", "clear_snapshots"] = "health",
    ) -> str:
        return ctrl.status(command=command)

    return server


def run_http_server(
    host: str,
    port: int,
    token: str | None = None,
    allow_ips: str | None = None,
    no_auth: bool = False,
    controller: OmniDesktopController | None = None,
) -> None:
    import uvicorn

    ctrl = controller or OmniDesktopController()
    srv = build_mcp_server(ctrl)
    policy = resolve_http_auth_config(host=host, token=token, allow_ips=allow_ips, no_auth=no_auth)

    starlette_app = srv.streamable_http_app(streamable_http_path="/mcp", host=host)
    asgi_app = wrap_asgi_with_auth(starlette_app, policy, audit_logger=ctrl.audit)

    if policy.require_auth:
        origin_msg = "auto-generated ephemeral token" if policy.token_generated else "configured token"
        print(
            f"[omni-desktop-mcp] Streamable HTTP listening on http://{host}:{port}/mcp ({origin_msg}; Authorization: Bearer {policy.token})",
            file=sys.stderr,
            flush=True,
        )
    else:
        print(
            f"[omni-desktop-mcp] WARNING: Streamable HTTP listening on http://{host}:{port}/mcp WITHOUT authentication (--no-auth).",
            file=sys.stderr,
            flush=True,
        )
    if policy.allow_networks:
        print(
            f"[omni-desktop-mcp] IP allowlist active: {', '.join(str(n) for n in policy.allow_networks)}",
            file=sys.stderr,
            flush=True,
        )

    uvicorn.run(asgi_app, host=host, port=port, log_level="warning")


def main() -> None:
    parser = argparse.ArgumentParser(description="Omni-Desktop-MCP cross-platform desktop control server")
    parser.add_argument("--http", action="store_true", help="Serve over Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port (default: 8765)")
    parser.add_argument("--token", default=None, help="Bearer token for HTTP mode (default: OMNI_DESKTOP_TOKEN or auto-generated)")
    parser.add_argument("--allow-ips", default=None, help="Comma-separated CIDR/IP allowlist for HTTP mode (e.g. 127.0.0.1,100.64.0.0/10)")
    parser.add_argument("--no-auth", action="store_true", help="Disable HTTP Bearer token auth (not recommended)")
    args = parser.parse_args()

    if args.http:
        run_http_server(
            host=args.host,
            port=args.port,
            token=args.token,
            allow_ips=args.allow_ips,
            no_auth=args.no_auth,
        )
    else:
        srv = build_mcp_server()
        srv.run(transport="stdio")


if __name__ == "__main__":
    main()
