"""渲染器测试：用合成 OCR 结果验证各格式输出可打开且内容正确。"""
import io

import fitz
import pytest
from docx import Document as DocxDocument
from openpyxl import load_workbook

from app.core.layout import Paragraph
from app.core.ocr.base import TextBlock
from app.core.pipeline import DocumentResult, PageResult
from app.core.renderers import render
from app.core.table import TableCell, TableGrid


def block(x0, y0, x1, y1, text):
    return TextBlock(box=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text=text, score=0.99)


def sample_doc() -> DocumentResult:
    title = Paragraph(lines=[block(100, 50, 500, 110, "季度报告")], is_heading=True, rel_size=1.6)
    body1 = Paragraph(lines=[block(100, 200, 700, 230, "第一段内容第一行"),
                             block(100, 240, 700, 270, "第一段内容第二行")], rel_size=1.0)
    table = TableGrid(n_rows=2, n_cols=3, cells=[
        TableCell(row=0, col=0, text="姓名"), TableCell(row=0, col=1, text="城市"),
        TableCell(row=0, col=2, text="备注"),
        TableCell(row=1, col=0, text="张三"), TableCell(row=1, col=1, text="北京"),
        TableCell(row=1, col=2, colspan=1, text="优秀"),
    ])
    return DocumentResult(pages=[
        PageResult(kind="text", paragraphs=[title, body1], image_path="", width=800, height=600),
        PageResult(kind="table", table=table, image_path="", width=800, height=600),
    ])


def test_render_txt():
    text = render(sample_doc(), "txt").decode("utf-8")
    assert "季度报告" in text and "第一段内容" in text
    assert "姓名" in text and "张三" in text


def test_render_md():
    text = render(sample_doc(), "md").decode("utf-8")
    assert "# 季度报告" in text
    assert "| 姓名 | 城市 | 备注 |" in text


def test_render_docx():
    data = render(sample_doc(), "docx")
    doc = DocxDocument(io.BytesIO(data))
    paragraphs = [p.text for p in doc.paragraphs]
    assert "季度报告" in paragraphs
    assert "第一段内容第一行第一段内容第二行" in paragraphs
    assert len(doc.tables) == 1
    assert doc.tables[0].cell(1, 0).text == "张三"


def test_render_xlsx():
    data = render(sample_doc(), "xlsx")
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["图片1", "图片2"]
    ws2 = wb["图片2"]
    assert ws2.cell(row=1, column=1).value == "姓名"
    assert ws2.cell(row=2, column=2).value == "北京"
    assert wb["图片1"].cell(row=1, column=1).value == "季度报告"


def test_render_pdf_with_image(tmp_path):
    import cv2
    import numpy as np
    # PDF 渲染需要真实图片文件，生成一张并挂到文本页
    img = np.full((300, 400, 3), 255, dtype=np.uint8)
    img_path = str(tmp_path / "page.png")
    cv2.imwrite(img_path, img)
    doc = sample_doc()
    doc.pages[0].image_path = img_path
    data = render(doc, "pdf")
    pdf = fitz.open(stream=data, filetype="pdf")
    assert pdf.page_count == 2
    text = pdf[0].get_text()
    assert "季度报告" in text  # 隐形文字层可提取
    assert "第一段内容" in text


def test_render_invalid_format():
    with pytest.raises(ValueError):
        render(sample_doc(), "pptx")
