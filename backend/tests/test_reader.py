"""网页阅读器抓取、SSRF 防护、编码解码及入口路由测试。"""
import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import reader
from app.main import app

client = TestClient(app)


class _FakeStreamContext:
    """模拟 httpx.AsyncClient.stream 返回的异步上下文管理器。"""

    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _patch_stream(monkeypatch, handler):
    """把 httpx.AsyncClient.stream 替换为返回预构造响应对象的异步上下文管理器 fake。"""

    def fake_stream(self, method, url, *args, **kwargs):
        return _FakeStreamContext(handler(url))

    monkeypatch.setattr(httpx.AsyncClient, "stream", fake_stream)


def _html_response(url, html, *, status=200, headers=None, encoding="utf-8"):
    raw = html.encode(encoding) if isinstance(html, str) else html
    if headers is None:
        headers = {"Content-Type": "text/html; charset=utf-8"}
    return httpx.Response(status, content=raw, headers=headers, request=httpx.Request("GET", url))


class _TrackingResponse:
    """按固定分块输出响应体并记录已读取字节数的流式响应 fake。"""

    def __init__(self, url, chunks, headers=None):
        self.status_code = 200
        self.headers = headers or {"content-type": "text/html"}
        self.url = url
        self._chunks = chunks
        self.consumed = 0

    async def aiter_bytes(self):
        for chunk in self._chunks:
            self.consumed += len(chunk)
            yield chunk


class _StreamBoomResponse:
    """迭代响应体时抛出读取异常的响应 fake。"""

    status_code = 200
    headers = {"content-type": "text/html"}

    def __init__(self, url):
        self.url = url

    async def aiter_bytes(self):
        raise httpx.ReadError("stream interrupted")
        yield b""  # pragma: no cover


def test_reader_routes_and_discreet_entry():
    """阅读器页面与 Manifest 可访问；入口仅放在文档工具侧栏，不暴露在全局顶部导航。"""
    res = client.get("/reader")
    assert res.status_code == 200
    assert "纯文本" in res.text
    assert 'id="bg-color-picker"' in res.text
    assert 'id="bg-alpha-range"' in res.text
    assert 'id="btn-bg-transparent"' in res.text
    assert 'id="fg-color-picker"' in res.text
    assert 'id="txt-file-input"' in res.text
    assert 'id="toc-modal"' in res.text
    assert 'id="btn-hover-mode"' in res.text
    assert 'id="boss-overlay"' in res.text

    manifest = client.get("/static/reader-manifest.json")
    assert manifest.status_code == 200
    assert manifest.json()["start_url"] == "/reader"
    assert manifest.json()["display"] == "standalone"
    # PWA 可安装要求：至少一枚 >=144px 的图标，且图标文件真实存在
    icons = manifest.json()["icons"]
    assert any(int(icon["sizes"].split("x")[0]) >= 144 for icon in icons)
    for icon in icons:
        assert client.get(icon["src"]).status_code == 200

    doc_html = client.get("/document").text
    assert 'href="/reader"' in doc_html

    for public_path in ("/", "/json", "/devtools", "/timer"):
        assert 'href="/reader"' not in client.get(public_path).text


def test_reader_ssrf_rejections(monkeypatch):
    """拒绝本地回环、内网 IP、非 http(s) 协议及 DNS 解析到私网地址的链接。"""
    bad_urls = [
        "http://127.0.0.1:8300/document",
        "http://localhost/admin",
        "http://192.168.1.10/index.html",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/book.html",
    ]
    for bad in bad_urls:
        res = client.post("/api/reader/fetch", json={"url": bad})
        assert res.status_code == 400, f"expected 400 for {bad}, got {res.status_code}"

    # 裸 IP 在 198.18.0.0/15 或私网段仍被拒绝
    assert client.post("/api/reader/fetch", json={"url": "http://198.18.0.121/book"}).status_code == 400

    # DNS 解析到真实内网 IP 同样应拦截
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["10.12.34.56"])
    res = client.post("/api/reader/fetch", json={"url": "https://internal.example.com/ch1.html"})
    assert res.status_code == 400


