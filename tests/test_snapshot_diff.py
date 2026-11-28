"""Unit tests for SnapshotStore: ref resolution, stale snapshot rejection, and incremental diffs."""

from __future__ import annotations

import time

from omni_desktop_mcp.models import ElementNode, Rect, Snapshot, WindowInfo
from omni_desktop_mcp.snapshot_store import SnapshotStore


def _make_window(handle: int = 1001, ref: str = "w1") -> WindowInfo:
    return WindowInfo(
        ref=ref,
        handle=handle,
        title="Test Window",
        process_name="test.exe",
        pid=42,
        rect=Rect(0, 0, 800, 600),
    )


def _make_el(ref: str, name: str, val: str = "", x: int = 10) -> ElementNode:
    return ElementNode(
        ref=ref,
        control_type="Edit" if val != "" else "Button",
        name=name,
        rect=Rect(x, 20, 120, 30),
        value=val,
        patterns=["Value"] if val != "" else ["Invoke"],
    )


def test_incremental_diff_added_changed_removed():
    store = SnapshotStore()
    win = _make_window()
    wref = store.get_or_assign_window_ref(win.handle)
    win.ref = wref

    s1 = Snapshot(
        snapshot_id="s1",
        created_at=time.monotonic(),
        window=win,
        mode="tree",
        elements={
            "w1:e1": _make_el("w1:e1", "Name", val="old", x=10),
            "w1:e2": _make_el("w1:e2", "Cancel", x=200),
        },
    )
    assert store.save(s1) is None

    s2 = Snapshot(
        snapshot_id="s2",
        created_at=time.monotonic(),
        window=win,
        mode="tree",
        elements={
            "w1:e1": _make_el("w1:e1", "Name", val="new", x=10),
            "w1:e3": _make_el("w1:e3", "Submit", x=350),
        },
    )
    diff = store.save(s2)
    assert diff is not None
    assert diff.has_changes
    assert len(diff.added) == 1 and diff.added[0].name == "Submit"
    assert len(diff.changed) == 1 and diff.changed[0].value == "new"
    assert len(diff.removed) == 1 and diff.removed[0].name == "Cancel"
    formatted = "\n".join(diff.format_lines())
    assert "+ [w1:e3]" in formatted
    assert "~ [w1:e1]" in formatted
    assert "- [w1:e2]" in formatted


def test_stale_snapshot_and_unknown_ref():
    store = SnapshotStore(ttl_seconds=0.05)
    win = _make_window()
    win.ref = store.get_or_assign_window_ref(win.handle)
    s1 = Snapshot(
        snapshot_id="s_old",
        created_at=time.monotonic() - 1.0,
        window=win,
        mode="tree",
        elements={"w1:e1": _make_el("w1:e1", "OK")},
    )
    store.save(s1)
    _, _, err = store.resolve_target("w1:e1", snapshot_id="s_old")
    assert err is not None and err.startswith("stale_snapshot")

    s2 = Snapshot(
        snapshot_id="s_fresh",
        created_at=time.monotonic(),
        window=win,
        mode="tree",
        elements={"w1:e1": _make_el("w1:e1", "OK")},
    )
    store.save(s2)
    snap, obj, err2 = store.resolve_target("w1:e1", snapshot_id="s_fresh")
    assert err2 is None and snap is s2 and obj is not None

    _, _, err3 = store.resolve_target("w1:e999", snapshot_id="s_fresh")
    assert err3 is not None and err3.startswith("unknown_ref")
