"""Agent-First CLI & stateful REPL for Omni-Desktop-MCP (zero MCP schema tax)."""

from __future__ import annotations

import argparse
import base64
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

from omni_desktop_mcp import __version__
from omni_desktop_mcp.ghost_cursor import (
    get_ghost_cursor_enabled,
    get_hud_enabled,
    set_ghost_cursor_enabled,
    set_hud_enabled,
)
from omni_desktop_mcp.safety import UserPolicyConfig, load_user_policy, save_user_policy
from omni_desktop_mcp.media.ffmpeg_tools import doctor as media_doctor
from omni_desktop_mcp.media.presets import PRESETS
from omni_desktop_mcp.recorder import (
    add_caption,
    capture_keyframe_image,
    diff_recordings,
    export_session,
    get_recording_status,
    inspect_recording,
    list_recordings,
    prepare_douyin_delivery,
    start_recording_worker,
    stop_recording_worker,
)
from omni_desktop_mcp.server import OmniDesktopController


def _reconfigure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _ok_envelope(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _err_envelope(code: str, message: str, hint: str = "") -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": str(code or "error"),
            "message": str(message or "Unknown error"),
            "hint": str(hint or ""),
        },
    }


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    _reconfigure_stdio()
    if as_json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _parse_region(raw: str | None) -> dict[str, int] | None:
    if not raw:
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 4:
        raise ValueError("region must be 'x,y,width,height'")
    x, y, w, h = (int(v) for v in parts)
    return {"x": x, "y": y, "width": w, "height": h}


def _parse_point(raw: str | None) -> dict[str, int] | None:
    if not raw:
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 2:
        raise ValueError("point must be 'x,y'")
    return {"x": int(parts[0]), "y": int(parts[1])}


def _parse_target(raw: str | None) -> str | dict[str, int] | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.startswith("{"):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return {k: int(v) for k, v in parsed.items()}
    if "," in text and all(p.strip().lstrip("-").isdigit() for p in text.split(",")):
        return _parse_point(text)
    return text


