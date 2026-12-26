# -*- coding: utf-8 -*-
"""wrc_telemetry.py — WRC Telemetry Patch 共享内存读取层（自研实现，无第三方代码）

协议来源：补丁作者公开在 Readme 里的结构体定义（#pragma pack(1)，96 字节）。
本项目只读该公开共享内存，既不反编译、也不分发补丁本体。

设计目标：只产出「手感层需要的字段」，无界面、无转发器、无 UDP、无端口配置。

与参考项目（chenye041208/wrc9-simhub，无 License，仅参考思路）的差异：
  1. 结构体版本不符不丢弃，只置位 version_ok=False（避免静默失效）
  2. rpm 量纲自动校准：max_rpm 偏小时判定「1/10 单位」自动 ×10，不需要手工填系数
  3. 抱死/打滑以**车速**为基准，不用四轮均值（四轮同时抱死时均值会跟着掉，判不出）
  4. 踏板不从 XInput 取，直接从 DualSense 自己的 HID 输入报告取（R2/L2 原生 0..255）
  5. 附带 gear 变化检测与 as_engine_tuple()，可直接顶掉 simulate.py 里的模拟引擎

用法（自检）：
    python wrc_telemetry.py                 # 等待补丁共享内存并打印
    python wrc_telemetry.py --watch 5       # 只看 5 秒
"""

import ctypes
import math
import struct
import sys
import time

# ------------------------------------------------------------------ 协议常量

SHM_NAME = r"Local\WRC-8wSotWzFKAhBlbW10ZJBKaWMdWszbBXg"

# uint32 seq, uint32 version, int32 gear, 3f velocity, 3f accel,
# int32 idle_rpm, int32 max_rpm, int32 rpm, 4f susp_travel, 4f susp_pos, 4f unknown
# 96 字节；< 前缀 = 无对齐，与 #pragma pack(1) 一致
FRAME = struct.Struct("<IIi3f3f3i4f4f4f")
FRAME_SIZE = FRAME.size
assert FRAME_SIZE == 96

SUPPORTED_VERSION = 1          # 只用于标记，不再据此丢帧
RPM_TENTHS_BELOW = 3000        # max_rpm 低于此值 → 判定为「1/10 单位」自动 ×10（真车 800 量级 / 真值 8000）
WHEEL_RADIUS_M = 0.32          # 拉力胎大致半径，仅用于轮速 rad/s → m/s 换算
WHEEL_ORDER = (0, 3, 1, 2)     # 补丁原生 FL,RL,RR,FR → 统一 FL,FR,RL,RR
G = 9.81

# 抱死 / 打滑阈值
LOCK_RATIO = 0.70              # 轮速 < 车速×0.70 → 抱死
SLIP_RATIO = 1.35              # 轮速 > 车速×1.35 → 打滑
MOTION_MIN_MS = 2.0            # 车速低于此值不做抱死判定（接近静止时比值无意义）
SPIN_MIN_MS = 5.0              # 静止起步判打滑的绝对轮速门槛
SPIN_WARNING_MS = 3.3
ROLLING_MS = 4.0               # 2~4 m/s 逐步交给轮速比，停车时淡出抱死脉冲
SLIP_WARNING_RATIO = 1.22
LOCK_WARNING_RATIO = 0.85
TRIGGER_TIMEOUT_S = 0.25


# ------------------------------------------------------------------ 帧解析

class Frame(object):
    """一帧原生遥测（补丁写入的字段，未做任何业务变换）。"""

    __slots__ = ("seq", "version", "gear_native", "velocity", "acceleration",
                 "idle_rpm", "max_rpm", "rpm", "susp_travel", "susp_position",
                 "wheel_raw")

    def __repr__(self):
        return ("<Frame seq=%d v=%d gear=%d rpm=%d vel=%.2f,%.2f,%.2f>"
                % (self.seq, self.version, self.gear_native, self.rpm,
                   self.velocity[0], self.velocity[1], self.velocity[2]))


