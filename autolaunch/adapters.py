"""把 win32 / capture 封装成 Engine 需要的环境接口（真实环境实现）。"""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime
from typing import Any, Iterable

import numpy as np

from . import capture, gamefinder, win32
from .config import AppConfig, Config


class RealEnv:
    """真实桌面环境。"""

    dry_run = False

    def __init__(self, cfg: Config, logger) -> None:
        self.cfg = cfg
        self.log = logger
        self._origin = capture.screen_origin()
        self._warned_black = False
        self._black_warned_at = 0.0

    # ---- 时间

    def now(self) -> datetime:
        return datetime.now().astimezone()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds and seconds > 0:
            time.sleep(float(seconds))

    # ---- 屏幕

    def grab(self) -> np.ndarray:
        frame = capture.grab()
        if not self._warned_black and capture.is_black_frame(frame):
            self._warned_black = True
            self._black_warned_at = self.monotonic()
            self.log.warning(
                "截图几乎是全黑：如果游戏是「独占全屏」，请改成窗口化或无边框窗口，否则无法识别按钮"
            )
        return frame

    def origin(self) -> tuple[int, int]:
        return self._origin

    # ---- 输入

    def click(self, x: int, y: int) -> None:
        win32.click(int(x), int(y), restore_cursor=self.cfg.mouse.restore_cursor,
                    settle=self.cfg.mouse.settle)

    def press(self, key: str) -> None:
        win32.press_key(key)

    def focus(self, hwnd: int) -> bool:
        return win32.focus_window(int(hwnd))

    def foreground_hwnd(self) -> int:
        return int(win32.user32.GetForegroundWindow() or 0)

    def cursor_position(self) -> tuple[int, int]:
        return win32.cursor_position()

    # ---- 窗口/进程

    def find_windows(self, app: AppConfig) -> list[win32.WindowInfo]:
        return win32.find_windows(
            title_contains=app.window_title_contains,
            title_regex=app.window_title_regex,
            class_contains=app.window_class_contains,
            exe_names=app.window_exe_names,
        )

    def running(self, names: Iterable[str]) -> dict[str, list[int]]:
        return win32.running_processes(list(names))

    def launch(self, app: AppConfig) -> None:
        if app.launch_command:
            self.log.info("执行命令: %s", app.launch_command)
            cwd = gamefinder.normalize_path(app.launch_cwd)
            subprocess.Popen(app.launch_command, shell=True,
                             cwd=cwd if cwd and os.path.isdir(cwd) else None,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
            return
        if app.launch_uri:
            self.log.info("打开 URI: %s", app.launch_uri)
            os.startfile(app.launch_uri)  # type: ignore[attr-defined]
            return
        if not app.launch_path:
            raise gamefinder.GameNotFoundError(
                "apps.%s 没有配置 launch.path / launch.uri / launch.command" % app.key)
        # 路径可能来自另一台电脑（换盘符/换目录），这里做最后一道保险：
        # 配置路径无效就自动查找，并保证 cwd 是真实存在的目录（否则报 WinError 267）
        install = gamefinder.ensure_launch_install(app, log=self.log)
        cwd = gamefinder.usable_cwd(app.launch_cwd, install.exe)
        self.log.info("启动程序: %s（工作目录: %s）", install.exe, cwd)
        try:
            subprocess.Popen(
                [install.exe] + [str(a) for a in app.launch_args],
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror == 740:
                raise RuntimeError(
                    "启动游戏需要管理员权限：请用桌面/开始菜单的 FUS 快捷方式（会自动提权），"
                    "或右键「以管理员身份运行」") from exc
            if winerror == 267:
                raise RuntimeError(
                    "启动路径或工作目录无效（WinError 267）：%s，游戏可能被移动了，"
                    "请在界面点「自动查找」重新定位" % install.exe) from exc
            raise

    def terminate(self, pids: Iterable[int]) -> list[int]:
        return win32.terminate_pids(list(pids))

    # ---- 杂项

    def failsafe(self) -> str | None:
        if not self.cfg.flow.failsafe:
            return None
        x, y = win32.cursor_position()
        if abs(x) <= 2 and abs(y) <= 2:
            return "鼠标被移动到屏幕左上角"
        if win32.is_key_pressed("f9"):
            return "按下了 F9"
        return None

    def keep_awake(self, enable: bool) -> None:
        win32.keep_awake(enable)

    def beep(self, times: int = 1) -> None:
        win32.beep(times)

    def set_title(self, text: str) -> None:
        win32.set_console_title(text)


class DryRunEnv:
    """演示/排查模式：只读不写——不启动、不点击、不按键、不结束进程。"""

    dry_run = True

    def __init__(self, inner: RealEnv, logger) -> None:
        self.inner = inner
        self.log = logger
        self.clicked: list[tuple[int, int]] = []
        self.pressed: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def now(self) -> datetime:
        return self.inner.now()

    def monotonic(self) -> float:
        return self.inner.monotonic()

    def sleep(self, seconds: float) -> None:
        self.inner.sleep(seconds)

    def grab(self) -> np.ndarray:
        return self.inner.grab()

    def origin(self) -> tuple[int, int]:
        return self.inner.origin()

    def click(self, x: int, y: int) -> None:
        self.log.info("[演示模式] 本该点击 (%d, %d)", x, y)
        self.clicked.append((int(x), int(y)))

    def press(self, key: str) -> None:
        self.log.info("[演示模式] 本该按键 %s", key)
        self.pressed.append(key)

    def focus(self, hwnd: int) -> bool:
        self.log.info("[演示模式] 本该聚焦窗口 0x%08X", int(hwnd))
        return True

    def foreground_hwnd(self) -> int:
        return self.inner.foreground_hwnd()

    def launch(self, app: AppConfig) -> None:
        self.log.info("[演示模式] 本该启动程序: %s", app.launch_path or app.launch_uri or app.launch_command)

    def terminate(self, pids: Iterable[int]) -> list[int]:
        self.log.info("[演示模式] 本该结束进程: %s", list(pids))
        return []

    def keep_awake(self, enable: bool) -> None:
        return None

    def beep(self, times: int = 1) -> None:
        return None

    def set_title(self, text: str) -> None:
        return None
