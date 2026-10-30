"""Markdown 渲染：安全 HTML 预览、自包含 HTML 导出和 PDF 导出。"""
from __future__ import annotations

import base64
import html
import io
import mimetypes
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import bleach
import fitz
import markdown as markdown_lib
from PIL import Image


MAX_MARKDOWN_SIZE = 2 * 1024 * 1024
MAX_IMAGES = 20
MAX_IMAGE_SIZE = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_SIZE = 50 * 1024 * 1024

_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.IGNORECASE)
_ATTR_RE = re.compile(
    r"""\b(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE
)
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)
_H1_TAG_RE = re.compile(r"<h1(?:\s[^>]*)?>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_DATA_IMAGE_RE = re.compile(r"^data:image/(?:png|jpeg|webp|gif);base64,", re.IGNORECASE)

_ALLOWED_TAGS = (
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "a", "ul", "ol", "li",
    "blockquote", "pre", "code", "em", "strong", "b", "i", "s", "del",
    "ins", "sub", "sup", "kbd", "mark", "hr", "br", "table", "thead",
    "tbody", "tfoot", "tr", "th", "td", "img", "span", "div", "figure",
    "figcaption",
)
_ALLOWED_ATTRIBUTES = {
    "*": ["class"],
    "a": ["href", "title", "rel"],
    "img": ["src", "alt", "title", "width", "height"],
    "th": ["colspan", "rowspan", "scope"],
    "td": ["colspan", "rowspan"],
}
_ALLOWED_PROTOCOLS = ("data", "http", "https", "mailto")


@dataclass
class MarkdownImage:
    filename: str
    data: bytes


@dataclass
class MarkdownRenderResult:
    body: str
    standalone: str
    title: str
    warnings: list[str]
    resolved: list[str]
    unresolved: list[str]
    remote: list[str]


class MarkdownValidationError(ValueError):
    """输入内容不符合导出限制。"""


def _attrs(tag_attrs: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, single, double, plain in _ATTR_RE.findall(tag_attrs):
        value = next((item for item in (single, double, plain) if item is not None), "")
        result[key.casefold()] = value
    return result


def _attr(attrs: dict[str, str], name: str) -> str:
    value = attrs.get(name)
    return html.unescape(value) if value is not None else ""


def _image_data_uri(item: MarkdownImage) -> str:
    mime = mimetypes.guess_type(item.filename)[0] or "image/png"
    encoded = base64.b64encode(item.data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _placeholder(message: str) -> str:
    return f'<span class="image-warning">{html.escape(message)}</span>'


def _embed_images(
    markdown_html: str, images: list[MarkdownImage]
) -> tuple[str, dict[str, list[str]], list[str]]:
    by_name: dict[str, list[str]] = {}
    resolved: list[str] = []
    for item in images:
        by_name.setdefault(Path(item.filename).name.casefold(), []).append(item.filename)

    def replace(match: re.Match[str]) -> str:
        attrs = _attrs(match.group(1))
        src = _attr(attrs, "src")
        if not src:
            return _placeholder("[图片缺少地址]")

        if _DATA_IMAGE_RE.match(src):
            resolved.append(src[:48] + "…")
            return match.group(0)
        if src.casefold().startswith("data:image/"):
            return _placeholder("[图片格式仅支持 PNG / JPG / WebP / GIF]")

        if src.startswith("//") or "://" in src:
            return _placeholder(f"[远程图片未嵌入：{src}]")

        name = Path(unquote(urlsplit(src).path)).name.casefold()
        if not name:
            return _placeholder(f"[图片地址无效：{src}]")
        if name not in by_name:
            return _placeholder(f"[缺少图片：{src}]")

        candidates = by_name[name]
        matched = next(item for item in images if Path(item.filename).name.casefold() == name)
        if len(candidates) > 1:
            return _placeholder(f"[图片文件名重复：{name}]")

        alt = _attr(attrs, "alt")
        title = _attr(attrs, "title")
        dimensions = ""
        for dimension in ("width", "height"):
            value = _attr(attrs, dimension).strip()
            if re.fullmatch(r"\d{1,4}", value):
                dimensions += f' {dimension}="{value}"'
        title_attr = f' title="{html.escape(title, quote=True)}"' if title else ""
        resolved.append(src)
        return (f'<img src="{_image_data_uri(matched)}" alt="{html.escape(alt, quote=True)}"'
                f'{title_attr}{dimensions}>')

    return _IMG_TAG_RE.sub(replace, markdown_html), by_name, resolved


def _clean_html(body: str) -> str:
    cleaner = bleach.Cleaner(
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        protocols=_ALLOWED_PROTOCOLS,
        strip=True,
    )
    return cleaner.clean(body)


def _strip_fenced_code(markdown_text: str) -> str:
    """去掉 ``` / ~~~ 围栏代码块，避免代码内 '# 注释' 干扰标题回退扫描。"""
    lines: list[str] = []
    in_fence = False
    for line in markdown_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


def _extract_title(markdown_text: str, rendered_html: str = "") -> str:
    """优先取渲染后首个 <h1> 的文本（避免代码块内 '# 注释' 误判），回退扫描围栏外文本。"""
    match = _H1_TAG_RE.search(rendered_html)
    if match:
        text = html.unescape(_TAG_RE.sub("", match.group(1)))
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            return text[:80] or "markdown-converted"
    match = _H1_RE.search(_strip_fenced_code(markdown_text))
    if not match:
        return "markdown-converted"
    title = re.sub(r"[#*_`]", "", match.group(1)).strip()
    return title[:80] or "markdown-converted"


