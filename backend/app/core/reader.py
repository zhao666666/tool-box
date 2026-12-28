"""网页小说安全抓取与正文提纯：SSRF 防护、编码自适应、正文密度提取与上下章识别。"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import threading
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

logger = logging.getLogger(__name__)

_MAX_HTML_BYTES = 5 * 1024 * 1024
_MAX_REDIRECTS = 5
_FETCH_TIMEOUT = 12.0
_MIN_BODY_CHARS = 30
_CHALLENGE_SNIFF_BYTES = 4096
_ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template", "form", "select", "textarea", "button"}
_HEAD_TAGS = {"head", "title", "meta", "link", "style", "script", "base", "noscript", "template"}
_BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}
_CONTAINER_TAGS = {"div", "article", "main", "section", "td"}
_HEADING_SKIP_CONTAINER_TAGS = _CONTAINER_TAGS | {"ul", "ol", "table", "tbody", "tr", "figure", "form"}

_POSITIVE_RE = re.compile(r"(?:^|[-_\s])(content|txtnav|txt|read|chapter|article|booktext|novel|showtxt|nr_nr)(?:$|[-_\s\d])", re.I)
_NEGATIVE_RE = re.compile(r"(?:^|[-_\s])(nav|menu|sidebar|footer|header|comment|recommend|hot|banner|copyright|toolbar|breadcrumb|page|bottem|bottom|notice|tips|ad|ads)(?:$|[-_\s\d])", re.I)
_AD_LINE_RE = re.compile(
    r"(?:"
    r"请记住本书首发域名|手机版阅读网址|最新网址[:：]?|天才一秒记住|最快更新|"
    r"本章未完[，,。]?点击下一页|加入书签|投推荐票|章节错误[，,]?点此举报|"
    r"喜欢.+请大家收藏|笔趣阁|69书吧|www\.[a-z0-9-]+\.[a-z]{2,}|"
    r"https?://\S+"
    r")",
    re.I,
)
_NAV_LINK_TEXT_RE = re.compile(r"^(?:上一[章页节]|下一[章页节]|上[一]?章|下[一]?章|返回?目录|章节目录|目录|书页|加入书签|报错|推荐)$")
_CHARSET_HEADER_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_.\-]+)", re.I)
_CHARSET_META_RE = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.\-]+)", re.I)
_CJK_PUNCT_RE = re.compile(r"[\u4e00-\u9fff，。！？；：“”‘’、]")
_CJK_IDEOGRAPH_RE = re.compile(r"[\u4e00-\u9fff]")


class ReaderValidationError(ValueError):
    """请求 URL 非法或命中安全限制。"""


class ReaderUpstreamError(RuntimeError):
    """目标站点抓取失败或返回异常状态。"""

    def __init__(self, message: str, *, can_retry_browser: bool = False) -> None:
        super().__init__(message)
        self.can_retry_browser = can_retry_browser


class ReaderExtractError(ValueError):
    """网页抓取成功但未能提取有效正文。"""

    def __init__(self, message: str, *, can_retry_browser: bool = False) -> None:
        super().__init__(message)
        self.can_retry_browser = can_retry_browser


@dataclass
class ExtractedNovelPage:
    url: str
    title: str
    paragraphs: list[str]
    prev_url: str | None = None
    next_url: str | None = None
    toc_url: str | None = None
    site_name: str = ""
    used_browser: bool = False


_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
# 浏览器模式全局并发上限：同步信号量在 to_thread 工作线程内获取，跨线程/事件循环安全
_BROWSER_SEMAPHORE = threading.BoundedSemaphore(2)
_BROWSER_ACQUIRE_TIMEOUT = 20.0


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_fake_ip: bool = False) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if allow_fake_ip and isinstance(ip, ipaddress.IPv4Address) and ip in _FAKE_IP_NETWORK:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return False
    # 不能直接用 is_global 替换否定集合：is_global 对多播/部分保留段返回 True，会放宽防护
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _resolve_host_ips(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        # 去掉 IPv6 scope id（如 fe80::1%en0）
        ips.append(addr.split("%", 1)[0])
    return ips


def _validate_url_shape(raw_url: str) -> tuple[str, str, int]:
    """协议与域名的纯静态校验（无 DNS、不阻塞），返回 (url, host, port)。"""
    url = raw_url.strip()
    if not url or not url.startswith(("http://", "https://")):
        raise ReaderValidationError("请输入有效的 http(s) 网页链接")

    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        # 非法 IPv6 字面量（urlsplit）与非法端口（parsed.port）统一转成校验错误，避免 500
        raise ReaderValidationError("链接格式无效") from exc

    if not host:
        raise ReaderValidationError("链接缺少有效域名")
    if host in {"localhost", "ip6-localhost"} or host.endswith((".localhost", ".local", ".internal")):
        raise ReaderValidationError("不允许访问本地或内网地址")
    return url, host, port


def _validate_host_sync(host: str, port: int) -> None:
    """校验目标主机公网性：字面 IP 直查；域名走 getaddrinfo（阻塞调用，异步路径须放线程池）。"""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            resolved = _resolve_host_ips(host, port)
        except OSError as exc:
            raise ReaderUpstreamError(f"无法解析目标域名：{host}") from exc
        if not resolved:
            raise ReaderUpstreamError(f"无法解析目标域名：{host}")
        for addr in resolved:
            try:
                resolved_ip = ipaddress.ip_address(addr)
            except ValueError as exc:
                raise ReaderValidationError("目标域名解析结果异常") from exc
            if not _is_public_ip(resolved_ip, allow_fake_ip=True):
                raise ReaderValidationError("不允许访问本地或内网地址")
    else:
        if not _is_public_ip(ip, allow_fake_ip=False):
            raise ReaderValidationError("不允许访问本地或内网地址")


def validate_public_url(raw_url: str) -> str:
    """校验 URL 协议与目标地址，防止访问本地或内网资源（SSRF）。同步版：Playwright 工作线程内使用。"""
    url, host, port = _validate_url_shape(raw_url)
    _validate_host_sync(host, port)
    return url


async def validate_public_url_async(raw_url: str) -> str:
    """同 validate_public_url，但 DNS 解析放线程池，避免 getaddrinfo 阻塞事件循环。"""
    url, host, port = _validate_url_shape(raw_url)
    await asyncio.to_thread(_validate_host_sync, host, port)
    return url


def _normalize_encoding(name: str | None) -> str | None:
    if not name:
        return None
    cleaned = name.strip().lower().strip("\"'")
    if cleaned in {"gbk", "gb2312", "gb_2312-80", "cp936"}:
        return "gb18030"
    return cleaned


def _is_utf8_or_gb_family(enc: str | None) -> bool:
    if not enc:
        return False
    name = enc.strip().lower().replace("_", "-")
    return name.startswith("utf-") or name in {"utf8", "gb18030", "gbk", "gb2312", "gb-2312-80", "cp936"}


_GB_FAMILY = {"gb18030", "gbk", "gb2312", "gb-2312-80", "cp936"}


def _is_utf_family(enc: str | None) -> bool:
    if not enc:
        return False
    name = enc.strip().lower().replace("_", "-")
    return name.startswith("utf-") or name == "utf8"


def _is_gb_family(enc: str | None) -> bool:
    if not enc:
        return False
    name = enc.strip().lower().replace("_", "-")
    return name in _GB_FAMILY or name.startswith("gb")


def _decode_with_tail_trim(raw: bytes, enc: str) -> str | None:
    """严格解码；仅当错误出现在末尾 3 字节内（截断切断多字节字符）时裁尾重试，避免整页乱码。"""
    try:
        return raw.decode(enc)
    except LookupError:
        return None
    except UnicodeDecodeError as exc:
        if exc.start < len(raw) - 3:
            return None
        for cut in (1, 2, 3):
            if cut >= len(raw):
                break
            try:
                return raw[:-cut].decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return None


def decode_html(raw: bytes, content_type: str | None = None) -> str:
    """结合 HTTP Content-Type 与 HTML meta charset 自动解码（兼容 GBK/GB18030/UTF-8）。"""
    declared: list[str] = []
    if content_type:
        m = _CHARSET_HEADER_RE.search(content_type)
        if m:
            enc = _normalize_encoding(m.group(1))
            if enc:
                declared.append(enc)

    m_meta = _CHARSET_META_RE.search(raw[:8192])
    if m_meta:
        enc = _normalize_encoding(m_meta.group(1).decode("ascii", errors="ignore"))
        if enc and enc not in declared:
            declared.append(enc)

    # 声明为 GB 系列但实际是 UTF-8 的误标站点：严格 UTF-8 成功且含汉字（或原文纯 ASCII）才采用
    if declared and any(_is_gb_family(enc) for enc in declared) and not any(_is_utf_family(enc) for enc in declared):
        utf8_text = _decode_with_tail_trim(raw, "utf-8")
        if utf8_text is not None and (raw.isascii() or _CJK_IDEOGRAPH_RE.search(utf8_text)):
            return utf8_text

    # 声明的编码不是 UTF-8 / GB18030 系列（例如站点误标 iso-8859-1）时，latin-1 类编码
    # 对任何字节都能解码成功，直接采用会产出乱码。先尝试 UTF-8，再尝试 GB18030
    # （成功且含 CJK 字符时优先于 latin-1 类声明）。
    if any(not _is_utf8_or_gb_family(enc) for enc in declared):
        for probe in ("utf-8", "gb18030"):
            text = _decode_with_tail_trim(raw, probe)
            if text is None:
                continue
            if probe == "utf-8" or _CJK_IDEOGRAPH_RE.search(text):
                return text

    candidates = list(declared)
    for fallback in ("utf-8", "gb18030"):
        if fallback not in candidates:
            candidates.append(fallback)

    for enc in candidates:
        text = _decode_with_tail_trim(raw, enc)
        if text is not None:
            return text
    return raw.decode("utf-8", errors="replace")


@dataclass
class _Node:
    tag: str
    id_attr: str = ""
    class_attr: str = ""
    href: str = ""
    children: list[_Node | str] = field(default_factory=list)


class _DomBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node(tag="document")
        self._stack: list[_Node] = [self.root]
        self._skip_depth = 0
        self._in_head = False
        self._in_title = False
        self.title_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._active_link_href: str | None = None
        self._active_link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._in_title and tag != "title":
            # <title> 未闭合时遇到新标签视为结束，避免后续正文被吞进标题
            self._in_title = False
        if self._skip_depth > 0:
            if tag not in {"br", "hr", "img", "meta", "link", "input"}:
                self._skip_depth += 1
            return
        if tag in _SKIP_TAGS:
            if tag not in {"br", "hr", "img", "meta", "link", "input"}:
                self._skip_depth = 1
            return
        if tag == "head":
            self._in_head = True
            return
        if tag == "title":
            self._in_title = True
            return
        if self._in_head:
            if tag in _HEAD_TAGS:
                return
            # 未闭合 <head>（甚至缺少 <body>）时，遇到正文标签自动退出 head 状态
            self._in_head = False

        if tag == "a":
            self._active_link_href = attr_map.get("href", "").strip()
            self._active_link_text = []

        node = _Node(
            tag=tag,
            id_attr=attr_map.get("id", ""),
            class_attr=attr_map.get("class", ""),
            href=attr_map.get("href", ""),
        )
        self._stack[-1].children.append(node)
        if tag not in {"br", "hr", "img", "meta", "link", "input"}:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "head":
            self._in_head = False
            return
        if tag == "title":
            self._in_title = False
            return
        if self._skip_depth > 0:
            if tag not in {"br", "hr", "img", "meta", "link", "input"}:
                self._skip_depth -= 1
            return
        if self._in_head:
            return

        if tag == "a" and self._active_link_href is not None:
            link_text = " ".join("".join(self._active_link_text).split())
            if link_text and self._active_link_href:
                self.links.append((self._active_link_href, link_text))
            self._active_link_href = None
            self._active_link_text = []

        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._skip_depth > 0 or self._in_head:
            return
        if self._active_link_href is not None:
            self._active_link_text.append(data)
        self._stack[-1].children.append(data)


def _node_stats(node: _Node) -> tuple[int, int, int]:
    """返回 (非链接字符数, 链接字符数, 中文/标点数)。"""
    text_len = 0
    link_len = 0
    cjk_punct = 0

    def walk(cur: _Node, in_link: bool, in_chrome: bool) -> None:
        nonlocal text_len, link_len, cjk_punct
        is_chrome = in_chrome or cur.tag in {"nav", "header", "footer", "aside"}
        if is_chrome:
            return
        next_link = in_link or cur.tag == "a"
        for child in cur.children:
            if isinstance(child, str):
                stripped = re.sub(r"\s+", "", child)
                if not stripped:
                    continue
                if next_link:
                    link_len += len(stripped)
                else:
                    text_len += len(stripped)
                    cjk_punct += len(_CJK_PUNCT_RE.findall(stripped))
            else:
                walk(child, next_link, is_chrome)

    walk(node, False, False)
    return text_len, link_len, cjk_punct


def _score_node(node: _Node) -> float:
    text_len, link_len, cjk_punct = _node_stats(node)
    if text_len < _MIN_BODY_CHARS:
        return -1.0
    score = cjk_punct * 2.0 + text_len - link_len * 3.0
    marker = f"{node.id_attr} {node.class_attr}".strip()
    if marker:
        if _POSITIVE_RE.search(marker):
            score += 400.0
        if _NEGATIVE_RE.search(marker):
            score -= 350.0
    return score


def _find_body(root: _Node) -> _Node | None:
    if root.tag == "body":
        return root
    for child in root.children:
        if isinstance(child, _Node):
            found = _find_body(child)
            if found is not None:
                return found
    return None


def _collect_best_container(root: _Node) -> _Node | None:
    best_node: _Node | None = None
    best_score = 0.0

    def walk(node: _Node) -> None:
        nonlocal best_node, best_score
        if node.tag in _CONTAINER_TAGS:
            sc = _score_node(node)
            if sc > best_score:
                best_score = sc
                best_node = node
        for child in node.children:
            if isinstance(child, _Node):
                walk(child)

    walk(root)
    if not best_node:
        # 没有 div/article/main/section/td 候选容器（正文直接位于 body 下）时回退到 body
        body = _find_body(root)
        if body is not None and _score_node(body) > 0:
            best_node = body
    if not best_node:
        return None

    # 若子节点包含了绝大多数正文，下钻到更紧凑的正文容器，减少外围杂讯
    parent_len, _, _ = _node_stats(best_node)
    improved = True
    while improved and parent_len > 0:
        improved = False
        for child in best_node.children:
            if isinstance(child, _Node) and child.tag in _CONTAINER_TAGS:
                c_len, _, _ = _node_stats(child)
                if c_len >= parent_len * 0.85 and _score_node(child) >= best_score * 0.85:
                    best_node = child
                    parent_len = c_len
                    improved = True
                    break
    return best_node


def _extract_paragraphs(container: _Node) -> list[str]:
    lines: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        text = "".join(buf)
        buf.clear()
        text = text.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return
        if _NAV_LINK_TEXT_RE.match(text):
            return
        if _AD_LINE_RE.search(text) and len(text) < 80:
            return
        lines.append(text)

    def walk(node: _Node) -> None:
        marker = f"{node.id_attr} {node.class_attr}".strip()
        if node.tag in {"nav", "header", "footer", "aside"}:
            return
        if node is not container and marker and _NEGATIVE_RE.search(marker) and not _POSITIVE_RE.search(marker):
            return
        if node.tag == "a":
            a_text = "".join(_flatten_text(node)).strip()
            if _NAV_LINK_TEXT_RE.match(a_text) or len(a_text) <= 8:
                return
        if node.tag == "br":
            flush()
            return

        is_block = node.tag in _BLOCK_TAGS
        if is_block:
            flush()
        for child in node.children:
            if isinstance(child, str):
                if node.tag == "pre":
                    for part in child.splitlines():
                        if part.strip():
                            buf.append(part)
                            flush()
                else:
                    buf.append(child)
            else:
                walk(child)
        if is_block:
            flush()

    walk(container)
    flush()
    return lines


def _flatten_text(node: _Node) -> list[str]:
    out: list[str] = []
    for child in node.children:
        if isinstance(child, str):
            out.append(child)
        else:
            out.extend(_flatten_text(child))
    return out


def _find_first_heading(root: _Node) -> str:
    result = ""

    def walk(node: _Node) -> None:
        nonlocal result
        if result:
            return
        # 跳过站点 chrome（页头/导航/页脚/侧栏）与负向 class 容器，避免站点 logo 抢占章节标题
        if node.tag in {"nav", "header", "footer", "aside"}:
            return
        if node.tag in _HEADING_SKIP_CONTAINER_TAGS:
            marker = f"{node.id_attr} {node.class_attr}".strip()
            if marker and _NEGATIVE_RE.search(marker) and not _POSITIVE_RE.search(marker):
                return
        if node.tag in {"h1", "h2"}:
            txt = " ".join("".join(_flatten_text(node)).split())
            if 2 <= len(txt) <= 80:
                result = txt
                return
        for child in node.children:
            if isinstance(child, _Node):
                walk(child)

    walk(root)
    return result


def _clean_doc_title(raw_title: str) -> str:
    title = " ".join(raw_title.split())
    for sep in (" - ", " _ ", "_", "|", "—"):
        if sep in title:
            left = title.split(sep, 1)[0].strip()
            if len(left) >= 2:
                title = left
                break
    return title[:120]


def _pick_nav_links(links: list[tuple[str, str]], base_url: str) -> tuple[str | None, str | None, str | None]:
    prev_url = next_url = toc_url = None
    for href, text in links:
        lower_href = href.lower()
        if not href or lower_href.startswith(("javascript:", "#", "mailto:")):
            continue
        norm = re.sub(r"\s+", "", text)
        abs_url = urljoin(base_url, href)
        if not abs_url.startswith(("http://", "https://")):
            continue
        if not prev_url and any(k in norm for k in ("上一章", "上一页", "上一节", "上章")):
            prev_url = abs_url
        elif not next_url and any(k in norm for k in ("下一章", "下一页", "下一节", "下章")):
            next_url = abs_url
        elif not toc_url and norm in {"目录", "章节目录", "返回目录", "回目录", "书页"}:
            toc_url = abs_url
    return prev_url, next_url, toc_url


def extract_novel_page(html: str, url: str, *, used_browser: bool = False) -> ExtractedNovelPage:
    """从 HTML 字符串中提取章节标题、正文段落与上下章链接。"""
    parser = _DomBuilder()
    parser.feed(html)
    parser.close()

    heading = _find_first_heading(parser.root)
    doc_title = _clean_doc_title("".join(parser.title_parts))
    title = heading or doc_title or urlsplit(url).hostname or "未命名章节"

    container = _collect_best_container(parser.root)
    paragraphs = _extract_paragraphs(container) if container else []
    if paragraphs and paragraphs[0] == title:
        paragraphs = paragraphs[1:]

    if not paragraphs or sum(len(re.sub(r"\s+", "", p)) for p in paragraphs) < _MIN_BODY_CHARS:
        raise ReaderExtractError(
            "未能从该网页提取到有效正文，可能是动态渲染或反爬页面",
            can_retry_browser=not used_browser,
        )

    prev_url, next_url, toc_url = _pick_nav_links(parser.links, url)
    site_name = (urlsplit(url).hostname or "").lower()
    return ExtractedNovelPage(
        url=url,
        title=title,
        paragraphs=paragraphs,
        prev_url=prev_url,
        next_url=next_url,
        toc_url=toc_url,
        site_name=site_name,
        used_browser=used_browser,
    )


async def _read_limited(resp: httpx.Response, limit: int) -> bytes:
    """按解压后的字节流限量读取响应体，避免大响应全量进入内存。"""
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        remain = limit - total
        if remain <= 0:
            break
        if len(chunk) > remain:
            chunk = chunk[:remain]
        chunks.append(chunk)
        total += len(chunk)
        if total >= limit:
            break
    return b"".join(chunks)


async def _fetch_html_httpx(url: str) -> tuple[str, str, str | None]:
    """带逐跳 SSRF 校验的流式 HTTP 抓取，返回 (最终URL, HTML文本, Content-Type)。"""
    current = url
    async with httpx.AsyncClient(timeout=_FETCH_TIMEOUT, follow_redirects=False) as client:
        for _ in range(_MAX_REDIRECTS + 1):
            await validate_public_url_async(current)
            parsed = urlsplit(current)
            headers = {**_BROWSER_HEADERS, "Referer": f"{parsed.scheme}://{parsed.netloc}/"}
            try:
                async with client.stream("GET", current, headers=headers) as resp:
                    status = resp.status_code
                    # 处理顺序固定：重定向 → 403/429/503（CF 检测）→ 其他错误状态 → 2xx 内容类型
                    if status in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("location")
                        if not location:
                            raise ReaderUpstreamError("目标站点重定向异常")
                        current = urljoin(current, location)
                        continue

                    if status in {403, 429, 503}:
                        raw_snippet = await _read_limited(resp, _CHALLENGE_SNIFF_BYTES)
                        snippet = decode_html(raw_snippet, resp.headers.get("content-type"))
                        is_cf = (
                            resp.headers.get("cf-mitigated", "").lower() == "challenge"
                            or "challenges.cloudflare.com" in snippet
                            or "<title>Just a moment...</title>" in snippet
                        )
                        if is_cf:
                            raise ReaderUpstreamError(
                                "目标站点启用了 Cloudflare 人机验证，无法直接抓取；请从浏览器复制正文使用「粘贴文本」或导入 TXT",
                                can_retry_browser=False,
                            )
                        raise ReaderUpstreamError(
                            f"目标站点返回 {status}（可能存在访问防护）",
                            can_retry_browser=True,
                        )
                    if status >= 400:
                        raise ReaderUpstreamError(f"目标站点返回状态码 {status}")

                    ctype = resp.headers.get("content-type")
                    media_type = ctype.split(";")[0].strip().lower() if ctype else ""
                    if media_type and media_type not in _ALLOWED_CONTENT_TYPES:
                        raise ReaderUpstreamError("目标地址不是网页内容")

                    raw = await _read_limited(resp, _MAX_HTML_BYTES)
                    return str(resp.url or current), decode_html(raw, ctype), ctype
            except (httpx.HTTPError, httpx.StreamError, httpx.InvalidURL) as exc:
                raise ReaderUpstreamError(f"网页请求失败：{exc}", can_retry_browser=True) from exc

    raise ReaderUpstreamError("重定向次数过多")


def _fetch_html_playwright_sync(url: str) -> tuple[str, str]:
    """可选兜底：使用本地 Chromium 抓取需要 JS 渲染或简单防护的网页，拦截内网请求与重资源。"""
    # 浏览器实例较重，用同步信号量限制全局并发；等待超时直接报上游繁忙
    if not _BROWSER_SEMAPHORE.acquire(timeout=_BROWSER_ACQUIRE_TIMEOUT):
        raise ReaderUpstreamError("浏览器模式并发已满，请稍后重试", can_retry_browser=True)
    try:
        from playwright.sync_api import Route, sync_playwright

        def handle_route(route: Route) -> None:
            req = route.request
            if req.resource_type in {"image", "media", "font", "stylesheet"}:
                route.abort()
                return
            req_url = req.url
            if req_url.startswith(("data:", "blob:", "about:blank")):
                route.continue_()
                return
            try:
                validate_public_url(req_url)
            except Exception:
                route.abort()
                return
            route.continue_()

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    user_agent=_BROWSER_HEADERS["User-Agent"],
                    locale="zh-CN",
                )
                page = context.new_page()
                page.route("**/*", handle_route)
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1200)
                final_url = page.url or url
                validate_public_url(final_url)
                html = page.content()
                return final_url, html
            finally:
                browser.close()
    finally:
        _BROWSER_SEMAPHORE.release()


async def fetch_novel_chapter(url: str, *, use_browser: bool = False) -> ExtractedNovelPage:
    """抓取指定网页并提取小说章节正文。"""
    target_url = await validate_public_url_async(url)
    if use_browser:
        try:
            final_url, html = await asyncio.to_thread(_fetch_html_playwright_sync, target_url)
        except (ReaderValidationError, ReaderUpstreamError):
            raise
        except Exception as exc:
            raise ReaderUpstreamError(f"浏览器模式抓取失败：{exc}") from exc
        return extract_novel_page(html, final_url, used_browser=True)

    final_url, html, _ = await _fetch_html_httpx(target_url)
    return extract_novel_page(html, final_url, used_browser=False)
