"""Word (.docx) 渲染器：段落、标题样式、相对字号、表格。"""
from __future__ import annotations

import io

from docx import Document
from docx.shared import Emu, Inches, Pt

from ..figures import PageImage
from ..pipeline import DocumentResult

_BASE_PT = 11.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _add_table(document: Document, page) -> None:
    table = page.table
    docx_table = document.add_table(rows=table.n_rows, cols=table.n_cols)
    docx_table.style = "Table Grid"
    # 列宽按检测到的网格宽度比例分配
    docx_table.autofit = False
    if table.col_widths:
        total_emu = int(document.sections[-1].page_width * 0.92)
        total_px = sum(table.col_widths)
        for i, col in enumerate(docx_table.columns):
            col.width = Emu(int(total_emu * table.col_widths[i] / total_px))
            for cell in col.cells:
                cell.width = col.width
    for cell in table.cells:
        docx_cell = docx_table.cell(cell.row, cell.col)
        if cell.rowspan > 1 or cell.colspan > 1:
            docx_cell = docx_cell.merge(
                docx_table.cell(cell.row + cell.rowspan - 1, cell.col + cell.colspan - 1))
        docx_cell.text = cell.text


def _add_picture(document: Document, item) -> None:
    """嵌入 logo/印章图片，按原始像素比例限制宽度在 1.5~3 英寸。"""
    inches = min(3.0, max(item.width / 96.0, 1.5))
    document.add_picture(item.path, width=Inches(inches))
    document.paragraphs[-1].alignment = 1  # WD_ALIGN_PARAGRAPH.CENTER


def render_docx(doc: DocumentResult) -> bytes:
    document = Document()
    for page_index, page in enumerate(doc.pages):
        if page_index > 0:
            document.add_page_break()
        for item in page.extra_before:
            if isinstance(item, PageImage):
                _add_picture(document, item)
            else:
                document.add_paragraph(item.text)
        if page.kind == "table" and page.table is not None:
            _add_table(document, page)
        else:
            for para in page.paragraphs:
                if para.is_heading:
                    document.add_heading(para.text, level=2)
                else:
                    p = document.add_paragraph()
                    run = p.add_run(para.text)
                    run.font.size = Pt(round(_clamp(_BASE_PT * para.rel_size, 9, 22), 1))
        for item in page.extra_after:
            if isinstance(item, PageImage):
                _add_picture(document, item)
            else:
                document.add_paragraph(item.text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