def test_reader_ssrf_blocks_cgnat_multicast_and_nat64():
    """CGNAT、多播、NAT64 等非公网段均应拦截，且不放宽现有拦截范围。"""
    bad_urls = [
        "http://100.64.0.1/",
        "http://100.127.255.254/",
        "http://224.0.0.1/",
        "http://[ff02::1]/",
        "http://[64:ff9b::7f00:1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::1]/",
        "http://172.16.0.1/",
    ]
    for bad in bad_urls:
        res = client.post("/api/reader/fetch", json={"url": bad})
        assert res.status_code == 400, f"expected 400 for {bad}, got {res.status_code}"


def test_reader_invalid_ports_and_ipv6_return_400():
    """非法端口与非法 IPv6 字面量应返回 400 校验错误而非 500。"""
    bad_urls = [
        "http://example.com:99999/",
        "http://example.com:abc/",
        "http://[::1/",
        "http://[::1]:abc/",
    ]
    for bad in bad_urls:
        res = client.post("/api/reader/fetch", json={"url": bad})
        assert res.status_code == 400, f"expected 400 for {bad}, got {res.status_code}"
        assert res.json()["detail"] == "链接格式无效"


def test_reader_allows_proxy_fake_ip_dns(monkeypatch):
    """代理软件（如 Clash/Surge）Fake-IP DNS 返回 198.18.0.0/15 时应允许通过校验并正常抓取。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["198.18.0.121"])

    html = "<html><body><h1>第一章 归来</h1><div id='content'><p>这是通过代理 Fake-IP 正常抓取到的章节正文内容，微风拂过长街，路灯渐次亮起，夜色笼罩整座城市。</p><p>第二段继续描述剧情发展，确保正文字数与段落结构完全符合小说章节标准。</p></div></body></html>"
    _patch_stream(monkeypatch, lambda url: _html_response(url, html))

    res = client.post("/api/reader/fetch", json={"url": "https://www.69shuba.com/txt/51729/33814333"})
    assert res.status_code == 200
    assert res.json()["title"] == "第一章 归来"


def test_reader_redirect_to_private_ip_rejected(monkeypatch):
    """302 重定向到内网地址时应在第二跳被拦截（302 响应无 Content-Type 不误判）。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])

    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1:8080/internal"},
            request=httpx.Request("GET", url),
        ),
    )
    res = client.post("/api/reader/fetch", json={"url": "https://example.com/jump"})
    assert res.status_code == 400