def render_markdown(markdown_text: str, images: list[MarkdownImage] | None = None) -> MarkdownRenderResult:
    """把 Markdown 渲染成安全 HTML，并把本地引用图片转为内嵌资源。

    图片数量 / 大小限额由 routes 层的 _markdown_images 负责校验，这里不再重复。
    """
    markdown_text = markdown_text or ""
    if len(markdown_text.encode("utf-8")) > MAX_MARKDOWN_SIZE:
        raise MarkdownValidationError(f"Markdown 内容超过 {MAX_MARKDOWN_SIZE // 1048576}MB 限制")

    images = images or []
    warnings: list[str] = []
    seen_names: set[str] = set()
    for item in images:
        name = Path(item.filename).name.casefold()
        if name in seen_names:
            warnings.append(f"图片文件名重复：{Path(item.filename).name}，对应引用不会解析")
        seen_names.add(name)
        try:
            with Image.open(io.BytesIO(item.data)) as image:
                image.verify()
        except Exception as exc:
            raise MarkdownValidationError(f"图片 {Path(item.filename).name} 无法解析") from exc

    try:
        raw_html = markdown_lib.markdown(
            markdown_text,
            extensions=["tables", "fenced_code", "sane_lists"],
            output_format="html5",
        )
    except Exception as exc:
        raise MarkdownValidationError("Markdown 解析失败") from exc

    raw_html, names, resolved = _embed_images(raw_html, images)
    remote = [
        html.unescape(value).removeprefix("[远程图片未嵌入：").removesuffix("]")
        for value in re.findall(r"\[远程图片未嵌入：(.+?)\]", raw_html)
    ]
    unresolved = [
        html.unescape(value).removeprefix("[缺少图片：").removesuffix("]")
        for value in re.findall(r"\[缺少图片：(.+?)\]", raw_html)
    ]
    if unresolved:
        warnings.append("部分本地图片引用未找到对应上传文件")
    if remote:
        warnings.append("远程图片不会嵌入，仅显示占位提示")
    if any(len(values) > 1 for values in names.values()):
        warnings.append("上传图片中存在重名文件，请改名后再引用")

    body = _clean_html(raw_html)
    title = _extract_title(markdown_text, body)
    standalone = _standalone_html(body, title)
    return MarkdownRenderResult(
        body=body,
        standalone=standalone,
        title=title,
        warnings=list(dict.fromkeys(warnings)),
        resolved=resolved,
        unresolved=unresolved,
        remote=remote,
    )