def _serialize_window(win: Any) -> dict[str, Any]:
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


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output strict JSON envelope to stdout.")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(common)

    parser = argparse.ArgumentParser(
        prog="omni-desktop",
        description="Agent-first CLI & REPL for Omni-Desktop-MCP (zero MCP schema tax).",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"omni-desktop {__version__}")
    sub = parser.add_subparsers(dest="_subcmd", required=False)

    # windows
    sub.add_parser("windows", parents=[common], help="List visible desktop windows.")

    # observe
    p_obs = sub.add_parser("observe", parents=[common], help="Observe window UIA tree, OCR, hybrid, or screenshot.")
    p_obs.add_argument("--mode", choices=["windows", "tree", "ocr", "screenshot", "hybrid"], default="tree")
    p_obs.add_argument("--window", default=None)
    p_obs.add_argument("--handle", type=int, default=None)
    p_obs.add_argument("--diff", action="store_true")
    p_obs.add_argument("--max-elements", type=int, default=120)
    p_obs.add_argument("--ocr-lang", choices=["auto", "zh-Hans-CN", "en-US"], default="auto")
    p_obs.add_argument("--ocr-engine", choices=["auto", "rapidocr", "winrt"], default="auto")
    p_obs.add_argument("--include-image", action="store_true")
    p_obs.add_argument("--no-annotate", dest="annotate", action="store_false")
    p_obs.set_defaults(annotate=True)
    p_obs.add_argument("--foreground", dest="background_capture", action="store_false")
    p_obs.set_defaults(background_capture=True)
    p_obs.add_argument(
        "--capture-engine",
        choices=["auto", "wgc", "printwindow", "screen"],
        default="auto",
        help="Window capture backend (auto: PrintWindow -> WGC -> screen).",
    )
    p_obs.add_argument("--region", default=None, help="x,y,width,height")
    p_obs.add_argument("--template-path", default=None)
    p_obs.add_argument("--threshold", type=float, default=0.82)
    p_obs.add_argument("--grid", action="store_true")
    p_obs.add_argument("--grid-cols", type=int, default=8)
    p_obs.add_argument("--grid-rows", type=int, default=6)
    p_obs.add_argument("--zoom-scale", type=float, default=1.0)
    p_obs.add_argument("--out-image", default=None, help="Write captured PNG image (if any) to this file path.")

    # act
    p_act = sub.add_parser("act", parents=[common], help="Execute or dry-run a desktop action.")
    p_act.add_argument("action", help="Action name (click, type, hotkey, find_and_act, wait_until_stable, macro_run, ...)")
    p_act.add_argument("--target", default=None, help="Element ref (e1), grid:C4, or x,y.")
    p_act.add_argument("--window", default=None)
    p_act.add_argument("--handle", type=int, default=None)
    p_act.add_argument("--snapshot-id", default=None)
    p_act.add_argument("--delivery", choices=["auto", "background", "postmessage", "foreground"], default="auto")
    p_act.add_argument("--no-restore-focus", dest="restore_focus", action="store_false")
    p_act.set_defaults(restore_focus=True)
    p_act.add_argument("--text", default=None)
    p_act.add_argument("--clear-first", action="store_true")
    p_act.add_argument("--keys", default=None, help="Comma-separated hotkey list, e.g. ctrl,s")
    p_act.add_argument("--key", default=None)
    p_act.add_argument("--delta", type=int, default=-3)
    p_act.add_argument("--horizontal", action="store_true")
    p_act.add_argument("--to", default=None, help="x,y destination for drag")
    p_act.add_argument("--duration-ms", type=int, default=250)
    p_act.add_argument("--state", choices=["minimize", "maximize", "restore", "close"], default=None)
    p_act.add_argument("--command", default=None)
    p_act.add_argument("--args", default=None, help="JSON array or comma-separated args for launch_app")
    p_act.add_argument("--query", default=None)
    p_act.add_argument("--control-type", default=None)
    p_act.add_argument("--match-index", type=int, default=0)
    p_act.add_argument("--sub-action", default="click")
    p_act.add_argument("--timeout-sec", type=float, default=10.0)
    p_act.add_argument("--stable-ms", type=int, default=800)
    p_act.add_argument("--region", default=None, help="x,y,width,height")
    p_act.add_argument("--template-path", default=None)
    p_act.add_argument("--template-name", default=None)
    p_act.add_argument("--threshold", type=float, default=0.82)
    p_act.add_argument("--clipboard-op", choices=["get_text", "set_text", "get_files", "set_files", "set_image"], default=None)
    p_act.add_argument("--files", default=None, help="JSON array or semicolon-separated file paths")
    p_act.add_argument("--image-path", default=None)
    p_act.add_argument("--steps-json", default=None, help="JSON array of batch/macro steps")
    p_act.add_argument("--macro-name", default=None)
    p_act.add_argument("--vars-json", default=None)
    p_act.add_argument("--observe-after", choices=["none", "diff", "tree", "ocr", "hybrid", "screenshot"], default="none")
    p_act.add_argument("--allow-dangerous", action="store_true")
    p_act.add_argument("--dry-run", action="store_true", help="Validate guardrails & target without mutating OS state.")
    p_act.add_argument("--verify-after", action="store_true", help="Capture lightweight pre/post frame hash to verify UI changed.")
    p_act.add_argument("--start-step", type=int, default=0, help="Resume macro_run starting from this 0-based step index.")
    p_act.add_argument("--audit-limit", type=int, default=40, help="Max recent audit entries for macro_compile.")
    p_act.add_argument("--no-parameterize", dest="parameterize", action="store_false", help="Disable variable parameterization during macro_compile.")
    p_act.set_defaults(parameterize=True)

    # status & doctor
    p_status = sub.add_parser("status", parents=[common], help="Inspect health, policy, macros, recordings, or audit log.")
    p_status.add_argument(
        "status_cmd",
        nargs="?",
        choices=["health", "policy", "macros", "recordings", "media_doctor", "audit", "reset_guard", "clear_snapshots"],
        default="health",
    )

    sub.add_parser("doctor", parents=[common], help="Run full desktop, FFmpeg, OCR, and external CLI diagnostics.")

    # ghost-cursor
    p_gc = sub.add_parser("ghost-cursor", parents=[common], help="Get or set the live Ghost Cursor overlay.")
    p_gc.add_argument("state", nargs="?", choices=["status", "on", "off", "toggle"], default="status")

    # hud
    p_hud = sub.add_parser("hud", parents=[common], help="Get or set the zero-idle click-through HUD overlay.")
    p_hud.add_argument("state", nargs="?", choices=["status", "on", "off", "toggle"], default="status")

    # macro
    p_macro = sub.add_parser("macro", parents=[common], help="Macro v2 listing and Audit-to-Macro compiler.")
    macro_sub = p_macro.add_subparsers(dest="macro_cmd", required=True)
    macro_sub.add_parser("list", parents=[common], help="List saved Macro v2 playbooks.")
    p_mcomp = macro_sub.add_parser("compile", parents=[common], help="Compile recent replayable audit entries into a Macro v2 playbook.")
    p_mcomp.add_argument("--name", default=None, help="Macro name to save (omit or pass --dry-run for preview only).")
    p_mcomp.add_argument("--window", default=None, help="Filter audit entries by window substring.")
    p_mcomp.add_argument("--limit", type=int, default=40, help="Max recent audit entries to inspect.")
    p_mcomp.add_argument("--description", default="", help="Optional description for the compiled macro.")
    p_mcomp.add_argument("--no-parameterize", dest="parameterize", action="store_false")
    p_mcomp.set_defaults(parameterize=True)
    p_mcomp.add_argument("--dry-run", action="store_true", help="Preview compiled steps without saving.")

    # policy
    p_pol = sub.add_parser("policy", parents=[common], help="Inspect or configure Policy Gate (~/.omni-desktop/policy.json).")
    pol_sub = p_pol.add_subparsers(dest="policy_cmd", required=True)
    pol_sub.add_parser("show", parents=[common], help="Show active Policy Gate configuration.")
    p_pset = pol_sub.add_parser("set", parents=[common], help="Update Policy Gate configuration.")
    p_pset.add_argument("--confirm-text-input", choices=["true", "false"], default=None)
    p_pset.add_argument("--blocked-processes", default=None, help="Comma-separated process names to block (empty string clears).")
    p_pset.add_argument("--allowed-processes", default=None, help="Comma-separated process allowlist (empty string clears).")
    p_pset.add_argument("--sensitive-keywords", default=None, help="Comma-separated sensitive button keywords.")
    p_pset.add_argument("--reset", action="store_true", help="Reset Policy Gate to factory defaults.")

    # media
    p_media = sub.add_parser("media", parents=[common], help="Demo Studio media inspection, presets, diff, and export.")
    media_sub = p_media.add_subparsers(dest="media_cmd", required=True)

    media_sub.add_parser("doctor", parents=[common], help="Probe FFmpeg, hardware encoders, WGC, and douyin-open-cli.")
    media_sub.add_parser("presets", parents=[common], help="List supported export presets.")

    p_mexp = media_sub.add_parser("export", parents=[common], help="Export a session or video to platform presets.")
    p_mexp.add_argument("--preset", required=True, help="Comma-separated preset names (e.g. github-gif,douyin)")
    p_mexp.add_argument("--session-dir", default=None)
    p_mexp.add_argument("--input", dest="input_path", default=None)
    p_mexp.add_argument("--output-dir", default=None)
    p_mexp.add_argument("--dry-run", action="store_true")
    p_mexp.add_argument("--deliver-douyin", action="store_true", help="Prepare guarded douyin-open-cli handoff (defaults to dry-run).")
    p_mexp.add_argument("--no-dry-run", dest="deliver_live", action="store_true", help="Disable dry-run for Douyin CLI handoff (still requires --yes).")
    p_mexp.add_argument("--yes", action="store_true", help="Explicit human authorization for external Douyin CLI handoff.")
    p_mexp.add_argument("--title", default=None)

    p_minsp = media_sub.add_parser("inspect", parents=[common], help="Inspect Preview Protocol trajectory.json for a session.")
    p_minsp.add_argument("session_dir", nargs="?", default=None)

    p_mdiff = media_sub.add_parser("diff", parents=[common], help="Compare two Demo Studio recording sessions.")
    p_mdiff.add_argument("session_a")
    p_mdiff.add_argument("session_b")

    p_mlatest = media_sub.add_parser("latest", parents=[common], help="Inspect the latest Demo Studio recording session.")
    p_mlatest.add_argument("--recordings-dir", default=None)

    # record
    p_rec = sub.add_parser("record", parents=[common], help="Control Demo Studio background recording.")
    rec_sub = p_rec.add_subparsers(dest="record_cmd", required=True)

    p_rstart = rec_sub.add_parser("start", parents=[common], help="Start background recording.")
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
    p_rstart.add_argument("--dry-run", action="store_true")

    p_rstop = rec_sub.add_parser("stop", parents=[common], help="Stop active recording and write trajectory.json.")
    p_rstop.add_argument("--timeout", type=float, default=300.0)
    p_rstop.add_argument("--dry-run", action="store_true")

    rec_sub.add_parser("status", parents=[common], help="Show active recording status.")

    p_rkf = rec_sub.add_parser("keyframe", parents=[common], help="Capture a keyframe PNG.")
    p_rkf.add_argument("--window", default=None)
    p_rkf.add_argument("--handle", type=int, default=None)
    p_rkf.add_argument("--label", default="keyframe")
    p_rkf.add_argument("--output-dir", default=None)
    p_rkf.add_argument("--max-width", type=int, default=1600)
    p_rkf.add_argument("--grid", action="store_true")
    p_rkf.add_argument("--caption", action="store_true")
    p_rkf.add_argument("--dry-run", action="store_true")

    p_rcap = rec_sub.add_parser("caption", parents=[common], help="Append a step caption to active recording.")
    p_rcap.add_argument("text")
    p_rcap.add_argument("--dry-run", action="store_true")

    p_rlist = rec_sub.add_parser("list", parents=[common], help="List saved recording sessions.")
    p_rlist.add_argument("--limit", type=int, default=20)

    # ui
    p_ui = sub.add_parser("ui", parents=[common], help="Launch the local visual workbench UI.")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8780)
    p_ui.add_argument("--no-open", action="store_true", help="Do not auto-open browser.")

    return parser