def parse(data, size=None):
    """解析 96 字节快照 → Frame；数据不合法返回 None（纯函数）。"""
    if size is None:
        size = len(data)
    if size < FRAME_SIZE or len(data) < FRAME_SIZE:
        return None
    v = FRAME.unpack(bytes(data[:FRAME_SIZE]))
    f = Frame()
    f.seq = v[0]
    f.version = v[1]
    f.gear_native = v[2]
    f.velocity = v[3:6]
    f.acceleration = v[6:9]
    f.idle_rpm, f.max_rpm, f.rpm = v[9], v[10], v[11]
    f.susp_travel = v[12:16]
    f.susp_position = v[16:20]
    f.wheel_raw = v[20:24]     # 原生顺序 FL,RL,RR,FR，单位为 rad/s（见文档末尾说明）
    for x in f.velocity + f.acceleration + f.susp_travel + f.susp_position:
        if not math.isfinite(x):
            return None
    return f


# ------------------------------------------------------------------ 派生信号

def rpm_scale_of(max_rpm):
    """max_rpm 量纲判断：偏小 → 10.0（原生 1/10）。返回 1.0 或 10.0。"""
    try:
        m = float(max_rpm)
    except (TypeError, ValueError):
        return 1.0
    if 0 < m < RPM_TENTHS_BELOW:
        return 10.0
    return 1.0


def gear_dr2(gear_native):
    """补丁原生档位（0=倒挡 1=空挡 2=一挡）→ (-1=R, 0=N, 1..)"""
    if gear_native <= 0:
        return -1
    return gear_native - 1


def wheel_limits(speed):
    """低速用绝对轮速，正常行驶看轮速比。两端一阶导连续。"""
    x = max(0.0, min(1.0, (speed - MOTION_MIN_MS) / (ROLLING_MS - MOTION_MIN_MS)))
    weight = x*x*(3.0-2.0*x)
    warning = SPIN_WARNING_MS + weight * (speed * SLIP_WARNING_RATIO - SPIN_WARNING_MS)
    spin = SPIN_MIN_MS + weight * (speed * SLIP_RATIO - SPIN_MIN_MS)
    return warning, spin, weight


def wheel_states(speed_ms, wheels_ms):
    """两种来源都先转为 m/s，低速时逐渐收窄抱死判定区。"""
    speed = max(0.0, speed_ms or 0.0)
    _, spin, weight = wheel_limits(speed)
    lock = [False] * 4
    slip = [False] * 4
    for i, w in enumerate(wheels_ms):
        if w is not None and math.isfinite(w):
            lock[i] = weight > 0 and w < speed * LOCK_RATIO * weight
            slip[i] = w > spin
    return lock, slip


def grip_targets(sig):
    """输出未滤波的打滑量、抱死量与刹车脉冲深度。握把与扳机共用一套门槛。"""
    wheels = sig.get("wheel_speed") or ()
    if not sig.get("wheel_valid", True) or any(
            w is None or not math.isfinite(w) for w in wheels):
        return None
    if not wheels:
        return 0.0, 0.0, 1.0   # 兼容只提供硬标记的遥测
    speed = max(0.0, sig.get("speed_kmh", 0.0) / 3.6)
    warning, spin, weight = wheel_limits(speed)
    slip = (max(wheels)*WHEEL_RADIUS_M - warning) / (spin - warning)
    lock = 0.0
    if weight > 0:
        ratio = min(wheels)*WHEEL_RADIUS_M / (speed * weight)
        lock = (LOCK_WARNING_RATIO - ratio) / (LOCK_WARNING_RATIO - LOCK_RATIO)
    return max(0.0, min(1.0, slip)), max(0.0, min(1.0, lock)), weight


