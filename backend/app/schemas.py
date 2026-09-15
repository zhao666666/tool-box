"""API 请求/响应模型。"""
from __future__ import annotations

from pydantic import BaseModel


class PagePreview(BaseModel):
    index: int
    kind: str  # "text" | "table"
    text: str


class ConvertResponse(BaseModel):
    job_id: str
    format: str
    filename: str
    download_url: str
    pages: list[PagePreview]


class ErrorResponse(BaseModel):
    detail: str
