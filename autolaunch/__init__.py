"""FUS 的核心包。

模块划分：
- win32     : Windows 底层封装（DPI、窗口、进程、鼠标键盘、防休眠），仅用 ctypes
- capture   : 屏幕截图（Pillow）
- vision    : 图像模板匹配（OpenCV 加速 / numpy FFT 兜底）
- schedule  : 时间解析（自动识别设备时区）、倒计时、NTP 校时
- config    : 配置加载与校验
- gamefinder: 自动查找游戏安装目录（换电脑/换盘符不用改配置）
- adapters  : 真实环境适配器（截屏/输入/进程/窗口）
- engine    : 状态机主流程
"""

__version__ = "1.0.1"
