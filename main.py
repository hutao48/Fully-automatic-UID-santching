"""FUS —— 命令行入口。

常用命令：
    python main.py --doctor                     # 环境/模板/窗口自检（推荐先跑）
    python main.py                              # 按 config.json 执行
    python main.py --at "2026-12-04 10:00:00"   # 临时改时间
    python main.py --at "in 30s" --dry-run      # 30 秒后演示（不真的点击）
    python main.py --target genshin             # 换游戏方案
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # 友好提示：缺依赖时不要甩一屏 traceback
    import numpy  # noqa: F401
    import PIL  # noqa: F401
except ImportError as exc:
    print("缺少依赖：%s" % exc.name)
    print("请先在项目目录运行：pip install -r requirements.txt")
    raise SystemExit(1)

from autolaunch import __version__, capture, gamefinder, paths, schedule, win32
from autolaunch.adapters import DryRunEnv, RealEnv
from autolaunch.config import (Config, ConfigError, app_summary, load_config,
                               refresh_warnings, validate_config)
from autolaunch.engine import Engine, EngineError, RunResult


# ---------------------------------------------------------------- 日志

def setup_logging(log_dir: Path, verbose: bool) -> tuple[logging.Logger, Path]:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / ("fus-%s.log" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    logger = logging.getLogger("autolaunch")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    console = logging.StreamHandler(stream=sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    logger.addHandler(console)

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(file_handler)

    logger.propagate = False
    return logger, log_path


def safe_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[attr-defined]
        except Exception:
            pass


# ---------------------------------------------------------------- 参数

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="FUS：定时启动游戏/启动器，自动点击「开始游戏」，开服后记录 UID",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python main.py --doctor
  python main.py
  python main.py --at "2026-12-04 10:00:00"
  python main.py --at "in 30s" --dry-run --verbose
  python main.py --target genshin --interval 2
""",
    )
    parser.add_argument("--config", default=None,
                        help="配置文件路径（默认用数据目录里的 config.json）")
    parser.add_argument("--target", help="使用哪个游戏方案（apps 里的名字），默认用配置里的 target")
    parser.add_argument("--at", "--time", dest="at", help="临时指定时间，如 '2026-12-04 10:00'、'10:00'、'in 30m'")
    parser.add_argument("--pre-launch", type=float, help="提前多少秒启动软件（覆盖配置）")
    parser.add_argument("--interval", type=float, help="点击间隔秒数（覆盖配置）")
    parser.add_argument("--max-attempts", type=int, help="最多点击次数，0=不限（覆盖配置）")
    parser.add_argument("--threshold", type=float, help="模板匹配阈值 0~1（覆盖配置）")
    parser.add_argument("--scales", help="多尺度，如 0.9,1.0,1.1（覆盖配置）")
    parser.add_argument("--backend", choices=["auto", "cv2", "numpy"], help="模板匹配后端")
    parser.add_argument("--log-dir", help="日志目录（覆盖配置）")
    parser.add_argument("--gui", action="store_true", help="打开图形界面（推荐，适合日常使用）")
    parser.add_argument("--doctor", action="store_true", help="自检：环境、时区、窗口、模板、实时识别")
    parser.add_argument("--self-test", action="store_true",
                        help="端到端自测：弹出一个假窗口，验证识别→点击→成功判定（约 8 秒）")
    parser.add_argument("--once", action="store_true", help="只截一帧做一次识别然后退出（排查模板）")
    parser.add_argument("--dry-run", action="store_true", help="演示模式：识别但绝不点击/启动/按键")
    parser.add_argument("--no-clock-check", action="store_true", help="跳过 NTP 校时")
    parser.add_argument("--no-elevate", action="store_true",
                        help="不自动申请管理员权限（目标程序是管理员运行时可能点不动）")
    parser.add_argument("--no-beep", action="store_true", help="成功时不提示音")
    parser.add_argument("--list-targets", action="store_true", help="列出配置里的所有游戏方案")
    parser.add_argument("--find-games", action="store_true",
                        help="自动检测本机装了哪些游戏/启动器（换电脑后查路径用）")
    parser.add_argument("--version", action="version", version="FUS v%s" % __version__)
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return parser


