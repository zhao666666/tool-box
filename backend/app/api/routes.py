"""工具 API：图片转换、Markdown 渲染、下载和受控外部代理。"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import time
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from ..core.ocr import get_engine
from ..core.pipeline import ConversionPipeline
from ..core.renderers import SUPPORTED_FORMATS, render
from ..core.renderers.html import (
    MAX_FILES,
    MAX_FILE_SIZE,
    MAX_TOTAL_SIZE,
    HtmlRendererUnavailable,
    HtmlValidationError,
    inject_editor_runtime,
    render_html,
    save_html_files,
)
from ..core.renderers.markdown import (
    MAX_IMAGES,
    MAX_IMAGE_SIZE,
    MAX_TOTAL_IMAGE_SIZE,
    MarkdownImage,
    MarkdownValidationError,
    render_markdown,
    render_markdown_pdf,
)
from ..schemas import (
    ConvertResponse,
    HtmlConvertResponse,
    HtmlPreviewResponse,
    MarkdownConvertResponse,
    MarkdownRenderResponse,
    PagePreview,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "jobs"

_ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
_MAX_IMAGES = 20
_MAX_SIZE = 30 * 1024 * 1024  # 单图 30MB

_safe_name = re.compile(r"[^\w.\-]+")


def _sanitize(name: str, fallback: str) -> str:
    name = _safe_name.sub("_", Path(name).name).strip("._") or fallback
    return name[:80]


_PREVIEW_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "media-src 'self' data: blob:; "
        "connect-src 'none'; form-action 'none'; frame-src 'none'; "
        "object-src 'none'; base-uri 'self'; worker-src 'none'; frame-ancestors 'self'"
    ),
}
_PREVIEW_PATCH_SUFFIXES = {".html", ".htm", ".css", ".js", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
# 替换图片功能写入的新资源；仅这些扩展名允许在 toolbox-assets/ 目录下新建
_ASSET_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_ASSET_DIR_NAME = "toolbox-assets"


def _read_html_uploads(files: list[UploadFile], paths: list[str]) -> list[tuple[str, bytes]]:
    if len(paths) != len(files):
        raise HTTPException(400, "files 与 paths 数量必须一致")
    if not files:
        raise HTTPException(400, "请至少上传一个 HTML 文件")
    uploads: list[tuple[str, bytes]] = []
    for upload, path in zip(files, paths):
        data = upload.file.read(MAX_FILE_SIZE + 1)
        if len(data) > MAX_FILE_SIZE:
            raise HTTPException(400, f"文件 {path or upload.filename} 超过 {MAX_FILE_SIZE // 1048576}MB 限制")
        uploads.append((path or upload.filename or "", data))
    return uploads


def _preview_file(job_id: str, relative_path: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(400, "无效的任务 ID")
    source_dir = DATA_DIR / job_id / "source"
    if not source_dir.is_dir():
        raise HTTPException(404, "预览任务不存在")
    normalized_path = relative_path.replace(chr(92), "/")
    posix = PurePosixPath(normalized_path)
    if not relative_path.strip() or posix.is_absolute() or re.match(r"^[A-Za-z]:", normalized_path) or ".." in posix.parts:
        raise HTTPException(400, "非法文件路径")
    candidate = (source_dir.joinpath(*posix.parts)).resolve()
    try:
        candidate.relative_to(source_dir.resolve())
    except ValueError as exc:
        raise HTTPException(400, "非法文件路径") from exc
    return candidate


def _write_meta(workdir: Path, filename: str) -> None:
    """把下载用的友好文件名写入任务目录，download 端点读取。"""
    try:
        (workdir / "meta.json").write_text(
            json.dumps({"filename": filename}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("meta.json 写入失败：%s", workdir, exc_info=True)


def _preview_response(path: Path, editor: bool = False) -> Response:
    if not path.is_file():
        raise HTTPException(404, "文件不存在")
    content = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix in {".html", ".htm"}:
        content_type = "text/html; charset=utf-8"
        if editor:
            content = inject_editor_runtime(content.decode("utf-8", errors="replace")).encode("utf-8")
    elif suffix == ".css":
        content_type = "text/css; charset=utf-8"
    elif suffix == ".js":
        content_type = "text/javascript; charset=utf-8"
    else:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return Response(content, media_type=content_type, headers=_PREVIEW_HEADERS)


@router.post("/convert", response_model=ConvertResponse)
def convert(files: list[UploadFile] = File(...), format: str = Form("docx")) -> ConvertResponse:
    format = format.lower()
    if format not in SUPPORTED_FORMATS:
        raise HTTPException(400, f"不支持的格式 {format}，可选：{', '.join(SUPPORTED_FORMATS)}")
    if len(files) > _MAX_IMAGES:
        raise HTTPException(400, f"图片数量不能超过 {_MAX_IMAGES} 张")
    if not files:
        raise HTTPException(400, "请至少上传一张图片")

    job_id = uuid.uuid4().hex[:12]
    workdir = DATA_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)

    saved: list[str] = []
    base_name = "conversion"
    for i, upload in enumerate(files):
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in _ALLOWED_SUFFIXES:
            raise HTTPException(400, f"不支持的图片格式：{upload.filename}（支持 png/jpg/jpeg/webp/bmp/tiff）")
        data = upload.file.read(_MAX_SIZE + 1)
        if len(data) > _MAX_SIZE:
            raise HTTPException(400, f"图片 {upload.filename} 超过 {_MAX_SIZE // 1048576}MB 限制")
        if not data:
            raise HTTPException(400, f"图片 {upload.filename} 为空文件")
        if i == 0:
            base_name = _sanitize(Path(upload.filename or "conversion").stem, "conversion") or "conversion"
        path = workdir / f"src_{i:02d}{suffix}"
        path.write_bytes(data)
        saved.append(str(path))

    try:
        pipeline = ConversionPipeline(get_engine())
        result = pipeline.process_images(saved, workdir)
        output = render(result, format)
    except NotImplementedError as exc:
        raise HTTPException(501, str(exc)) from exc
    except Exception as exc:
        logger.exception("转换失败")
        raise HTTPException(500, f"转换失败：{exc}") from exc

    output_path = workdir / f"output.{format}"
    output_path.write_bytes(output)
    _write_meta(workdir, f"{base_name}_converted.{format}")

    return ConvertResponse(
        job_id=job_id,
        format=format,
        filename=f"{base_name}_converted.{format}",
        download_url=f"/api/download/{job_id}",
        pages=[PagePreview(index=i, kind=p.kind, text=p.preview_text()[:2000])
               for i, p in enumerate(result.pages)],
    )


# ---------- HTML → PDF / PNG：只允许上传包内资源 ----------
@router.post("/html/convert", response_model=HtmlConvertResponse)
def convert_html(
    files: list[UploadFile] = File(...),
    paths: list[str] = Form(default_factory=list),
    format: str = Form("pdf"),
) -> HtmlConvertResponse:
    format = format.lower()
    if format not in {"pdf", "png", "long_png"}:
        raise HTTPException(400, "不支持的输出格式，可选：pdf、png、long_png")
    uploads = _read_html_uploads(files, paths)

    job_id = uuid.uuid4().hex[:12]
    workdir = DATA_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        html_files = save_html_files(uploads, workdir)
        stem = _sanitize(html_files.entry.stem, "document")
        result = render_html(html_files, format, stem)
    except HtmlValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    except HtmlRendererUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        logger.exception("HTML 转换失败")
        raise HTTPException(500, f"HTML 转换失败：{exc}") from exc

    output_path = workdir / f"output.{result.extension}"
    output_path.write_bytes(result.data)
    suffix = "_pages" if format == "png" and result.extension == "zip" else ""
    _write_meta(workdir, f"{stem}{suffix}.{result.extension}")
    return HtmlConvertResponse(
        job_id=job_id,
        format=format,
        filename=f"{stem}{suffix}.{result.extension}",
        download_url=f"/api/download/{job_id}",
        page_count=result.page_count,
        warnings=list(result.warnings),
    )


@router.post("/html/preview", response_model=HtmlPreviewResponse)
def create_html_preview(
    files: list[UploadFile] = File(...),
    paths: list[str] = Form(default_factory=list),
) -> HtmlPreviewResponse:
    uploads = _read_html_uploads(files, paths)
    job_id = uuid.uuid4().hex[:12]
    workdir = DATA_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        html_files = save_html_files(uploads, workdir)
        editable = sorted(
            path.relative_to(html_files.source_dir).as_posix()
            for path in html_files.source_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in {".css", ".js"}
        )
    except HtmlValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return HtmlPreviewResponse(job_id=job_id, entry=html_files.entry.as_posix(), editable_files=editable)


@router.patch("/html/preview/{job_id}")
def update_html_preview_file(
    job_id: str,
    path: str = Form(...),
    file: UploadFile = File(...),
) -> dict:
    target = _preview_file(job_id, path)
    root = (DATA_DIR / job_id / "source").resolve()
    rel = target.relative_to(root)
    if target.suffix.lower() not in _PREVIEW_PATCH_SUFFIXES:
        raise HTTPException(400, "预览会话仅支持更新 HTML / CSS / JS / 图片文件")
    # 已有文件只允许覆写；新建仅限入口旁 toolbox-assets/ 下的图片（替换图片功能）
    new_asset = (len(rel.parts) >= 2 and rel.parts[-2] == _ASSET_DIR_NAME
                 and target.suffix.lower() in _ASSET_IMAGE_SUFFIXES)
    if not target.is_file() and not new_asset:
        raise HTTPException(404, "预览文件不存在")
    data = file.file.read(MAX_FILE_SIZE + 1)
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(400, f"文件 {path} 超过 {MAX_FILE_SIZE // 1048576}MB 限制")
    files = [item for item in root.rglob("*") if item.is_file() and item != target]
    if len(files) + 1 > MAX_FILES or sum(item.stat().st_size for item in files) + len(data) > MAX_TOTAL_SIZE:
        raise HTTPException(400, f"更新后超出 {MAX_FILES} 个文件或 {MAX_TOTAL_SIZE // 1048576}MB 总大小限制")
    if new_asset:
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"ok": True, "path": target.relative_to(root).as_posix()}


@router.get("/html/preview/{job_id}/{file_path:path}")
def get_html_preview_file(file_path: str, job_id: str, editor: bool = False) -> Response:
    return _preview_response(_preview_file(job_id, file_path), editor=editor)


@router.get("/download/{job_id}")
def download(job_id: str) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(400, "无效的任务 ID")
    workdir = DATA_DIR / job_id
    outputs = sorted(workdir.glob("output.*")) if workdir.is_dir() else []
    if not outputs:
        raise HTTPException(404, "任务不存在或已过期")
    output = outputs[0]
    # 转换时记录在 meta.json 里的友好文件名优先，缺省回退 output.ext
    filename = f"{output.stem}{output.suffix}"
    meta_path = workdir / "meta.json"
    if meta_path.is_file():
        try:
            recorded = str(json.loads(meta_path.read_text(encoding="utf-8")).get("filename") or "")
        except (OSError, ValueError):
            recorded = ""
        filename = _sanitize(recorded, filename) or filename
    return FileResponse(output, filename=filename)


# ---------- 代理公共助手：缓存淘汰 + httpx GET ----------
def _evict_half(cache: dict, limit: int) -> None:
    """缓存超过 limit 时按插入序淘汰一半，避免"超限全清"造成缓存雪崩。"""
    if len(cache) > limit:
        for key in list(cache)[:len(cache) // 2]:
            cache.pop(key, None)


async def _fetch_json(url: str, *, params: dict[str, str] | None = None,
                      headers: dict[str, str] | None = None,
                      timeout: float = 8.0) -> object:
    """天气 / 联想 / 标题三个代理共用的 GET：跟随重定向、非 2xx 抛异常、解析 JSON。"""
    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()


async def _resolve_redirect(url: str, *, headers: dict[str, str], timeout: float = 8.0) -> str:
    """跟随重定向返回最终地址（不校验状态码，错误页地址同样可用于提取 ID）。"""
    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True) as client:
        resp = await client.get(url)
        return str(resp.url)


# ---------- 天气代理（专注计时器页）：服务端转发 + 内存缓存 ----------
# 上游 uapis.cn 为免密钥 IP 定位接口；走后端代理避免 CORS，且缓存 30 分钟防止频繁刷新打上游。
# 若上游停服，换 Open-Meteo 等只需改这里，前端不动。
_WEATHER_URL = "https://uapis.cn/api/v1/misc/weather"
_WEATHER_TTL = 30 * 60  # 秒
_WEATHER_CACHE_LIMIT = 128
_weather_cache: dict[str, tuple[float, dict]] = {}  # 按城市分键，避免串城市


@router.get("/weather")
async def weather(city: str | None = None) -> dict:
    key = (city or "").strip()
    now = time.monotonic()
    cached = _weather_cache.get(key)
    if cached and now - cached[0] < _WEATHER_TTL:
        return dict(cached[1])

    params: dict[str, str] = {"lang": "zh"}
    if key:
        params["city"] = key
    try:
        raw = await _fetch_json(_WEATHER_URL, params=params)
    except Exception as exc:
        logger.warning("天气上游请求失败: %s", exc)
        raise HTTPException(502, "天气服务暂不可用") from exc

    if not isinstance(raw, dict) or not raw.get("weather"):
        raise HTTPException(502, "天气服务返回异常")

    data = {
        "city": f"{raw.get('province', '')}{raw.get('district', '')}".strip() or "未知",
        "text": str(raw["weather"]),
        "temp": raw.get("temperature"),
    }
    _evict_half(_weather_cache, _WEATHER_CACHE_LIMIT)
    _weather_cache[key] = (now, data)
    return data


# ---------- Markdown → HTML / PDF（独立工具页）：本地渲染 + 图片内嵌 ----------
def _markdown_images(uploads: list[UploadFile]) -> list[MarkdownImage]:
    if len(uploads) > MAX_IMAGES:
        raise MarkdownValidationError(f"图片数量不能超过 {MAX_IMAGES} 张")
    images: list[MarkdownImage] = []
    total_size = 0
    for upload in uploads:
        data = upload.file.read(MAX_IMAGE_SIZE + 1)
        if len(data) > MAX_IMAGE_SIZE:
            raise MarkdownValidationError(f"图片 {upload.filename} 超过 {MAX_IMAGE_SIZE // 1048576}MB 限制")
        total_size += len(data)
        if total_size > MAX_TOTAL_IMAGE_SIZE:
            raise MarkdownValidationError(f"图片总大小超过 {MAX_TOTAL_IMAGE_SIZE // 1048576}MB 限制")
        images.append(MarkdownImage(filename=upload.filename or "image.png", data=data))
    return images


@router.post("/markdown/render", response_model=MarkdownRenderResponse)
def render_markdown_preview(
    content: str = Form(""),
    images: list[UploadFile] = File(default_factory=list),
) -> MarkdownRenderResponse:
    try:
        result = render_markdown(content, _markdown_images(images))
    except MarkdownValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return MarkdownRenderResponse(
        html=result.body,
        title=result.title,
        warnings=result.warnings,
        resolved=result.resolved,
        unresolved=result.unresolved,
        remote=result.remote,
    )


@router.post("/markdown/convert", response_model=MarkdownConvertResponse)
def convert_markdown(
    content: str = Form(""),
    format: str = Form("html"),
    images: list[UploadFile] = File(default_factory=list),
) -> MarkdownConvertResponse:
    format = format.lower()
    if format not in {"html", "pdf"}:
        raise HTTPException(400, "不支持的输出格式，可选：html、pdf")
    try:
        result = render_markdown(content, _markdown_images(images))
        output = result.standalone.encode("utf-8") if format == "html" else render_markdown_pdf(result)
    except MarkdownValidationError as exc:
        raise HTTPException(400, str(exc)) from exc

    job_id = uuid.uuid4().hex[:12]
    workdir = DATA_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / f"output.{format}").write_bytes(output)
    _write_meta(workdir, f"{_sanitize(result.title, 'markdown')}.{format}")
    return MarkdownConvertResponse(
        job_id=job_id,
        format=format,
        filename=f"{_sanitize(result.title, 'markdown')}.{format}",
        download_url=f"/api/download/{job_id}",
        warnings=result.warnings,
    )


# ---------- 搜索联想（首页搜索框）：代理引擎补全接口，规避浏览器跨域 ----------
_SUGGEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}
_SUGGEST_TTL = 60  # 秒
_SUGGEST_CACHE_LIMIT = 800
_suggest_cache: dict[str, tuple[float, list[str]]] = {}


@router.get("/suggest")
async def suggest(q: str, engine: str = "baidu") -> dict:
    query = q.strip()[:100]
    if not query:
        return {"suggestions": []}

    key = f"{engine}:{query}"
    now = time.monotonic()
    cached = _suggest_cache.get(key)
    if cached and now - cached[0] < _SUGGEST_TTL:
        return {"suggestions": cached[1]}

    if engine == "baidu":
        url = "https://www.baidu.com/sugrec"
        params = {"prod": "pc", "wd": query}
    elif engine == "google":
        url = "https://suggestqueries.google.com/complete/search"
        params = {"client": "firefox", "q": query}
    elif engine == "bing":
        url = "https://api.bing.com/osjson.aspx"
        params = {"query": query}
    elif engine == "ddg":
        url = "https://duckduckgo.com/ac/"
        params = {"q": query, "type": "list"}
    else:
        raise HTTPException(400, "不支持的搜索引擎")

    try:
        raw = await _fetch_json(url, params=params, headers=_SUGGEST_HEADERS, timeout=4.0)
    except Exception as exc:
        logger.warning("搜索联想上游请求失败: %s %s", engine, exc)
        return {"suggestions": []}

    items: list[str] = []
    if engine == "baidu" and isinstance(raw, dict):
        items = [str(item.get("q", item.get("value", ""))).strip()
                 for item in raw.get("g", []) if isinstance(item, dict)]
    elif isinstance(raw, list) and len(raw) >= 2 and isinstance(raw[1], list):
        items = [str(item).strip() for item in raw[1]]
    items = list(dict.fromkeys(item for item in items if item))[:8]

    _evict_half(_suggest_cache, _SUGGEST_CACHE_LIMIT)
    _suggest_cache[key] = (now, items)
    return {"suggestions": items}


# ---------- 音乐链接解析（专注计时器页）：提取类型/ID/标题 ----------
# YouTube 与 B 站的标题接口均有 CORS 限制、b23.tv 短链需跟随重定向，统一放服务端处理。
_YT_ID_RE = re.compile(r"(?:youtube\.com/(?:watch\?\S*v=|embed/|shorts/)|youtu\.be/)([\w-]{6,})")
_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_RE = re.compile(r"[/?]av(\d+)", re.IGNORECASE)
# B 站 open API 拦截默认 httpx UA，需带浏览器标识
_BL_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
}
_META_TTL = 24 * 3600  # 秒
_META_CACHE_LIMIT = 500
_meta_cache: dict[str, tuple[float, dict]] = {}
# 允许解析的域名白名单：urlsplit 取 hostname 精确匹配（含子域），
# 防 userinfo（https://b23.tv@evil.com/）与 # 片段（http://ip/#b23.tv）等子串绕过触发 SSRF
_YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com")
_BILIBILI_HOSTS = ("b23.tv", "bilibili.com", "www.bilibili.com", "m.bilibili.com")


def _matches_host(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


@router.get("/meta")
async def meta(url: str) -> dict:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "请输入 http(s) 链接")
    host = (urlsplit(url).hostname or "").lower()
    if not _matches_host(host, _YOUTUBE_HOSTS + _BILIBILI_HOSTS):
        raise HTTPException(400, "不支持的链接：请提供音频直链、YouTube 或 B 站视频链接")

    now = time.monotonic()
    cached = _meta_cache.get(url)
    if cached:
        if now - cached[0] < _META_TTL:
            return dict(cached[1])
        _meta_cache.pop(url, None)

    # YouTube：提取视频 ID，标题走官方 oembed（失败退回 noembed）
    if _matches_host(host, _YOUTUBE_HOSTS):
        m = _YT_ID_RE.search(url)
        if not m:
            raise HTTPException(400, "无法从链接中解析出 YouTube 视频 ID")
        vid = m.group(1)
        title = ""
        for ep in (f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json",
                   f"https://noembed.com/embed?url=https://www.youtube.com/watch?v={vid}"):
            try:
                raw = await _fetch_json(ep)
                title = str(raw.get("title") or "") if isinstance(raw, dict) else ""
                if title:
                    break
            except Exception:
                continue
        out = {"type": "youtube", "id": vid, "title": title or "YouTube 视频"}

    # B 站：b23.tv 短链先跟随重定向拿到最终地址，再提取 BV 号（或 av 号）；
    # 标题走官方 web API（按 bvid 或 aid 查询均可）
    else:
        final = url
        if _matches_host(host, ("b23.tv",)):
            try:
                final = await _resolve_redirect(url, headers=_BL_HEADERS)
            except Exception as exc:
                raise HTTPException(502, "B 站短链解析失败") from exc
        m = _BV_RE.search(final) or _AV_RE.search(final)
        if not m:
            raise HTTPException(400, "无法从链接中解析出 B 站视频 BV 号")
        is_bv = m.group(0).startswith("BV")
        query = {"bvid": m.group(1)} if is_bv else {"aid": m.group(1)}
        title, bvid = "", m.group(1)
        try:
            raw = await _fetch_json("https://api.bilibili.com/x/web-interface/view",
                                    params=query, headers=_BL_HEADERS)
            if isinstance(raw, dict):
                data = raw.get("data") or {}
                title = str(data.get("title") or "")
                bvid = str(data.get("bvid") or bvid)  # av 号查询归一为 BV 号
        except Exception:
            pass
        out = {"type": "bilibili", "id": bvid, "title": title or "B 站视频"}

    _evict_half(_meta_cache, _META_CACHE_LIMIT)
    _meta_cache[url] = (now, out)
    return out
