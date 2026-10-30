"""Markdown 渲染、HTML 导出、PDF 导出和安全清理测试。"""
import io
import re

import fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app

client = TestClient(app)


def png_bytes() -> bytes:
    image = Image.new("RGB", (80, 30), "#eeeeee")
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def markdown_files(data: bytes) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("images", ("a.png", data, "image/png"))]


def test_markdown_page_merged_into_document_tools():
    response = client.get("/markdown", follow_redirects=True)
    assert response.status_code == 200
    assert "Markdown 内容" in response.text
    assert "实时预览" in response.text
    assert "图片转文档" in response.text
    for path in ("/", "/document", "/json", "/devtools", "/timer"):
        assert "/document" in client.get(path).text


def test_markdown_preview_sanitizes_and_embeds_images():
    content = (
        "# 测试标题\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
        "```python\nprint('code')\n```\n\n"
        "![本地](images/a.png)\n\n![远程](https://example.com/a.png)\n\n"
        "<script>alert(1)</script>"
    )
    response = client.post(
        "/api/markdown/render",
        data={"content": content},
        files=markdown_files(png_bytes()),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "测试标题"
    assert "data:image/png;base64," in body["html"]
    assert any("远程图片不会嵌入" in warning for warning in body["warnings"])
    assert "https://example.com/a.png" in body["remote"]
    assert "<script" not in body["html"].casefold()
    assert "<table>" in body["html"]
    assert "language-python" in body["html"]


def test_markdown_html_export_is_self_contained():
    content = "# 导出标题\n\n![图](a.png)\n\n<script>alert(1)</script>"
    response = client.post(
        "/api/markdown/convert",
        data={"content": content, "format": "html"},
        files=markdown_files(png_bytes()),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["filename"].endswith(".html")
    downloaded = client.get(body["download_url"])
    assert downloaded.status_code == 200
    text = downloaded.text
    assert "<script" not in text.casefold()
    assert "data:image/png;base64," in text
    assert "导出标题" in text


def test_markdown_pdf_export_contains_text_and_image():
    content = "# PDF 标题\n\n![图](a.png)\n\n表格：\n\n| A | B |\n| --- | --- |\n| 1 | 2 |"
    response = client.post(
        "/api/markdown/convert",
        data={"content": content, "format": "pdf"},
        files=markdown_files(png_bytes()),
    )
    assert response.status_code == 200
    assert response.json()["filename"].endswith(".pdf")
    downloaded = client.get(response.json()["download_url"])
    assert downloaded.status_code == 200
    with fitz.open(stream=downloaded.content, filetype="pdf") as document:
        assert document.page_count >= 1
        text = "".join(page.get_text() for page in document)
        assert "PDF 标题" in text
        assert "A" in text
        assert any(page.get_images(full=True) for page in document)


def test_markdown_convert_rejects_bad_format_and_image():
    response = client.post(
        "/api/markdown/convert",
        data={"content": "# x", "format": "docx"},
        files=markdown_files(png_bytes()),
    )
    assert response.status_code == 400

    response = client.post(
        "/api/markdown/convert",
        data={"content": "# x", "format": "html"},
        files=[("images", ("bad.png", b"not-image", "image/png"))],
    )
    assert response.status_code == 400
    assert "无法解析" in response.json()["detail"]
