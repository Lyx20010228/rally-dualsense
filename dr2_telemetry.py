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
from wrc_telemetry import WHEEL_RADIUS_M, TRIGGER_TIMEOUT_S, wheel_states

UDP_HOST = "127.0.0.1"
UDP_PORT = 20777
PACKET_SIZE = 264
FIELD_COUNT = 66
FRAME = struct.Struct("<66f")
SAMPLE_HZ = 80.0

SUSP_WINDOW = 240
SUSP_WARMUP = 30
SUSP_MIN_SPAN = 1.0
ROAD_SPAN_MM = 10.0
CONTACT_SPAN_MM = 20.0   # 小量程时保护判撞，路面微动仍用独立的较小分母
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
WHEEL_WARMUP = 24       # 有效轮速样本数，不把静止包放进分母
WHEEL_SPREAD_LIMIT = 0.005
WHEEL_FAKE_FRACTION = 0.20
WHEEL_RECOVERY_FRACTION = 0.10
SESSION_GAP_S = 2.0

# DR2 挂挡时会先报 0（空挡）再报目标档。实测四驱 82 次档位变化里 62 次途经过空挡，
# 直接透传会让一次换挡触发两顿，再叠上 ShiftDetector 那 120 ms 的「窗口外补一刀」，
# 就成了错位。这里只过滤空挡中转：非零档掉到 0 且不足 250 ms 不采纳，等目标档出现。
# 零延迟——目标档一出现立刻触发；真空挡（停车挂挡）持续超过 250 ms 仍会正常采纳。
GEAR_NEUTRAL_HOLD_S = 0.25


class Frame:
    """原生字段保留协议单位；悬挂标定和撞击结果不改变原生数据。"""

    __slots__ = ("seq", "ts", "speed", "velocity", "susp_position", "susp_velocity",
                 "wheel_speed", "throttle", "steering", "brakes", "clutch", "gear",
                 "g_lat", "g_lon", "rpm", "max_rpm", "brake_temp", "susp",
                 "susp_speed", "crash", "_wheel_median", "wheel_frame_valid", "wheel_fake",
                 "game_time", "session", "wheel_status", "drive_wheels", "susp_delta",
                 "contact_delta", "susp_ready", "contact_rate")

    def __init__(self, values, seq, ts):
        self.seq, self.ts = seq, ts
        self.game_time = values[0]
        self.session = 0
        self.susp_delta = self.contact_delta = self.contact_rate = (0.0,) * 4
        self.susp_ready = False
        self.speed = values[7]
        self.velocity = values[8:11]
        # 两驱、四驱实测均为 FL、FR、RL、RR；不是社区文档的后轮在前，不重排。
        self.susp_position = values[17:21]
        self.susp_velocity = values[21:25]
        self.wheel_speed = values[25:29]  # 已是 m/s，不乘轮半径。
        self.throttle, self.steering, self.brakes, self.clutch = values[29:33]
        self.gear = int(values[33])
        # 只在倒挡、车体运动方向和轮速符号吻合时转为沿行驶方向的速度。
        forward = sum(v * a for v, a in zip(self.velocity, values[14:17]))
        backing = self.gear < 0 and forward < -WHEEL_MIN_MS
        self.drive_wheels = tuple(-v for v in self.wheel_speed) if backing else self.wheel_speed
        self._wheel_median = median(self.drive_wheels)
        self.wheel_frame_valid = (self._wheel_median >= WHEEL_MIN_MS
                                  and (self.gear >= 0 or backing))
        self.wheel_fake = False
        self.wheel_status = "checking"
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
    required = (v[0],) + v[7:11] + v[14:29] + (v[30],) + v[32:36] + (v[37], v[63]) + v[50:54]
    if not all(map(math.isfinite, required)):
        return None
    return Frame(v, seq, time.time() if ts is None else ts)


def _clamp(value, upper=1.0):
    return max(0.0, min(upper, value))


