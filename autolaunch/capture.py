"""屏幕截图（Pillow 实现），输出 numpy RGB 数组。

说明：截图使用物理像素。请务必先调用 autolaunch.win32.enable_dpi_awareness()，
否则在 125%/150% 缩放下会得到"虚拟化"的模糊截图。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from PIL import Image, ImageGrab


def screen_origin() -> tuple[int, int]:
    """虚拟桌面左上角坐标（多显示器时可能为负）。"""
    try:
        from .win32 import virtual_screen_rect
        vx, vy, _vw, _vh = virtual_screen_rect()
        return vx, vy
    except Exception:  # pragma: no cover - 非 Windows 或 win32 不可用
        return 0, 0


def grab_pil(region: Optional[Sequence[int]] = None) -> Image.Image:
    """截取整个（虚拟）屏幕，或其中一块区域。

    region = (x, y, w, h)，使用屏幕绝对坐标。
    """
    full = ImageGrab.grab(all_screens=True)
    if region is None:
        return full
    x, y, w, h = (int(v) for v in region)
    ox, oy = screen_origin()
    box = (x - ox, y - oy, x - ox + w, y - oy + h)
    return full.crop(box)


def grab(region: Optional[Sequence[int]] = None) -> np.ndarray:
    """返回 RGB uint8 数组，shape=(H, W, 3)。"""
    return np.asarray(grab_pil(region).convert("RGB"))


def save_png(image: np.ndarray | Image.Image, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(image) if isinstance(image, np.ndarray) else image
    img.save(path)
    return path


def is_black_frame(image: np.ndarray, threshold: float = 6.0) -> bool:
    """判断截图是否几乎全黑（常见于独占全屏 / 受保护画面 / 游戏未渲染）。"""
    if image.size == 0:
        return True
    sample = image[:: max(1, image.shape[0] // 200), :: max(1, image.shape[1] // 200)]
    return float(sample.mean()) < threshold and float(sample.std()) < 3.0
