"""表格检测与提取：定位表格区域 → 检测横竖线 → 网格重建 → 逐单元格 OCR。

适用有框线表格（票据、表格截图的主流形态）。无框线表格由 v2 的
视觉大模型引擎兜底。

关键设计：
- 先用线掩码的最大连通域定位表格 bbox，再在 bbox 内做投影，避免
  表格只占图片一小部分时竖线/横线达不到全图投影阈值；
- 合并单元格通过检查网格内部边界上是否真实存在线段来识别（基于
  原始二值图而非形态学掩码，淡线不会被误判为缺失），且合并区域
  必须是完整矩形；
- 单元格识别优先用 rec-only（跳过检测模型，置信度高时结果明显更
  好，尤其符号单元格 ★），低置信度再回退完整检测+识别管线。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np

from .ocr.base import OcrEngine

logger = logging.getLogger(__name__)


@dataclass
class TableCell:
    row: int
    col: int
    rowspan: int = 1
    colspan: int = 1
    text: str = ""


@dataclass
class TableGrid:
    n_rows: int
    n_cols: int
    cells: list[TableCell] = field(default_factory=list)
    col_widths: list[int] = field(default_factory=list)  # 各列像素宽（渲染器按比例分配列宽）
    row_heights: list[int] = field(default_factory=list)
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)  # 表格在图中的 (x0, y0, x1, y1)

    def text_matrix(self) -> list[list[str]]:
        """展开为 n_rows × n_cols 的文本矩阵（合并单元格左上角有值）。"""
        matrix = [[""] * self.n_cols for _ in range(self.n_rows)]
        for cell in self.cells:
            matrix[cell.row][cell.col] = cell.text
        return matrix


def _cluster_positions(values: np.ndarray, tol: int = 5) -> list[int]:
    """把相邻（间隔 <= tol）的投影行聚类为一条线，返回聚类中心。"""
    positions: list[int] = []
    group: list[int] = []
    for v in values:
        if group and v - group[-1] > tol:
            positions.append(int(round(np.mean(group))))
            group = []
        group.append(int(v))
    if group:
        positions.append(int(round(np.mean(group))))
    return positions


def _project_positions(mask: np.ndarray, axis: str, min_frac: float = 0.5) -> list[int]:
    """把线掩码投影到坐标轴，找出线所在位置。axis='row' 找横线的 y。"""
    proj_axis = 1 if axis == "row" else 0
    proj = mask.sum(axis=proj_axis)
    length = mask.shape[1] if axis == "row" else mask.shape[0]
    threshold = min_frac * length * 255
    return _cluster_positions(np.where(proj > threshold)[0])


def _edge_coverage_v(binary: np.ndarray, x: int, y0: int, y1: int) -> float:
    """竖直边界 (x, y0..y1) 上线段覆盖率：逐行检查 ±tol 带内是否有墨迹。"""
    if y1 - y0 < 4:
        return 1.0  # 太短的边界不作为合并依据
    band = binary[y0:y1, max(0, x - 4):x + 5]
    covered = (band.max(axis=1) > 0).mean() if band.size else 0.0
    return float(covered)


def _edge_coverage_h(binary: np.ndarray, y: int, x0: int, x1: int) -> float:
    """水平边界 (y, x0..x1) 上线段覆盖率。"""
    if x1 - x0 < 4:
        return 1.0
    band = binary[max(0, y - 4):y + 5, x0:x1]
    covered = (band.max(axis=0) > 0).mean() if band.size else 0.0
    return float(covered)


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _binarize(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # 自适应阈值的 C 为减项：thresh = 局部均值 - C，取正 C 使纯白背景可靠地落在阈值之上
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 10)


def _line_masks(binary: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """用形态学从二值图提取横线掩码与竖线掩码（仅用于定位网格线）。"""
    h, w = binary.shape
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 25), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 25)))
    horizontal = cv2.dilate(cv2.erode(binary, h_kernel), h_kernel)
    vertical = cv2.dilate(cv2.erode(binary, v_kernel), v_kernel)
    return horizontal, vertical


def _grid_bbox(h_mask: np.ndarray, v_mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """取线掩码的最大连通区域外接框，即表格所在区域。"""
    edges = cv2.bitwise_or(h_mask, v_mask)
    if cv2.countNonZero(edges) < 200:
        return None
    # 轻度膨胀桥接断线，让表格网格连成一个连通域
    edges_d = cv2.dilate(edges, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(edges_d, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    best: tuple[int, int, int, int] | None = None
    best_px = 0
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        line_px = cv2.countNonZero(edges[y:y + h, x:x + w])
        if line_px > best_px:
            best_px, best = line_px, (x, y, x + w, y + h)
    if best is None or best_px < 0.4 * cv2.countNonZero(edges):
        return None
    x0, y0, x1, y1 = best
    if (x1 - x0) < 120 or (y1 - y0) < 60:  # 太小不是有意义的表格
        return None
    return best


def detect_grid_lines(image: np.ndarray) -> tuple[list[int], list[int]] | None:
    """检测表格线，返回 (横线 y 列表, 竖线 x 列表)，非表格返回 None。"""
    binary = _binarize(image)
    h_mask, v_mask = _line_masks(binary)
    bbox = _grid_bbox(h_mask, v_mask)
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    # 在表格 bbox 内投影，阈值相对 bbox 尺寸
    h_ys = [y + y0 for y in _project_positions(h_mask[y0:y1, x0:x1], "row")]
    v_xs = [x + x0 for x in _project_positions(v_mask[y0:y1, x0:x1], "col")]
    # 至少 2 行 2 列（含表头）才有意义，即 3 条横线 + 3 条竖线
    if len(h_ys) < 3 or len(v_xs) < 3:
        return None
    return h_ys, v_xs


# 边界覆盖率低于该值才视为缺失线段（保守取值，宁可漏合并也不错合并）
_MERGE_COVERAGE_THRESHOLD = 0.4
# rec-only 的置信度门槛：高置信直接采用，中置信作兜底，低置信丢弃
_REC_HIGH = 0.85
_REC_FALLBACK = 0.65


def _is_symbol_char(ch: str) -> bool:
    """是否为符号字符（非字母数字、非中日韩表意文字）。"""
    if ch.isalnum():
        return False
    return not ("\u4e00" <= ch <= "\u9fff")


_GLYPH_SIZE = 48


def _cell_glyph_mask(crop: np.ndarray) -> np.ndarray | None:
    """提取单元格中最大墨迹连通域，保持纵横比归一化为固定大小的掩码。"""
    binary = _binarize(crop)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    if n <= 1:
        return None
    areas = stats[1:, cv2.CC_STAT_AREA]
    x, y, w, h, area = stats[1 + int(np.argmax(areas))]
    if area < 24 or w < 4 or h < 4:  # 太小是噪声
        return None
    glyph = binary[y:y + h, x:x + w]
    # 先等比放大并居中放到正方形画布，避免纵横比被破坏（细线被拉成色块）
    side = max(w, h)
    square = np.zeros((side, side), dtype=glyph.dtype)
    ox, oy = (side - w) // 2, (side - h) // 2
    square[oy:oy + h, ox:ox + w] = glyph
    square = cv2.resize(square, (_GLYPH_SIZE, _GLYPH_SIZE), interpolation=cv2.INTER_NEAREST)
    return (square > 0).astype(np.uint8)


def _normalize_symbol_cells(cells: list[TableCell], crops: dict[tuple[int, int], np.ndarray]) -> None:
    """符号单元格归一化（针对 ★ 逐月检查类符号网格表）。

    两步：
    1. 文本归一：同一符号常被误读成变体（"★黃"、"人★"、"★ 1"），
       统计全表出现最多的符号字符，把包含该符号且其余字符很少的
       文本统一归一为该符号；
    2. 形状归一：不含该符号的短文本/空文本格（"人"、"1"、"八"），
       用已确认符号格的墨迹形状做模板比对，形状足够相似则归一。
       文本含 >=4 个非符号字符时不处理，避免破坏真实内容。
    """
    from collections import Counter
    counter: Counter[str] = Counter()
    for cell in cells:
        for ch in cell.text:
            if _is_symbol_char(ch):
                counter[ch] += 1
    if not counter:
        return
    symbol, count = counter.most_common(1)[0]
    if count < 5:  # 样本太少，归一化不可靠
        return

    for cell in cells:
        text = cell.text.strip()
        rest = text.replace(symbol, "").strip()
        if symbol in text and len(rest) <= 3:
            cell.text = symbol

    # 形状模板：取纯符号格的墨迹掩码求平均
    templates = [m for cell in cells if cell.text == symbol
                 for m in [_cell_glyph_mask(crops.get((cell.row, cell.col)))]
                 if m is not None]
    if len(templates) < 8:
        return
    template = (np.mean(templates, axis=0) > 0.45).astype(np.uint8)
    for cell in cells:
        text = cell.text.strip()
        if text == symbol or len(text) > 3:
            continue
        mask = _cell_glyph_mask(crops.get((cell.row, cell.col)))
        if mask is None:
            continue
        inter = np.logical_and(mask, template).sum()
        union = np.logical_or(mask, template).sum()
        if union and inter / union > 0.5:
            cell.text = symbol


def extract_table(image: np.ndarray, engine: OcrEngine) -> TableGrid | None:
    """从图像中提取表格。检测不到表格线时返回 None。"""
    grid = detect_grid_lines(image)
    if grid is None:
        return None
    h_ys, v_xs = grid
    n_rows, n_cols = len(h_ys) - 1, len(v_xs) - 1
    if n_rows < 2 or n_cols < 2 or n_rows * n_cols > 5000:
        return None
    binary = _binarize(image)

    uf = _UnionFind(n_rows * n_cols)

    def idx(r: int, c: int) -> int:
        return r * n_cols + c

    # 垂直合并：某列内部横边界（y=h_ys[r]，x 跨列 c）无线段 → 上下两格连通
    for r in range(1, n_rows):
        for c in range(n_cols):
            x0, x1 = v_xs[c], v_xs[c + 1]
            if _edge_coverage_h(binary, h_ys[r], x0 + 3, x1 - 3) < _MERGE_COVERAGE_THRESHOLD:
                uf.union(idx(r - 1, c), idx(r, c))
    # 水平合并：某行内部竖边界（x=v_xs[c]，y 跨行 r）无线段 → 左右两格连通
    for c in range(1, n_cols):
        for r in range(n_rows):
            y0, y1 = h_ys[r], h_ys[r + 1]
            if _edge_coverage_v(binary, v_xs[c], y0 + 3, y1 - 3) < _MERGE_COVERAGE_THRESHOLD:
                uf.union(idx(r, c - 1), idx(r, c))

    # 按根分组 → 合并区域；要求区域是完整矩形，否则拆为独立单元格
    groups: dict[int, list[tuple[int, int]]] = {}
    for r in range(n_rows):
        for c in range(n_cols):
            groups.setdefault(uf.find(idx(r, c)), []).append((r, c))

    regions: list[tuple[int, int, int, int]] = []  # (row, col, rowspan, colspan)
    for members in groups.values():
        rows = [m[0] for m in members]
        cols = [m[1] for m in members]
        r0, r1 = min(rows), max(rows)
        c0, c1 = min(cols), max(cols)
        if len(members) == (r1 - r0 + 1) * (c1 - c0 + 1):
            regions.append((r0, c0, r1 - r0 + 1, c1 - c0 + 1))
        else:
            # L 形等非矩形分组：合并判定不可靠，退化为独立单元格
            regions.extend((r, c, 1, 1) for r, c in members)

    cells: list[TableCell] = []
    crops: dict[tuple[int, int], np.ndarray] = {}
    for r0, c0, rowspan, colspan in regions:
        x0, x1 = v_xs[c0], v_xs[c0 + colspan]
        y0, y1 = h_ys[r0], h_ys[r0 + rowspan]
        pad = 4
        crop = image[y0 + pad:y1 - pad, x0 + pad:x1 - pad]
        text = _recognize_region(engine, crop)
        crops[(r0, c0)] = crop
        cells.append(TableCell(row=r0, col=c0, rowspan=rowspan, colspan=colspan, text=text))

    cells.sort(key=lambda c: (c.row, c.col))
    total_chars = sum(len(c.text) for c in cells)
    if total_chars < 3:
        logger.info("检测到表格线但几乎无内容，按普通文本处理")
        return None
    _normalize_symbol_cells(cells, crops)
    col_widths = [v_xs[i + 1] - v_xs[i] for i in range(n_cols)]
    row_heights = [h_ys[i + 1] - h_ys[i] for i in range(n_rows)]
    bbox = (v_xs[0], h_ys[0], v_xs[-1], h_ys[-1])
    return TableGrid(n_rows=n_rows, n_cols=n_cols, cells=cells,
                     col_widths=col_widths, row_heights=row_heights, bbox=bbox)


def _iou(a, b) -> float:
    """两个 TextBlock 的交并比。"""
    ix0, iy0 = max(a.x0, b.x0), max(a.y0, b.y0)
    ix1, iy1 = min(a.x1, b.x1), min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.0


def _ink_ratio(crop: np.ndarray) -> float:
    """单元格内墨迹占比，用于跳过空白格，避免对噪声幻识别。"""
    binary = _binarize(crop)
    return np.count_nonzero(binary) / binary.size


_EDGE_ARTIFACTS = "」『』「｜|_－-"


def _strip_edge_artifacts(text: str) -> str:
    """去掉识别结果首尾的伪字符（边缘产生的孤立括号/连线等）。"""
    t = text.strip()
    while t and t[0] in _EDGE_ARTIFACTS:
        t = t[1:].lstrip()
    while t and t[-1] in _EDGE_ARTIFACTS:
        t = t[:-1].rstrip()
    return t


def _rec_only_best(engine: OcrEngine, crop: np.ndarray) -> tuple[str, float] | None:
    """rec-only 识别单元格：原图与加白边图各识别一次，取置信度高者。

    文字贴近裁剪边缘时识别模型易在末尾幻出多余字符（如"查检膚"），
    加白边后同样内容置信度明显更高，二者取优可稳定消除。
    """
    candidates: list[tuple[str, float]] = []
    for img in (crop, _add_white_border(crop)):
        try:
            result = engine.recognize_text_line(img)
        except Exception:
            result = None
        if result is not None:
            text = _strip_edge_artifacts(result[0])
            if text:
                candidates.append((text, result[1]))
    if not candidates:
        return None
    return max(candidates, key=lambda x: x[1])


def _add_white_border(crop: np.ndarray, pad: int = 8) -> np.ndarray:
    return cv2.copyMakeBorder(crop, pad, pad, pad, pad,
                              cv2.BORDER_CONSTANT, value=(255, 255, 255))


def _recognize_region(engine: OcrEngine, crop: np.ndarray) -> str:
    h, w = crop.shape[:2]
    if h < 8 or w < 8 or _ink_ratio(crop) < 0.004:
        return ""

    # 单元格通常是一行文字/一个符号：rec-only 又快又稳（尤其 ★ 等符号）
    line = _rec_only_best(engine, crop)
    if line is not None and line[1] >= _REC_HIGH:
        return line[0]

    try:
        blocks = engine.recognize(crop)
    except Exception:  # 单个单元格识别失败不影响整体
        logger.warning("单元格 OCR 失败", exc_info=True)
        return ""

    # 检测模型在小图上常把单个符号拆成多个重叠框（如 ★ 被识别成 "1"+"★"），
    # 按分数从高到低保留，去掉与已保留框高度重叠的结果
    kept: list = []
    for block in sorted(blocks, key=lambda b: b.score, reverse=True):
        if block.score < 0.5:
            continue
        if all(_iou(block, other) < 0.4 for other in kept):
            kept.append(block)
    if kept:
        return _join_blocks(kept)

    # 完整管线也没有结果：接受中等置信度的 rec-only 结果（如较淡的符号）
    if line is not None and line[1] >= _REC_FALLBACK:
        return line[0]
    return ""


def _join_blocks(blocks: list) -> str:
    """按位置拼接单元格内的多个文本块：上下行用换行，中文之间不加空格。"""
    blocks = sorted(blocks, key=lambda b: (b.y0, b.x0))
    parts: list[str] = []
    for i, block in enumerate(blocks):
        text = block.text.strip()
        if not text:
            continue
        if parts:
            prev = blocks[i - 1]
            if block.y0 - prev.y1 > 0.3 * max(prev.height, block.height):
                parts.append("\n" + text)
            elif _is_cjk_edge(parts[-1], text):
                parts.append(text)
            else:
                parts.append(" " + text)
        else:
            parts.append(text)
    return "".join(parts)


def _is_cjk_edge(left: str, right: str) -> bool:
    """拼接两段文本时，中文与中文之间不加空格。"""
    def cjk(s: str) -> bool:
        return bool(s) and ord(s[-1]) > 0x2E7F
    return cjk(left) or cjk(right)
