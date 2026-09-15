"""测试图片生成工具：用 OpenCV 画纯文本图和带框线表格图。"""
from __future__ import annotations

import cv2
import numpy as np


def text_image(width: int = 900, height: int = 620) -> np.ndarray:
    """标题 + 两段正文（英文，cv2 内置字体不支持中文，OCR 联调够用）。"""
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    cv2.putText(img, "Quarterly Report", (80, 110), cv2.FONT_HERSHEY_DUPLEX,
                2.0, (0, 0, 0), 3, cv2.LINE_AA)
    body = [
        "This report summarizes the results of the",
        "last quarter across all product lines.",
    ]
    for i, line in enumerate(body):
        cv2.putText(img, line, (80, 200 + i * 44), cv2.FONT_HERSHEY_SIMPLEX,
                    1.0, (0, 0, 0), 2, cv2.LINE_AA)
    for i, line in enumerate(["Revenue grew by twenty percent", "compared with the same period."]):
        cv2.putText(img, line, (80, 360 + i * 44), cv2.FONT_HERSHEY_SIMPLEX,
                    1.0, (0, 0, 0), 2, cv2.LINE_AA)
    return img


def table_image(merge: bool = False, width: int = 640, height: int = 420) -> np.ndarray:
    """4 列 × 3 行有框线表格；merge=True 时把 (0,2) 与 (0,3) 的竖边界去掉形成横向合并。"""
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    h_ys = [60, 170, 280, 390]
    v_xs = [40, 200, 360, 520, 600]
    thickness = 2
    for y in h_ys:
        cv2.line(img, (v_xs[0], y), (v_xs[-1], y), (0, 0, 0), thickness)
    for x in v_xs:
        if merge and x == v_xs[3]:
            # 只画第 2~3 行区间的竖线，第 0~1 行区间留空 → (0,2) 与 (0,3) 横向合并
            cv2.line(img, (x, h_ys[1]), (x, h_ys[-1]), (0, 0, 0), thickness)
        else:
            cv2.line(img, (x, h_ys[0]), (x, h_ys[-1]), (0, 0, 0), thickness)

    headers = ["Name", "Age", "City", "OK"]
    contents = [
        ["Alice", "30", "Beijing", "Y"],
        ["Bob", "25", "Shanghai", "N"],
        ["Carol", "35", "Shenzhen", "Y"],
    ]
    for c, text in enumerate(headers):
        x = (v_xs[c] + v_xs[c + 1]) // 2
        cv2.putText(img, text, (x - 28, h_ys[0] + 65), cv2.FONT_HERSHEY_SIMPLEX,
                    0.75, (0, 0, 0), 2, cv2.LINE_AA)
    for r, row in enumerate(contents):
        for c, text in enumerate(row):
            x = (v_xs[c] + v_xs[c + 1]) // 2
            cv2.putText(img, text, (x - 28, h_ys[r + 1] + 65), cv2.FONT_HERSHEY_SIMPLEX,
                        0.75, (0, 0, 0), 2, cv2.LINE_AA)
    return img
