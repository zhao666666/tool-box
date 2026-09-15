"""转换 API：上传图片 → OCR → 渲染目标格式 → 返回预览与下载链接。"""
from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..core.ocr import get_engine
from ..core.pipeline import ConversionPipeline
from ..core.renderers import SUPPORTED_FORMATS, render
from ..schemas import ConvertResponse, PagePreview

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


@router.post("/convert", response_model=ConvertResponse)
def convert(files: list[UploadFile] = File(...), format: str = Form("docx")) -> ConvertResponse:
    format = format.lower()
    if format not in SUPPORTED_FORMATS:
        raise HTTPException(400, f"不支持的格式 {format}，可选：{', '.join(SUPPORTED_FORMATS)}")
    files = files[:_MAX_IMAGES]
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
        data = upload.file.read()
        if len(data) > _MAX_SIZE:
            raise HTTPException(400, f"图片 {upload.filename} 超过 30MB 限制")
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

    return ConvertResponse(
        job_id=job_id,
        format=format,
        filename=f"{base_name}_converted.{format}",
        download_url=f"/api/download/{job_id}",
        pages=[PagePreview(index=i, kind=p.kind, text=p.preview_text()[:2000])
               for i, p in enumerate(result.pages)],
    )


@router.get("/download/{job_id}")
def download(job_id: str) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(400, "无效的任务 ID")
    workdir = DATA_DIR / job_id
    outputs = sorted(workdir.glob("output.*")) if workdir.is_dir() else []
    if not outputs:
        raise HTTPException(404, "任务不存在或已过期")
    output = outputs[0]
    return FileResponse(output, filename=f"{output.stem}{output.suffix}")
