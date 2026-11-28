"""Snapshot registry, ref resolution, freshness checks, and compact incremental diffs."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from omni_desktop_mcp.models import ElementNode, OcrItem, Snapshot, WindowInfo


@dataclass
class DiffReport:
    added: list[ElementNode]
    changed: list[ElementNode]
    removed: list[ElementNode]
    unchanged_count: int

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def format_lines(self) -> list[str]:
        lines: list[str] = []
        if not self.has_changes:
            lines.append(f"(no UI changes; {self.unchanged_count} elements unchanged)")
            return lines
        for el in self.added:
            lines.append(f"+ {el.to_compact_line()}")
        for el in self.changed:
            lines.append(f"~ {el.to_compact_line()}")
        for el in self.removed:
            lines.append(f"- [{el.ref}] <{el.control_type}> \"{el.name}\"")
        if self.unchanged_count:
            lines.append(f"({self.unchanged_count} unchanged elements omitted)")
        return lines


class SnapshotStore:
    """Keeps recent desktop snapshots, stable window aliases, and computes UI diffs."""

    def __init__(self, max_snapshots: int = 24, ttl_seconds: float = 300.0) -> None:
        self._max_snapshots = max_snapshots
        self._ttl_seconds = ttl_seconds
        self._snapshots: dict[str, Snapshot] = {}
        self._order: list[str] = []
        self._latest_by_handle: dict[int, str] = {}
        self._handle_to_alias: dict[int, str] = {}
        self._alias_to_handle: dict[str, int] = {}
        self._next_window_idx = 1

    def get_or_assign_window_ref(self, handle: int) -> str:
        if handle in self._handle_to_alias:
            return self._handle_to_alias[handle]
        ref = f"w{self._next_window_idx}"
        self._next_window_idx += 1
        self._handle_to_alias[handle] = ref
        self._alias_to_handle[ref] = handle
        return ref

    def resolve_window_ref(self, ref: str) -> int | None:
        return self._alias_to_handle.get(ref.strip().lower())

    def new_snapshot_id(self) -> str:
        return f"s{uuid.uuid4().hex[:8]}"

    def save(self, snapshot: Snapshot) -> DiffReport | None:
        prev_id = self._latest_by_handle.get(snapshot.window.handle)
        prev = self._snapshots.get(prev_id) if prev_id else None
        diff = self.compute_diff(prev, snapshot) if prev else None

        self._snapshots[snapshot.snapshot_id] = snapshot
        self._order.append(snapshot.snapshot_id)
        self._latest_by_handle[snapshot.window.handle] = snapshot.snapshot_id

        while len(self._order) > self._max_snapshots:
            old_id = self._order.pop(0)
            old_snap = self._snapshots.pop(old_id, None)
            if old_snap and self._latest_by_handle.get(old_snap.window.handle) == old_id:
                del self._latest_by_handle[old_snap.window.handle]
        return diff

    @staticmethod
    def compute_diff(prev: Snapshot, curr: Snapshot) -> DiffReport:
        prev_by_fp: dict[str, ElementNode] = {el.fingerprint(): el for el in prev.elements.values()}
        curr_by_fp: dict[str, ElementNode] = {el.fingerprint(): el for el in curr.elements.values()}

        added: list[ElementNode] = []
        changed: list[ElementNode] = []
        removed: list[ElementNode] = []
        unchanged = 0

        for fp, el in curr_by_fp.items():
            old = prev_by_fp.get(fp)
            if old is None:
                added.append(el)
            elif old.state_signature() != el.state_signature():
                changed.append(el)
            else:
                unchanged += 1

        for fp, old in prev_by_fp.items():
            if fp not in curr_by_fp:
                removed.append(old)

        return DiffReport(added=added, changed=changed, removed=removed, unchanged_count=unchanged)

    @staticmethod
    def ocr_changed(prev: Snapshot | None, curr: Snapshot) -> bool:
        if prev is None:
            return True
        prev_sig = [(o.text, o.rect.x // 8, o.rect.y // 8) for o in prev.ocr_items.values()]
        curr_sig = [(o.text, o.rect.x // 8, o.rect.y // 8) for o in curr.ocr_items.values()]
        return prev_sig != curr_sig

    def get(self, snapshot_id: str) -> Snapshot | None:
        snap = self._snapshots.get(snapshot_id)
        if snap is None:
            return None
        if (time.monotonic() - snap.created_at) > self._ttl_seconds:
            return None
        return snap

    def latest(self) -> Snapshot | None:
        if not self._order:
            return None
        return self.get(self._order[-1])

    def latest_for_handle(self, handle: int) -> Snapshot | None:
        sid = self._latest_by_handle.get(handle)
        return self.get(sid) if sid else None

    def resolve_target(
        self, target: str, snapshot_id: str | None = None
    ) -> tuple[Snapshot | None, ElementNode | OcrItem | None, str | None]:
        """Resolve a target ref like 'w1:e3' or 'w1:o1' against a fresh snapshot."""
        snap: Snapshot | None = None
        if snapshot_id:
            snap = self.get(snapshot_id)
            if snap is None:
                return (
                    None,
                    None,
                    f"stale_snapshot: snapshot '{snapshot_id}' expired or unknown. Call desktop_observe first.",
                )
        else:
            # Find by window prefix if present (e.g. w1:e3)
            if ":" in target:
                wref = target.split(":", 1)[0].strip().lower()
                hwnd = self.resolve_window_ref(wref)
                if hwnd is not None:
                    snap = self.latest_for_handle(hwnd)
            if snap is None:
                snap = self.latest()
            if snap is None:
                return (
                    None,
                    None,
                    "no_snapshot: no active observation snapshot. Call desktop_observe first.",
                )

        if target in snap.elements:
            return snap, snap.elements[target], None
        if target in snap.ocr_items:
            return snap, snap.ocr_items[target], None
        return (
            snap,
            None,
            f"unknown_ref: target '{target}' not found in snapshot '{snap.snapshot_id}'. Call desktop_observe to refresh.",
        )

    def invalidate_window(self, handle: int) -> None:
        sid = self._latest_by_handle.pop(handle, None)
        if sid:
            self._snapshots.pop(sid, None)
            if sid in self._order:
                self._order.remove(sid)

    def clear(self) -> int:
        count = len(self._snapshots)
        self._snapshots.clear()
        self._order.clear()
        self._latest_by_handle.clear()
        return count

    def summary(self) -> dict[str, object]:
        now = time.monotonic()
        active = []
        for sid in self._order[-8:]:
            snap = self._snapshots.get(sid)
            if not snap:
                continue
            age = round(now - snap.created_at, 1)
            active.append(
                {
                    "snapshot_id": sid,
                    "window_ref": snap.window.ref,
                    "title": snap.window.title[:50],
                    "mode": snap.mode,
                    "elements": len(snap.elements),
                    "ocr_items": len(snap.ocr_items),
                    "age_sec": age,
                }
            )
        return {"active_snapshots": len(self._snapshots), "recent": active}