def test_reader_redirect_without_content_type_follows(monkeypatch):
    """302 响应缺少 Content-Type 时先处理重定向，再对最终 200 页面做内容类型校验。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    target_html = (
        "<html><body><h1>第一章 跳转</h1><div id='content'>"
        "<p>跳转后的正文内容足够长，能够通过正文提取与字符数校验，不会被误判为空页面。</p>"
        "<p>第二段继续补充内容，确保段落结构完整。</p></div></body></html>"
    )

    def handler(url):
        if "/jump" in url:
            return httpx.Response(302, headers={"Location": "/final"}, request=httpx.Request("GET", url))
        return httpx.Response(
            200,
            content=target_html.encode("utf-8"),
            headers={"Content-Type": "text/html"},
            request=httpx.Request("GET", url),
        )

    _patch_stream(monkeypatch, handler)
    res = client.post("/api/reader/fetch", json={"url": "https://example.com/jump"})
    assert res.status_code == 200, res.text
    assert res.json()["title"] == "第一章 跳转"


def test_reader_fetch_gbk_and_extract_chapters(monkeypatch):
    """验证 GBK/GB18030 小说网页正常解码、剥离广告与脚本、提取上下章绝对链接。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])

    sample_html = """<!DOCTYPE html>
    <html>
    <head>
      <meta charset="gbk">
      <title>第140章 初生牛犊不怕虎 - 某小说站</title>
      <script>var ad = "不应出现在正文";</script>
      <style>.hide{display:none;}</style>
    </head>
    <body>
      <div class="nav"><a href="/">首页</a><a href="/top/">排行榜</a></div>
      <h1>第140章 初生牛犊不怕虎</h1>
      <div class="txtnav">
        <p>会展中心西厅呈剧院式摆放，并在前方搭建了一个临时舞台。</p>
        <p>此时的大厅内已经来了很多人，既有电视台领导，也有媒体记者。</p>
        <p>请记住本书首发域名：www.example-novel.com。手机版阅读网址：m.example-novel.com</p>
        <p>徐杰来到京城电视台各个节目中心所在的区域，其他人很快就找到了位子。</p>
      </div>
      <div class="page-links">
        <a href="/txt/51729/33814296">上一章</a>
        <a href="/book/51729/">目录</a>
        <a href="33814298">下一章</a>
      </div>
    </body>
    </html>"""
    raw_gbk = sample_html.encode("gb18030")

    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(
            200,
            content=raw_gbk,
            headers={"Content-Type": "text/html; charset=gbk"},
            request=httpx.Request("GET", url),
        ),
    )
    res = client.post("/api/reader/fetch", json={"url": "https://www.example.com/txt/51729/33814297"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["title"] == "第140章 初生牛犊不怕虎"
    assert len(body["paragraphs"]) == 3
    assert "会展中心西厅" in body["paragraphs"][0]
    assert "不应出现在正文" not in "".join(body["paragraphs"])
    assert "首发域名" not in "".join(body["paragraphs"])
    assert body["prev_url"] == "https://www.example.com/txt/51729/33814296"
    assert body["toc_url"] == "https://www.example.com/book/51729/"
    assert body["next_url"] == "https://www.example.com/txt/51729/33814298"


def test_reader_upstream_and_empty_extract_errors(monkeypatch):
    """验证反爬 403 返回 502（提示可重试浏览器模式），空正文返回 422。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])

    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(403, text="Forbidden", request=httpx.Request("GET", url)),
    )
    res_403 = client.post("/api/reader/fetch", json={"url": "https://example.com/blocked"})
    assert res_403.status_code == 502
    assert res_403.json()["detail"]["can_retry_browser"] is True
    assert "不是网页内容" not in res_403.json()["detail"]["message"]

    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(
            403,
            text="<html><head><title>Just a moment...</title></head><body>challenges.cloudflare.com</body></html>",
            headers={"cf-mitigated": "challenge"},
            request=httpx.Request("GET", url),
        ),
    )
    res_cf = client.post("/api/reader/fetch", json={"url": "https://example.com/cf"})
    assert res_cf.status_code == 502
    assert res_cf.json()["detail"]["can_retry_browser"] is False
    assert "Cloudflare" in res_cf.json()["detail"]["message"]

    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(
            200,
            text="<html><body><div>Loading...</div></body></html>",
            request=httpx.Request("GET", url),
        ),
    )
    res_empty = client.post("/api/reader/fetch", json={"url": "https://example.com/spa"})
    assert res_empty.status_code == 422
    assert res_empty.json()["detail"]["can_retry_browser"] is True


def test_reader_cf_challenge_detected_from_limited_stream(monkeypatch):
    """403 挑战页应在限量读取的字节内识别 CF 特征，不依赖 resp.text 全量读取。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    big_cf = (
        "<html><head><title>Just a moment...</title></head><body>" + "x" * 100000 + "</body></html>"
    ).encode("utf-8")
    _patch_stream(
        monkeypatch,
        lambda url: httpx.Response(
            403,
            content=big_cf,
            headers={"Content-Type": "text/html"},
            request=httpx.Request("GET", url),
        ),
    )
    res = client.post("/api/reader/fetch", json={"url": "https://example.com/cf-large"})
    assert res.status_code == 502
    assert res.json()["detail"]["can_retry_browser"] is False
    assert "Cloudflare" in res.json()["detail"]["message"]


def test_reader_rejects_non_html_content_type(monkeypatch):
    """2xx 响应 Content-Type 明显不是网页时返回 502 约定错误。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    for ctype in ("application/pdf", "application/json", "image/png", "application/octet-stream"):
        _patch_stream(
            monkeypatch,
            lambda url, ctype=ctype: httpx.Response(
                200,
                content=b"%PDF-1.7 binary",
                headers={"Content-Type": ctype},
                request=httpx.Request("GET", url),
            ),
        )
        res = client.post("/api/reader/fetch", json={"url": "https://example.com/file"})
        assert res.status_code == 502, f"expected 502 for {ctype}, got {res.status_code}"
        assert res.json()["detail"]["message"] == "目标地址不是网页内容"


def test_reader_accepts_html_xhtml_and_plain_content_types(monkeypatch):
    """text/html、application/xhtml+xml、text/plain 与缺失 Content-Type 均允许抓取。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    html = (
        "<html><body><h1>第一章 纯文本</h1><div id='content'>"
        "<p>第一段正文内容足够长，能够通过正文密度评分与最小字符数校验，确保不会被误判为空页面。</p>"
        "<p>第二段继续补充剧情细节，让提取结果包含多个段落。</p></div></body></html>"
    )
    for headers in (
        {"Content-Type": "text/html; charset=utf-8"},
        {"Content-Type": "application/xhtml+xml; charset=utf-8"},
        {"Content-Type": "text/plain; charset=utf-8"},
        {},
    ):
        _patch_stream(
            monkeypatch,
            lambda url, headers=headers: httpx.Response(
                200,
                content=html.encode("utf-8"),
                headers=headers,
                request=httpx.Request("GET", url),
            ),
        )
        res = client.post("/api/reader/fetch", json={"url": "https://example.com/page"})
        assert res.status_code == 200, f"expected 200 for {headers}, got {res.status_code}: {res.text}"
        assert res.json()["title"] == "第一章 纯文本"


def test_fetch_html_httpx_stream_limit(monkeypatch):
    """流式读取应限制在 _MAX_HTML_BYTES 内，超出部分直接截断且不继续消费。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    monkeypatch.setattr(reader, "_MAX_HTML_BYTES", 64)
    chunks = [b"<html><body><p>"] + [b"A" * 16] * 50 + [b"TAIL_MARKER</p></body></html>"]
    tracking = _TrackingResponse("https://example.com/big", chunks)
    _patch_stream(monkeypatch, lambda url: tracking)

    _, html, _ = asyncio.run(reader._fetch_html_httpx("https://example.com/big"))
    assert "TAIL_MARKER" not in html
    assert len(html.encode("utf-8")) <= 64
    assert tracking.consumed < sum(len(chunk) for chunk in chunks)


def test_fetch_html_httpx_stream_error_maps_to_upstream(monkeypatch):
    """连接异常与流式迭代异常均转为可重试浏览器模式的上游错误。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])

    _patch_stream(monkeypatch, lambda url: _StreamBoomResponse(url))
    res = client.post("/api/reader/fetch", json={"url": "https://example.com/broken"})
    assert res.status_code == 502
    assert res.json()["detail"]["can_retry_browser"] is True

    def raise_connect(url):
        raise httpx.ConnectError("connection refused")

    _patch_stream(monkeypatch, raise_connect)
    res2 = client.post("/api/reader/fetch", json={"url": "https://example.com/refused"})
    assert res2.status_code == 502
    assert res2.json()["detail"]["can_retry_browser"] is True


