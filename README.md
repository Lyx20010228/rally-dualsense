# Rally DualSense

给 PC 版 **DiRT Rally 2.0、WRC 7 和 WRC 9** 加上 DualSense 握把震动和自适应扳机。

单侧压路肩时，同侧握把会短促地震一下。飞坡落地时两侧先压下再回弹，持续侧擦会有偏向一侧的摩擦感，正面撞墙会给出一记重震。车轮开始空转时，R2 逐渐变轻。临近抱死时 L2 会松动，随后有节奏地抓放。

**[下载 Windows 64 位便携包（v0.3.0）](https://github.com/Lyx20010228/rally-dualsense/releases/latest/download/Rally-DualSense-Grip-Win64.zip)** · [所有版本](https://github.com/Lyx20010228/rally-dualsense/releases) · [更新记录](https://github.com/Lyx20010228/rally-dualsense/blob/main/CHANGELOG.md)

适用于 Windows 10/11 和 Steam 版游戏。下载 ZIP 后解压即可，无需安装 Python。手柄要用 **USB 数据线** 连接，蓝牙下无法使用本项目的握把震动。

## 先试试手柄

**先双击 `road_demo.bat`。** 不用开游戏。握住手柄，按屏幕提示依次体验平整柏油、细碎石、粗碎石、左路肩、右路肩、落地回弹、左侧擦碰和正面撞墙。演示用模拟遥测驱动实际算法，不会更改游戏设置。

**对比撞击**　双击 `crash_demo.bat`，握住手柄，按顺序感受五次震动。

| 顺序 | 你会感觉到什么 |
| --- | --- |
| 1、2 | 先左手，再右手。用来确认两侧都有反馈。 |
| A | 旧版撞击，震一下就开始减弱。 |
| **B（默认）** | 两侧同时重震，保持片刻再收尾。 |
| C | 力度和 B 相同，右侧的撞击波形反相。 |

想比较 B 和 C，可以多跑几次。测试结束后程序会退出，**不会自动切换游戏里的模式**。如果两侧都没动，先看下方的[常见问题](#常见问题)。

**测试扳机**　双击 `trigger_demo.bat`，或运行 `.\Rally-DualSense.exe --trigger-demo`。按窗口提示操作，整个过程约 16 秒。先慢慢扣下两个扳机，再保持 R2，体验油门减阻、打滑和两次换挡。最后松开 R2、扣住 L2，感受刹车临近抱死时的减阻和随后的 ABS 抓放。测试用的是你实际扣下的行程，车轮状态由程序模拟。按 `Ctrl+C` 可以提前结束。

## 让游戏发出遥测数据

只需配置你玩的那款游戏。程序靠遥测获取车速、挡位、转速和悬挂行程。

### DiRT Rally 2.0

游戏自带 UDP 输出，无需补丁。先运行一次游戏再退出，在 Windows 的“文档”目录下打开这个文件。

```text
My Games\DiRT Rally 2.0\hardwaresettings\hardware_settings_config.xml
```

找到 `<motion_platform>` 里的 `<udp ... />`，改成下面这一行。如果没有，就在该节点内加一行。

```xml
<udp enabled="true" extradata="3" ip="127.0.0.1" port="20777" delay="1" />
```

保存后重新启动游戏。保留 `extradata="3"`，程序需要这个格式的 264 字节数据包。**进入赛段后**再看有没有数据，停在菜单里可能一直显示等待。

#### 同时使用 SimHub 或其他遥测工具

本程序默认只监听本机 UDP 20777，不转发数据。两个程序需要不同的监听端口，下面的接法任选一种，避免让它们相互转发。

- 如果 SimHub 已负责接收游戏数据，让游戏和 SimHub 使用同一个非 20777 的空闲端口，再按 [SimHub UDP 转发说明](https://github.com/SHWotever/SimHub/wiki/Sharing-UDP-data-with-other-applications)把原始包转发给 `127.0.0.1:20777`。本程序正常启动即可。
- 如果游戏直接发给本程序，保留上面的 XML。让另一个工具监听本机 20778，再按下面的命令运行。只有合法的 264 字节包会原样转发。目标端口可换成 1024 到 65535 之间的其他空闲端口，不能填 20777。

```powershell
.\Rally-DualSense.exe --game dr2 --udp-forward 20778
```

### WRC 7 / WRC 9

这两款游戏需要 [SpaceMonkey 的 WRC 遥测补丁](https://github.com/PHARTGAMES/SpaceMonkey/tree/main/WRCInjection)。补丁由第三方维护，未包含在下载包里。安装前备份游戏目录中的 `PhysXCooking64_s.dll`，再按[作者说明](https://github.com/PHARTGAMES/SpaceMonkey/blob/main/WRCInjection/Readme.txt)安装。

在解压目录打开 PowerShell，运行下面的命令，确认程序找到了游戏目录和补丁。

```powershell
.\Rally-DualSense.exe --find-game
```

这一步只检查文件。进入赛段后，程序窗口里的挡位和转速跟着变化，才说明遥测已经接通。

## 启动游戏

第一次建议手动启动，方便看到运行状态。在解压目录打开 PowerShell，按游戏选一条命令。保持窗口打开，再从 Steam 进游戏。结束时按 `Ctrl+C`。

| 游戏 | 手动启动 |
| --- | --- |
| DiRT Rally 2.0 | `.\Rally-DualSense.exe --game dr2` |
| WRC 7 | `.\Rally-DualSense.exe --game wrc7` |
| WRC 9 | `.\Rally-DualSense.exe --game wrc9` |

### 以后跟着 Steam 自动启动

在 Steam 库里右键游戏，打开「属性 → 常规 → 启动选项」。复制对应的一行，把 `D:\RallyDS` 换成你解压后的实际目录，保留引号和 `%command%`。

| 游戏 | Steam 启动选项 |
| --- | --- |
| DiRT Rally 2.0 | `"D:\RallyDS\launch_dr2.bat" %command%` |
| WRC 7 | `"D:\RallyDS\launch.bat" %command%` |
| WRC 9 | `"D:\RallyDS\launch_wrc9.bat" %command%` |

设好后直接从 Steam 启动游戏即可，不用再手动开一份。退出游戏约 8 秒后，反馈程序也会退出。想恢复原来的启动方式，删除刚加的启动选项即可。

## 运行状态与按键

每两秒显示一次遥测帧率、挡位、扳机指令、握把状态和轮速可信度。手柄或四声道端点断开后，程序会分别尝试重连。重新连接 USB 时不用退出游戏。

| 窗口显示 | 含义 |
| --- | --- |
| 轮速校验中 | DR2 正等待足够的有效样本。基础阻力、换挡和车身反馈仍可用。 |
| 轮速可用 | 可以给出打滑和抱死提示。 |
| 轮速当前帧无效 | 例如车辆停稳，当前包缺少可用于判断的轮速。 |
| 轮速不可靠 | 近期有大量四轮近似同速的记录。暂停轮速相关效果，数据恢复后自动重评。 |

在程序窗口处于前台时，按 **R** 手动重新标定 DR2 的悬挂和轮速。按 **D** 在程序目录保存最近五秒的 `feedback-*.json`，用于定位手感异常。摘要包含相对时间、车速、挡位、踏板、轮速状态、反馈事件及输出状态，不保存原始遥测包和设备标识，也不会自动上传。退出按 **Ctrl+C**。

## 调整手感

默认使用 **B 模式**。如果只是觉得刹车太硬，可以单独调低扳机力度，保留握把的撞击感。下面以 DiRT Rally 2.0 为例。

```powershell
.\Rally-DualSense.exe --game dr2 --trigger-scale 0.5
```

| 参数 | 默认值 | 作用 |
| --- | --- | --- |
| `--trigger-scale` | `0.70` | 同时调整两个扳机的力度，范围 0 到 1。设为 0 关闭两侧扳机效果，包括换挡。 |
| `--gain` | `1.60` | 调整握把整体震动，路面、引擎和撞击都会变化。 |
| `--crash-mode` | `strong` | A 用 `classic`，B 用 `strong`，C 用 `reverse`。 |

这些参数只对本次启动生效。碰撞方向根据左右悬挂的变化估算。两边差别不大时，两手收到同样强的冲击。

## 常见问题

**有扳机阻力，握把却不震？**

双击 `selftest.bat`，看“设备探测”一行有没有找到音圈端点。扳机和握把走不同的输出通道。请检查 USB 数据线，并确认 Windows 里的 DualSense 四声道播放设备已启用、没有静音。系统默认播放设备保持为平时用的耳机或音箱。

**测试能震，进游戏没反应？**

先看程序窗口里的挡位和转速。DR2 一直收不到数据时，确认启动参数是 `--game dr2`，再检查 XML 和 20777 端口。使用 SimHub 时先核对上面的转发方向和端口。WRC 7/9 则先用 `--find-game` 检查补丁。

**路面一直有震感，撞车却没感觉？**

看窗口里的撞击次数有没有增加。发生异常后可在五秒内按 D 导出摘要。如果没有增加，把游戏、车型、碰撞前车速和撞的是墙还是路肩记下来，连同版本号一起[提交反馈](https://github.com/Lyx20010228/rally-dualsense/issues)。如果次数增加了，试一下 `crash_demo.bat`，说说 A、B、C 哪种更明显。

**下载后找不到 BAT 文件？**

请下载 Release 下的 `Rally-DualSense-Grip-Win64.zip`。单独的 EXE 也能用，在同一目录运行 `.\Rally-DualSense.exe --crash-demo` 即可测试。

<details>
<summary>从源码运行、测试和打包</summary>

在 Windows 上用 Python 3.12 测试。进入仓库目录后执行以下命令。

```powershell
python -m pip install pydualsense hidapi hidapi-usb soundcard numpy
python run.py --game dr2
```

没有手柄也可以跑单元测试和离线模拟。测试会读取 `fixtures/` 里的两段 DR2 实测记录。

```powershell
python -m unittest discover
python run.py --game dr2 --dry-run 8
python run.py --game wrc9 --dry-run 8
```

DR2 演练逐包生成和解析 264 字节模拟数据。WRC 7/9 使用 96 字节模拟帧。演练不占用 UDP 端口，不连接手柄。

打包后得到 `dist\Rally-DualSense.exe`。

```powershell
python -m pip install pyinstaller
.\build_exe.bat
```

运行 `python run.py --version` 或 `.\Rally-DualSense.exe --version` 核对版本。其他命令行参数见 `--help`。

</details>

<details>
<summary>遥测和震动是怎么对应的</summary>

- DR2 从 UDP 读取油门和刹车开度。WRC 7/9 从共享内存读取车辆状态，踏板行程直接读取手柄的 R2 和 L2。
- 路面层根据左右轮悬挂位移的连续变化合成纹理。平整路更安静，颠簸时会增加颗粒感。程序通过轮端活动、车速和加速度估计路面、落地与侧擦，游戏并未直接报告这些事件的标签。
- 两种游戏共享低速空转与轮速比的过渡区。R2 预警时减阻，确认打滑时脉冲。L2 在临近抱死时变轻，随后以 15 Hz 抓放，释放时保留部分支撑，接近停车时逐渐淡出。能读到刹车开度时，松开刹车立即停止提示。这里的 ABS 是根据轮速推算的触觉提示。
- 撞击主要看车速骤降、横纵向加速度和剧烈悬挂变化。DR2 标定切换时各轮独立重建基线。B、C 模式下，60 毫秒内的后续强峰可以加重当前反馈。轻擦之后突然撞墙，冷却期内仍可触发独立重击。
- 换挡事件由握把和扳机共用。断流达到 250 毫秒后释放扳机，恢复首包不补发换挡。达到半秒后恢复时，握把会重建速度和悬挂基线。
- 扳机走 HID。握把波形以 3 kHz 合成，再插值到 48 kHz，送往 USB 音频设备的第 3、4 声道。第 1、2 声道保持静音。

更多细节见[技术记录](https://github.com/Lyx20010228/rally-dualsense/blob/main/docs/技术记录.md)。

</details>

[MIT 许可](https://github.com/Lyx20010228/rally-dualsense/blob/main/LICENSE) · 非官方项目，与游戏及手柄厂商无隶属关系。
