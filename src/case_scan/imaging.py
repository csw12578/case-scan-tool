"""只用成像统计辅助识别白页；不把低 OCR 的灰照片当空白。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image


class ImagingError(RuntimeError):
    pass


def page_stats(image_path: Path) -> dict:
    try:
        with Image.open(image_path) as im:
            gray = np.asarray(im.convert("L"), dtype=np.float32)
    except Exception as exc:  # Pillow 的异常类型随版本变化，这里统一成本地可读错误
        raise ImagingError("无法读取预览页灰度图") from exc
    height, width = gray.shape
    if height < 8 or width < 8:
        raise ImagingError("预览页尺寸异常")
    margin_x = max(1, int(width * 0.035))
    margin_y = max(1, int(height * 0.035))
    inner = gray[margin_y : height - margin_y, margin_x : width - margin_x]
    median = float(np.median(inner))
    std = float(np.std(inner))
    dark_ratio = float(np.mean(inner < 160.0))
    content_ratio = float(np.mean(np.abs(inner - median) > 38.0))
    # 只看内区，忽略扫描黑边；需同时“无墨迹、无纹理、无大面积内容”才算强空白。
    blank_strong = bool(std < 24.0 and dark_ratio < 0.0035 and content_ratio < 0.0055)
    return {
        "width": width,
        "height": height,
        "inner_mean": round(float(np.mean(inner)), 2),
        "inner_std": round(std, 2),
        "dark_ratio": round(dark_ratio, 5),
        "content_ratio": round(content_ratio, 5),
        "blank_strong": blank_strong,
    }
