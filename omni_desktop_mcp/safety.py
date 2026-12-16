"""Safety guardrails: dangerous hotkey/process blocking, user Policy Gate, sliding-window rate limiting, 5s repeat suppression, and emergency stop."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_SENSITIVE_BUTTON_KEYWORDS: tuple[str, ...] = (
    "彻底删除",
    "清空回收站",
    "格式化",
    "确认转账",
    "确认支付",
    "立即转账",
    "delete permanently",
    "empty recycle bin",
    "format drive",
    "confirm transfer",
    "wire transfer",
)


def default_policy_path() -> Path:
    env = os.environ.get("OMNI_DESKTOP_POLICY_PATH", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".omni-desktop" / "policy.json"


@dataclass
class UserPolicyConfig:
    """User-customizable Policy Gate loaded from ~/.omni-desktop/policy.json."""

    sensitive_button_keywords: list[str] = field(default_factory=lambda: list(DEFAULT_SENSITIVE_BUTTON_KEYWORDS))
    blocked_processes: list[str] = field(default_factory=list)
    allowed_processes: list[str] = field(default_factory=list)
    require_confirm_text_processes: list[str] = field(default_factory=list)
    confirm_text_input: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "sensitive_button_keywords": list(self.sensitive_button_keywords),
            "blocked_processes": list(self.blocked_processes),
            "allowed_processes": list(self.allowed_processes),
            "require_confirm_text_processes": list(self.require_confirm_text_processes),
            "confirm_text_input": bool(self.confirm_text_input),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UserPolicyConfig:
        def _clean_list(key: str, default: list[str]) -> list[str]:
            val = data.get(key)
            if not isinstance(val, list):
                return list(default)
            return [str(x).strip() for x in val if str(x).strip()]

        return cls(
            sensitive_button_keywords=_clean_list("sensitive_button_keywords", list(DEFAULT_SENSITIVE_BUTTON_KEYWORDS)),
            blocked_processes=_clean_list("blocked_processes", []),
            allowed_processes=_clean_list("allowed_processes", []),
            require_confirm_text_processes=_clean_list("require_confirm_text_processes", []),
            confirm_text_input=bool(data.get("confirm_text_input", False)),
        )


def load_user_policy(path: Path | None = None) -> UserPolicyConfig:
    target = path or default_policy_path()
    if not target.is_file():
        return UserPolicyConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return UserPolicyConfig.from_dict(raw)
    except Exception:
        pass
    return UserPolicyConfig()


def save_user_policy(patch: UserPolicyConfig | dict[str, Any], path: Path | None = None) -> Path:
    target = path or default_policy_path()
    if isinstance(patch, UserPolicyConfig):
        normalized = patch.to_dict()
    else:
        current = load_user_policy(target).to_dict()
        for key in (
            "sensitive_button_keywords",
            "blocked_processes",
            "allowed_processes",
            "require_confirm_text_processes",
        ):
            if key in patch and isinstance(patch[key], list):
                current[key] = [str(x).strip() for x in patch[key] if str(x).strip()]
        if "confirm_text_input" in patch:
            current["confirm_text_input"] = bool(patch["confirm_text_input"])
        normalized = UserPolicyConfig.from_dict(current).to_dict()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


DANGEROUS_HOTKEYS: set[frozenset[str]] = {
    frozenset({"ctrl", "alt", "del"}),
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "alt", "end"}),
    frozenset({"ctrl", "shift", "esc"}),
    frozenset({"ctrl", "shift", "escape"}),
    frozenset({"win", "l"}),
    frozenset({"meta", "l"}),
    frozenset({"win", "r"}),
    frozenset({"meta", "r"}),
    frozenset({"win", "x"}),
    frozenset({"meta", "x"}),
    frozenset({"shift", "del"}),
    frozenset({"shift", "delete"}),
    frozenset({"alt", "f4"}),
}

DANGEROUS_SINGLE_KEYS: set[str] = {
    "sleep",
    "power",
}

PROTECTED_PROCESS_KEYWORDS: tuple[str, ...] = (
    "antigravity.exe",
    "deepseek harness",
    "explorer.exe",
    "csrss.exe",
    "winlogon.exe",
    "lsass.exe",
    "services.exe",
    "dwm.exe",
    "svchost.exe",
    "smss.exe",
    "wininit.exe",
    "taskmgr.exe",
    "regedit.exe",
    "mmc.exe",
    "consent.exe",
    "credentialuibroker.exe",
    "logonui.exe",
    "sihost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "searchhost.exe",
)

PROTECTED_INTERACTION_KEYWORDS: tuple[str, ...] = (
    "consent.exe",
    "credentialuibroker.exe",
    "logonui.exe",
    "user account control",
    "用户账户控制",
    "windows security",
    "windows 安全中心",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "enpass",
)

DANGEROUS_LAUNCH_COMMANDS: set[str] = {
    "format",
    "diskpart",
    "bcdedit",
    "shutdown",
    "cipher",
    "reg",
    "regedit",
    "cmd",
    "powershell",
    "pwsh",
    "wscript",
    "cscript",
    "mshta",
    "rundll32",
    "regsvr32",
    "msiexec",
    "certutil",
    "bitsadmin",
    "schtasks",
    "sc",
    "net",
    "netsh",
    "wmic",
    "icacls",
    "takeown",
    "bash",
    "sh",
    "zsh",
    "wsl",
}

PASSIVE_OR_META_ACTIONS: set[str] = {
    "wait_for",
    "wait_until_stable",
    "macro_record_start",
    "macro_record_stop",
    "macro_save",
    "macro_delete",
    "macro_run",
    "macro_compile",
    "batch",
    "record_start",
    "record_keyframe",
    "record_caption",
    "record_stop",
    "media_export",
    "ghost_cursor",
    "hud_overlay",
}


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
    """Protects desktop automation against dangerous shortcuts, security dialogs, bursts, and infinite click loops."""

    repeat_window_sec: float = 5.0
    rate_limit_max_actions: int = 30
    rate_limit_window_sec: float = 10.0
    policy_path: Path | None = None
    _recent: list[GuardRecord] = field(default_factory=list)
    _action_timestamps: list[float] = field(default_factory=list)
    _last_observed_snapshot_id: str | None = None
    _cached_policy: UserPolicyConfig | None = None
    _cached_policy_mtime: float | None = None
    _cached_policy_checked: float = 0.0

    def get_user_policy(self) -> UserPolicyConfig:
        target = self.policy_path or default_policy_path()
        now = time.monotonic()
        if self._cached_policy is not None and (now - self._cached_policy_checked) < 0.5:
            return self._cached_policy
        try:
            mtime = target.stat().st_mtime if target.is_file() else None
        except OSError:
            mtime = None
        if self._cached_policy is None or mtime != self._cached_policy_mtime:
            self._cached_policy = load_user_policy(target)
            self._cached_policy_mtime = mtime
        self._cached_policy_checked = now
        return self._cached_policy

    def invalidate_policy_cache(self) -> None:
        self._cached_policy = None
        self._cached_policy_mtime = None
        self._cached_policy_checked = 0.0

    def check_target_label(
        self, label: str | None, action: str, allow_dangerous: bool = False
    ) -> str | None:
        """Block clicks/invokes on buttons whose label matches user-configured sensitive keywords."""
        if allow_dangerous or not label:
            return None
        if action not in {"click", "double_click", "right_click", "find_and_act"}:
            return None
        policy = self.get_user_policy()
        hay = label.strip().lower()
        for kw in policy.sensitive_button_keywords:
            if kw and kw.lower() in hay:
                return (
                    f"blocked_sensitive_target: target '{label[:80]}' matched sensitive keyword '{kw}' in Policy Gate. "
                    "Pass allow_dangerous=true only after explicit user confirmation."
                )
        return None

    def check_process_policy(
        self, process_name: str | None, action: str = "act", allow_dangerous: bool = False
    ) -> str | None:
        """Enforce user-configured process denylist, allowlist, and text-input confirmation rules."""
        if allow_dangerous or not process_name:
            return None
        policy = self.get_user_policy()
        proc_l = process_name.strip().lower()
        for blocked in policy.blocked_processes:
            if blocked and blocked.lower() in proc_l:
                return (
                    f"blocked_policy_process: process '{process_name}' is blocked by user Policy Gate ('{blocked}'). "
                    "Pass allow_dangerous=true only if explicitly confirmed by the user."
                )
        if policy.allowed_processes and not any(a and a.lower() in proc_l for a in policy.allowed_processes):
            return (
                f"blocked_policy_process: process '{process_name}' is not in user Policy Gate allowed_processes."
            )
        if action in {"type", "clipboard"}:
            for gated in policy.require_confirm_text_processes:
                if gated and gated.lower() in proc_l:
                    return (
                        f"blocked_policy_text_input: text/clipboard input to '{process_name}' requires explicit confirmation "
                        "(matched require_confirm_text_processes). Pass allow_dangerous=true if confirmed."
                    )
        return None

    def notify_observation(self, snapshot_id: str, changed: bool = True) -> None:
        if changed:
            self._last_observed_snapshot_id = snapshot_id
            self._recent.clear()

    def check_key(self, key: str, allow_dangerous: bool = False) -> str | None:
        if allow_dangerous:
            return None
        kl = key.strip().lower()
        if kl in DANGEROUS_SINGLE_KEYS:
            return (
                f"blocked_dangerous_key: key '{key}' is blocked by default safety policy. "
                "Pass allow_dangerous=true only when explicitly instructed by the user."
            )
        return None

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

    def check_launch_command(self, command: str, allow_dangerous: bool = False) -> str | None:
        if allow_dangerous:
            return None
        base = os.path.basename(command.strip()).lower()
        stem = os.path.splitext(base)[0]
        if stem in DANGEROUS_LAUNCH_COMMANDS or base in DANGEROUS_LAUNCH_COMMANDS:
            return (
                f"blocked_dangerous_command: launching '{command}' is blocked by default safety policy. "
                "Pass allow_dangerous=true only when explicitly confirmed by the user."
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

    def check_protected_interaction(
        self, process_name: str, window_title: str, allow_dangerous: bool = False
    ) -> str | None:
        if allow_dangerous:
            return None
        combined = f"{process_name} {window_title}".lower()
        for kw in PROTECTED_INTERACTION_KEYWORDS:
            if kw in combined:
                return (
                    f"blocked_protected_window: automated input on OS security surface '{window_title}' ({process_name}) "
                    "is blocked by default safety policy."
                )
        return None

    def check_rate_limit(self, action: str, now: float | None = None) -> str | None:
        """Sliding-window rate limiter preventing runaway desktop action bursts."""
        if action in PASSIVE_OR_META_ACTIONS or self.rate_limit_max_actions <= 0:
            return None
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.rate_limit_window_sec
        self._action_timestamps = [t for t in self._action_timestamps if t > cutoff]
        if len(self._action_timestamps) >= self.rate_limit_max_actions:
            return (
                f"rate_limited: exceeded {self.rate_limit_max_actions} actions within "
                f"{self.rate_limit_window_sec:.1f}s. Pause or call desktop_status(command='reset_guard') if intentional."
            )
        self._action_timestamps.append(ts)
        return None

    def check_repeat(
        self,
        action: str,
        target_sig: str,
        delivery: str,
        snapshot_id: str | None,
    ) -> str | None:
        """Suppress identical repeated actions within 5s if no UI change was observed."""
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
        self._action_timestamps.clear()

    def describe_policy(self) -> dict[str, object]:
        user_pol = self.get_user_policy()
        return {
            "repeat_window_sec": self.repeat_window_sec,
            "rate_limit_max_actions": self.rate_limit_max_actions,
            "rate_limit_window_sec": self.rate_limit_window_sec,
            "blocked_hotkeys": ["+".join(sorted(hk)) for hk in sorted(DANGEROUS_HOTKEYS, key=lambda s: sorted(s))],
            "blocked_single_keys": sorted(DANGEROUS_SINGLE_KEYS),
            "blocked_launch_commands": sorted(DANGEROUS_LAUNCH_COMMANDS),
            "protected_processes": list(PROTECTED_PROCESS_KEYWORDS),
            "protected_interaction_surfaces": list(PROTECTED_INTERACTION_KEYWORDS),
            "user_policy_path": str(self.policy_path or default_policy_path()),
            "user_policy": user_pol.to_dict(),
            "emergency_stop": "Hold ESC during action dispatch to abort immediately (no global mouse hook, immune to zero-delta WM_MOUSEMOVE lockups).",
        }
