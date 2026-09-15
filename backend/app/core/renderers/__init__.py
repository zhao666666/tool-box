"""渲染器统一入口：按目标格式分发。"""
from __future__ import annotations

from ..pipeline import DocumentResult
from .docx import render_docx
from .pdf import render_pdf
from .txt import render_md, render_txt
from .xlsx import render_xlsx

SUPPORTED_FORMATS = ("docx", "pdf", "xlsx", "txt", "md")


def render(doc: DocumentResult, target_format: str) -> bytes:
    """把转换结果渲染为目标格式的文件字节。"""
    renderers = {
        "docx": render_docx,
        "pdf": render_pdf,
        "xlsx": render_xlsx,
        "txt": lambda d: render_txt(d).encode("utf-8"),
        "md": lambda d: render_md(d).encode("utf-8"),
    }
    if target_format not in renderers:
        raise ValueError(f"不支持的格式: {target_format}，可选: {', '.join(SUPPORTED_FORMATS)}")
    return renderers[target_format](doc)
