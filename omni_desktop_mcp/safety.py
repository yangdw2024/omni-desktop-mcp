"""Safety guardrails: dangerous hotkey/process blocking, 5s repeat suppression, and emergency stop."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


DANGEROUS_HOTKEYS: set[frozenset[str]] = {
    frozenset({"ctrl", "alt", "del"}),
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"win", "l"}),
    frozenset({"meta", "l"}),
    frozenset({"shift", "del"}),
    frozenset({"shift", "delete"}),
    frozenset({"alt", "f4"}),
}

PROTECTED_PROCESS_KEYWORDS: tuple[str, ...] = (
    "deepseek harness",
    "explorer.exe",
    "csrss.exe",
    "winlogon.exe",
    "lsass.exe",
    "services.exe",
    "dwm.exe",
)


def normalize_hotkey(keys: list[str]) -> frozenset[str]:
    aliases = {
        "control": "ctrl",
        "lcontrol": "ctrl",
        "rcontrol": "ctrl",
        "menu": "alt",
        "lmenu": "alt",
        "rmenu": "alt",
        "windows": "win",
        "lwin": "win",
        "rwin": "win",
        "super": "win",
        "command": "meta",
        "cmd": "meta",
        "return": "enter",
        "esc": "escape",
    }
    norm = set()
    for k in keys:
        kl = k.strip().lower()
        norm.add(aliases.get(kl, kl))
    return frozenset(norm)


@dataclass
class GuardRecord:
    action_key: str
    timestamp: float
    snapshot_id: str | None


@dataclass
class SafetyGuard:
    """Protects desktop automation against dangerous shortcuts, self-termination, and infinite click loops."""

    repeat_window_sec: float = 5.0
    _recent: list[GuardRecord] = field(default_factory=list)
    _last_observed_snapshot_id: str | None = None

    def notify_observation(self, snapshot_id: str, changed: bool = True) -> None:
        if changed:
            self._last_observed_snapshot_id = snapshot_id
            self._recent.clear()

    def check_hotkey(self, keys: list[str], allow_dangerous: bool = False) -> str | None:
        if allow_dangerous:
            return None
        norm = normalize_hotkey(keys)
        if norm in DANGEROUS_HOTKEYS:
            return (
                f"blocked_dangerous_hotkey: hotkey {'+'.join(keys)} is blocked by default safety policy. "
                "Pass allow_dangerous=true only when explicitly instructed by the user."
            )
        return None

    def check_window_close(
        self, process_name: str, window_title: str, allow_dangerous: bool = False
    ) -> str | None:
        if allow_dangerous:
            return None
        combined = f"{process_name} {window_title}".lower()
        for kw in PROTECTED_PROCESS_KEYWORDS:
            if kw in combined:
                return (
                    f"blocked_protected_window: closing '{window_title}' ({process_name}) is blocked by safety policy. "
                    "Pass allow_dangerous=true only if explicitly confirmed by the user."
                )
        return None

    def check_repeat(
        self,
        action: str,
        target_sig: str,
        delivery: str,
        snapshot_id: str | None,
    ) -> str | None:
        """Suppress identical repeated actions within 5s if no UI change was observed."""
        # Never suppress double_click, scroll, press_key, wait_for, or batch
        if action in {"double_click", "scroll", "press_key", "wait_for", "batch", "move"}:
            return None

        now = time.monotonic()
        self._recent = [r for r in self._recent if (now - r.timestamp) <= self.repeat_window_sec]
        key = f"{action}|{target_sig}|{delivery}"
        for rec in self._recent:
            if rec.action_key == key and rec.snapshot_id == snapshot_id:
                return (
                    f"repeat_suppressed: identical '{action}' on '{target_sig}' ({delivery}) "
                    f"repeated within {self.repeat_window_sec}s with no observed state change. "
                    "Call desktop_observe to inspect updated UI or change delivery/target."
                )
        self._recent.append(GuardRecord(action_key=key, timestamp=now, snapshot_id=snapshot_id))
        return None

    def reset(self) -> None:
        self._recent.clear()

    def describe_policy(self) -> dict[str, object]:
        return {
            "repeat_window_sec": self.repeat_window_sec,
            "blocked_hotkeys": ["+".join(sorted(hk)) for hk in sorted(DANGEROUS_HOTKEYS, key=lambda s: sorted(s))],
            "protected_processes": list(PROTECTED_PROCESS_KEYWORDS),
            "emergency_stop": "Hold ESC during action dispatch to abort immediately (no global mouse hook, immune to zero-delta WM_MOUSEMOVE lockups).",
        }
