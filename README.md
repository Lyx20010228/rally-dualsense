# Rally × DualSense 触觉反馈（WRC 7 / WRC 9 / DiRT Rally 2.0）

把 DualSense 的自适应扳机与音圈触觉接到 **WRC 7 / WRC 9 / DiRT Rally 2.0 的真实车辆状态**上：扳机负责「手上的阻力」，音圈负责「身体的震动」。不是定时震动，全部由遥测驱动。

> 状态：可用。支持 WRC 7、WRC 9、DiRT Rally 2.0 三款游戏，均在 DualSense（USB 直连）下实测通过。WRC 7 / WRC 9 需要遥测补丁，DiRT Rally 2.0 走游戏自带的 UDP 遥测、不需要补丁也不用注入。

## 效果

| 位置 | 效果 | 数据来源 |
| --- | --- | --- |
| R2 油门 | 阻力随车速与驱动状态变化 | 速度 + 轮速 |
| L2 刹车 | 阻力随行程递增，进入 ABS 后转为 catch-and-release 脉冲 | 速度 + 纵向减速 |
| R2 打滑 | 撤掉阻力并叠加低阻力脉冲 | 轮速与车速之差 |
| L2 抱死 | ABS 式「抓住—放开」脉冲 | 单帧减速 |
| 双手 | 换挡冲击（短促震动，不是阻力骤降） | 档位跳变 |
| 双手 | 红线震动 | 转速比 |
| 音圈 | 引擎（基频随转速，四缸）、路面、打滑、冲击、换挡、撞墙（短促重击） | 转速 / 悬挂 / 轮速 / 减速 |

撞墙的判据是**单帧减速**而不是加速度。实测 WRC 7 的加速度字段基本是死的（正常 0.6 G，撞墙也只有 0.8 G），而速度通道分得很干净：正常行驶每帧 8~14 m/s²，撞墙 184~573 m/s²。

单帧减速 ≥120 m/s² 时**直接判撞**，不再看「是否明显高于近期平均减速」——撞墙前一刻通常正在重刹，平均减速本来就高，比值条件会把真撞滤掉。

撞击的听感是**短促重击**（约 370 ms 收干净），不是长尾闷震：75 Hz 低频体给「重」，110 Hz 宽带瞬态给「硬」，两者各自衰减。

## 原理

```
WRC7.exe
  └─ 遥测补丁（第三方，PhysX DLL 代理注入）
        └─ 命名共享内存 Local\WRC-...（96 字节车辆状态）
              └─ wrc_telemetry.py   读帧、校验、换算 SI 单位
                    ├─ simulate.py        扳机：算阻力/脉冲 → HID 输出报告
                    └─ haptics_synth.py   音圈：合成波形 → DualSense 4 声道音频端点 ch3/4
```

音频走 DualSense 的 USB 4 声道端点，48 kHz。**第 1/2 声道写 0，只往 3/4 声道写触觉**，所以手柄听筒不出声，也不会被抢成系统默认播放设备。

## 安装（从零）

给第一次装的人。

1. **确认前提**：Windows 10/11 x64、Steam 版 WRC 7 / WRC 9 / DiRT Rally 2.0、DualSense 手柄用 USB 线直连（蓝牙不行，音圈会断）。
2. **装遥测补丁**（只 WRC 7 / WRC 9 需要，DR2 跳过这步）：自行获取 WRC 遥测补丁（同一份补丁覆盖 WRC 7/8/9，同一安装脚本）并装进游戏目录。装好后游戏目录里应该有 `WrcInjectionPayload.dll` 和 `PhysXCooking64_s_org.dll`（后者是原版备份，卸载时用它换回 `PhysXCooking64_s.dll`）。
   DR2 不用补丁，但要在 `Documents\My Games\DiRT Rally 2.0\hardwaresettings\hardware_settings_config.xml` 里把 `udp enabled="true"`、`extradata="3"`、`port="20777"` 打开。
3. **拿到本程序**：下载 Release 里的 `Rally-DualSense.exe`（单文件，目标机不用装 Python）；或者克隆源码自己跑（见下面「依赖」）。
   v0.2.1 及更早版本的附件名仍是 `WRC7-DualSense.exe`——内容一样，改不改名都能用，启动脚本两个名都认。
4. **放到固定目录**，例如 `E:\Apps\wrc7_dualsense\`，把 `Rally-DualSense.exe` 和 `launch.bat` 放在同一个文件夹里。
5. **自检两条**：

   ```bat
   Rally-DualSense.exe --selftest
   Rally-DualSense.exe --find-game
   ```

   第一条要看到 `手柄库=可用`、`音圈库=可用`，并且 `设备探测：手柄=已连接，音圈端点=已找到`——**库可用只说明依赖打包进来了，不代表手柄插着**；第二条要看到你机器上的游戏目录，且 `遥测补丁：已安装`。
6. **接进 Steam**：库 → 对应游戏 → 右键属性 → 常规 → 启动选项，填本机实际路径。WRC 7 用 `launch.bat`，WRC 9 用 `launch_wrc9.bat`：

   ```
   "<程序目录>\launch.bat" %command%
   "<程序目录>\launch_wrc9.bat" %command%
   ```

   之后点「开始游戏」，触觉程序隐藏启动、游戏正常启动，退出游戏约 8 秒后程序自己收尾。
7. **别踩这条**：任何时候都不要把 `扬声器 (DualSense Wireless Controller) 4 ch` 设成系统默认播放设备。

出问题先跑 `Rally-DualSense.exe --test-crash`：能感到每 2.5 秒一次撞击，说明音圈通、程序在跑，问题在判撞；感不到，问题在音频端点。

## 依赖

- Windows 10/11、Python 3.8+
- 手柄：DualSense，**USB 直连**（蓝牙带宽不够，音圈会断）
- 游戏：WRC 7 或 WRC 9（Steam），需要安装社区遥测补丁（见下）
- Python 包：`pydualsense`、`hidapi`、`soundcard`，以及 `numpy`

装包：

```bat
python -m pip install pydualsense hidapi soundcard numpy
```

## 遥测补丁

本仓库**不包含**遥测补丁本体，也不分发它——那是第三方作者的二进制，许可与责任都不在本项目这边。

用到的补丁（请自行从原始出处获取）：`github.com/PHARTGAMES/SpaceMonkey` 的 `WRCInjection/` 目录，2021-01-20 构建，`WrcInjectionPayload.dll` 大小 64512 字节、SHA-1 `21640284e2b25bdcc576e9dd6eb0480a50358acc`。装好后游戏目录里会出现：

```
WrcInjectionPayload.dll
PhysXCooking64_s_org.dll     ← 原版备份，卸载时用它换回 PhysXCooking64_s.dll
```

`python run.py --find-game` 会探测游戏目录并告诉你补丁是否已装、可不可回滚。

## 使用

```bat
:: 1) 自检（不接设备、不开共享内存）
python run.py --selftest

