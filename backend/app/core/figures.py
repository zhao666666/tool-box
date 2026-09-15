"""提取图片中的图形区域（logo、印章等非文字内容），嵌入转换结果。

原理：把 OCR 文本框和表格区域从墨迹掩码中扣除，剩下的连通域里
筛出"大且像图形"的区域（彩色如红章/蓝徽标，或高密度实心图形），
裁剪保存为 PNG 供渲染器嵌入。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class PageImage:
    """图片中提取出的图形区域（logo、印章等）。"""

    path: str
    y_center: float
    width: int
    height: int


def _is_graphic(region: np.ndarray) -> bool:
    """区域是否像图形：彩色像素占比高（logo/印章通常带色）或墨迹密度高。"""
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    colored = float(((hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 40)).mean())
    if colored >= 0.05:
        return True
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    return float((gray < 128).mean()) >= 0.18


def _merge_nearby(boxes: list[tuple[int, int, int, int, int]],
                  gap: int = 25) -> list[tuple[int, int, int, int, int]]:
    """合并间距很近的区域（logo 常由圆环、内部图案等多个部件组成）。"""
    merged = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        out: list[list[int]] = []
        for box in merged:
            hit = None
            for other in out:
                if not (box[0] - gap > other[2] or box[2] + gap < other[0]
                        or box[1] - gap > other[3] or box[3] + gap < other[1]):
                    hit = other
                    break
            if hit is None:
                out.append(box)
            else:
                hit[0] = min(hit[0], box[0])
                hit[1] = min(hit[1], box[1])
                hit[2] = max(hit[2], box[2])
                hit[3] = max(hit[3], box[3])
                hit[4] += box[4]
                changed = True
        merged = out
    return [tuple(b) for b in merged]  # type: ignore[return-value]


def extract_figures(image: np.ndarray,
                    text_boxes: list[tuple[float, float, float, float]],
                    exclude_boxes: list[tuple[int, int, int, int]],
                    out_dir: Path,
                    prefix: str = "fig",
                    max_figures: int = 4) -> list[PageImage]:
    """提取图形区域，返回按出现顺序排列的 PageImage 列表。

    text_boxes / exclude_boxes 均为 (x0, y0, x1, y1)，其中内容会被从
    墨迹掩码中扣除（OCR 文本框、表格区域）。
    """
    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ink = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 10)

    for x0, y0, x1, y1 in [*text_boxes, *exclude_boxes]:
        ink[max(0, int(y0) - 6):int(y1) + 6, max(0, int(x0) - 6):int(x1) + 6] = 0
    # 闭运算桥接 logo 内部被扣除文字后留下的缝隙
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    candidates: list[tuple[int, int, int, int, int]] = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 3000 or area > 0.4 * h * w:
            continue
        if bw < 60 or bh < 60:
            continue
        if not _is_graphic(image[y:y + bh, x:x + bw]):
            continue
        candidates.append((int(x), int(y), int(x + bw), int(y + bh), int(area)))

    if not candidates:
        return []
    regions = _merge_nearby(candidates)
    regions.sort(key=lambda b: b[4], reverse=True)
    regions = regions[:max_figures]
    regions.sort(key=lambda b: b[1])  # 按出现位置从上到下

    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[PageImage] = []
    for k, (x0, y0, x1, y1, _area) in enumerate(regions):
        pad = 8
        crop = image[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
        if crop.size == 0:
            continue
        crop = _enhance(crop)
        path = str(out_dir / f"{prefix}_{k}.png")
        if not cv2.imwrite(path, crop):
            logger.warning("图形区域保存失败: %s", path)
            continue
        results.append(PageImage(path=path, y_center=(y0 + y1) / 2,
                                 width=x1 - x0, height=y1 - y0))
    return results


def _enhance(crop: np.ndarray) -> np.ndarray:
    """2 倍 Lanczos 放大 + 锐化：嵌入 Word/Excel 时在高分屏上不发糊。"""
    if max(crop.shape[:2]) < 1200:
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(crop, (0, 0), 2.0)
    return cv2.addWeighted(crop, 1.6, blur, -0.6, 0)