def apply_overrides(cfg: Config, args: argparse.Namespace) -> None:
    if args.target:
        if args.target not in cfg.apps:
            raise ConfigError("--target %r 不存在，可选：%s" % (args.target, ", ".join(sorted(cfg.apps))))
        cfg.target = args.target
        refresh_warnings(cfg)
    if args.at:
        cfg.target_dt = schedule.parse_when(args.at)
    if args.pre_launch is not None:
        cfg.pre_launch_seconds = max(0.0, args.pre_launch)
    if args.interval is not None:
        cfg.flow.click_interval = float(args.interval)
    if args.max_attempts is not None:
        cfg.flow.max_attempts = int(args.max_attempts)
    if args.threshold is not None:
        cfg.vision.threshold = float(args.threshold)
    if args.scales:
        cfg.vision.scales = [float(s) for s in args.scales.split(",") if s.strip()]
    if args.backend:
        cfg.vision.backend = args.backend
    if args.log_dir:
        cfg.log_dir = Path(args.log_dir).resolve()
    if args.no_beep:
        cfg.flow.beep = False
    if args.no_clock_check:
        cfg.check_clock = False
    validate_config(cfg)  # 命令行覆盖后也要重新校验，避免绕过配置检查


# ---------------------------------------------------------------- 自检

def _describe_role_templates(app) -> list[str]:
    lines = []
    for role in ("start_button", "next_button", "success", "error_popup",
                 "maintenance", "back_button"):
        names = app.templates.get(role) or []
        if not names:
            continue
        loaded = [t for t in app.template_objects if t.role == role]
        sizes = ", ".join("%s(%dx%d)" % (t.path.name, t.w, t.h) for t in loaded)
        lines.append("    %-12s %s%s" % (role + ":", sizes or "(未加载)", ""))
    return lines


def _annotate(frame, matches, path: Path) -> None:
    from PIL import Image, ImageDraw

    image = Image.fromarray(frame).convert("RGB")
    draw = ImageDraw.Draw(image)
    for match in matches:
        color = (0, 255, 0) if match.role in ("start_button", "success") else (255, 200, 0)
        draw.rectangle([match.x, match.y, match.x + match.w, match.y + match.h], outline=color, width=3)
        draw.text((match.x, max(0, match.y - 14)),
                  "%s %.2f" % (match.role, match.score), fill=color)
    capture.save_png(image, path)


