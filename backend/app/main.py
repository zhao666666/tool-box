"""FastAPI 入口：API 路由 + 前端静态页。"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="图片转文档", description="上传图片，OCR 识别后转换为 Word / Excel / 可搜索 PDF 等格式")

app.include_router(router)

_STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC), name="static")


_NO_CACHE = {"Cache-Control": "no-cache"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(_STATIC / "index.html", headers=_NO_CACHE)


@app.get("/json")
def json_tool() -> FileResponse:
    return FileResponse(_STATIC / "json.html", headers=_NO_CACHE)
