"""On-demand JSON CLI bridge for the Antigravity 2.0 Sidecar UI (zero idle Python RAM)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from omni_desktop_mcp.ghost_cursor import (
    get_ghost_cursor_enabled,
    get_hud_enabled,
    set_ghost_cursor_enabled,
    set_hud_enabled,
)
from omni_desktop_mcp.macros import validate_macro_name
from omni_desktop_mcp.safety import UserPolicyConfig, load_user_policy, save_user_policy
from omni_desktop_mcp.media.ffmpeg_tools import doctor as media_doctor
from omni_desktop_mcp.media.presets import PRESETS
from omni_desktop_mcp.models import ElementNode, OcrItem, WindowInfo
from omni_desktop_mcp.recorder import (
    capture_keyframe_image,
    get_recording_status,
    list_recordings,
    start_recording_worker,
    stop_recording_worker,
)
from omni_desktop_mcp.server import OmniDesktopController


def _serialize_window(win: WindowInfo) -> dict[str, Any]:
    return {
        "ref": win.ref,
        "handle": win.handle,
        "title": win.title,
        "process_name": win.process_name,
        "pid": win.pid,
        "rect": win.rect.to_dict(),
        "is_foreground": win.is_foreground,
        "is_minimized": win.is_minimized,
        "is_maximized": win.is_maximized,
        "is_visible": win.is_visible,
        "dpi_scale": win.dpi_scale,
        "unresponsive": win.unresponsive,
    }


def _serialize_element(el: ElementNode) -> dict[str, Any]:
    return {
        "ref": el.ref,
        "control_type": el.control_type,
        "name": el.name,
        "value": el.value,
        "automation_id": el.automation_id,
        "class_name": el.class_name,
        "enabled": el.enabled,
        "focused": el.focused,
        "toggle_state": el.toggle_state,
        "selected": el.selected,
        "patterns": list(el.patterns),
        "rect": el.rect.to_dict(),
        "depth": el.depth,
    }


def _serialize_ocr(item: OcrItem) -> dict[str, Any]:
    return {
        "ref": item.ref,
        "text": item.text,
        "rect": item.rect.to_dict(),
    }


def _cmd_health(ctrl: OmniDesktopController) -> dict[str, Any]:
    health = json.loads(ctrl.status("health"))
    policy = json.loads(ctrl.status("policy"))
    return {
        "ok": True,
        "health": health,
        "policy": policy,
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
    }


def _cmd_windows(ctrl: OmniDesktopController) -> dict[str, Any]:
    t0 = time.perf_counter()
    wins = [ctrl._assign_ref(w) for w in ctrl.backend.list_windows()]
    return {
        "ok": True,
        "platform": ctrl.backend.platform_name,
        "count": len(wins),
        "windows": [_serialize_window(w) for w in wins],
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _cmd_inspect(ctrl: OmniDesktopController, args: argparse.Namespace) -> dict[str, Any]:
    t0 = time.perf_counter()
    target_window: str | int | None = args.handle if args.handle is not None else args.window
    max_elements = max(10, min(200, int(args.max_elements)))
    include_img = args.mode in {"screenshot", "hybrid"}

    blocks = ctrl.observe(
        mode=args.mode,
        window=target_window,
        include_image=include_img,
        annotate=args.annotate,
        background_capture=True,
        grid=args.grid,
        max_elements=max_elements,
    )

    text_out = ""
    image_data_uri: str | None = None
    for block in blocks:
        if block.type == "text" and not text_out:
            text_out = block.text
        elif block.type == "image" and image_data_uri is None:
            mime = getattr(block, "mime_type", None) or getattr(block, "mimeType", None) or "image/png"
            image_data_uri = f"data:{mime};base64,{block.data}"

    if text_out.startswith("[ERROR("):
        return {
            "ok": False,
            "error": text_out,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    snap = None
    resolved_win = (
        ctrl.backend.resolve_window(target_window, ctrl.store.resolve_window_ref)
        if target_window is not None
        else ctrl.backend.get_foreground_window()
    )
    if resolved_win is not None:
        snap = ctrl.store.latest_for_handle(resolved_win.handle)

    elements = [_serialize_element(e) for e in snap.elements.values()] if snap else []
    ocr_items = [_serialize_ocr(o) for o in snap.ocr_items.values()] if snap else []

    return {
        "ok": True,
        "data": {
            "snapshot_id": snap.snapshot_id if snap else None,
            "mode": snap.mode if snap else args.mode,
            "note": snap.note if snap else "",
            "truncated": snap.truncated if snap else False,
            "dpi_scale": snap.dpi_scale if snap else 1.0,
            "window": _serialize_window(snap.window) if snap else (_serialize_window(resolved_win) if resolved_win else None),
            "elements": elements,
            "ocr_items": ocr_items,
            "raw_text": text_out,
        },
        "image_data_uri": image_data_uri,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _cmd_macro_run(ctrl: OmniDesktopController, args: argparse.Namespace) -> dict[str, Any]:
    clean_name = validate_macro_name(args.name)
    try:
        parsed_vars = json.loads(args.vars_json or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid_vars_json: {exc}"}
    if not isinstance(parsed_vars, dict):
        return {"ok": False, "error": "invalid_vars_json: vars must be a JSON object"}

    res = ctrl.act(
        action="macro_run",
        macro_name=clean_name,
        vars=parsed_vars,
        dry_run=not args.execute,
    )
    return {
        "ok": res.ok,
        "result": {
            "ok": res.ok,
            "action": res.action,
            "delivery_used": res.delivery_used,
            "message": res.message,
            "error_code": res.error_code,
            "details": res.details,
        },
        "error": None if res.ok else (res.message or res.error_code or "macro_run failed"),
    }


def _cmd_macro_delete(ctrl: OmniDesktopController, args: argparse.Namespace) -> dict[str, Any]:
    clean_name = validate_macro_name(args.name)
    res = ctrl.act(action="macro_delete", macro_name=clean_name)
    return {
        "ok": res.ok,
        "result": {
            "ok": res.ok,
            "action": res.action,
            "message": res.message,
            "error_code": res.error_code,
            "details": res.details,
        },
        "error": None if res.ok else (res.message or res.error_code or "macro_delete failed"),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="On-demand JSON CLI bridge for Omni-Desktop Sidecar UI.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Return backend health, safety policy, and Python runtime info.")
    sub.add_parser("windows", help="List visible desktop windows as JSON.")

    p_inspect = sub.add_parser("inspect", help="Inspect a window (tree/screenshot/hybrid) without stealing focus.")
    p_inspect.add_argument("--window", default=None, help="Window title/process substring or ref.")
    p_inspect.add_argument("--handle", type=int, default=None, help="Exact native window handle (HWND).")
    p_inspect.add_argument("--mode", choices=["tree", "screenshot", "hybrid"], default="hybrid")
    p_inspect.add_argument("--grid", action="store_true", help="Overlay 8x6 Set-of-Mark grid on preview.")
    p_inspect.add_argument("--no-annotate", dest="annotate", action="store_false", help="Disable bounding box annotations.")
    p_inspect.set_defaults(annotate=True)
    p_inspect.add_argument("--max-elements", type=int, default=80, help="Max UIA elements (10..200).")

    p_mrun = sub.add_parser("macro-run", help="Dry-run or execute a saved Macro v2 playbook.")
    p_mrun.add_argument("--name", required=True, help="Macro playbook name.")
    p_mrun.add_argument("--vars-json", default="{}", help="JSON object of template variables.")
    p_mrun.add_argument("--execute", action="store_true", help="Actually execute steps (default is dry-run).")

    p_mdel = sub.add_parser("macro-delete", help="Delete a saved Macro v2 playbook.")
    p_mdel.add_argument("--name", required=True, help="Macro playbook name.")

    p_mcomp = sub.add_parser("macro-compile", help="Compile recent audit entries into a Macro v2 playbook.")
    p_mcomp.add_argument("--name", default=None, help="Macro name (omit or pass --dry-run to preview).")
    p_mcomp.add_argument("--window", default=None, help="Optional window filter.")
    p_mcomp.add_argument("--limit", type=int, default=40)
    p_mcomp.add_argument("--dry-run", action="store_true")
    p_mcomp.add_argument("--no-parameterize", dest="parameterize", action="store_false")
    p_mcomp.set_defaults(parameterize=True)

    p_hud = sub.add_parser("hud-overlay", help="Get or set the zero-idle click-through HUD toggle.")
    p_hud.add_argument("--state", choices=["status", "on", "off", "toggle"], default="status")

    sub.add_parser("policy-get", help="Return editable user Policy Gate config.")
    p_pset = sub.add_parser("policy-set", help="Save editable user Policy Gate config.")
    p_pset.add_argument("--policy-json", default="{}", help="JSON object matching UserPolicyConfig fields.")
    p_pset.add_argument("--reset", action="store_true")

    p_rstart = sub.add_parser("record-start", help="Start background Demo Studio window recording.")
    p_rstart.add_argument("--window", default=None)
    p_rstart.add_argument("--handle", type=int, default=None)
    p_rstart.add_argument("--fps", type=int, default=15)
    p_rstart.add_argument("--max-width", type=int, default=1280)
    p_rstart.add_argument("--format", dest="fmt", choices=["gif", "mp4", "both"], default="both")
    p_rstart.add_argument("--name", default=None)
    p_rstart.add_argument("--output-dir", default=None)
    p_rstart.add_argument("--max-duration", type=int, default=180)
    p_rstart.add_argument("--capture", choices=["auto", "window", "screen", "printwindow"], default="auto")
    p_rstart.add_argument("--no-overlay", action="store_true")
    p_rstart.add_argument("--zoom", action="store_true")
    p_rstart.add_argument("--presets", default=None)

    p_gc = sub.add_parser("ghost-cursor", help="Get or set the live desktop Ghost Cursor toggle.")
    p_gc.add_argument("--state", choices=["status", "on", "off", "toggle"], default="status")

    sub.add_parser("media-doctor", help="Check FFmpeg, hardware encoders, WGC, and available presets.")

    p_rkf = sub.add_parser("record-keyframe", help="Capture a background keyframe PNG.")
    p_rkf.add_argument("--window", default=None)
    p_rkf.add_argument("--handle", type=int, default=None)
    p_rkf.add_argument("--label", default="keyframe")
    p_rkf.add_argument("--output-dir", default=None)
    p_rkf.add_argument("--max-width", type=int, default=1600)
    p_rkf.add_argument("--grid", action="store_true")
    p_rkf.add_argument("--caption", action="store_true")

    sub.add_parser("record-stop", help="Stop active recording and export GIF/MP4/README snippet.")
    sub.add_parser("record-status", help="Return live recording status.")
    sub.add_parser("recordings", help="List saved Demo Studio recording sessions.")

    return parser


def run_cli(argv: list[str] | None = None, controller: OmniDesktopController | None = None) -> dict[str, Any]:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ghost-cursor":
        if args.state == "on":
            return set_ghost_cursor_enabled(True)
        if args.state == "off":
            return set_ghost_cursor_enabled(False)
        if args.state == "toggle":
            return set_ghost_cursor_enabled(not get_ghost_cursor_enabled())
        return {"ok": True, "ghost_cursor": get_ghost_cursor_enabled()}
    if args.command == "hud-overlay":
        if args.state == "on":
            return set_hud_enabled(True)
        if args.state == "off":
            return set_hud_enabled(False)
        if args.state == "toggle":
            return set_hud_enabled(not get_hud_enabled())
        return {"ok": True, "hud_overlay": get_hud_enabled()}
    if args.command == "policy-get":
        cfg = load_user_policy()
        return {"ok": True, "policy": cfg.to_dict()}
    if args.command == "policy-set":
        if args.reset:
            cfg = UserPolicyConfig()
        else:
            try:
                parsed = json.loads(args.policy_json or "{}")
            except json.JSONDecodeError as exc:
                return {"ok": False, "error": f"invalid_policy_json: {exc}"}
            if not isinstance(parsed, dict):
                return {"ok": False, "error": "invalid_policy_json: must be a JSON object"}
            cfg = UserPolicyConfig.from_dict(parsed)
        saved = save_user_policy(cfg)
        return {"ok": True, "path": str(saved), "policy": cfg.to_dict()}
    if args.command == "media-doctor":
        rep = media_doctor()
        rep["presets"] = {k: p.description for k, p in PRESETS.items()}
        return rep
    if args.command == "record-status":
        return get_recording_status()
    if args.command == "recordings":
        return {"active": get_recording_status(), **list_recordings()}
    if args.command == "record-stop":
        return stop_recording_worker()
    if args.command == "record-start":
        return start_recording_worker(
            window=args.window,
            handle=args.handle,
            fps=args.fps,
            max_width=args.max_width,
            fmt=args.fmt,
            name=args.name,
            output_dir=args.output_dir,
            max_duration_sec=args.max_duration,
            capture=args.capture,
            overlay=not args.no_overlay,
            zoom=args.zoom,
            presets=args.presets,
        )

    ctrl = controller or OmniDesktopController()

    if args.command == "record-keyframe":
        out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else None
        target: str | int | None = args.handle if args.handle is not None else args.window
        return capture_keyframe_image(
            backend=ctrl.backend,
            window=target,
            label=args.label,
            output_dir=out_dir,
            max_width=args.max_width,
            grid=args.grid,
            caption=args.caption,
        )
    if args.command == "health":
        return _cmd_health(ctrl)
    if args.command == "windows":
        return _cmd_windows(ctrl)
    if args.command == "inspect":
        return _cmd_inspect(ctrl, args)
    if args.command == "macro-run":
        return _cmd_macro_run(ctrl, args)
    if args.command == "macro-delete":
        return _cmd_macro_delete(ctrl, args)
    if args.command == "macro-compile":
        clean_name = validate_macro_name(args.name) if args.name else None
        res = ctrl.act(
            action="macro_compile",
            macro_name=clean_name,
            window=args.window,
            audit_limit=args.limit,
            parameterize=args.parameterize,
            dry_run=args.dry_run,
        )
        return {
            "ok": res.ok,
            "result": {
                "ok": res.ok,
                "action": res.action,
                "message": res.message,
                "error_code": res.error_code,
                "details": res.details,
            },
            "error": None if res.ok else (res.message or res.error_code or "macro_compile failed"),
        }
    return {"ok": False, "error": f"Unknown command: {args.command}"}


def main(argv: list[str] | None = None) -> int:
    try:
        payload = run_cli(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