def run_doctor(cfg: Config | None, logger: logging.Logger) -> int:
    print("=" * 72)
    print("FUS v%s 自检" % __version__)
    print("=" * 72)
    print("Python      :", sys.version.split()[0], "(%s)" % ("64-bit" if sys.maxsize > 2**32 else "32-bit"))
    print("解释器路径  :", sys.executable)
    print("DPI 感知    :", win32.enable_dpi_awareness())
    print("管理员权限  :", "是" if win32.is_elevated() else
          "否（目标程序若以管理员运行，点击会失败，请用 启动FUS.bat 或右键「以管理员身份运行」）")
    print("屏幕        :", win32.screen_size_text())
    print("设备时区    :", schedule.describe_tz(), " 当前时间:", schedule.format_dt(schedule.local_now()))
    print("程序目录    :", paths.resource_dir())
    print("数据目录    :", paths.data_dir())

    try:
        import cv2
        print("匹配后端    : OpenCV %s（快）" % cv2.__version__)
    except Exception:
        print("匹配后端    : numpy（未安装 OpenCV，速度较慢，可 pip install opencv-python）")

    if cfg is None:
        print("\n未找到可用配置，跳过配置相关检查")
        return 0

    app = cfg.app
    print("\n配置文件    :", cfg.path)
    print("当前方案    : %s (%s)" % (app.key, app.display_name))
    print("方案详情    :", app_summary(app))
    print("计划时间    :", schedule.format_dt(cfg.target_dt), "（时区", schedule.describe_tz(cfg.target_dt), "）")
    print("启动路径    :", app.launch_path or app.launch_uri or app.launch_command or "(未配置)")
    if app.launch_path and not gamefinder.is_valid_exe(app.launch_path):
        print("  [警告] 启动路径不存在（换电脑后常见，运行时会自动查找）")
    print("游戏目录检测:")
    if app.launch_command or app.launch_uri:
        print("  (该方案用命令/URI 启动，不需要检测 exe)")
    else:
        detection = gamefinder.detect_app(app, budget_seconds=8.0)
        if detection.install is not None:
            print("  找到：%s" % detection.install.exe)
            print("  来源：%s%s" % (detection.install.source,
                                     ("，游戏：" + detection.install.game)
                                     if detection.install.game else ""))
        else:
            print("  没有找到启动程序")
            for line in detection.attempts:
                print("    · %s" % line)
    print("模板目录    :", app.template_dir)
    print("模板明细:")
    lines = _describe_role_templates(app)
    print("\n".join(lines) if lines else "    (没有任何模板，请先截取「开始游戏」按钮)")
    if cfg.warnings:
        print("配置警告:")
        for warning in cfg.warnings:
            print("  -", warning)

    print("\n匹配中的窗口:")
    windows = win32.find_windows(
        title_contains=app.window_title_contains,
        title_regex=app.window_title_regex,
        class_contains=app.window_class_contains,
        exe_names=app.window_exe_names,
    )
    if not windows:
        print("  (没有找到目标窗口，先手动打开软件再运行 --doctor 更有意义)")
    for window in windows:
        print("  ", window)

    print("\n进程:")
    for name, pids in win32.running_processes(app.process_names).items():
        print("  %-24s %s" % (name, pids or "未运行"))
    for name, pids in win32.running_processes(app.watch_processes).items():
        if pids:
            print("  [游戏进程] %-14s %s" % (name, pids))

    print("\n实时识别（会截一帧）:")
    env = RealEnv(cfg, logger)
    engine = Engine(cfg, logger, env)
    try:
        scan = engine.scan_once()
    except Exception as exc:
        print("  截图/识别失败:", exc)
        return 1
    if scan.frame is not None:
        print("  截图尺寸:", scan.frame.shape[1], "x", scan.frame.shape[0],
              "；是否黑屏:", capture.is_black_frame(scan.frame))
        print("  命中窗口:", [str(w) for w in scan.windows] or "无")
        if scan.matches:
            for match in scan.matches:
                print("   ", match)
        else:
            print("   （没有匹配到任何模板）")
        out = Path(cfg.log_dir) / ("doctor-%s.png" % datetime.now().strftime("%Y%m%d-%H%M%S"))
        try:
            _annotate(scan.frame, scan.matches, out)
            print("  已保存标注截图:", out)
        except Exception as exc:
            print("  保存标注截图失败:", exc)
    return 0


def run_once(cfg: Config, logger: logging.Logger) -> int:
    if not cfg.app.template_objects:
        logger.error("方案「%s」没有任何模板，请先用 tools/capture_template.py 截取按钮",
                     cfg.app.display_name)
        return 1
    env = RealEnv(cfg, logger)
    engine = Engine(cfg, logger, env)
    try:
        scan = engine.scan_once()
    except Exception as exc:
        logger.error("识别失败: %s", exc)
        return 1
    logger.info("命中窗口: %s", [str(w) for w in scan.windows] or "无")
    if not scan.matches:
        logger.warning("没有匹配到任何模板（阈值 %.2f）。可调低 --threshold 或用 --doctor 看标注截图",
                       cfg.vision.threshold)
        return 2
    for match in scan.matches:
        logger.info("命中: %s", match)
    return 0


