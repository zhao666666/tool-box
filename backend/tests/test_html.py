"""本地 HTML 转 PDF / PNG 测试。"""
import io
import re
import zipfile
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app

client = TestClient(app)


def png_bytes(color="#3572ff"):
    image = Image.new("RGB", (24, 18), color)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def multipart(*items: tuple[str, bytes], output_format: str = "pdf"):
    files = [("files", (Path(path).name, data, "application/octet-stream")) for path, data in items]
    data = {"paths": [path for path, _ in items], "format": output_format}
    return {"files": files, "data": data}


def local_document():
    html = """<!doctype html>
<html><head><meta charset="utf-8"><link rel="stylesheet" href="assets/style.css">
<script src="assets/app.js" defer></script></head>
<body><h1>本地标题</h1><p id="state">初始</p><img src="assets/logo.png">
<img src="../outside.png"><img src="https://example.com/blocked.png"></body></html>"""
    css = "body{color:#111}h1::after{content:'CSS Ready'}"
    js = "document.getElementById('state').textContent='JS Ready';"
    return (
        ("site/index.html", html.encode()),
        ("site/assets/style.css", css.encode()),
        ("site/assets/app.js", js.encode()),
        ("site/assets/logo.png", png_bytes()),
    )


def download(response):
    url = response.json()["download_url"]
    downloaded = client.get(url)
    assert downloaded.status_code == 200
    return downloaded.content


def test_document_page_contains_html_tool():
    response = client.get("/document?tool=html")
    assert response.status_code == 200
    assert "HTML 转换" in response.text
    assert "panel-html" in response.text
    assert "按页 PNG" in response.text


def test_html_pdf_uses_local_resources_and_blocks_remote():
    response = client.post("/api/html/convert", **multipart(*local_document(), output_format="pdf"))
    assert response.status_code == 200
    body = response.json()
    assert body["filename"].endswith(".pdf")
    assert body["page_count"] >= 1
    assert any("example.com" in warning for warning in body["warnings"])
    assert any("outside.png" in warning for warning in body["warnings"])

    with fitz.open(stream=download(response), filetype="pdf") as document:
        text = "".join(page.get_text() for page in document)
        assert "本地标题" in text
        assert "CSS Ready" in text
        assert "JS Ready" in text
        assert any(page.get_images(full=True) for page in document)


