"""表格结构检测测试：网格线提取、合并单元格识别（用假 OCR 引擎隔离结构逻辑）。"""
import cv2
import numpy as np
import pytest

from app.core.ocr.base import OcrEngine, TextBlock
from app.core.table import extract_table
from tests.utils import table_image


class FakeEngine(OcrEngine):
    name = "fake"

    def recognize(self, image):
        h, w = image.shape[:2]
        return [TextBlock(box=[[2, 2], [w - 2, 2], [w - 2, h - 2], [2, h - 2]],
                          text="cell", score=0.9)]


def test_plain_image_is_not_table():
    gray = np.full((300, 400, 3), 255, dtype=np.uint8)
    assert extract_table(gray, FakeEngine()) is None


def _blob_crop(size=60, radius=18):
    crop = np.full((size, size, 3), 255, dtype=np.uint8)
    cv2.circle(crop, (size // 2, size // 2), radius, (0, 0, 0), -1)
    return crop


def _line_crop(size=60):
    crop = np.full((size, size, 3), 255, dtype=np.uint8)
    cv2.line(crop, (10, size // 2), (size - 10, size // 2), (0, 0, 0), 3)
    return crop


def test_symbol_cell_normalization():
    from app.core.table import TableCell, _normalize_symbol_cells
    cells, crops = [], {}
    for i in range(8):  # 纯符号格（模板来源）
        cells.append(TableCell(row=i, col=0, text="★"))
        crops[(i, 0)] = _blob_crop()
    variants = [("★黃", _blob_crop()), ("人★", _blob_crop()), ("人", _blob_crop()),
                ("+ 1", _blob_crop()), ("1", _line_crop()), ("第一季度项目", _blob_crop())]
    for j, (text, crop) in enumerate(variants):
        cells.append(TableCell(row=j, col=1, text=text))
        crops[(j, 1)] = crop
    _normalize_symbol_cells(cells, crops)
    by_text = {(c.row, c.col): c.text for c in cells}
    assert by_text[(0, 1)] == "★"   # ★黃 文本归一
    assert by_text[(1, 1)] == "★"   # 人★ 文本归一
    assert by_text[(2, 1)] == "★"   # 人 形状归一
    assert by_text[(3, 1)] == "★"   # + 1 形状归一
    assert by_text[(4, 1)] == "1"   # 形状不同（细横线）不归一
    assert by_text[(5, 1)] == "第一季度项目"  # 正常文本不归一


class _CropAwareEngine(OcrEngine):
    """按是否带白边返回不同结果的假引擎：模拟边缘幻觉场景。"""

    name = "crop-aware"

    def __init__(self, plain, bordered):
        self.plain, self.bordered = plain, bordered
        self._size = None

    def recognize(self, image):
        h, w = image.shape[:2]
        return [TextBlock(box=[[0, 0], [w, 0], [w, h], [0, h]], text=self.plain, score=0.9)]

    def recognize_text_line(self, image):
        # 通过左侧连续白列数判断是否为加白边的变体（_add_white_border pad=8）
        col_white = np.all(image[:, :, 0] > 240, axis=0)
        borderless = int(np.argmax(~col_white))
        return (self.bordered, 0.999) if borderless >= 8 else (self.plain, 0.91)


def test_rec_only_border_voting_removes_hallucination():
    from app.core.table import _recognize_region
    crop = np.full((60, 300, 3), 255, dtype=np.uint8)
    cv2.putText(crop, "TEXT", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    # 原图识别带幻字"膚"（0.91），加白边后干净（0.999）→ 取后者
    engine = _CropAwareEngine(plain="分级护理查检膚", bordered="分级护理查检")
    assert _recognize_region(engine, crop) == "分级护理查检"


def test_strip_edge_artifacts():
    from app.core.table import _strip_edge_artifacts
    assert _strip_edge_artifacts("」优质护理查检") == "优质护理查检"
    assert _strip_edge_artifacts("文字｜") == "文字"
    assert _strip_edge_artifacts("正常文字") == "正常文字"
    assert _strip_edge_artifacts("") == ""


def test_grid_structure():
    grid = extract_table(table_image(merge=False), FakeEngine())
    assert grid is not None
    assert grid.n_rows == 3
    assert grid.n_cols == 4
    assert len(grid.cells) == 12
    assert all(c.text == "cell" for c in grid.cells)
    assert all(c.rowspan == 1 and c.colspan == 1 for c in grid.cells)


def test_merged_cell_detection():
    grid = extract_table(table_image(merge=True), FakeEngine())
    assert grid is not None
    assert grid.n_rows == 3 and grid.n_cols == 4
    # (0,2) 与 (0,3) 横向合并 → 12 - 1 = 11 个区域
    assert len(grid.cells) == 11
    merged = next(c for c in grid.cells if c.row == 0 and c.col == 2)
    assert merged.colspan == 2 and merged.rowspan == 1


@pytest.mark.integration
def test_real_table_ocr():
    """真实 OCR 集成测试（首次运行需联网下载模型）：SKIP_OCR=1 可跳过。"""
    import os
    if os.getenv("SKIP_OCR") == "1":
        pytest.skip("SKIP_OCR=1")
    from app.core.ocr import get_engine
    grid = extract_table(table_image(merge=False), get_engine())
    assert grid is not None
    matrix = grid.text_matrix()
    joined = " ".join(" ".join(row) for row in matrix)
    assert "Alice" in joined or "Name" in joined
