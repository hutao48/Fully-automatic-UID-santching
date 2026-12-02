"""状态机主流程测试（假时钟 + 假屏幕 + 假鼠标）。

覆盖：定时启动、提前启动、模板成功、弹窗重试、次数上限、进程启动成功、急停、缺模板报错。
"""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

from autolaunch.config import load_config
from autolaunch.engine import Engine, EngineError
from tests.fakes import FakeEnv, FakeWindow

WIDTH, HEIGHT = 800, 600
START_POS = (120, 380)
START_SIZE = (90, 40)
SUCCESS_POS = (300, 120)
SUCCESS_SIZE = (80, 30)
ERROR_POS = (560, 450)
ERROR_SIZE = (70, 30)
NEXT_POS = (330, 470)
NEXT_SIZE = (150, 40)

logging.getLogger("autolaunch").addHandler(logging.NullHandler())
logging.getLogger("autolaunch").setLevel(logging.CRITICAL)


def pattern(width, height, seed):
    rng = np.random.default_rng(seed)
    return (rng.random((height, width, 3)) * 255).astype(np.uint8)


def paste(image, patch, x, y):
    result = image.copy()
    h, w = patch.shape[:2]
    result[y:y + h, x:x + w] = patch
    return result


def inside(x, y, pos, size):
    return pos[0] - 6 <= x <= pos[0] + size[0] + 6 and pos[1] - 6 <= y <= pos[1] + size[1] + 6


