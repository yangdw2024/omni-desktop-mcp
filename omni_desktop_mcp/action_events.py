"""Action event log shared by the MCP server, the recorder worker and the live ghost cursor.

Every successful pointer/keyboard action is appended to the active recording session's
events.jsonl (wall-clock timestamp + screen coordinates). The recorder turns that log into the
synthetic cursor, click ripples and keystroke HUD. Listeners (e.g. the ghost-cursor overlay) can
subscribe to see actions live. Emitting is cheap and never raises into the caller.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

Listener = Callable[[dict[str, Any]], None]

_listeners: list[Listener] = []
_lock = threading.Lock()
_session_cache: dict[str, Any] = {"ptr_mtime": None, "session_dir": None, "checked": 0.0}


def _recordings_dir() -> Path:
    env_dir = os.environ.get("OMNI_DESKTOP_RECORDINGS_DIR", "").strip()
    return Path(env_dir) if env_dir else Path.home() / ".omni-desktop" / "recordings"


def add_listener(fn: Listener) -> None:
    with _lock:
        if fn not in _listeners:
            _listeners.append(fn)


def remove_listener(fn: Listener) -> None:
    with _lock:
        if fn in _listeners:
            _listeners.remove(fn)


def active_session_dir(base_dir: Path | None = None) -> Path | None:
    """Session directory of a recording that is currently capturing, else None (cached by pointer mtime)."""
    ptr = (base_dir or _recordings_dir()) / "active_session.json"
    try:
        mtime = ptr.stat().st_mtime
    except OSError:
        _session_cache.update(ptr_mtime=None, session_dir=None)
        return None
    now = time.monotonic()
    if _session_cache["ptr_mtime"] == mtime and now - _session_cache["checked"] < 1.0:
        return _session_cache["session_dir"]
    session_dir: Path | None = None
    try:
        data = json.loads(ptr.read_text(encoding="utf-8"))
        cand = Path(data.get("session_dir", ""))
        state = json.loads((cand / "state.json").read_text(encoding="utf-8"))
        if state.get("status") == "recording":
            session_dir = cand
    except Exception:
        session_dir = None
    _session_cache.update(ptr_mtime=mtime, session_dir=session_dir, checked=now)
    return session_dir


def emit_action_event(
    kind: str,
    *,
    t: float | None = None,
    point: tuple[float, float] | None = None,
    to: tuple[float, float] | None = None,
    text: str | None = None,
    keys: list[str] | None = None,
    delivery: str | None = None,
    duration_ms: int | None = None,
    target_size: tuple[int, int] | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Record one action. `t` should be taken just before the action ran so effects line up on video."""
    event: dict[str, Any] = {"t": round(t if t is not None else time.time(), 4), "kind": kind}
    if point is not None:
        event["x"], event["y"] = int(point[0]), int(point[1])
    if to is not None:
        event["to_x"], event["to_y"] = int(to[0]), int(to[1])
    if text:
        event["text"] = text[:500]
    if keys:
        event["keys"] = [str(k) for k in keys][:8]
    if delivery:
        event["delivery"] = delivery
    if duration_ms:
        event["duration_ms"] = int(duration_ms)
    if target_size:
        event["tw"], event["th"] = int(target_size[0]), int(target_size[1])

    session = active_session_dir(base_dir)
    if session is not None:
        try:
            with (session / "events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass
    with _lock:
        listeners = list(_listeners)
    for fn in listeners:
        try:
            fn(event)
        except Exception:
            pass
    return event if (session is not None or listeners) else None
