"""Unit tests for dual-engine OcrManager: fast-first WinRT routing, RapidOCR fallback, and frame-hash micro-cache."""

from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from omni_desktop_mcp.backends.ocr import OcrManager
from omni_desktop_mcp.models import Rect


class _FakeRapid:
    def __init__(self, installed: bool = True, fail: bool = False):
        self._installed = installed
        self._fail = fail
        self.calls = 0
        self.api_version = "v3" if installed else None

    def is_installed(self) -> bool:
        return self._installed

    def recognize(self, image: Image.Image):
        self.calls += 1
        if self._fail:
            raise RuntimeError("onnx failed")
        return [{"text": "RapidLine", "x": 10, "y": 20, "w": 80, "h": 18}]


class _FakeWinRT:
    def __init__(self, langs: list[str] | None = None, fail: bool = False):
        self.calls = 0
        self._langs = ["en-US", "zh-Hans-CN"] if langs is None else langs
        self._fail = fail

    def available_languages(self):
        return list(self._langs)

    def recognize(self, image: Image.Image, lang: str = "auto"):
        self.calls += 1
        if self._fail:
            raise RuntimeError("winrt failed")
        return [{"text": "WinRTLine", "x": 5, "y": 8, "w": 60, "h": 16}]


def _sample_img(color: str = "white") -> Image.Image:
    im = Image.new("RGB", (200, 100), color)
    ImageDraw.Draw(im).rectangle([10, 10, 80, 40], fill="black")
    return im


def test_auto_prefers_fast_winrt_and_caches_identical_frames(monkeypatch):
    monkeypatch.delenv("OMNI_DESKTOP_OCR_ENGINE", raising=False)
    rapid = _FakeRapid(installed=True)
    winrt = _FakeWinRT()
    mgr = OcrManager(rapid=rapid, winrt=winrt)

    img = _sample_img("white")
    origin = Rect(100, 200, 200, 100)

    items1, eng1, hit1 = mgr.recognize(img, origin, "w1", engine="auto")
    assert eng1 == "winrt" and hit1 is False
    assert winrt.calls == 1 and rapid.calls == 0
    assert items1[0].text == "WinRTLine"
    assert items1[0].rect == Rect(105, 208, 60, 16)

    # Identical frame should hit cache (0 extra OCR calls)
    items2, eng2, hit2 = mgr.recognize(img, origin, "w1", engine="auto")
    assert eng2 == "winrt" and hit2 is True
    assert winrt.calls == 1
    assert items2[0].text == "WinRTLine"

    # Explicit rapidocr override works even when WinRT is available
    items3, eng3, hit3 = mgr.recognize(img, origin, "w1", engine="rapidocr")
    assert eng3 == "rapidocr" and hit3 is False
    assert rapid.calls == 1
    assert items3[0].text == "RapidLine"


def test_auto_fallbacks_between_winrt_and_rapidocr(monkeypatch):
    monkeypatch.delenv("OMNI_DESKTOP_OCR_ENGINE", raising=False)

    # Case 1: WinRT has no languages -> routes to RapidOCR
    rapid = _FakeRapid(installed=True)
    winrt_empty = _FakeWinRT(langs=[])
    mgr = OcrManager(rapid=rapid, winrt=winrt_empty)
    items, eng, hit = mgr.recognize(_sample_img(), Rect(0, 0, 200, 100), "w1", engine="auto")
    assert eng == "rapidocr" and hit is False and items[0].text == "RapidLine"

    # Case 2: WinRT throws in auto mode -> seamlessly degrades to RapidOCR
    rapid2 = _FakeRapid(installed=True)
    winrt_broken = _FakeWinRT(fail=True)
    mgr2 = OcrManager(rapid=rapid2, winrt=winrt_broken)
    items2, eng2, _ = mgr2.recognize(_sample_img("gray"), Rect(0, 0, 200, 100), "w1", engine="auto")
    assert eng2 == "rapidocr" and items2[0].text == "RapidLine"

    # Case 3: RapidOCR explicitly requested when missing -> clear error
    mgr3 = OcrManager(rapid=_FakeRapid(installed=False), winrt=_FakeWinRT())
    with pytest.raises(RuntimeError, match="RapidOCR requested"):
        mgr3.recognize(_sample_img(), Rect(0, 0, 200, 100), "w1", engine="rapidocr")