def _standalone_html(body: str, title: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light; }}
body {{ max-width: 860px; margin: 0 auto; padding: 48px 24px 72px; color: #1d1d1f;
       font-family: -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
       line-height: 1.72; background: #fff; }}
h1,h2,h3,h4,h5,h6 {{ line-height: 1.28; letter-spacing: -.01em; margin: 1.8em 0 .75em; }}
h1 {{ font-size: 2em; border-bottom: 1px solid #e4e4e7; padding-bottom: .35em; }}
h2 {{ font-size: 1.55em; border-bottom: 1px solid #eeeeee; padding-bottom: .25em; }}
a {{ color: #4f6ef7; text-decoration: none; }} a:hover {{ text-decoration: underline; }}
pre {{ background: #f6f7f9; border: 1px solid #e4e4e7; border-radius: 12px; padding: 15px 17px;
       overflow: auto; font: 13px/1.65 "SF Mono",Menlo,Consolas,monospace; }}
code {{ background: #f2f2f5; border-radius: 5px; padding: .15em .35em;
        font-family: "SF Mono",Menlo,Consolas,monospace; }}
pre code {{ background: transparent; border: 0; padding: 0; }}
blockquote {{ margin: 1em 0; padding: .15em 1em; color: #555; border-left: 4px solid #d8d8de;
              background: #fafafa; border-radius: 0 10px 10px 0; }}
table {{ width: 100%; border-collapse: collapse; margin: 1.3em 0; }}
th,td {{ border: 1px solid #e4e4e7; padding: 8px 11px; text-align: left; }}
th {{ background: #f7f7f9; font-weight: 650; }}
img {{ max-width: 100%; height: auto; border-radius: 10px; }}
hr {{ border: 0; border-top: 1px solid #e4e4e7; margin: 2em 0; }}
.image-warning {{ display: block; margin: .8em 0; padding: 9px 12px; color: #8a5a00;
                  background: #fff5e3; border: 1px solid #f0d9ad; border-radius: 10px; font-size: .92em; }}
</style>
</head>
<body>
{body}
</body>
</html>"""


_PDF_CSS = """
body { font-family: sans-serif; line-height: 1.58; color: #1d1d1f; }
h1,h2,h3,h4,h5,h6 { line-height: 1.25; margin: .8em 0 .35em; }
h1 { font-size: 21pt; } h2 { font-size: 17pt; } h3 { font-size: 14.5pt; }
h4,h5,h6 { font-size: 12.5pt; }
p { margin: .45em 0; } ul,ol { margin: .45em 0 .45em 1.15em; }
pre { background-color: #f6f7f9; white-space: pre-wrap; word-break: break-word;
      font-family: monospace; font-size: 8.6pt; padding: 7pt; }
code { font-family: monospace; font-size: 8.8pt; }
blockquote { color: #444444; padding-left: 8pt; border-left: 2.5pt solid #cccccc; }
table { width: 100%; border: 1px solid #cccccc; }
th,td { border: 1px solid #cccccc; padding: 4pt; text-align: left; }
th { background-color: #f4f4f6; font-weight: bold; }
img { max-width: 100%; height: auto; }
.image-warning { color: #8a5a00; font-size: 9pt; }
"""


_MAX_PDF_PAGES = 2000  # 分页保险：异常内容导致死循环分页时及时止损


def render_markdown_pdf(result: MarkdownRenderResult) -> bytes:
    """把已渲染的 HTML body 生成为 A4 PDF。"""
    story = fitz.Story(html=f"<body>{result.body}</body>", user_css=_PDF_CSS, em=11)
    descriptor, output_name = tempfile.mkstemp(prefix="toolbox-md-", suffix=".pdf")
    os.close(descriptor)
    try:
        # Writer 创建即入 try：构造/写页抛异常时临时文件也能清理
        writer = fitz.DocumentWriter(output_name)
        page_rect = fitz.paper_rect("a4")
        content_rect = page_rect + (42, 46, -42, -52)
        more = True
        pages = 0
        while more:
            device = writer.begin_page(page_rect)
            more, _filled = story.place(content_rect)
            story.draw(device)
            writer.end_page()
            pages += 1
            if pages >= _MAX_PDF_PAGES:
                raise MarkdownValidationError(f"PDF 页数超过 {_MAX_PDF_PAGES} 页上限")
        writer.close()
        with fitz.open(output_name) as document:
            document.subset_fonts()
            return document.tobytes(garbage=4, deflate=True)
    finally:
        os.unlink(output_name)
