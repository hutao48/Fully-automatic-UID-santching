"""自动化主流程状态机。

流程：
1. 等到"提前启动时间"，打开（或聚焦）指定软件；
2. 等到开服时间；
3. 循环：截图 → 找「开始游戏」→ 点击 → 等待结果；
   成功（出现成功标记 / 游戏进程启动）就结束；
   失败（弹窗 / 回到开始界面 / 超时未进入）就返回开始界面，等一会儿再点。
"""

from __future__ import annotations

import random
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np

from . import capture, schedule, vision
from .config import AppConfig, Config


class StopRequest(Exception):
    """需要停止（用户中断 / 达到上限 / 触发急停）。"""


class EngineError(Exception):
    """无法继续执行的错误（例如启动失败）。"""


class Env(Protocol):
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    def grab(self) -> np.ndarray: ...
    def origin(self) -> tuple[int, int]: ...
    def click(self, x: int, y: int) -> None: ...
    def press(self, key: str) -> None: ...
    def focus(self, hwnd: int) -> bool: ...
    def foreground_hwnd(self) -> int: ...
    def find_windows(self, app: AppConfig) -> list[Any]: ...
    def running(self, names: Sequence[str]) -> dict[str, list[int]]: ...
    def launch(self, app: AppConfig) -> None: ...
    def terminate(self, pids: Sequence[int]) -> list[int]: ...
    def failsafe(self) -> str | None: ...
    def keep_awake(self, enable: bool) -> None: ...
    def beep(self, times: int = 1) -> None: ...
    def set_title(self, text: str) -> None: ...


@dataclass
class ScanResult:
    frame: np.ndarray | None = None
    windows: list[Any] = field(default_factory=list)
    matches: list[vision.Match] = field(default_factory=list)
    start: list[vision.Match] = field(default_factory=list)
    next: list[vision.Match] = field(default_factory=list)
    success: list[vision.Match] = field(default_factory=list)
    error: list[vision.Match] = field(default_factory=list)
    maintenance: list[vision.Match] = field(default_factory=list)
    back: list[vision.Match] = field(default_factory=list)


@dataclass
class RunResult:
    reason: str
    attempts: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    detail: str = ""
    clicks: list[tuple[int, int]] = field(default_factory=list)


