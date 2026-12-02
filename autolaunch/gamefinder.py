r"""自动查找游戏安装目录。

FUS 的 config.json 里记录的是"某台电脑上"的游戏路径。换一台电脑后这个路径常常
不存在（例如配置里写 D:\miHoYo Launcher\...，实际却装在 E:\NormalGame\...），
直接启动就会报 [WinError 267] 目录名称无效。这个模块负责自动找到真正的 exe。

查找优先级（前面的找到就返回）：

1. 配置里的路径（存在就直接用，不做任何搜索）
2. 米哈游启动器 / HoYoPlay 的 gamedata.dat（里面的 installPath + gameExeName
   就是启动器记录的安装目录，换盘符也能读出来）
3. 正在运行的进程（QueryFullProcessImageNameW 拿到完整路径）
4. 常见安装位置（各固定盘符下的 miHoYo Launcher / HoYo Play / Program Files 等）
5. 限时的磁盘扫描（按目录名提示 + exe 文件名匹配）

所有搜索都有时间预算，不会把界面卡死。
"""

from __future__ import annotations

import os
import time
from collections import deque
from dataclasses import dataclass, field
from json import JSONDecoder
from pathlib import Path
from typing import Iterable, Sequence

from . import win32

CONFIG_SOURCE = "配置文件"
LAUNCHER_DATA_SOURCE = "启动器安装记录"
RUNNING_SOURCE = "正在运行的进程"
COMMON_SOURCE = "常见安装位置"
SCAN_SOURCE = "磁盘扫描"

# 深扫时不要进去的目录（太大 / 不可能装游戏）
SKIP_DIR_NAMES = {
    "$recycle.bin", "system volume information", "windows", "winsxs", "recovery",
    "perflogs", "msocache", "config.msi", "node_modules", ".git", ".svn",
    "appdata", "temp", "tmp", "cache", "caches", "crashdumps",
    "windows.old", "intel", "amd", "nvidia", "driverstore", "softwaredistribution",
}

# 通用启动器目录名（用于扫描和常见位置）
LAUNCHER_DIR_NAMES = ("miHoYo Launcher", "HoYo Play", "HoYoPlay", "miHoYoLauncher")
LAUNCHER_EXE_NAMES = ("launcher.exe", "HYP.exe")


@dataclass(frozen=True)
class GameDef:
    """一款已知游戏：exe 名、安装目录名、启动器内部的 gameBiz。"""

    key: str
    name: str
    exe_names: tuple[str, ...]
    folder_names: tuple[str, ...] = ()
    biz: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


KNOWN_GAMES: tuple[GameDef, ...] = (
    GameDef("petitplanet", "星布谷地", ("PetitPlanet.exe",), ("PetitPlanet Game",),
            ("hyg_cn", "hyg_global"), ("petitplanet", "petit planet", "星布谷地")),
    GameDef("genshin", "原神", ("YuanShen.exe", "GenshinImpact.exe"),
            ("Genshin Impact Game", "Genshin Impact game"),
            ("hk4e_cn", "hk4e_global"), ("genshin", "原神", "yuanshen")),
    GameDef("starrail", "崩坏：星穹铁道", ("StarRail.exe",),
            ("Star Rail Game", "Star Rail Games"), ("hkrpg_cn", "hkrpg_global"),
            ("starrail", "star rail", "崩铁", "星穹铁道", "hkrpg")),
    GameDef("zzz", "绝区零", ("ZenlessZoneZero.exe",), ("ZenlessZoneZero Game",),
            ("nap_cn", "nap_global"), ("zenless", "绝区零", "zzz")),
    GameDef("honkai3", "崩坏3", ("BH3.exe",),
            ("Honkai Impact 3rd Game", "Honkai Impact 3 game", "Honkai Impact 3rd game",
             "Houkai3rd game", "Honkai Impact 3rd asia game"),
            ("bh3_cn", "bh3_global", "bh3_globalasia_official"),
            ("honkai3", "bh3", "崩坏3", "崩坏三")),
    GameDef("hoyoplay", "米哈游启动器", LAUNCHER_EXE_NAMES, LAUNCHER_DIR_NAMES,
            (), ("hoyoplay", "hoyo play", "米哈游启动器", "launcher")),
)


