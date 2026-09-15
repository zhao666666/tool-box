"""可搜索 PDF 渲染器：原图作页面背景 + OCR 文字隐形叠加。

保留图片原始外观，同时文字可选中、可复制、可搜索。
"""
from __future__ import annotations

import io
import os

import fitz
from PIL import Image

from ..figures import PageImage
from ..ocr.base import TextBlock
from ..pipeline import DocumentResult

_A4_MAX_PT = 842.0
_DEFAULT_SCALE = 72.0 / 96.0  # 未超 A4 时按 96dpi 换算


def _text_width(text: str, fontsize: float) -> float:
    """估算文本宽度（pt），优先用 PyMuPDF 内置 CJK 字体的真实度量。"""
    try:
        return fitz.get_text_length(text, fontname="china-s", fontsize=fontsize)
    except Exception:
        cjk = sum(1 for ch in text if ord(ch) > 0x2E7F)
        other = len(text) - cjk
        return fontsize * (cjk * 1.0 + other * 0.5)


def _fit_fontsize(line: TextBlock, scale: float) -> float:
    box_h = line.height * scale
    box_w = line.width * scale * 1.05  # 略放宽，保证选区覆盖完整
    fontsize = box_h * 0.82
    if fontsize <= 0:
        return 6.0
    width = _text_width(line.text, fontsize)
    if width > box_w > 0:
        fontsize *= box_w / width
    return max(4.0, min(fontsize, 96.0))


def _insert_invisible_line(page: fitz.Page, line: TextBlock, scale: float) -> None:
    fontsize = _fit_fontsize(line, scale)
    # insert_text 的 y 坐标是文字基线，取行框高度的约 78% 处
    x = line.x0 * scale
    y = (line.y0 + line.height * 0.78) * scale
    page.insert_text(fitz.Point(x, y), line.text, fontname="china-s",
                     fontsize=fontsize, render_mode=3)


def _insert_text_page(pdf: fitz.Document, page_result) -> None:
    """无原图的页（如表格页）生成纯文本页。"""
    page = pdf.new_page(width=595, height=842)  # A4 竖版
    margin, y = 56.0, 64.0
    if page_result.kind == "table" and page_result.table is not None:
        lines: list[tuple[str, float]] = [
            (p.text, 11.5) for p in page_result.extra_before if not isinstance(p, PageImage)]
        lines += [("  |  ".join(row), 11.5) for row in page_result.table.text_matrix()]
        lines += [(p.text, 11.5) for p in page_result.extra_after if not isinstance(p, PageImage)]
    else:
        flow = [p for p in (*page_result.extra_before, *page_result.paragraphs, *page_result.extra_after)
                if not isinstance(p, PageImage)]
        lines = [(p.text, 16.0 if p.is_heading else 11.5) for p in flow]
    for text, fontsize in lines:
        for chunk in _wrap(text, fontsize, 595 - 2 * margin):
            page.insert_text(fitz.Point(margin, y), chunk,
                             fontname="china-s", fontsize=fontsize)
            y += fontsize * 1.5
            if y > 800:
                page = pdf.new_page(width=595, height=842)
                y = 64.0


def _wrap(text: str, fontsize: float, max_width: float) -> list[str]:
    """按像素宽度粗略折行（中文逐字断行，其他按词）。"""
    if not text:
        return [""]
    is_cjk = any(ord(ch) > 0x2E7F for ch in text)
    if is_cjk:
        chars, lines, cur = list(text), [], ""
        for ch in chars:
            if _text_width(cur + ch, fontsize) > max_width:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
        return lines
    words, lines, cur = text.split(), [], ""
    for word in words:
        candidate = f"{cur} {word}".strip()
        if _text_width(candidate, fontsize) > max_width and cur:
            lines.append(cur)
            cur = word
        else:
            cur = candidate
    if cur:
        lines.append(cur)
    return lines


def render_pdf(doc: DocumentResult) -> bytes:
    pdf = fitz.open()
    for page_result in doc.pages:
        if page_result.image_path and os.path.exists(page_result.image_path):
            with Image.open(page_result.image_path) as im:
                w_px, h_px = im.size
            scale = min(_A4_MAX_PT / max(w_px, h_px), _DEFAULT_SCALE)
            page = pdf.new_page(width=w_px * scale, height=h_px * scale)
            page.insert_image(page.rect, filename=page_result.image_path)
            for para in (p for p in (*page_result.extra_before, *page_result.paragraphs, *page_result.extra_after)
                         if not isinstance(p, PageImage)):
                for line in para.lines:
                    _insert_invisible_line(page, line, scale)
        else:
            _insert_text_page(pdf, page_result)
    buffer = io.BytesIO(pdf.tobytes())
    pdf.close()
    return buffer.getvalue()
