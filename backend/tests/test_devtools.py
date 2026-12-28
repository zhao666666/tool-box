"""开发工具页单工具工作台结构测试。"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_devtools_single_tool_workspace():
    response = client.get("/devtools")
    assert response.status_code == 200
    html = response.text

    tools = ["timestamp", "crypto", "diff", "regex", "uuid", "random", "jwt"]
    assert html.count('role="tablist"') == 1
    assert html.count('<button class="tool-tab') == len(tools)
    assert html.count('class="card tool-panel"') == len(tools)
    for index, tool in enumerate(tools, 1):
        assert f'data-tool="{tool}"' in html
        assert f'id="panel-{tool}"' in html
        assert f'<span class="num">{index}</span>' in html
    assert 'data-tool="timestamp" aria-controls="panel-timestamp" aria-selected="true"' in html
    assert 'id="timestamp-unit-badge">自动识别</span>' in html
    assert 'id="ts-unit"' not in html
    assert 'data-unit="seconds"' not in html
    assert 'data-unit="milliseconds"' not in html

    # 布局重构后必须保留所有功能控件，避免移动 DOM 破坏脚本绑定。
    required_ids = {
        "timestamp-input", "timestamp-unit-badge", "timestamp-local", "datetime-input", "datetime-seconds",
        "crypto-mode", "crypto-direction", "crypto-password", "crypto-input", "crypto-output",
        "diff-left", "diff-right", "diff-output", "diff-stats",
        "regex-pattern", "regex-flags", "regex-input", "regex-output",
        "uuid-count", "uuid-uppercase", "uuid-no-dashes", "uuid-numbered", "uuid-output",
        "random-length", "random-count", "random-lower", "random-upper", "random-digit", "random-special", "random-ambiguous", "random-output",
        "jwt-input", "jwt-output", "jwt-time",
    }
    for control_id in required_ids:
        assert f'id="{control_id}"' in html

    # 旧布局已移除，避免再次退回多工具纵向堆叠。
    assert '<div class="tool-grid">' not in html


def test_devtools_global_navigation():
    response = client.get("/devtools")
    assert response.status_code == 200
    assert 'href="/document">文档工具</a>' in response.text
    assert 'href="/timer">专注计时器</a>' in response.text


def test_layout_shell_only_used_by_editor_pages():
    assert 'class="wrap editor-shell"' in client.get("/json").text
    assert 'class="wrap editor-shell"' not in client.get("/document").text
    for path in ("/", "/document", "/devtools", "/timer"):
        html = client.get(path).text
        assert 'class="wrap editor-shell"' not in html


def test_document_tools_merged_and_legacy_routes_redirect():
    response = client.get("/document")
    assert response.status_code == 200
    html = response.text
    assert '<div class="tool-tabs" id="doc-tabs" role="tablist"' in html
    assert html.count('role="tablist"') == 2
    assert html.count('<button class="tool-tab') == 3
    assert 'id="panel-image"' in html
    assert 'id="panel-markdown"' in html
    assert 'id="panel-html"' in html
    assert 'id="markdown-input"' in html
    assert 'id="markdown-preview"' in html

    image_redirect = client.get("/convert", follow_redirects=False)
    assert image_redirect.status_code == 307
    assert image_redirect.headers["location"] == "/document"
    markdown_redirect = client.get("/markdown?x=1", follow_redirects=False)
    assert markdown_redirect.status_code == 307
    assert markdown_redirect.headers["location"] == "/document?x=1&tool=markdown"


def test_home_and_timer_key_elements():
    """验证首页与计时器页的关键 DOM 元素（时钟、书签容器、计时器控制按钮）存在。"""
    # 首页：时钟与书签看板
    home_html = client.get("/").text
    assert 'class="clock"' in home_html
    assert 'id="clock-time"' in home_html
    assert 'id="clock-date"' in home_html
    assert 'id="board"' in home_html
    assert 'id="add-link"' in home_html
    # 文件夹不再提供单独的新建按钮（iOS 式：仅由两个图标拖叠合并产生）
    assert 'id="add-folder"' not in home_html
    assert 'id="folder-grid"' in home_html

    # 专注计时器页：控制按钮与统计区域
    timer_html = client.get("/timer").text
    assert 'id="btn-start"' in timer_html
    assert 'id="btn-pause"' in timer_html
    assert 'id="btn-reset"' in timer_html
    assert 'id="timer-stats"' in timer_html


def test_all_pages_reference_shared_js_and_vendor_vue():
    """验证全站页面均引用 shared.js，且需要 Vue 的页面使用本地 vendor 资源，无外网 unpkg 依赖。"""
    pages = ["/", "/document", "/json", "/devtools", "/timer"]
    for path in pages:
        html = client.get(path).text
        # 全站 5 个页面均引用 shared.js
        assert '<script src="/static/shared.js"></script>' in html
        # 全站彻底移除 unpkg 外网依赖
        assert "unpkg.com" not in html

    # document 与 json 页面使用本地 vendor Vue 3
    for path in ["/document", "/json"]:
        html = client.get(path).text
        assert '<script src="/static/vendor/vue.global.prod.js"></script>' in html

    # 静态资源文件可正常通过服务端获取
    assert client.get("/static/shared.js").status_code == 200
    assert client.get("/static/vendor/vue.global.prod.js").status_code == 200


def test_devtools_insecure_context_fallbacks():
    """非安全上下文（http://局域网 IP）下 crypto.randomUUID / crypto.subtle / clipboard 不可用时的降级。"""
    html = client.get("/devtools").text
    # UUID 降级：randomUUID 不存在时用 getRandomValues 生成 RFC4122 v4 UUID
    assert "function randomUuid()" in html
    assert "crypto.getRandomValues(bytes)" in html
    assert "let value = randomUuid();" in html
    assert "crypto.randomUUID();" in html
    # AES 在无 subtle 时给出明确中文提示，而非未捕获异常
    assert "AES 加密/解密需要 HTTPS 或 localhost 安全环境" in html
    # 复制在 clipboard 不可用时有 execCommand 降级
    assert "document.execCommand('copy')" in html
    # Diff：完全相同文本时走前后缀短路，避免 Myers max=0 越界返回空
    assert "if (aa.length === 0 && bb.length === 0)" in html


def test_json_error_position_and_copy_fallback():
    """JSON 工具：错误行列号优先取报错文本中的 line/column，复制在非安全上下文降级。"""
    worker = client.get("/static/json-worker.js")
    assert worker.status_code == 200
    js = worker.text
    # 优先解析 line N column M，不再把 position 当列号
    assert r"line (\d+)\s+column (\d+)" in js
    assert "column: pos + 1" not in js
    # 仅 position 时按换行符换算行列（0 基偏移 + 1）
    assert "upto.split(/\\r\\n|\\r|\\n/)" in js
    # 统计按 UTF-8 字节数（TextEncoder）
    assert "new TextEncoder()" in js
    assert "utf8Size(text)" in js

    html = client.get("/json").text
    assert "document.execCommand('copy')" in html
    assert "function legacyCopy(text)" in html
    assert "已复制到剪贴板" in html
    assert "内容过大时请使用下载" not in html
    assert "navigator.clipboard && typeof navigator.clipboard.writeText === 'function'" in html

