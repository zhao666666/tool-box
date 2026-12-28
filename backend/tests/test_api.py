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


def test_convert_validation_failure_leaves_no_job_dir(monkeypatch, tmp_path):
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/convert",
        files=[
            ("files", ("ok.png", b"\x89PNG\r\n\x1a\nfake", "image/png")),
            ("files", ("bad.txt", b"hello", "text/plain")),
        ],
        data={"format": "docx"},
    )
    assert res.status_code == 400
    assert "不支持的图片格式" in res.json()["detail"]
    assert list(fake_jobs.iterdir()) == []


def test_convert_empty_file_failure_cleans_job_dir(monkeypatch, tmp_path):
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/convert",
        files=[
            ("files", ("ok.png", b"\x89PNG\r\n\x1a\nfake", "image/png")),
            ("files", ("empty.png", b"", "image/png")),
        ],
        data={"format": "docx"},
    )
    assert res.status_code == 400
    assert "为空文件" in res.json()["detail"]
    assert list(fake_jobs.iterdir()) == []


def test_markdown_convert_rejects_content_over_1mb():
    content = "a" * (2 * 1024 * 1024)
    for files in (None, [("images", ("a.png", b"not-image", "image/png"))]):
        res = client.post(
            "/api/markdown/convert",
            data={"content": content, "format": "html"},
            files=files,
        )
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "1MB" in detail or "1024KB" in detail
        assert "Markdown" in detail
        assert "Field exceeded maximum size" not in detail


def test_markdown_convert_accepts_normal_content(monkeypatch, tmp_path):
    from app.api import routes
    monkeypatch.setattr(routes, "DATA_DIR", tmp_path)

    content = "# 回归测试\n\n" + "正文内容\n\n" * 500
    res = client.post("/api/markdown/convert", data={"content": content, "format": "html"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["format"] == "html"
    assert body["filename"].endswith(".html")
    downloaded = client.get(body["download_url"])
    assert downloaded.status_code == 200
    assert "回归测试" in downloaded.text


def test_html_convert_invalid_upload_leaves_no_job_dir(monkeypatch, tmp_path):
    """HTML 转换校验失败后必须清理已创建的任务目录，DATA_DIR 下无残留。"""
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/html/convert",
        files=[("files", ("style.css", b"body{}", "text/css"))],
        data={"paths": ["style.css"], "format": "pdf"},
    )
    assert res.status_code == 400
    assert ".html" in res.json()["detail"]
    assert list(fake_jobs.iterdir()) == []


@pytest.mark.parametrize("error_kind,expected_status", [("unavailable", 503), ("runtime", 500)])
def test_html_convert_render_failure_cleans_job_dir(monkeypatch, tmp_path, error_kind, expected_status):
    """渲染阶段异常（Chromium 不可用 / 未知错误）也要清理任务目录并保留状态码映射。"""
    from app.api import routes
    from app.core.renderers.html import HtmlRendererUnavailable

    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    def fake_render(files, output_format, stem="document"):
        # 校验阶段已把文件写入 source/，此时任务目录必然存在
        assert any(fake_jobs.iterdir())
        if error_kind == "unavailable":
            raise HtmlRendererUnavailable("Chromium 未安装")
        raise RuntimeError("渲染崩溃")

    monkeypatch.setattr(routes, "render_html", fake_render)
    res = client.post(
        "/api/html/convert",
        files=[("files", ("index.html", b"<p>x</p>", "text/html"))],
        data={"paths": ["index.html"], "format": "pdf"},
    )
    assert res.status_code == expected_status
    assert list(fake_jobs.iterdir()) == []


def test_html_preview_validation_failure_leaves_no_job_dir(monkeypatch, tmp_path):
    """HTML 预览校验失败（多个非 index 入口）后不残留任务目录。"""
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/html/preview",
        files=[
            ("files", ("a.html", b"<p>a</p>", "text/html")),
            ("files", ("b.html", b"<p>b</p>", "text/html")),
        ],
        data={"paths": ["a.html", "b.html"]},
    )
    assert res.status_code == 400
    assert "入口" in res.json()["detail"]
    assert list(fake_jobs.iterdir()) == []


def test_html_preview_success_isolated_in_tmp_data_dir(monkeypatch, tmp_path):
    """正常创建预览任务只写入隔离的 DATA_DIR，返回可访问的 job_id 与入口。"""
    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/html/preview",
        files=[
            ("files", ("index.html", b"<!doctype html><p>preview-ok</p>", "text/html")),
            ("files", ("assets/app.css", b"body{}", "text/css")),
        ],
        data={"paths": ["index.html", "assets/app.css"]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["job_id"]) == 12
    assert body["entry"] == "index.html"
    assert body["editable_files"] == ["assets/app.css"]
    assert (fake_jobs / body["job_id"] / "source" / "index.html").is_file()

    served = client.get(f"/api/html/preview/{body['job_id']}/{body['entry']}")
    assert served.status_code == 200
    assert "preview-ok" in served.text


def test_html_preview_update_refreshes_job_dir_mtime(monkeypatch, tmp_path):
    """编辑预览文件后刷新任务目录 mtime，避免 cleanup_jobs 按旧 mtime 误删。"""
    import time

    from app.api import routes
    fake_jobs = tmp_path / "jobs"
    fake_jobs.mkdir()
    monkeypatch.setattr(routes, "DATA_DIR", fake_jobs)

    res = client.post(
        "/api/html/preview",
        files=[
            ("files", ("index.html", b"<!doctype html><p>x</p>", "text/html")),
            ("files", ("assets/app.css", b"body{}", "text/css")),
        ],
        data={"paths": ["index.html", "assets/app.css"]},
    )
    assert res.status_code == 200, res.text
    job_id = res.json()["job_id"]
    job_dir = fake_jobs / job_id
    old = time.time() - 86400
    os.utime(job_dir, (old, old))

    patch = client.patch(
        f"/api/html/preview/{job_id}",
        data={"path": "assets/app.css"},
        files={"file": ("app.css", b"body{color:red}", "text/css")},
    )
    assert patch.status_code == 200, patch.text
    assert job_dir.stat().st_mtime > old + 3600
