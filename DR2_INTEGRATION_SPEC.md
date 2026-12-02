# DR2 接入规格（run.py / launcher.py / launch_dr2.bat）

> 目标：让 `--game dr2` 走原生 UDP 源，并照 WRC 9 的方式走 Steam 启动项。
> 前提：`dr2_telemetry.py` 已完成并验收（143 测试全绿），**本轮不改它**。

## 一、核心设计决策（已定，不要推翻）

1. **DR2 必须显式 `--game dr2`，不纳入 `auto`。**
   理由：WRC 用共享内存（等文件出现），DR2 用 UDP（绑端口收包），两种源的启动时序和失败模式完全不同；
   auto 若检测到 DR2 却仍用 ShmReader 会永久卡住等首帧。
   因此 `launcher.running_game()` 必须跳过带 `udp` 标记的游戏。

2. **`dry_run()` 不需要支持 DR2。** 它的模拟帧是 WRC 的 96 字节格式，保持走 `wrc_telemetry` 不动。

3. **遥测模块按 game 选择，其余下游（haptics_synth / trigger / 音圈）一行不改。**
   两个模块的 `to_signals()` 契约已逐键对齐（22 键）。

## 二、run.py 改动

### 2.1 `--game` 选项

- `choices` 补 `dr2`，帮助文本改成「wrc7、wrc9、dr2、auto」
- 参数校验失败时的提示语同步更新
- `game_label()` 无需改（走 `launcher.GAMES[game]["display_name"]`）

### 2.2 模块选择

在 `live()` 开头按 game 选模块：

```python
telemetry = dr2_telemetry if game == "dr2" else wt
```

`run.py` 顶部 `import wrc_telemetry as wt` 保持；`dr2_telemetry` 用局部 import（避免无谓的 socket 依赖加载）。

### 2.3 Pedals 注入

`Pedals` 当前在 `signals()` 里硬编码 `wt.to_signals`。改为可注入：

```python
def __init__(self, pad, telemetry=None):
    self.pad = pad
    self.telemetry = telemetry or wt
    self.state = self

def signals(self, frame):
    values = {"pedal": self.R2, "brake": self.L2}
    return self.telemetry.to_signals(frame, **{k: v for k, v in values.items() if v is not None})
```

调用处 `Pedals(pad)` → `Pedals(pad, telemetry)`。

### 2.4 live() 内的源与状态

- `reader = wt.ShmReader()` → `reader = telemetry.UdpReader() if game == "dr2" else telemetry.ShmReader()`
- `state = wt.TelemetryState(shift_ms=sim.SHIFT_MS)` → `state = telemetry.TelemetryState(shift_ms=sim.SHIFT_MS)`
- `reader.stuck_odd` → `getattr(reader, "stuck_odd", False)`（DR2 无此概念）
- 首帧等待提示对 DR2 换个说法：WRC 是「等待共享内存」，DR2 是「等待 UDP 数据包（进赛道才会发包）」

## 三、launcher.py 改动

### 3.1 GAMES 增加条目

```python
"dr2": {"display_name": "DiRT Rally 2.0", "exe": "dirtrally2.exe", "app_ids": (690790,),
        "match_name": "DiRT Rally 2.0", "config_dir": "DiRT Rally 2.0", "udp": True},
```

顺序放在 wrc9 之后。

### 3.2 补丁检查

`patch_installed()` 是 WRC 专用（查 `WrcInjectionPayload.dll` 等）。DR2 走原生 UDP，**不需要任何补丁**。

- 增加 game 参数或按目录判断：DR2 直接视为「无需补丁」
- 输出文案对 DR2 改成「遥测：原生 UDP，无需补丁」

### 3.3 running_game() 排除 DR2

```python
keys_by_exe = {spec["exe"].casefold(): key for key, spec in GAMES.items() if not spec.get("udp")}
```

`game_running("dirtrally2.exe")` 仍需正常工作（`--exit-with-game --game dr2` 依赖它），只排除 `running_game()` 的自动匹配。

## 四、launch_dr2.bat

照 `launch.bat` 复制，改动：

1. 三处 `--exit-with-game` 之后追加 `--game dr2`
2. 未收到游戏路径时的错误提示改为 `launch_dr2.bat`
3. **编码与换行必须与现有 launch.bat 一致**：GBK + CRLF（用 `open(..., "w", encoding="gbk", newline="\r\n")` 写）
4. 保留 `pushd "%~dp0"`、`popd`、`chcp 65001`、同步执行 `%*` 的骨架——Steam 靠这一行判断「游戏在运行」

Steam 启动项（由主代理告知用户，不用你填）：
`"E:\Apps\wrc7_dualsense\launch_dr2.bat" %command%`

## 五、验收

1. `python -m unittest discover -q` → 143 条零回归（新增用例另计）
2. 新增最少 4 条测试：
   - `--game dr2` 参数解析通过，非法值仍报错
   - `Pedals(pad, telemetry)` 注入后走对应 `to_signals`
   - `launcher.GAMES` 含 dr2 且 appid=690790
   - `running_game()` 不返回 dr2
3. `python run.py --game dr2 --help` 能正常打印
4. `python run.py --game dr2 --dry-run 3` 能跑完不崩（dry_run 走 WRC 模拟帧，属预期）
5. **不要启动游戏、不要打包 exe、不要改 haptics_synth.py**

## 六、边界

- 只改 `run.py`、`launcher.py`，新建 `launch_dr2.bat` 与对应测试
- 不改 `dr2_telemetry.py`、`wrc_telemetry.py`、`haptics_synth.py`、`simulate.py`
- 不安装依赖、不打包
- 注释用简体中文
