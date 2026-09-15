"""图像预处理：EXIF 方向纠正、透明通道铺白、轻微旋转纠偏。"""
from __future__ import annotations

import logging

import cv2
import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)


def load_image(path: str) -> np.ndarray:
    """读取图片为 BGR ndarray：应用 EXIF 方向、透明背景铺白。"""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", im.size, (255, 255, 255))
            im = im.convert("RGBA")
            background.paste(im, mask=im.split()[-1])
            im = background
        elif im.mode != "RGB":
            im = im.convert("RGB")
        rgb = np.asarray(im)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def deskew(image: np.ndarray) -> np.ndarray:
    """用接近水平的边缘线估计文本倾角并旋转纠正。

    仅在倾角介于 0.5°~10° 且有足够多支撑线时才旋转，避免误伤正常图片。
    """
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    h, w = edges.shape
    min_len = max(40, w // 8)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=80,
                            minLineLength=min_len, maxLineGap=10)
    if lines is None:
        return image
    # OpenCV 4.x 返回 (N,1,4)，5.x 返回 (N,4)，统一拉平
    lines = lines.reshape(-1, 4)
    angles = []
    for x1, y1, x2, y2 in lines:
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        # 只取接近水平的线（文本行方向）
        if abs(angle) <= 15:
            angles.append(angle)
    if len(angles) < 5:
        return image
    angle = float(np.median(angles))
    if not 0.5 <= abs(angle) <= 10:
        return image
    logger.info("deskew: 旋转 %.2f°", angle)
    center = (w / 2, h / 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(image, matrix, (w, h), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_REPLICATE)
    return _unsharp(rotated)


def _unsharp(image: np.ndarray, amount: float = 0.5) -> np.ndarray:
    """轻锐化，补偿旋转重采样造成的整体发虚。"""
    blur = cv2.GaussianBlur(image, (0, 0), 2.0)
    return cv2.addWeighted(image, 1.0 + amount, blur, -amount, 0)


def prepare(path: str) -> np.ndarray:
    return deskew(load_image(path))
