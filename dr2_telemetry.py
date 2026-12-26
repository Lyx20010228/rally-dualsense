"""DiRT Rally 2.0 UDP 遥测；协议和标定常量以 DR2_SPEC.md 为准。

实时读取：UdpReader.read() 返回已标定的 Frame；用 to_signals() 转换。
离线回放：每路数据单独创建 TelemetryState，把 parse() 的结果按序交给
TelemetryState.update()，再调用 to_signals()。撞击事件另读 Frame.crash。
"""

from collections import deque
import math
import socket
import struct
import time
from statistics import median

# 单位换算常量直接取 wrc_telemetry，避免两边各写一份、改了一头就错开。
from wrc_telemetry import G, WHEEL_RADIUS_M

UDP_HOST = "127.0.0.1"
UDP_PORT = 20777
PACKET_SIZE = 264
FIELD_COUNT = 66
FRAME = struct.Struct("<66f")
SAMPLE_HZ = 80.0

SUSP_WINDOW = 240
SUSP_WARMUP = 30
SUSP_MIN_SPAN = 1.0
SUSP_SPEED_PERCENTILE = 0.95
CRASH_DV = 60.0        # 与 WRC 侧 CRASH_DV_MIN 对齐：四驱实测正常行驶 dv p99=16.3、
                       # 撞墙 400~1253，两档不重叠，60 是干净的下限。原来设 150
                       # 把 60~150 的中等撞击全部放过门（四驱实测漏 5 帧）。
CRASH_SUSP_VEL = 250.0
CRASH_REFRACTORY = 0.45
RPM_SCALE = 10.0
PACKET_DT = 1.0 / 79.8   # DR2 遥测固定约 79.8 Hz（12.53 ms/包），批读时用作逻辑时钟步长

# 轮速门控及判定阈值见 DR2_SPEC.md 第九节（两轮实测；低速空转沿用 WRC）。
WHEEL_MIN_MS = 0.5
WHEEL_WINDOW = 400
WHEEL_WARMUP = 100
WHEEL_SPREAD_LIMIT = 0.005
WHEEL_FAKE_FRACTION = 0.20

LOCK_RATIO = 0.70
SLIP_RATIO = 1.35

# DR2 挂挡时会先报 0（空挡）再报目标档。实测四驱 82 次档位变化里 62 次途经过空挡，
# 直接透传会让一次换挡触发两顿，再叠上 ShiftDetector 那 120 ms 的「窗口外补一刀」，
# 就成了错位。这里只过滤空挡中转：非零档掉到 0 且不足 250 ms 不采纳，等目标档出现。
# 零延迟——目标档一出现立刻触发；真空挡（停车挂挡）持续超过 250 ms 仍会正常采纳。
GEAR_NEUTRAL_HOLD_S = 0.25
MOTION_MIN_MS = 2.0
SPIN_MIN_MS = 5.0


class Frame:
    """原生字段保留协议单位；悬挂标定和撞击结果不改变原生数据。"""

    __slots__ = ("seq", "ts", "speed", "velocity", "susp_position", "susp_velocity",
                 "wheel_speed", "throttle", "steering", "brakes", "clutch", "gear",
                 "g_lat", "g_lon", "rpm", "max_rpm", "brake_temp", "susp",
                 "susp_speed", "crash", "_wheel_median", "wheel_frame_valid", "wheel_fake")

    def __init__(self, values, seq, ts):
        self.seq, self.ts = seq, ts
        self.speed = values[7]
        self.velocity = values[8:11]
        # 两驱、四驱实测均为 FL、FR、RL、RR；不是社区文档的后轮在前，不重排。
        self.susp_position = values[17:21]
        self.susp_velocity = values[21:25]
        self.wheel_speed = values[25:29]  # 已是 m/s，不乘轮半径。
        self._wheel_median = median(self.wheel_speed)
        self.wheel_frame_valid = self._wheel_median >= WHEEL_MIN_MS
        self.wheel_fake = False
        self.throttle, self.steering, self.brakes, self.clutch = values[29:33]
        self.gear = int(values[33])  # 原生 -1、0、正数已是统一编码。
        self.g_lat, self.g_lon = values[34:36]
        self.rpm, self.max_rpm = values[37], values[63]  # 原生为实际 RPM 的十分之一。
        self.brake_temp = values[50:54]
        self.susp = (0.5,) * 4
        self.susp_speed = (0.0,) * 4
        self.crash = False


def parse(data, seq=0, ts=None):
    """解析一个完整数据报；长度不符或必需字段非有限值时返回 None。"""
    if len(data) != PACKET_SIZE:
        return None
    v = FRAME.unpack(data)
    # 油门和刹车允许不可用，由手柄兜底；未使用的字段不参与校验。
    required = v[7:11] + v[17:29] + (v[30],) + v[32:36] + (v[37], v[63]) + v[50:54]
    if not all(map(math.isfinite, required)):
        return None
    return Frame(v, seq, time.time() if ts is None else ts)


