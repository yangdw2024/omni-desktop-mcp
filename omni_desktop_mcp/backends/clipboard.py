"""Rich system clipboard support for Windows: text, PNG/DIB images, and CF_HDROP file lists."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import struct
import time
from pathlib import Path

from PIL import Image

from omni_desktop_mcp.models import ActionResult


def _ensure_windows() -> None:
    import sys

    if sys.platform != "win32":
        raise RuntimeError("Rich clipboard operations are currently implemented for Windows.")


def _open_clipboard_with_retry(win32clipboard, retries: int = 12, delay_sec: float = 0.025) -> None:
    for attempt in range(retries):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception:
            if attempt + 1 >= retries:
                raise
            time.sleep(delay_sec)


def clipboard_op(
    op: str,
    text: str | None = None,
    files: list[str] | None = None,
    image_path: str | None = None,
) -> ActionResult:
    _ensure_windows()
    import win32clipboard
    import win32con

    kind = (op or "").strip().lower()

    if kind == "get_text":
        _open_clipboard_with_retry(win32clipboard)
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                val = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
                return ActionResult(
                    ok=True,
                    action="clipboard",
                    delivery_used="background",
                    message=f"Read {len(val)} chars from clipboard.",
                    details={"text": val[:4000], "truncated": len(val) > 4000, "length": len(val)},
                )
            return ActionResult(ok=True, action="clipboard", delivery_used="background", message="Clipboard has no Unicode text.", details={"text": "", "length": 0})
        finally:
            win32clipboard.CloseClipboard()

    if kind == "set_text":
        if text is None:
            return ActionResult(ok=False, action="clipboard", error_code="invalid_args", message="Provide 'text' for clipboard set_text.")
        _open_clipboard_with_retry(win32clipboard)
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
        return ActionResult(ok=True, action="clipboard", delivery_used="background", message=f"Copied {len(text)} chars to clipboard.")

    if kind == "get_files":
        _open_clipboard_with_retry(win32clipboard)
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
                items = list(win32clipboard.GetClipboardData(win32con.CF_HDROP) or ())
                return ActionResult(
                    ok=True,
                    action="clipboard",
                    delivery_used="background",
                    message=f"Clipboard contains {len(items)} file(s).",
                    details={"files": items},
                )
            return ActionResult(ok=True, action="clipboard", delivery_used="background", message="Clipboard has no files.", details={"files": []})
        finally:
            win32clipboard.CloseClipboard()

    if kind == "set_files":
        if not files:
            return ActionResult(ok=False, action="clipboard", error_code="invalid_args", message="Provide non-empty 'files' list for clipboard set_files.")
        resolved: list[str] = []
        for f in files:
            if "\x00" in f:
                return ActionResult(ok=False, action="clipboard", error_code="invalid_args", message="Null byte in file path.")
            p = Path(f).expanduser().resolve()
            if not p.exists():
                return ActionResult(ok=False, action="clipboard", error_code="file_not_found", message=f"File does not exist: {p}")
            resolved.append(str(p))

        # DROPFILES struct: pFiles (I=20), pt.x (i=0), pt.y (i=0), fNC (i=0), fWide (i=1) -> 20 bytes
        header = struct.pack("<Iiiii", 20, 0, 0, 0, 1)
        payload = ("\0".join(resolved) + "\0\0").encode("utf-16-le")
        blob = header + payload

        kernel32 = ctypes.windll.kernel32
        GMEM_MOVEABLE = 0x0002
        GMEM_ZEROINIT = 0x0040
        kernel32.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
        kernel32.GlobalAlloc.restype = wt.HGLOBAL
        kernel32.GlobalLock.argtypes = (wt.HGLOBAL,)
        kernel32.GlobalLock.restype = wt.LPVOID
        kernel32.GlobalUnlock.argtypes = (wt.HGLOBAL,)
        kernel32.GlobalFree.argtypes = (wt.HGLOBAL,)

        hglobal = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(blob))
        if not hglobal:
            return ActionResult(ok=False, action="clipboard", error_code="memory_error", message="GlobalAlloc failed for CF_HDROP.")
        ptr = kernel32.GlobalLock(hglobal)
        if not ptr:
            kernel32.GlobalFree(hglobal)
            return ActionResult(ok=False, action="clipboard", error_code="memory_error", message="GlobalLock failed for CF_HDROP.")
        try:
            ctypes.memmove(ptr, blob, len(blob))
        finally:
            kernel32.GlobalUnlock(hglobal)

        user32 = ctypes.windll.user32
        user32.SetClipboardData.argtypes = (wt.UINT, wt.HANDLE)
        user32.SetClipboardData.restype = wt.HANDLE

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            res = user32.SetClipboardData(win32con.CF_HDROP, hglobal)
            if not res:
                kernel32.GlobalFree(hglobal)
                return ActionResult(ok=False, action="clipboard", error_code="clipboard_error", message="SetClipboardData(CF_HDROP) failed.")
        finally:
            win32clipboard.CloseClipboard()
        return ActionResult(
            ok=True,
            action="clipboard",
            delivery_used="background",
            message=f"Placed {len(resolved)} file(s) onto clipboard (CF_HDROP). Use Ctrl+V to paste into target app.",
            details={"files": resolved},
        )

    if kind == "set_image":
        if not image_path:
            return ActionResult(ok=False, action="clipboard", error_code="invalid_args", message="Provide 'image_path' for clipboard set_image.")
        p = Path(image_path).expanduser().resolve()
        if not p.is_file():
            return ActionResult(ok=False, action="clipboard", error_code="file_not_found", message=f"Image not found: {p}")
        img = Image.open(p).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="BMP")
        dib_data = buf.getvalue()[14:]  # strip 14-byte BMP file header -> CF_DIB
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_DIB, dib_data)
        finally:
            win32clipboard.CloseClipboard()
        return ActionResult(
            ok=True,
            action="clipboard",
            delivery_used="background",
            message=f"Copied image ({img.width}x{img.height}) to clipboard (CF_DIB).",
            details={"image_path": str(p), "size": [img.width, img.height]},
        )

    return ActionResult(
        ok=False,
        action="clipboard",
        error_code="invalid_args",
        message=f"Unknown clipboard_op '{op}'. Use get_text, set_text, get_files, set_files, or set_image.",
    )