def test_html_png_pages_are_zipped_when_multiple():
    html = """<!doctype html><style>@page{size:A4;margin:0}body{margin:0}
.page{height:100vh;page-break-after:always}</style>
<body><div class=page>第一页</div><div class=page>第二页</div></body>"""
    response = client.post(
        "/api/html/convert",
        **multipart(("site/index.html", html.encode()), output_format="png"),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["filename"].endswith(".zip")
    assert body["page_count"] > 1

    archive = zipfile.ZipFile(io.BytesIO(download(response)))
    names = [name for name in archive.namelist() if name.endswith(".png")]
    assert len(names) == body["page_count"]
    for name in names:
        image = Image.open(io.BytesIO(archive.read(name)))
        assert image.format == "PNG"


def test_html_long_png_is_full_page():
    html = """<!doctype html><style>body{margin:0}section{height:1800px;background:#fff}</style>
<body><section>长图内容</section></body>"""
    response = client.post(
        "/api/html/convert",
        **multipart(("site/index.html", html.encode()), output_format="long_png"),
    )
    assert response.status_code == 200
    assert response.json()["filename"].endswith(".png")
    image = Image.open(io.BytesIO(download(response)))
    assert image.format == "PNG"
    assert image.width == 1280
    assert image.height > 900


@pytest.mark.parametrize(
    "format_,paths,files",
    [
        ("docx", ["index.html"], [("index.html", b"<p>x</p>")]),
        ("pdf", ["style.css"], [("style.css", b"body{}")]),
        ("pdf", [], [("index.html", b"<p>x</p>")]),
        ("pdf", ["../index.html"], [("index.html", b"<p>x</p>")]),
        ("pdf", ["a.html", "b.html"], [("a.html", b"<p>a</p>"), ("b.html", b"<p>b</p>")]),
    ],
)
def test_html_convert_rejects_invalid_input(format_, paths, files):
    payload = [("files", (name, data, "text/html")) for name, data in files]
    response = client.post("/api/html/convert", data={"paths": paths, "format": format_}, files=payload)
    assert response.status_code == 400


def test_html_preview_serves_local_files_and_updates_source():
    response = client.post("/api/html/preview", **multipart(*local_document()))
    assert response.status_code == 200
    body = response.json()
    assert body["entry"] == "index.html"
    assert "assets/style.css" in body["editable_files"]
    assert "assets/app.js" in body["editable_files"]

    html = client.get(f"/api/html/preview/{body['job_id']}/{body['entry']}")
    assert html.status_code == 200
    assert "本地标题" in html.text
    assert "toolbox-html-editor" not in html.text
    assert html.headers["content-security-policy"].startswith("default-src 'none'")
    assert html.headers["x-content-type-options"] == "nosniff"
    assert html.headers["cache-control"] == "no-store"

    editor = client.get(f"/api/html/preview/{body['job_id']}/{body['entry']}?editor=1")
    assert editor.status_code == 200
    assert "toolbox-html-editor" in editor.text

    updated_css = "h1::after{content:'CSS Updated'}"
    patch = client.patch(
        f"/api/html/preview/{body['job_id']}",
        data={"path": "assets/style.css"},
        files={"file": ("style.css", updated_css.encode(), "text/css")},
    )
    assert patch.status_code == 200
    assert client.get(f"/api/html/preview/{body['job_id']}/assets/style.css").text == updated_css


def test_html_preview_rejects_invalid_job_or_path():
    response = client.post("/api/html/preview", **multipart(*local_document()))
    assert response.status_code == 200
    job_id = response.json()["job_id"]

    assert client.get(f"/api/html/preview/{job_id}/%2e%2e/secret.css").status_code == 400
    assert client.get("/api/html/preview/0123456789ab/index.html").status_code == 404
    assert client.get(f"/api/html/preview/{job_id}/missing.css").status_code == 404
    assert client.patch(
        f"/api/html/preview/{job_id}",
        data={"path": "assets/font.woff2"},
        files={"file": ("font.woff2", b"font", "font/woff2")},
    ).status_code == 400
    # PATCH 不存在的预览文件必须报 404，禁止通过 PATCH 创建新文件
    assert client.patch(
        f"/api/html/preview/{job_id}",
        data={"path": "assets/nonexistent.css"},
        files={"file": ("nonexistent.css", b"/* new */", "text/css")},
    ).status_code == 404


def test_document_page_contains_html_visual_editor_controls():
    html = client.get("/document?tool=html").text
    assert 'id="html-preview"' in html
    assert 'sandbox="allow-scripts"' in html
    assert 'id="html-source-editor"' in html
    assert 'id="editor-replace-image"' in html
    assert 'id="save-all-edits"' in html


def test_document_page_save_source_restores_convert_button_state():
    html = client.get("/document?tool=html").text
    # saveSource 的 finally 必须在 busy=false 后重新 renderState，否则 #html-convert 永久禁用
    assert re.search(
        r"finally\s*\{\s*busy = false;\s*saveSourceButton\.disabled = false;\s*renderState\(\);",
        html,
    )


def test_editor_runtime_syncs_selected_state_after_hide():
    from app.core.renderers.html import EDITOR_RUNTIME

    assert "const sendSelected" in EDITOR_RUNTIME
    assert "if (selected === element) {" in EDITOR_RUNTIME
    assert "if (command === 'hide') sendSelected();" in EDITOR_RUNTIME
    # hide / unhide / unhideAll / 重复点击选中元素 都应回传选中状态
    assert EDITOR_RUNTIME.count("sendSelected();") >= 4


def test_document_page_checks_markdown_size_before_request():
    html = client.get("/document?tool=markdown").text
    assert "const MAX_MARKDOWN_BYTES = 1024 * 1024;" in html
    assert "Markdown 内容超过 1MB 限制，请精简后再试" in html
    # 预览与导出两处入口都要在发请求前拦截
    assert html.count("if (markdownTooLarge())") >= 2
