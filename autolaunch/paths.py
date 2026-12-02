"""FUS 路径管理：兼容「源码运行」和「打包成 exe 运行」。

- 资源目录（只读）：config.json 默认值、templates、tools、README
  - 源码运行 = 项目根目录；打包运行 = exe 所在目录
- 数据目录（可写）：用户的 config.json、gui_settings.json、uid_records、logs
  - 源码运行 = 项目根目录；打包运行 = %APPDATA%/FUS
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "FUS"
APP_VERSION = "1.0.1"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return project_root()


def data_dir() -> Path:
    if not is_frozen():
        return project_root()
    base = os.environ.get("APPDATA") or os.environ.get("USERPROFILE") or str(Path.home())
    return Path(base) / APP_NAME


def ensure_data_dir() -> Path:
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def user_config_path() -> Path:
    return data_dir() / "config.json"


def user_settings_path() -> Path:
    return data_dir() / "gui_settings.json"


def user_records_dir() -> Path:
    return data_dir() / "uid_records"


def user_logs_dir() -> Path:
    return data_dir() / "logs"


def ocr_script_path() -> Path:
    return resource_dir() / "tools" / "ocr_windows.ps1"


def ensure_user_files() -> None:
    """打包运行时，首次启动把默认配置和模板复制到数据目录。"""
    if not is_frozen():
        return
    data = ensure_data_dir()
    config = data / "config.json"
    if not config.exists():
        source = resource_dir() / "config.json"
        if not source.exists():
            raise FileNotFoundError("安装目录缺少 config.json: %s" % source)
        shutil.copy2(source, config)

    templates = data / "templates"
    if not templates.exists():
        source = resource_dir() / "templates"
        if source.exists():
            shutil.copytree(source, templates)

    user_logs_dir().mkdir(parents=True, exist_ok=True)
    user_records_dir().mkdir(parents=True, exist_ok=True)


def describe_paths() -> str:
    return ("程序目录: %s\n数据目录: %s\n配置: %s"
            % (resource_dir(), data_dir(), user_config_path()))
