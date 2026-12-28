# RallyDS

**用 PS5 DualSense 在 PC 拉力赛中感受换挡、抓地和路面。**

[下载 Windows x64 便携包 · v1.0.0](https://github.com/Lyx20010228/rally-dualsense/releases/download/v1.0.0/RallyDS-1.0.0-Win64.zip) · [使用说明与遥测设置](STUDIO.md) · [更新记录](CHANGELOG.md) · [所有版本](https://github.com/Lyx20010228/rally-dualsense/releases)

![RallyDS 夜间模式的 DualSense 离线赛段预览](docs/RallyDS-Night.png)

## 开始使用

1. 在 Windows 10 / 11 x64 上解压完整目录，双击 **RallyDS.exe**。保留同目录下的 `runtime` 文件夹。
2. 用 USB 数据线连接 DualSense。未启动游戏时，按住“按住试感”并扣下 R2 和 L2 可测试扳机和握把。F6 可在没有手柄时预览。
3. 完成下表中的遥测设置，保持 RallyDS 打开，从左侧按钮或 Steam 启动游戏。程序自动识别游戏，进入赛段后开始反馈。按 Ctrl+M 可收入托盘。

| 游戏 | 需要准备的内容 |
| --- | --- |
| WRC 7、WRC 9 | [第三方 WRC 遥测补丁](https://github.com/PHARTGAMES/SpaceMonkey/tree/main/WRCInjection)，已有补丁可继续使用。避免两款同时运行。 |
| DiRT Rally 2.0 | 本机 UDP 20777，`extradata="3"`。[配置示例](STUDIO.md#准备游戏遥测) |

窗口显示车速、转速、挡位、加速度、踏板曲线和反馈输出。R2 会随油门变重，打滑时减阻，升降挡和转速红线带来脉冲。L2 会随刹车加深，抱死时模拟 ABS 抓放。四声道音圈表现引擎、路肩、碎石、落地和碰撞。USB 连接才能使用握把音圈。

每款游戏分别记住左右扳机、左右音圈、路面细节和冲击强度。设置即时生效。新版无需批处理或 Steam 启动参数。曾使用旧脚本的用户可参考[升级说明](STUDIO.md#升级和排查)。

<details>
<summary>查看日间模式</summary>

![RallyDS 日间模式的 DualSense 离线赛段预览](docs/RallyDS-Day.png)

</details>

## 从源码构建

已验证环境为 Windows x64、.NET Framework 4.8、CPython 3.12 x64 和 PowerShell。在项目根目录运行下列命令。依赖版本记录在 [requirements-build.txt](requirements-build.txt)。

```powershell
py -3.12 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -r requirements-build.txt
& $python -B -m unittest discover -v
.\build_desktop.ps1 -Python $python
.\desktop\tests\check.ps1 -Python $python
```

产品目录为 `dist\RallyDS`，启动入口为 `RallyDS.exe`。桌面测试需要 Windows 交互会话，请先退出已运行的 RallyDS 和游戏。窗口测试使用离线预览，游戏切换测试使用独立共享内存、本机临时 UDP 端口和模拟设备。

开发者仍可用 `python run.py --dry-run 8` 和 `python run.py --game dr2 --dry-run 8` 验证效果。旧版命令行使用方法见 [v0.3.0 说明](https://github.com/Lyx20010228/rally-dualsense/blob/v0.3.0/README.md)。便携包仅包含图形程序与其运行文件。

## 授权

项目采用 [MIT 许可证](LICENSE)。发布包附有第三方组件说明。RallyDS 是独立项目，与 Sony 和游戏发行商无隶属关系。
