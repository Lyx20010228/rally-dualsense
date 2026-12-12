# Rally × DualSense 触觉反馈（WRC 7 / WRC 9 / DiRT Rally 2.0）

把 DualSense 的自适应扳机与音圈触觉接到 **WRC 7 / WRC 9 / DiRT Rally 2.0 的真实车辆状态**上：扳机负责「手上的阻力」，音圈负责「身体的震动」。不是定时震动，全部由遥测驱动。

> 状态：可用。三款游戏均在 DualSense（USB 直连）下实测通过。

## 三款游戏的差别

一个 exe 覆盖三款，但接入方式分两条路，差别只在「遥测从哪来」：

| | WRC 7 | WRC 9 | DiRT Rally 2.0 |
| --- | --- | --- | --- |
| 遥测来源 | 第三方补丁 → 命名共享内存 | 同 WRC 7 | **游戏自带 UDP** |
| 需要遥测补丁 | 是 | 是 | **不用** |
| 需要注入游戏进程 | 是 | 是 | **不用** |
| 数据频率 | 补丁写入 | 补丁写入 | 79.8 Hz（264 字节 / 66 个 float） |
| 踏板开度 | 无，由车速与轮速推 | 无，同 WRC 7 | **有，真实油门/刹车值** |
| 启动脚本 | `launch.bat` | `launch_wrc9.bat` | `launch_dr2.bat` |
| `--game` 值 | `wrc7` | `wrc9` | `dr2` |

踏板开度这一栏是 DR2 相对另两款的实际优势：它的遥测里带 `throttle` / `brakes`，扳机阻力直接跟随真实踩踏；WRC 7/9 的协议没有这两个字段，只能由车速、轮速和档位反推。

## 效果

| 位置 | 效果 | 数据来源 |
| --- | --- | --- |
| R2 油门 | 阻力随踏板开度与驱动状态变化 | 踏板开度（DR2）/ 车速 + 轮速（WRC） |
| L2 刹车 | 阻力随行程递增，进入 ABS 后转为 catch-and-release 脉冲 | 刹车开度 + 纵向减速 |
| R2 打滑 | 撤掉阻力并叠加低阻力脉冲 | 轮速与车速之差 |
| L2 抱死 | ABS 式「抓住—放开」脉冲 | 单帧减速 |
| 双手 | 换挡冲击（短促震动，不是阻力骤降；幅度约满刹的 3.2 倍） | 档位跳变 |
| 双手 | 红线震动 | 转速比 |
| 音圈 | 引擎（基频随转速）、路面、打滑、冲击、换挡、撞墙（短促重击） | 转速 / 悬挂 / 轮速 / 减速 |

撞墙的判据是**单帧减速**而不是加速度。实测 WRC 7 的加速度字段基本是死的（正常 0.6 G，撞墙也只有 0.8 G），而速度通道分得很干净：正常行驶每帧 8~14 m/s²，撞墙 184~573 m/s²。**DR2 也一样**——横向最大只有 0.17 g、纵向 0.169 g，同样不可信，所以两款都走速度通道。

单帧减速 ≥120 m/s² 时**直接判撞**，不再看「是否明显高于近期平均减速」——撞墙前一刻通常正在重刹，平均减速本来就高，比值条件会把真撞滤掉。

默认碰撞模式 strong 以 75 Hz 为主体，110 Hz 瞬态负责起音。满强度保持 90 毫秒，再用 240 毫秒平滑收尾。单侧悬挂冲击明显占优时，另一侧最多减弱 30%。方向由悬挂估计，无法保证等同于实际碰撞点。

## 原理

两个来源汇进同一套下游：

```
WRC 7 / WRC 9
  └─ 遥测补丁（第三方，PhysX DLL 代理注入）
        └─ 命名共享内存 Local\WRC-...（96 字节车辆状态）
              │
DiRT Rally 2.0                                │
  └─ 游戏自带 UDP:20777（264 字节 / 79.8 Hz）  │
        └─ dr2_telemetry.py                   │
              │                               │
              └───────────┬───────────────────┘
                          ├─ simulate.py        扳机：算阻力/脉冲 → HID 输出报告
                          └─ haptics_synth.py   音圈：合成波形 → DualSense 4 声道音频端点 ch3/4
```