def to_signals(frame, pedal=0, brake=None, g_lon_flip=True):
    """Frame + 手柄踏板 → 手感层用的信号字典（纯函数）。

    pedal / brake：DualSense 的 R2 / L2 原始值 0..255，直接就是 simulate.py
    那套 ramp() 需要的字节域，不需要再换算。
    """
    if frame is None:
        return None

    scale = rpm_scale_of(frame.max_rpm)
    rpm_max = float(frame.max_rpm) * scale
    rpm = float(frame.rpm) * scale
    idle = float(frame.idle_rpm) * scale
    if rpm_max <= 0:
        rpm_max = 8000.0
    if idle < 0 or idle >= rpm_max:
        idle = 0.0
    rpm_ratio = max(0.0, min(1.2, rpm / rpm_max)) if rpm_max else 0.0

    vx, vy, vz = frame.velocity
    ax, ay, az = frame.acceleration
    speed_ms = math.sqrt(vx * vx + vz * vz)      # 车速只算水平分量，不含垂直起伏
    speed_h = math.sqrt(vx * vx + vy * vy + vz * vz)

    wheels_ms = [frame.wheel_raw[i] * WHEEL_RADIUS_M for i in WHEEL_ORDER]
    reliable = all(map(math.isfinite, wheels_ms))
    lock, slip = wheel_states(speed_ms, wheels_ms if reliable else ())

    return {
        "gear": gear_dr2(frame.gear_native),
        "gear_label": ("R" if frame.gear_native <= 0
                       else ("N" if frame.gear_native == 1
                             else str(frame.gear_native - 1))),
        "rpm": rpm,
        "rpm_max": rpm_max,
        "rpm_idle": idle,
        "rpm_ratio": rpm_ratio,
        "rpm_scale": scale,
        # 踏板：来自手柄硬件，不是遥测
        "pedal": int(max(0, min(255, pedal))),
        "brake": int(max(0, min(255, brake or 0))),
        "brake_valid": brake is not None,
        # 动态
        "speed_kmh": speed_ms * 3.6,
        "g_lat": ax / G,
        "g_lon": (-az if g_lon_flip else az) / G,
        "g_vert": ay / G,
        "susp": [max(0.0, min(1.0,
                              (frame.susp_position[i] / frame.susp_travel[i])
                              if frame.susp_travel[i] > 1e-6 else 0.0))
                 for i in WHEEL_ORDER],
        "wheel_speed": [frame.wheel_raw[i] for i in WHEEL_ORDER],
        "lock": lock,
        "slip": slip,
        "wheel_valid": reliable,
        "wheel_status": "ready" if reliable else "invalid",
        "session": 0,
        "susp_delta": None,
        "contact_delta": None,
        "contact_rate": None,
        "susp_ready": all(x > 1e-6 for x in frame.susp_travel),
        "susp_velocity": None,
        "lock_any": any(lock),
        "slip_any": any(slip),
        "version_ok": frame.version == SUPPORTED_VERSION,
        "seq": frame.seq,
        "ts": time.time(),
    }


def as_engine_tuple(sig):
    """顶掉 simulate.py 里 Engine.update() 的返回值：(pedal, rpm, rpm_ratio)。"""
    if sig is None:
        return None
    return sig["pedal"], int(round(sig["rpm"])), sig["rpm_ratio"]


class ShiftDetector(object):
    """档位变化 → 换挡脉冲。手感层靠它触发震动，不依赖计时器。"""

    def __init__(self, min_interval_ms=120.0):
        self.last_gear = None
        self.last_ts = -math.inf  # 去抖从首次真实换挡起算，兼容零时刻回放
        self.min_interval = min_interval_ms / 1000.0
        self.count = 0

    def update(self, gear, now=None):
        now = time.monotonic() if now is None else now
        if self.last_gear is None:
            self.last_gear = gear
            return False
        if gear == self.last_gear:
            return False
        # 间隔太近先不触发，但保留 last_gear：等窗口过去后补上，
        # 避免遥测抖动时把一次真实换挡彻底吞掉
        if (now - self.last_ts) < self.min_interval:
            return False
        self.last_gear = gear
        self.last_ts = now
        self.count += 1
        return True


# ------------------------------------------------------------------ 手感层胶水

GRIP_HOLD_LEVEL = 0.8  # 进入脉冲后退回预警区的八成才退出，避免门槛抖动重启节拍
GRIP_RECOVERY_S = 0.045


def _grip_level(previous, target, decay):
    """失去抓地立即提示；恢复时按真实时间衰减，满幅约 150 ms 后归零。"""
    target = max(0.0, min(1.0, target))
    if target >= previous:
        return target
    level = target + (previous - target) * decay
    return 0.0 if target == 0.0 and level < 0.04 else level


