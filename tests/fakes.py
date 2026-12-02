"""测试用的假环境和假时钟。"""

from __future__ import annotations

from datetime import datetime, timedelta



class FakeWindow:
    def __init__(self, hwnd=1, title="Fake Window", rect=(0, 0, 800, 600),
                 minimized=False, exe="fake.exe", class_name="FakeClass", pid=100):
        self.hwnd = hwnd
        self.title = title
        self.x, self.y, self.w, self.h = rect
        self.minimized = minimized
        self.exe = exe
        self.class_name = class_name
        self.pid = pid

    @property
    def rect(self):
        return (self.x, self.y, self.w, self.h)

    def __str__(self):
        return "FakeWindow(%s)" % self.title


class FakeEnv:
    """实现 Engine 需要的 Env 协议。sleep 会推进虚拟时间。"""

    def __init__(self, start_dt: datetime, windows=None):
        self.dt = start_dt
        self.mono = 1000.0
        self.windows = list(windows) if windows is not None else [FakeWindow()]
        self.windows_after_launch = [FakeWindow()]
        self.processes = {}
        self.clicks = []
        self.click_times = []
        self.keys = []
        self.focused = []
        self.launches = 0
        self.launch_times = []
        self.terminated = []
        self.beeps = 0
        self.title = ""
        self.awake = None
        self.failsafe_message = None
        self.click_time = None
        self.frame_fn = None
        self.click_hook = None
        self.grab_hook = None

    # ---- 时间

    def now(self):
        return self.dt

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        seconds = max(0.0, float(seconds))
        self.dt += timedelta(seconds=seconds)
        self.mono += seconds

    # ---- 屏幕

    def grab(self):
        if self.grab_hook is not None:
            self.grab_hook(self)
        return self.frame_fn(self)

    def origin(self):
        return (0, 0)

    # ---- 输入

    def click(self, x, y):
        self.clicks.append((int(x), int(y)))
        self.click_times.append(self.dt)
        if self.click_hook is not None:
            self.click_hook(self, int(x), int(y))

    def press(self, key):
        self.keys.append(key)

    def focus(self, hwnd):
        self.focused.append(hwnd)
        return True

    def foreground_hwnd(self):
        return self.windows[0].hwnd if self.windows else 0

    # ---- 窗口/进程

    def find_windows(self, app):
        return list(self.windows)

    def running(self, names):
        result = {}
        for name in names:
            key = name.lower()
            result[key] = list(self.processes.get(key, []))
        return result

    def launch(self, app):
        self.launches += 1
        self.launch_times.append(self.dt)
        self.windows = list(self.windows_after_launch)

    def terminate(self, pids):
        self.terminated.extend(pids)
        return list(pids)

    # ---- 杂项

    def failsafe(self):
        return self.failsafe_message

    def keep_awake(self, enable):
        self.awake = enable

    def beep(self, times=1):
        self.beeps += 1

    def set_title(self, text):
        self.title = text