音频走 DualSense 的 USB 4 声道端点，48 kHz。**第 1/2 声道写 0，只往 3/4 声道写触觉**，所以手柄听筒不出声，也不会被抢成系统默认播放设备。

## 安装

### 通用前提

Windows 10/11 x64、Steam 版游戏、DualSense 手柄用 **USB 线直连**（蓝牙不行，音圈会断）。

拿到程序有两种方式：下载 Release 里的 `Rally-DualSense.exe`（单文件，目标机不用装 Python），或克隆源码自己跑（见「依赖」）。

> v0.2.1 及更早版本的附件名是 `WRC7-DualSense.exe`——内容一样，改不改名都能用，启动脚本两个名都认。

放到固定目录，例如 `E:\Apps\rally_dualsense\`，把 `Rally-DualSense.exe` 和启动脚本放在同一个文件夹里。

### WRC 7 / WRC 9：装遥测补丁

这两款共用同一份补丁、同一个共享内存名、同一个 96 字节结构，所以安装步骤完全一样。

自行获取 WRC 遥测补丁（同一份补丁覆盖 WRC 7/8/9，同一个安装脚本）并装进游戏目录。装好后游戏目录里应该有：

```
WrcInjectionPayload.dll
PhysXCooking64_s_org.dll     ← 原版备份，卸载时用它换回 PhysXCooking64_s.dll
```

细节与出处见下面「遥测补丁」一节。

### DiRT Rally 2.0：开 UDP

**不需要补丁，不需要注入**，只要让游戏把遥测发出来。

1. 打开配置文件：

   ```
   Documents\My Games\DiRT Rally 2.0\hardwaresettings\hardware_settings_config.xml
   ```

2. 找到 `<udp ... />` 这一段（在 `<motion_platform>` 下面），改成：

   ```xml
   <udp enabled="true" extradata="3" ip="127.0.0.1" port="20777" delay="1" />
   ```

   | 属性 | 作用 |
   | --- | --- |
   | `extradata="3"` | **必须**。只有这一级才是 264 字节报文；填 `0` 或 `1` 时报文长度对不上，接收器直接丢弃整包，**一点触觉都没有** |
   | `ip="127.0.0.1"` | 只发给本机。留空或写广播地址会让数据包发到整个网段，容易被防火墙拦 |
   | `port="20777"` | 程序默认监听这个端口，改了就同时改程序 |
   | `delay="1"` | 最高发送频率，实测约 80 帧/秒。程序按这个速率标定，调大数值会让震动节奏整体变慢 |

   找不到 `<udp>` 这一行就直接在 `<motion_platform>` 里加一行；找不到配置文件就先启动一次游戏让它生成，再退出游戏来改。

3. 保存，然后启动游戏。改这一项不需要重开 Steam。

程序默认监听 `20777`。如果同时开着别的遥测工具（SimHub 之类），需要先把它们关掉，一个 UDP 端口只能被一个程序绑定。

### 自检两条

```bat
Rally-DualSense.exe --selftest
Rally-DualSense.exe --find-game
```

第一条要看到 `手柄库=可用`、`音圈库=可用`，并且 `设备探测：手柄=已连接，音圈端点=已找到`——**库可用只说明依赖打包进来了，不代表手柄插着**。

第二条会列出你机器上的游戏目录。WRC 7/9 会显示 `遥测补丁：已安装` 或 `未检测到`；DR2 显示 `遥测：原生 UDP，无需补丁`——**它不检查游戏的 UDP 有没有真的打开**，那一步得自己按上面确认。

## 接进 Steam

库 → 对应游戏 → 右键属性 → 常规 → 启动选项，填本机实际路径。**三款游戏各用各自的脚本**：

```
WRC 7              "<程序目录>\launch.bat" %command%
WRC 9              "<程序目录>\launch_wrc9.bat" %command%
DiRT Rally 2.0     "<程序目录>\launch_dr2.bat" %command%
```

之后点「开始游戏」，触觉程序隐藏启动、游戏正常启动，退出游戏约 8 秒后程序自己收尾。

三个脚本都会先找 `dist\Rally-DualSense.exe`，找不到再找根目录的 exe，都没有就退回 `pythonw run.py`——所以源码党和 exe 党都不用改脚本。

**别踩这条**：任何时候都不要把 `扬声器 (DualSense Wireless Controller) 4 ch` 设成系统默认播放设备。

用 USB 连接手柄，退出正在运行的反馈程序，双击项目目录的 `crash_demo.bat`。依次确认左握把、右握把、A 原版、B 加强同相、C 加强反相，共五次。若前两次也没有反馈，优先排查 USB 四声道端点、音量和设备占用。若能感到测试碰撞但游戏中没有，观察运行状态的撞击计数和遥测接收情况。

## 依赖

- Windows 10/11、Python 3.8+（只用 exe 的话不需要）
- 手柄：DualSense，**USB 直连**（蓝牙带宽不够，音圈会断）
- 游戏：Steam 版 WRC 7 / WRC 9 / DiRT Rally 2.0 任一
- Python 包：`pydualsense`、`hidapi`、`soundcard`，以及 `numpy`

```bat
python -m pip install pydualsense hidapi soundcard numpy
```

## 遥测补丁

本仓库**不包含**遥测补丁本体，也不分发它——那是第三方作者的二进制，许可与责任都不在本项目这边。DiRT Rally 2.0 用不到这一节，直接跳过。

用到的补丁（请自行从原始出处获取）：`github.com/PHARTGAMES/SpaceMonkey` 的 `WRCInjection/` 目录，2021-01-20 构建，`WrcInjectionPayload.dll` 大小 64512 字节、SHA-1 `21640284e2b25bdcc576e9dd6eb0480a50358acc`。

`Rally-DualSense.exe --find-game` 会探测游戏目录并告诉你补丁是否已装、可不可回滚。

## 使用

```bat
:: 1) 自检（不接设备、不开共享内存）
python run.py --selftest