class TelemetryState(object):
    """顶掉 simulate.py 里 Engine 的替身：属性名与 Engine 保持一致
    （shift_until / rev_until），所以 effect_for_r2() 一行都不用改。

    用法（替换 simulate.py 的 Engine 即可）：
        state = wrc_telemetry.TelemetryState(shift_ms=simulate.SHIFT_MS)
        sig = wrc_telemetry.to_signals(frame, *wrc_telemetry.pad_pedals(pad))
        accel, rpm, rpm_ratio = state.update(sig, now)
        mode, p0, p1, tag = simulate.effect_for_r2(state, accel, rpm_ratio, now)
    """

    def __init__(self, shift_ms=100.0):
        self.shift_ms = shift_ms
        self.shift_count = 0
        self._reset()

    def _reset(self):
        self._last_t = None
        self.session = None
        self.shifted = False
        self.shift_until = 0.0
        self.rev_until = 0.0
        self.detector = ShiftDetector()
        self.last_shift_gear = None
        self.brake_valid = False
        self._clear_grip()

    def _clear_grip(self):
        self.slip = self.lock = False
        self.slip_since = self.lock_since = None
        self.slip_level = self.lock_level = 0.0
        self.lock_weight = 0.0

    def _update_grip(self, sig, now, dt):
        targets = grip_targets(sig)
        if targets is None:
            self._clear_grip()
            return
        slip, lock, self.lock_weight = targets
        # 进脉冲时用逐轮硬标记，退出时用连续值保持迟滞。
        self.slip = bool(sig.get("slip_any")) or (self.slip and slip >= GRIP_HOLD_LEVEL)
        self.lock = self.lock_weight > 0.05 and (
            bool(sig.get("lock_any")) or (self.lock and lock >= GRIP_HOLD_LEVEL))
        if not self.slip or self.slip_since is None:
            self.slip_since = now if self.slip else None
        if not self.lock or self.lock_since is None:
            self.lock_since = now if self.lock else None
        decay = math.exp(-dt / GRIP_RECOVERY_S)
        self.slip_level = _grip_level(self.slip_level, 1.0 if self.slip else slip, decay)
        self.lock_level = _grip_level(
            self.lock_level, self.lock_weight * (1.0 if self.lock else lock), decay)

    def update(self, sig, now):
        """喂一帧信号，返回与 Engine.update() 同形状的 (pedal, rpm, rpm_ratio)。"""
        if sig is None:
            self._reset()
            return 0, 0, 0.0
        dt = 0.0 if self._last_t is None else now - self._last_t
        session = sig.get("session", 0)
        if dt < 0.0 or dt >= TRIGGER_TIMEOUT_S or session != self.session:
            self._reset()
            dt = 0.0
        self.session = session
        self._last_t = now
        self.brake_valid = bool(sig.get("brake_valid", False))
        self._update_grip(sig, now, dt)
        self.shifted = self.detector.update(sig["gear"], now)
        if self.shifted:
            self.shift_until = now + self.shift_ms / 1000.0
            self.shift_count += 1
            self.last_shift_gear = sig["gear"]
        return sig["pedal"], int(round(sig["rpm"])), sig["rpm_ratio"]


# ------------------------------------------------------------------ 手柄踏板

def pad_pedals(pad, prev=(0, 0)):
    """从已初始化的 pydualsense 实例取 (R2, L2) 原始 0..255。

    比参考项目的 XInput 方案少一层：DualSense 的 HID 输入报告里本来就有扳机
    模拟值，pydualsense 的读线程已经在更新 pad.state，不需要额外 DLL。
    取不到时返回上一次的值，避免踏板读数跳回 0 造成手感突松。
    """
    st = getattr(pad, "state", None)
    if st is None:
        return prev
    r2 = getattr(st, "R2", None)
    l2 = getattr(st, "L2", None)
    return (int(r2) if isinstance(r2, (int, float)) else prev[0],
            int(l2) if isinstance(l2, (int, float)) else prev[1])


# ------------------------------------------------------------------ 共享内存

