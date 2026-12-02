"""图像模板匹配。

- 优先使用 OpenCV（快），没有 OpenCV 时用 numpy + FFT 实现同样的归一化互相关（NCC）。
- 大图自动"0.5 倍降采样粗筛 + 原分辨率复核"，兼顾速度与精度。
- 支持多尺度、搜索区域、同一角色多张模板。
- 匹配坐标全部为屏幕绝对坐标。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
from PIL import Image

try:  # OpenCV 是可选依赖，只影响速度
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None


# ---------------------------------------------------------------- 数据结构

@dataclass
class Template:
    role: str
    path: Path
    gray: np.ndarray
    w: int
    h: int


@dataclass
class Match:
    role: str
    name: str
    score: float
    x: int
    y: int
    w: int
    h: int
    scale: float = 1.0

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def __str__(self) -> str:
        return "%.3f %s(%s) %dx%d @%d,%d" % (
            self.score, self.role, self.name, self.w, self.h, self.x, self.y
        )


# ---------------------------------------------------------------- 模板加载

def load_template(path: str | Path, role: str) -> Template:
    path = Path(path)
    img = Image.open(path).convert("L")
    gray = np.asarray(img, dtype=np.float32)
    if gray.ndim != 2 or gray.shape[0] < 4 or gray.shape[1] < 4:
        raise ValueError("模板图片过小或损坏: %s" % path)
    gray = np.ascontiguousarray(gray)
    # 纯色/几乎没有明暗变化的模板在 NCC 下会"全图满分母"，必须拒绝
    if float(gray.std()) < 1.0:
        raise ValueError("模板几乎没有明暗变化（纯色），无法用于匹配，请重新框选按钮: %s" % path)
    return Template(role=role, path=path, gray=gray, w=gray.shape[1], h=gray.shape[0])


def load_role_templates(
    template_dir: str | Path,
    roles: Mapping[str, Sequence[str]],
    warn=None,
) -> list[Template]:
    """按配置把每个角色（start_button/success/...）对应的图片读进来。

    返回扁平列表；role 字段标记角色。缺失的文件只告警不报错。
    """
    template_dir = Path(template_dir)
    result: list[Template] = []
    for role, names in roles.items():
        for name in names or []:
            path = template_dir / name
            if not path.exists():
                if warn:
                    warn("模板文件不存在，已跳过: %s（角色 %s）" % (path, role))
                continue
            try:
                result.append(load_template(path, role))
            except Exception as exc:
                if warn:
                    warn("模板加载失败 %s: %s" % (path, exc))
    return result


# ---------------------------------------------------------------- 数值工具

_FAST_CACHE: dict[int, int] = {}


def _next_fast_len(n: int) -> int:
    """返回 >= n 的 2/3/5/7 平滑数（FFT 较快）。"""
    if n <= 16:
        return max(1, n)
    cached = _FAST_CACHE.get(n)
    if cached:
        return cached
    m = n
    while True:
        x = m
        for p in (2, 3, 5, 7):
            while x % p == 0:
                x //= p
        if x == 1:
            break
        m += 1
    _FAST_CACHE[n] = m
    return m


def _integral(img: np.ndarray) -> np.ndarray:
    out = np.zeros((img.shape[0] + 1, img.shape[1] + 1), dtype=np.float64)
    out[1:, 1:] = np.cumsum(np.cumsum(img, axis=0), axis=1)
    return out


def _box_sum(ii: np.ndarray, h: int, w: int) -> np.ndarray:
    return ii[h:, w:] - ii[:-h, w:] - ii[h:, :-w] + ii[:-h, :-w]


def resize_gray(img: np.ndarray, scale: float) -> np.ndarray:
    """缩放灰度图（float32 0..255）。有 OpenCV 时快很多。"""
    h, w = img.shape
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    if (nw, nh) == (w, h):
        return img
    if cv2 is not None:
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        return cv2.resize(img, (nw, nh), interpolation=interp).astype(np.float32, copy=False)
    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
    return np.asarray(pil.resize((nw, nh), Image.LANCZOS), dtype=np.float32)


def _peaks(response: np.ndarray, threshold: float, limit: int = 24,
           min_dist: int = 1) -> list[tuple[float, int, int]]:
    """在响应矩阵里取高于阈值的候选点（按分数排序，带简单非极大值抑制）。"""
    if response.size == 0:
        return []
    flat = response.ravel()
    if float(flat.max()) < threshold:
        return []
    k = min(flat.size, 512)
    idx = np.argpartition(flat, -k)[-k:]
    idx = idx[flat[idx] >= threshold]
    if idx.size == 0:
        return []
    idx = idx[np.argsort(flat[idx])[::-1]]
    width, _height = response.shape[1], response.shape[0]
    kept: list[tuple[float, int, int]] = []
    for flat_index in idx:
        y, x = divmod(int(flat_index), width)
        if min_dist > 1:
            if any(abs(x - kx) < min_dist and abs(y - ky) < min_dist for _s, kx, ky in kept):
                continue
        kept.append((float(flat[flat_index]), x, y))
        if len(kept) >= limit:
            break
    return kept


def _ncc_response(img: np.ndarray, templ: np.ndarray) -> np.ndarray | None:
    """numpy 版归一化互相关（等价于 cv2.TM_CCOEFF_NORMED）。"""
    H, W = img.shape
    h, w = templ.shape
    if h > H or w > W:
        return None
    t = templ.astype(np.float64)
    t -= t.mean()
    tnorm = float(np.sqrt((t * t).sum()))
    if tnorm < 1e-9:
        return None

    i64 = img.astype(np.float64)
    n = h * w
    s1 = _box_sum(_integral(i64), h, w)
    s2 = _box_sum(_integral(i64 * i64), h, w)
    mean = s1 / n
    var = np.maximum(s2 - n * mean * mean, 0.0)

    fh = _next_fast_len(H + h - 1)
    fw = _next_fast_len(W + w - 1)
    F = np.fft.rfft2(i64, s=(fh, fw))
    K = np.fft.rfft2(t[::-1, ::-1], s=(fh, fw))
    full = np.fft.irfft2(F * K, s=(fh, fw))
    corr = full[h - 1:H, w - 1:W]          # 形状 (H-h+1, W-w+1)

    denom = np.sqrt(var) * tnorm
    with np.errstate(divide="ignore", invalid="ignore"):
        res = corr / denom
    res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    return np.clip(res, -1.0, 1.0).astype(np.float32)


def _verify_patch(img: np.ndarray, templ: np.ndarray, cx: int, cy: int,
                  radius: int = 5) -> tuple[float, int, int]:
    """在 (cx, cy) 附近用全分辨率做一次精确 NCC，返回 (分数, x, y)。"""
    H, W = img.shape
    h, w = templ.shape
    if h > H or w > W:
        return -1.0, cx, cy
    x_start = max(0, min(cx - radius, W - w))
    x_end = max(0, min(cx + radius, W - w))
    y_start = max(0, min(cy - radius, H - h))
    y_end = max(0, min(cy + radius, H - h))
    if x_end < x_start or y_end < y_start:
        return -1.0, cx, cy

    if float(templ.std()) < 1e-3:
        return -1.0, cx, cy
    patch = np.ascontiguousarray(img[y_start:y_end + h, x_start:x_end + w], dtype=np.float32)
    if cv2 is not None:
        res = cv2.matchTemplate(patch, templ, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _min, max_val, _minloc, max_loc = cv2.minMaxLoc(res)
        return float(max_val), x_start + int(max_loc[0]), y_start + int(max_loc[1])

    windows = np.lib.stride_tricks.sliding_window_view(patch.astype(np.float64), (h, w))
    t = templ.astype(np.float64)
    t = t - t.mean()
    tnorm = float(np.sqrt((t * t).sum()))
    if tnorm < 1e-9:
        return -1.0, cx, cy
    means = windows.mean(axis=(2, 3))
    centered = windows - means[..., None, None]
    num = (centered * t).sum(axis=(2, 3))
    den = np.sqrt((centered * centered).sum(axis=(2, 3))) * tnorm
    with np.errstate(divide="ignore", invalid="ignore"):
        score = np.where(den > 1e-9, num / den, 0.0)
    k = int(np.argmax(score))
    by, bx = divmod(k, score.shape[1])
    return float(score[by, bx]), x_start + bx, y_start + by


# ---------------------------------------------------------------- 匹配器

class Matcher:
    """模板匹配器。

    参数：
        threshold  : NCC 阈值，0.8 左右比较稳；误报多就调高、漏检就调低。
        scales     : 多尺度列表。只有目标窗口大小会变化时才需要多个，如 [0.9, 1.0, 1.1]。
        max_results: 每个角色最多返回几个结果。
        backend    : "auto" | "cv2" | "numpy"。
    """

    PYRAMID_SCALE = 0.5

    def __init__(self, threshold: float = 0.8, scales: Sequence[float] = (1.0,),
                 max_results: int = 3, backend: str = "auto",
                 downsample_area: int = 400_000) -> None:
        if backend == "auto":
            backend = "cv2" if cv2 is not None else "numpy"
        self.threshold = float(threshold)
        self.scales = tuple(float(s) for s in (scales or (1.0,)))
        self.max_results = max(1, int(max_results))
        self.backend = backend
        self.downsample_area = int(downsample_area)
        self._template_cache: dict[tuple[str, float], np.ndarray] = {}
        self._pyramid_cache: dict[tuple[str, float], np.ndarray] = {}
        # 0.5 倍降采样会受"奇偶相位"影响：同一图标落在奇数/偶数坐标时，
        # 粗筛分数可能差很多。这里记录上次使用的相位，并且四种相位都试一遍。
        self._phase_cache: dict[tuple[str, float], tuple[int, int]] = {}

    # ------------------------------------------------ 公共接口

    def find(self, screen_rgb: np.ndarray, templates: Sequence[Template],
             region: Sequence[int] | None = None,
             origin: tuple[int, int] = (0, 0)) -> list[Match]:
        """在截图中查找所有模板，返回按分数降序、按角色限量的结果。"""
        if screen_rgb is None or getattr(screen_rgb, "size", 0) == 0 or not templates:
            return []
        gray = self._to_gray(screen_rgb)

        ox, oy = int(origin[0]), int(origin[1])
        if region is not None:
            x, y, w, h = (int(v) for v in region)
            lx, ly = x - ox, y - oy
            x0, y0 = max(0, lx), max(0, ly)
            x1 = min(gray.shape[1], lx + w)
            y1 = min(gray.shape[0], ly + h)
            if x1 > x0 and y1 > y0:
                gray = np.ascontiguousarray(gray[y0:y1, x0:x1])
                ox, oy = ox + x0, oy + y0
            # 区域完全在画面外（窗口移到副屏/屏幕外）时退回全图搜索

        found: list[Match] = []
        for template in templates:
            for scale in self.scales:
                key = (str(template.path), float(scale))
                tmpl = self._scaled(template, scale)
                h, w = tmpl.shape
                if h > gray.shape[0] or w > gray.shape[1]:
                    continue
                for score, px, py in self._candidates(gray, tmpl, key):
                    found.append(Match(
                        role=template.role, name=template.path.name, score=score,
                        x=ox + px, y=oy + py, w=w, h=h, scale=scale,
                    ))

        found.sort(key=lambda m: (m.score, -m.scale), reverse=True)
        result: list[Match] = []
        per_role: dict[str, int] = {}
        for match in found:
            if per_role.get(match.role, 0) >= self.max_results:
                continue
            if any(self._overlaps(match, kept) for kept in result if kept.role == match.role):
                continue
            result.append(match)
            per_role[match.role] = per_role.get(match.role, 0) + 1
        return result

    def find_best(self, screen_rgb: np.ndarray, templates: Sequence[Template],
                  region: Sequence[int] | None = None,
                  origin: tuple[int, int] = (0, 0)) -> Match | None:
        matches = self.find(screen_rgb, templates, region=region, origin=origin)
        return matches[0] if matches else None

    def find_role(self, screen_rgb: np.ndarray, templates: Sequence[Template],
                  role: str, region: Sequence[int] | None = None,
                  origin: tuple[int, int] = (0, 0)) -> list[Match]:
        return [m for m in self.find(screen_rgb, templates, region=region, origin=origin)
                if m.role == role]

    # ------------------------------------------------ 内部实现

    def _to_gray(self, screen_rgb: np.ndarray) -> np.ndarray:
        if screen_rgb.ndim == 2:
            return np.ascontiguousarray(screen_rgb.astype(np.float32))
        if cv2 is not None and screen_rgb.shape[2] == 3:
            return cv2.cvtColor(screen_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
        rgb = screen_rgb[..., :3].astype(np.float32)
        return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114

    def _scaled(self, template: Template, scale: float) -> np.ndarray:
        key = (str(template.path), float(scale))
        cached = self._template_cache.get(key)
        if cached is not None:
            return cached
        gray = template.gray if abs(scale - 1.0) < 1e-6 else resize_gray(template.gray, scale)
        gray = np.ascontiguousarray(gray, dtype=np.float32)
        self._template_cache[key] = gray
        return gray

    def _pyramid(self, template_key: tuple[str, float], tmpl: np.ndarray) -> np.ndarray:
        cached = self._pyramid_cache.get(template_key)
        if cached is not None:
            return cached
        small = resize_gray(tmpl, self.PYRAMID_SCALE)
        small = np.ascontiguousarray(small, dtype=np.float32)
        self._pyramid_cache[template_key] = small
        return small

    def _candidates(self, gray: np.ndarray, tmpl: np.ndarray,
                    template_key: tuple[str, float]) -> list[tuple[float, int, int]]:
        H, W = gray.shape
        h, w = tmpl.shape
        if H * W >= self.downsample_area and h >= 10 and w >= 10:
            small_tmpl = self._pyramid(template_key, tmpl)
            if small_tmpl.shape[0] < 4 or small_tmpl.shape[1] < 4:
                return self._full_peaks(gray, tmpl, self.threshold, limit=24)

            phases: list[tuple[int, int]] = []
            cached = self._phase_cache.get(template_key)
            if cached is not None:
                phases.append(cached)
            for phase in ((0, 0), (1, 0), (0, 1), (1, 1)):
                if phase not in phases:
                    phases.append(phase)

            coarse_threshold = max(0.45, self.threshold - 0.2)
            min_dist = max(3, min(small_tmpl.shape) // 2)
            inv = 1.0 / self.PYRAMID_SCALE
            for dx, dy in phases:
                sub = gray[dy:, dx:]
                if sub.shape[0] < 2 * small_tmpl.shape[0] or sub.shape[1] < 2 * small_tmpl.shape[1]:
                    continue
                small_gray = resize_gray(sub, self.PYRAMID_SCALE)
                coarse = self._full_peaks(small_gray, small_tmpl, coarse_threshold,
                                          limit=6, min_dist=min_dist)
                if not coarse:
                    continue
                verified: list[tuple[float, int, int]] = []
                for _score, x, y in coarse:
                    score, fx, fy = _verify_patch(
                        gray, tmpl,
                        int(round(x * inv)) + dx, int(round(y * inv)) + dy,
                        radius=5)
                    if score >= self.threshold:
                        verified.append((score, fx, fy))
                if verified:
                    self._phase_cache[template_key] = (dx, dy)
                    return verified
            return []
        return self._full_peaks(gray, tmpl, self.threshold, limit=24)

    def _full_peaks(self, gray: np.ndarray, tmpl: np.ndarray, threshold: float,
                    limit: int = 24, min_dist: int = 1) -> list[tuple[float, int, int]]:
        if self.backend == "cv2" and cv2 is not None:
            if float(tmpl.std()) < 1e-3:
                return []
            response = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
            response = np.nan_to_num(response, nan=0.0, posinf=0.0, neginf=0.0)
            return _peaks(response, threshold, limit, min_dist)
        response = _ncc_response(gray, tmpl)
        if response is None:
            return []
        return _peaks(response, threshold, limit, min_dist)

    @staticmethod
    def _overlaps(a: Match, b: Match) -> bool:
        radius = max(4, min(a.w, b.w, a.h, b.h) // 2)
        ax, ay = a.center
        bx, by = b.center
        return abs(ax - bx) <= radius and abs(ay - by) <= radius
