# FUS

**FUS** 是一个 Windows 小工具：到点自动打开游戏（或启动器），用**图像模板**识别「开始游戏」并循环点击；
没开服就点掉弹窗、回开始界面继续等；开服后等待一段时间自动截屏并用 OCR **记录游戏里的 UID**。

> GitHub 仓库：https://github.com/hutao48/Fully-automatic-UID-santching
> 下载安装包：https://github.com/hutao48/Fully-automatic-UID-santching/releases

> **默认已适配《星布谷地》**（2026-12-04 09:00 UTC+8 公测）：自动启动 PetitPlanet.exe →
> 点「开始游戏」→ 弹出“12月04日 09:00 正式上线”就点「好的」→ 回到开始界面 → 继续点，
> 开服后点完「开始游戏」画面变化、开始按钮消失，即视为进入游戏。模板已用真实客户端截好，开箱即用。

- **不做内存修改、不注入进程**，只是"截图 + 找图 + 移动鼠标点击"，任何窗口化的软件都能用。
- **支持多套游戏方案**（config.json 的 apps），改一个字段就能在《星布谷地》《原神》《绝区零》或任意软件之间切换。
- 时间使用**设备本地时区**（自动识别），也可显式写 +08:00 或 Asia/Shanghai。
- 自带**图形界面**（安装版双击 **FUS** 快捷方式；源码版双击「启动FUS.bat」）：选游戏、设开服时间、设提前量/间隔，开服后自动截屏记录 UID；
- 自带**模板框选工具**，不会写代码也能三分钟替换成自己的按钮。
- **换电脑/换盘符不用改配置**：启动时自动从米哈游启动器/HoYoPlay 的安装记录、正在运行的进程、
  常见安装目录里找回游戏 exe（找不到还可以点界面上的「自动查找」或 `--find-games` 列出来）。

## 安装 FUS（推荐）

