"""Dual-engine adaptive OCR manager: RapidOCR (high accuracy, optional) + WinRT OCR (zero-dependency fallback) + frame-hash cache."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from PIL import Image

from omni_desktop_mcp.models import OcrItem, Rect


class _WinRTOcrClient:
    """Persistent PowerShell WinRT OCR subprocess (~150ms warm, zero extra dependencies)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._languages: list[str] = []
        self._script = Path(__file__).with_name("winrt_ocr_worker.ps1")
        atexit.register(self.close)

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self._script),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline().strip()
        if not ready_line:
            raise RuntimeError("WinRT OCR worker exited before reporting ready.")
        info = json.loads(ready_line)
        self._languages = list(info.get("languages") or [])

    def available_languages(self) -> list[str]:
        with self._lock:
            try:
                self._ensure_started()
                return list(self._languages)
            except Exception:
                return []

    def recognize(self, image: Image.Image, lang: str = "auto") -> list[dict[str, Any]]:
        fd, tmp_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            image.save(tmp_path, format="PNG", compress_level=1)
            with self._lock:
                self._ensure_started()
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                req = json.dumps({"path": tmp_path, "lang": lang}, ensure_ascii=False)
                self._proc.stdin.write(req + "\n")
                self._proc.stdin.flush()
                resp_line = self._proc.stdout.readline().strip()
                if not resp_line:
                    self.close()
                    raise RuntimeError("WinRT OCR worker returned empty response.")
                data = json.loads(resp_line)
                if not data.get("ok"):
                    raise RuntimeError(data.get("error") or "WinRT OCR failed")
                return list(data.get("lines") or [])
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write('{"cmd":"quit"}\n')
                    self._proc.stdin.flush()
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None


