"""配置加载与校验。

配置是一个 JSON 文件，支持多套"游戏方案"（apps），用 target 字段切换。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import schedule
from .vision import Template, load_role_templates


class ConfigError(Exception):
    """配置错误（消息直接展示给用户）。"""


DEFAULT_TEMPLATE_ROLES = ("start_button", "next_button", "success", "error_popup",
                          "maintenance", "back_button")


@dataclass
class AppConfig:
    key: str
    name: str = ""
    launch_path: str = ""
    launch_args: list[str] = field(default_factory=list)
    launch_cwd: str = ""
    launch_uri: str = ""
    launch_command: str = ""
    window_title_contains: list[str] = field(default_factory=list)
    window_title_regex: list[str] = field(default_factory=list)
    window_class_contains: list[str] = field(default_factory=list)
    window_exe_names: list[str] = field(default_factory=list)
    process_names: list[str] = field(default_factory=list)
    watch_processes: list[str] = field(default_factory=list)
    template_dir: Path = Path(".")
    templates: dict[str, list[str]] = field(default_factory=dict)
    success_on_launch: bool = True
    close_on_recover: bool = False
    if_running: str = "focus"          # focus | restart
    restore_by_launch: bool = False     # 窗口在托盘/最小化无法恢复时，重新运行启动器来唤起
    window_wait_seconds: float = 90.0
    template_objects: list[Template] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.name or self.key


@dataclass
class FlowConfig:
    click_interval: float = 3.0
    result_wait: float = 10.0
    enter_timeout: float = 90.0
    launch_confirm_seconds: float = 8.0
    assume_entered_seconds: float = 0.0
    recover_timeout: float = 40.0
    poll_interval: float = 0.35
    max_attempts: int = 0
    ready_timeout: float = 1800.0
    total_timeout: float = 14400.0
    max_recoveries: int = 60
    deadline: Optional[datetime] = None
    back_keys: list[str] = field(default_factory=lambda: ["esc"])
    back_tries: int = 2
    post_back_wait: float = 2.0
    beep: bool = True
    failsafe: bool = True


@dataclass
class VisionConfig:
    threshold: float = 0.8
    scales: list[float] = field(default_factory=lambda: [1.0])
    max_results: int = 3
    backend: str = "auto"
    region: Optional[list[int]] = None


@dataclass
class MouseConfig:
    restore_cursor: bool = True
    settle: float = 0.05
    random_offset_px: int = 0


@dataclass
class Config:
    path: Path
    target: str
    apps: dict[str, AppConfig]
    flow: FlowConfig
    vision: VisionConfig
    mouse: MouseConfig
    target_dt: datetime
    pre_launch_seconds: float = 300.0
    check_clock: bool = True
    apply_clock_offset: bool = True
    keep_screen_on: bool = True
    log_dir: Path = Path("logs")
    save_failure_frames: bool = True
    clock_offset_seconds: float = 0.0

    @property
    def app(self) -> AppConfig:
        return self.apps[self.target]


# ---------------------------------------------------------------- 读取工具

def _as_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    raise ConfigError("%s 应该是字符串或字符串数组" % name)


def _as_float(value: Any, default: float, name: str) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ConfigError("%s 应该是数字，当前为 %r" % (name, value))


def _as_int(value: Any, default: int, name: str) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError("%s 应该是整数，当前为 %r" % (name, value))


def _resolve(base: Path, value: str) -> str:
    if not value:
        return ""
    path = Path(value)
    return str(path if path.is_absolute() else (base / path))


def _parse_app(base_dir: Path, key: str, raw: dict) -> AppConfig:
    if not isinstance(raw, dict):
        raise ConfigError("apps.%s 应该是一个对象" % key)
    app = AppConfig(key=key, name=str(raw.get("name") or key))
    launch = raw.get("launch") or {}
    if not isinstance(launch, dict):
        raise ConfigError("apps.%s.launch 应该是一个对象" % key)
    app.launch_path = _resolve(base_dir, str(launch.get("path") or ""))
    app.launch_cwd = _resolve(base_dir, str(launch.get("cwd") or ""))
    app.launch_uri = str(launch.get("uri") or "")
    app.launch_command = str(launch.get("command") or "")
    app.launch_args = _as_list(launch.get("args"), "apps.%s.launch.args" % key)

    window = raw.get("window") or {}
    if not isinstance(window, dict):
        raise ConfigError("apps.%s.window 应该是一个对象" % key)
    app.window_title_contains = _as_list(window.get("title_contains"), "window.title_contains")
    app.window_title_regex = _as_list(window.get("title_regex"), "window.title_regex")
    app.window_class_contains = _as_list(window.get("class_contains"), "window.class_contains")
    app.window_exe_names = _as_list(window.get("exe_names"), "window.exe_names")
    app.process_names = _as_list(raw.get("process_names"), "process_names")
    app.watch_processes = _as_list(raw.get("watch_processes"), "watch_processes")
    app.success_on_launch = bool(raw.get("success_on_launch", True))
    app.close_on_recover = bool(raw.get("close_on_recover", False))
    app.if_running = str(raw.get("if_running") or "focus").lower()
    app.restore_by_launch = bool(raw.get("restore_by_launch", False))
    app.window_wait_seconds = _as_float(raw.get("window_wait_seconds"), 90.0,
                                        "window_wait_seconds")
    app.template_dir = Path(_resolve(base_dir, str(raw.get("template_dir") or "templates")))

    templates = raw.get("templates") or {}
    if not isinstance(templates, dict):
        raise ConfigError("apps.%s.templates 应该是一个对象" % key)
    app.templates = {
        role: _as_list(templates.get(role), "templates.%s" % role)
        for role in DEFAULT_TEMPLATE_ROLES
    }
    unknown = set(templates) - set(DEFAULT_TEMPLATE_ROLES)
    if unknown:
        # 允许用户自定义角色，保留下来
        for role in unknown:
            app.templates[str(role)] = _as_list(templates.get(role), "templates.%s" % role)
    return app


def _load_templates(app: AppConfig) -> None:
    if not app.template_dir.exists():
        app.template_objects = []
        return
    app.template_objects = load_role_templates(app.template_dir, app.templates)


def collect_warnings(app: AppConfig) -> list[str]:
    """检查某个方案的模板文件是否齐全（只报当前方案的，避免噪音）。"""
    loaded = {(template.role, template.path.name) for template in app.template_objects}
    messages: list[str] = []
    if not app.template_dir.exists():
        messages.append("模板目录不存在: %s" % app.template_dir)
        return messages
    for role, names in app.templates.items():
        for name in names or []:
            path = app.template_dir / name
            if not path.exists():
                messages.append("模板文件不存在，已跳过: %s（角色 %s）" % (path, role))
            elif (role, name) not in loaded:
                messages.append("模板图片无法读取: %s（角色 %s）" % (path, role))
    return messages


def refresh_warnings(cfg: "Config") -> None:
    cfg.warnings = collect_warnings(cfg.app)  # type: ignore[assignment]


def load_config(path: str | Path = "config.json") -> Config:
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise ConfigError("找不到配置文件: %s" % path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError("配置文件不是合法 JSON（%s 第 %d 行第 %d 列）: %s"
                          % (path.name, exc.lineno, exc.colno, exc.msg))

    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层应该是一个 JSON 对象")

    base_dir = path.parent
    apps_raw = raw.get("apps")
    if not isinstance(apps_raw, dict) or not apps_raw:
        raise ConfigError("配置缺少 apps（至少配置一个游戏方案）")
    apps = {key: _parse_app(base_dir, key, value) for key, value in apps_raw.items()}

    target = str(raw.get("target") or "").strip()
    if not target:
        raise ConfigError("配置缺少 target（指定要启动的游戏方案名，例如 \"genshin\"）")
    if target not in apps:
        raise ConfigError("target=%r 不在 apps 里，可选：%s"
                          % (target, ", ".join(sorted(apps))))

    schedule_raw = raw.get("schedule") or {}
    if not isinstance(schedule_raw, dict):
        raise ConfigError("schedule 应该是一个对象")
    time_text = schedule_raw.get("time")
    if not time_text:
        raise ConfigError("配置缺少 schedule.time（例如 \"2026-12-04 10:00:00\"）")
    try:
        target_dt = schedule.parse_when(str(time_text))
    except ValueError as exc:
        raise ConfigError("schedule.time 解析失败: %s" % exc)

    flow_raw = raw.get("flow") or {}
    if not isinstance(flow_raw, dict):
        raise ConfigError("flow 应该是一个对象")
    flow = FlowConfig()
    flow.click_interval = _as_float(flow_raw.get("click_interval"), flow.click_interval,
                                    "flow.click_interval")
    flow.result_wait = _as_float(flow_raw.get("result_wait"), flow.result_wait, "flow.result_wait")
    flow.enter_timeout = _as_float(flow_raw.get("enter_timeout"), flow.enter_timeout,
                                   "flow.enter_timeout")
    flow.launch_confirm_seconds = _as_float(flow_raw.get("launch_confirm_seconds"),
                                            flow.launch_confirm_seconds,
                                            "flow.launch_confirm_seconds")
    flow.assume_entered_seconds = _as_float(flow_raw.get("assume_entered_seconds"),
                                            flow.assume_entered_seconds,
                                            "flow.assume_entered_seconds")
    flow.recover_timeout = _as_float(flow_raw.get("recover_timeout"), flow.recover_timeout,
                                     "flow.recover_timeout")
    flow.poll_interval = _as_float(flow_raw.get("poll_interval"), flow.poll_interval,
                                   "flow.poll_interval")
    flow.max_attempts = _as_int(flow_raw.get("max_attempts"), flow.max_attempts,
                                "flow.max_attempts")
    flow.ready_timeout = _as_float(flow_raw.get("ready_timeout"), flow.ready_timeout,
                                   "flow.ready_timeout")
    flow.total_timeout = _as_float(flow_raw.get("total_timeout"), flow.total_timeout,
                                   "flow.total_timeout")
    flow.max_recoveries = _as_int(flow_raw.get("max_recoveries"), flow.max_recoveries,
                                  "flow.max_recoveries")
    # 显式写了 [] 就表示"不按任何键"；没写才用默认 esc
    if "back_keys" in flow_raw:
        flow.back_keys = _as_list(flow_raw.get("back_keys"), "flow.back_keys")
    flow.back_tries = _as_int(flow_raw.get("back_tries"), flow.back_tries, "flow.back_tries")
    flow.post_back_wait = _as_float(flow_raw.get("post_back_wait"), flow.post_back_wait,
                                    "flow.post_back_wait")
    flow.beep = bool(flow_raw.get("beep", True))
    flow.failsafe = bool(flow_raw.get("failsafe", True))
    deadline_text = flow_raw.get("deadline")
    if deadline_text:
        try:
            flow.deadline = schedule.parse_when(str(deadline_text))
        except ValueError as exc:
            raise ConfigError("flow.deadline 解析失败: %s" % exc)

    vision_raw = raw.get("vision") or {}
    if not isinstance(vision_raw, dict):
        raise ConfigError("vision 应该是一个对象")
    vision = VisionConfig()
    vision.threshold = _as_float(vision_raw.get("threshold"), vision.threshold, "vision.threshold")
    scales = vision_raw.get("scales")
    if scales:
        if not isinstance(scales, (list, tuple)):
            raise ConfigError("vision.scales 应该是数组，如 [0.9, 1.0, 1.1]")
        vision.scales = [float(s) for s in scales]
    vision.max_results = _as_int(vision_raw.get("max_results"), vision.max_results,
                                 "vision.max_results")
    vision.backend = str(vision_raw.get("backend") or "auto").lower()
    region = vision_raw.get("region")
    if region:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ConfigError("vision.region 应该是 [x, y, w, h]")
        vision.region = [int(v) for v in region]

    mouse_raw = raw.get("mouse") or {}
    mouse = MouseConfig()
    mouse.restore_cursor = bool(mouse_raw.get("restore_cursor", True))
    mouse.settle = _as_float(mouse_raw.get("settle"), mouse.settle, "mouse.settle")
    mouse.random_offset_px = _as_int(mouse_raw.get("random_offset_px"),
                                    mouse.random_offset_px, "mouse.random_offset_px")

    cfg = Config(
        path=path,
        target=target,
        apps=apps,
        flow=flow,
        vision=vision,
        mouse=mouse,
        target_dt=target_dt,
        pre_launch_seconds=_as_float(schedule_raw.get("pre_launch_seconds"), 300.0,
                                     "schedule.pre_launch_seconds"),
        check_clock=bool(schedule_raw.get("check_clock", True)),
        apply_clock_offset=bool(schedule_raw.get("apply_clock_offset", True)),
        keep_screen_on=bool(schedule_raw.get("keep_screen_on", True)),
    )

    logging_raw = raw.get("logging") or {}
    if logging_raw:
        cfg.log_dir = Path(_resolve(base_dir, str(logging_raw.get("dir") or "logs")))
        cfg.save_failure_frames = bool(logging_raw.get("save_failure_frames", True))

    for app in apps.values():
        _load_templates(app)
    cfg.warnings = collect_warnings(cfg.app)  # type: ignore[attr-defined]
    validate_config(cfg)
    return cfg


def validate_config(cfg: "Config") -> None:
    """参数范围校验，避免用户填出"永远转圈"的配置。"""
    flow, vision = cfg.flow, cfg.vision

    def check(condition: bool, message: str) -> None:
        if not condition:
            raise ConfigError(message)

    check(0.1 <= flow.click_interval <= 3600,
          "flow.click_interval 应在 0.1~3600 秒之间，当前 %.2f" % flow.click_interval)
    check(0.2 <= flow.result_wait <= 3600,
          "flow.result_wait 应在 0.2~3600 秒之间，当前 %.2f" % flow.result_wait)
    check(1.0 <= flow.enter_timeout <= 3600,
          "flow.enter_timeout 应在 1~3600 秒之间，当前 %.2f" % flow.enter_timeout)
    check(0.05 <= flow.poll_interval <= 10,
          "flow.poll_interval 应在 0.05~10 秒之间，当前 %.2f" % flow.poll_interval)
    check(0 <= flow.assume_entered_seconds <= 3600,
          "flow.assume_entered_seconds 应在 0~3600 秒之间")
    check(flow.max_attempts >= 0, "flow.max_attempts 不能为负数")
    check(flow.max_recoveries >= 0, "flow.max_recoveries 不能为负数")
    check(flow.ready_timeout >= 0, "flow.ready_timeout 不能为负数")
    check(flow.total_timeout >= 0, "flow.total_timeout 不能为负数")
    check(0.05 <= vision.threshold <= 0.99,
          "vision.threshold 应在 0.05~0.99 之间，当前 %.2f" % vision.threshold)
    check(len(vision.scales) > 0, "vision.scales 至少要有 1 个")
    for scale in vision.scales:
        check(0.3 <= scale <= 3.0,
              "vision.scales 的每个值应在 0.3~3.0 之间，当前 %s" % scale)
    check(0.0 <= cfg.pre_launch_seconds <= 86400,
          "schedule.pre_launch_seconds 应在 0~86400 之间")
    check(vision.max_results >= 1, "vision.max_results 至少为 1")
    check(cfg.mouse.settle >= 0, "mouse.settle 不能为负数")
    check(cfg.mouse.random_offset_px >= 0, "mouse.random_offset_px 不能为负数")
    if vision.region is not None:
        check(len(vision.region) == 4 and vision.region[2] > 0 and vision.region[3] > 0,
              "vision.region 应为 [x, y, 正宽, 正高]")
    for app in cfg.apps.values():
        check(app.window_wait_seconds >= 1.0,
              "apps.%s.window_wait_seconds 至少为 1 秒" % app.key)


def app_summary(app: AppConfig) -> str:
    parts = []
    if app.launch_path:
        parts.append("exe=%s" % app.launch_path)
    if app.launch_uri:
        parts.append("uri=%s" % app.launch_uri)
    if app.launch_command:
        parts.append("command=%s" % app.launch_command)
    if app.window_title_contains:
        parts.append("窗口包含=%s" % "/".join(app.window_title_contains))
    if app.window_exe_names:
        parts.append("窗口进程=%s" % "/".join(app.window_exe_names))
    if app.process_names:
        parts.append("主进程=%s" % "/".join(app.process_names))
    roles = [role for role, files in app.templates.items() if files]
    if roles:
        parts.append("模板角色=%s" % "/".join(roles))
    return "；".join(parts)