到 [Releases](https://github.com/hutao48/Fully-automatic-UID-santching/releases) 下载 **FUS-Setup-1.0.1.exe**，双击安装（会弹 UAC，选「是」）。

- 默认安装到 C:\Program Files\FUS，开始菜单和桌面会有 **FUS** 快捷方式；
- 首次启动会把 config.json 和 templates 复制到 %APPDATA%\FUS，之后改配置、换模板都在这个目录；
- UID 截图和记录在 %APPDATA%\FUS\uid_records，日志在 %APPDATA%\FUS\logs；
- 安装包同时提供 FUS-CLI.exe（命令行版）；
- **首次在别的电脑上启动时，会自动识别游戏装在哪里**（不要求还在 D 盘），日志里会写"已自动找到启动程序…"。

> 想从源码运行或自己打包，见文末「打包与发布」。

## 目录结构
```text
D:\Fully-automatic-UID-santching
├─ gui.py                       ★ 图形界面入口（FUS.exe 就是它打包的）
├─ main.py                      命令行入口（FUS-CLI.exe 就是它打包的）
├─ selftest.py                  端到端自测（弹一个假窗口验证识别/点击链路）
├─ config.json                  ★ 默认配置：时间、目标游戏、间隔、阈值都在这
├─ 启动FUS.bat                  ★ 源码版：双击打开图形界面（自动提权）
├─ FUS-CLI.bat                  源码版：命令行运行
├─ requirements.txt             pip 依赖
├─ build.py                     ★ 一键打包：exe + 安装包
├─ installer/FUS.iss            Inno Setup 安装脚本
├─ assets/fus.ico               程序/安装包图标
├─ docs/gui.png                 界面截图
├─ autolaunch\
│  ├─ engine.py                 状态机：等待 → 点击 → 判定 → 恢复重试
│  ├─ vision.py                 模板匹配（OpenCV 加速 / numpy FFT 兜底）
│  ├─ capture.py                屏幕截图
│  ├─ win32.py                  DPI、窗口、进程、鼠标键盘（纯 ctypes）
│  ├─ schedule.py               时间解析、倒计时、NTP 校时
│  ├─ config.py                 配置加载校验
│  ├─ gamefinder.py             ★ 自动查找游戏安装目录（换电脑/换盘符）
│  └─ adapters.py               真实环境 / 演示模式适配器
├─ templates\
│  ├─ petitplanet\              ★ 星布谷地模板（start_button.png / confirm_ok.png，已带）
│  ├─ hoyoplay\start_button.png 米哈游启动器「开始游戏」按钮模板（已带）
│  ├─ genshin\                  原神（直接启动客户端时用）
│  └─ custom\                   任意软件
├─ tools\capture_template.py    截图框选工具（生成模板 PNG）
├─ tests\                       单元测试
└─ logs\                        运行日志 + 失败截图
```

---

## 一、从源码运行（5 分钟）

> 已经用安装包装好的话，这一章可以跳过，直接双击桌面 **FUS** 即可。

### 1. 安装依赖

需要 Python 3.9+（本机已有 Python 3.14）。在项目目录打开命令行：

```bat
pip install -r requirements.txt
```

> numpy / pillow 必需；**opencv-python 强烈推荐**（有它匹配速度快约 5 倍）。
> 本机已经装好 OpenCV 5.0.0，可以跳过。

### 2. 改配置

用记事本打开 `config.json`。默认方案就是星布谷地，只需要确认时间：

```json
"target": "petitplanet",
"schedule": { "time": "2026-12-04 10:00:00", ... }
```

> 官方公告是 **2026-12-04 09:00 (UTC+8)** 开服；本机时区 UTC+9，所以本地写 **10:00:00**，是同一时刻。
> 不放心也可以直接写 `"2026-12-04T09:00:00+08:00"`。想换回启动器方式就把 target 改成 `hoyoplay`。

- `target`：用哪套方案。默认 `petitplanet` = 星布谷地（直接启动游戏客户端）；`hoyoplay` = 米哈游启动器（原神 / 星布谷地 / 绝区零通用）。
- `schedule.time`：开服时间，按**本机时区**理解。例：`"2026-12-04 10:00:00"`、`"10:00"`（今天或明天最近的一次）。
- `schedule.pre_launch_seconds`：提前多少秒打开软件（默认 300 秒 = 5 分钟，留时间加载/更新）。

### 3. 自检（强烈建议先跑）

```bat
python main.py --doctor
```

会输出：时区、屏幕/缩放、窗口是否找到、模板是否加载、当前屏幕能否识别到按钮，并把标注截图存到
`logs\doctor-*.png`，打开它就能看到脚本"眼里的"按钮框。

### 4. 运行

```bat
python main.py
```

或直接双击 `FUS-CLI.bat`（**会自动申请管理员权限**：游戏/启动器以管理员运行，不提权就点不动）。运行后会：
1. 打印设备时区和计划时间；
2. 等到"开服时间 - 提前量"时启动（或聚焦）启动器；
3. 到开服时间后开始找「开始游戏」并点击；
4. 成功后提示、响两声，日志写到 `logs\`。

### 5. （可选）端到端自测

```bat
python main.py --self-test
```

会弹一个假的"启动器"窗口，脚本自己识别、移动鼠标点击、判定成功，约 8 秒。
通过说明整条链路（截图 → 找图 → 聚焦 → 点击 → 判定）都正常。按 Esc 取消。

### 6. 图形界面（日常使用推荐）

双击 **「启动FUS.bat」**（会自动弹 UAC 提权），打开后界面上可以：

| 控件 | 作用 |
| --- | --- |
| 选择游戏 | 从 config.json 的 apps 里选（星布谷地 / 米哈游启动器 / 原神 / 任意软件） |
| 启动程序 | 自动带出该游戏的 exe；路径失效时会自动查找，也可以点「自动查找」或「浏览…」手动选 |
| 开服时间 | 年 / 月 / 日 / 时 / 分 / 秒，按**本机时区**；旁边有「填入默认开服时间」 |
| 提前打开 | 提前多少秒/分钟把客户端开起来（默认 300 秒） |
| 循环点击间隔 | 没开服时每隔多少秒点一次「开始游戏」（默认 3 秒） |
| 开服后等待 | 进入游戏后等多少秒再截屏（默认 **300 秒**，给着色器编译/加载留时间） |
| 开始任务 / 停止 | 开始或安全停止 |
| 检查当前识别 | 只截一帧看看模板能不能认出来（排查用） |
| 演示模式 | 只识别不点击，用来验证配置 |

任务流程：**到点自动打开游戏 → 点「开始游戏」→ 出现弹窗（未开服）就点「好的」回到开始界面继续循环 → 没有弹窗且开始按钮消失=已开服 → 等 300 秒 → 截取游戏画面 → OCR 识别 UID → 保存截图和 UID 记录**。

UID 记录保存在 uid_records 文件夹：
- UID-号码-时间.png：当时截的游戏画面；
- 同名 .txt：时间、游戏、UID、OCR 原文；
- uid_log.csv：所有记录汇总（可直接用 Excel 打开）。

> UID 识别用的是 **Windows 自带 OCR**，不用装 tesseract；没识别到时会把截图存成 capture-*.png 并 10 秒后重试，最多 3 次。

---

## 二、它是怎么工作的

```text
等待启动时间 ──→ 打开/聚焦软件（若在托盘则重新运行启动器唤起）
      │
      ▼
等待开服时间 ──→ 循环：
      │            截图
      │              ├─ 有「成功标记」         → 成功，结束
      │              ├─ 检测到新的游戏进程      → 稳一段时间，成功
      │              ├─ 有「确认/继续按钮」     → 点它（「好的」「进入游戏」「确定」等）
      │              ├─ 有「弹窗按钮」         → 点它，回开始界面重试
      │              ├─ 有「维护/未开服提示」   → 等一会儿再看
      │              ├─ 有「开始游戏」按钮     → 点击（间隔可配）
      │              └─ 什么都不见了          → 画面已变化，等 assume_entered_seconds 判定进入
      │
      └──── 没成功 → 返回开始界面 → 等间隔 → 继续点（直到成功 / 次数上限 / 截止时间）
```

判定"成功"有三种方式（配置里可组合）：
1. **模板**：画面中出现你指定的成功标记（最精确）；
2. **进程**：出现了配置里 watch_processes 的新进程（适合"启动器点开始游戏 → 游戏客户端启动"）；
3. 两者都没有就只能靠模板。

"没进去"的恢复动作：点掉 error_popup 弹窗 → 需要时结束游戏进程 → 回到启动器 →
按 back_keys（可选，比如 Esc）→ 等 recover_timeout 再试。

星布谷地实际链路（已用真实客户端验证）：
```text
点「开始游戏」→ 弹出“12月04日 09:00 正式上线” → 点「好的」→ 回到开始界面 → 等间隔再点
开服后：点「开始游戏」→ 开始按钮消失、画面变化（无报错）→ assume_entered_seconds 秒后判成功
```

---

## 三、配置文件详解

### 3.1 schedule —— 时间

| 字段 | 说明 | 默认 |
| --- | --- | --- |
| `time` | 开服时间（本地时区） | 必填 |
| `pre_launch_seconds` | 提前多少秒打开软件 | 300 |
| `check_clock` | 启动时用 NTP 检查本机时钟偏差 | true |
| `apply_clock_offset` | 用测得的偏差自动校正触发时刻（对抢开服很有用） | true |
| `keep_screen_on` | 运行期间阻止系统休眠/熄屏 | true |

时间写法（不是本地时间会显式转换）：

```text
2026-12-04 10:00:00        ← 本地时区（推荐）
2026-12-04T10:00:00+08:00  ← 指定 +08:00
2026-12-04 10:00 Asia/Shanghai
10:00                      ← 今天 10:00，若已过则明天
12-04 10:00                ← 今年 12 月 4 日
in 30m / in 1h30m / 30分钟 ← 相对当前（调试用）
```

### 3.2 apps —— 游戏方案

每套方案描述"怎么启动、认哪个窗口、用哪些模板"。默认自带 4 套：

| 方案 | 说明 |
| --- | --- |
| `petitplanet` | **默认**。启动星布谷地客户端，点「开始游戏」；未开服时点「好的」再回开始界面重试，开服后自动进入 |
| `hoyoplay` | 启动米哈游启动器，点启动器右下角「开始游戏」，游戏客户端启动即成功 |
| `genshin` | 直接启动原神客户端 `YuanShen.exe`（需要自己截模板） |
| `custom` | 任意软件模板，复制改路径/标题/模板即可 |

字段：

| 字段 | 说明 |
| --- | --- |
| `launch.path / args / cwd` | 可执行文件路径、参数、工作目录（也支持 `uri` 和 `command`） |
| `window.title_contains` | 窗口标题包含任一字符串即算命中（不区分大小写） |
| `window.exe_names` | 限定窗口所属进程名，避免误认同名窗口 |
| `process_names` | 判断"软件是否已在运行"的进程名 |
| `template_dir` | 模板目录（相对 config.json 所在目录） |
| `templates` | 各角色对应的模板文件名，见下节 |
| `success_on_launch` | 新游戏进程出现就算成功（启动器流程用） |
| `watch_processes` | 监听哪些游戏客户端进程名（如 PetitPlanet.exe） |
| `close_on_recover` | 恢复时是否结束游戏进程（游戏卡住时重试用） |
| `if_running` | `focus`（默认）/ `restart`：已运行时聚焦还是重启 |
| `restore_by_launch` | 窗口在托盘/最小化无法直接恢复时，重新运行启动器来唤起（hoyoplay 已开） |

**切换游戏**：把 `target` 改成方案名即可，也可以临时命令行：

```bat
python main.py --target petitplanet
```

### 3.3 templates —— 模板角色

| 角色 | 用途 | 必需 |
| --- | --- | --- |
| `start_button` | 要点击的按钮（「开始游戏」/「点击进入」） | ✅ |
| `next_button` | 确认/继续按钮（「好的」「进入游戏」「确定」等），出现就点 | 可选 |
| `success` | 成功标记（进入游戏后的某个画面元素） | 可选 |
| `error_popup` | 失败弹窗上要点的按钮（「确定」/「关闭」） | 可选 |
| `maintenance` | 维护/未开服提示，看到就多等一会儿 | 可选 |
| `back_button` | 返回开始界面的按钮（比按键更可靠时用） | 可选 |

同一个角色可以配多个文件，任意一个命中即算。匹配阈值 `vision.threshold` 默认 0.8，
识别不到就调低（0.7）或重新截更干净的小图。

### 3.4 flow —— 点击与重试节奏

| 字段 | 说明 | 默认 |
| --- | --- | --- |
| `click_interval` | 两次点击「开始游戏」的最小间隔（秒） | 3 |
| `result_wait` | 点击后观察多久才认为"这次没进去" | 12 |
| `enter_timeout` | 开始按钮消失后，最多等多久算"卡住" | 120 |
| `launch_confirm_seconds` | 新游戏进程出现后稳定多少秒算成功 | 8 |
| `assume_entered_seconds` | 点击后开始按钮消失、画面变化且无报错，多少秒后视为已进入（0=关闭） | 45 |
| `recover_timeout` | 恢复开始界面的最长等待 | 45 |
| `max_attempts` | 最多点几次，0 = 不限 | 0 |
| `deadline` | 到这个时间无论如何停止，如 `"10:30"` | 空 |
| `ready_timeout` | 从开服时间起，最多等「开始游戏」按钮多久（秒；超时退出） | 1800 |
| `total_timeout` | 整场任务总超时，防止无限循环 | 14400 |
| `max_recoveries` | 最多自动恢复（点弹窗/回开始界面）多少次 | 60 |
| `back_keys` | 恢复时按的键，如 `["esc"]`；启动器流程留空，避免把启动器关掉 | [] |
| `back_tries` | 按几轮返回键 | 0 |
| `poll_interval` | 截图/识别间隔（秒） | 0.35 |
| `failsafe` | 急停：鼠标移到左上角或按 F9 立刻停止 | true |

> 想抢得准：`result_wait` 调小（如 3）、`click_interval` 调成 1，
> 但要接受"可能重复点击"的代价。
>
> 防呆保护：`ready_timeout`（一直等不到按钮就退出）、`total_timeout`（整场任务总时限）、
> `max_recoveries`（自动恢复次数上限）默认都开启，避免无人值守时空转一整天。

### 3.5 vision / mouse / logging

| 字段 | 说明 |
| --- | --- |
| `vision.threshold` | 匹配阈值 0~1，越小越容易命中但误判变多 |
| `vision.scales` | 多尺度，默认 `[1.0]`；窗口大小/缩放变了再改成 `[0.9,1.0,1.1]` |
| `vision.backend` | `auto`（有 OpenCV 用 OpenCV）/ `cv2` / `numpy` |
| `mouse.restore_cursor` | 点击后把鼠标移回原位（不打扰你） |
| `logging.save_failure_frames` | 失败时自动保存截图，方便排查 |

---

## 四、制作/替换模板（三分钟）

> 星布谷地的两个模板（`start_button.png` = 开始游戏、`confirm_ok.png` = 弹窗「好的」）已经带好，
> 直接可用；只有换分辨率/游戏更新导致识别不到时才需要重截。

1. 把要识别和点击的界面打开（启动器、游戏登录界面……）；
2. 运行：

```bat
python tools\capture_template.py --outdir templates\hoyoplay --name start_button
```

3. 有 2 秒倒计时（Ctrl+Tab 切到目标窗口）。全屏会冻结成一张图；
   用鼠标**框住按钮的文字部分**（不要带太多背景，别框到会动的动画），松手确认，回车保存；
4. 回到配置里把文件名填进对应角色（默认配置已经填好 `start_button.png`）。

建议：
- 框"按钮内部"而不是整个按钮：文字/图标区域最稳定，换背景也不影响；
- 不要框到会闪烁、旋转、渐变的元素；
- 截图时用 100% 显示、窗口大小固定；若窗口尺寸会变，配置 `vision.scales` 多尺度；
- 模板是"当前分辨率/缩放下的物理像素"，换显示器缩放（125%/150%）后要重截。

---

## 五、命令行参数

```bat
python main.py --gui                       # 打开图形界面（等同双击「启动FUS.bat」）
python main.py --doctor                    # 自检：时区/屏幕/窗口/模板/实时识别
python main.py --self-test                 # 端到端自测（假窗口，正常约 8 秒，失败最坏约 40 秒）
python main.py --once                      # 只截一帧识别一次（排查模板）
python main.py --dry-run                   # 演示模式：只识别，绝不点击/启动/按键
python main.py --list-targets              # 列出所有游戏方案（含启动路径是否存在）
python main.py --find-games                # 自动检测本机装了哪些游戏/启动器（换电脑后查路径）
python main.py --at "2026-12-04 10:00:00"  # 临时改时间
python main.py --at "in 30s" --dry-run -v  # 30 秒后演示，输出调试日志
python main.py --target genshin            # 换方案
python main.py --interval 1 --max-attempts 20 --threshold 0.75
python main.py --no-clock-check --no-beep  # 跳过 NTP / 关闭提示音
python main.py --no-elevate                # 不自动申请管理员（一般不需要）
```

停止：`Ctrl+C`（会安全停止）；急停：把鼠标甩到**屏幕左上角**或按 **F9**。

退出码：`0`=成功进入游戏；`1`=执行出错（配置/启动/点击等）；`2`=达到最大点击次数；
`3`=到达 deadline；`4`=等待按钮/总超时；`5`=自动恢复次数过多；`6`=截图或识别失败；`130`=手动停止。

---

## 六、常见问题

**1. 截图是黑屏 / 识别不到**
游戏如果是"独占全屏"，GDI 截不到画面。改成**窗口化**或**无边框窗口**。启动器/游戏都建议窗口化。
`--doctor` 会提示"是否黑屏"。

**2. 截图/点击位置偏移**
脚本已开启 DPI 感知（按物理像素工作）。如果仍然偏移，检查显卡驱动里的缩放设置与 Windows 缩放是否一致，
并且不要用"以兼容模式运行"。

**3. 点击没反应**
- 目标程序用管理员权限运行（米哈游启动器/星布谷地/原神都是）→ 脚本也要**以管理员身份运行**；
  用 `FUS-CLI.bat` 会自动弹 UAC 提权，直接 `python main.py` 也会自动请求提权；
- 窗口没有在前台：脚本每次点击前会检查前台窗口，不匹配就跳过并重试（日志会写"目标窗口不在前台"）；
- 游戏开了"鼠标锁定/独占输入"，可把 `mouse.restore_cursor` 设为 false 试试。

**4. 启动器在托盘里，脚本点不到**
`hoyoplay` 方案已开启 `restore_by_launch`：会重新运行一次启动器来唤起窗口（单实例应用会自己弹出来）。
如果 20 秒还没出现，日志会提示，手动点一下托盘图标即可。

**5. 已经有游戏在运行**
默认直接复用已运行的窗口（不会重复开进程）；但如果当前已经进到游戏里、没有「开始游戏」按钮，
脚本会等不到按钮并最终按 ready_timeout 退出。`if_running: restart` 可改成先杀掉再重开。

**6. 时区不对**
脚本用系统时区。`--doctor` 会打印"设备时区"；Windows 里改"日期和时间 → 时区"即可。
也可以直接写 `+08:00` 或 `Asia/Shanghai` 避开系统设置。

**7. 抢开服失败/差几秒**
- 先跑 `--doctor` 看 NTP 偏差；偏差大就在 Windows 设置里同步时间；
- 把 `pre_launch_seconds` 留足（启动器加载慢就 300~600）；
- 开服前确认界面停在**有「开始游戏」按钮的那一页**（脚本不会自己切游戏标签）。

**8. 提示"模板文件不存在"**
检查 `config.json` 里 `templates` 的文件名与 `templates\方案名\` 下的实际文件是否一致（区分大小写无影响，但要有扩展名）。

**9. 杀毒软件报毒**
脚本会模拟鼠标/键盘（SendInput）并跨窗口截图，部分安全软件会拦截。加白名单即可；本项目不含任何注入/内存读写。

**10. 星布谷地 12/4 使用建议**
- 时间填 `2026-12-04 10:00:00`（本机 UTC+9；等于公告的 09:00 UTC+8）；
- `pre_launch_seconds` 默认 300 秒，脚本 09:55 就会把客户端开到标题界面并开始点；
- 模板是用**2560×1600 全屏**截的，换分辨率/缩放后要重截 `start_button.png`、`confirm_ok.png`；
- 公告弹窗里的「前往社区」不要点（会开浏览器），脚本只点「好的」；
- 开服后如果客户端还有额外的登录/同意按钮，用 `tools/capture_template.py` 补一张，登记到 `next_button` 即可，脚本会自动点。

**11. 在另一台电脑上运行，提示启动路径不存在 / WinError 267**
不用改配置：程序启动时会自动查找游戏 exe（读取米哈游启动器/HoYoPlay 的 `gamedata.dat`
安装记录、正在运行的进程、各盘符常见安装目录，最后才做限时磁盘扫描），找到后自动修正并写回界面。
也可以：

- 图形界面点「启动程序」右边的「自动查找」；
- 命令行跑 `python main.py --find-games` 看检测结果，或 `python main.py --doctor` 看当前方案的检测详情；
- 都没有找到时，点「浏览…」手动选游戏的 exe 即可（下次启动会记住）。

**12. 多显示器**
截图和坐标按虚拟桌面处理，目标窗口放主屏最稳；副屏局部窗口识别已支持，但模板是在主屏 2560×1600 截的，
换分辨率/缩放后需要重新截模板。

---

## 七、日志与排查

- 每次运行在 `logs\autolaunch-时间.log` 生成完整日志（含每次识别的分数）；
- 失败/超时会把当时屏幕存成 `logs\fail-时间.png`；
- `--doctor` 会生成 `logs\doctor-时间.png`：绿色框 = 命中的按钮/成功标记，黄色框 = 弹窗等；
- 想看识别细节：`python main.py -v --dry-run --at "in 10s"`。

---

## 八、安全与使用提醒

- 本工具只做"截图 + 模拟鼠标点击"，不读写游戏内存、不注入、不修改游戏文件；
- 使用自动化工具可能违反游戏/平台的用户协议，存在账号风险，请自行判断并承担后果；
- 建议只在个人设备、个人账号上用于减少等待，不要用于批量注册/倒卖账号；
- 运行前确认 `config.json` 的 `target` 和时间正确——它会真的启动程序并点击。

---

## 九、技术实现与测试

- 窗口/进程/输入：纯 `ctypes` 调用 Win32（无 pywin32 依赖），DPI 感知，前台校验后再点击；
- 权限：自动检测并申请管理员权限（UAC），否则无法向管理员运行的游戏发送点击；
- 截图：Pillow `ImageGrab`（物理像素）；
- 匹配：归一化互相关（`TM_CCOEFF_NORMED`），有 OpenCV 用 OpenCV，否则 numpy FFT 实现；
  大图自动"0.5 倍粗筛 + 4 相位 + 原图复核"，2560×1600 单模板约 30~100ms；
- 时间：`datetime.astimezone()` 自动本地化 + 可选 NTP 偏差校正 + 高精度倒计时；
- 界面：Tkinter（标准库）单窗口；UID 识别：Windows.Media.Ocr（PowerShell 调用，无需第三方 OCR）；
- 打包：PyInstaller onedir（FUS.exe / FUS-CLI.exe）+ Inno Setup 安装包；安装版数据在 %APPDATA%/FUS；
- 状态机可注入假时钟/假屏幕/假鼠标，单元测试覆盖：定时/提前启动、模板成功、弹窗重试、次数上限、
  进程启动成功、急停、缺模板报错等。

运行测试：

```bat
python -m unittest discover -s tests -t . -v
```

---

## 十、打包与发布（Windows）

依赖：Python 3.9+、PyInstaller、Inno Setup 6（默认装在 D:\InnoSetup 或 C:\Program Files (x86)\Inno Setup 6）。

```bat
pip install pyinstaller
python build.py                 # 生成 dist\app（免安装版）和 dist\installer\FUS-Setup-1.0.1.exe
python build.py --skip-installer  # 只打包 exe
```

产物：
- dist\app\：可直接运行的绿色版（FUS.exe + FUS-CLI.exe + 配置/模板/tools）；
- dist\installer\FUS-Setup-1.0.1.exe：安装包（含开始菜单/桌面快捷方式、卸载程序）。

打包说明：采用 PyInstaller onedir 模式（不释放到系统临时目录，避免被杀软拦截）；两个 exe 各自带独立运行库目录
（FUS_runtime / FUS_CLI_runtime），配置与模板放在 exe 同级目录；安装版首次运行会把它们复制到 %APPDATA%\FUS。
发布流程：在 GitHub 仓库创建 Release，上传 FUS-Setup-1.0.1.exe 即可。

---

## 十一、更新日志

### v1.0.1
- **修复换电脑后 [WinError 267] 目录名称无效**：配置里的 D 盘路径在别的电脑上不存在时，不再直接报错；
- 新增 `autolaunch/gamefinder.py` 自动查找游戏目录：启动器安装记录（gamedata.dat）→ 运行中进程 →
  常见安装目录 → 限时磁盘扫描，找到后自动修正 `launch.path` 和 `launch.cwd`；
- 图形界面加「自动查找」按钮，启动时自动检查路径；找到后写入 gui_settings.json，下次直接复用；
- 命令行新增 `--find-games`；`--doctor` 增加"游戏目录检测"一节；`--list-targets` 显示路径是否存在；
- 启动工作目录失效时自动退回 exe 所在目录（这才是 WinError 267 的直接原因）；
- 非管理员运行时给出明确提示（WinError 740）。

### v1.0.0
- 首个发布版：定时启动、模板识别「开始游戏」、循环点弹窗、开服后等待并 OCR 记录 UID、图形界面、安装包。
