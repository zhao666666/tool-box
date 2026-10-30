"""Excel (.xlsx) 渲染器：表格页 → 工作表网格（含合并单元格）；文本页 → A 列段落。"""
from __future__ import annotations

import io
from copy import copy

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from ..figures import PageImage
from ..pipeline import DocumentResult

_MAX_IMG_PX = 260  # 嵌入图片的最大显示边长（像素）


def _add_images(ws, images: list[PageImage], start_row: int) -> int:
    """在 start_row 位置起依次嵌入图片，返回下一可用行。"""
    import math

    row = start_row
    for item in images:
        try:
            img = XLImage(item.path)
        except Exception:  # 图片损坏不阻塞导出
            continue
        scale = _MAX_IMG_PX / max(img.width, img.height, 1)
        img.width = max(1, int(img.width * scale))
        img.height = max(1, int(img.height * scale))
        ws.add_image(img, f"A{row}")
        row += math.ceil(img.height / 20) + 2  # 默认行高约 20px
    return row


def _fill_table_sheet(ws, table, extra_before, extra_after) -> None:
    # 表格上方文字（医院抬头、日期等）写在表格之前的行，与 docx/pdf 行为一致
    base = 0  # 表格整体下移的行数
    for item in extra_before:
        if isinstance(item, PageImage):
            continue
        c = ws.cell(row=base + 1, column=1, value=item.text)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        base += 1

    # 先写全部值，再做合并：合并后非左上角坐标变为只读 MergedCell
    for cell in table.cells:
        ws.cell(row=cell.row + 1 + base, column=cell.col + 1, value=cell.text)

    merged_coords: set[tuple[int, int]] = set()
    for cell in table.cells:
        if cell.rowspan <= 1 and cell.colspan <= 1:
            continue
        region = {(r, c)
                  for r in range(cell.row + 1 + base, cell.row + 1 + cell.rowspan + base)
                  for c in range(cell.col + 1, cell.col + 1 + cell.colspan)}
        if merged_coords & region:  # 防御：跳过与其他区域重叠的合并
            continue
        merged_coords |= region
        ws.merge_cells(
            start_row=cell.row + 1 + base, start_column=cell.col + 1,
            end_row=cell.row + cell.rowspan + base, end_column=cell.col + cell.colspan)

    # 列宽按检测到的网格宽度比例分配（像素宽 → 字符宽，1字符≈7px）
    if table.col_widths:
        min_px = max(8, min(table.col_widths))
        for i, w_px in enumerate(table.col_widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = round(
                max(6.0, min(40.0, (w_px / min_px) * 8)), 1)
    else:
        for col in range(1, table.n_cols + 1):
            ws.column_dimensions[get_column_letter(col)].width = 18

    # 表头行加粗 + 居中
    for col in range(1, table.n_cols + 1):
        hc = ws.cell(row=1 + base, column=col)
        header_font = copy(hc.font)
        header_font.bold = True
        hc.font = header_font
        hc.alignment = Alignment(horizontal="center", vertical="center")

    # 表格之外的文字（落款日期等）追加在表格下方
    row = base + table.n_rows + 2
    for item in extra_after:
        if isinstance(item, PageImage):
            continue
        ws.cell(row=row, column=1, value=item.text)
        row += 1
    # 表格上方（logo）与下方的图形统一放在表格下方
    images = [i for i in (*extra_before, *extra_after) if isinstance(i, PageImage)]
    _add_images(ws, images, row)


def _fill_text_sheet(ws, page) -> None:
    ws.column_dimensions["A"].width = 90
    row = 1
    items = [i for i in page.extra_before if not isinstance(i, PageImage)]
    items = [*items, *page.paragraphs]
    for para in items:
        c = ws.cell(row=row, column=1, value=para.text)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        if para.is_heading:
            title_font = copy(c.font)
            title_font.bold = True
            title_font.size = 14
            c.font = title_font
        row += 1
    images = [i for i in page.extra_before if isinstance(i, PageImage)]
    _add_images(ws, images, row)


def render_xlsx(doc: DocumentResult) -> bytes:
    wb = Workbook()
    for index, page in enumerate(doc.pages):
        title = f"图片{index + 1}"
        ws = wb.active if index == 0 else wb.create_sheet(title)
        ws.title = title
        if page.kind == "table" and page.table is not None:
            _fill_table_sheet(ws, page.table, page.extra_before, page.extra_after)
        else:
            _fill_text_sheet(ws, page)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
