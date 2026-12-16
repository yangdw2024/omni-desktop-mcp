"""Structured rotating JSONL audit log for desktop actions and security events."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def default_audit_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_AUDIT_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".omni-desktop" / "audit"


class AuditLogger:
    """Thread-safe rotating JSONL logger (sensitive input text is length-masked, never stored raw)."""

    def __init__(
        self,
        directory: Path | None = None,
        max_bytes: int = 5 * 1024 * 1024,
        keep_backups: int = 3,
    ) -> None:
        self._dir = directory or default_audit_dir()
        self._file = self._dir / "actions.jsonl"
        self._max_bytes = max_bytes
        self._keep_backups = keep_backups
        self._lock = threading.Lock()

    @property
    def log_path(self) -> Path:
        return self._file

    def _rotate_if_needed(self) -> None:
        if not self._file.exists():
            return
        if self._file.stat().st_size < self._max_bytes:
            return
        for idx in range(self._keep_backups, 0, -1):
            src = self._dir / (f"actions.jsonl.{idx}" if idx > 1 else "actions.jsonl")
            if idx == self._keep_backups and src.exists():
                src.unlink(missing_ok=True)
                continue
        # Shift .2 -> .3, .1 -> .2, current -> .1
        for idx in range(self._keep_backups - 1, 0, -1):
            old = self._dir / f"actions.jsonl.{idx}"
            nxt = self._dir / f"actions.jsonl.{idx + 1}"
            if old.exists():
                old.replace(nxt)
        self._file.replace(self._dir / "actions.jsonl.1")

    def record(
        self,
        *,
        tool: str,
        action: str,
        ok: bool,
        delivery: str = "none",
        target: str | None = None,
        window: str | None = None,
        error_code: str | None = None,
        duration_ms: float | None = None,
        text_chars: int | None = None,
        client_ip: str | None = None,
        replay_step: dict[str, Any] | None = None,
        dry_run: bool = False,
        healed_via: str | None = None,
        ui_changed: bool | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tool": tool,
            "action": action,
            "ok": ok,
            "delivery": delivery,
        }
        if target:
            entry["target"] = target[:120]
        if window:
            entry["window"] = window[:80]
        if error_code:
            entry["error_code"] = error_code
        if duration_ms is not None:
            entry["duration_ms"] = round(duration_ms, 1)
        if text_chars is not None:
            entry["text_chars"] = text_chars
        if client_ip:
            entry["client_ip"] = client_ip
        if dry_run:
            entry["dry_run"] = True
        if healed_via:
            entry["healed_via"] = healed_via
        if ui_changed is not None:
            entry["ui_changed"] = bool(ui_changed)
        if isinstance(replay_step, dict) and replay_step:
            # Privacy safeguard: never persist raw typed text in actions.jsonl
            safe_step = dict(replay_step)
            if "text" in safe_step:
                safe_step.pop("text", None)
                safe_step["has_text_input"] = True
            entry["replay_step"] = safe_step

        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            with self._file.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def recent(self, limit: int = 20) -> dict[str, Any]:
        if not self._file.is_file():
            return {"log_path": str(self._file), "total": 0, "ok_count": 0, "error_count": 0, "recent": []}
        lines = self._file.read_text(encoding="utf-8", errors="replace").splitlines()
        parsed: list[dict[str, Any]] = []
        ok_cnt = 0
        err_cnt = 0
        for raw in lines:
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
                parsed.append(obj)
                if obj.get("ok"):
                    ok_cnt += 1
                else:
                    err_cnt += 1
            except json.JSONDecodeError:
                continue
        return {
            "log_path": str(self._file),
            "total": len(parsed),
            "ok_count": ok_cnt,
            "error_count": err_cnt,
            "recent": parsed[-limit:],
        }

    def query_replayable(
        self,
        *,
        limit: int = 40,
        window: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent successful non-dry-run audit entries that contain a sanitized replay_step."""
        if not self._file.is_file():
            return []
        win_filter = (window or "").strip().lower()
        lines = self._file.read_text(encoding="utf-8", errors="replace").splitlines()
        out: list[dict[str, Any]] = []
        for raw in lines:
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not obj.get("ok") or obj.get("dry_run"):
                continue
            step = obj.get("replay_step")
            if not isinstance(step, dict) or not step.get("action"):
                continue
            if win_filter:
                step_win = str(step.get("window") or obj.get("window") or "").lower()
                if win_filter not in step_win:
                    continue
            out.append(obj)
        return out[-max(1, limit) :]