class ShmReader(object):
    """打开并轮询补丁共享内存。仅 Windows；打不开时静默重试，不抛异常。"""

    RETRY_S = 2.0

    def __init__(self, name=SHM_NAME):
        self.name = name
        self._view = None
        self._handle = None
        self._k32 = None
        self._next_retry = 0.0
        self.last_seq = -1
        self.mapped = False
        self.ever_read = False
        self.stuck_odd = False

    # -- 打开 / 关闭
    def _open(self):
        if self._view is not None:
            return True
        now = time.monotonic()
        if now < self._next_retry:
            return False
        self._next_retry = now + self.RETRY_S
        try:
            k32 = ctypes.windll.kernel32
        except AttributeError:
            return False
        try:
            # 64 位必须声明返回指针，否则默认 int 截断地址
            k32.OpenFileMappingW.restype = ctypes.c_void_p
            k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                             ctypes.c_wchar_p]
            k32.MapViewOfFile.restype = ctypes.c_void_p
            k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                          ctypes.c_uint32, ctypes.c_uint32,
                                          ctypes.c_size_t]
            k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            FILE_MAP_READ = 0x0004
            h = k32.OpenFileMappingW(FILE_MAP_READ, 0, self.name)
            if not h:
                return False
            # 尺寸 0 = 映射整节，读超界也不违例
            view = k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, 0)
            if not view:
                k32.CloseHandle(h)
                return False
        except (OSError, AttributeError):
            return False
        self._k32, self._handle, self._view = k32, h, view
        self.mapped = True
        return True

    def close(self):
        if self._k32 is not None:
            if self._view:
                self._k32.UnmapViewOfFile(self._view)
            if self._handle:
                self._k32.CloseHandle(self._handle)
        self._k32 = self._handle = self._view = None
        self.mapped = False

    # -- 读取
    def read(self):
        """读一帧；有新数据返回 Frame，没有/没打开返回 None。

        sequence_number 奇数表示游戏正在写；读后复查一次，变了就重读，
        最多 4 次，避免把半帧数据当有效值。
        """
        if not self._open():
            return None
        try:
            odd = 0
            for _ in range(4):
                buf = ctypes.string_at(self._view, FRAME_SIZE)
                seq = struct.unpack_from("<I", buf, 0)[0]
                if seq & 1:
                    odd += 1
                    continue
                if seq == self.last_seq:
                    return None
                frame = parse(buf)
                if frame is None:
                    return None
                seq2 = struct.unpack_from(
                    "<I", ctypes.string_at(self._view, 4), 0)[0]
                if seq2 != seq or (seq2 & 1):
                    continue
                self.last_seq = seq
                self.ever_read = True
                self.stuck_odd = False
                return frame
        except OSError:
            # 节区被持有方销毁（游戏退出 / 补丁卸载）→ 关掉等下次重开
            self.close()
        # 4 次全是奇数序号：写入方异常中断（游戏崩溃/进程被杀）留下的半帧
        if odd == 4:
            self.stuck_odd = True
        return None


# ------------------------------------------------------------------ 自检 CLI

def _watch(seconds=0.0):
    r = ShmReader()
    print("等待补丁共享内存：%s" % SHM_NAME)
    print("（没装补丁或游戏没启动时会一直等；Ctrl+C 退出）")
    print("")
    t0 = time.monotonic()
    shifter = ShiftDetector()
    n = 0
    shown = 0
    warned = False
    try:
        while True:
            frame = r.read()
            if frame is not None:
                sig = to_signals(frame, pedal=0, brake=0)
                n += 1
                if shifter.update(sig["gear"]):
                    print("  >> 换挡 → %s 挡" % sig["gear_label"])
                now = time.monotonic()
                if now - t0 >= 0.25:
                    shown += 1
                    t0 = now
                    print("档%-2s 转速%5.0f/%-5.0f(%4.0f%%) %6.1fkm/h "
                          "G(%+.2f,%+.2f) 悬挂FL%.2f 轮速FL%5.1f "
                          "%s%s seq=%d"
                          % (sig["gear_label"], sig["rpm"], sig["rpm_max"],
                             sig["rpm_ratio"] * 100, sig["speed_kmh"],
                             sig["g_lat"], sig["g_lon"], sig["susp"][0],
                             sig["wheel_speed"][0],
                             "抱死 " if sig["lock_any"] else "",
                             "打滑 " if sig["slip_any"] else "",
                             sig["seq"]))
            else:
                time.sleep(0.01)
                if r.stuck_odd and not warned:
                    warned = True
                    print("!! 共享内存序号一直是奇数：写入方异常中断留下的半帧。"
                          "重启游戏/补丁后恢复。")
            if seconds and (time.monotonic() - t0_start) >= seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        r.close()
    print("")
    print("读取结束：共 %d 帧，打印 %d 行，映射%s"
          % (n, shown, "成功" if n else "未建立"))
    return 0 if n else 1


t0_start = time.monotonic()

if __name__ == "__main__":
    secs = 0.0
    if len(sys.argv) >= 3 and sys.argv[1] == "--watch":
        secs = float(sys.argv[2])
    t0_start = time.monotonic()
    sys.exit(_watch(secs))
