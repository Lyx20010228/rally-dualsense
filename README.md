# Rally DualSense

给 PC 版 **DiRT Rally 2.0、WRC 7 和 WRC 9** 加上 DualSense 握把震动和自适应扳机。

左轮压上路肩，左手的颠簸感更明显。加速时车轮空转，R2 的阻力会减轻。刹车踩到车轮抱死，L2 会一松一紧。撞墙时，两侧握把会同时给出一记重震。

**[下载 Windows 64 位便携包（v0.2.7）](https://github.com/Lyx20010228/rally-dualsense/releases/latest/download/Rally-DualSense-Grip-Win64.zip)** · [所有版本](https://github.com/Lyx20010228/rally-dualsense/releases) · [更新记录](https://github.com/Lyx20010228/rally-dualsense/blob/main/CHANGELOG.md)

适用于 Windows 10/11 和 Steam 版游戏。下载 ZIP 后解压即可，无需安装 Python。手柄要用 **USB 数据线** 连接，蓝牙下无法使用本项目的握把震动。

## 先试试手柄

不用开游戏。解压后双击 `crash_demo.bat`，握住手柄，按顺序感受五次震动。

| 顺序 | 你会感觉到什么 |
| --- | --- |
| 1、2 | 先左手，再右手。用来确认两侧都有反馈。 |
| A | 旧版撞击，震一下就开始减弱。 |
| **B（默认）** | 两侧同时重震，保持片刻再收尾。 |
| C | 力度和 B 相同，右侧的撞击波形反相。 |

想比较 B 和 C，可以多跑几次。测试结束后程序会退出，**不会自动切换游戏里的模式**。如果两侧都没动，先看下方的[常见问题](#常见问题)。

**测试扳机**可以双击 `trigger_demo.bat`，或运行 `.\Rally-DualSense.exe --trigger-demo`。按窗口提示操作，整个过程约 16 秒。先慢慢扣下两个扳机，再保持 R2，体验油门减阻、打滑和两次换挡。最后松开 R2、扣住 L2，感受刹车临近抱死时的减阻和随后的 ABS 抓放。测试用的是你实际扣下的行程，车轮状态由程序模拟。按 `Ctrl+C` 可以提前结束。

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

先看程序窗口里的挡位和转速。DR2 一直收不到数据时，确认启动参数是 `--game dr2`，再检查 XML 和 20777 端口。可以先关掉 SimHub 等同样接收遥测的工具。WRC 7/9 则先用 `--find-game` 检查补丁。

**路面一直有震感，撞车却没感觉？**

看窗口里的撞击次数有没有增加。如果没有，把游戏、车型、碰撞前车速和撞的是墙还是路肩记下来，连同版本号一起[提交反馈](https://github.com/Lyx20010228/rally-dualsense/issues)。如果次数增加了，试一下 `crash_demo.bat`，说说 A、B、C 哪种更明显。

**下载后找不到 BAT 文件？**

请下载 Release 下的 `Rally-DualSense-Grip-Win64.zip`。单独的 EXE 也能用，在同一目录运行 `.\Rally-DualSense.exe --crash-demo` 即可测试。

<details>
<summary>从源码运行、测试和打包</summary>

在 Windows 上用 Python 3.12 测试。进入仓库目录后执行以下命令。

```powershell
python -m pip install pydualsense hidapi soundcard numpy
python run.py --game dr2
```

没有手柄也可以跑单元测试和离线模拟。测试会读取 `fixtures/` 里的两段 DR2 实测记录。

```powershell
python -m unittest discover
python run.py --dry-run 8
```

打包后得到 `dist\Rally-DualSense.exe`。

```powershell
python -m pip install pyinstaller
.\build_exe.bat
```

其他命令行参数见 `python run.py --help`。

</details>

<details>
<summary>遥测和震动是怎么对应的</summary>

- DR2 从 UDP 读取油门和刹车开度。WRC 7/9 从共享内存读取车辆状态，踏板行程直接读取手柄的 R2 和 L2。
- 引擎震动跟随转速。左前轮和左后轮的悬挂变化控制左握把，右侧同理。轮速数据不可靠时会停用依赖轮速的打滑和抱死提示。
- R2 在轮胎开始失去抓地力时逐渐变轻，确定打滑后改为轻脉冲。恢复抓地后阻力平滑回升。L2 在接近抱死时略微变松，抱死后以 15 Hz 抓放。刹车开度可读时，松开刹车就停止 ABS 提示。
- 撞击主要看车速是否突然下降，横纵向加速度和悬挂突变也能触发。B、C 模式下，轻擦很快收尾，60 毫秒内紧接着的重击会增强当前反馈。满强度时保持 90 毫秒，再用 240 毫秒衰减。持续挤压不会反复触发同一次撞击。遥测中断达到半秒后，恢复的第一帧只用来重建基准。
- 扳机走 HID。握把波形以 3 kHz 合成，再插值到 48 kHz，送往 USB 音频设备的第 3、4 声道。第 1、2 声道保持静音。

更多细节见[技术记录](https://github.com/Lyx20010228/rally-dualsense/blob/main/docs/技术记录.md)。

</details>

[MIT 许可](https://github.com/Lyx20010228/rally-dualsense/blob/main/LICENSE) · 非官方项目，与游戏及手柄厂商无隶属关系。