class GameNotFoundError(RuntimeError):
    """自动查找后仍然找不到启动程序。"""

    def __init__(self, message: str, attempts: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.attempts = list(attempts)


@dataclass
class Install:
    """一个可用的启动程序。"""

    exe: str
    source: str = ""
    game: str = ""

    @property
    def cwd(self) -> str:
        return str(Path(self.exe).parent)

    def describe(self) -> str:
        parts = [self.exe]
        if self.game:
            parts.append("游戏：%s" % self.game)
        if self.source:
            parts.append("来源：%s" % self.source)
        return "（%s）" % "，".join(parts[1:]) if len(parts) > 1 else ""

    def as_dict(self) -> dict:
        return {"exe": self.exe, "cwd": self.cwd, "source": self.source,
                "game": self.game, "description": self.describe()}


@dataclass
class Detection:
    """一次查找的结果。"""

    app_key: str = ""
    display_name: str = ""
    install: Install | None = None
    candidates: list[Install] = field(default_factory=list)
    attempts: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return self.install is not None

    def as_dict(self) -> dict:
        return {
            "app_key": self.app_key,
            "display_name": self.display_name,
            "install": self.install.as_dict() if self.install else None,
            "candidates": [c.as_dict() for c in self.candidates],
            "attempts": list(self.attempts),
        }


# ---------------------------------------------------------------- 路径工具

def normalize_path(value: str | os.PathLike | None) -> str:
    """去掉引号/空白，展开 %VAR% 和 ~，统一分隔符。"""
    if not value:
        return ""
    text = str(value).strip().strip('"').strip("'").strip()
    if not text:
        return ""
    try:
        text = os.path.expandvars(text)
        text = os.path.expanduser(text)
    except Exception:  # pragma: no cover - 防御
        pass
    text = text.replace("/", "\\")
    return os.path.normpath(text)


def is_valid_exe(path: str | os.PathLike | None) -> bool:
    try:
        text = normalize_path(path)
        return bool(text) and os.path.isfile(text) and text.lower().endswith(".exe")
    except (OSError, ValueError):
        return False


def usable_cwd(cwd: str | os.PathLike | None, exe: str | os.PathLike) -> str:
    """工作目录：配置的目录有效就用它，否则退回 exe 所在目录。

    这是 [WinError 267] 的根源：旧配置里 launch.cwd 指向别的电脑的盘符，
    Popen(cwd=...) 会直接报"目录名称无效"。
    """
    text = normalize_path(cwd)
    if text and os.path.isdir(text):
        return text
    return str(Path(normalize_path(exe)).parent)


def basename(value: str) -> str:
    return os.path.basename(normalize_path(value))


def _dedupe(installs: Iterable[Install]) -> list[Install]:
    seen: set[str] = set()
    result: list[Install] = []
    for install in installs:
        key = normalize_path(install.exe).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(install)
    return result


# ---------------------------------------------------------------- 方案信息

def known_defs_for(app) -> list[GameDef]:
    """根据 app 的 key / 名字 / exe 名，匹配已知游戏定义。"""
    haystack = " ".join([
        str(getattr(app, "key", "") or ""),
        str(getattr(app, "name", "") or ""),
        " ".join(getattr(app, "window_exe_names", []) or []),
        " ".join(getattr(app, "process_names", []) or []),
        basename(getattr(app, "launch_path", "") or ""),
    ]).lower()
    result: list[GameDef] = []
    for game in KNOWN_GAMES:
        candidates = [game.key, game.name, *game.aliases]
        candidates += [name.lower() for name in game.exe_names]
        if any(token and token.lower() in haystack for token in candidates):
            result.append(game)
    return result


def expected_exe_names(app) -> list[str]:
    """这个方案可能对应的 exe 文件名（按优先级去重）。"""
    names: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        base = basename(value)
        if not base.lower().endswith(".exe"):
            return
        key = base.lower()
        if key in seen:
            return
        seen.add(key)
        names.append(base)

    if getattr(app, "launch_path", ""):
        add(app.launch_path)
    for value in getattr(app, "window_exe_names", []) or []:
        add(value)
    for value in getattr(app, "process_names", []) or []:
        add(value)
    for game in known_defs_for(app):
        for value in game.exe_names:
            add(value)
    return names


def _folder_hints(app) -> list[str]:
    hints: list[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip().lower()
        if not text or text in {"games", "bin", "game", "program files",
                                "program files (x86)", "windows", "system32"}:
            return
        if text not in hints:
            hints.append(text)

    for game in known_defs_for(app):
        for value in game.folder_names:
            add(value)
    parent = os.path.dirname(normalize_path(getattr(app, "launch_path", "") or ""))
    if parent:
        add(os.path.basename(parent))
    for value in LAUNCHER_DIR_NAMES:
        add(value)
    return hints


# ---------------------------------------------------------------- 1) 启动器记录

def launcher_data_roots() -> list[str]:
    """启动器保存安装记录的位置。"""
    roots: list[str] = []
    for env_name in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        for vendor in ("miHoYo", "Cognosphere", "HoYoPlay", "HoYo Play"):
            roots.append(os.path.join(base, vendor))
    return roots


def find_launcher_data_files(roots: Sequence[str] | None = None,
                             max_depth: int = 4) -> list[str]:
    roots = list(roots) if roots is not None else launcher_data_roots()
    found: list[str] = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        queue = deque([(root, 0)])
        while queue:
            path, depth = queue.popleft()
            try:
                entries = list(os.scandir(path))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        if entry.name.lower() in ("gamedata.dat", "usersettings.dat"):
                            found.append(entry.path)
                    elif depth + 1 <= max_depth:
                        queue.append((entry.path, depth + 1))
                except OSError:
                    continue
    return found


def parse_launcher_data(path: str | os.PathLike) -> list[dict]:
    """解析 gamedata.dat：文件头是二进制，后面跟着一串拼接的 JSON 对象。"""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="ignore")
    decoder = JSONDecoder()
    result: list[dict] = []
    index = 0
    while True:
        start = text.find("{", index)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        if isinstance(obj, dict) and (obj.get("installPath") or obj.get("gameBiz")):
            result.append(obj)
        index = max(end, start + 1)
    return result


def launcher_entries(roots: Sequence[str] | None = None) -> list[dict]:
    """读出启动器记录里所有安装信息（去重）。"""
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for path in find_launcher_data_files(roots):
        for obj in parse_launcher_data(path):
            install_path = obj.get("installPath") or ""
            if not isinstance(install_path, str):
                continue
            install_path = normalize_path(install_path)
            if not install_path:
                continue
            status = obj.get("gameInstallStatus") or {}
            exe_name = str(status.get("gameExeName") or "") if isinstance(status, dict) else ""
            biz = str(obj.get("gameBiz") or "")
            label = str(obj.get("gameShortcutName") or biz)
            key = (install_path.lower(), exe_name.lower())
            if key in seen:
                continue
            seen.add(key)
            entries.append({"install_path": install_path, "exe_name": exe_name,
                            "biz": biz, "label": label, "source": str(path)})
    return entries


def _ancestor_dirs(path: str, levels: int = 4) -> list[str]:
    result: list[str] = []
    current = path
    for _ in range(levels):
        if not current or not os.path.dirname(current):
            break
        current = os.path.dirname(current)
        if current and current not in result:
            result.append(current)
    return result


def find_from_launcher_data(expected: Sequence[str], *,
                            roots: Sequence[str] | None = None) -> list[Install]:
    """从启动器的安装记录里找 exe（换盘符也有效）。"""
    expected_lower = {name.lower() for name in expected}
    installs: list[Install] = []
    for entry in launcher_entries(roots):
        install_path = entry["install_path"]
        exe_name = entry["exe_name"]
        if exe_name:
            candidate = os.path.join(install_path, exe_name)
            if os.path.isfile(candidate) and os.path.basename(candidate).lower() in expected_lower:
                installs.append(Install(candidate, LAUNCHER_DATA_SOURCE, entry["label"]))
        # 有些配置指向启动器本身（launcher.exe / HYP.exe），从安装目录往上找
        for ancestor in [install_path] + _ancestor_dirs(install_path):
            for name in expected:
                candidate = os.path.join(ancestor, name)
                if os.path.isfile(candidate):
                    installs.append(Install(candidate, LAUNCHER_DATA_SOURCE, entry["label"]))
    return _dedupe(installs)


# ---------------------------------------------------------------- 2) 运行中的进程

def find_from_running(expected: Sequence[str]) -> list[Install]:
    expected_lower = {name.lower() for name in expected}
    if not expected_lower:
        return []
    installs: list[Install] = []
    for process in win32.list_processes():
        if str(process.get("exe") or "").lower() not in expected_lower:
            continue
        path = win32.process_path(int(process["pid"]))
        if is_valid_exe(path):
            installs.append(Install(normalize_path(path), RUNNING_SOURCE,
                                    os.path.basename(normalize_path(path))))
    return _dedupe(installs)


# ---------------------------------------------------------------- 3) 常见安装位置

def fixed_drive_roots() -> list[str]:
    try:
        return win32.fixed_drives()
    except Exception:  # pragma: no cover - 防御
        return []


def _dirs_under(path: str) -> list[str]:
    try:
        return [entry.path for entry in os.scandir(path)
                if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def _exe_matches_in_dir(directory: str, expected: Sequence[str]) -> list[str]:
    found: list[str] = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return found
    expected_map = {name.lower(): name for name in expected}
    for entry in entries:
        try:
            if entry.is_file(follow_symlinks=False) and entry.name.lower() in expected_map:
                found.append(entry.path)
        except OSError:
            continue
    if not found:
        # 游戏目录偶尔还套一层（例如 ...\Game\bin\xxx.exe），再看一层
        for sub in _dirs_under(directory)[:60]:
            found.extend(_exe_matches_in_dir(sub, expected)[:1])
            if found:
                break
    return found


def _check_launcher_root(root: str, expected: Sequence[str]) -> list[Install]:
    installs: list[Install] = []
    if not os.path.isdir(root):
        return installs
    for candidate in _exe_matches_in_dir(root, expected):
        installs.append(Install(candidate, COMMON_SOURCE))
    games = os.path.join(root, "games")
    if os.path.isdir(games):
        for game_dir in _dirs_under(games):
            for candidate in _exe_matches_in_dir(game_dir, expected):
                installs.append(Install(candidate, COMMON_SOURCE))
    return installs


def find_from_common_roots(expected: Sequence[str],
                           drives: Sequence[str] | None = None) -> list[Install]:
    """各盘符下的 miHoYo Launcher / HoYo Play / Program Files / 用户目录。"""
    if not expected:
        return []
    drives = list(drives) if drives is not None else fixed_drive_roots()
    installs: list[Install] = []
    for drive in drives:
        for name in LAUNCHER_DIR_NAMES:
            root = os.path.join(drive, name)
            installs.extend(_check_launcher_root(root, expected))
            installs.extend(_check_launcher_root(os.path.join(root, "HoYoPlay"), expected))
            installs.extend(_check_launcher_root(os.path.join(root, "HoYo Play"), expected))
            for program_dir in ("Program Files", "Program Files (x86)"):
                installs.extend(_check_launcher_root(
                    os.path.join(drive, program_dir, name), expected))
    # %LOCALAPPDATA%\Programs 下常见的小游戏/客户端安装位置
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        programs = os.path.join(local_appdata, "Programs")
        for sub in _dirs_under(programs)[:200]:
            for candidate in _exe_matches_in_dir(sub, expected):
                installs.append(Install(candidate, COMMON_SOURCE))
    return _dedupe(installs)


# ---------------------------------------------------------------- 4) 磁盘扫描

def _scan_one_root(root: str, expected_lower: set[str], folder_hints: set[str],
                   max_depth: int, deadline: float) -> list[Install]:
    installs: list[Install] = []
    queue = deque([(root, 0)])
    visited = 0
    while queue:
        if time.monotonic() > deadline:
            break
        path, depth = queue.popleft()
        visited += 1
        if visited % 64 == 0:
            time.sleep(0)  # 让出 CPU，避免界面卡顿
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_file(follow_symlinks=False):
                    if entry.name.lower() in expected_lower:
                        installs.append(Install(entry.path, SCAN_SOURCE))
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
                name = entry.name.lower()
                if name in SKIP_DIR_NAMES:
                    continue
                if name in folder_hints:
                    found = _exe_matches_in_dir(entry.path, list(expected_lower))
                    installs.extend(Install(item, SCAN_SOURCE) for item in found)
                    continue
                if depth + 1 <= max_depth:
                    queue.append((entry.path, depth + 1))
            except OSError:
                continue
        if installs:
            break
    return installs


def find_by_drive_scan(expected: Sequence[str], folder_hints: Sequence[str], *,
                       drives: Sequence[str] | None = None,
                       max_depth: int = 4, budget_seconds: float = 20.0) -> list[Install]:
    """限时扫描各固定盘，按 exe 名 / 目录名匹配。"""
    expected_lower = {name.lower() for name in expected}
    hints = {str(name).lower() for name in folder_hints if name}
    if not expected_lower:
        return []
    drives = list(drives) if drives is not None else fixed_drive_roots()
    deadline = time.monotonic() + max(0.0, budget_seconds)
    for drive in drives:
        if time.monotonic() > deadline:
            break
        found = _scan_one_root(drive, expected_lower, hints, max_depth, deadline)
        if found:
            return _dedupe(found)
    return []


# ---------------------------------------------------------------- 组合查找

def _rank(installs: Iterable[Install], expected: Sequence[str],
          defs: Sequence[GameDef], folder_hints: Sequence[str]) -> list[Install]:
    # expected 的顺序就是优先级（配置路径里的 exe 名排第一，其次窗口/进程名）
    expected_order = {name.lower(): index for index, name in enumerate(expected)}
    def_exes = {name.lower() for game in defs for name in game.exe_names}
    hints = {name.lower() for name in folder_hints}

    def score(install: Install) -> tuple:
        base = os.path.basename(install.exe).lower()
        parent = os.path.basename(os.path.dirname(install.exe)).lower()
        value = 0
        if base in expected_order:
            value += 100 - min(expected_order[base], 10) * 5
        if base in def_exes:
            value += 20
        if parent in hints:
            value += 10
        return (value, -len(install.exe))

    return sorted(installs, key=score, reverse=True)


def detect_app(app, *, budget_seconds: float = 25.0,
               roots: Sequence[str] | None = None,
               drives: Sequence[str] | None = None,
               include_scan: bool = True) -> Detection:
    """给一个 app 方案自动找启动 exe，返回最可信的一个。"""
    expected = expected_exe_names(app)
    defs = known_defs_for(app)
    hints = _folder_hints(app)
    detection = Detection(app_key=str(getattr(app, "key", "") or ""),
                          display_name=str(getattr(app, "display_name",
                                                   getattr(app, "name", "")) or ""))

    configured = normalize_path(getattr(app, "launch_path", "") or "")
    if is_valid_exe(configured):
        install = Install(configured, CONFIG_SOURCE)
        detection.install = install
        detection.candidates = [install]
        return detection
    detection.attempts.append("配置路径不可用：%s" % (configured or "(未配置)"))

    strategies = (
        ("启动器安装记录", lambda: find_from_launcher_data(expected, roots=roots)),
        ("正在运行的进程", lambda: find_from_running(expected)),
        ("常见安装位置", lambda: find_from_common_roots(expected, drives=drives)),
    )
    for label, strategy in strategies:
        try:
            found = strategy()
        except Exception as exc:  # pragma: no cover - 防御
            detection.attempts.append("%s 查找出错：%s" % (label, exc))
            continue
        if not found:
            continue
        ranked = _rank(found, expected, defs, hints)
        detection.candidates = ranked
        detection.install = ranked[0]
        return detection
    detection.attempts.append("以上位置都没有找到")

    if include_scan and expected:
        try:
            found = find_by_drive_scan(expected, hints, drives=drives,
                                       budget_seconds=budget_seconds)
        except Exception as exc:  # pragma: no cover - 防御
            found = []
            detection.attempts.append("磁盘扫描出错：%s" % exc)
        if found:
            ranked = _rank(found, expected, defs, hints)
            detection.candidates = ranked
            detection.install = ranked[0]
            return detection
        detection.attempts.append("磁盘扫描（%.0f 秒内）没有找到 %s"
                                  % (budget_seconds, "/".join(expected)))
    return detection


def ensure_launch_install(app, *, log=None, budget_seconds: float = 25.0,
                          roots: Sequence[str] | None = None,
                          drives: Sequence[str] | None = None) -> Install:
    """保证 app.launch_path 指向一个真实存在的 exe，并修正 launch_cwd。

    优先用配置里的路径；无效就自动查找并写回 app（后续日志/界面都用新路径）。
    """
    configured = normalize_path(getattr(app, "launch_path", "") or "")
    if is_valid_exe(configured):
        install = Install(configured, CONFIG_SOURCE)
        app.launch_path = configured
        _apply_cwd(app, install)
        return install

    if log is not None:
        log.warning("配置的启动路径不可用：%s", configured or "(未配置)")
        log.info("正在自动查找游戏目录…")
    detection = detect_app(app, budget_seconds=budget_seconds, roots=roots,
                           drives=drives)
    if detection.install is None:
        raise GameNotFoundError(
            "找不到「%s」的启动程序，已尝试自动查找但没有找到。\n"
            "请在界面点「自动查找」或「浏览…」手动选择游戏的 exe；"
            "也可以在 config.json 里把 launch.path 改成实际路径。"
            % detection.display_name, detection.attempts)
    install = detection.install
    app.launch_path = install.exe
    # 自动找到的路径以它自己的目录为准（旧配置的 cwd 很可能也是别的电脑的）
    app.launch_cwd = install.cwd
    if log is not None:
        log.warning("已自动找到启动程序：%s（来源：%s）",
                    install.exe, install.source or "自动查找")
    return install


def _apply_cwd(app, install: Install) -> None:
    cwd = usable_cwd(getattr(app, "launch_cwd", "") or "", install.exe)
    app.launch_cwd = cwd


def resolve_target(cfg, log=None, *, budget_seconds: float = 25.0,
                   roots: Sequence[str] | None = None,
                   drives: Sequence[str] | None = None) -> Install | None:
    """任务开始前调用：把当前方案的启动路径修正为真实存在的 exe。"""
    app = cfg.app
    if getattr(app, "launch_command", "") or getattr(app, "launch_uri", ""):
        return None
    install = ensure_launch_install(app, log=log, budget_seconds=budget_seconds,
                                    roots=roots, drives=drives)
    if log is not None and install.source == CONFIG_SOURCE:
        log.debug("启动程序：%s（配置路径有效）", install.exe)
    return install


# ---------------------------------------------------------------- 全盘已知游戏（自检用）

def detect_installed_games(*, roots: Sequence[str] | None = None,
                           drives: Sequence[str] | None = None) -> list[Install]:
    """列出这台电脑上能找到的所有已知游戏/启动器（给 --find-games / --doctor 用）。"""
    all_names: list[str] = []
    for game in KNOWN_GAMES:
        all_names.extend(game.exe_names)
    for name in LAUNCHER_EXE_NAMES:
        if name not in all_names:
            all_names.append(name)
    installs: list[Install] = []
    names_by_exe = {name.lower(): game for game in KNOWN_GAMES for name in game.exe_names}
    for entry in launcher_entries(roots):
        install_path, exe_name = entry["install_path"], entry["exe_name"]
        if not exe_name:
            continue
        candidate = os.path.join(install_path, exe_name)
        if is_valid_exe(candidate):
            game = names_by_exe.get(exe_name.lower())
            installs.append(Install(candidate, LAUNCHER_DATA_SOURCE,
                                    entry["label"] or (game.name if game else "")))
    for install in find_from_common_roots(all_names, drives=drives):
        if install.exe.lower() not in {item.exe.lower() for item in installs}:
            installs.append(install)
    order = {game.key: index for index, game in enumerate(KNOWN_GAMES)}

    def sort_key(install: Install) -> tuple:
        base = os.path.basename(install.exe).lower()
        game = names_by_exe.get(base)
        return (order.get(game.key, 99) if game else 50, install.exe.lower())

    return sorted(installs, key=sort_key)
