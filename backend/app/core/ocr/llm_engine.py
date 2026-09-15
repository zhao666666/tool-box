"""视觉大模型 OCR 引擎（v2 预留占位）。

规划：调用 OpenAI 兼容的视觉大模型接口（GLM-4V / Qwen-VL 等），
让模型直接输出带坐标的 JSON 文本块，用于复杂版面与无框线表格，
作为本地 RapidOCR 效果不佳时的兜底方案。

启用方式（实现后）：环境变量 OCR_ENGINE=llm，
并通过 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL 配置。
"""
from __future__ import annotations

import os

from .base import OcrEngine, TextBlock


class LlmEngine(OcrEngine):
    name = "llm"

    def __init__(self) -> None:
        self.api_key = os.getenv("LLM_API_KEY", "")
        self.base_url = os.getenv("LLM_BASE_URL", "")
        self.model = os.getenv("LLM_MODEL", "")

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model)

    def recognize(self, image) -> list[TextBlock]:
        raise NotImplementedError(
            "视觉大模型引擎为 v2 预留能力，尚未实现；"
            "当前请使用默认的本地 RapidOCR 引擎（不设置 OCR_ENGINE 即可）。"
        )
