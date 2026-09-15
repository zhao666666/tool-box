"""版面重建：把 OCR 文本行聚合成段落，并识别标题。

v1 假定单栏版面。规则：
- 按行排序后，行距明显大于中位行高 0.8 倍 → 分段；
- 行首明显缩进 → 分段；
- 段内仅一行且行高明显大于中位行高 → 标题。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from .ocr.base import TextBlock

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")


def _is_cjk(text: str) -> bool:
    return bool(text) and bool(_CJK_RE.search(text[-1]))


def join_lines(parts: list[str]) -> str:
    """段落内行拼接：中文之间不加空格，其他情况加空格。"""
    if not parts:
        return ""
    out = parts[0]
    for part in parts[1:]:
        if part:
            if _is_cjk(out) or _is_cjk(part):
                out += part
            else:
                out += " " + part
    return out


@dataclass
class Paragraph:
    lines: list[TextBlock] = field(default_factory=list)
    is_heading: bool = False
    rel_size: float = 1.0  # 平均行高 / 全页中位行高

    @property
    def text(self) -> str:
        return join_lines([ln.text for ln in self.lines])

    @property
    def avg_height(self) -> float:
        if not self.lines:
            return 0.0
        return statistics.mean(ln.height for ln in self.lines)


def build_paragraphs(blocks: list[TextBlock],
                     min_score: float = 0.5) -> list[Paragraph]:
    """文本行 → 段落列表（含标题标记与相对字号）。"""
    blocks = [b for b in blocks if b.score >= min_score and b.text.strip()]
    if not blocks:
        return []
    blocks.sort(key=lambda b: (b.y0, b.x0))
    heights = [b.height for b in blocks]
    median_h = statistics.median(heights) or 1.0

    paragraphs: list[Paragraph] = []
    current: list[TextBlock] = [blocks[0]]
    for cur in blocks[1:]:
        prev = current[-1]
        gap = cur.y0 - prev.y1
        indent = cur.x0 - current[0].x0  # 相对段首的缩进
        if gap > 0.8 * median_h or indent > 0.8 * median_h:
            paragraphs.append(Paragraph(lines=current))
            current = [cur]
        else:
            current.append(cur)
    paragraphs.append(Paragraph(lines=current))

    result: list[Paragraph] = []
    for para in paragraphs:
        avg_h = para.avg_height
        para.rel_size = round(avg_h / median_h, 2)
        # 独立成段 + 行高明显更大 → 标题
        para.is_heading = len(para.lines) == 1 and avg_h > 1.18 * median_h
        result.append(para)
    return result
