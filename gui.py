"""FUS 图形界面。

功能：
- 选游戏（读取 config.json 的 apps）
- 设置开服时间（年/月/日/时/分/秒，按本机时区）
- 设置提前打开时间（秒/分钟）
- 设置循环点击间隔（秒）
- 开服后等待 N 秒（默认 300 秒，给着色器编译/加载留时间），然后截屏并 OCR 记录 UID
- 未开服时自动点掉弹窗、回开始界面继续循环；出现弹窗=没开服，无弹窗且开始按钮消失=已开服

启动方式：安装版双击桌面 FUS；源码版双击「启动FUS.bat」（自动提权）。
"""

from __future__ import annotations

import csv
import json
import logging
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from autolaunch import capture, gamefinder, ocr, paths, schedule, win32
from autolaunch.adapters import DryRunEnv, RealEnv
from autolaunch.config import ConfigError, load_config, refresh_warnings
from autolaunch.engine import Engine

paths.ensure_user_files()
CONFIG_PATH = paths.user_config_path()
SETTINGS_PATH = paths.user_settings_path()
RECORDS_DIR = paths.user_records_dir()

DEFAULT_POST_WAIT = 300          # 开服后等待多久再截屏（秒），给着色器编译留时间
DEFAULT_POPUP_WAIT = 12          # 点击后多少秒内没有弹窗，就认为已开服
OCR_RETRIES = 3
OCR_RETRY_INTERVAL = 10


def _format_seconds(total: int) -> str:
    minutes, seconds = divmod(max(0, int(total)), 60)
    return "%d 分 %d 秒" % (minutes, seconds)


class QueueLogHandler(logging.Handler):
    """把引擎日志塞进 Tk 队列，由主线程刷新到界面。"""

    def __init__(self, message_queue: queue.Queue) -> None:
        super().__init__()
        self.message_queue = message_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.message_queue.put(("log", self.format(record)))
        except Exception:  # pragma: no cover
            pass


class GuiApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("FUS")
        self.geometry("1040x780")
        self.minsize(920, 700)

        self.message_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.running = False
        self.base_config = None
        self.config_error = ""
        self.last_uid = ""
        self._detecting = False

        self.logger = logging.getLogger("autolaunch")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
        queue_handler = QueueLogHandler(self.message_queue)
        queue_handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        self.logger.addHandler(queue_handler)
        self.log_file = ""
        try:
            log_dir = paths.user_logs_dir()
            log_dir.mkdir(parents=True, exist_ok=True)
            self.log_file = str(log_dir / ("fus-gui-%s.log" % datetime.now().strftime("%Y%m%d-%H%M%S")))
            file_handler = logging.FileHandler(self.log_file, encoding="utf-8")
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
            self.logger.addHandler(file_handler)
        except OSError:
            self.log_file = ""

        self._load_config()
        self._build_ui()
        self._load_settings()
        self.after(150, self._poll_queue)
        self.after(800, self._startup_check_exe)  # 换电脑后配置路径可能失效，启动时自动修正
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        if self.config_error:
            self._append_log("配置错误：" + self.config_error)
            self._set_status("配置错误，请检查 config.json")
        else:
            self._append_log("FUS v%s 就绪。本机时区：%s" % (paths.APP_VERSION, schedule.describe_tz()))
            if self.log_file:
                self._append_log("日志文件：%s" % self.log_file)
            self._append_log("提示：游戏/启动器以管理员运行，请用「启动FUS.bat」或桌面/开始菜单快捷方式启动（会自动提权）。")

    # ------------------------------------------------------------ 配置/设置

    def _load_config(self) -> None:
        try:
            self.base_config = load_config(CONFIG_PATH)
        except ConfigError as exc:
            self.base_config = None
            self.config_error = str(exc)
        except Exception as exc:  # 配置文件损坏/权限问题等，别让界面起不来
            self.base_config = None
            self.config_error = "读取 config.json 失败：%s" % exc

    def _game_choices(self) -> list[str]:
        if not self.base_config:
            return []
        return ["%s｜%s" % (key, app.display_name) for key, app in self.base_config.apps.items()]

    @staticmethod
    def _game_key(choice: str) -> str:
        return choice.split("｜", 1)[0].strip()

    def _default_settings(self) -> dict:
        if self.base_config:
            target_dt = self.base_config.target_dt
            game = self.base_config.target
            pre = int(self.base_config.pre_launch_seconds)
            interval = float(self.base_config.flow.click_interval)
        else:
            target_dt = schedule.local_now().replace(microsecond=0)
            game = ""
            pre = 300
            interval = 3.0
        return {
            "game": game,
            "exe_override": "",
            "year": target_dt.year, "month": target_dt.month, "day": target_dt.day,
            "hour": target_dt.hour, "minute": target_dt.minute, "second": target_dt.second,
            "pre_value": pre, "pre_unit": "秒",
            "interval": interval,
            "post_wait": DEFAULT_POST_WAIT,
            "dry_run": False,
        }

    def _load_settings(self) -> None:
        settings = self._default_settings()
        try:
            if SETTINGS_PATH.exists():
                saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                settings.update({k: v for k, v in saved.items() if k in settings})
        except Exception:
            pass
        self._apply_settings(settings)

    def _apply_settings(self, settings: dict) -> None:
        choices = self._game_choices()
        display = ""
        for choice in choices:
            if self._game_key(choice) == settings.get("game"):
                display = choice
                break
        if display:
            self.game_combo.set(display)
        self.year_var.set(str(settings.get("year", 2026)))
        self.month_var.set(str(settings.get("month", 12)))
        self.day_var.set(str(settings.get("day", 4)))
        self.hour_var.set(str(settings.get("hour", 10)))
        self.minute_var.set(str(settings.get("minute", 0)))
        self.second_var.set(str(settings.get("second", 0)))
        self.pre_var.set(str(settings.get("pre_value", 300)))
        self.pre_unit_var.set(settings.get("pre_unit", "秒"))
        self.interval_var.set(str(settings.get("interval", 3)))
        self.post_wait_var.set(str(settings.get("post_wait", DEFAULT_POST_WAIT)))
        self.dry_run_var.set(bool(settings.get("dry_run", False)))
        self._on_game_change()
        # 上次（或换电脑前）选的 exe 只对当时那个游戏有效
        override = settings.get("exe_override") or ""
        if override and settings.get("game") == self._game_key(self.game_combo.get()):
            self.exe_var.set(override)

    def _collect_settings(self) -> dict:
        if not self.base_config:
            raise ValueError(self.config_error or "config.json 不可用")
        game = self._game_key(self.game_combo.get())
        if not game:
            raise ValueError("请先选择游戏")
        try:
            year = int(self.year_var.get())
            month = int(self.month_var.get())
            day = int(self.day_var.get())
            hour = int(self.hour_var.get())
            minute = int(self.minute_var.get())
            second = int(self.second_var.get())
            target_dt = datetime(year, month, day, hour, minute, second).astimezone()
        except ValueError as exc:
            raise ValueError("时间格式不正确：%s" % exc)
        pre_value = int(float(self.pre_var.get() or 0))
        unit = self.pre_unit_var.get()
        pre_seconds = pre_value * (60 if unit == "分钟" else 1)
        interval = float(self.interval_var.get() or 3)
        post_wait = int(float(self.post_wait_var.get() or DEFAULT_POST_WAIT))
        if interval < 0.1:
            raise ValueError("循环间隔至少 0.1 秒")
        if pre_seconds < 0:
            raise ValueError("提前打开时间不能为负数")
        if post_wait < 0:
            raise ValueError("开服后等待时间不能为负数")
        return {
            "game": game,
            "exe_override": self.exe_var.get().strip(),
            "year": year, "month": month, "day": day,
            "hour": hour, "minute": minute, "second": second,
            "pre_value": pre_value, "pre_unit": unit,
            "interval": interval,
            "post_wait": post_wait,
            "dry_run": bool(self.dry_run_var.get()),
            "target_dt": target_dt,
        }

    def _save_settings(self, settings: dict) -> None:
        data = {k: v for k, v in settings.items() if k != "target_dt"}
        try:
            SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        except OSError as exc:
            self._append_log("保存界面设置失败：%s" % exc)

    # ------------------------------------------------------------ 界面

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        for theme in ("vista", "winnative", "clam"):
            try:
                style.theme_use(theme)
                break
            except tk.TclError:
                continue
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Warn.TLabel", foreground="#b00020")
        style.configure("Uid.TLabel", font=("Consolas", 20, "bold"), foreground="#0a7a2f")

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="FUS", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="   自动开服 · 自动登录 · UID 记录", style="Hint.TLabel").pack(side="left")
        self.admin_label = ttk.Label(header, text="", style="Hint.TLabel")
        self.admin_label.pack(side="right")
        self.admin_button = ttk.Button(header, text="以管理员身份重启", command=self._relaunch_admin)
        if win32.is_elevated():
            self.admin_label.configure(text="管理员权限：已获得")
        else:
            self.admin_label.configure(text="当前未提权（点击管理员运行的游戏会失败）",
                                       style="Warn.TLabel")
            self.admin_button.pack(side="right", padx=6)

        # 游戏 / 程序
        game_frame = ttk.LabelFrame(outer, text="游戏 / 程序", padding=8)
        game_frame.pack(fill="x", pady=(10, 4))
        ttk.Label(game_frame, text="选择游戏").grid(row=0, column=0, sticky="w")
        self.game_combo = ttk.Combobox(game_frame, values=self._game_choices(),
                                       state="readonly", width=44)
        self.game_combo.grid(row=0, column=1, sticky="w", padx=(6, 14))
        self.game_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_game_change())
        ttk.Label(game_frame, text="启动程序").grid(row=0, column=2, sticky="w")
        self.exe_var = tk.StringVar()
        ttk.Entry(game_frame, textvariable=self.exe_var, width=58).grid(
            row=0, column=3, columnspan=2, sticky="we", padx=(6, 6))
        ttk.Button(game_frame, text="浏览…", command=self._browse_exe).grid(
            row=0, column=5, sticky="e")
        ttk.Button(game_frame, text="自动查找", command=self._auto_find_exe_clicked).grid(
            row=0, column=6, sticky="e", padx=(4, 0))
        game_frame.columnconfigure(3, weight=1)

        # 开服时间
        time_frame = ttk.LabelFrame(outer, text="开服时间（按本机时区）", padding=8)
        time_frame.pack(fill="x", pady=4)
        self.year_var = tk.StringVar()
        self.month_var = tk.StringVar()
        self.day_var = tk.StringVar()
        self.hour_var = tk.StringVar()
        self.minute_var = tk.StringVar()
        self.second_var = tk.StringVar()
        fields = [
            ("年", self.year_var, 2000, 2100, 5),
            ("月", self.month_var, 1, 12, 3),
            ("日", self.day_var, 1, 31, 3),
            ("时", self.hour_var, 0, 23, 3),
            ("分", self.minute_var, 0, 59, 3),
            ("秒", self.second_var, 0, 59, 3),
        ]
        column = 0
        for label, var, low, high, width in fields:
            ttk.Spinbox(time_frame, from_=low, to=high, textvariable=var,
                        width=width, justify="center").grid(row=0, column=column, sticky="w")
            ttk.Label(time_frame, text=label).grid(row=0, column=column + 1, padx=(2, 10))
            column += 2
        ttk.Button(time_frame, text="填入默认开服时间",
                   command=self._fill_default_time).grid(row=0, column=column + 1, padx=8)
        self.tz_hint = ttk.Label(
            time_frame,
            text="公告若是 UTC+8 的 09:00，本机（UTC+9）要填 10:00；也可直接按本机时间填。",
            style="Hint.TLabel")
        self.tz_hint.grid(row=1, column=0, columnspan=column + 2, sticky="w", pady=(6, 0))

        # 时序参数
        timing_frame = ttk.LabelFrame(outer, text="时序", padding=8)
        timing_frame.pack(fill="x", pady=4)
        ttk.Label(timing_frame, text="提前打开").grid(row=0, column=0, sticky="w")
        self.pre_var = tk.StringVar()
        ttk.Spinbox(timing_frame, from_=0, to=86400, textvariable=self.pre_var,
                    width=7, justify="center").grid(row=0, column=1, padx=(6, 4))
        self.pre_unit_var = tk.StringVar(value="秒")
        ttk.Combobox(timing_frame, textvariable=self.pre_unit_var, values=["秒", "分钟"],
                     state="readonly", width=5).grid(row=0, column=2, padx=(0, 20))
        ttk.Label(timing_frame, text="循环点击间隔").grid(row=0, column=3, sticky="w")
        self.interval_var = tk.StringVar()
        ttk.Spinbox(timing_frame, from_=0.5, to=3600, increment=0.5,
                    textvariable=self.interval_var, width=7,
                    justify="center").grid(row=0, column=4, padx=(6, 2))
        ttk.Label(timing_frame, text="秒").grid(row=0, column=5, padx=(0, 20))
        ttk.Label(timing_frame, text="开服后等待").grid(row=0, column=6, sticky="w")
        self.post_wait_var = tk.StringVar()
        ttk.Spinbox(timing_frame, from_=0, to=7200, textvariable=self.post_wait_var,
                    width=7, justify="center").grid(row=0, column=7, padx=(6, 2))
        ttk.Label(timing_frame, text="秒（默认 300，给着色器编译留时间）").grid(
            row=0, column=8, sticky="w")

        # 操作
        action_frame = ttk.Frame(outer)
        action_frame.pack(fill="x", pady=(8, 4))
        self.start_button = ttk.Button(action_frame, text="开始任务", command=self._start_task)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(action_frame, text="停止", command=self._stop_task,
                                      state="disabled")
        self.stop_button.pack(side="left", padx=8)
        ttk.Button(action_frame, text="检查当前识别", command=self._check_once).pack(side="left")
        ttk.Button(action_frame, text="打开记录目录", command=self._open_records).pack(
            side="left", padx=8)
        self.dry_run_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(action_frame, text="演示模式（只识别，不点击）",
                        variable=self.dry_run_var).pack(side="left", padx=8)
        self.status_var = tk.StringVar(value="待机")
        ttk.Label(action_frame, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 10, "bold")).pack(side="right")

        # UID 展示
        uid_frame = ttk.LabelFrame(outer, text="本次记录的 UID", padding=8)
        uid_frame.pack(fill="x", pady=4)
        self.uid_var = tk.StringVar(value="--")
        ttk.Label(uid_frame, textvariable=self.uid_var, style="Uid.TLabel").pack(side="left")
        self.uid_file_var = tk.StringVar(value="")
        ttk.Label(uid_frame, textvariable=self.uid_file_var, style="Hint.TLabel").pack(
            side="left", padx=12)

        # 日志
        log_frame = ttk.LabelFrame(outer, text="运行日志", padding=6)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text = tk.Text(log_frame, height=16, wrap="word", state="disabled",
                                bg="#111418", fg="#d7dde3", insertbackground="#d7dde3",
                                font=("Consolas", 9))
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    # ------------------------------------------------------------ 界面回调

    def _on_game_change(self) -> None:
        if not self.base_config:
            return
        key = self._game_key(self.game_combo.get())
        app = self.base_config.apps.get(key)
        if app:
            self.exe_var.set(app.launch_path or "")
        # 配置里记的可能是另一台电脑的路径，切换游戏后自动检查一次
        self.after(150, lambda: self._auto_detect_if_invalid(manual=False))

    def _browse_exe(self) -> None:
        path = filedialog.askopenfilename(
            title="选择要启动的程序", filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")])
        if path:
            self.exe_var.set(path)
            try:
                self._save_settings(self._collect_settings())
            except (ValueError, OSError):
                pass

    # ------------------------------------------------------------ 自动查找游戏目录

    def _startup_check_exe(self) -> None:
        """启动时检查一次：配置的 exe 在这台电脑上不存在就自动找。"""
        if self._detecting or self.running:
            return
        if not self.base_config:
            return
        text = self.exe_var.get().strip()
        if text and gamefinder.is_valid_exe(text):
            return
        if not text:
            key = self._game_key(self.game_combo.get())
            app = self.base_config.apps.get(key)
            text = (app.launch_path if app else "") or ""
        reason = "配置的启动程序不存在：%s" % text if text else "还没有设置启动程序"
        self._append_log("%s，正在自动查找游戏目录…" % reason)
        self._auto_find_exe(manual=False)

    def _auto_detect_if_invalid(self, manual: bool = False) -> None:
        if self._detecting or self.running:
            return
        text = self.exe_var.get().strip()
        if text and gamefinder.is_valid_exe(text):
            return
        self._auto_find_exe(manual=manual)

    def _auto_find_exe_clicked(self) -> None:
        self._auto_find_exe(manual=True)

    def _auto_find_exe(self, manual: bool = False) -> None:
        if self._detecting or self.running:
            return
        if not self.base_config:
            if manual:
                messagebox.showerror("无法查找",
                                     "配置文件不可用：%s" % (self.config_error or "config.json"))
            return
        key = self._game_key(self.game_combo.get())
        app = self.base_config.apps.get(key)
        if app is None:
            if manual:
                messagebox.showerror("无法查找", "请先选择游戏")
            return
        self._detecting = True
        self._set_status("正在查找游戏目录…")

        def worker() -> None:
            try:
                detection = gamefinder.detect_app(app)
                payload = {
                    "app": app.display_name,
                    "manual": manual,
                    "install": detection.install.as_dict() if detection.install else None,
                    "attempts": detection.attempts,
                }
            except Exception as exc:  # noqa: BLE001 - 界面线程不能被拖垮
                payload = {"app": app.display_name, "manual": manual,
                           "install": None, "attempts": [], "error": str(exc)}
            self.message_queue.put(("detected", payload))

        threading.Thread(target=worker, daemon=True).start()

    def _on_detected(self, payload: dict) -> None:
        self._detecting = False
        name = payload.get("app") or "游戏"
        install = payload.get("install")
        if install:
            self.exe_var.set(install["exe"])
            self._append_log("已找到「%s」的启动程序：%s（来源：%s）"
                             % (name, install["exe"], install.get("source") or "自动查找"))
            self._set_status("已找到游戏目录")
            try:
                self._save_settings(self._collect_settings())
            except (ValueError, OSError) as exc:
                self._append_log("保存界面设置失败：%s" % exc)
            return
        for line in payload.get("attempts") or []:
            self._append_log("  · %s" % line)
        if payload.get("error"):
            self._append_log("自动查找出错：%s" % payload["error"])
        self._append_log("没有找到「%s」的启动程序。" % name)
        self._set_status("自动查找未找到，请手动选择 exe")
        if payload.get("manual"):
            messagebox.showwarning(
                "自动查找失败",
                "没有找到「%s」的启动程序。\n请点「浏览…」手动选择游戏的 exe 文件。"
                % name)

    def _fill_default_time(self) -> None:
        settings = self._default_settings()
        self.year_var.set(str(settings["year"]))
        self.month_var.set(str(settings["month"]))
        self.day_var.set(str(settings["day"]))
        self.hour_var.set(str(settings["hour"]))
        self.minute_var.set(str(settings["minute"]))
        self.second_var.set(str(settings["second"]))

    def _open_records(self) -> None:
        RECORDS_DIR.mkdir(exist_ok=True)
        try:
            os.startfile(str(RECORDS_DIR))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))

    def _relaunch_admin(self) -> None:
        if win32.is_elevated():
            return
        if not messagebox.askyesno("申请管理员权限",
                                   "会弹出 UAC 授权窗口，请选择「是」。是否继续？"):
            return
        try:  # 提权重启后保持刚才填的参数
            self._save_settings(self._collect_settings())
        except Exception:
            pass
        if paths.is_frozen():
            ok = win32.relaunch_elevated([], cwd=str(paths.resource_dir()))
        else:
            ok = win32.relaunch_elevated([str(paths.project_root() / "gui.py")],
                                         cwd=str(paths.project_root()))
        if ok:
            self.destroy()
        else:
            messagebox.showerror("提权失败",
                                 "未能获得管理员权限。请右键「启动FUS.bat」→ 以管理员身份运行，"
                                 "或使用桌面/开始菜单里的 FUS 快捷方式。")

    # ------------------------------------------------------------ 任务控制

    def _set_running(self, running: bool) -> None:
        self.running = running
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def _start_task(self) -> None:
        if self.running:
            return
        try:
            settings = self._collect_settings()
        except ValueError as exc:
            messagebox.showerror("参数错误", str(exc))
            return
        target_dt = settings["target_dt"]
        if target_dt < schedule.local_now():
            if not messagebox.askyesno("时间已过",
                                       "开服时间 %s 已经过去，是否立即开始？"
                                       % schedule.format_dt(target_dt)):
                return
        if not settings["dry_run"] and not win32.is_elevated():
            if messagebox.askyesno("需要管理员权限",
                                   "目标游戏/启动器以管理员身份运行，脚本也必须提权才能点击。\n"
                                   "现在以管理员身份重启本程序？"):
                self._relaunch_admin()
            return
        self._save_settings(settings)
        self.stop_event.clear()
        self.uid_var.set("--")
        self.uid_file_var.set("")
        self._set_running(True)
        self._set_status("准备中…")
        self._append_log("=" * 70)
        self._append_log("开始任务：%s，开服时间 %s（本机时区），提前 %d 秒，循环间隔 %.1f 秒"
                         % (self._game_key(self.game_combo.get()),
                            schedule.format_dt(target_dt),
                            settings["pre_value"] * (60 if settings["pre_unit"] == "分钟" else 1),
                            settings["interval"]))
        self.worker = threading.Thread(target=self._worker_main, args=(settings,), daemon=True)
        self.worker.start()

    def _stop_task(self) -> None:
        if not self.running:
            return
        self.stop_event.set()
        self._set_status("正在停止…")
        self._append_log("收到停止指令，正在安全停止…")

    def _check_once(self) -> None:
        if self.running:
            return

        def worker() -> None:
            try:
                cfg = load_config(CONFIG_PATH)
                cfg.target = self._game_key(self.game_combo.get())
                if self.exe_var.get().strip():
                    cfg.app.launch_path = self.exe_var.get().strip()
                refresh_warnings(cfg)
                logger = self.logger
                logger.info("检查当前画面识别（方案：%s）", cfg.app.display_name)
                env = RealEnv(cfg, logger)
                matches = Engine(cfg, logger, env).scan_once().matches
                if matches:
                    for match in matches:
                        logger.info("识别到：%s", match)
                else:
                    logger.warning("没有识别到任何模板。可运行 python main.py --doctor 看标注截图")
            except Exception as exc:
                self.message_queue.put(("log", "检查失败：%s" % exc))

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------ 后台任务

    def _build_runtime_config(self, settings: dict):
        cfg = load_config(CONFIG_PATH)
        game = settings["game"]
        if game not in cfg.apps:
            raise ConfigError("config.json 里没有方案 %r" % game)
        cfg.target = game
        if settings.get("exe_override"):
            cfg.app.launch_path = settings["exe_override"]
        cfg.target_dt = settings["target_dt"]
        cfg.pre_launch_seconds = settings["pre_value"] * (60 if settings["pre_unit"] == "分钟" else 1)
        cfg.flow.click_interval = settings["interval"]
        cfg.flow.assume_entered_seconds = DEFAULT_POPUP_WAIT
        if cfg.flow.result_wait < 2.0:
            cfg.flow.result_wait = 2.0
        # 换电脑/换游戏目录后配置里的路径可能失效：开跑前自动修正
        try:
            install = gamefinder.resolve_target(cfg, self.logger)
        except gamefinder.GameNotFoundError as exc:
            for line in exc.attempts:
                self.logger.warning("  · %s", line)
            raise
        if install is not None and install.source != gamefinder.CONFIG_SOURCE:
            self.message_queue.put(("exe", install.exe))
        refresh_warnings(cfg)
        return cfg

    def _worker_main(self, settings: dict) -> None:
        logger = self.logger
        try:
            cfg = self._build_runtime_config(settings)
            self.message_queue.put(("status", "同步本机时钟…"))
            if cfg.check_clock:
                measured = schedule.measure_clock_offset(timeout=1.0)
                if measured:
                    cfg.clock_offset_seconds = measured["offset"]
                    logger.info("NTP 校时：偏差 %+.3f 秒（%s）",
                                measured["offset"], measured["server"])
            env = RealEnv(cfg, logger)
            if settings.get("dry_run"):
                env = DryRunEnv(env, logger)
                logger.warning("演示模式：只识别，不会真的点击/启动")
            engine = Engine(cfg, logger, env, stop_event=self.stop_event)
            result = engine.run()
            if result.reason != "success":
                self.message_queue.put(("done", result.reason))
                return
            self._record_uid(cfg, env, settings)
            self.message_queue.put(("done", "stopped" if self.stop_event.is_set() else "success"))
        except gamefinder.GameNotFoundError as exc:
            for line in exc.attempts:
                logger.warning("  · %s", line)
            logger.error("找不到启动程序：%s", exc)
            self.message_queue.put(("error", str(exc)))
            self.message_queue.put(("done", "error"))
        except Exception as exc:  # noqa: BLE001
            logger.exception("任务异常：%s", exc)
            self.message_queue.put(("done", "error"))
        finally:
            try:
                win32.keep_awake(False)
            except Exception:
                pass

    def _record_uid(self, cfg, env, settings: dict) -> None:
        logger = self.logger
        wait_seconds = int(settings.get("post_wait", DEFAULT_POST_WAIT))
        logger.info("已进入游戏，等待 %d 秒（%s）后截屏记录 UID（给着色器编译/加载留时间）",
                    wait_seconds, _format_seconds(wait_seconds))
        for remaining in range(wait_seconds, 0, -1):
            if self.stop_event.is_set():
                return
            if remaining % 5 == 0 or remaining <= 5:
                self.message_queue.put(
                    ("status", "已进入游戏，%s 后截屏记录 UID…" % _format_seconds(remaining)))
                logger.info("倒计时：%s", _format_seconds(remaining))
            time.sleep(1)

        RECORDS_DIR.mkdir(exist_ok=True)
        for attempt in range(1, OCR_RETRIES + 1):
            if self.stop_event.is_set():
                return
            self.message_queue.put(("status", "正在截屏并识别 UID（第 %d/%d 次）…"
                                    % (attempt, OCR_RETRIES)))
            frame = self._grab_game_frame(cfg)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            temp_path = RECORDS_DIR / ("capture-%s-%d.png" % (timestamp, attempt))
            capture.save_png(frame, temp_path)
            result = ocr.ocr_uid(temp_path)
            uid = result.get("uid")
            if uid:
                final_path = RECORDS_DIR / ("UID-%s-%s.png" % (uid, timestamp))
                temp_path.replace(final_path)
                self._write_record(cfg, uid, final_path, result.get("text", ""))
                logger.info("UID 记录成功：%s（截图：%s）", uid, final_path)
                win32.beep(2)
                self.message_queue.put(("uid", uid))
                self.message_queue.put(("uid_file", str(final_path)))
                return
            logger.warning("没识别到 UID（可能还在加载），截图已保存：%s", temp_path)
            if attempt < OCR_RETRIES:
                for _ in range(OCR_RETRY_INTERVAL):
                    if self.stop_event.is_set():
                        return
                    time.sleep(1)
        logger.warning("尝试 %d 次仍未识别到 UID，请打开记录目录查看截图", OCR_RETRIES)
        self.message_queue.put(("status", "未识别到 UID，截图已保存到记录目录"))

    def _grab_game_frame(self, cfg):
        """优先聚焦并截取游戏客户端窗口；找不到就截全屏。"""
        target = None
        watch = [name.lower() for name in (cfg.app.watch_processes or [])]
        try:
            if watch:
                for window in win32.list_windows():
                    if window.exe.lower() in watch and not window.minimized and window.w > 200:
                        target = window
                        break
            if target is None:
                matched = win32.find_windows(
                    title_contains=cfg.app.window_title_contains,
                    title_regex=cfg.app.window_title_regex,
                    class_contains=cfg.app.window_class_contains,
                    exe_names=cfg.app.window_exe_names,
                )
                target = matched[0] if matched else None
            if target is not None:
                win32.focus_window(target.hwnd)
                time.sleep(0.8)
                x, y, w, h = win32.window_rect(target.hwnd)
                if w > 100 and h > 100:
                    return capture.grab((x, y, w, h))
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("聚焦游戏窗口失败，改为全屏截图：%s", exc)
        time.sleep(0.5)
        return capture.grab()

    def _write_record(self, cfg, uid: str, screenshot: Path, ocr_text: str) -> None:
        RECORDS_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        info_path = RECORDS_DIR / (screenshot.stem + ".txt")
        info_path.write_text(
            "时间：%s\n游戏：%s\nUID：%s\n截图：%s\n\nOCR 原文：\n%s\n"
            % (timestamp, cfg.app.display_name, uid, screenshot.name, ocr_text),
            encoding="utf-8",
        )
        csv_path = RECORDS_DIR / "uid_log.csv"
        new_file = not csv_path.exists()
        with open(csv_path, "a", encoding="utf-8-sig" if new_file else "utf-8",
                  newline="") as handle:
            writer = csv.writer(handle)
            if new_file:
                writer.writerow(["时间", "游戏", "UID", "截图", "OCR原文"])
            writer.writerow([timestamp, cfg.app.display_name, uid, screenshot.name,
                             ocr_text.replace("\n", " / ")])
        self.message_queue.put(("uid_file", str(csv_path)))

    # ------------------------------------------------------------ 队列/日志

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.message_queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                    self._status_from_log(payload)
                elif kind == "status":
                    self._set_status(payload)
                elif kind == "uid":
                    self.last_uid = payload
                    self.uid_var.set(payload)
                elif kind == "uid_file":
                    self.uid_file_var.set("记录文件：%s" % payload)
                elif kind == "exe":
                    self.exe_var.set(payload)
                elif kind == "detected":
                    self._on_detected(payload)
                elif kind == "error":
                    messagebox.showerror("FUS 提示", payload)
                elif kind == "done":
                    self._on_done(payload)
        except queue.Empty:
            pass
        self.after(150, self._poll_queue)

    def _status_from_log(self, message: str) -> None:
        if "等待开服时间" in message or "等待启动时间" in message:
            self._set_status("等待开服…")
        elif "次点击" in message and "开始游戏" in message:
            self._set_status("已点击开始游戏，观察是否弹窗…")
        elif "点击确认/继续按钮" in message:
            self._set_status("未开服（出现提示弹窗），已关闭并继续重试")
        elif "已回到开始界面" in message:
            self._set_status("未开服，准备下一次点击…")
        elif "视为已进入" in message or "检测到成功标记" in message:
            self._set_status("已进入游戏，准备记录 UID…")
        elif "开始尝试" in message:
            self._set_status("等待「开始游戏」按钮…")

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_done(self, reason: str) -> None:
        self._set_running(False)
        mapping = {
            "success": "任务完成",
            "stopped": "已停止",
            "max_attempts": "达到最大点击次数",
            "deadline": "到达截止时间",
            "timeout": "超时停止",
            "recovery_limit": "恢复次数过多",
            "vision_error": "截图/识别失败",
            "error": "执行出错，详见日志",
        }
        text = mapping.get(reason, str(reason))
        self._set_status("任务结束：" + text)
        self._append_log("=" * 70)
        self._append_log("任务结束：%s" % text)

    # ------------------------------------------------------------ 退出

    def _on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno("确认退出", "任务还在运行，确定要停止并退出吗？"):
                return
            self.stop_event.set()
            if self.worker is not None:
                self.worker.join(timeout=3)
        self.destroy()


def main() -> int:
    win32.enable_dpi_awareness()
    app = GuiApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