def _dispatch(args: argparse.Namespace, ctrl: OmniDesktopController | None = None) -> tuple[int, dict[str, Any]]:
    cmd = getattr(args, "_subcmd", None)
    if cmd == "doctor":
        c = ctrl or OmniDesktopController()
        rep = media_doctor()
        rep["presets"] = {k: p.description for k, p in PRESETS.items()}
        health = json.loads(c.status("health"))
        return 0, _ok_envelope({
            "version": __version__,
            "backend": health.get("backend"),
            "media": rep,
            "safety": health.get("safety"),
            "ghost_cursor": health.get("ghost_cursor"),
            "hud_overlay": health.get("hud_overlay"),
        })

    if cmd == "ui":
        from omni_desktop_mcp.workbench import serve_workbench

        rc = serve_workbench(host=args.host, port=args.port, open_browser=not args.no_open)
        return rc, _ok_envelope({"ui_stopped": True})

    if cmd == "ghost-cursor":
        st = args.state
        if st == "on":
            res = set_ghost_cursor_enabled(True)
        elif st == "off":
            res = set_ghost_cursor_enabled(False)
        elif st == "toggle":
            res = set_ghost_cursor_enabled(not get_ghost_cursor_enabled())
        else:
            res = {"ok": True, "ghost_cursor": get_ghost_cursor_enabled()}
        return 0, _ok_envelope(res)

    if cmd == "hud":
        st = args.state
        if st == "on":
            res = set_hud_enabled(True)
        elif st == "off":
            res = set_hud_enabled(False)
        elif st == "toggle":
            res = set_hud_enabled(not get_hud_enabled())
        else:
            res = {"ok": True, "hud_overlay": get_hud_enabled()}
        return 0, _ok_envelope(res)

    if cmd == "macro":
        c = ctrl or OmniDesktopController()
        if args.macro_cmd == "list":
            return 0, _ok_envelope({"macros": c.macros.list_macros(), "macro_dir": str(c.macros.directory)})
        if args.macro_cmd == "compile":
            res = c.act(
                action="macro_compile",
                macro_name=args.name,
                macro_description=args.description,
                window=args.window,
                audit_limit=args.limit,
                parameterize=args.parameterize,
                dry_run=args.dry_run,
            )
            if not res.ok:
                return 1, _err_envelope(res.error_code or "compile_failed", res.message, "Perform actions first so actions.jsonl has replayable steps.")
            return 0, _ok_envelope({"message": res.message, "details": res.details})

    if cmd == "policy":
        if args.policy_cmd == "show":
            cfg = load_user_policy()
            return 0, _ok_envelope(cfg.to_dict())
        if args.policy_cmd == "set":
            if args.reset:
                cfg = UserPolicyConfig()
            else:
                cfg = load_user_policy()
                if args.confirm_text_input is not None:
                    cfg.confirm_text_input = args.confirm_text_input == "true"
                if args.blocked_processes is not None:
                    cfg.blocked_processes = [s.strip() for s in args.blocked_processes.split(",") if s.strip()]
                if args.allowed_processes is not None:
                    cfg.allowed_processes = [s.strip() for s in args.allowed_processes.split(",") if s.strip()]
                if args.sensitive_keywords is not None:
                    cfg.sensitive_button_keywords = [s.strip() for s in args.sensitive_keywords.split(",") if s.strip()]
            saved_path = save_user_policy(cfg)
            if ctrl is not None:
                ctrl.guard.invalidate_policy_cache()
            return 0, _ok_envelope({"path": str(saved_path), "policy": cfg.to_dict()})

    if cmd == "status":
        c = ctrl or OmniDesktopController()
        raw = c.status(args.status_cmd)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return 0, _ok_envelope(parsed)

    if cmd == "windows":
        c = ctrl or OmniDesktopController()
        wins = [c._assign_ref(w) for w in c.backend.list_windows()]
        return 0, _ok_envelope({
            "platform": c.backend.platform_name,
            "count": len(wins),
            "windows": [_serialize_window(w) for w in wins],
        })

    if cmd == "observe":
        c = ctrl or OmniDesktopController()
        target_win: str | int | None = args.handle if args.handle is not None else args.window
        reg = _parse_region(args.region)
        blocks = c.observe(
            mode=args.mode,
            window=target_win,
            diff=args.diff,
            max_elements=args.max_elements,
            ocr_lang=args.ocr_lang,
            ocr_engine=args.ocr_engine,
            include_image=args.include_image or bool(args.out_image),
            annotate=args.annotate,
            background_capture=args.background_capture,
            capture_engine=args.capture_engine,
            region=reg,
            template_path=args.template_path,
            threshold=args.threshold,
            grid=args.grid,
            grid_cols=args.grid_cols,
            grid_rows=args.grid_rows,
            zoom_scale=args.zoom_scale,
        )
        text_parts: list[str] = []
        image_saved: str | None = None
        image_bytes = 0
        for blk in blocks:
            if blk.type == "text":
                text_parts.append(blk.text)
            elif blk.type == "image":
                raw_b = base64.b64decode(blk.data)
                image_bytes = len(raw_b)
                if args.out_image:
                    out_p = Path(args.out_image).expanduser().resolve()
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(raw_b)
                    image_saved = str(out_p)
        joined = "\n".join(text_parts)
        if joined.startswith("[ERROR("):
            code = joined.split("(", 1)[1].split(")", 1)[0]
            return 1, _err_envelope(code, joined, "Run 'omni-desktop windows --json' to list valid targets.")
        return 0, _ok_envelope({
            "mode": args.mode,
            "text": joined,
            "image_bytes": image_bytes,
            "out_image": image_saved,
        })

    if cmd == "act":
        c = ctrl or OmniDesktopController()
        target_win: str | int | None = args.handle if args.handle is not None else args.window
        parsed_target = _parse_target(args.target)
        parsed_to = _parse_point(args.to)
        parsed_reg = _parse_region(args.region)
        keys_list = [k.strip() for k in args.keys.split(",") if k.strip()] if args.keys else None
        args_list = None
        if args.args:
            args_list = json.loads(args.args) if args.args.strip().startswith("[") else [a.strip() for a in args.args.split(",")]
        files_list = None
        if args.files:
            files_list = json.loads(args.files) if args.files.strip().startswith("[") else [f.strip() for f in args.files.split(";") if f.strip()]
        steps_list = json.loads(args.steps_json) if args.steps_json else None
        vars_dict = json.loads(args.vars_json) if args.vars_json else None

        if args.dry_run and args.action not in {"macro_run", "macro_compile"}:
            reason: str | None = None
            if args.action == "press_key" and args.key:
                reason = c.guard.check_key(args.key, allow_dangerous=args.allow_dangerous)
            elif args.action == "hotkey" and keys_list:
                reason = c.guard.check_hotkey(keys_list, allow_dangerous=args.allow_dangerous)
            elif args.action == "launch_app" and args.command:
                reason = c.guard.check_launch_command(args.command, allow_dangerous=args.allow_dangerous)
            elif args.action == "window_state" and args.state == "close" and target_win is not None:
                reason = c.guard.check_window_close("", str(target_win), allow_dangerous=args.allow_dangerous)
            if reason is None and target_win is not None:
                reason = c.guard.check_protected_interaction("", str(target_win), allow_dangerous=args.allow_dangerous)
            if reason:
                return 1, _err_envelope("safety_blocked", reason, "Pass --allow-dangerous only after explicit review.")
            return 0, _ok_envelope({
                "dry_run": True,
                "action": args.action,
                "window": target_win,
                "target": parsed_target,
                "delivery": args.delivery,
                "safety_ok": True,
            })

        res = c.act(
            action=args.action,
            target=parsed_target,
            window=target_win,
            snapshot_id=args.snapshot_id,
            delivery=args.delivery,
            restore_focus=args.restore_focus,
            text=args.text,
            clear_first=args.clear_first,
            keys=keys_list,
            key=args.key,
            delta=args.delta,
            horizontal=args.horizontal,
            to=parsed_to,
            duration_ms=args.duration_ms,
            state=args.state,
            command=args.command,
            args=args_list,
            query=args.query,
            control_type=args.control_type,
            match_index=args.match_index,
            sub_action=args.sub_action,
            timeout_sec=args.timeout_sec,
            stable_ms=args.stable_ms,
            region=parsed_reg,
            template_path=args.template_path,
            template_name=args.template_name,
            threshold=args.threshold,
            clipboard_op_name=args.clipboard_op,
            files=files_list,
            image_path=args.image_path,
            steps=steps_list,
            allow_dangerous=args.allow_dangerous,
            macro_name=args.macro_name,
            vars=vars_dict,
            dry_run=args.dry_run,
            start_step=args.start_step,
            verify_after=args.verify_after,
            audit_limit=args.audit_limit,
            parameterize=args.parameterize,
        )
        if not res.ok:
            return 1, _err_envelope(res.error_code or "action_failed", res.message, "Check window/target or run 'omni-desktop status policy --json'.")
        out_data: dict[str, Any] = {
            "action": res.action,
            "delivery_used": res.delivery_used,
            "message": res.message,
            "details": res.details,
        }
        if args.observe_after != "none":
            obs_blocks = c.observe(mode=args.observe_after, window=target_win, diff=(args.observe_after == "diff"))
            out_data["observe_after"] = "\n".join(b.text for b in obs_blocks if b.type == "text")
        return 0, _ok_envelope(out_data)

    if cmd == "media":
        mc = args.media_cmd
        if mc == "doctor":
            rep = media_doctor()
            rep["presets"] = {k: p.description for k, p in PRESETS.items()}
            return 0, _ok_envelope(rep)
        if mc == "presets":
            return 0, _ok_envelope({name: p.to_dict() for name, p in PRESETS.items()})
        if mc == "inspect":
            res = inspect_recording(args.session_dir)
            if not res.get("ok"):
                return 1, _err_envelope("not_found", str(res.get("error")), "Pass a valid session directory or record a demo first.")
            return 0, _ok_envelope(res)
        if mc == "latest":
            base = Path(args.recordings_dir).expanduser().resolve() if args.recordings_dir else None
            res = inspect_recording(None, base_dir=base)
            if not res.get("ok"):
                return 1, _err_envelope("not_found", str(res.get("error")), "No Demo Studio recordings found.")
            return 0, _ok_envelope(res)
        if mc == "diff":
            res = diff_recordings(args.session_a, args.session_b)
            if not res.get("ok"):
                return 1, _err_envelope("not_found", str(res.get("error")), "Verify both session paths exist.")
            return 0, _ok_envelope(res)
        if mc == "export":
            res = export_session(
                args.preset,
                session_dir=args.session_dir,
                input_path=args.input_path,
                output_dir=args.output_dir,
                dry_run=args.dry_run,
            )
            if not res.get("ok"):
                return 1, _err_envelope("media_error", str(res.get("error") or "export_failed"), "Check ffmpeg and input/session paths.")
            if args.deliver_douyin:
                douyin_exp = next((e for e in (res.get("exports") or []) if e.get("preset") == "douyin"), None)
                vid_path = (douyin_exp or {}).get("path") or res.get("input")
                handoff_dry = args.dry_run or not args.deliver_live
                handoff = prepare_douyin_delivery(
                    vid_path,
                    dry_run=handoff_dry,
                    yes=args.yes,
                    title=args.title,
                )
                res["douyin_delivery"] = handoff
                if not handoff.get("ok"):
                    return 1, _err_envelope("douyin_delivery_blocked", str(handoff.get("error")), "Pass --no-dry-run --yes only when explicitly authorized.")
            return 0, _ok_envelope(res)

    if cmd == "record":
        rc = args.record_cmd
        if rc == "status":
            return 0, _ok_envelope(get_recording_status())
        if rc == "list":
            return 0, _ok_envelope(list_recordings(limit=args.limit))
        if rc == "stop":
            if args.dry_run:
                return 0, _ok_envelope({"dry_run": True, "action": "record_stop", "active": get_recording_status()})
            res = stop_recording_worker(wait_timeout_sec=args.timeout)
            if not res.get("ok"):
                return 1, _err_envelope("record_stop_failed", str(res.get("error")), "Start a recording first with 'omni-desktop record start'.")
            return 0, _ok_envelope(res)
        if rc == "caption":
            if args.dry_run:
                return 0, _ok_envelope({"dry_run": True, "action": "record_caption", "text": args.text})
            res = add_caption(args.text)
            if not res.get("ok"):
                return 1, _err_envelope("record_caption_failed", str(res.get("error")), "Start a recording first.")
            return 0, _ok_envelope(res)
        if rc == "keyframe":
            if args.dry_run:
                return 0, _ok_envelope({"dry_run": True, "action": "record_keyframe", "label": args.label})
            c = ctrl or OmniDesktopController()
            out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else None
            target_win: str | int | None = args.handle if args.handle is not None else args.window
            res = capture_keyframe_image(
                backend=c.backend,
                window=target_win,
                label=args.label,
                output_dir=out_dir,
                max_width=args.max_width,
                grid=args.grid,
                caption=args.caption,
            )
            if not res.get("ok"):
                return 1, _err_envelope("keyframe_failed", str(res.get("error")), "Check window target.")
            return 0, _ok_envelope(res)
        if rc == "start":
            if args.dry_run:
                return 0, _ok_envelope({
                    "dry_run": True,
                    "action": "record_start",
                    "window": args.window,
                    "handle": args.handle,
                    "fps": args.fps,
                    "format": args.fmt,
                    "presets": args.presets,
                })
            res = start_recording_worker(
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
            if not res.get("ok"):
                return 1, _err_envelope("record_start_failed", str(res.get("error")), "Check active recording status with 'omni-desktop record status'.")
            return 0, _ok_envelope(res)

    return 2, _err_envelope("invalid_args", f"Unknown command: {cmd}", "Run 'omni-desktop --help' for usage.")


def run_repl(*, json_mode: bool = False, controller: OmniDesktopController | None = None) -> int:
    """Lightweight stateful REPL with window context binding and command history."""
    _reconfigure_stdio()
    try:
        import readline  # noqa: F401
    except Exception:
        pass

    ctrl = controller or OmniDesktopController()
    bound_window: str | None = None
    bound_handle: int | None = None
    history: list[str] = []
    is_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())

    print(
        f"omni-desktop v{__version__} REPL (commands: windows, observe, act, record, media, status, doctor, bind <win|hwnd>, unbind, context, json on|off, help, exit)",
        file=sys.stderr,
        flush=True,
    )

    while True:
        if is_tty:
            ctx_tag = f"hwnd={bound_handle}" if bound_handle is not None else (bound_window or "*")
            sys.stderr.write(f"omni-desktop[{ctx_tag}]> ")
            sys.stderr.flush()
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        history.append(raw)
        try:
            tokens = [
                t[1:-1] if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")) else t
                for t in shlex.split(raw, posix=(os.name != "nt"))
            ]
        except ValueError as exc:
            _emit(_err_envelope("parse_error", str(exc), "Check quoting in REPL command."), as_json=json_mode)
            continue
        if not tokens:
            continue

        head = tokens[0].lower()
        if head in {"exit", "quit", "q"}:
            break
        if head == "help":
            print(
                "Commands: windows | observe | act | record | media | status | doctor | ghost-cursor | "
                "bind <window|handle> | unbind | context | history | json on|off | exit",
                file=sys.stderr,
                flush=True,
            )
            continue
        if head == "history":
            _emit(_ok_envelope({"history": history[:-1]}), as_json=json_mode)
            continue
        if head == "json":
            if len(tokens) > 1 and tokens[1].lower() in {"on", "true", "1"}:
                json_mode = True
            elif len(tokens) > 1 and tokens[1].lower() in {"off", "false", "0"}:
                json_mode = False
            else:
                json_mode = not json_mode
            _emit(_ok_envelope({"json": json_mode}), as_json=json_mode)
            continue
        if head == "bind":
            if len(tokens) < 2:
                _emit(_err_envelope("invalid_args", "Usage: bind <window_title_or_hwnd>", ""), as_json=json_mode)
                continue
            val = " ".join(tokens[1:]).strip()
            if val.isdigit():
                bound_handle = int(val)
                bound_window = None
            else:
                bound_window = val
                bound_handle = None
            _emit(_ok_envelope({"bound_window": bound_window, "bound_handle": bound_handle}), as_json=json_mode)
            continue
        if head == "unbind":
            bound_window = None
            bound_handle = None
            _emit(_ok_envelope({"bound_window": None, "bound_handle": None}), as_json=json_mode)
            continue
        if head == "context":
            _emit(_ok_envelope({"bound_window": bound_window, "bound_handle": bound_handle, "json": json_mode}), as_json=json_mode)
            continue

        # Inject bound window context when command supports --window/--handle and caller omitted both
        if (bound_window is not None or bound_handle is not None) and "--window" not in tokens and "--handle" not in tokens:
            inject_cmds = {"observe", "act"}
            is_rec_bound = len(tokens) >= 2 and tokens[0] == "record" and tokens[1] in {"start", "keyframe"}
            if tokens[0] in inject_cmds or is_rec_bound:
                if bound_handle is not None:
                    tokens.extend(["--handle", str(bound_handle)])
                elif bound_window is not None:
                    tokens.extend(["--window", bound_window])

        code, payload = execute_argv(tokens, controller=ctrl)
        _emit(payload, as_json=json_mode or ("--json" in tokens))
        if code != 0 and is_tty:
            print(f"[exit={code}]", file=sys.stderr, flush=True)
    return 0


