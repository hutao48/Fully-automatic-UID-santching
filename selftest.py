"""自测：用一个假「启动器」窗口验证完整链路。

链路：创建窗口 → 截图 → 模板识别 → 聚焦窗口 → 鼠标点击 → 识别成功标记。

运行：
    python selftest.py            # 或 python main.py --self-test
说明：自测会占用约 8 秒的屏幕焦点和鼠标（点击后自动把鼠标移回原位）。
按 Esc 可随时取消。
"""

from __future__ import annotations

import json
import logging
import sys
import tempfile
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
from PIL import Image, ImageDraw

from autolaunch import win32
from autolaunch.adapters import RealEnv
from autolaunch.config import load_config
from autolaunch.engine import Engine

WIDTH, HEIGHT = 960, 560
TITLE = "FUS SELF TEST"
BUTTON = (585, 425, 915, 515)
SUCCESS_BOX = (WIDTH // 2 - 150, 70, WIDTH // 2 + 150, 135)


def draw(state: str) -> np.ndarray:
    image = Image.new("RGB", (WIDTH, HEIGHT), (18, 22, 34))
    draw_image = ImageDraw.Draw(image)
    draw_image.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), outline=(70, 82, 120), width=3)
    draw_image.text((32, 28), "FUS SELF TEST - FAKE LAUNCHER", fill=(150, 165, 210))
    draw_image.text((32, 56), "This window will be focused and clicked automatically.",
                    fill=(110, 125, 160))
    draw_image.text((32, 82), "Press Esc to cancel.", fill=(110, 125, 160))
    if state == "start":
        draw_image.rounded_rectangle(BUTTON, radius=28, fill=(255, 214, 10))
        draw_image.text((BUTTON[0] + 105, BUTTON[1] + 32), "START GAME", fill=(25, 25, 25))
    else:
        draw_image.rectangle(SUCCESS_BOX, fill=(0, 170, 90))
        draw_image.text((SUCCESS_BOX[0] + 75, SUCCESS_BOX[1] + 24), "IN GAME", fill=(255, 255, 255))
    return np.asarray(image)


class SelfTestApp:
    def __init__(self, root) -> None:
        import tkinter as tk
        from PIL import ImageTk

        self.tk = tk
        self.ImageTk = ImageTk
        self.root = root
        self.state = "start"
        self.clicks = 0
        root.title(TITLE)
        root.geometry("%dx%d+200+150" % (WIDTH, HEIGHT))
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        root.resizable(False, False)
        self.canvas = tk.Canvas(root, width=WIDTH, height=HEIGHT,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_click)
        root.update()
        self._render()

    def _render(self) -> None:
        image = Image.fromarray(draw(self.state))
        self.photo = self.ImageTk.PhotoImage(image)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

    def _on_click(self, event) -> None:
        if self.state != "start":
            return
        x1, y1, x2, y2 = BUTTON
        if x1 <= event.x <= x2 and y1 <= event.y <= y2:
            self.clicks += 1
            self.state = "success"
            self._render()

    def close(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass


def run_selftest() -> int:
    win32.enable_dpi_awareness()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")
    logger = logging.getLogger("autolaunch")

    import tkinter as tk

    root = tk.Tk()
    app = SelfTestApp(root)

    tmpdir = tempfile.TemporaryDirectory(prefix="autolaunch-selftest-")
    tmp = Path(tmpdir.name)
    templates = tmp / "templates"
    templates.mkdir()
    start_image = draw("start")
    success_image = draw("success")
    Image.fromarray(start_image[BUTTON[1]:BUTTON[3], BUTTON[0]:BUTTON[2]]).save(
        templates / "start_button.png")
    Image.fromarray(success_image[SUCCESS_BOX[1]:SUCCESS_BOX[3],
                                  SUCCESS_BOX[0]:SUCCESS_BOX[2]]).save(
        templates / "success.png")

    config = {
        "target": "selftest",
        "schedule": {
            "time": (datetime.now().astimezone() + timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S"),
            "pre_launch_seconds": 0,
            "check_clock": False,
            "keep_screen_on": False,
        },
        "apps": {
            "selftest": {
                "name": "自测窗口",
                "launch": {},
                "window": {"title_contains": [TITLE]},
                "template_dir": "templates",
                "templates": {"start_button": ["start_button.png"],
                              "success": ["success.png"]},
                "success_on_launch": False,
                "watch_processes": [],
            }
        },
        "flow": {
            "click_interval": 1.0,
            "result_wait": 2.0,
            "enter_timeout": 8.0,
            "poll_interval": 0.2,
            "beep": False,
            "failsafe": True,
            "back_keys": [],
            "max_attempts": 3,
            "ready_timeout": 30,
            "total_timeout": 40,
        },
        "vision": {"threshold": 0.8, "scales": [1.0]},
        "logging": {"dir": str(tmp / "logs")},
    }
    (tmp / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    cfg = load_config(tmp / "config.json")

    stop_event = threading.Event()
    holder: dict = {}

    def worker() -> None:
        try:
            env = RealEnv(cfg, logger)
            engine = Engine(cfg, logger, env, stop_event=stop_event)
            holder["result"] = engine.run()
        except Exception:
            holder["error"] = traceback.format_exc()
        finally:
            holder["done"] = True

    def cancel(_event=None) -> None:
        stop_event.set()
        app.close()

    root.bind("<Escape>", cancel)
    logger.info("自测窗口已创建，约 5 秒后开始识别并点击（按 Esc 取消）")
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    def poll() -> None:
        if holder.get("done"):
            root.after(200, app.close)
            return
        try:
            root.after(100, poll)
        except Exception:
            pass

    try:
        root.after(100, poll)
        root.mainloop()
    except Exception:
        pass
    thread.join(timeout=5)
    tmpdir.cleanup()

    if "error" in holder:
        print("\n自测失败（异常）：\n" + holder["error"])
        return 1
    result = holder.get("result")
    if result is not None and result.reason == "success" and app.clicks >= 1:
        print("\n自测通过：截图识别 → 聚焦窗口 → 鼠标点击 → 成功判定 全部正常。")
        return 0
    print("\n自测失败：reason=%s，窗口收到点击次数=%d"
          % (getattr(result, "reason", "未知"), app.clicks))
    return 1


if __name__ == "__main__":
    sys.exit(run_selftest())
