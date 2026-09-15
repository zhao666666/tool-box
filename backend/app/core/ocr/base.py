"""OCR 引擎抽象层：统一的文本块数据模型与引擎接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class TextBlock:
    """一行 OCR 识别结果。

    box 为四点坐标（顺时针，起点左上），单位为像素。
    """

    box: list[list[float]]
    text: str
    score: float = 1.0

    @property
    def x0(self) -> float:
        return min(p[0] for p in self.box)

    @property
    def y0(self) -> float:
        return min(p[1] for p in self.box)

    @property
    def x1(self) -> float:
        return max(p[0] for p in self.box)

    @property
    def y1(self) -> float:
        return max(p[1] for p in self.box)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


class OcrEngine(ABC):
    """OCR 引擎接口：输入 BGR 图像，输出文本块列表。"""

    name: str = "base"

    @abstractmethod
    def recognize(self, image) -> list[TextBlock]:
        """识别图像（np.ndarray, BGR）中的所有文本行。"""
        raise NotImplementedError

    def recognize_text_line(self, image) -> tuple[str, float] | None:
        """把整张小图当作单行文本直接识别（不做检测）。

        用于符号单元格（如仅含 ★）等检测模型找不到文本行的场景，
        返回 (文本, 置信度)，引擎不支持时返回 None。
        """
        return None
