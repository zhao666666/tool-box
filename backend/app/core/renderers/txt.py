"""TXT / Markdown 渲染器。"""
from __future__ import annotations

from ..pipeline import DocumentResult


def render_txt(doc: DocumentResult) -> str:
    sections: list[str] = []
    for page in doc.pages:
        sections.extend(p.text for p in page.extra_before)
        if page.kind == "table" and page.table is not None:
            rows = page.table.text_matrix()
            sections.append("\n".join("\t".join(row) for row in rows))
        else:
            sections.append("\n\n".join(p.text for p in page.paragraphs))
        sections.extend(p.text for p in page.extra_after)
    return "\n\n\n".join(s for s in sections if s) + "\n"


def _md_escape(text: str) -> str:
    """转义单元格分隔符；换行转 <br>，否则会把表格行拆散。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>").replace("|", "\\|")


def _md_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    n_cols = max(len(r) for r in rows)
    rows = [r + [""] * (n_cols - len(r)) for r in rows]
    header = "| " + " | ".join(_md_escape(c) for c in rows[0]) + " |"
    sep = "| " + " | ".join("---" for _ in rows[0]) + " |"
    body = "\n".join("| " + " | ".join(_md_escape(c) for c in row) + " |" for row in rows[1:])
    return "\n".join([header, sep, body])


def render_md(doc: DocumentResult) -> str:
    parts: list[str] = []
    for page in doc.pages:
        parts.extend(p.text for p in page.extra_before)
        if page.kind == "table" and page.table is not None:
            parts.append(_md_table(page.table.text_matrix()))
        else:
            for para in page.paragraphs:
                parts.append(f"# {para.text}" if para.is_heading else para.text)
        parts.extend(p.text for p in page.extra_after)
    return "\n\n".join(p for p in parts if p) + "\n"
