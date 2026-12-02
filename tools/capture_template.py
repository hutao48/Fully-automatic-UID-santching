#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/capture_template.py —— 屏幕框选截图工具，用于生成游戏按钮的图像模板。

工作流程
    1. 启动时先做 Windows DPI 感知，保证截屏/鼠标坐标都是物理像素；
    2. 倒计时若干秒，让用户把游戏或启动器切到前台；
    3. 截屏后用全屏无边框窗口显示这张截图（Canvas 1:1 像素显示）；
    4. 鼠标左键拖拽框选目标按钮区域，实时显示像素尺寸与屏幕坐标；
    5. 松手后显示 2 倍放大的预览小窗，Enter/点击“保存”保存为 PNG，
       Esc/右键取消当前选框并重新框选；
    6. 保存后向 stdout 打印一行 JSON，并询问是否继续截取下一个模板。

依赖
    仅使用 Python 标准库 tkinter + 第三方图像库 Pillow（PIL），
    不需要 numpy / opencv / pywin32。

典型用法
    python tools/capture_template.py
    python tools/capture_template.py --delay 3 --outdir templates/hoyoplay --name start_button
    python tools/capture_template.py --from-file _scratch_launcher.png
    python tools/capture_template.py --selftest --from-file _scratch_launcher.png --selftest-box 1450,895,1760,1000
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# 依赖导入：全部容错处理，保证缺少 Pillow / tkinter 时 --help 依然可用
# ---------------------------------------------------------------------------
try:
    from PIL import Image, ImageGrab

    _PIL_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - 取决于运行环境
    Image = None  # type: ignore[assignment]
    ImageGrab = None  # type: ignore[assignment]
    _PIL_IMPORT_ERROR = _exc

try:
    import tkinter as tk
    from tkinter import messagebox, simpledialog

    _TK_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - 取决于运行环境
    tk = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    simpledialog = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = _exc

try:
    from PIL import ImageTk

    _IMAGETK_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - 取决于运行环境
    ImageTk = None  # type: ignore[assignment]
    _IMAGETK_IMPORT_ERROR = _exc


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
APP_TITLE = "截图模板工具"
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent  # tools/ 的上一级即项目根目录
DEFAULT_OUTDIR = "templates"
DEFAULT_DELAY = 2.0
MIN_SELECTION = 8          # 选框最小宽高（像素）
LARGE_SELECTION = 800      # 超过该宽高会提示“模板可能过大”
FONT_FAMILY = "Microsoft YaHei UI"
INVALID_FILENAME_CHARS = '<>:"/\\|?*'

# GetSystemMetrics 常量
_SM_CXSCREEN = 0
_SM_CYSCREEN = 1
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

_WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"}
_WINDOWS_RESERVED_NAMES |= {"COM%d" % index for index in range(1, 10)}
_WINDOWS_RESERVED_NAMES |= {"LPT%d" % index for index in range(1, 10)}


