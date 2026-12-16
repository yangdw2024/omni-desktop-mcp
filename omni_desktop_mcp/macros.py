"""Parameterized Macro v2 playbook storage, recording generalization, conditional evaluation, and template rendering."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omni_desktop_mcp.models import ElementNode, OcrItem, WindowInfo


MACRO_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def default_macro_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_MACRO_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "macros"


def default_anchor_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_ANCHOR_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "templates" / "anchors"


def build_anchor_bundle(
    window: WindowInfo | None = None,
    element: ElementNode | None = None,
    ocr_item: OcrItem | None = None,
    template_path: str | None = None,
) -> dict[str, Any]:
    """Build a multi-anchor grounding bundle (UIA + OCR + visual template crop + relative position)."""
    anchors: dict[str, Any] = {}
    if element is not None:
        uia: dict[str, Any] = {}
        if element.name and element.name.strip():
            uia["name"] = element.name.strip()[:120]
        if element.control_type:
            uia["control_type"] = element.control_type
        if getattr(element, "automation_id", None):
            uia["automation_id"] = str(element.automation_id)[:120]
        if uia:
            anchors["uia"] = uia
    if ocr_item is not None and ocr_item.text and ocr_item.text.strip():
        anchors["ocr"] = {"text": ocr_item.text.strip()[:120]}
    if template_path and str(template_path).strip():
        anchors["template_path"] = str(template_path).strip()

    rect = element.rect if element is not None else (ocr_item.rect if ocr_item is not None else None)
    if window is not None and rect is not None and window.rect.width > 0 and window.rect.height > 0:
        cx, cy = rect.center
        rx = (cx - window.rect.x) / float(window.rect.width)
        ry = (cy - window.rect.y) / float(window.rect.height)
        if 0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0:
            anchors["rel_pos"] = {"rx": round(rx, 4), "ry": round(ry, 4)}
    return anchors


def compile_macro_from_audit(
    audit_entries: list[dict[str, Any]],
    *,
    parameterize: bool = True,
    max_steps: int = 40,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Compile recent successful audit replay_step entries into a deduplicated, parameterized Macro v2 step list."""
    raw_steps: list[dict[str, Any]] = []
    for entry in audit_entries:
        step = entry.get("replay_step")
        if not isinstance(step, dict) or not step.get("action"):
            continue
        act = str(step.get("action")).strip().lower()
        if act in {"batch", "macro_run", "macro_compile", "macro_save", "macro_delete", "macro_record_start", "macro_record_stop"}:
            continue
        raw_steps.append(dict(step))

    # Deduplicate consecutive redundant window_focus / move-before-click on same window
    cleaned: list[dict[str, Any]] = []
    for st in raw_steps:
        act = str(st.get("action", "")).lower()
        if cleaned:
            prev = cleaned[-1]
            prev_act = str(prev.get("action", "")).lower()
            if act == "window_focus" and prev_act == "window_focus" and st.get("window") == prev.get("window"):
                continue
            if st == prev:
                continue
            if prev_act == "move" and act in {"click", "double_click", "right_click", "find_and_act"} and st.get("window") == prev.get("window"):
                cleaned.pop()
        cleaned.append(st)

    cleaned = cleaned[-max(1, max_steps) :]
    params: list[str] = []
    input_idx = 0
    compiled: list[dict[str, Any]] = []
    for st in cleaned:
        out = dict(st)
        has_text = bool(out.pop("has_text_input", False))
        if has_text and "text" not in out:
            if parameterize:
                input_idx += 1
                pname = f"input_{input_idx}"
                params.append(pname)
                out["text"] = f"{{{{{pname}}}}}"
            else:
                out["text"] = ""
        compiled.append(out)
    return compiled, params


def validate_macro_name(name: str) -> str:
    clean = (name or "").strip()
    if not MACRO_NAME_RE.fullmatch(clean):
        raise ValueError(
            f"invalid_macro_name: '{name}' must match ^[A-Za-z0-9_-]{{1,64}}$ (no path separators)."
        )
    return clean


def extract_placeholders(obj: Any) -> list[str]:
    found: list[str] = []

    def _walk(val: Any) -> None:
        if isinstance(val, str):
            for m in PLACEHOLDER_RE.finditer(val):
                k = m.group(1)
                if k not in found:
                    found.append(k)
        elif isinstance(val, list):
            for item in val:
                _walk(item)
        elif isinstance(val, dict):
            for v in val.values():
                _walk(v)

    _walk(obj)
    return found


def render_steps(
    steps: list[dict[str, Any]],
    variables: dict[str, Any] | None = None,
    required_params: list[str] | None = None,
) -> list[dict[str, Any]]:
    vars_map = {str(k): str(v) for k, v in (variables or {}).items()}
    needed = set(required_params or []) | set(extract_placeholders(steps))
    missing = sorted(k for k in needed if k not in vars_map)
    if missing:
        raise ValueError(f"missing_macro_params: required variables not provided: {', '.join(missing)}")

    def _subst(val: Any) -> Any:
        if isinstance(val, str):
            return PLACEHOLDER_RE.sub(lambda m: vars_map[m.group(1)], val)
        if isinstance(val, list):
            return [_subst(x) for x in val]
        if isinstance(val, dict):
            return {k: _subst(v) for k, v in val.items()}
        return val

    return [_subst(step) for step in steps]


