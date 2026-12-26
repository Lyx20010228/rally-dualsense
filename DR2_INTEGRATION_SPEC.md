# DR2 接入规格（run.py / launcher.py / launch_dr2.bat）

> 本页说明 v0.3.0 的接入方式，原生字段和量程约定见 [DR2_SPEC.md](DR2_SPEC.md)。

## 一、入口与协议

1. DR2 必须显式指定 `--game dr2`。WRC 7/9 从共享内存读快照，`auto` 只在这两款游戏之间识别。
2. `--game dr2 --dry-run 8` 使用 264 字节的 DR2 模拟包，实际经过解析、逐轮标定、轮速校验及触觉合成。WRC 演练使用 96 字节模拟帧。
3. `feedback_stream.SignalStream` 将同一批遥测按顺序转换为握把与扳机共用的状态。换挡事件只判定一次。USB 设备的打开、重连和关闭在各自的工作线程中完成。

## 二、运行时数据流

`run.live` 按游戏选择 `dr2_telemetry` 或 `wrc_telemetry`。DR2 由 `UdpReader` 完成逐包标定，WRC 使用 `ShmReader` 读取共享内存。两者都经 `Pedals.signals` 注入可用的真实踏板行程。DR2 遥测里的零开度也是有效值，仅在开度不可用时才使用手柄值。

- DR2 主循环独占本机 UDP 20777，按轮次排空最多四个包。根据 79.8 Hz 包周期给同批数据分配时刻。WRC 按共享内存的序号接收新帧。
- 扳机读取当前状态并按 60 Hz 下发。握把消费队列中所有未过期的新帧，保留同批中间包的瞬时事件。设备断线或重连时不重放过期反馈。
- 可选 `--udp-forward PORT` 只在 DR2 实时模式下将原始有效包转发至本机其他非特权端口，默认关闭。发送异常不影响正常读取。
- 按 R 调用 `UdpReader.recalibrate`，同时清空下游状态。按 D 在程序目录保存最近五秒的反馈和事件摘要。
- 有效包中断 250 毫秒后释放扳机。握把的连续层提前淡出，达到半秒后重建微分基线。短暂丢包不会单独清空车辆标定。

## 三、游戏检测

`launcher.GAMES["dr2"]` 注册了 Steam appid 690790 和进程名 `dirtrally2.exe`。DR2 原生支持 UDP，无需补丁。`running_game()` 仅匹配共享内存游戏，`game_running("dirtrally2.exe")` 仍然可用，供 `--exit-with-game --game dr2` 检查进程退出。

## 四、Steam 启动

`launch_dr2.bat` 在脚本目录中查找可执行文件，后台启动反馈程序后同步执行 Steam 提供的游戏命令。批处理保留 Windows CRLF 换行。启动项示例见 [README](README.md)。

## 五、验收

```powershell
python -B -m unittest discover
python -B run.py --game dr2 --dry-run 8
python -B run.py --game wrc9 --dry-run 8
python -B integrate_check.py 18
```

自动化测试覆盖实录中途接入、换车、两种协议、回环转发、重连和方向性。真实 USB 测试还需要检查设备枚举、手动拔插后的恢复、两侧扳机释放以及握把方向。运行 `road_demo.bat`、`trigger_demo.bat` 和 `crash_demo.bat` 前请先退出其他反馈程序。
