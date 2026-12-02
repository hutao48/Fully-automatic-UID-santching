"""Windows 底层封装：DPI 感知、窗口、进程、鼠标键盘、防休眠。

全部通过 ctypes 调用系统 API，不依赖 pywin32 / pyautogui。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Iterable, Sequence

if sys.platform != "win32":
    raise RuntimeError("autolaunch.win32 只支持 Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:  # pragma: no cover - 极老的系统
    dwmapi = None

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LONG = ctypes.c_long
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
BOOL = ctypes.c_int

# ---------------------------------------------------------------- 结构体定义

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", DWORD), ("u", _INPUTUNION)]


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", DWORD),
        ("cntUsage", DWORD),
        ("th32ProcessID", DWORD),
        ("th32DefaultHeapID", ULONG_PTR),
        ("th32ModuleID", DWORD),
        ("cntThreads", DWORD),
        ("th32ParentProcessID", DWORD),
        ("pcPriClassBase", LONG),
        ("dwFlags", DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


# ---------------------------------------------------------------- 常量

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

SW_RESTORE = 9
SW_SHOW = 5

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

DRIVE_FIXED = 3

SPI_GETFOREGROUNDLOCKTIMEOUT = 0x2001
SPI_SETFOREGROUNDLOCKTIMEOUT = 0x2000

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
DWMWA_EXTENDED_FRAME_BOUNDS = 9

VK: dict[str, int] = {
    "esc": 0x1B, "escape": 0x1B, "enter": 0x0D, "return": 0x0D,
    "space": 0x20, "tab": 0x09, "backspace": 0x08, "delete": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    "capslock": 0x14, "numlock": 0x90, "printscreen": 0x2C,
}
for _i in range(1, 13):
    VK["f" + str(_i)] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _c in "0123456789":
    VK[_c] = ord(_c)
VK.update({"-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA,
           "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC})
VK[chr(96)] = 0xC0

# ---------------------------------------------------------------- 函数签名声明

WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, wt.HWND, wt.LPARAM)

user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.EnumWindows.restype = BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = BOOL
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = BOOL
user32.GetForegroundWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = BOOL
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.BringWindowToTop.restype = BOOL
user32.SetActiveWindow.argtypes = [wt.HWND]
user32.SetActiveWindow.restype = wt.HWND
user32.SetFocus.argtypes = [wt.HWND]
user32.SetFocus.restype = wt.HWND
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(DWORD)]
user32.GetWindowThreadProcessId.restype = DWORD
user32.AttachThreadInput.argtypes = [DWORD, DWORD, BOOL]
user32.AttachThreadInput.restype = BOOL
kernel32.GetCurrentThreadId.restype = DWORD
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
user32.MapVirtualKeyW.restype = ctypes.c_uint
user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint
kernel32.SetConsoleTitleW.argtypes = [wt.LPCWSTR]
kernel32.SetConsoleTitleW.restype = BOOL
user32.SystemParametersInfoW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
user32.SystemParametersInfoW.restype = BOOL
user32.SetProcessDPIAware.restype = BOOL
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = BOOL
except AttributeError:  # pragma: no cover
    pass
try:
    user32.GetDpiForSystem.restype = ctypes.c_uint
except AttributeError:  # pragma: no cover
    pass

kernel32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, DWORD, wt.LPWSTR, ctypes.POINTER(DWORD)]
kernel32.QueryFullProcessImageNameW.restype = BOOL
kernel32.TerminateProcess.argtypes = [wt.HANDLE, ctypes.c_uint]
kernel32.TerminateProcess.restype = BOOL
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, DWORD]
kernel32.WaitForSingleObject.restype = DWORD
kernel32.CreateToolhelp32Snapshot.argtypes = [DWORD, DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = BOOL
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = BOOL
kernel32.GetLogicalDrives.argtypes = []
kernel32.GetLogicalDrives.restype = DWORD
kernel32.GetDriveTypeW.argtypes = [wt.LPCWSTR]
kernel32.GetDriveTypeW.restype = ctypes.c_uint
kernel32.SetThreadExecutionState.argtypes = [DWORD]
kernel32.SetThreadExecutionState.restype = DWORD

if dwmapi is not None:
    dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, DWORD, ctypes.c_void_p, DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

# ---------------------------------------------------------------- 权限

TOKEN_QUERY = 0x0008
TokenElevation = 20


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", DWORD)]


advapi32.OpenProcessToken.argtypes = [wt.HANDLE, DWORD, ctypes.POINTER(wt.HANDLE)]
advapi32.OpenProcessToken.restype = BOOL
advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                         DWORD, ctypes.POINTER(DWORD)]
advapi32.GetTokenInformation.restype = BOOL

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.ShellExecuteW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR,
                                   wt.LPCWSTR, ctypes.c_int]
_shell32.ShellExecuteW.restype = ctypes.c_void_p


def is_elevated(pid: int | None = None) -> bool:
    """判断本进程（或指定进程）是否以管理员身份运行。"""
    if pid is None:
        pid = os.getpid()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        token = wt.HANDLE()
        if not advapi32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            info = TOKEN_ELEVATION()
            size = DWORD(0)
            if not advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(info),
                                                ctypes.sizeof(info), ctypes.byref(size)):
                return False
            return bool(info.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


def relaunch_elevated(args, cwd: str | None = None) -> bool:
    """以管理员身份重新启动当前 Python 程序（会弹 UAC）。返回是否成功发起。"""
    params = subprocess.list2cmdline([str(a) for a in args])
    result = _shell32.ShellExecuteW(None, "runas", sys.executable, params, cwd, 1)
    code = int(result) if result else 0
    return code > 32


# ---------------------------------------------------------------- DPI

_dpi_ready = False


def enable_dpi_awareness() -> bool:
    """让本进程按物理像素工作（否则 150% 缩放下截图/坐标会错位）。"""
    global _dpi_ready
    if _dpi_ready:
        return True
    # Windows 10 1703+：Per-Monitor V2
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _dpi_ready = True
            return True
    except (AttributeError, OSError):
        pass
    # Windows 8.1+：Per-Monitor
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            _dpi_ready = True
            return True
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
        _dpi_ready = True
    except (AttributeError, OSError):
        pass
    return _dpi_ready


def dpi_scale() -> float:
    try:
        dpi = user32.GetDpiForSystem()
    except (AttributeError, OSError):
        dpi = 96
    return dpi / 96.0 if dpi else 1.0


# ---------------------------------------------------------------- 屏幕/虚拟桌面

def primary_screen_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def virtual_screen_rect() -> tuple[int, int, int, int]:
    """返回虚拟桌面 (x, y, width, height)。"""
    return (
        user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def cursor_position() -> tuple[int, int]:
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return int(p.x), int(p.y)


def set_cursor_position(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


# ---------------------------------------------------------------- 窗口

@dataclass
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int
    exe: str
    x: int
    y: int
    w: int
    h: int
    visible: bool
    minimized: bool

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def __str__(self) -> str:
        return "0x%08X [%s] %r %dx%d @%d,%d" % (self.hwnd, self.exe, self.title, self.w, self.h, self.x, self.y)


def _window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid_of(hwnd: int) -> int:
    pid = DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def process_path(pid: int) -> str:
    """进程完整 exe 路径（拿不到就返回空字符串）。"""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


def process_exe(pid: int) -> str:
    path = process_path(pid)
    return os.path.basename(path) if path else ""


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = RECT()
    if dwmapi is not None:
        # 用 DWM 外框，避免 Windows 10/11 的不可见边框导致坐标偏移
        if dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        ) == 0:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return 0, 0, 0, 0


def list_windows(include_invisible: bool = False) -> list[WindowInfo]:
    result: list[WindowInfo] = []

    def _callback(hwnd, _lparam):  # noqa: ANN001
        visible = bool(user32.IsWindowVisible(hwnd))
        if not visible and not include_invisible:
            return True
        title = _window_text(hwnd)
        if not title.strip():
            return True
        pid = _pid_of(hwnd)
        x, y, w, h = window_rect(hwnd)
        if w <= 0 or h <= 0:
            return True
        result.append(
            WindowInfo(
                hwnd=int(hwnd), title=title, class_name=_class_name(hwnd), pid=pid,
                exe=process_exe(pid), x=x, y=y, w=w, h=h,
                visible=visible, minimized=bool(user32.IsIconic(hwnd)),
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return result


def find_windows(
    title_contains: Sequence[str] = (),
    title_regex: Sequence[str] = (),
    class_contains: Sequence[str] = (),
    exe_names: Sequence[str] = (),
    include_invisible: bool = False,
) -> list[WindowInfo]:
    """按标题/类名/进程名过滤顶层窗口（不同条件之间为 AND，同一条件多个候选为 OR）。"""
    import re

    titles = [t.lower() for t in title_contains if t]
    classes = [c.lower() for c in class_contains if c]
    exes = [e.lower() for e in exe_names if e]
    patterns = [re.compile(p, re.IGNORECASE) for p in title_regex if p]
    found: list[WindowInfo] = []
    for win in list_windows(include_invisible=include_invisible):
        if titles and not any(t in win.title.lower() for t in titles):
            continue
        if patterns and not any(p.search(win.title) for p in patterns):
            continue
        if classes and not any(c in win.class_name.lower() for c in classes):
            continue
        if exes and not any(e == win.exe.lower() for e in exes):
            continue
        found.append(win)
    return found


def focus_window(hwnd: int) -> bool:
    """把窗口切到前台并恢复最小化。成功返回 True。"""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.15)
    if user32.GetForegroundWindow() == hwnd:
        return True

    # 先常规尝试
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.05)
    if user32.GetForegroundWindow() == hwnd:
        return True

    # 附加到前台线程输入队列后再设置
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    cur_thread = kernel32.GetCurrentThreadId()
    attached = False
    if fg_thread and fg_thread != cur_thread:
        attached = bool(user32.AttachThreadInput(cur_thread, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_thread, fg_thread, False)
    time.sleep(0.08)
    if user32.GetForegroundWindow() == hwnd:
        return True

    # 最后手段：临时把前台锁定超时设为 0
    old = DWORD(0)
    got = user32.SystemParametersInfoW(SPI_GETFOREGROUNDLOCKTIMEOUT, 0, ctypes.byref(old), 0)
    try:
        user32.SystemParametersInfoW(SPI_SETFOREGROUNDLOCKTIMEOUT, 0, None, 0)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.08)
    finally:
        if got:
            user32.SystemParametersInfoW(
                SPI_SETFOREGROUNDLOCKTIMEOUT, 0, ctypes.byref(old), 0
            )
    return user32.GetForegroundWindow() == hwnd


def is_foreground(hwnd: int) -> bool:
    return bool(hwnd) and user32.GetForegroundWindow() == hwnd


# ---------------------------------------------------------------- 进程

def list_processes() -> list[dict]:
    """返回 [{pid, ppid, exe}]。"""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return []
    entries: list[dict] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return []
        while True:
            entries.append({
                "pid": int(entry.th32ProcessID),
                "ppid": int(entry.th32ParentProcessID),
                "exe": entry.szExeFile,
            })
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return entries


def running_processes(names: Sequence[str]) -> dict[str, list[int]]:
    wanted = {n.lower() for n in names if n}
    result: dict[str, list[int]] = {n: [] for n in wanted}
    if not wanted:
        return result
    for p in list_processes():
        key = p["exe"].lower()
        if key in result:
            result[key].append(p["pid"])
    return result


def any_process_running(names: Sequence[str]) -> bool:
    return any(running_processes(names).values())


def fixed_drives() -> list[str]:
    """本机的固定磁盘根目录，如 ['C:\\', 'D:\\']（不含 U 盘/光驱/网络盘）。"""
    try:
        mask = int(kernel32.GetLogicalDrives())
    except Exception:  # pragma: no cover - 防御
        return []
    drives: list[str] = []
    for index in range(26):
        if not mask & (1 << index):
            continue
        root = "%s:\\" % chr(ord("A") + index)
        try:
            if int(kernel32.GetDriveTypeW(root)) == DRIVE_FIXED:
                drives.append(root)
        except Exception:  # pragma: no cover - 防御
            continue
    return drives


def terminate_pids(pids: Iterable[int], wait_seconds: float = 3.0) -> list[int]:
    killed: list[int] = []
    for pid in pids:
        if pid <= 0:
            continue
        h = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, int(pid))
        if not h:
            continue
        try:
            if kernel32.TerminateProcess(h, 1):
                kernel32.WaitForSingleObject(h, int(wait_seconds * 1000))
                killed.append(int(pid))
        finally:
            kernel32.CloseHandle(h)
    return killed


# ---------------------------------------------------------------- 鼠标

def _absolute_coords(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = virtual_screen_rect()
    nx = int(round((x - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535 / max(1, vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _send_inputs(inputs: Sequence[INPUT]) -> None:
    n = len(inputs)
    array = (INPUT * n)(*inputs)
    sent = user32.SendInput(n, array, ctypes.sizeof(INPUT))
    if sent != n:
        raise OSError(
            "SendInput 失败（%d/%d），目标程序可能有更高权限，请尝试以管理员身份运行本脚本" % (sent, n)
        )


def _mouse_input(flags: int, dx: int = 0, dy: int = 0) -> INPUT:
    item = INPUT(type=INPUT_MOUSE)
    item.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return item


def move_mouse(x: int, y: int) -> None:
    nx, ny = _absolute_coords(int(x), int(y))
    _send_inputs([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])


def mouse_down(button: str = "left") -> None:
    flags = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
    _send_inputs([_mouse_input(flags)])


def mouse_up(button: str = "left") -> None:
    flags = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
    _send_inputs([_mouse_input(flags)])


def click(x: int, y: int, button: str = "left", restore_cursor: bool = True,
          settle: float = 0.04) -> None:
    """移动到 (x, y) 单击一次。默认点击后把鼠标移回原位，尽量不打扰用户。"""
    old = cursor_position() if restore_cursor else None
    move_mouse(x, y)
    time.sleep(settle)
    mouse_down(button)
    try:
        time.sleep(0.02)
    finally:
        mouse_up(button)
    if old is not None:
        time.sleep(0.05)
        set_cursor_position(*old)


# ---------------------------------------------------------------- 键盘

# 这些键在 Windows 里属于"扩展键"，不加标志位时 NumLock 下可能变成小键盘键
EXTENDED_VK = {
    0x25, 0x26, 0x27, 0x28,      # 方向键
    0x24, 0x23, 0x21, 0x22,      # Home/End/PageUp/PageDown
    0x2D, 0x2E, 0x90, 0x2C,      # Insert/Delete/NumLock/PrintScreen
    0x5C,                        # 右 Win 键（左 Win 0x5B 不是扩展键）
}


def _key_input(vk: int, up: bool = False, use_scan: bool = False) -> INPUT:
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in EXTENDED_VK:
        flags |= KEYEVENTF_EXTENDEDKEY
    if use_scan:
        flags |= KEYEVENTF_SCANCODE
    item = INPUT(type=INPUT_KEYBOARD)
    item.ki = KEYBDINPUT(wVk=0 if use_scan else vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return item


def key_down(name: str) -> None:
    vk = VK.get(name.lower())
    if vk is None:
        raise ValueError("未知按键: %r" % (name,))
    _send_inputs([_key_input(vk, up=False)])


def key_up(name: str) -> None:
    vk = VK.get(name.lower())
    if vk is None:
        raise ValueError("未知按键: %r" % (name,))
    _send_inputs([_key_input(vk, up=True)])


def press_key(combo: str) -> None:
    """按一个键或组合键，如 "esc" / "ctrl+a" / "alt+f4"。"""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("按键为空")
    for mod in parts[:-1]:
        key_down(mod)
        time.sleep(0.015)
    try:
        key_down(parts[-1])
        time.sleep(0.03)
        key_up(parts[-1])
    finally:
        for mod in reversed(parts[:-1]):
            time.sleep(0.015)
            key_up(mod)


def is_key_pressed(name_or_vk):
    if isinstance(name_or_vk, int):
        vk = name_or_vk
    else:
        vk = VK.get(str(name_or_vk).lower())
        if vk is None:
            return False
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


# ---------------------------------------------------------------- 其它

_sleep_guard = False


def keep_awake(enable: bool = True) -> None:
    """阻止系统/屏幕休眠（等待开服期间很有用）。"""
    global _sleep_guard
    if enable:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
        _sleep_guard = True
    else:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        _sleep_guard = False


def set_console_title(text: str) -> None:
    try:
        kernel32.SetConsoleTitleW(text)
    except Exception:  # pragma: no cover
        pass


def beep(times: int = 1, freq: int = 880, duration_ms: int = 180) -> None:
    try:
        import winsound
        for _ in range(max(1, times)):
            winsound.Beep(freq, duration_ms)
            time.sleep(0.08)
    except Exception:  # pragma: no cover
        pass


def screen_size_text() -> str:
    w, h = primary_screen_size()
    vx, vy, vw, vh = virtual_screen_rect()
    return "主屏 %dx%d，虚拟桌面 %dx%d @(%d,%d)，缩放 %.2fx" % (w, h, vw, vh, vx, vy, dpi_scale())