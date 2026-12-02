@echo off
chcp 65001 >nul
cd /d "%~dp0"
fltmc >nul 2>&1
if errorlevel 1 (
  echo 目标游戏/启动器以管理员权限运行，本工具需要管理员权限才能点击。
  echo 正在弹出 UAC 授权窗口，请选择「是」...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
for /f "delims=" %%i in ('py -3 -c "import sys,os;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"') do set "PYW=%%i"
if exist "%PYW%" (
  start "" "%PYW%" "%~dp0gui.py"
) else (
  py -3 "%~dp0gui.py"
)