class _RapidOcrClient:
    """Lazy-loaded RapidOCR wrapper supporting both rapidocr v2/v3 (Python 3.13+) and rapidocr_onnxruntime v1 (<3.13)."""

    def __init__(self, min_score: float = 0.5) -> None:
        self._lock = threading.Lock()
        self._engine: Any = None
        self._api_version: str | None = None
        self._probe_done = False
        self._available = False
        self._min_score = min_score

    def is_installed(self) -> bool:
        if not self._probe_done:
            import importlib.util

            if importlib.util.find_spec("rapidocr") is not None:
                self._available = True
                self._api_version = "v3"
            elif importlib.util.find_spec("rapidocr_onnxruntime") is not None:
                self._available = True
                self._api_version = "v1"
            else:
                self._available = False
                self._api_version = None
            self._probe_done = True
        return self._available

    @property
    def api_version(self) -> str | None:
        self.is_installed()
        return self._api_version

    def _ensure_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        if not self.is_installed():
            raise RuntimeError("RapidOCR is not installed. Install with: pip install omni-desktop-mcp[ocr]")
        if self._api_version == "v3":
            import logging
            from rapidocr import RapidOCR  # type: ignore

            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            self._engine = RapidOCR()
        else:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            self._engine = RapidOCR()
        return self._engine

    def recognize(self, image: Image.Image) -> list[dict[str, Any]]:
        import numpy as np

        scale = 1.0
        work_img = image
        # Upscale small crops / narrow strips so thin UI fonts are crisp for PP-OCR
        if min(image.width, image.height) < 360 and max(image.width, image.height) <= 1200:
            scale = 2.0
            work_img = image.resize(
                (image.width * 2, image.height * 2),
                Image.Resampling.LANCZOS,
            )

        arr = np.array(work_img.convert("RGB"))
        with self._lock:
            engine = self._ensure_engine()
            raw = engine(arr)

        lines: list[dict[str, Any]] = []
        if raw is None:
            return lines

        if self._api_version == "v3" and hasattr(raw, "txts"):
            boxes = getattr(raw, "boxes", None)
            txts = getattr(raw, "txts", None) or ()
            scores = getattr(raw, "scores", None) or ()
            if boxes is None or len(txts) == 0:
                return lines
            for idx, txt in enumerate(txts):
                score = float(scores[idx]) if idx < len(scores) else 1.0
                if score < self._min_score:
                    continue
                text = str(txt).strip()
                if not text:
                    continue
                poly = boxes[idx]
                xs = [float(pt[0]) for pt in poly]
                ys = [float(pt[1]) for pt in poly]
                x1, y1, x2, y2 = min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale
                lines.append(
                    {
                        "text": text,
                        "x": int(x1),
                        "y": int(y1),
                        "w": max(1, int(round(x2 - x1))),
                        "h": max(1, int(round(y2 - y1))),
                        "score": round(score, 3),
                    }
                )
        else:
            # v1 returns (result_list, elapse) where each item is [box, text, score]
            items = raw[0] if isinstance(raw, tuple) else raw
            if not items:
                return lines
            for entry in items:
                if not entry or len(entry) < 3:
                    continue
                poly, txt, score = entry[0], entry[1], float(entry[2])
                if score < self._min_score:
                    continue
                text = str(txt).strip()
                if not text:
                    continue
                xs = [float(pt[0]) for pt in poly]
                ys = [float(pt[1]) for pt in poly]
                x1, y1, x2, y2 = min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale
                lines.append(
                    {
                        "text": text,
                        "x": int(x1),
                        "y": int(y1),
                        "w": max(1, int(round(x2 - x1))),
                        "h": max(1, int(round(y2 - y1))),
                        "score": round(score, 3),
                    }
                )

        # Sort reading order top-to-bottom, left-to-right
        lines.sort(key=lambda item: (item["y"] // 12, item["x"]))
        return lines


def compute_frame_hash(image: Image.Image) -> str:
    """Fast perceptual-like digest on a 160x90 grayscale thumbnail (<1 ms)."""
    thumb = image.convert("L").resize((160, 90), Image.Resampling.BILINEAR)
    return hashlib.md5(thumb.tobytes(), usedforsecurity=False).hexdigest()


class OcrManager:
    """Routes OCR calls between RapidOCR and WinRT with frame-hash micro-caching."""

    def __init__(
        self,
        rapid: Any | None = None,
        winrt: Any | None = None,
        max_cache_entries: int = 16,
    ) -> None:
        self._rapid = rapid if rapid is not None else _RapidOcrClient()
        self._winrt = winrt if winrt is not None else _WinRTOcrClient()
        self._cache: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        self._cache_order: list[tuple[str, str, str]] = []
        self._max_cache = max_cache_entries
        self._last_engine_used: str = "none"
        self._last_cache_hit: bool = False

    def capabilities(self) -> dict[str, Any]:
        rapid_ok = self._rapid.is_installed()
        winrt_langs = self._winrt.available_languages()
        default_eng = "winrt" if winrt_langs else ("rapidocr" if rapid_ok else "winrt")
        return {
            "default_engine": default_eng,
            "rapidocr_installed": rapid_ok,
            "rapidocr_api": getattr(self._rapid, "api_version", None),
            "winrt_languages": winrt_langs,
            "last_engine_used": self._last_engine_used,
            "last_cache_hit": self._last_cache_hit,
        }

    def clear_cache(self) -> None:
        self._cache.clear()
        self._cache_order.clear()

    def _select_engine(self, requested: str) -> str:
        req = (requested or "auto").strip().lower()
        if req == "auto":
            env_pref = os.environ.get("OMNI_DESKTOP_OCR_ENGINE", "").strip().lower()
            if env_pref in {"rapidocr", "winrt"}:
                req = env_pref
        if req == "rapidocr":
            if not self._rapid.is_installed():
                raise RuntimeError("RapidOCR requested but not installed. Run: pip install omni-desktop-mcp[ocr]")
            return "rapidocr"
        if req == "winrt":
            return "winrt"
        # Fast-first routing: WinRT (~140 ms) when languages are installed, else RapidOCR.
        if self._winrt.available_languages():
            return "winrt"
        return "rapidocr" if self._rapid.is_installed() else "winrt"

    def recognize(
        self,
        image: Image.Image,
        origin_rect: Rect,
        window_ref: str,
        lang: str = "auto",
        engine: str = "auto",
    ) -> tuple[list[OcrItem], str, bool]:
        """Run OCR and return (items_in_physical_screen_coords, engine_used, cache_hit)."""
        selected = self._select_engine(engine)
        fhash = compute_frame_hash(image)
        cache_key = (selected, lang, fhash)

        if cache_key in self._cache:
            raw_lines = self._cache[cache_key]
            self._last_engine_used = selected
            self._last_cache_hit = True
            return self._to_items(raw_lines, origin_rect, window_ref), selected, True

        used = selected
        is_auto = (engine or "auto").strip().lower() == "auto"
        if selected == "winrt":
            try:
                raw_lines = self._winrt.recognize(image, lang=lang)
            except Exception:
                if not is_auto or not self._rapid.is_installed():
                    raise
                used = "rapidocr"
                raw_lines = self._rapid.recognize(image)
        else:
            try:
                raw_lines = self._rapid.recognize(image)
            except Exception:
                if not is_auto:
                    raise
                used = "winrt"
                raw_lines = self._winrt.recognize(image, lang=lang)

        self._last_engine_used = used
        self._last_cache_hit = False

        actual_key = (used, lang, fhash)
        self._cache[actual_key] = raw_lines
        self._cache_order.append(actual_key)
        while len(self._cache_order) > self._max_cache:
            old = self._cache_order.pop(0)
            self._cache.pop(old, None)

        return self._to_items(raw_lines, origin_rect, window_ref), used, False

    @staticmethod
    def _to_items(raw_lines: list[dict[str, Any]], origin_rect: Rect, window_ref: str) -> list[OcrItem]:
        items: list[OcrItem] = []
        for idx, line in enumerate(raw_lines, start=1):
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            rx = origin_rect.x + int(line.get("x", 0))
            ry = origin_rect.y + int(line.get("y", 0))
            rw = int(line.get("w", 0))
            rh = int(line.get("h", 0))
            items.append(OcrItem(ref=f"{window_ref}:o{idx}", text=text, rect=Rect(rx, ry, rw, rh)))
        return items
