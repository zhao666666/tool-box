"""转换管线：预处理 → 表格/文本路由 → OCR → 结构化结果。"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .figures import PageImage, extract_figures
from .layout import Paragraph, build_paragraphs
from .ocr.base import OcrEngine
from .preprocess import prepare
from .table import TableGrid, extract_table

logger = logging.getLogger(__name__)


@dataclass
class PageResult:
    """一张图片的转换结果。"""

    kind: str  # "text" | "table"
    paragraphs: list[Paragraph] = field(default_factory=list)
    table: TableGrid | None = None
    image_path: str = ""  # 预处理后的图片（可搜索 PDF 用）
    width: int = 0
    height: int = 0
    # 表格页中位于表格框之外的上/下方内容（医院抬头、logo、落款日期等），
    # 按 y 位置排序，元素为 Paragraph 或 PageImage
    extra_before: list = field(default_factory=list)
    extra_after: list = field(default_factory=list)

    def preview_text(self) -> str:
        sections = [_item_text(i) for i in self.extra_before]
        if self.kind == "table" and self.table is not None:
            rows = self.table.text_matrix()
            sections.append("\n".join("\t".join(row) for row in rows))
        else:
            sections.append("\n\n".join(p.text for p in self.paragraphs))
        sections.extend(_item_text(i) for i in self.extra_after)
        return "\n".join(s for s in sections if s)


@dataclass
class DocumentResult:
    pages: list[PageResult] = field(default_factory=list)


def _item_text(item) -> str:
    """预览文本：段落取文字，图形区域给占位说明。"""
    if isinstance(item, PageImage):
        return "（logo/图形）"
    return item.text


def _item_y(item) -> float:
    """内容项的纵向位置，用于排序。"""
    if isinstance(item, PageImage):
        return item.y_center
    return item.lines[0].y0 if item.lines else 0.0


def _block_box(b) -> tuple[float, float, float, float]:
    return (b.x0, b.y0, b.x1, b.y1)


def _ocr_outside_table(image: np.ndarray, bbox: tuple[int, int, int, int],
                       engine: OcrEngine) -> tuple[list[Paragraph], list[Paragraph], list]:
    """把表格区域涂白后 OCR 其余部分，按表格位置分成表格前/后两组段落。"""
    masked = image.copy()
    x0, y0, x1, y1 = bbox
    masked[max(0, y0 - 4):y1 + 4, max(0, x0 - 4):x1 + 4] = 255
    blocks = engine.recognize(masked)
    # 中心点落在表格 y 区间内的块（如贴边文字）不丢弃，归入表格前内容
    before = [b for b in blocks if b.cy < y1]
    after = [b for b in blocks if b.cy >= y1]
    return build_paragraphs(before), build_paragraphs(after), blocks


class ConversionPipeline:
    def __init__(self, engine: OcrEngine) -> None:
        self.engine = engine

    def process_images(self, paths: list[str], workdir: Path) -> DocumentResult:
        result = DocumentResult()
        for i, src in enumerate(paths):
            image = prepare(src)
            preprocessed_path = str(workdir / f"page_{i:02d}.png")
            cv2.imwrite(preprocessed_path, image)
            height, width = image.shape[:2]

            table = None
            try:
                table = extract_table(image, self.engine)
            except Exception:
                logger.warning("表格提取失败，回退到文本管线", exc_info=True)

            if table is not None:
                logger.info("图片 %s: 检测到表格 %d×%d", src, table.n_rows, table.n_cols)
                try:
                    extra_before, extra_after, blocks = _ocr_outside_table(image, table.bbox, self.engine)
                except Exception:
                    logger.warning("表格外文字提取失败", exc_info=True)
                    extra_before, extra_after, blocks = [], []
                # 表格/文字之外的区域可能是 logo、印章，裁剪后嵌入输出
                figures = extract_figures(
                    image, [_block_box(b) for b in blocks], [table.bbox],
                    workdir, prefix=f"fig{i}")
                for fig in figures:
                    if fig.y_center < table.bbox[1]:
                        extra_before.append(fig)
                    elif fig.y_center > table.bbox[3]:
                        extra_after.append(fig)
                extra_before.sort(key=_item_y)
                extra_after.sort(key=_item_y)
                result.pages.append(PageResult(
                    kind="table", table=table, image_path=preprocessed_path,
                    width=width, height=height,
                    extra_before=extra_before, extra_after=extra_after))
            else:
                blocks = self.engine.recognize(image)
                paragraphs = build_paragraphs(blocks)
                logger.info("图片 %s: 识别到 %d 行文本，聚合为 %d 段",
                            src, len(blocks), len(paragraphs))
                figures = extract_figures(
                    image, [_block_box(b) for b in blocks], [],
                    workdir, prefix=f"fig{i}")
                figures.sort(key=_item_y)
                result.pages.append(PageResult(kind="text", paragraphs=paragraphs,
                                               image_path=preprocessed_path,
                                               width=width, height=height,
                                               extra_before=figures))
        return result
