"""图形区域（logo/印章）提取测试。"""
from pathlib import Path

import cv2
import numpy as np

from app.core.figures import extract_figures


def _canvas(width=900, height=700):
    return np.full((height, width, 3), 255, dtype=np.uint8)


def test_extracts_colored_logo(tmp_path):
    img = _canvas()
    # 左上角画一个红色圆环徽标
    cv2.circle(img, (120, 120), 70, (40, 40, 180), 8)
    # 下方画一行黑色"文字"块（会被 text_boxes 扣除）
    cv2.rectangle(img, (80, 300), (520, 340), (0, 0, 0), -1)
    text_boxes = [(70, 290, 530, 350)]
    figs = extract_figures(img, text_boxes, [], tmp_path)
    assert len(figs) == 1
    assert figs[0].y_center < 250  # logo 在上方
    assert Path(figs[0].path).exists()


def test_excludes_table_region(tmp_path):
    img = _canvas()
    # 表格区域内画一个红色图形（属于表格内容，不应被提取）
    cv2.circle(img, (500, 500), 80, (40, 40, 180), -1)
    figs = extract_figures(img, [], [(300, 350, 700, 650)], tmp_path)
    assert figs == []


def test_blank_image_no_figures(tmp_path):
    img = _canvas()
    assert extract_figures(img, [], [], tmp_path) == []


def test_dense_dark_graphic_detected(tmp_path):
    img = _canvas()
    # 无彩色的高密度黑色实心图形也应被识别
    cv2.rectangle(img, (300, 100), (500, 320), (0, 0, 0), -1)
    figs = extract_figures(img, [], [], tmp_path)
    assert len(figs) == 1
    assert figs[0].width >= 180


def test_small_noise_ignored(tmp_path):
    img = _canvas()
    # 小噪点（< 60px 边长）不提取
    cv2.circle(img, (100, 100), 20, (40, 40, 180), -1)
    cv2.circle(img, (300, 100), 25, (40, 40, 180), -1)
    assert extract_figures(img, [], [], tmp_path) == []