def test_reader_browser_semaphore_timeout(monkeypatch):
    """浏览器模式并发信号量等待超时返回 502 上游错误。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    monkeypatch.setattr(reader, "_BROWSER_SEMAPHORE", threading.BoundedSemaphore(0))
    monkeypatch.setattr(reader, "_BROWSER_ACQUIRE_TIMEOUT", 0.01)
    res = client.post("/api/reader/fetch", json={"url": "https://example.com/browser", "use_browser": True})
    assert res.status_code == 502
    assert "并发" in res.json()["detail"]["message"]


def test_reader_body_only_html_extracts_paragraphs():
    """正文直接位于 body 下（无 div/article/main/section/td）时也能正常提取。"""
    html = """<!DOCTYPE html>
    <html>
    <head><title>某小说站 - 第一章</title></head>
    <body>
      <h1>第一章 归来</h1>
      <p>第一段正文：主角离开多年后重新回到故乡，发现街巷早已变了模样，只有村口的老槐树还站在原地。</p>
      <p>第二段正文：夜色渐深，他沿着熟悉的小路慢慢往前走，远处传来几声犬吠，像是在回应他的脚步。</p>
      <a href="/book/1/prev.html">上一章</a>
      <a href="/book/1/">目录</a>
      <a href="/book/1/next.html">下一章</a>
    </body>
    </html>"""
    page = reader.extract_novel_page(html, "https://example.com/book/1/ch2.html")
    assert page.title == "第一章 归来"
    assert len(page.paragraphs) == 2
    assert "主角离开多年后" in page.paragraphs[0]
    assert "夜色渐深" in page.paragraphs[1]
    assert page.prev_url == "https://example.com/book/1/prev.html"
    assert page.next_url == "https://example.com/book/1/next.html"
    assert page.toc_url == "https://example.com/book/1/"


def test_reader_heading_skips_header_chrome():
    """页头/导航里的站点 logo h1 不应抢占章节标题，找不到标题时回退 <title>。"""
    html = """<html><head><title>某某小说网</title></head><body>
      <header><h1>某某小说网</h1></header>
      <nav><h2>首页 排行榜</h2></nav>
      <div id="content">
        <h2>第一章 开始</h2>
        <p>清晨的阳光洒进狭小的房间，少年揉了揉眼睛从床上坐起来，窗外传来清脆的鸟鸣声。</p>
        <p>他简单收拾了行囊，推开吱呀作响的木门，踏上了通往山外的小路。</p>
      </div>
    </body></html>"""
    page = reader.extract_novel_page(html, "https://example.com/book/1/ch1.html")
    assert page.title == "第一章 开始"

    fallback_html = """<html><head><title>第二章 回退 - 某某小说网</title></head><body>
      <div class="header-logo"><h1>某某小说网</h1></div>
      <div class="content">
        <p>清晨的阳光洒进狭小的房间，少年揉了揉眼睛从床上坐起来，窗外传来清脆的鸟鸣声。</p>
        <p>他简单收拾了行囊，推开吱呀作响的木门，踏上了通往山外的小路。</p>
      </div>
    </body></html>"""
    fallback_page = reader.extract_novel_page(fallback_html, "https://example.com/book/1/ch2.html")
    assert fallback_page.title == "第二章 回退"

    # 标题元素自身带 page-title 之类 class 时不应被负向 class 规则误跳过
    page_title_html = """<html><head><title>某站</title></head><body>
      <h1 class="page-title">第五章 新篇</h1>
      <div id="content">
        <p>清晨的阳光洒进狭小的房间，少年揉了揉眼睛从床上坐起来，窗外传来清脆的鸟鸣声。</p>
        <p>他简单收拾了行囊，推开吱呀作响的木门，踏上了通往山外的小路。</p>
      </div>
    </body></html>"""
    assert reader.extract_novel_page(page_title_html, "https://example.com/book/1/ch5.html").title == "第五章 新篇"


def test_reader_short_body_threshold_with_spaces():
    """30-39 字的合法短正文（含空格/无空格、带周边噪声）应可提取，不足阈值仍拒绝。"""
    with_spaces = "夜深了 风停了 街角的路灯还亮着 他抬头望向远处的山峦 心中默念着归期"
    assert len(with_spaces) == 35
    assert len("".join(with_spaces.split())) == 31
    html = f"""<html><head><title>短章</title></head><body>
      <div class="nav">首页 排行榜 分类 书架</div>
      <div id="content"><p>{with_spaces}</p></div>
      <div class="footer">版权所有 联系我们 网站地图</div>
    </body></html>"""
    page = reader.extract_novel_page(html, "https://example.com/short")
    assert page.paragraphs == [with_spaces]

    no_spaces = "夜深了风停了街角的路灯还亮着他抬头望向远处的山峦心中默念着归期啊"
    assert len(no_spaces) >= 30
    html2 = f"<html><head><title>短章</title></head><body><p>{no_spaces}</p></body></html>"
    page2 = reader.extract_novel_page(html2, "https://example.com/short2")
    assert page2.paragraphs == [no_spaces]

    too_short = "太短了不足三十字"
    with pytest.raises(reader.ReaderExtractError):
        reader.extract_novel_page(
            f"<html><head><title>短</title></head><body><div id='content'><p>{too_short}</p></div></body></html>",
            "https://example.com/too-short",
        )


def test_reader_unclosed_head_without_body_extracts():
    """缺少 </head> 且缺少 <body> 时，遇到正文标签自动退出 head 状态并正常提取。"""
    html = """<html><head><title>第三章 未闭合 - 某站</title><meta charset="utf-8">
    <div id="content"><h1>第三章 未闭合</h1>
    <p>雨后的山道泥泞难行，少年背着包袱一步一滑地往前走，鞋底沾满了厚厚的黄泥。</p>
    <p>远处的村庄升起袅袅炊烟，他加快了脚步，想要在天黑之前赶到那里借宿一晚。</p>
    </div></html>"""
    page = reader.extract_novel_page(html, "https://example.com/book/1/ch3.html")
    assert page.title == "第三章 未闭合"
    assert len(page.paragraphs) == 2
    assert "雨后的山道" in page.paragraphs[0]

    html_with_body = """<html><head><title>第四章 - 某站</title>
    <body><div id="content"><h1>第四章 归途</h1>
    <p>清晨的薄雾笼罩着山谷，溪水在石缝间叮咚作响，鸟儿在枝头跳来跳去。</p>
    <p>他沿着溪流一路向下，终于在日落前看到了熟悉的村口和那棵老槐树。</p>
    </div></body></html>"""
    page2 = reader.extract_novel_page(html_with_body, "https://example.com/book/1/ch4.html")
    assert page2.title == "第四章 归途"
    assert len(page2.paragraphs) == 2


def test_decode_html_prefers_utf8_and_gb18030_over_latin1_declaration():
    """声明 charset=iso-8859-1 但实际是 GBK/UTF-8 时不应输出 latin-1 乱码。"""
    gbk_bytes = "中文标题 中文内容".encode("gb18030")
    text = reader.decode_html(gbk_bytes, "text/html; charset=iso-8859-1")
    assert "中文标题" in text
    assert "中文内容" in text

    utf8_bytes = "中文标题 UTF8内容".encode("utf-8")
    text_utf8 = reader.decode_html(utf8_bytes, "text/html; charset=iso-8859-1")
    assert "中文标题" in text_utf8
    assert "UTF8内容" in text_utf8

    # meta charset 误标为 iso-8859-1 时同样回退到 GB18030
    meta_gbk = '<meta charset="iso-8859-1"><h1>中文标题</h1>'.encode("gb18030")
    text_meta = reader.decode_html(meta_gbk, "text/html")
    assert "中文标题" in text_meta


def test_decode_html_gbk_declared_with_utf8_content():
    """声明 GBK/GB2312 但实际内容为 UTF-8 时应按 UTF-8 解码，真实 GBK 内容仍按 GB18030。"""
    utf8_raw = "中文标题 中文内容".encode("utf-8")
    assert reader.decode_html(utf8_raw, "text/html; charset=gbk") == "中文标题 中文内容"
    assert reader.decode_html(utf8_raw, "text/html; charset=gb2312") == "中文标题 中文内容"

    meta_utf8 = '<meta charset="gbk"><h1>中文标题</h1>'.encode("utf-8")
    assert "中文标题" in reader.decode_html(meta_utf8, "text/html")

    gbk_raw = "中文标题 中文内容".encode("gb18030")
    assert reader.decode_html(gbk_raw, "text/html; charset=gbk") == "中文标题 中文内容"


def test_decode_html_truncated_tail_no_mojibake():
    """截断切在多字节字符中间时裁掉尾部不完整字节，避免整页乱码。"""
    body = "这是一段足够长的中文正文，用于验证截断尾部不会导致整页乱码。"
    raw_gbk = body.encode("gb18030")
    # 切掉「。」的第 2 个字节，尾部残留半个字符
    text_half = reader.decode_html(raw_gbk[:-1], "text/html; charset=gbk")
    assert text_half == body[:-1]
    assert "\ufffd" not in text_half
    assert reader.decode_html(raw_gbk[:-2], "text/html; charset=gbk") == body[:-1]

    raw_utf8 = body.encode("utf-8")
    text_utf8 = reader.decode_html(raw_utf8[:-1], "text/html; charset=utf-8")
    assert text_utf8 == body[:-1]
    assert "\ufffd" not in text_utf8


def test_reader_browser_fallback_mode(monkeypatch):
    """验证 use_browser=True 时走浏览器抓取分支并返回正文。"""
    monkeypatch.setattr(reader, "_resolve_host_ips", lambda host, port: ["93.184.216.34"])
    monkeypatch.setattr(
        reader,
        "_fetch_html_playwright_sync",
        lambda url: (
            url,
            "<html><body><h1>第一章 风起</h1><div id='content'><p>这是浏览器渲染出的完整小说正文内容，包含足够多的汉字与标点符号以便通过提纯校验。</p><p>第二段继续推进故事情节发展，确保内容长度达标。</p></div></body></html>",
        ),
    )

    res = client.post("/api/reader/fetch", json={"url": "https://example.com/js-ch1", "use_browser": True})
    assert res.status_code == 200
    body = res.json()
    assert body["used_browser"] is True
    assert body["title"] == "第一章 风起"
    assert len(body["paragraphs"]) == 2
