"""RapidOCR 本地引擎（默认）：onnxruntime 推理，无需 paddlepaddle。"""
from __future__ import annotations

import logging

from .base import OcrEngine, TextBlock

logger = logging.getLogger(__name__)


class RapidOcrEngine(OcrEngine):
    name = "rapidocr"

    def __init__(self) -> None:
        from rapidocr_onnxruntime import RapidOCR

        self._ocr = RapidOCR()

    def recognize(self, image) -> list[TextBlock]:
        result, _ = self._ocr(image)
        if not result:
            return []
        blocks: list[TextBlock] = []
        for item in result:
            box, text, score = item[0], item[1], item[2]
            blocks.append(TextBlock(box=[[float(x), float(y)] for x, y in box], text=str(text), score=float(score)))
        return blocks

    def recognize_text_line(self, image) -> tuple[str, float] | None:
        # 跳过检测模型，把整张小图按单行文本识别，适合符号单元格（★ 等）
        result, _ = self._ocr(image, use_det=False, use_cls=True, use_rec=True)
        if not result:
            return None
        item = result[0]
        # use_det=False 时元素为 [text, score]；带检测时为 [box, text, score]
        if len(item) == 2:
            return str(item[0]).strip(), float(item[1])
        return str(item[1]).strip(), float(item[2])