# ---------------------------------------------------------------- 主流程

def _print_result(result: RunResult, logger: logging.Logger) -> int:
    text = {
        "success": "成功启动游戏",
        "max_attempts": "达到最大尝试次数，停止",
        "deadline": "到达截止时间，停止",
        "timeout": "等待/总超时，停止",
        "recovery_limit": "自动恢复次数过多，停止",
        "vision_error": "截图/识别失败，停止",
        "stopped": "已手动停止",
        "error": "执行失败",
    }.get(result.reason, result.reason)
    elapsed = ""
    if result.started_at and result.finished_at:
        elapsed = "，用时 %s" % schedule.human_duration(
            (result.finished_at - result.started_at).total_seconds())
    logger.info("=" * 60)
    logger.info("任务结束：%s（点击 %d 次%s）", text, result.attempts, elapsed)
    if result.detail:
        logger.info("说明：%s", result.detail)
    code = {"success": 0, "max_attempts": 2, "deadline": 3, "timeout": 4,
            "recovery_limit": 5, "vision_error": 6, "stopped": 130}.get(result.reason, 1)
    return code


def main(argv: list[str] | None = None) -> int:
    safe_console()
    args = build_parser().parse_args(argv)
    win32.enable_dpi_awareness()

    if args.gui:
        from gui import main as gui_main
        return gui_main()

    if args.self_test:
        from selftest import run_selftest
        return run_selftest()

    # 目标启动器/游戏通常以管理员权限运行，脚本也必须提权才能 SendInput 点击
    needs_admin = not (args.doctor or args.once or args.dry_run or args.list_targets
                       or args.find_games)
    if needs_admin and not win32.is_elevated():
        if args.no_elevate:
            print("[警告] 当前不是管理员：目标程序若以管理员运行，点击会被系统拦截。")
        else:
            print("=" * 68)
            print("目标启动器/游戏以管理员权限运行，本脚本也需要管理员权限才能点击。")
            print("正在请求管理员权限（会弹出 UAC 窗口，请选择「是」）…")
            if win32.relaunch_elevated(sys.argv[1:]):
                return 0
            print("未获得管理员权限，已退出。请右键「启动FUS.bat」→「以管理员身份运行」，"
                  "或使用桌面/开始菜单里的 FUS 快捷方式。")
            return 1

    paths.ensure_user_files()
    config_path = Path(args.config) if args.config else paths.user_config_path()

    cfg: Config | None = None
    try:
        cfg = load_config(config_path)
    except ConfigError as exc:
        print("[配置错误] %s" % exc)
        if not (args.doctor or args.once or args.find_games):
            return 1

    log_dir = Path(args.log_dir).resolve() if args.log_dir else (
        cfg.log_dir if cfg else paths.user_logs_dir())
    logger, log_path = setup_logging(log_dir, args.verbose)
    logger.info("FUS v%s 启动", __version__)
    logger.info("日志文件：%s", log_path)

    if cfg is not None:
        try:
            apply_overrides(cfg, args)
        except (ConfigError, ValueError) as exc:
            logger.error("参数错误：%s", exc)
            return 1

    if args.find_games:
        print("本机检测到的游戏/启动器（启动器安装记录 + 常见安装位置）：")
        installs = gamefinder.detect_installed_games()
        if not installs:
            print("  (没有找到；如果游戏装在特殊位置，可在界面点「自动查找」)")
        for install in installs:
            extra = install.game or install.source
            print("  %-52s %s" % (install.exe, extra))
        if cfg is not None and cfg.app.launch_path:
            ok = gamefinder.is_valid_exe(cfg.app.launch_path)
            print("\n当前方案「%s」的启动路径：%s → %s"
                  % (cfg.app.display_name, cfg.app.launch_path,
                     "存在" if ok else "不存在（运行时会自动查找）"))
        return 0

    if args.list_targets:
        if cfg is None:
            print("没有可用配置")
            return 1
        for key, app in cfg.apps.items():
            mark = "→" if key == cfg.target else " "
            has_start = any((app.template_dir / name).exists()
                            for name in app.templates.get("start_button", []))
            exe_state = ("存在" if gamefinder.is_valid_exe(app.launch_path)
                         else "不存在") if app.launch_path else "未配置"
            print("%s %-12s %-28s start_button模板:%s 启动路径:%s" % (
                mark, key, app.display_name, "有" if has_start else "无", exe_state))
        return 0

    if args.doctor:
        return run_doctor(cfg, logger)

    if cfg is None:
        return 1

    if args.once:
        return run_once(cfg, logger)

    # 换电脑/换游戏目录后配置里的路径可能失效，开跑前自动修正（失败就直接报清楚）
    try:
        install = gamefinder.resolve_target(cfg, logger)
    except gamefinder.GameNotFoundError as exc:
        for line in exc.attempts:
            logger.warning("  · %s", line)
        logger.error("找不到启动程序：%s", exc)
        return 1
    if install is not None and install.source != gamefinder.CONFIG_SOURCE:
        logger.info("本次使用自动找到的启动程序：%s", install.exe)

    if cfg.target_dt < schedule.local_now():
        logger.warning("计划时间 %s 已经过去，将立即开始", schedule.format_dt(cfg.target_dt))

    # NTP 校时
    if cfg.check_clock:
        logger.info("正在检查本机时钟（NTP）…")
        measured = schedule.measure_clock_offset(timeout=1.0)
        if measured is None:
            logger.warning("NTP 校时失败（可能被防火墙拦截），使用本机时钟")
        else:
            offset = measured["offset"]
            logger.info("本机时钟偏差 %+.3f 秒（服务器 %s，往返 %.0f ms）",
                        offset, measured["server"], measured["rtt"] * 1000)
            if abs(offset) > 10.0:
                logger.warning("本机时钟偏差超过 10 秒，不可信也不自动校正；"
                               "请先在 Windows 设置里同步时间")
            elif abs(offset) > 2.0:
                logger.warning("本机时钟偏差较大，建议先在 Windows 设置里同步时间")
            if cfg.apply_clock_offset and 0.02 < abs(offset) <= 10.0:
                cfg.clock_offset_seconds = offset
                if offset > 0:
                    logger.info("本机时间比标准时间慢 %.2f 秒，触发时机会相应提前 %.2f 秒",
                                offset, offset)
                else:
                    logger.info("本机时间比标准时间快 %.2f 秒，触发时机会相应延后 %.2f 秒",
                                -offset, -offset)

    env = RealEnv(cfg, logger)
    if args.dry_run:
        env = DryRunEnv(env, logger)  # type: ignore[assignment]
        logger.warning("演示模式：只识别不点击，不会启动程序")

    stop_event = threading.Event()
    original_handlers: dict[int, object] = {}

    def _handle_signal(signum, _frame) -> None:
        if stop_event.is_set():
            logger.warning("再次收到中断，强制退出")
            os._exit(130)
        logger.warning("收到中断信号（Ctrl+C），正在安全停止…（再按一次强制退出）")
        stop_event.set()

    for sig in (signal.SIGINT, getattr(signal, "SIGBREAK", None)):
        if sig is None:
            continue
        try:
            original_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    engine = Engine(cfg, logger, env, stop_event=stop_event)
    try:
        result = engine.run()
    except KeyboardInterrupt:
        logger.warning("已中断")
        return 130
    except EngineError as exc:
        logger.error("执行失败：%s", exc)
        return 1
    except Exception:
        logger.error("发生未预期的错误：\n%s", traceback.format_exc())
        return 1
    finally:
        win32.keep_awake(False)
        for sig, handler in original_handlers.items():
            try:
                signal.signal(sig, handler)  # type: ignore[arg-type]
            except (ValueError, OSError):
                pass

    return _print_result(result, logger)


if __name__ == "__main__":
    sys.exit(main())
