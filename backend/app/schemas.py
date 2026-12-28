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


class MarkdownRenderResponse(BaseModel):
    html: str
    title: str
    warnings: list[str]
    resolved: list[str]
    unresolved: list[str]
    remote: list[str]


class MarkdownConvertResponse(BaseModel):
    job_id: str
    format: str
    filename: str
    download_url: str
    warnings: list[str]


class HtmlConvertResponse(BaseModel):
    job_id: str
    format: str
    filename: str
    download_url: str
    page_count: int
    warnings: list[str]


class HtmlPreviewResponse(BaseModel):
    job_id: str
    entry: str
    editable_files: list[str]


class ReaderFetchRequest(BaseModel):
    url: str
    use_browser: bool = False


class ReaderFetchResponse(BaseModel):
    url: str
    title: str
    paragraphs: list[str]
    prev_url: str | None = None
    next_url: str | None = None
    toc_url: str | None = None
    site_name: str = ""
    used_browser: bool = False