def execute_argv(argv: list[str], *, controller: OmniDesktopController | None = None) -> tuple[int, dict[str, Any]]:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        if code == 0:
            return 0, _ok_envelope({"help_or_version": True})
        return code, _err_envelope("invalid_args", f"Argument parsing exited with code {code}", "Run 'omni-desktop --help'.")
    try:
        return _dispatch(args, ctrl=controller)
    except ValueError as exc:
        return 2, _err_envelope("invalid_args", str(exc), "Check argument format.")
    except json.JSONDecodeError as exc:
        return 2, _err_envelope("invalid_json", str(exc), "Provide valid JSON.")
    except Exception as exc:
        return 1, _err_envelope("internal_error", str(exc), "Run 'omni-desktop doctor --json' to inspect environment.")


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw_argv

    # Enter REPL when no subcommand is specified (even if --json is passed)
    non_flag = [a for a in raw_argv if a not in {"--json"}]
    if not non_flag:
        return run_repl(json_mode=as_json)

    # Intercept --help / --version before suppressing SystemExit in JSON wrapper
    if "-h" in raw_argv or "--help" in raw_argv or "--version" in raw_argv:
        parser = build_parser()
        try:
            parser.parse_args(raw_argv)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else 0
        return 0

    code, payload = execute_argv(raw_argv)
    _emit(payload, as_json=as_json)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