class MacroRecorder:
    """Records successful desktop_act calls and generalizes transient refs into reusable find_and_act steps."""

    def __init__(self) -> None:
        self._active: bool = False
        self._steps: list[dict[str, Any]] = []

    @property
    def is_recording(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True
        self._steps = []

    def stop(self) -> list[dict[str, Any]]:
        self._active = False
        recorded = list(self._steps)
        self._steps = []
        return recorded

    def record_step(
        self,
        action: str,
        raw_params: dict[str, Any],
        window: WindowInfo | None = None,
        element: ElementNode | None = None,
        ocr_item: OcrItem | None = None,
        template_path: str | None = None,
    ) -> dict[str, Any] | None:
        if action.startswith("macro_") or action == "batch":
            return None

        win_selector = window.process_name or window.title if window else None
        anchors = build_anchor_bundle(
            window=window,
            element=element,
            ocr_item=ocr_item,
            template_path=template_path or raw_params.get("template_path"),
        )

        step: dict[str, Any] | None = None
        if action in {"click", "double_click", "right_click", "type", "scroll"}:
            if element is not None and element.name.strip():
                step = {
                    "action": "find_and_act",
                    "sub_action": action,
                    "query": element.name.strip(),
                    "control_type": element.control_type,
                }
            elif ocr_item is not None and ocr_item.text.strip():
                step = {
                    "action": "find_and_act",
                    "sub_action": action,
                    "query": ocr_item.text.strip(),
                }
            if step is not None:
                if win_selector:
                    step["window"] = win_selector
                if action == "type" and raw_params.get("text") is not None:
                    step["text"] = raw_params["text"]
                    if raw_params.get("clear_first"):
                        step["clear_first"] = True
                if action == "scroll":
                    step["delta"] = raw_params.get("delta", -3)
                    if raw_params.get("horizontal"):
                        step["horizontal"] = True
                if anchors:
                    step["anchors"] = anchors
                if self._active:
                    self._steps.append(step)
                return step

        clean: dict[str, Any] = {"action": action}
        for key in (
            "sub_action",
            "query",
            "control_type",
            "match_index",
            "template_path",
            "threshold",
            "target",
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
            "timeout_sec",
            "stable_ms",
            "delivery",
            "clipboard_op_name",
            "files",
            "image_path",
        ):
            val = raw_params.get(key)
            if val is not None and val != "" and val is not False:
                clean[key] = val
        if win_selector and "window" not in clean and action not in {"launch_app", "clipboard"}:
            clean["window"] = win_selector
        if anchors and action == "find_and_act":
            clean["anchors"] = anchors
        if self._active:
            self._steps.append(clean)
        return clean


class MacroStore:
    """Persists named JSON Macro v2 playbooks (supports condition, retries, on_error) under ~/.omni-desktop/macros/."""

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory or default_macro_dir()

    @property
    def directory(self) -> Path:
        return self._dir

    def _path_for(self, name: str) -> Path:
        safe = validate_macro_name(name)
        return self._dir / f"{safe}.json"

    def save(
        self,
        name: str,
        steps: list[dict[str, Any]],
        description: str = "",
        params: list[str] | None = None,
    ) -> dict[str, Any]:
        safe = validate_macro_name(name)
        if not steps or not isinstance(steps, list):
            raise ValueError("invalid_macro_steps: steps must be a non-empty list.")
        detected = extract_placeholders(steps)
        merged_params = list(dict.fromkeys(list(params or []) + detected))
        has_v2 = any(
            any(k in st for k in ("condition", "retries", "on_error"))
            or st.get("action") in {"wait_until_stable", "clipboard", "capture_template"}
            for st in steps
        )
        doc = {
            "name": safe,
            "description": description.strip(),
            "version": 2 if has_v2 else 1,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "params": merged_params,
            "steps": steps,
        }
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._path_for(safe)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return doc

    def load(self, name: str) -> dict[str, Any]:
        path = self._path_for(name)
        if not path.is_file():
            raise FileNotFoundError(f"macro_not_found: macro '{name}' does not exist in {self._dir}")
        return json.loads(path.read_text(encoding="utf-8"))

    def delete(self, name: str) -> bool:
        path = self._path_for(name)
        if not path.is_file():
            return False
        anchor_paths: set[Path] = set()
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            anchor_root = default_anchor_dir().resolve()
            for st in doc.get("steps", []):
                if not isinstance(st, dict):
                    continue
                tp = (st.get("anchors") or {}).get("template_path") or st.get("template_path")
                if tp:
                    cand = Path(str(tp)).resolve()
                    if cand.is_file() and anchor_root in cand.parents:
                        anchor_paths.add(cand)
        except Exception:
            pass
        path.unlink()
        for ap in anchor_paths:
            try:
                ap.unlink(missing_ok=True)
            except Exception:
                pass
        return True

    def list_macros(self) -> list[dict[str, Any]]:
        if not self._dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for p in sorted(self._dir.glob("*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                out.append(
                    {
                        "name": doc.get("name", p.stem),
                        "version": doc.get("version", 1),
                        "description": doc.get("description", ""),
                        "params": doc.get("params", []),
                        "step_count": len(doc.get("steps", [])),
                        "created_at": doc.get("created_at", ""),
                        "path": str(p),
                    }
                )
            except Exception:
                continue
        return out
