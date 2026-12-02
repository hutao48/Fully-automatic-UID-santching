"""FUS 一键打包：生成图标 -> PyInstaller(onerdir) 打包 -> 组装发行目录 -> Inno Setup 安装包。

用法：
    python build.py                 # 完整构建（exe + 安装包）
    python build.py --skip-installer
    python build.py --skip-exe      # 只重新编译安装包（发行目录已存在时）
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
ASSETS = ROOT / "assets"
APP_NAME = "FUS"
APP_VERSION = "1.0.0"
ISCC_CANDIDATES = [
    Path(r"D:\InnoSetup\ISCC.exe"),
    Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
    Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
]


def log(message: str) -> None:
    print("[build] " + message, flush=True)


def run(command: list[str]) -> None:
    log(" ".join(str(part) for part in command))
    subprocess.run([str(part) for part in command], cwd=str(ROOT), check=True)


def make_icon(path: Path) -> None:
    if path.exists():
        return
    from PIL import Image, ImageDraw, ImageFont

    path.parent.mkdir(parents=True, exist_ok=True)
    font_path = Path(r"C:\Windows\Fonts\arialbd.ttf")
    if not font_path.exists():
        font_path = Path(r"C:\Windows\Fonts\msyhbd.ttc")
    image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, fill=(15, 23, 38, 255))
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, outline=(53, 208, 255, 255), width=6)
    try:
        font = ImageFont.truetype(str(font_path), 96)
        small = ImageFont.truetype(str(font_path), 38)
    except OSError:
        font = small = ImageFont.load_default()
    box = draw.textbbox((0, 0), "FUS", font=font)
    draw.text(((256 - (box[2] - box[0])) / 2, (256 - (box[3] - box[1])) / 2 - 24),
              "FUS", font=font, fill=(53, 208, 255, 255))
    sub_box = draw.textbbox((0, 0), "UID", font=small)
    draw.text(((256 - (sub_box[2] - sub_box[0])) / 2, 174), "UID",
              font=small, fill=(150, 200, 230, 255))
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                            (64, 64), (128, 128), (256, 256)])
    log("图标已生成: %s" % path)


def make_version_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    version_tuple = tuple(int(part) for part in APP_VERSION.split("."))[:4]
    version_tuple = version_tuple + (0,) * (4 - len(version_tuple))
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={version_tuple},
    prodvers={version_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '080404b0',
        [StringStruct('CompanyName', 'hutao48'),
         StringStruct('FileDescription', 'FUS'),
         StringStruct('FileVersion', '{APP_VERSION}'),
         StringStruct('InternalName', 'FUS'),
         StringStruct('LegalCopyright', 'Copyright (c) 2026 hutao48'),
         StringStruct('OriginalFilename', 'FUS.exe'),
         StringStruct('ProductName', 'FUS'),
         StringStruct('ProductVersion', '{APP_VERSION}')])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    path.write_text(content, encoding="utf-8")


def make_spec_file(path: Path, entry: str, name: str, console: bool, uac_admin: bool,
                   contents_dir: str, with_cv2: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    excludes = ['matplotlib', 'pandas', 'scipy', 'pytest', 'IPython']
    if not with_cv2:
        excludes.append('cv2')
    content = f"""# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    [r"{entry}"],
    pathex=[r"{ROOT}"],
    binaries=[],
    datas=[],
    hiddenimports=collect_submodules('autolaunch'),
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes={excludes!r},
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='{name}',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console={console},
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[r"{ASSETS / 'fus.ico'}"],
    version=r"{BUILD / 'version_info.txt'}",
    uac_admin={uac_admin},
    contents_directory='{contents_dir}',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='{name}_app',
)
"""
    path.write_text(content, encoding="utf-8")


def build_exe(entry: Path, name: str, console: bool, uac_admin: bool,
              contents_dir: str, with_cv2: bool) -> Path:
    spec = BUILD / "spec" / (name + ".spec")
    make_spec_file(spec, str(entry), name, console, uac_admin, contents_dir, with_cv2)
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
         "--distpath", str(DIST / "bin"),
         "--workpath", str(BUILD / "pyinstaller"),
         str(spec)])
    app_dir = DIST / "bin" / (name + "_app")
    if not app_dir.exists():
        raise RuntimeError("打包失败，找不到 %s" % app_dir)
    log("已生成 %s" % app_dir)
    return app_dir


def stage_app() -> Path:
    app_dir = DIST / "app"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    app_dir.mkdir(parents=True)
    mapping = [("FUS", "FUS_runtime"), ("FUS-CLI", "FUS_CLI_runtime")]
    for exe_name, contents in mapping:
        source = DIST / "bin" / (exe_name + "_app")
        exe = source / (exe_name + ".exe")
        if not exe.exists():
            raise RuntimeError("缺少 %s" % exe)
        shutil.copy2(exe, app_dir / (exe_name + ".exe"))
        shutil.copytree(source / contents, app_dir / contents)
    shutil.copy2(ROOT / "config.json", app_dir / "config.json")
    shutil.copy2(ROOT / "README.md", app_dir / "README.md")
    shutil.copytree(ROOT / "templates", app_dir / "templates")
    (app_dir / "tools").mkdir(exist_ok=True)
    shutil.copy2(ROOT / "tools" / "ocr_windows.ps1", app_dir / "tools" / "ocr_windows.ps1")
    log("发行目录已组装: %s" % app_dir)
    return app_dir


def build_installer() -> Path:
    iscc = None
    for candidate in ISCC_CANDIDATES:
        if candidate.exists():
            iscc = candidate
            break
    if iscc is None:
        raise RuntimeError("找不到 Inno Setup 的 ISCC.exe，请安装 Inno Setup 6")
    run([str(iscc), "/Qp", str(ROOT / "installer" / "FUS.iss")])
    installer = DIST / "installer" / ("FUS-Setup-%s.exe" % APP_VERSION)
    if not installer.exists():
        raise RuntimeError("安装包编译失败: %s" % installer)
    log("安装包已生成: %s (%.1f MB)" % (installer, installer.stat().st_size / 1024 / 1024))
    return installer


def main() -> int:
    parser = argparse.ArgumentParser(description="FUS 打包脚本")
    parser.add_argument("--skip-installer", action="store_true")
    parser.add_argument("--skip-exe", action="store_true")
    parser.add_argument("--with-cv2", action="store_true",
                        help="把 OpenCV 也打包进去（匹配更快，但安装包会大 200MB+）")
    args = parser.parse_args()
    started = time.time()
    ASSETS.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    make_icon(ASSETS / "fus.ico")
    make_version_file(BUILD / "version_info.txt")
    if not args.skip_exe:
        build_exe(ROOT / "gui.py", "FUS", console=False, uac_admin=True,
                  contents_dir="FUS_runtime", with_cv2=args.with_cv2)
        build_exe(ROOT / "main.py", "FUS-CLI", console=True, uac_admin=False,
                  contents_dir="FUS_CLI_runtime", with_cv2=args.with_cv2)
    stage_app()
    if not args.skip_installer:
        build_installer()
    log("完成，用时 %.1f 秒" % (time.time() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main())