class TelemetryState:
    """单路标定、轮速门控与撞击状态。每帧只更新一次，按采样顺序传入。"""

    def __init__(self):
        self.session = -1
        self.reset()

    def reset(self):
        """手动重标定和确认换车使用同一条路径。"""
        self.session += 1
        self._game_time = self._last_time = self._max_rpm = None
        self._rpm_changes = 0
        self._ready = [False] * 4
        self._positions = [deque(maxlen=SUSP_WINDOW) for _ in range(4)]
        self._speeds = [deque(maxlen=SUSP_WINDOW) for _ in range(4)]
        self._wheel_history = deque(maxlen=WHEEL_WINDOW)
        self._wheel_fake = False
        self._previous = None
        self._last_crash = -math.inf
        self._gear_out = None
        self._neutral_since = None

    def _observe_session(self, frame, now):
        gap = 0.0 if self._last_time is None else now - self._last_time
        elapsed = 0.0 if self._game_time is None else frame.game_time - self._game_time
        changed = (self._max_rpm and frame.max_rpm > 0
                   and abs(frame.max_rpm - self._max_rpm) > self._max_rpm * 0.02)
        self._rpm_changes = self._rpm_changes + 1 if changed else 0
        # 游戏计时回退、限转持续变化或长断流同时伴随游戏进度变化。暂停不换车。
        if (elapsed < -0.5 or self._rpm_changes >= 3 or
                (gap >= SESSION_GAP_S and (changed or elapsed > 0.5))):
            self.reset()
        elif gap >= TRIGGER_TIMEOUT_S:
            self._previous = self._gear_out = self._neutral_since = None
            self._ready = [False] * 4
        if self._max_rpm is None and frame.max_rpm > 0:
            self._max_rpm = frame.max_rpm
        self._game_time, self._last_time = frame.game_time, now
        frame.session = self.session

    def _update_wheel_gate(self, frame):
        history = self._wheel_history
        if frame.wheel_frame_valid:
            wheels = frame.drive_wheels
            spread = (max(wheels) - min(wheels)) / frame._wheel_median
            history.append(spread < WHEEL_SPREAD_LIMIT)
            if len(history) >= WHEEL_WARMUP:
                fraction = history.count(True) / len(history)
                if fraction > WHEEL_FAKE_FRACTION:
                    self._wheel_fake = True
                elif fraction < WHEEL_RECOVERY_FRACTION:
                    self._wheel_fake = False
        frame.wheel_fake = self._wheel_fake
        if self._wheel_fake:
            frame.wheel_status = "unreliable"
        elif len(history) < WHEEL_WARMUP or self._rpm_changes:
            frame.wheel_status = "checking"
        else:
            frame.wheel_status = "ready" if frame.wheel_frame_valid else "invalid"

    def update(self, frame, now=None):
        """原地写入派生结果并返回帧；离线默认用帧时间，实时传入单调时间。"""
        if frame is None:
            return None
        now = frame.ts if now is None else now
        self._observe_session(frame, now)
        self._update_wheel_gate(frame)
        positions, speeds, road, contact, rates = [], [], [], [], []
        frame.susp_ready = all(self._ready)
        for i, (pos, vel) in enumerate(zip(frame.susp_position, frame.susp_velocity)):
            pos_hist, speed_hist = self._positions[i], self._speeds[i]
            previous = pos_hist[-1] if pos_hist else pos
            pos_hist.append(pos)
            low, high = min(pos_hist), max(pos_hist)
            span = high - low
            ready = len(pos_hist) >= SUSP_WARMUP and span >= SUSP_MIN_SPAN
            positions.append(_clamp((pos - low) / span) if ready else 0.5)
            # 不跨标尺做差。标定恢复的首包只给这一轮重建基线。
            delta = (pos - previous) if ready and self._ready[i] else 0.0
            road.append(delta / max(span, ROAD_SPAN_MM))
            contact.append(delta / max(span, CONTACT_SPAN_MM))
            # 实录约四分之一的包重复运动字段，随后位移会集中到一个包。
            # 仅对“悬挂独自判撞”用同量纲的原生速度佐证，不压低路面和速度骤降。
            rates.append(abs(vel) / max(span, CONTACT_SPAN_MM))
            frame.susp_ready &= ready
            self._ready[i] = ready

            speed = abs(vel)
            speed_hist.append(speed)
            # 取最近秩 95 分位，零量程时不输出悬挂速度。
            rank = math.ceil(SUSP_SPEED_PERCENTILE * len(speed_hist))
            ref = sorted(speed_hist)[rank - 1]
            speeds.append(_clamp(speed / ref) if ref > 0.0 else 0.0)
        frame.susp, frame.susp_speed = tuple(positions), tuple(speeds)

        frame.susp_delta, frame.contact_delta = tuple(road), tuple(contact)
        frame.contact_rate = tuple(rates)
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
        # 保留协议层的双条件诊断标记。最终触觉事件另含方向、G 和落地判断。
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
    if frame.wheel_status != "ready":
        return [False] * 4, [False] * 4
    return wheel_states(frame.speed, frame.drive_wheels)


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
        # DR2 f34/f35 已按 g 输出。WRC 的加速度才需要由 m/s² 换算。
        "g_lat": frame.g_lat,
        "g_lon": -frame.g_lon if g_lon_flip else frame.g_lon,
        "g_vert": 0.0,
        "session": frame.session,
        "susp": list(frame.susp),
        "susp_delta": frame.susp_delta,
        "contact_delta": frame.contact_delta,
        "contact_rate": frame.contact_rate,
        "susp_ready": frame.susp_ready,
        "susp_velocity": frame.susp_velocity,
        "wheel_status": frame.wheel_status,
        "wheel_speed": ([frame.speed / WHEEL_RADIUS_M] * 4 if frame.wheel_fake
                        else [w / WHEEL_RADIUS_M for w in frame.drive_wheels]),
        "lock": lock,
        "slip": slip,
        "wheel_valid": frame.wheel_status == "ready",
        "lock_any": any(lock),
        "slip_any": any(slip),
        "version_ok": True,
        "seq": frame.seq,
        "ts": frame.ts,
    }


def valid_forward_port(port):
    return isinstance(port, int) and 1024 <= port <= 65535 and port != UDP_PORT


class UdpReader:
    """仅接收本机遥测。可选择将原始有效包转发至本机另一个端口。"""

    def __init__(self, forward_port=None):
        if forward_port is not None and not valid_forward_port(forward_port):
            raise ValueError("转发端口须为 1024~65535，且不能与监听端口相同")
        self.forward_port = forward_port
        self.forwarded = self.forward_errors = 0
        self._output = None
        self._state = TelemetryState()
        self._seq = 0
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((UDP_HOST, UDP_PORT))
            sock.setblocking(False)
            if forward_port is not None:
                self._output = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._output.setblocking(False)
        except OSError:
            if self._output is not None:
                self._output.close()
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

    def recalibrate(self):
        self._state.reset()

    def close(self):
        if self._output is not None:
            self._output.close()
            self._output = None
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
        frame = parse(data, self._seq)
        if frame is None:
            return None
        if self._output is not None:
            try:
                self._output.sendto(data, (UDP_HOST, self.forward_port))
                self.forwarded += 1
            except OSError:
                # 接收方未启动或队列满不能影响手柄和主 UDP 读取。
                self.forward_errors += 1
        return self._state.update(frame, now=now)