:: 2) 看遥测是否通
python run.py --find-game

:: 3) 真机常驻：可以先开本程序再进游戏
python run.py --game wrc9
python run.py --game dr2
```

关窗口或 Ctrl+C 停止。程序默认常驻——没有新遥测帧也不退出，因为在游戏菜单里补丁也会写几帧。

### 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `-s, --seconds` | 0 | 只跑 N 秒（自动化用），0 = 无限 |
| `--gain` | 1.60 | 音圈总线增益。常态约 0.23 峰值，撞击顶到 1.0 |
| `--trigger-scale` | 0.70 | 两个扳机的力度整体缩放（0~1）。嫌强嫌弱现场传个数就行，不必重新打包 |
| `--game` | wrc7 | 选游戏：`wrc7` / `wrc9` / `dr2` / `auto`。**`auto` 只匹配 WRC 7/9，DR2 必须显式写 `dr2`**。只影响遥测读取方式、进程检测与状态行显示，不改变手感参数 |
| `--crash-demo` | 关 | 无需游戏，分别测试两侧音圈和三种撞击模式，完成后退出 |
| `--crash-mode` | strong | strong 加强同相，reverse 加强反相，classic 旧版。示例：`dist\Rally-DualSense.exe --game dr2 --crash-mode reverse` |
| `--test-crash` | 关 | 每 2.5 秒凭空触发一次撞击，用来分辨「判撞没命中」还是「音圈没出声」 |
| `--exit-with-game` | 关 | 游戏进程消失 8 秒后自动退出（`GAME_GRACE`） |
| `--wait` | 0 | 启动时先等 N 秒再取首帧 |
| `--idle-exit` | 0 | 无遥测 N 秒后退出（只给自动化用） |
| `--dry-run` | 关 | 用内置假遥测跑，不碰设备 |
| `--selftest` | 关 | 模块导入 + 参数表 + 依赖检查 |

> `--game dr2` 才切换到 UDP 遥测，其余值都走共享内存。手感参数三款共用同一套。

## 打包成 exe

```bat
build_exe.bat
```

产物在 `dist\Rally-DualSense.exe`，单文件、约 23 MB，目标机无需装 Python。

## 已知限制

- **踏板开度**：DR2 有真实值；WRC 7/9 的协议里没有油门/刹车行程，扳机阻力只能由车速与轮速推
- **加速度字段不可信**：WRC 7 撞墙时也只有 0.8 G，DR2 横向最大 0.17 G。撞墙判据一律走速度通道，不要改回绝对 G 阈值
- **音圈听感上限在 60 Hz 以上**：DualSense 音圈跟不动极低频，怠速基频做了上抬处理
- **只支持 USB 直连**：蓝牙下音圈会断
- **DR2 需要独占 20777 端口**：同时开 SimHub 等遥测工具会抢不到数据
- **断流超过 0.5 秒会作废速度基线**：恢复后的第一帧只建基线、不判撞。否则拿断流前的车速跟新车速做差，会凭空震一次——但这也意味着断流那一刻若真撞了，那一记会漏掉
- **版本覆盖**：WRC 9 与 WRC 7 共用同一份补丁、同一个共享内存名、同一个 96 字节结构，已实测通过；WRC 8 / 10 / Generations 未验证；DiRT Rally 1 与 DiRT 4 未验证（协议可能不同）

## 安全边界（重要）

- **绝不要把 DualSense 的 4 声道端点设为系统默认播放设备**，否则所有系统声音都会被送到手柄音圈上。程序只在 3/4 声道写触觉，1/2 声道恒为 0
- WRC 的遥测补丁是第三方注入式补丁，安装/卸载风险自负；本仓库只读取它公开的命名共享内存，不反编译、不加载它的 DLL
- DR2 走官方 UDP 遥测，不修改游戏文件
- 单机游戏，无联机反作弊；不要把本方案套到有反作弊的联机游戏上

## 测试

```bat
python -m unittest discover
```

当前 **153 项全过**，其中 24 项专测 DR2（报文解析 16 项、链路集成 8 项）。断言里包含「常态行驶不许占满动态余量」「持续重刹车不许误判成撞墙」「命令行开关必须真的接到主循环上」这类回归项。

## 目录

```
run.py                 主程序（常驻、参数、状态行）
wrc_telemetry.py       共享内存读取与单位换算（WRC 7 / 9）
dr2_telemetry.py       UDP 遥测读取与单位换算（DR2）
simulate.py            扳机效果（阻力 / 打滑 / ABS / 换挡 / 红线）
haptics_synth.py       音圈合成器（引擎 / 路面 / 打滑 / 冲击 / 撞击）
haptics_audio.py       音频输出（4 声道端点、缓冲、限幅）
launcher.py            Steam 库探测、游戏表（WRC 7 / WRC 9 / DR2）、进程检测
mock_patch.py          假遥测源，用来无游戏调试
integrate_check.py     无手柄环境下的集成检查
launch.bat             Steam 启动项入口（WRC 7）
launch_wrc9.bat        Steam 启动项入口（WRC 9）
launch_dr2.bat         Steam 启动项入口（DiRT Rally 2.0）
build_exe.bat          打包成单文件 exe
fixtures/              实测回放数据（gzip），离线跑测试用
docs/技术记录.md        协议细节、参数域、踩坑
CHANGELOG.md           各版本改动与验证数据
```

## 许可

MIT，见 `LICENSE`。与 Kylotonn / Bigben / Codemasters / EA / Sony Interactive Entertainment 无关联；DualSense 是 Sony 的商标，WRC 是 WRC Promoter GmbH 的商标，DiRT 是 Codemasters 的商标。