class Engine:
    def __init__(self, cfg: Config, logger, env: Env, stop_event=None) -> None:
        self.cfg = cfg
        self.log = logger
        self.env = env
        self.stop_event = stop_event
        self.app: AppConfig = cfg.app
        self.target_dt = cfg.target_dt - timedelta(seconds=cfg.clock_offset_seconds)

        self.templates: list[vision.Template] = list(self.app.template_objects)
        self.by_role: dict[str, list[vision.Template]] = {}
        for template in self.templates:
            self.by_role.setdefault(template.role, []).append(template)
        self.success_templates = self.by_role.get("success", [])
        self.main_templates = [t for t in self.templates if t.role != "success"]
        self.matcher = vision.Matcher(
            threshold=cfg.vision.threshold,
            scales=cfg.vision.scales,
            max_results=cfg.vision.max_results,
            backend=cfg.vision.backend,
        )
        self._baseline_pids: set[int] = set()
        self._launch_seen_at: float | None = None
        self._launch_pid: int | None = None
        self._attempts = 0
        self._clicks: list[tuple[int, int]] = []
        self._started_at: datetime | None = None
        self._last_status = 0.0
        self._frame_saved = False
        self._focus_failures = 0
        self._last_ensure_visible = 0.0
        self._last_restore = 0.0
        self._last_next_click = 0.0
        self._click_failures = 0
        self._restore_attempts = 0
        self._loop_started_at = None
        self._recoveries = 0
        self._grab_failures = 0
        self._black_frames = 0
        self._ignored_success_logged = False

    # ------------------------------------------------------------ 对外接口

    def validate(self) -> None:
        if not self.templates:
            raise EngineError(
                "当前方案「%s」没有任何可用模板。请先用 tools/capture_template.py "
                "截取「开始游戏」按钮，放到 %s 目录并在配置里登记。"
                % (self.app.display_name, self.app.template_dir)
            )
        if not self.by_role.get("start_button"):
            raise EngineError("方案「%s」缺少 start_button 模板（要点击的按钮）"
                              % self.app.display_name)

    def scan_once(self) -> ScanResult:
        """只截一帧做识别，用来排查模板问题（不做任何操作）。"""
        return self._scan()

    def run(self) -> RunResult:
        self.validate()
        self._started_at = self.env.now()
        self.log.info("=" * 60)
        self.log.info("目标方案：%s", self.app.display_name)
        self.log.info("计划时间：%s（设备时区 %s）", schedule.format_dt(self.target_dt),
                      schedule.describe_tz())
        if self.cfg.clock_offset_seconds:
            self.log.info("已按网络校时校正 %.2f 秒", -self.cfg.clock_offset_seconds)
        if self.cfg.pre_launch_seconds > 0:
            self.log.info("提前 %.0f 秒启动软件", self.cfg.pre_launch_seconds)
        self.log.info("点击间隔：%.1f 秒；单次等待结果：%.0f 秒；最多尝试：%s",
                      self.cfg.flow.click_interval, self.cfg.flow.result_wait,
                      self.cfg.flow.max_attempts or "不限")
        if self.cfg.flow.total_timeout:
            self.log.info("总超时保护：%s", schedule.human_duration(self.cfg.flow.total_timeout))
        if self.cfg.flow.ready_timeout:
            self.log.info("等待按钮超时保护：%s",
                          schedule.human_duration(self.cfg.flow.ready_timeout))
        if self.matcher.backend != "cv2":
            self.log.warning("模板匹配后端为 %s（未安装 OpenCV，速度会慢一些）",
                             self.matcher.backend)
        self.env.keep_awake(self.cfg.keep_screen_on)

        reason = "unknown"
        detail = ""
        try:
            self._wait_and_launch()
            self._loop()
            reason = "success"
        except StopRequest as exc:
            detail = str(exc)
            if "最大尝试次数" in detail:
                reason = "max_attempts"
            elif "截止时间" in detail:
                reason = "deadline"
            elif "总超时" in detail or "超时" in detail:
                reason = "timeout"
            elif "恢复次数" in detail:
                reason = "recovery_limit"
            elif "连续截图失败" in detail or "连续黑屏" in detail:
                reason = "vision_error"
            elif "连续点击失败" in detail or "无法把目标窗口" in detail:
                reason = "error"
            else:
                reason = "stopped"
            self.log.info("停止：%s", detail)
        except EngineError as exc:
            reason = "error"
            detail = str(exc)
            self.log.error("执行失败：%s", detail)
        except Exception as exc:  # 兜底：任何未预期异常都要有清晰结论
            reason = "error"
            detail = "未预期的错误：%s" % exc
            self.log.error("发生未预期的错误：\n%s", traceback.format_exc())
        finally:
            self.env.keep_awake(False)
            self.env.set_title("FUS")
            if reason == "success" and self.cfg.flow.beep:
                self.env.beep(2)

        return RunResult(
            reason=reason,
            attempts=self._attempts,
            started_at=self._started_at,
            finished_at=self.env.now(),
            detail=detail,
            clicks=list(self._clicks),
        )

    # ------------------------------------------------------------ 阶段一：等待 + 启动

    def _wait_and_launch(self) -> None:
        launch_at = self.target_dt - timedelta(seconds=max(0.0, self.cfg.pre_launch_seconds))
        now = self.env.now()
        if launch_at > now:
            schedule.wait_until(launch_at, self._clock_adapter(), self.log,
                                self.stop_event, label="启动时间", check=self._check_abort)
        self._open_app()
        now = self.env.now()
        if self.target_dt > now:
            remaining = (self.target_dt - now).total_seconds()
            self.log.info("软件已就绪，等待开服时间（%.0f 秒）", remaining)
            schedule.wait_until(self.target_dt, self._clock_adapter(), self.log,
                                self.stop_event, label="开服时间", check=self._check_abort)
        self._focus_app()
        self._baseline_pids = self._current_pids()
        self.log.info("开始尝试")

    def _clock_adapter(self) -> schedule.Clock:
        """把 Env 包装成 schedule 需要的 Clock（方便测试注入假时钟）。"""
        env = self.env

        class _Clock:
            def now(self_inner):
                return env.now()

            def monotonic(self_inner):
                return env.monotonic()

            def sleep(self_inner, seconds):
                env.sleep(seconds)

        return _Clock()  # type: ignore[return-value]

    def _open_app(self) -> None:
        windows = self.env.find_windows(self.app)
        pids = self._pids_of_app()
        if windows or pids:
            if self.app.if_running == "restart":
                self.log.info("方案要求重启，先结束已有进程: %s", pids)
                self.env.terminate(pids)
                self.env.sleep(2.0)
            else:
                self.log.info("软件已经在运行，直接使用现有窗口")
                if windows:
                    self._focus_window(windows[0])
                if any(not window.minimized for window in self.env.find_windows(self.app)):
                    return
                if not self.app.restore_by_launch:
                    return
                if self._restore_attempts >= 3:
                    self.log.warning("已经尝试 %d 次唤起启动器窗口仍未出现，"
                                     "请手动点一下托盘图标（本时间段内不再自动尝试）",
                                     self._restore_attempts)
                    return
                self._restore_attempts += 1
                self.log.info("窗口在托盘/最小化状态且无法直接恢复，重新运行启动器来唤起"
                              "（第 %d 次）", self._restore_attempts)
                try:
                    self.env.launch(self.app)
                except Exception as exc:
                    self.log.warning("重新运行启动器失败：%s", exc)
                    return
                deadline = self.env.monotonic() + 20.0
                while self.env.monotonic() < deadline:
                    self._check_stop()
                    fresh = self.env.find_windows(self.app)
                    if any(not window.minimized for window in fresh):
                        self._focus_window(fresh[0])
                        return
                    self.env.sleep(0.5)
                self.log.warning("等待启动器窗口出现超时，稍后重试")
                return
        self.log.info("启动软件：%s", self.app.launch_path or self.app.launch_uri or
                      self.app.launch_command or self.app.display_name)
        try:
            self.env.launch(self.app)
        except Exception as exc:
            raise EngineError("启动软件失败：%s（检查路径/权限是否正确）" % exc)
        deadline = self.env.monotonic() + max(5.0, self.app.window_wait_seconds)
        while self.env.monotonic() < deadline:
            self._check_stop()
            windows = self.env.find_windows(self.app)
            if windows:
                self.log.info("已找到窗口：%s", windows[0])
                self._focus_window(windows[0])
                return
            self.env.sleep(0.5)
        self.log.warning("启动后 %.0f 秒内没有找到目标窗口，将继续等待",
                         self.app.window_wait_seconds)

    def _focus_app(self) -> bool:
        windows = self.env.find_windows(self.app)
        if not windows:
            return False
        return self._focus_window(windows[0])

    def _focus_window(self, window) -> bool:
        try:
            if window.minimized:
                self.env.sleep(0.2)
            ok = self.env.focus(window.hwnd)
            if not ok:
                self.log.debug("聚焦窗口失败：%s", window)
            self.env.sleep(0.15)
            return ok
        except Exception as exc:  # pragma: no cover - 防御
            self.log.debug("聚焦窗口异常: %s", exc)
            return False

    def _pids_of_app(self) -> list[int]:
        if not self.app.process_names:
            return []
        result: list[int] = []
        for pids in self.env.running(self.app.process_names).values():
            result.extend(pids)
        return result

    def _current_pids(self) -> set[int]:
        if not self.app.watch_processes:
            return set()
        pids: set[int] = set()
        for values in self.env.running(self.app.watch_processes).values():
            pids.update(values)
        return pids

    # ------------------------------------------------------------ 阶段二：主循环

    def _loop(self) -> None:
        flow = self.cfg.flow
        attempt = 0
        phase = "idle"            # idle：等按钮；waiting：已点击，等结果
        next_click_at = 0.0
        clicked_at = 0.0
        self._loop_started_at = self.env.now()
        # 防止"开服时间已过才启动脚本"时立刻被超时保护误杀
        anchor = max(self.target_dt, self._loop_started_at)
        deadline = None
        if flow.deadline:
            deadline = flow.deadline - timedelta(seconds=self.cfg.clock_offset_seconds)
        self.log.info("等待「开始游戏」按钮出现…")

        while True:
            self._check_abort()
            now = self.env.now()
            if deadline and now >= deadline:
                raise StopRequest("到达截止时间 %s" % schedule.format_dt(deadline))

            if (flow.total_timeout and now >= anchor
                    + timedelta(seconds=flow.total_timeout)):
                raise StopRequest("总超时（%.0f 分钟），停止" % (flow.total_timeout / 60))
            if (not self._attempts and flow.ready_timeout
                    and now >= anchor + timedelta(seconds=flow.ready_timeout)):
                raise StopRequest("等待「开始游戏」按钮超时（%.0f 分钟），停止"
                                  % (flow.ready_timeout / 60))

            scan = self._scan()
            mono = self.env.monotonic()

            if scan.success:
                if self._attempts:
                    self.log.info("检测到成功标记：%s", scan.success[0])
                    self._on_success(scan)
                    return
                if not self._ignored_success_logged:
                    self._ignored_success_logged = True
                    self.log.info("画面里出现了成功标记，但还没点过「开始游戏」，先忽略（防误判）")

            if self._attempts and self._check_launch_success(mono):
                return

            # 确认/继续按钮：例如「好的」「进入游戏」「确定」——出现就点，用来穿过各种弹窗
            if scan.next:
                if mono - self._last_next_click >= flow.click_interval:
                    if self._safe_click(scan.next[0]):
                        self._last_next_click = mono
                        self.log.info("点击确认/继续按钮：%s", scan.next[0])
                        self.env.sleep(0.6)
                        continue
                    self.env.sleep(min(1.0, flow.click_interval))
                    continue
                self.env.sleep(flow.poll_interval)
                continue

            if scan.error:
                self.log.info("检测到弹窗：%s，点击关闭", scan.error[0])
                try:
                    self._safe_click(scan.error[0])
                except StopRequest:
                    raise
                self.env.sleep(min(1.0, flow.post_back_wait))
                self._recover(scan)
                phase = "idle"
                next_click_at = self.env.monotonic() + flow.click_interval
                continue

            if scan.maintenance:
                self.log.info("检测到维护/未开服提示（%s），%.0f 秒后再看",
                              scan.maintenance[0], flow.result_wait)
                self.env.sleep(flow.result_wait)
                continue

            if phase == "waiting":
                if scan.start:
                    if mono - clicked_at >= flow.result_wait:
                        self.log.info("已回到开始界面（没有进入游戏），准备下一次点击")
                        phase = "idle"
                        next_click_at = max(next_click_at, mono + flow.click_interval)
                elif (flow.assume_entered_seconds > 0
                      and mono - clicked_at >= flow.assume_entered_seconds):
                    self.log.info("点击后 %.0f 秒画面已变化且没有报错，视为已进入游戏",
                                  flow.assume_entered_seconds)
                    self._on_success(scan)
                    return
                elif mono - clicked_at >= flow.enter_timeout:
                    if self._assume_launched():
                        self.log.info("游戏窗口已接管画面，按「启动即成功」判定")
                        self._on_success(scan)
                        return
                    self.log.warning("点击后 %.0f 秒仍未进入游戏，尝试返回开始界面",
                                     flow.enter_timeout)
                    self._recover(scan)
                    phase = "idle"
                    next_click_at = self.env.monotonic() + flow.click_interval
                self._status(attempt, phase, next_click_at)
                self.env.sleep(flow.poll_interval)
                continue

            # phase == idle
            if scan.start:
                if mono < next_click_at:
                    self.env.sleep(min(flow.poll_interval, max(0.05, next_click_at - mono)))
                    continue
                if flow.max_attempts and attempt >= flow.max_attempts:
                    raise StopRequest("已达到最大尝试次数 %d" % flow.max_attempts)
                if not self._safe_click(scan.start[0]):
                    next_click_at = mono + min(1.5, flow.click_interval)
                    continue
                attempt += 1
                self._attempts = attempt
                clicked_at = self.env.monotonic()
                phase = "waiting"
                self.log.info("第 %d 次点击「开始游戏」（分数 %.3f，位置 %d,%d）",
                              attempt, scan.start[0].score, *scan.start[0].center)
                self._status(attempt, phase, next_click_at)
                self.env.sleep(0.4)
                continue

            # 没有开始按钮：检查窗口是否还在 / 是否被挡住
            if not scan.windows:
                if not self._pids_of_app():
                    self.log.warning("目标窗口和进程都不见了，尝试重新启动")
                    try:
                        self._open_app()
                    except Exception as exc:
                        self.log.warning("重新启动失败：%s", exc)
                else:
                    self.log.debug("窗口暂时不可见，继续等待")
            elif mono - self._last_ensure_visible >= 3.0:
                self._last_ensure_visible = mono
                if not self._foreground_ok():
                    if all(window.minimized for window in scan.windows):
                        if mono - self._last_restore >= 20.0:
                            self._last_restore = mono
                            self.log.info("窗口可能缩在托盘里，尝试唤起")
                            try:
                                self._open_app()
                            except Exception as exc:
                                self.log.warning("唤起窗口失败：%s", exc)
                    else:
                        self.log.debug("窗口不在前台，先切到前台以便识别")
                        self._focus_app()
            self._status(attempt, phase, next_click_at)
            self.env.sleep(flow.poll_interval)

    # ------------------------------------------------------------ 识别

    def _scan(self) -> ScanResult:
        result = ScanResult()
        try:
            result.frame = self.env.grab()
        except Exception as exc:
            self._grab_failures += 1
            self.log.warning("截图失败（连续 %d 次）：%s", self._grab_failures, exc)
            if self._grab_failures >= 5:
                raise StopRequest("连续截图失败，无法继续（检查屏幕/权限）：%s" % exc)
            self.env.sleep(0.5)
            return result
        self._grab_failures = 0

        if capture.is_black_frame(result.frame):
            self._black_frames += 1
            if self._black_frames in (1, 20, 60):
                self.log.warning("截图几乎全黑（连续 %d 帧）：如果游戏是独占全屏，请改成窗口化/无边框",
                                 self._black_frames)
            if self._black_frames >= 90:
                raise StopRequest("连续黑屏约 %.0f 秒，无法识别画面（请改成窗口化/无边框窗口）"
                                  % (90 * self.cfg.flow.poll_interval))
        else:
            self._black_frames = 0

        result.windows = self.env.find_windows(self.app)
        region = self._search_region(result.windows)
        origin = self.env.origin()

        matcher_matches = self.matcher.find(result.frame, self.main_templates,
                                           region=region, origin=origin)
        if self.success_templates:
            # 成功标记可能出现在游戏窗口（全屏），不受启动器窗口区域限制
            extra = self.matcher.find(result.frame, self.success_templates,
                                      region=None, origin=origin)
            matcher_matches.extend(extra)

        result.matches = matcher_matches
        for match in matcher_matches:
            bucket = {
                "start_button": result.start,
                "next_button": result.next,
                "success": result.success,
                "error_popup": result.error,
                "maintenance": result.maintenance,
                "back_button": result.back,
            }.get(match.role)
            if bucket is not None:
                bucket.append(match)
        return result

    def _search_region(self, windows: Sequence[Any]) -> Sequence[int] | None:
        if self.cfg.vision.region:
            return tuple(self.cfg.vision.region)
        rects: list[tuple[int, int, int, int]] = []
        for window in windows:
            if getattr(window, "minimized", False):
                continue
            x, y, w, h = window.rect
            if w <= 0 or h <= 0:
                continue
            rects.append((x, y, w, h))
        if not rects:
            return None
        x0 = min(r[0] for r in rects) - 8
        y0 = min(r[1] for r in rects) - 8
        x1 = max(r[0] + r[2] for r in rects) + 8
        y1 = max(r[1] + r[3] for r in rects) + 8
        return (x0, y0, x1 - x0, y1 - y0)

    # ------------------------------------------------------------ 点击/恢复

    def _safe_click(self, match: vision.Match) -> bool:
        hit = self.env.failsafe()
        if hit:
            raise StopRequest("触发急停：%s" % hit)
        if not self._is_dry_run() and not self._foreground_ok():
            self._focus_app()
            self.env.sleep(0.2)
            if not self._foreground_ok():
                self._focus_failures += 1
                self.log.warning("目标窗口不在前台，本次不点击（避免点到别的窗口）。第 %d 次",
                                 self._focus_failures)
                if self._focus_failures >= 6:
                    raise StopRequest("连续多次无法把目标窗口切到前台，已停止")
                return False
        self._focus_failures = 0
        x, y = match.center
        offset = max(0, int(self.cfg.mouse.random_offset_px))
        if offset:
            x += random.randint(-offset, offset)
            y += random.randint(-offset, offset)
        try:
            self.env.click(x, y)
        except Exception as exc:
            self._click_failures += 1
            self.log.warning("点击失败（连续 %d 次，可能是权限不足）：%s",
                             self._click_failures, exc)
            if self._click_failures >= 10:
                raise StopRequest("连续点击失败 10 次，请检查是否以管理员身份运行、窗口是否在前台")
            return False
        self._click_failures = 0
        self._clicks.append((x, y))
        return True

    def _is_dry_run(self) -> bool:
        return bool(getattr(self.env, "dry_run", False))

    def _foreground_ok(self) -> bool:
        windows = self.env.find_windows(self.app)
        if not windows:
            return False
        foreground = self.env.foreground_hwnd()
        return any(window.hwnd == foreground and not window.minimized for window in windows)

    def _check_launch_success(self, mono: float) -> bool:
        """通过"新出现的游戏进程"判断是否启动成功。"""
        if not self.app.success_on_launch or not self.app.watch_processes:
            return False
        current = self._current_pids()
        new_pids = current - self._baseline_pids
        if new_pids:
            if self._launch_seen_at is None:
                self._launch_seen_at = mono
                self._launch_pid = min(new_pids)
                self.log.info("检测到游戏进程启动（PID %s），%.0f 秒后确认稳定性",
                              self._launch_pid, self.cfg.flow.launch_confirm_seconds)
            elif mono - self._launch_seen_at >= self.cfg.flow.launch_confirm_seconds:
                self.log.info("游戏进程仍存活，判定启动成功")
                return True
            return False
        if self._launch_seen_at is not None:
            if mono - self._launch_seen_at < self.cfg.flow.enter_timeout:
                self.log.warning("游戏进程启动后又退出了，继续重试")
                self._launch_seen_at = None
                self._launch_pid = None
            else:
                self._launch_seen_at = None
        return False

    def _assume_launched(self) -> bool:
        if not self.app.success_on_launch or not self.app.watch_processes:
            return False
        return bool(self._current_pids() - self._baseline_pids)

    def _recover(self, scan: ScanResult | None = None) -> bool:
        """返回开始界面（或至少让软件恢复可用）。"""
        flow = self.cfg.flow
        self._recoveries += 1
        if flow.max_recoveries and self._recoveries > flow.max_recoveries:
            raise StopRequest("自动恢复次数过多（%d 次），停止重试" % self._recoveries)
        if self.cfg.save_failure_frames and scan is not None and scan.frame is not None:
            self._save_failure_frame(scan.frame)
        if self.app.close_on_recover:
            pids = []
            for values in self.env.running(self.app.watch_processes).values():
                pids.extend(values)
            if pids:
                self.log.info("结束游戏进程以便重试: %s", pids)
                self.env.terminate(pids)
                self.env.sleep(2.0)
        self._open_app()
        self._focus_app()
        hard_deadline = None
        if flow.deadline:
            hard_deadline = flow.deadline - timedelta(seconds=self.cfg.clock_offset_seconds)

        initial = self._scan()
        if initial.start:
            return True
        # 有「返回开始界面」按钮就先点它（比盲按返回键更可靠）
        if initial.back and (self._is_dry_run() or self._foreground_ok()):
            self.log.info("点击「返回」按钮：%s", initial.back[0])
            if self._safe_click(initial.back[0]):
                self.env.sleep(max(0.8, flow.post_back_wait))
                if self._has_start_button():
                    return True

        for _ in range(max(0, flow.back_tries)):
            self._check_stop()
            if hard_deadline and self.env.now() >= hard_deadline:
                self.log.warning("已到截止时间，停止恢复")
                return False
            if flow.back_keys and not self._is_dry_run() and not self._foreground_ok():
                self.log.warning("目标窗口不在前台，跳过返回按键（避免按到别的窗口）")
                break
            for key in flow.back_keys:
                self.log.info("按 %s 返回开始界面", key)
                self.env.press(key)
                self.env.sleep(0.35)
            self.env.sleep(max(0.5, flow.post_back_wait))
            if self._has_start_button():
                return True

        timeout = max(5.0, flow.recover_timeout)
        if hard_deadline:
            remaining = (hard_deadline - self.env.now()).total_seconds()
            timeout = min(timeout, max(0.5, remaining))
        deadline = self.env.monotonic() + timeout
        while self.env.monotonic() < deadline:
            self._check_stop()
            scan2 = self._scan()
            if scan2.start:
                self.log.info("已回到开始界面")
                return True
            if not scan2.windows and not self._pids_of_app():
                self._open_app()
            self.env.sleep(0.6)
        self.log.warning("恢复开始界面超时，继续重试")
        return False

    def _has_start_button(self) -> bool:
        scan = self._scan()
        return bool(scan.start)

    # ------------------------------------------------------------ 杂项

    def _on_success(self, scan: ScanResult) -> None:
        self.log.info("成功进入游戏！（共点击 %d 次）", self._attempts)

    def _check_stop(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            raise StopRequest("收到停止信号")

    def _check_abort(self) -> None:
        """急停检查：Ctrl+C / F9 / 鼠标甩到左上角。"""
        self._check_stop()
        hit = self.env.failsafe()
        if hit:
            raise StopRequest("触发急停：%s" % hit)

    def _save_failure_frame(self, frame: np.ndarray) -> None:
        if self._frame_saved:
            return
        self._frame_saved = True
        try:
            path = Path(self.cfg.log_dir) / ("fail-%s.png" % datetime.now().strftime("%Y%m%d-%H%M%S"))
            capture.save_png(frame, path)
            self.log.info("已保存失败画面：%s", path)
        except Exception as exc:  # pragma: no cover
            self.log.debug("保存失败画面失败: %s", exc)

    def _status(self, attempt: int, phase: str, next_click_at: float) -> None:
        mono = self.env.monotonic()
        if mono - self._last_status < 1.0:
            return
        self._last_status = mono
        if phase == "waiting":
            text = "已点击 %d 次，等待结果…" % attempt
        elif next_click_at > mono:
            text = "已点击 %d 次，%.1f 秒后进行下一次点击" % (attempt, next_click_at - mono)
        else:
            text = "已点击 %d 次，等待按钮可用…" % attempt
        self.env.set_title("FUS｜%s｜%s" % (self.app.display_name, text))