def _clamp(value, upper=1.0):
    return max(0.0, min(upper, value))


class TelemetryState:
    """单路标定、轮速门控与撞击状态。每帧只更新一次，按采样顺序传入。"""

    def __init__(self):
        self._positions = [deque(maxlen=SUSP_WINDOW) for _ in range(4)]
        self._speeds = [deque(maxlen=SUSP_WINDOW) for _ in range(4)]
        self._wheel_history = deque(maxlen=WHEEL_WINDOW)
        self._wheel_fake = False
        self._previous = None
        self._last_crash = -math.inf
        self._gear_out = None
        self._neutral_since = None

    def _update_wheel_gate(self, frame):
        if not self._wheel_fake:
            # 无效帧占用窗口时序，但没有有效的离散度，不计入占比分母。
            nearly_equal = None
            if frame.wheel_frame_valid:
                wheels = frame.wheel_speed
                spread = (max(wheels) - min(wheels)) / frame._wheel_median
                nearly_equal = spread < WHEEL_SPREAD_LIMIT
            history = self._wheel_history
            history.append(nearly_equal)
            if len(history) >= WHEEL_WARMUP:
                valid_count = len(history) - history.count(None)
                self._wheel_fake = history.count(True) > valid_count * WHEEL_FAKE_FRACTION
        frame.wheel_fake = self._wheel_fake

    def update(self, frame, now=None):
        """原地写入派生结果并返回帧；离线默认用帧时间，实时传入单调时间。"""
        if frame is None:
            return None
        self._update_wheel_gate(frame)
        positions, speeds = [], []
        for pos, vel, pos_hist, speed_hist in zip(
                frame.susp_position, frame.susp_velocity, self._positions, self._speeds):
            pos_hist.append(pos)
            low, high = min(pos_hist), max(pos_hist)
            span = high - low
            if len(pos_hist) < SUSP_WARMUP or span < SUSP_MIN_SPAN:
                positions.append(0.5)
            else:
                positions.append(_clamp((pos - low) / span))

            speed = abs(vel)
            speed_hist.append(speed)
            # 取最近秩 95 分位，零量程时不输出悬挂速度。
            rank = math.ceil(SUSP_SPEED_PERCENTILE * len(speed_hist))
            ref = sorted(speed_hist)[rank - 1]
            speeds.append(_clamp(speed / ref) if ref > 0.0 else 0.0)
        frame.susp, frame.susp_speed = tuple(positions), tuple(speeds)

        now = frame.ts if now is None else now
        # 档位去抖：只过滤空挡中转，不做延迟确认——目标档一出现必须立刻触发，
        # 否则换挡脉冲会晚于真实换挡，手感上就是「对不上」。
        gear = frame.gear
        if gear == 0 and self._gear_out not in (None, 0):
            if self._neutral_since is None:
                self._neutral_since = now
            if now - self._neutral_since < GEAR_NEUTRAL_HOLD_S:
                gear = self._gear_out
        else:
            # 必须按原始档位重置计时：上面「保持原档」时 gear 已被改回非零值，
            # 若拿它判断就会每帧清零，空挡中转永远超不了时，真挂空挡也采纳不了。
            self._neutral_since = None
        self._gear_out = gear
        frame.gear = gear
        frame.crash = False
        # 注意：这里判出的撞击事件目前只有测试在读，音圈在 haptics_synth 里按自己的
        # dv / G / 悬挂三通道又判一次（WRC 7/9 那边没有 Frame，只能这么办）。
        # 两套规则在四驱、两驱实测回放上结果一致（撞墙 2 次 / 1 次），所以保留双份
        # 而不是硬拆成单一源；但改任一侧的阈值，两边都得重新回放验证。
        if self._previous is not None:
            prev_ts, prev_speed = self._previous
            dt = now - prev_ts
            if dt <= 0.0:
                # 重复或倒序时间不参与撞击判定，也不覆盖上一个有效时刻。
                return frame
            # 主循环一轮排空多包时，同一批包的单调时钟几乎相同，dt 会趋 0，
            # 让 (prev - cur) / dt 炸成天文数字、把正常行驶误判成撞墙。
            # 只在这一处兜底，时间戳本身仍用真实时钟，避免时钟跑偏。
            if dt < PACKET_DT * 0.5:
                dt = PACKET_DT
            if ((prev_speed - frame.speed) / dt >= CRASH_DV
                    and max(map(abs, frame.susp_velocity)) > CRASH_SUSP_VEL
                    and now - self._last_crash >= CRASH_REFRACTORY):
                frame.crash = True
                self._last_crash = now
        self._previous = now, frame.speed
        return frame


