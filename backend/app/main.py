"""FastAPI 入口：API 路由 + 前端静态页。"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI
from fastapi import Request
from fastapi.exception_handlers import http_exception_handler as _default_http_exception_handler
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api.routes import DATA_DIR, router
from .core.cleanup import cleanup_jobs

logger = logging.getLogger(__name__)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

_CLEANUP_INTERVAL_SECONDS = 6 * 3600  # 每 6 小时后台清一次


def _retention_days() -> float:
    """任务保留期，环境变量 DATA_RETENTION_DAYS 可调（默认 7 天）。"""
    try:
        return max(float(os.getenv("DATA_RETENTION_DAYS", "7")), 0.0)
    except ValueError:
        return 7.0


async def _periodic_cleanup() -> None:
    while True:
        await asyncio.sleep(_CLEANUP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(cleanup_jobs, DATA_DIR, _retention_days())
        except Exception:
            logger.warning("后台任务目录清理失败", exc_info=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # 启动清一次超龄任务目录，之后交给后台协程周期清理
    await asyncio.to_thread(cleanup_jobs, DATA_DIR, _retention_days())
    task = asyncio.create_task(_periodic_cleanup())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(
    title="ToolBox",
    description="本地自部署工具箱：图片转文档、JSON、开发工具、Markdown、专注计时器与网页阅读器",
    lifespan=lifespan,
)

app.include_router(router)

# Starlette 对 multipart 表单字段默认限制 1MB，超限时在进入路由前抛英文 400；
# 统一翻译为中文提示（仅针对该错误文案，其余 HTTPException 保持 FastAPI 默认行为）。
_MULTIPART_LIMIT_RE = re.compile(r"^(?:Field|Part) exceeded maximum size of \d+KB\.$")


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    detail = exc.detail
    if exc.status_code == 400 and isinstance(detail, str) and _MULTIPART_LIMIT_RE.match(detail.strip()):
        message = (
            "Markdown 内容超过 1MB 限制"
            if request.url.path.startswith("/api/markdown/")
            else "提交的内容超过 1MB 限制"
        )
        return JSONResponse({"detail": message}, status_code=400, headers=getattr(exc, "headers", None))
    return await _default_http_exception_handler(request, exc)


_STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC), name="static")


_NO_CACHE = {"Cache-Control": "no-cache"}


@app.middleware("http")
async def no_cache_static(request, call_next):
    """静态资源同样禁用启发式缓存：否则 CSS/JS 更新后浏览器继续用旧缓存，页面"改了没反应"。"""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def home() -> FileResponse:
    return FileResponse(_STATIC / "home.html", headers=_NO_CACHE)


@app.get("/document")
def document_tool() -> FileResponse:
    return FileResponse(_STATIC / "document.html", headers=_NO_CACHE)


@app.get("/convert")
def convert_redirect(request: Request) -> RedirectResponse:
    query = request.url.query
    target = "/document" + (f"?{query}" if query else "")
    return RedirectResponse(target, status_code=307)


@app.get("/json")
def json_tool() -> FileResponse:
    return FileResponse(_STATIC / "json.html", headers=_NO_CACHE)


@app.get("/devtools")
def devtools() -> FileResponse:
    return FileResponse(_STATIC / "devtools.html", headers=_NO_CACHE)


@app.get("/markdown")
def markdown_redirect(request: Request) -> RedirectResponse:
    # 已带 tool= 参数时不再叠加，避免重复参数
    pairs = parse_qsl(request.url.query, keep_blank_values=True)
    if not any(key == "tool" for key, _ in pairs):
        pairs.append(("tool", "markdown"))
    target = "/document" + (f"?{urlencode(pairs)}" if pairs else "")
    return RedirectResponse(target, status_code=307)


@app.get("/timer")
def timer_tool() -> FileResponse:
    return FileResponse(_STATIC / "timer.html", headers=_NO_CACHE)


@app.get("/reader")
def reader_tool() -> FileResponse:
    return FileResponse(_STATIC / "reader.html", headers=_NO_CACHE)
