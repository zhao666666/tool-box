"""OCR 引擎工厂：按环境变量选择实现，默认本地 RapidOCR。"""
from __future__ import annotations

import os
from functools import lru_cache

from .base import OcrEngine, TextBlock

__all__ = ["OcrEngine", "TextBlock", "get_engine"]


@lru_cache(maxsize=1)
def get_engine() -> OcrEngine:
    name = os.getenv("OCR_ENGINE", "rapid").lower()
    if name == "llm":
        from .llm_engine import LlmEngine

        return LlmEngine()
    from .rapid_engine import RapidOcrEngine

    return RapidOcrEngine()
