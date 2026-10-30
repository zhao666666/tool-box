"""API 集成测试：上传生成的测试图 → 全格式转换 → 下载。

依赖 RapidOCR 模型（首次运行需联网下载），SKIP_OCR=1 可跳过。
"""
import io
import os

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.utils import table_image, text_image

client = TestClient(app)

pytestmark = pytest.mark.integration

requires_ocr = pytest.mark.skipif(os.getenv("SKIP_OCR") == "1", reason="SKIP_OCR=1")


def _png_bytes(img) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


@requires_ocr
@pytest.mark.parametrize("fmt", ["docx", "pdf", "xlsx", "txt", "md"])
def test_convert_text_image_all_formats(fmt):
    res = client.post("/api/convert",
                      files={"files": ("report.png", _png_bytes(text_image()), "image/png")},
                      data={"format": fmt})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["format"] == fmt
    assert body["filename"].endswith(f".{fmt}")
    assert len(body["pages"]) == 1
    assert body["pages"][0]["kind"] == "text"
    preview = body["pages"][0]["text"].lower()
    assert "quarterly" in preview or "report" in preview

    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert len(dl.content) > 100
    cd = dl.headers.get("content-disposition", "")
    assert body["filename"] in cd or "filename*=" in cd


@requires_ocr
def test_convert_table_image_to_xlsx():
    res = client.post("/api/convert",
                      files={"files": ("table.png", _png_bytes(table_image()), "image/png")},
                      data={"format": "xlsx"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["pages"][0]["kind"] == "table"

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(client.get(body["download_url"]).content))
    ws = wb.active
    values = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
    assert "Alice" in values or "Name" in values


@requires_ocr
def test_convert_multiple_images_merge():
    files = [
        ("files", ("a.png", _png_bytes(text_image()), "image/png")),
        ("files", ("b.png", _png_bytes(table_image()), "image/png")),
    ]
    res = client.post("/api/convert", files=files, data={"format": "docx"})
    assert res.status_code == 200, res.text
    assert len(res.json()["pages"]) == 2


def test_convert_invalid_format():
    res = client.post("/api/convert",
                      files={"files": ("a.png", _png_bytes(text_image()), "image/png")},
                      data={"format": "pptx"})
    assert res.status_code == 400


def test_convert_rejects_non_image():
    res = client.post("/api/convert",
                      files={"files": ("a.txt", b"hello", "text/plain")},
                      data={"format": "docx"})
    assert res.status_code == 400


def test_convert_rejects_exceeding_max_images():
    files = [("files", (f"img_{i}.png", b"\x89PNG\r\n\x1a\nfake", "image/png")) for i in range(21)]
    res = client.post("/api/convert", files=files, data={"format": "docx"})
    assert res.status_code == 400
    assert "超过 20 张" in res.text


def test_convert_rejects_oversized_image():
    large_data = b"0" * (30 * 1024 * 1024 + 1)
    res = client.post("/api/convert",
                      files={"files": ("large.png", large_data, "image/png")},
                      data={"format": "docx"})
    assert res.status_code == 400
    assert "超过 30MB 限制" in res.text


def test_download_not_found():
    assert client.get("/api/download/000000000000").status_code == 404
    assert client.get("/api/download/bad-id!").status_code == 400


def test_download_friendly_filename_with_meta(monkeypatch, tmp_path):
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    job_id = "1234567890ab"
    job_dir = fake_jobs / job_id
    job_dir.mkdir()
    (job_dir / "output.docx").write_bytes(b"dummy")
    (job_dir / "meta.json").write_text('{"filename": "年度报告.docx"}', encoding="utf-8")

    res = client.get(f"/api/download/{job_id}")
    assert res.status_code == 200
    cd = res.headers.get("content-disposition", "")
    assert "年度报告.docx" in cd or "filename*=" in cd


def test_json_tool_pages_served():
    assert client.get("/json").status_code == 200
    assert "JSON 工具" in client.get("/json").text
    res = client.get("/static/json-worker.js")
    assert res.status_code == 200
    assert "onmessage" in res.text
    assert "JSON 工具" in client.get("/").text  # 首页导航