class ScenarioEnv(FakeEnv):
    def __init__(self, start_dt, frames):
        super().__init__(start_dt)
        self.frames = frames
        self.start_clicks = 0
        self.error_clicks = 0
        self.next_clicks = 0
        self.clicked_at = None
        self.click_hook = self._on_click
        self.frame_fn = self._frame

    def _on_click(self, env, x, y):
        if inside(x, y, START_POS, START_SIZE):
            self.start_clicks += 1
            self.clicked_at = self.dt
        elif inside(x, y, NEXT_POS, NEXT_SIZE):
            self.next_clicks += 1
        elif inside(x, y, ERROR_POS, ERROR_SIZE):
            self.error_clicks += 1

    def _frame(self, env):
        return self.frames(self)

    def elapsed(self):
        if self.clicked_at is None:
            return 0.0
        return (self.dt - self.clicked_at).total_seconds()


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "templates").mkdir()

        self.start_pattern = pattern(*START_SIZE, 1)
        self.success_pattern = pattern(*SUCCESS_SIZE, 2)
        self.error_pattern = pattern(*ERROR_SIZE, 3)
        self.next_pattern = pattern(*NEXT_SIZE, 4)
        Image.fromarray(self.start_pattern).save(self.root / "templates" / "start_button.png")
        Image.fromarray(self.success_pattern).save(self.root / "templates" / "success.png")
        Image.fromarray(self.error_pattern).save(self.root / "templates" / "error_popup.png")
        Image.fromarray(self.next_pattern).save(self.root / "templates" / "next_button.png")

        base = (np.random.default_rng(42).random((HEIGHT, WIDTH, 3)) * 40 + 80).astype(np.uint8)
        self.frame_loading = base
        self.frame_start = paste(base, self.start_pattern, *START_POS)
        self.frame_success = paste(base, self.success_pattern, *SUCCESS_POS)
        self.frame_error = paste(self.frame_start, self.error_pattern, *ERROR_POS)
        self.frame_next = paste(base, self.next_pattern, *NEXT_POS)

        self.base_dt = datetime(2026, 12, 4, 9, 59, 0).astimezone()
        self.cfg = self._make_config()

    def tearDown(self):
        self.tmp.cleanup()

    def _make_config(self, **overrides):
        flow = {
            "click_interval": 1.0,
            "result_wait": 2.0,
            "enter_timeout": 8.0,
            "launch_confirm_seconds": 2.0,
            "recover_timeout": 4.0,
            "poll_interval": 0.25,
            "max_attempts": 0,
            "back_keys": ["esc"],
            "back_tries": 1,
            "post_back_wait": 0.5,
            "beep": False,
        }
        flow.update(overrides.get("flow", {}))
        app = {
            "name": "测试游戏",
            "launch": {"path": str(self.root / "fake.exe")},
            "window": {"title_contains": ["Fake Window"]},
            "process_names": [],
            "template_dir": str(self.root / "templates"),
            "templates": {
                "start_button": ["start_button.png"],
                "next_button": ["next_button.png"],
                "success": ["success.png"],
                "error_popup": ["error_popup.png"],
            },
            "success_on_launch": True,
            "watch_processes": [],
        }
        app.update(overrides.get("app", {}))
        config = {
            "target": "test",
            "apps": {"test": app},
            "schedule": {"time": "2026-12-04 10:00:00", "pre_launch_seconds": 0},
            "flow": flow,
            "vision": {"threshold": 0.8, "scales": [1.0], "max_results": 2},
            "logging": {"dir": str(self.root / "logs"), "save_failure_frames": False},
        }
        path = self.root / "config.json"
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        cfg = load_config(path)
        cfg.target_dt = self.base_dt + timedelta(seconds=5)
        cfg.flow.beep = False
        return cfg

    def run_engine(self, env, cfg=None):
        cfg = cfg or self.cfg
        env.dt = self.base_dt
        env.mono = 1000.0
        engine = Engine(cfg, logging.getLogger("autolaunch"), env)
        return engine.run()

    # ------------------------------------------------------------ 场景

    def test_success_by_template(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            if env.elapsed() >= 4.0:
                return self.frame_success
            return self.frame_loading

        env = ScenarioEnv(self.base_dt, frames)
        result = self.run_engine(env)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(result.clicks), 1)

    def test_retry_after_error_popup(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            if env.start_clicks == 1:
                if env.error_clicks:
                    return self.frame_start
                return self.frame_loading if env.elapsed() < 1.0 else self.frame_error
            if env.elapsed() >= 4.0:
                return self.frame_success
            return self.frame_loading

        env = ScenarioEnv(self.base_dt, frames)
        result = self.run_engine(env)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(env.error_clicks, 1)
        self.assertGreaterEqual(len(env.clicks), 3)

    def test_max_attempts(self):
        def frames(env):
            return self.frame_start

        env = ScenarioEnv(self.base_dt, frames)
        cfg = self._make_config(flow={"max_attempts": 2, "result_wait": 1.0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "max_attempts", result.detail)
        self.assertEqual(result.attempts, 2)

    def test_success_by_new_process(self):
        def frames(env):
            if env.start_clicks and env.elapsed() > 1.5 and not env.processes.get("game.exe"):
                env.processes["game.exe"] = [4242]
            return self.frame_loading if env.start_clicks else self.frame_start

        env = ScenarioEnv(self.base_dt, frames)
        cfg = self._make_config(
            app={"templates": {"start_button": ["start_button.png"]},
                 "watch_processes": ["game.exe"], "success_on_launch": True},
            flow={"enter_timeout": 10.0, "launch_confirm_seconds": 2.0},
        )
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertEqual(result.attempts, 1)

    def test_prelaunch_and_schedule(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            return self.frame_success if env.elapsed() >= 1.0 else self.frame_loading

        env = ScenarioEnv(self.base_dt, frames)
        env.windows = []
        env.windows_after_launch = [FakeWindow()]
        cfg = self._make_config(flow={"enter_timeout": 8.0})
        cfg.target_dt = self.base_dt + timedelta(seconds=100)
        cfg.pre_launch_seconds = 60
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertEqual(env.launches, 1)
        self.assertAlmostEqual((env.launch_times[0] - self.base_dt).total_seconds(), 40, delta=0.5)
        self.assertTrue(env.click_times, "应该至少点击过一次")
        self.assertGreaterEqual((env.click_times[0] - self.base_dt).total_seconds(), 100 - 0.05)

    def test_failsafe_stops(self):
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_start)
        env.failsafe_message = "测试急停"
        result = self.run_engine(env)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(result.attempts, 0)
        self.assertEqual(env.clicks, [])

    def test_ready_timeout(self):
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_loading)
        cfg = self._make_config(flow={"ready_timeout": 2.0, "total_timeout": 0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "timeout", result.detail)
        self.assertIn("超时", result.detail)

    def test_total_timeout(self):
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_start)
        cfg = self._make_config(flow={"total_timeout": 3.0, "ready_timeout": 0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "timeout", result.detail)
        self.assertIn("总超时", result.detail)

    def test_success_before_click_is_ignored(self):
        # 一开始画面里就有成功标记（可能误判），但一次都没点过 -> 不应判成功
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_success)
        cfg = self._make_config(flow={"ready_timeout": 2.0, "total_timeout": 0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "timeout", result.detail)
        self.assertIn("超时", result.detail)

    def test_next_button_flow(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            if env.start_clicks == 1:
                if env.next_clicks:
                    return self.frame_start
                return self.frame_next
            return self.frame_success if env.elapsed() >= 2.0 else self.frame_loading

        env = ScenarioEnv(self.base_dt, frames)
        cfg = self._make_config(flow={"enter_timeout": 8.0, "result_wait": 1.0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertGreaterEqual(env.next_clicks, 1)
        self.assertEqual(result.attempts, 2)

    def test_assume_entered(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            return self.frame_loading   # 点击后画面变了，但没有开始按钮/成功标记

        env = ScenarioEnv(self.base_dt, frames)
        cfg = self._make_config(flow={"assume_entered_seconds": 2.0, "enter_timeout": 10.0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "success", result.detail)
        self.assertEqual(result.attempts, 1)

    def test_click_failure_limit(self):
        class BrokenClickEnv(ScenarioEnv):
            def click(self, x, y):
                raise OSError("拒绝访问")

        env = BrokenClickEnv(self.base_dt, lambda e: self.frame_start)
        cfg = self._make_config(flow={"click_interval": 0.5, "ready_timeout": 0,
                                      "total_timeout": 0})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "error", result.detail)
        self.assertIn("连续点击失败", result.detail)

    def test_late_start_still_works(self):
        def frames(env):
            if env.start_clicks == 0:
                return self.frame_start
            return self.frame_success if env.elapsed() >= 2.0 else self.frame_loading

        env = ScenarioEnv(self.base_dt, frames)
        cfg = self._make_config(flow={"ready_timeout": 60.0, "total_timeout": 0})
        cfg.target_dt = self.base_dt - timedelta(minutes=40)
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "success", result.detail)

    def test_recovery_limit(self):
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_error)
        cfg = self._make_config(flow={"max_recoveries": 1, "ready_timeout": 0,
                                      "total_timeout": 30})
        result = self.run_engine(env, cfg)
        self.assertEqual(result.reason, "recovery_limit", result.detail)
        self.assertIn("恢复次数", result.detail)

    def test_missing_templates_raises(self):
        cfg = self._make_config(app={"templates": {}})
        # 清空已加载模板
        cfg.app.template_objects = []
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_start)
        with self.assertRaises(EngineError):
            self.run_engine(env, cfg)

    def test_scan_once(self):
        env = ScenarioEnv(self.base_dt, lambda e: self.frame_start)
        engine = Engine(self.cfg, logging.getLogger("autolaunch"), env)
        scan = engine.scan_once()
        self.assertTrue(any(m.role == "start_button" for m in scan.matches), scan.matches)


if __name__ == "__main__":
    unittest.main()
