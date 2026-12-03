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
    ) -> None:
        if not self._active:
            return
        if action.startswith("macro_") or action == "batch":
            return

        win_selector = window.process_name or window.title if window else None

        if action in {"click", "double_click", "right_click", "type", "scroll"}:
            if element is not None and element.name.strip():
                step: dict[str, Any] = {
                    "action": "find_and_act",
                    "sub_action": action,
                    "query": element.name.strip(),
                    "control_type": element.control_type,
                }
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
                self._steps.append(step)
                return
            if ocr_item is not None and ocr_item.text.strip():
                step = {
                    "action": "find_and_act",
                    "sub_action": action,
                    "query": ocr_item.text.strip(),
                }
                if win_selector:
                    step["window"] = win_selector
                if action == "type" and raw_params.get("text") is not None:
                    step["text"] = raw_params["text"]
                    if raw_params.get("clear_first"):
                        step["clear_first"] = True
                self._steps.append(step)
                return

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
        self._steps.append(clean)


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
        path.unlink()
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
