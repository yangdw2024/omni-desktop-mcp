"""Unit tests for dual-engine OcrManager: routing, fallback, and frame-hash micro-cache."""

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
    def __init__(self):
        self.calls = 0

    def available_languages(self):
        return ["en-US", "zh-Hans-CN"]

    def recognize(self, image: Image.Image, lang: str = "auto"):
        self.calls += 1
        return [{"text": "WinRTLine", "x": 5, "y": 8, "w": 60, "h": 16}]


def _sample_img(color: str = "white") -> Image.Image:
    im = Image.new("RGB", (200, 100), color)
    ImageDraw.Draw(im).rectangle([10, 10, 80, 40], fill="black")
    return im


def test_auto_prefers_rapid_and_caches_identical_frames():
    rapid = _FakeRapid(installed=True)
    winrt = _FakeWinRT()
    mgr = OcrManager(rapid=rapid, winrt=winrt)

    img = _sample_img("white")
    origin = Rect(100, 200, 200, 100)

    items1, eng1, hit1 = mgr.recognize(img, origin, "w1", engine="auto")
    assert eng1 == "rapidocr" and hit1 is False
    assert rapid.calls == 1 and winrt.calls == 0
    assert items1[0].text == "RapidLine"
    assert items1[0].rect == Rect(110, 220, 80, 18)

    # Identical frame should hit cache (0 extra OCR calls)
    items2, eng2, hit2 = mgr.recognize(img, origin, "w1", engine="auto")
    assert eng2 == "rapidocr" and hit2 is True
    assert rapid.calls == 1
    assert items2[0].text == "RapidLine"

    # Explicit winrt override works even when RapidOCR is installed
    items3, eng3, hit3 = mgr.recognize(img, origin, "w1", engine="winrt")
    assert eng3 == "winrt" and hit3 is False
    assert winrt.calls == 1
    assert items3[0].text == "WinRTLine"


def test_auto_falls_back_to_winrt_when_rapid_missing_or_errors():
    # Case 1: RapidOCR not installed
    rapid_missing = _FakeRapid(installed=False)
    winrt = _FakeWinRT()
    mgr = OcrManager(rapid=rapid_missing, winrt=winrt)
    items, eng, hit = mgr.recognize(_sample_img(), Rect(0, 0, 200, 100), "w1", engine="auto")
    assert eng == "winrt" and hit is False and items[0].text == "WinRTLine"
    with pytest.raises(RuntimeError, match="RapidOCR requested"):
        mgr.recognize(_sample_img(), Rect(0, 0, 200, 100), "w1", engine="rapidocr")

    # Case 2: RapidOCR throws in auto mode -> seamlessly degrades to WinRT
    rapid_broken = _FakeRapid(installed=True, fail=True)
    winrt2 = _FakeWinRT()
    mgr2 = OcrManager(rapid=rapid_broken, winrt=winrt2)
    items2, eng2, _ = mgr2.recognize(_sample_img("gray"), Rect(0, 0, 200, 100), "w1", engine="auto")
    assert eng2 == "winrt" and items2[0].text == "WinRTLine"