# ---------------------------------------------------------------------------
# 基础工具函数
# ---------------------------------------------------------------------------
def _ensure_utf8_stdio() -> None:
    """尽量把 stdout/stderr 切到 UTF-8，避免中文帮助或中文路径在控制台报编码错误。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _safe_print(message: str, stream=None) -> None:
    """安全地向控制台输出一行文本（stdout 可能是 None，例如 pythonw 启动时）。"""
    target = sys.stderr if stream is None else stream
    if target is None:
        return
    try:
        target.write(str(message) + "\n")
        target.flush()
    except Exception:
        pass


def emit_json(payload: dict) -> None:
    """向 stdout 打印一行 JSON，供外部程序解析；中文不转义，编码失败时退回 ASCII。"""
    if sys.stdout is None:
        return
    line = json.dumps(payload, ensure_ascii=False)
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        try:
            sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
            sys.stdout.flush()
        except Exception:
            pass
    except Exception:
        pass


def show_error(title: str, message: str) -> None:
    """用 Tk 的 messagebox 显示错误；没有 Tk 时退回控制台 stderr。"""
    _safe_print("[错误] %s：%s" % (title, message))
    if tk is None or messagebox is None:
        return
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        messagebox.showerror(title, message, parent=root)
    except Exception:
        pass
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def _resampling_lanczos():
    """兼容新旧 Pillow 的 LANCZOS 重采样常量。"""
    resampling = getattr(Image, "Resampling", None)
    if resampling is not None:
        return resampling.LANCZOS
    return getattr(Image, "LANCZOS", 1)


def _resampling_nearest():
    """兼容新旧 Pillow 的 NEAREST 重采样常量（放大预览时保持像素锐利）。"""
    resampling = getattr(Image, "Resampling", None)
    if resampling is not None:
        return resampling.NEAREST
    return getattr(Image, "NEAREST", 0)


# ---------------------------------------------------------------------------
# DPI 感知与截屏
# ---------------------------------------------------------------------------
def enable_dpi_awareness() -> str:
    """让当前进程以物理像素工作（必须在创建 Tk 窗口 / 截图之前调用）。

    优先调用 Windows 8.1+ 的 shcore.SetProcessDpiAwareness(2)
    （PROCESS_PER_MONITOR_DPI_AWARE）；失败则回退 user32.SetProcessDPIAware()
    （系统级 DPI 感知）；再失败就忽略。返回实际采用的方式，便于排查问题。

    本机为 2560x1600 @150% 缩放，开启 DPI 感知后 ImageGrab 截到的是
    2560x1600 物理像素，而不是 1707x1067 的逻辑像素。
    """
    if os.name != "nt":
        return "skipped（非 Windows 系统）"

    try:
        hresult = ctypes.windll.shcore.SetProcessDpiAwareness(2)
        if hresult == 0:
            return "shcore（per-monitor DPI aware）"
    except Exception:
        pass

    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "user32（system DPI aware）"
    except Exception:
        pass

    return "ignored（DPI 感知设置失败，截屏坐标可能不是物理像素）"


def _get_system_metrics(index: int):
    """读取 Windows GetSystemMetrics；失败或非 Windows 返回 None。"""
    if os.name != "nt":
        return None
    try:
        return int(ctypes.windll.user32.GetSystemMetrics(index))
    except Exception:
        return None


def get_primary_screen_size():
    """返回主屏物理尺寸 (宽, 高)；取不到时返回 None。"""
    width = _get_system_metrics(_SM_CXSCREEN)
    height = _get_system_metrics(_SM_CYSCREEN)
    if width is None or height is None or width <= 0 or height <= 0:
        return None
    return (width, height)


def get_virtual_screen_rect():
    """返回整个虚拟桌面（所有显示器）的矩形 (x, y, 宽, 高)；取不到时返回 None。

    x/y 可能是负数（例如副屏位于主屏左侧时），单位同样是物理像素。
    """
    x = _get_system_metrics(_SM_XVIRTUALSCREEN)
    y = _get_system_metrics(_SM_YVIRTUALSCREEN)
    width = _get_system_metrics(_SM_CXVIRTUALSCREEN)
    height = _get_system_metrics(_SM_CYVIRTUALSCREEN)
    if x is None or y is None or width is None or height is None:
        return None
    if width <= 0 or height <= 0:
        return None
    return (x, y, width, height)


def grab_screen():
    """截取主屏，返回 (PIL.Image, (origin_x, origin_y))。

    坐标说明：
        * 本函数优先调用 ImageGrab.grab(all_screens=True) 抓取整个虚拟桌面。
          all_screens 图像的 (0, 0) 对应虚拟桌面左上角，而虚拟桌面左上角不一定
          是主屏左上角（副屏在主屏左侧时 x 为负）。因此再用 GetSystemMetrics
          读取虚拟桌面原点和主屏尺寸，把主屏那一块从整张图里裁出来。
        * 所以返回值里的 origin 恒为 (0, 0)（主屏左上角，物理像素），
          保存 JSON 中的 origin 就是主屏物理坐标。
        * 多显示器环境下本工具只显示并框选主屏；如果虚拟桌面尺寸与截图对不上
          （旧版 Pillow / 显示设置变化），会退回 ImageGrab.grab() 只抓主屏。
        * 截图必须在创建 Tk 窗口之前完成，避免把工具自己的窗口拍进模板。
    """
    if ImageGrab is None:
        raise RuntimeError("Pillow 未安装，无法截屏")

    primary_size = get_primary_screen_size()
    virtual_rect = get_virtual_screen_rect()

    full_image = None
    try:
        full_image = ImageGrab.grab(all_screens=True)
    except Exception:
        full_image = None

    if full_image is not None and primary_size and virtual_rect:
        virtual_x, virtual_y, virtual_w, virtual_h = virtual_rect
        if (full_image.width, full_image.height) == (virtual_w, virtual_h):
            left = -virtual_x
            top = -virtual_y
            right = left + primary_size[0]
            bottom = top + primary_size[1]
            if left >= 0 and top >= 0 and right <= full_image.width and bottom <= full_image.height:
                return full_image.crop((left, top, right, bottom)).convert("RGB"), (0, 0)

    if full_image is not None and primary_size and (full_image.width, full_image.height) == primary_size:
        return full_image.convert("RGB"), (0, 0)

    # 兜底：只抓主屏（部分旧环境不支持 all_screens 参数）
    image = ImageGrab.grab()
    return image.convert("RGB"), (0, 0)


def load_image_file(path_text: str):
    """从磁盘读取一张图片（--from-file 模式），以当前工作目录为基准解析相对路径。"""
    if Image is None:
        raise RuntimeError("Pillow 未安装，无法读取图片")
    if not path_text:
        raise ValueError("--from-file 参数为空")
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError("文件不存在：%s" % path)
    with Image.open(str(path)) as opened:
        opened.load()
        return opened.copy()


# ---------------------------------------------------------------------------
# 输出路径、文件名与裁剪保存
# ---------------------------------------------------------------------------
def resolve_output_dir(raw_outdir: str) -> Path:
    """把 --outdir 解析成绝对路径；相对路径基于脚本所在项目根目录。"""
    text = (raw_outdir or "").strip() or DEFAULT_OUTDIR
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def sanitize_filename(name: str) -> str:
    """清洗用户输入的文件名：去掉 .png 扩展名、替换 Windows 非法字符。

    返回不含扩展名的安全文件名；若清洗后为空则返回空字符串。
    """
    text = str(name or "").strip()
    if text.lower().endswith(".png"):
        text = text[:-4]
    cleaned_chars = []
    for char in text:
        if char in INVALID_FILENAME_CHARS or ord(char) < 32:
            cleaned_chars.append("_")
        else:
            cleaned_chars.append(char)
    text = "".join(cleaned_chars).strip().strip(".").rstrip(" .")
    text = text[:100].strip().rstrip(" .")
    if not text:
        return ""
    if text.upper() in _WINDOWS_RESERVED_NAMES:
        text = text + "_"
    return text


def normalize_box(box, image_size):
    """归一化选框：排序两个角点、裁剪到图片范围内，返回整数 (左, 上, 右, 下)。

    选框为空（宽或高为 0）时抛出 ValueError。
    """
    try:
        x1, y1, x2, y2 = [float(value) for value in box]
    except (TypeError, ValueError) as exc:
        raise ValueError("选框坐标格式无效") from exc

    image_width, image_height = float(image_size[0]), float(image_size[1])
    left, right = sorted((x1, x2))
    top, bottom = sorted((y1, y2))
    left = min(max(left, 0.0), image_width)
    right = min(max(right, 0.0), image_width)
    top = min(max(top, 0.0), image_height)
    bottom = min(max(bottom, 0.0), image_height)

    left_i = int(round(left))
    top_i = int(round(top))
    right_i = int(round(right))
    bottom_i = int(round(bottom))
    if right_i <= left_i or bottom_i <= top_i:
        raise ValueError("选框为空或超出图片范围")
    return (left_i, top_i, right_i, bottom_i)


def parse_box_text(text: str):
    """解析命令行里的选框坐标文本，例如 100,200,420,280。"""
    cleaned = str(text or "").replace(";", ",").replace(" ", ",")
    parts = [part for part in cleaned.split(",") if part.strip()]
    if len(parts) != 4:
        raise ValueError("坐标格式应为 x1,y1,x2,y2（例如 100,200,420,280）")
    try:
        return tuple(int(float(part)) for part in parts)
    except ValueError as exc:
        raise ValueError("坐标必须是数字：%s" % text) from exc


def save_crop(image, box, outdir, name: str, origin=(0, 0)) -> dict:
    """裁剪图片并保存为 PNG，返回保存结果字典。

    返回格式：{"saved": 绝对路径, "size": [宽, 高], "origin": [x, y]}
    其中 origin 是选框左上角在屏幕上的物理坐标（--from-file 时以图片左上角为原点）。
    目录不存在会自动创建；目录不可写或保存失败会抛出 OSError。
    """
    if Image is None:
        raise RuntimeError("Pillow 未安装，无法保存模板")

    left, top, right, bottom = normalize_box(box, image.size)
    width = right - left
    height = bottom - top
    if width < MIN_SELECTION or height < MIN_SELECTION:
        raise ValueError(
            "选框太小（%d×%d），宽高至少 %d 像素" % (width, height, MIN_SELECTION)
        )

    safe_name = sanitize_filename(name) or "template"
    outdir_path = Path(outdir)
    try:
        outdir_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OSError("无法创建输出目录 %s：%s" % (outdir_path, exc)) from exc

    target_path = (outdir_path / (safe_name + ".png")).resolve()
    crop = image.crop((left, top, right, bottom))
    try:
        crop.save(str(target_path), format="PNG")
    except OSError as exc:
        raise OSError("无法写入文件 %s：%s" % (target_path, exc)) from exc

    return {
        "saved": str(target_path),
        "size": [crop.width, crop.height],
        "origin": [int(left + origin[0]), int(top + origin[1])],
    }


def countdown(seconds: float, hint: str = "截屏") -> None:
    """在控制台倒计时，给用户切换窗口的时间（打印到 stderr，不污染 JSON stdout）。"""
    try:
        seconds = max(0.0, float(seconds))
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds <= 0:
        return
    end_time = time.monotonic() + seconds
    last_shown = None
    while True:
        remaining = end_time - time.monotonic()
        if remaining <= 0:
            break
        display = int(math.ceil(remaining))
        if display != last_shown:
            _safe_print("[倒计时] %d 秒后%s，请切换到目标窗口……" % (display, hint))
            last_shown = display
        time.sleep(min(0.1, remaining))


# ---------------------------------------------------------------------------
# Tk 界面缩放
# ---------------------------------------------------------------------------
def _apply_tk_scaling(root) -> None:
    """按实际物理 DPI 设置 Tk 缩放系数，避免 150%/200% 缩放下字体过大或过小。"""
    try:
        dpi = float(root.winfo_fpixels("1i"))
    except Exception:
        dpi = 96.0
    if dpi <= 0:
        dpi = 96.0
    try:
        root.tk.call("tk", "scaling", max(1.0, dpi / 72.0))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 框选窗口
# ---------------------------------------------------------------------------
@dataclass
class PickResult:
    """pick_region 的返回值。"""

    records: list
    exit_code: int = 0
    error_message: str | None = None


class TemplatePicker:
    """在截屏图片上进行框选、预览与保存的 Tk 交互窗口。"""

    IDLE_HINT = "拖拽框选按钮区域 · 右键取消 · Esc 退出"
    CONFIRM_HINT = "Enter 保存 · Esc / 右键 重选"

    def __init__(self, root, image, origin, outdir, default_name, delay, source_is_file):
        self.root = root
        self.image = image
        self.origin = (int(origin[0]), int(origin[1]))
        self.outdir = Path(outdir)
        self.delay = max(0.0, float(delay))
        self.source_is_file = bool(source_is_file)

        default_clean = sanitize_filename(default_name) if default_name else ""
        self.last_name = default_clean or None

        self.saved_records = []
        self.exit_code = 0
        self.error_message = None

        # 交互状态：idle（空闲可框选）/ dragging（正在拖拽）/ confirming（已框选待保存）
        self._state = "idle"
        self._closed = False
        self._in_dialog = False
        self._start_point = None
        self._selection = None       # 拖拽中的浮点选框，图片坐标 (x1, y1, x2, y2)
        self._selection_box = None   # 确认后的整数选框 (left, top, right, bottom)
        self._rect_id = None
        self._preview_window = None
        self._preview_photo = None
        self._photo = None
        self._photo_id = None
        self._notice_job = None
        self._hud_text = self.IDLE_HINT

        self._setup_window()
        self._bind_events()
        self._render_image()
        self._show_instruction(self.IDLE_HINT)

        try:
            self.root.after(60, self._refocus)
        except Exception:
            pass

    # ----- 窗口与渲染 -----------------------------------------------------
    def _setup_window(self) -> None:
        """创建无边框全屏窗口（--from-file 且图片能完整放下时用刚好大小的窗口）。"""
        root = self.root
        root.title(APP_TITLE)
        root.configure(bg="#0d0f14")

        self.screen_w = max(1, int(root.winfo_screenwidth()))
        self.screen_h = max(1, int(root.winfo_screenheight()))
        try:
            dpi = float(root.winfo_fpixels("1i"))
        except Exception:
            dpi = 96.0
        self.ui_scale = max(1.0, dpi / 96.0)

        image_w, image_h = self.image.size
        fits_at_100 = image_w <= self.screen_w and image_h <= self.screen_h
        # 截屏模式必须全屏；--from-file 且图片不大时用刚好包住图片的窗口，避免大片黑边。
        self.window_is_fullscreen = (not self.source_is_file) or (not fits_at_100)

        self.window_x = 0
        self.window_y = 0
        if self.window_is_fullscreen:
            self.view_w, self.view_h = self.screen_w, self.screen_h
            try:
                root.attributes("-fullscreen", True)
            except Exception:
                root.geometry("%dx%d+0+0" % (self.screen_w, self.screen_h))
        else:
            self.view_w, self.view_h = image_w, image_h
            root.overrideredirect(True)
            self.window_x = max(0, (self.screen_w - image_w) // 2)
            self.window_y = max(0, (self.screen_h - image_h) // 2)
            root.geometry("%dx%d+%d+%d" % (image_w, image_h, self.window_x, self.window_y))

        try:
            root.attributes("-topmost", True)
        except Exception:
            pass

        self.canvas = tk.Canvas(
            root,
            width=self.view_w,
            height=self.view_h,
            bg="#0d0f14",
            highlightthickness=0,
            bd=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)

    def _compute_display(self) -> None:
        """根据窗口大小计算图片的显示比例和居中偏移（优先 1:1 像素）。"""
        image_w, image_h = self.image.size
        self._image_size = (image_w, image_h)
        self.scale = min(1.0, self.view_w / float(image_w), self.view_h / float(image_h))
        if self.scale <= 0:
            self.scale = 1.0
        self.display_w = max(1, int(round(image_w * self.scale)))
        self.display_h = max(1, int(round(image_h * self.scale)))
        self.offset_x = max(0, (self.view_w - self.display_w) // 2)
        self.offset_y = max(0, (self.view_h - self.display_h) // 2)

    def _px(self, value: float) -> int:
        """把 96 DPI 设计值换算成当前缩放下的像素值。"""
        return max(1, int(round(value * self.ui_scale)))

    def _render_image(self) -> None:
        """把 PIL 截图显示到 Canvas 上，并重绘 HUD。"""
        self._compute_display()
        self.canvas.delete("all")
        self._rect_id = None
        self._photo_id = None

        source = self.image
        if self.scale != 1.0:
            source = source.resize((self.display_w, self.display_h), _resampling_lanczos())
        if source.mode not in ("RGB", "RGBA"):
            source = source.convert("RGB")
        self._photo = ImageTk.PhotoImage(source, master=self.root)
        self._photo_id = self.canvas.create_image(
            self.offset_x,
            self.offset_y,
            anchor="nw",
            image=self._photo,
            tags=("screenshot",),
        )
        self._draw_hud()

    def _draw_hud(self) -> None:
        """顶部提示条。"""
        self.canvas.delete("hud")
        bar_height = self._px(36)
        self.canvas.create_rectangle(
            0,
            0,
            self.view_w,
            bar_height,
            fill="#05070a",
            outline="",
            stipple="gray50",
            tags=("hud", "hud_banner"),
        )
        self.canvas.create_text(
            self.view_w // 2,
            bar_height // 2,
            text=self._hud_text,
            fill="#eaf6ff",
            font=(FONT_FAMILY, 11),
            tags=("hud", "hud_banner", "hud_text"),
        )

    def _show_instruction(self, text: str) -> None:
        """更新顶部提示文字，并确保提示条可见。"""
        self._hud_text = text
        items = self.canvas.find_withtag("hud_text")
        if items:
            for item in items:
                self.canvas.itemconfigure(item, text=text)
            try:
                self.canvas.itemconfigure("hud_banner", state="normal")
            except Exception:
                pass
        else:
            self._draw_hud()

    def _hide_hud(self) -> None:
        """拖拽时隐藏顶部提示条，避免遮挡截图顶部区域。"""
        try:
            self.canvas.itemconfigure("hud_banner", state="hidden")
        except Exception:
            pass

    # ----- 事件绑定 -------------------------------------------------------
    def _bind_events(self) -> None:
        self.canvas.bind("<ButtonPress-1>", self._on_mouse_press)
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_release)
        self.canvas.bind("<Button-3>", self._on_right_click)
        # 用 bind_all 保证焦点在预览小窗上时键盘快捷键仍然有效
        self.root.bind_all("<Escape>", self._on_escape, add="+")
        self.root.bind_all("<Return>", self._on_enter, add="+")
        self.root.bind_all("<KP_Enter>", self._on_enter, add="+")
        self.root.bind_all("<Alt-F4>", self._on_alt_f4, add="+")

    def _refocus(self) -> None:
        """把键盘焦点拉回全屏窗口。"""
        try:
            self.root.lift()
            self.root.focus_force()
            self.canvas.focus_set()
        except Exception:
            pass

    # ----- 键盘事件 -------------------------------------------------------
    def _on_escape(self, _event=None):
        if self._in_dialog:
            return None
        if self._state in ("dragging", "confirming"):
            self._reset_by_user()
        else:
            self._quit(0)
        return None

    def _on_enter(self, _event=None):
        if self._state == "confirming" and not self._in_dialog:
            self._save_current()
        return None

    def _on_alt_f4(self, _event=None):
        if not self._in_dialog:
            self._quit(0)
        return "break"

    def _on_right_click(self, _event=None):
        if self._in_dialog:
            return
        if self._state in ("dragging", "confirming"):
            self._reset_by_user()

    # ----- 鼠标框选 -------------------------------------------------------
    def _event_to_image(self, event, clamp: bool):
        """把画布鼠标坐标换算成图片像素坐标。"""
        if self.scale <= 0:
            return None
        x = (float(event.x) - self.offset_x) / self.scale
        y = (float(event.y) - self.offset_y) / self.scale
        image_w, image_h = self._image_size
        if clamp:
            return (min(max(x, 0.0), float(image_w)), min(max(y, 0.0), float(image_h)))
        if x < 0 or y < 0 or x > image_w or y > image_h:
            return None
        return (x, y)

    def _image_to_canvas(self, x, y):
        return (self.offset_x + x * self.scale, self.offset_y + y * self.scale)

    def _normalized_selection(self):
        x1, y1, x2, y2 = self._selection
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))

    def _on_mouse_press(self, event) -> None:
        if self._in_dialog:
            return
        # 确认状态下直接在画布上拖动 = 放弃当前选框，开始新的框选
        if self._state == "confirming":
            self._clear_selection()
        elif self._state != "idle":
            return

        point = self._event_to_image(event, clamp=False)
        if point is None:
            return
        self._state = "dragging"
        self._start_point = point
        self._selection = (point[0], point[1], point[0], point[1])
        self._hide_hud()
        self._draw_selection(final=False)
        self._update_size_label(event.x, event.y, self._selection)

    def _on_mouse_drag(self, event) -> None:
        if self._state != "dragging" or self._start_point is None:
            return
        point = self._event_to_image(event, clamp=True)
        if point is None:
            return
        self._selection = (
            self._start_point[0],
            self._start_point[1],
            point[0],
            point[1],
        )
        self._draw_selection(final=False)
        self._update_size_label(event.x, event.y, self._selection)

    def _on_mouse_release(self, event) -> None:
        if self._state != "dragging" or self._start_point is None:
            return
        point = self._event_to_image(event, clamp=True)
        if point is None:
            point = self._start_point
        self._selection = (
            self._start_point[0],
            self._start_point[1],
            point[0],
            point[1],
        )
        self._delete_size_label()
        self._state = "idle"

        try:
            box = normalize_box(self._selection, self._image_size)
        except ValueError:
            self._clear_selection()
            self._notice("没有框选出有效区域，请拖拽出一个矩形", "warn")
            return

        width = box[2] - box[0]
        height = box[3] - box[1]
        if width < MIN_SELECTION or height < MIN_SELECTION:
            self._clear_selection()
            self._notice(
                "选框仅 %d×%d 像素，宽高至少 %d，请重新框选" % (width, height, MIN_SELECTION),
                "warn",
            )
            try:
                self.root.bell()
            except Exception:
                pass
            return

        self._selection = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        self._selection_box = box
        self._state = "confirming"
        self._draw_selection(final=True)
        self._show_instruction(self.CONFIRM_HINT)
        if width > LARGE_SELECTION or height > LARGE_SELECTION:
            self._notice(
                "选框 %d×%d 超过 %d×%d，模板过大可能影响匹配（仍可保存）"
                % (width, height, LARGE_SELECTION, LARGE_SELECTION),
                "warn",
                duration_ms=4200,
            )
        self._show_preview(box)

    def _draw_selection(self, final: bool) -> None:
        if self._selection is None:
            return
        left, top, right, bottom = self._normalized_selection()
        x1, y1 = self._image_to_canvas(left, top)
        x2, y2 = self._image_to_canvas(right, bottom)
        if self._rect_id is None:
            self._rect_id = self.canvas.create_rectangle(
                x1,
                y1,
                x2,
                y2,
                outline="#39c5ff",
                width=self._px(2),
                fill="#39c5ff",
                stipple="gray12",
                tags=("selection",),
            )
        else:
            self.canvas.coords(self._rect_id, x1, y1, x2, y2)
        if final:
            self.canvas.itemconfigure(
                self._rect_id,
                outline="#4dffb8",
                width=self._px(3),
                fill="#4dffb8",
                stipple="gray12",
            )
        else:
            self.canvas.itemconfigure(
                self._rect_id,
                outline="#39c5ff",
                width=self._px(2),
                fill="#39c5ff",
                stipple="gray12",
            )

    def _delete_size_label(self) -> None:
        try:
            self.canvas.delete("size_label")
        except Exception:
            pass

    def _update_size_label(self, pointer_x, pointer_y, selection) -> None:
        """在鼠标旁显示实时选框尺寸和屏幕坐标，例如 320×80 @ (120, 400)。"""
        left, right = min(selection[0], selection[2]), max(selection[0], selection[2])
        top, bottom = min(selection[1], selection[3]), max(selection[1], selection[3])
        width = int(round(right - left))
        height = int(round(bottom - top))
        screen_x = int(round(left + self.origin[0]))
        screen_y = int(round(top + self.origin[1]))
        text = "%d×%d @ (%d, %d)" % (width, height, screen_x, screen_y)

        self._delete_size_label()
        x = float(pointer_x) + self._px(16)
        y = float(pointer_y) + self._px(20)
        text_id = self.canvas.create_text(
            x,
            y,
            text=text,
            anchor="nw",
            fill="#f2fbff",
            font=(FONT_FAMILY, 10, "bold"),
            tags=("size_label",),
        )
        bbox = self.canvas.bbox(text_id)
        if bbox is None:
            return
        pad_x = self._px(7)
        pad_y = self._px(4)
        # 防止标签跑出窗口
        shift_x = 0.0
        shift_y = 0.0
        if bbox[2] + pad_x > self.view_w:
            shift_x = self.view_w - pad_x - bbox[2]
        if bbox[0] - pad_x + shift_x < 0:
            shift_x = pad_x - bbox[0]
        if bbox[3] + pad_y > self.view_h:
            shift_y = self.view_h - pad_y - bbox[3]
        if bbox[1] - pad_y + shift_y < 0:
            shift_y = pad_y - bbox[1]
        if shift_x or shift_y:
            self.canvas.move(text_id, shift_x, shift_y)
            bbox = self.canvas.bbox(text_id)
            if bbox is None:
                return
        self.canvas.create_rectangle(
            bbox[0] - pad_x,
            bbox[1] - pad_y,
            bbox[2] + pad_x,
            bbox[3] + pad_y,
            fill="#071018",
            outline="#39c5ff",
            width=1,
            tags=("size_label",),
        )
        self.canvas.tag_raise(text_id)

    # ----- 预览窗口 -------------------------------------------------------
    def _preview_factor(self, width: int, height: int) -> float:
        """计算预览放大倍率：默认 2 倍，放不下时缩到 1 倍或按比例缩小。"""
        max_width = self._px(420)
        max_height = self._px(280)
        factor = 2.0
        if width * factor > max_width or height * factor > max_height:
            factor = 1.0
        if width * factor > max_width or height * factor > max_height:
            factor = min(max_width / float(max(1, width)), max_height / float(max(1, height)))
        return max(0.05, factor)

    def _show_preview(self, box) -> None:
        """在选框附近显示预览小窗，内含“保存 / 重选”按钮与快捷键提示。"""
        self._destroy_preview()
        try:
            crop = self.image.crop(box)
        except Exception as exc:
            self._notice("无法生成预览：%s" % exc, "warn")
            return

        factor = self._preview_factor(crop.width, crop.height)
        if factor == 1.0:
            preview_image = crop
            zoom_text = "1:1"
        elif factor > 1.0:
            preview_image = crop.resize(
                (
                    max(1, int(round(crop.width * factor))),
                    max(1, int(round(crop.height * factor))),
                ),
                _resampling_nearest(),
            )
            zoom_text = "%g 倍" % factor
        else:
            preview_image = crop.resize(
                (
                    max(1, int(round(crop.width * factor))),
                    max(1, int(round(crop.height * factor))),
                ),
                _resampling_lanczos(),
            )
            zoom_text = "%d%%" % int(round(factor * 100))
        if preview_image.mode not in ("RGB", "RGBA"):
            preview_image = preview_image.convert("RGB")
        self._preview_photo = ImageTk.PhotoImage(preview_image, master=self.root)

        window = tk.Toplevel(self.root)
        window.withdraw()
        try:
            window.overrideredirect(True)
            window.attributes("-topmost", True)
        except Exception:
            pass
        window.configure(bg="#39c5ff")

        body = tk.Frame(window, bg="#1b1f27", padx=self._px(10), pady=self._px(8))
        body.pack(padx=2, pady=2)

        caption = tk.Label(
            body,
            text="选区 %d×%d px · 预览 %s" % (crop.width, crop.height, zoom_text),
            bg="#1b1f27",
            fg="#9adcff",
            font=(FONT_FAMILY, 10, "bold"),
        )
        caption.pack(anchor="w")

        image_label = tk.Label(body, image=self._preview_photo, bg="#1b1f27", bd=0)
        image_label.pack(pady=(self._px(6), self._px(8)))

        button_row = tk.Frame(body, bg="#1b1f27")
        button_row.pack(fill="x")
        save_button = tk.Button(
            button_row,
            text="保存 (Enter)",
            command=self._save_current,
            bg="#2e7d32",
            fg="#ffffff",
            activebackground="#3ea447",
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=(FONT_FAMILY, 10, "bold"),
            padx=self._px(14),
            pady=self._px(4),
        )
        save_button.pack(side="left")
        reset_button = tk.Button(
            button_row,
            text="重选 (Esc)",
            command=self._reset_by_user,
            bg="#37474f",
            fg="#ffffff",
            activebackground="#4b616b",
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=(FONT_FAMILY, 10),
            padx=self._px(14),
            pady=self._px(4),
        )
        reset_button.pack(side="left", padx=(self._px(8), 0))

        hint = tk.Label(
            body,
            text="Enter 保存 · Esc / 右键 重选",
            bg="#1b1f27",
            fg="#7f8c9b",
            font=(FONT_FAMILY, 9),
        )
        hint.pack(anchor="w", pady=(self._px(6), 0))

        window.bind("<Button-3>", self._on_right_click)
        window.update_idletasks()
        window_width = max(1, window.winfo_reqwidth())
        window_height = max(1, window.winfo_reqheight())

        # 优先放在选框下方；下方放不下就放到上方；最后做屏幕边界裁剪
        cx1, cy1 = self._image_to_canvas(box[0], box[1])
        cx2, cy2 = self._image_to_canvas(box[2], box[3])
        margin = self._px(10)
        pos_x = int(round(self.window_x + cx1))
        pos_y = int(round(self.window_y + cy2 + margin))
        if pos_y + window_height > self.screen_h - margin:
            pos_y = int(round(self.window_y + cy1 - window_height - margin))
        pos_x = max(margin, min(pos_x, self.screen_w - window_width - margin))
        pos_y = max(margin, min(pos_y, self.screen_h - window_height - margin))
        window.geometry("+%d+%d" % (pos_x, pos_y))
        window.deiconify()
        window.lift()
        try:
            window.attributes("-topmost", True)
        except Exception:
            pass
        self._preview_window = window
        self._refocus()
        try:
            window.lift()
        except Exception:
            pass

    def _destroy_preview(self) -> None:
        window = self._preview_window
        self._preview_window = None
        self._preview_photo = None
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass

    # ----- 对话框与顶部置顶状态 -------------------------------------------
    def _set_topmost(self, enabled: bool) -> None:
        for window in (self.root, self._preview_window):
            if window is None:
                continue
            try:
                window.attributes("-topmost", bool(enabled))
            except Exception:
                pass

    def _run_dialog(self, dialog_func, *args, **kwargs):
        """安全地弹出 Tk 对话框：临时取消置顶，结束后恢复焦点和置顶。"""
        self._in_dialog = True
        self._set_topmost(False)
        try:
            return dialog_func(*args, **kwargs)
        finally:
            self._in_dialog = False
            self._set_topmost(True)
            self._refocus()
            if self._preview_window is not None:
                try:
                    self._preview_window.attributes("-topmost", True)
                    self._preview_window.lift()
                except Exception:
                    pass

    # ----- 保存 -----------------------------------------------------------
    def _reset_by_user(self) -> None:
        """取消当前选框，回到可重新框选状态。"""
        if self._in_dialog:
            return
        self._clear_selection()
        self._notice("已取消选框，请重新拖拽框选", "info")

    def _clear_selection(self) -> None:
        self._destroy_preview()
        try:
            self.canvas.delete("selection")
            self.canvas.delete("size_label")
        except Exception:
            pass
        self._rect_id = None
        self._start_point = None
        self._selection = None
        self._selection_box = None
        self._state = "idle"
        try:
            self.canvas.itemconfigure("hud_banner", state="normal")
        except Exception:
            pass
        self._show_instruction(self.IDLE_HINT)

    def _save_current(self) -> None:
        if self._state != "confirming" or self._in_dialog or self._selection_box is None:
            return

        default_name = self.last_name or "template"
        name = self._run_dialog(
            simpledialog.askstring,
            "保存模板",
            "请输入模板文件名（自动补 .png）：",
            initialvalue=default_name,
            parent=self.root,
        )
        if name is None:
            return

        safe_name = sanitize_filename(name)
        if not safe_name:
            self._notice("文件名不能为空或包含非法字符，请重新输入", "warn")
            return

        target = self.outdir / (safe_name + ".png")
        if target.exists():
            overwrite = self._run_dialog(
                messagebox.askyesno,
                "文件已存在",
                "%s 已存在，是否覆盖？" % target.name,
                parent=self.root,
            )
            if not overwrite:
                return

        try:
            record = save_crop(self.image, self._selection_box, self.outdir, safe_name, self.origin)
        except Exception as exc:
            self.error_message = "保存失败：%s" % exc
            self._run_dialog(
                messagebox.showerror,
                "保存失败",
                "无法保存模板：\n%s" % exc,
            )
            self._quit(1)
            return

        self.saved_records.append(record)
        self.last_name = safe_name
        emit_json(record)
        self._clear_selection()
        self._notice(
            "已保存 %d×%d，共 %d 个模板"
            % (record["size"][0], record["size"][1], len(self.saved_records)),
            "info",
        )

        keep_going = self._run_dialog(
            messagebox.askyesno,
            "继续截取",
            "已保存：\n%s\n\n是否继续截取下一个模板？" % record["saved"],
            parent=self.root,
        )
        if keep_going:
            self._prepare_next_capture()
        else:
            self._quit(0)

    def _prepare_next_capture(self) -> None:
        """保存后继续：隐藏窗口重新截屏，或继续使用同一张 --from-file 图片。"""
        self._clear_selection()
        if self.source_is_file:
            self._notice("已就绪，可继续框选下一个模板", "info")
            self._refocus()
            return

        try:
            self.root.withdraw()
            self.root.update()
        except Exception:
            pass

        try:
            countdown(self.delay, hint="重新截屏")
            time.sleep(0.2)  # 确保窗口已经从屏幕上消失
            image, origin = grab_screen()
        except Exception as exc:
            self.error_message = "重新截图失败：%s" % exc
            try:
                self.root.deiconify()
                self.root.update()
            except Exception:
                pass
            self._restore_window()
            self._run_dialog(
                messagebox.showerror,
                "截图失败",
                "无法重新截屏：\n%s" % exc,
            )
            self._quit(1)
            return

        self.image = image
        self.origin = (int(origin[0]), int(origin[1]))
        try:
            self.root.deiconify()
            self.root.update_idletasks()
        except Exception:
            pass
        self._restore_window()
        self._render_image()
        self._show_instruction(self.IDLE_HINT)
        self._notice("已重新截屏，可以框选下一个模板", "info")
        self._refocus()

    def _restore_window(self) -> None:
        """重新截图后恢复全屏/置顶/焦点。"""
        try:
            if self.window_is_fullscreen:
                self.root.attributes("-fullscreen", True)
            self.root.attributes("-topmost", True)
            self.root.lift()
        except Exception:
            pass

    def _quit(self, exit_code: int = 0) -> None:
        if exit_code > self.exit_code:
            self.exit_code = exit_code
        if self._closed:
            return
        self._closed = True
        try:
            self.root.quit()
        except Exception:
            pass

    # ----- 底部提示条 -----------------------------------------------------
    def _notice(self, text: str, level: str = "info", duration_ms: int = 2800) -> None:
        """在窗口底部显示一条临时提示（不阻塞操作）。"""
        self._cancel_notice()
        colors = {
            "info": ("#cfe9ff", "#101c26"),
            "warn": ("#ffd18a", "#3a2a12"),
            "error": ("#ff9d9d", "#3a1414"),
        }.get(level, ("#cfe9ff", "#101c26"))
        pad_x = self._px(9)
        pad_y = self._px(4)
        try:
            text_item = self.canvas.create_text(
                self.view_w // 2,
                self.view_h - self._px(48),
                text=text,
                fill=colors[0],
                font=(FONT_FAMILY, 10, "bold"),
                justify="center",
                tags=("notice",),
            )
            bbox = self.canvas.bbox(text_item)
            if bbox is not None:
                self.canvas.create_rectangle(
                    bbox[0] - pad_x,
                    bbox[1] - pad_y,
                    bbox[2] + pad_x,
                    bbox[3] + pad_y,
                    fill=colors[1],
                    outline=colors[0],
                    width=1,
                    tags=("notice",),
                )
                self.canvas.tag_raise(text_item)
            self._notice_job = self.root.after(max(600, int(duration_ms)), self._clear_notice)
        except Exception:
            self._notice_job = None

    def _cancel_notice(self) -> None:
        if self._notice_job is not None:
            try:
                self.root.after_cancel(self._notice_job)
            except Exception:
                pass
            self._notice_job = None
        try:
            self.canvas.delete("notice")
        except Exception:
            pass

    def _clear_notice(self) -> None:
        self._notice_job = None
        try:
            self.canvas.delete("notice")
        except Exception:
            pass


def pick_region(
    image,
    origin=(0, 0),
    outdir=None,
    default_name=None,
    delay: float = DEFAULT_DELAY,
    source_is_file: bool = False,
) -> PickResult:
    """创建全屏框选窗口并进入 Tk 事件循环，返回保存记录与退出码。

    image 为待框选的 PIL 图片；origin 是图片左上角对应的屏幕物理坐标。
    窗口关闭（保存完最后一个模板、Esc 退出或出错）后返回。
    """
    if tk is None or messagebox is None or ImageTk is None:
        raise RuntimeError("图形界面不可用，无法进入框选流程")

    root = tk.Tk()
    picker = None
    try:
        root.withdraw()
        _apply_tk_scaling(root)
        picker = TemplatePicker(
            root=root,
            image=image,
            origin=origin,
            outdir=outdir if outdir is not None else PROJECT_ROOT / DEFAULT_OUTDIR,
            default_name=default_name,
            delay=delay,
            source_is_file=source_is_file,
        )
        root.deiconify()
        root.update_idletasks()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        root.lift()
        root.focus_force()
        root.mainloop()
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    if picker is None:
        return PickResult(records=[], exit_code=1, error_message="框选窗口初始化失败")
    return PickResult(
        records=list(picker.saved_records),
        exit_code=picker.exit_code,
        error_message=picker.error_message,
    )


# ---------------------------------------------------------------------------
# 隐藏自检模式（无 GUI）
# ---------------------------------------------------------------------------
def run_selftest(args) -> int:
    """--selftest：不打开任何窗口，用 --from-file 图片 + 指定坐标走一遍裁剪、保存、回读校验。

    用法：python tools/capture_template.py --selftest --from-file 图片.png --selftest-box 100,200,420,280
    不给 --selftest-box 时自动取图片中央的一块区域。
    """
    if _PIL_IMPORT_ERROR is not None:
        _safe_print("[selftest] 缺少 Pillow：%s" % _PIL_IMPORT_ERROR)
        return 1
    if not args.from_file:
        _safe_print("[selftest] 必须同时指定 --from-file <图片>")
        return 1

    try:
        image = load_image_file(args.from_file)
    except Exception as exc:
        _safe_print("[selftest] 图片打不开：%s" % exc)
        return 1

    if args.selftest_box:
        try:
            box = parse_box_text(args.selftest_box)
        except ValueError as exc:
            _safe_print("[selftest] 坐标无效：%s" % exc)
            return 1
    else:
        image_width, image_height = image.size
        box_w = min(240, max(MIN_SELECTION, image_width // 3))
        box_h = min(120, max(MIN_SELECTION, image_height // 4))
        left = max(0, (image_width - box_w) // 2)
        top = max(0, (image_height - box_h) // 2)
        box = (left, top, left + box_w, top + box_h)

    try:
        box = normalize_box(box, image.size)
    except ValueError as exc:
        _safe_print("[selftest] %s" % exc)
        return 1

    width = box[2] - box[0]
    height = box[3] - box[1]
    if width < MIN_SELECTION or height < MIN_SELECTION:
        _safe_print(
            "[selftest] 选框 %d×%d 太小，宽高至少 %d" % (width, height, MIN_SELECTION)
        )
        return 1

    _safe_print(
        "[selftest] 图片 %d×%d，选框 %d×%d @ (%d, %d)"
        % (image.size[0], image.size[1], width, height, box[0], box[1])
    )

    outdir = resolve_output_dir(args.outdir)
    name = args.name or "selftest_template"
    try:
        record = save_crop(image, box, outdir, name, (0, 0))
    except Exception as exc:
        _safe_print("[selftest] 保存失败：%s" % exc)
        return 1

    # 回读校验：文件必须存在、能打开、尺寸与记录一致
    try:
        with Image.open(record["saved"]) as saved_image:
            saved_image.load()
            if list(saved_image.size) != list(record["size"]):
                raise ValueError(
                    "回读尺寸 %s 与记录 %s 不一致" % (saved_image.size, record["size"])
                )
    except Exception as exc:
        _safe_print("[selftest] 结果校验失败：%s" % exc)
        return 1

    emit_json(record)
    emit_json({"saved_count": 1})
    return 0


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="capture_template.py",
        description="截图模板工具：全屏框选屏幕上的按钮区域，保存为图像模板 PNG。",
        epilog=(
            "使用示例：\n"
            "  python tools/capture_template.py\n"
            "  python tools/capture_template.py --delay 3 --outdir templates/hoyoplay --name start_button\n"
            "  python tools/capture_template.py --from-file _scratch_launcher.png\n"
            "\n说明：\n"
            "  * 启动后先倒计时，请利用这段时间把游戏 / 启动器切到前台。\n"
            "  * 截屏按物理像素工作，坐标原点为主屏左上角；多显示器时只显示与框选主屏。\n"
            "  * 鼠标左键拖拽框选，至少 8×8 像素；超过 800×800 会提示可能过大但仍可保存。\n"
            "  * 保存后输出一行 JSON：{\"saved\": 绝对路径, \"size\": [宽, 高], \"origin\": [x, y]}。\n"
            "  * 拖拽/确认时按 Esc 取消当前选框，空闲时按 Esc 退出；退出时输出 {\"saved_count\": N}。\n"
            "  * 使用 --from-file 时，origin 以图片左上角为原点（不是屏幕坐标）。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--outdir",
        default=DEFAULT_OUTDIR,
        help="模板输出目录；相对路径基于脚本所在项目根目录（默认：templates）",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="默认文件名（不含扩展名，保存时仍可修改）",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY,
        help="截屏前倒计时秒数，给用户时间切换窗口（默认：2）",
    )
    parser.add_argument(
        "--from-file",
        default=None,
        metavar="PNG",
        help="不截屏，直接从已有 PNG 图片框选（相对路径基于当前工作目录）",
    )
    # 隐藏的自检参数：不打开 GUI，只验证裁剪 + 保存逻辑
    parser.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--selftest-box", default="", metavar="x1,y1,x2,y2", help=argparse.SUPPRESS)
    return parser


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        delay = float(args.delay)
    except (TypeError, ValueError):
        parser.error("--delay 需要是数字")
        return 2
    if delay < 0:
        parser.error("--delay 不能为负数")

    # 隐藏自检模式：完全无 GUI，先于 DPI / Tk 相关逻辑返回
    if args.selftest:
        return run_selftest(args)

    saved_count = 0
    try:
        # 第一件事做 DPI 感知，保证后续截图和鼠标坐标都是物理像素
        dpi_mode = enable_dpi_awareness()
        _safe_print("[信息] DPI 感知模式：%s" % dpi_mode)

        if _PIL_IMPORT_ERROR is not None:
            show_error(
                "缺少 Pillow 依赖",
                "未安装 Pillow，无法截屏或保存 PNG。\n\n请先在命令行执行：\n    python -m pip install Pillow",
            )
            return 1
        if tk is None or messagebox is None or simpledialog is None or ImageTk is None:
            detail = _TK_IMPORT_ERROR or _IMAGETK_IMPORT_ERROR or "原因未知"
            show_error(
                "图形界面不可用",
                "无法加载 tkinter 或 Pillow.ImageTk：\n%s\n\n请使用带 tcl/tk 组件的官方 Python 安装包。" % detail,
            )
            return 1

        outdir = resolve_output_dir(args.outdir)
        source_is_file = bool(args.from_file)

        # 关键：截图（或读取图片）必须在创建 Tk 框选窗口之前完成，
        # 否则全屏窗口会挡住目标，模板里就会拍到工具自己。
        try:
            if source_is_file:
                image = load_image_file(args.from_file)
                origin = (0, 0)
            else:
                countdown(delay)
                image, origin = grab_screen()
        except Exception as exc:
            title = "图片打不开" if source_is_file else "截图失败"
            show_error(title, str(exc))
            return 1

        result = pick_region(
            image=image,
            origin=origin,
            outdir=outdir,
            default_name=args.name,
            delay=delay,
            source_is_file=source_is_file,
        )
        saved_count = len(result.records)
        if result.error_message:
            _safe_print("[错误] %s" % result.error_message)
        return result.exit_code

    except KeyboardInterrupt:
        _safe_print("[信息] 已取消（Ctrl+C）")
        return 130
    except Exception:
        import traceback

        _safe_print(traceback.format_exc())
        show_error("程序异常", "程序遇到未处理的错误，详情见控制台输出。")
        return 1
    finally:
        # 需求：退出时打印 {"saved_count": N}（无论正常退出还是出错）
        emit_json({"saved_count": saved_count})


if __name__ == "__main__":
    sys.exit(main())