:: 2) 看遥测是否通
python run.py --find-game

:: 3) 真机常驻：可以先开本程序再进游戏
python run.py
```

关窗口或 Ctrl+C 停止。程序默认常驻——没有新遥测帧也不退出，因为在游戏菜单里补丁也会写几帧。

### 做成一体的启动（Steam）

已经不想要手动双击的，把 Steam 库里对应游戏 → 属性 → 启动选项设成（WRC 7 用 `launch.bat`，WRC 9 用 `launch_wrc9.bat`）：

```
"<本程序目录>\launch.bat" %command%
```

这样点「开始游戏」时本程序随之隐藏启动，游戏退出后它自己收尾退出（`--exit-with-game`）。

### 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `-s, --seconds` | 0 | 只跑 N 秒（自动化用），0 = 无限 |
| `--gain` | 1.60 | 音圈总线增益。常态约 0.23 峰值，撞击顶到 1.0 |
| `--trigger-scale` | 0.70 | 两个扳机的力度整体缩放（0~1）。嫌强嫌弱现场传个数就行，不必重新打包 |
| `--game` | wrc7 | 选游戏：`wrc7` / `wrc9` / `auto`（任一已知 WRC 游戏在跑即认）。只影响进程检测与状态行显示，不改变任何手感参数 |
| `--test-crash` | 关 | 每 2.5 秒凭空触发一次撞击，用来分辨「判撞没命中」还是「音圈没出声」 |
| `--exit-with-game` | 关 | 游戏进程消失 8 秒后自动退出（`GAME_GRACE`） |
| `--wait` | 0 | 启动时先等 N 秒再取首帧 |
| `--idle-exit` | 0 | 无遥测 N 秒后退出（只给自动化用） |
| `--dry-run` | 关 | 用内置假遥测跑，不碰设备 |
| `--selftest` | 关 | 模块导入 + 参数表 + 依赖检查 |

## 打包成 exe

```bat
build_exe.bat
```

产物在 `dist\Rally-DualSense.exe`，单文件、约 23 MB，目标机无需装 Python。

## 已知限制

- 踏板开度拿不到：遥测协议里没有油门/刹车行程，扳机阻力只能由车速与轮速推
- 加速度字段不可信：撞墙判据走速度通道，不要改回绝对 G 阈值
- 音圈听感上限在 60 Hz 以上：DualSense 音圈跟不动极低频，怠速基频做了上抬处理
- 只支持 USB 直连；蓝牙下音圈会断
- WRC 9 与 WRC 7 共用同一份补丁、同一个共享内存名、同一个 96 字节结构，已实测通过；WRC 8 / 10 / Generations 未验证

## 安全边界（重要）

- **绝不要把 DualSense 的 4 声道端点设为系统默认播放设备**，否则所有系统声音都会被送到手柄音圈上。程序只在 3/4 声道写触觉，1/2 声道恒为 0
- 遥测补丁是第三方注入式补丁，安装/卸载风险自负；本仓库只读取它公开的命名共享内存，不反编译、不加载它的 DLL
- 单机游戏，无联机反作弊；不要把本方案套到有反作弊的联机游戏上

## 测试

```bat
python -m unittest test_haptics_synth test_simulate_effects test_wrc_telemetry test_haptics_dsp
```

当前 127 项全过，其中包含「常态行驶不许占满动态余量」「持续重刹车不许误判成撞墙」「命令行开关必须真的接到主循环上」这类回归断言。

## 目录

```
run.py                 主程序（常驻、参数、状态行）
wrc_telemetry.py       共享内存读取与单位换算
simulate.py            扳机效果（阻力 / 打滑 / ABS / 换挡 / 红线）
haptics_synth.py       音圈合成器（引擎 / 路面 / 打滑 / 冲击 / 撞击）
haptics_audio.py       音频输出（4 声道端点、缓冲、限幅）
mock_patch.py          假遥测源，用来无游戏调试
integrate_check.py     无手柄环境下的集成检查
launcher.py            Steam 库探测、游戏表（WRC 7 / WRC 9）、进程检测
launch.bat             Steam 启动项入口（WRC 7）
launch_wrc9.bat        Steam 启动项入口（WRC 9）
docs/技术记录.md        协议细节、参数域、踩坑
```

## 许可

MIT，见 `LICENSE`。与 Kylotonn / Bigben / Sony Interactive Entertainment 无关联；DualSense 是 Sony 的商标，WRC 是 WRC Promoter GmbH 的商标。