def _pedal_value(native, fallback):
    return int(_clamp(native * 255 if math.isfinite(native) else fallback, 255))


def _wheel_states(frame):
    if frame.wheel_fake or not frame.wheel_frame_valid:
        return [False] * 4, [False] * 4
    speed, wheels = frame.speed, frame.wheel_speed
    if speed > MOTION_MIN_MS:
        return ([w < speed * LOCK_RATIO for w in wheels],
                [w > speed * SLIP_RATIO for w in wheels])
    return [False] * 4, [w > SPIN_MIN_MS for w in wheels]


def to_signals(frame, pedal=0, brake=None, g_lon_flip=True):
    """转换成与 WRC 逐键一致的字典；重复转换不推进标定或撞击状态。"""
    if frame is None:
        return None
    rpm = frame.rpm * RPM_SCALE
    rpm_max = frame.max_rpm * RPM_SCALE if frame.max_rpm > 0 else 8000.0
    lock, slip = _wheel_states(frame)
    return {
        "gear": frame.gear,
        "gear_label": {-1: "R", 0: "N"}.get(frame.gear, str(frame.gear)),
        "rpm": rpm,
        "rpm_max": rpm_max,
        "rpm_idle": 0.0,
        "rpm_ratio": _clamp(rpm / rpm_max, 1.2),
        "rpm_scale": RPM_SCALE,
        "pedal": _pedal_value(frame.throttle, pedal),
        "brake": _pedal_value(frame.brakes, brake or 0),
        "brake_valid": math.isfinite(frame.brakes) or brake is not None,
        "speed_kmh": frame.speed * 3.6,
        # 单位必须与 wrc_telemetry 一致：那边把加速度除 G 转成「g」，
        # 直接透传 m/s² 会让下游的 CRASH_G_LAT=2.0(g) 在正常过弯时就被打穿
        # （实测 DR2 过弯 3.0 m/s² = 0.31 g，透传后 score 直接 1.5）。
        "g_lat": frame.g_lat / G,
        "g_lon": (-frame.g_lon if g_lon_flip else frame.g_lon) / G,
        "g_vert": 0.0,  # 规格未给出垂直 G 通道。
        "susp": list(frame.susp),
        # 同样对齐契约：WRC 给的是轮速角速度 rad/s，下游统一乘 WHEEL_RADIUS_M
        # 换成 m/s。DR2 原生就是 m/s，这里必须除轮径换回 rad/s，
        # 否则下游再乘一次等于砍掉三分之二，打滑层永远不触发。
        # 音圈的打滑层不看 slip_any，它自己拿 wheel_speed × 轮径 − 车速 算超出量。
        # 四驱轮速是游戏造的（95.5% 的帧四轮几乎相等），实测比车速高 2.6 m/s（中位），
        # 结果 39.3% 的帧被判成打滑——用户说的「一直在打滑震动」就是这个。
        # 标为 fake 时按车速等值发布，音圈的超出量归零；两驱不进 fake 门控，维持原值。
        "wheel_speed": ([frame.speed / WHEEL_RADIUS_M] * 4 if frame.wheel_fake
                        else [w / WHEEL_RADIUS_M for w in frame.wheel_speed]),

        "lock": lock,
        "slip": slip,
        "wheel_valid": not frame.wheel_fake and frame.wheel_frame_valid,
        "lock_any": any(lock),
        "slip_any": any(slip),
        "version_ok": True,
        "seq": frame.seq,
        "ts": frame.ts,
    }


class UdpReader:
    """仅绑定本机固定端口的非阻塞 UDP 接收器，可用 with 管理。"""

    def __init__(self):
        self._state = TelemetryState()
        self._seq = 0
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((UDP_HOST, UDP_PORT))
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        self._socket = sock

    # 主循环 60 Hz 低于遥测 79.8 Hz，每轮只读一包会持续积压到十几秒包龄。
    # 上限 4 包：240 包/秒已远高于 79.8 的生产速率，再高只是把一屏之内的
    # 陈旧帧一次性读进来，反而扩大瞬时事件被后续帧掩盖的窗口。
    drain_max = 4

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def read(self):
        """读一个数据报。无包、坏包或已关闭时返回 None。"""
        if self._socket is None:
            return None
        try:
            # 读取完整 UDP 数据报，避免超长包被截成看似合法的 264 字节。
            data, _ = self._socket.recvfrom(65535)
        except BlockingIOError:
            return None
        now = time.monotonic()
        self._seq += 1  # 所有收到的数据报计数；丢掉的坏包会留下序号间隔。
        return self._state.update(parse(data, self._seq), now=now)
