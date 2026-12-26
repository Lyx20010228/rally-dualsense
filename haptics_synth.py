# -*- coding: utf-8 -*-
"""haptics_synth.py — B1 音圈触觉：遥测参数 → 合成波形 → DualSense 声道 3/4

与 haptics_audio.py（B2 抓游戏音频）的区别：
    B2 抓现成的声音，B1 用遥测参数自己造声音。
    B1 每个效果都对应明确的物理量，可复现、可标定，代价是要自己写 DSP。

数据源：wrc_telemetry.to_signals() 的字典（rpm / rpm_ratio / susp[4] /
wheel_speed[4] / slip / lock / gear / pedal / speed_kmh）。60 Hz 遥测，
音频在 3 kHz 生成后 ×16 流式三次插值到 48 kHz（合成部分只用标准库）。

六个声音层：
    引擎  ：f0 = rpm/60 × (缸数/2)，4 缸四冲程 3000 rpm → 100 Hz。叠加谐波。
    路面  ：白噪 → 150 Hz 低通，幅度由悬挂行程变化率驱动。糙路才响。
    打滑  ：摩擦噪声，幅度由「轮速 − 车速」超出量驱动。
    冲击  ：悬挂变化率越过门槛 → 分侧的短脉冲。
    撞击  ：横纵 G、速度骤降或剧烈悬挂冲程 → 短起音和低频主体。
    换挡  ：挡位跳变 → 短促咔哒。

左右分工：引擎居中；路面/打滑/冲击按左右轮悬挂活跃度分侧——哪边压到碎石哪边震。

零依赖：DSP、WAV 输出、频谱分析全用标准库。只有真往手柄写才需要 soundcard。

用法：
    python haptics_synth.py --selftest              # 自检 + 合成 1 秒试听波形
    python haptics_synth.py --wav out.wav -s 12     # 假驾驶数据 → 全链路 → 4 声道 WAV
    python haptics_synth.py --analyze out.wav       # 验 WAV：1/2 必须静音，3/4 必须有内容
    python haptics_synth.py --device -s 30          # 真机：读共享内存 → 音圈（需 soundcard）
"""

import argparse
import math
import os
import struct
import threading
import queue
import sys
import time
import wave

import wrc_telemetry as wt

# ------------------------------------------------------------------ 参数

FS_GEN = 3000            # 合成采样率
UPSAMPLE = 16            # → 48000
FS_OUT = FS_GEN * UPSAMPLE

CYLINDERS = 4            # 四缸四冲程：每转点火 cyl/2 次
ENGINE_HARMONICS = 4
MASTER_LIMIT = 1.0

# 各层混音权重
W_ENGINE = 0.550
W_ROAD = 0.600
W_SLIP = 0.700
W_IMPACT = 0.500
W_SHIFT = 1.60
SHIFT_CLICKS = 5          # 换挡咔哒次数：5 × 12 ms = 60 ms，压过常态层要够长
SHIFT_CLICK_GAP = 0.012   # 12 ms：调制约 83 Hz，避开音圈推不动的 40 Hz 以下区间
# 单个咔哒的衰减由 render() 里的 decay_shift 控制（25 ms），不要再加同名常量：
# 此前这里有过一个从没被引用的 SHIFT_CLICK_DECAY = 0.06，与文档的 25 ms 对不上。
MIX_GAIN = 0.32          # 总线增益：常态必须留出动态余量（此前 0.55 让常态就顶到限幅，撞击再狠也听不出差别）

# 真机运行时由合成线程定时刷新的观测值，供状态行显示（标定撞击阈值要用）
STATUS = {"crashes": 0, "peak_g": 0.0, "peak_dv": 0.0}

# 触发阈值
SUSP_ACT_IMPACT = 3.0    # 悬挂变化率（1/秒）超过此值算一次冲击（待真机标定）
IMPACT_REFRACTORY = 0.12  # 冲击不应期（秒）：一回冲击只算一次，否则变成持续振动
CONTACT_RELEASE_RATIO = 0.80  # 退到门槛的八成以下，才把下一次越线视为新事件
IMPACT_RATE_SPAN = 9.0       # 常见悬挂速率约 6~15/s，普通颠簸只占部分行程
SLIP_EXCESS_MS = 2.5     # 轮速超车速多少 m/s 算打滑

# 撞击（撞墙/撞树）：横向或纵向大 G、或速度骤降，任一命中即算一次撞击
CRASH_G_LAT = 2.0        # 横向加速度（g）：WRC 过弯极限约 1.5 g，留余量
CRASH_G_LON = 2.6        # 纵向加速度（g）：重刹车约 1.5 g，不许误触
CRASH_DV = 25.0          # 保留旧的减速率观察参考值（m/s²）
CRASH_DV_MIN = 60.0      # 真撞实测 184~573 m/s²，常态行驶 <=14，下限抬到 60 留足余量
CRASH_DV_RATIO = 2.0     # 普通速度骤降必须明显高于近期平均减速
CRASH_DV_HARD = 120.0    # 猛烈骤降直接判撞，不走比值门槛
CRASH_REFRACTORY = 0.45  # 撞击不应期（秒）
CRASH_MERGE_S = 0.060   # 前几帧的更大峰值属于同一记撞击
CRASH_RISE_S = 0.003    # 已起振时平滑跟进更强的峰值
CRASH_SUSP_RATE = 30.0   # 真机实测：撞车瞬间悬挂变化率反而是 0，正常颠簸 6~15，故把兜底抬到基本不触发
CRASH_STRENGTH_MIN = 0.25
CRASH_STRENGTH_K = 0.8
W_CRASH = 2.20           # 撞击层权重：短震也要明显压过常态
# 撞击音色：低频体给「重」、高频瞬态给「硬」。系数集中在这里，
# 实现与测试共用同一组定义——否则每调一次音色就得同步改一遍断言。
CRASH_MODES = ("strong", "reverse", "classic")
CRASH_LEVEL_EXP = 0.70  # 保留轻撞辨识度，拉开中重撞的差距
CRASH_BODY_GAIN = 0.88  # 默认增益下为高频起音留出余量
CRASH_HOLD = 0.090     # 满强度保持 90 ms，较轻碰撞缩短
CRASH_RELEASE = 0.240  # 半余弦释放，末端平滑归零
CRASH_LOW_HZ = 75.0      # 低频体频率
CRASH_LOW_AMP = 1.00     # 低频体幅度
CRASH_LOW_TAU = 0.105    # 低频体衰减时间常数（秒），越长尾巴越"重"
CRASH_HI_HZ = 110.0      # 高频瞬态频率
CRASH_HI_AMP = 0.32      # 高频正弦幅度，越小越"闷"
CRASH_HI_NOISE = 0.40    # 高频白噪幅度，越小越"闷"
CRASH_HI_TAU = 0.020     # 高频衰减时间常数（秒）
CRASH_HI_BOOST = 1.5     # 起音瞬间的增强倍数
CRASH_HI_BOOST_T = 0.016 # 起音增强时长（秒）
CRASH_TAIL_FLOOR = 0.025 # 低频体收尾门槛（-32 dB）：低于此值直接归零，
                         # 否则 105 ms 的时间常数会把尾巴拖到 700 ms，切在 400 ms 以内
GAP_RESET_S = 0.5        # 断流超过此时长就作废速度基线：短丢包不清（可能夹着真撞击），长断流必须清
CRASH_DUCK = 0.92        # 撞击瞬间把其他层压掉的比例：压得越狠，撞击越突出（不只是更响）
SHIFT_DUCK = 0.75        # 换挡瞬间把常态层压掉的比例：靠权重硬顶会让咔哒穿进软膝变成滋啦，
                         # 改成让常态退让，峰值不涨、比例照样拉开

BUILD = "2026-12-27-grip"    # 构建标记：启动时打印，用来确认跑的是哪个版本
TEST_CRASH = False       # 由 --test-crash 打开：每 2.5 秒凭空放一次撞击震动（排查用）

def engine_frequency(f0):
    """低转最多倍频，中段每增加 10 Hz 上升 5 Hz，72 Hz 后恢复原频。"""
    if f0 <= 24.0:
        return 2.0 * f0
    if f0 < 72.0:
        return 36.0 + 0.5 * f0
    return f0


WHEEL_RADIUS_M = getattr(wt, "WHEEL_RADIUS_M", 0.32)


# ------------------------------------------------------------------ 基础件

class Noise(object):
    """确定性 LCG 白噪，seed 固定 → 单测可复现。"""

    __slots__ = ("s",)

    def __init__(self, seed=20261202):
        self.s = seed & 0x7FFFFFFF

    def next(self):
        self.s = (1103515245 * self.s + 12345) & 0x7FFFFFFF
        return (self.s / 0x3FFFFFFF) - 1.0


class OnePole(object):
    """一阶低通，用来做噪声整形（比 Biquad 便宜，够用）。"""

    __slots__ = ("a", "y")

    def __init__(self, fs, cutoff):
        self.a = 1.0 - math.exp(-2.0 * math.pi * cutoff / fs)
        self.y = 0.0

    def process(self, x):
        self.y += self.a * (x - self.y)
        return self.y


def smooth(cur, target, coeff):
    return cur + (target - cur) * coeff


class ContactGate:
    """带迟滞的越线检测。持续挤压时，冷却期结束也不重复点火。"""

    def __init__(self):
        self.armed = True
        self.onset = -math.inf

    def sample(self, score, now, since):
        """只接纳本次接触的通道，避免持续横向负载抬高新纵向撞击的力度。"""
        if score < CONTACT_RELEASE_RATIO:
            self.armed = True
        if self.armed and score >= 1.0:
            self.onset = now
            self.armed = False
        return score if self.onset >= since and score >= 1.0 else 0.0


def contact_balance(activity, max_cut):
    """只在悬挂明显偏向单侧时衰减另一侧，保留车身传到对侧的震感。"""
    left, right = activity
    if max(activity) <= SUSP_ACT_IMPACT:
        return 1.0, 1.0
    bias = (left - right) / (left + right)
    cut = max_cut * max(0.0, (abs(bias) - 0.4) / 0.6)
    return (1.0, 1.0 - cut) if bias > 0 else (1.0 - cut, 1.0)


def _soft(x, limit, knee):
    """软膝限幅：膝点以下完全线性，以上用 tanh 平滑趋近 ±limit。

    撞击层要够狠，但直接把波峰切平会产生新的高频杂音（听起来又像「滋啦」），
    所以用一个不含折点的过渡段代替硬削顶。
    """
    ax = x if x >= 0.0 else -x
    if ax <= knee:
        return x
    span = limit - knee
    if span <= 1e-9:
        return limit if x > 0.0 else -limit
    v = knee + span * math.tanh((ax - knee) / span)
    return v if x > 0.0 else -v


def _log_path():
    """极值日志落盘位置：exe/脚本所在目录（打包后 sys.executable 指向 exe）。"""
    base = sys.executable if getattr(sys, "frozen", False) else __file__
    name = "crash_peaks_selftest.log" if TEST_CRASH else "crash_peaks.log"
    return os.path.join(os.path.dirname(os.path.abspath(base)), name)


# ------------------------------------------------------------------ 合成器

def _write_peak(path, line):
    with open(path, "a", encoding="utf-8") as fp:
        if fp.tell() == 0:
            fp.write(time.strftime("# session start %Y-%m-%d %H:%M:%S\n"))
        fp.write(line)


class PeakWriter:
    """设备模式下单独写盘，队列满时丢弃标定数据，绝不等待磁盘。"""

    def __init__(self, capacity=128):
        self.pending = queue.Queue(maxsize=capacity)
        self.stopping = threading.Event()
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, name="peak-log", daemon=True)
        self.thread.start()

    def submit(self, path, line):
        if self.stopping.is_set():
            return
        try:
            self.pending.put_nowait((path, line))
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while not self.stopping.is_set() or not self.pending.empty():
            try:
                item = self.pending.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                _write_peak(*item)
            except OSError:
                self.dropped += 1

    def close(self):
        # 生产者已停止，尽量排空。磁盘失去响应时仍允许程序退出。
        self.stopping.set()
        self.thread.join(timeout=1.0)


class HapticSynth(object):
    """遥测 → 音圈波形。update() 喂 60 Hz 遥测，render() 出 3 kHz 立体声。"""

    # 保留原有实例字典，仅给新增的瞬态状态分配槽位。
    __slots__ = ("__dict__", "__weakref__", "e_crash_hi", "crash_hi_t", "_crs_hi_phase")

    def __init__(self, fs=FS_GEN, cylinders=CYLINDERS, seed=20261202,
                 cutoff_engine=300.0, cutoff_road=110.0, cutoff_slip=170.0,
                 gain=1.0, limit=MASTER_LIMIT, smoothing=0.02, peak_sink=_write_peak,
                 crash_mode="strong"):
        if crash_mode not in CRASH_MODES:
            raise ValueError("未知碰撞模式")
        self.crash_mode = crash_mode
        self.crash_sign = -1.0 if crash_mode == "reverse" else 1.0
        self.crash_left = self.crash_right = 1.0
        self.crash_age = 0
        self.crash_level = 0.0
        self.crash_target = 0.0
        self.crash_strength = 0.0
        self.crash_rise = 1.0 - math.exp(-1.0 / (CRASH_RISE_S * fs))
        self.peak_sink = peak_sink
        # smoothing 是 3 kHz 上逐样本一阶系数：0.02 ≈ 16 ms 时间常数，
        # 正好跟一帧 60 Hz 遥测对齐；给太大会有台阶声，给太慢手感会拖。
        self.fs = fs
        self.cylinders = cylinders
        self.gain = gain
        self.limit = limit
        self.coeff = smoothing

        self.noise = Noise(seed)
        # 全部换成两级级联（12 dB/oct）：一阶在 3 kHz 下漏出的近奈奎斯特能量，
        # 会被 ×16 插值敷衍成可听的沙沙声，这是「滋啦」的主因。
        self.lp_engine = TwoPole(fs, cutoff_engine)
        self.lp_road = [TwoPole(fs, cutoff_road), TwoPole(fs, cutoff_road)]
        self.lp_slip = TwoPole(fs, cutoff_slip)
        self.lp_impact = TwoPole(fs, 150.0)
        self.dc = [DcBlock(fs), DcBlock(fs)]

        # 目标值（由遥测设定）
        self.t_engine = 0.0
        self.t_road = [0.0, 0.0]
        self.t_slip = 0.0
        self.t_impact = 0.0
        self.impact_left = self.impact_right = 1.0
        self.t_shift = 0.0

        # 当前包络
        self.e_engine = 0.0
        self.e_road = [0.0, 0.0]
        self.e_slip = 0.0
        self.e_impact = 0.0
        self.e_crash = 0.0
        self.e_crash_hi = 0.0
        self.crash_hi_t = 0.0
        self._crs_phase = 0.0
        self._crs_hi_phase = 0.0
        self.e_shift = 0.0

        self.phase = 0.0          # 引擎相位
        self.f0 = 0.0
        self.f0_target = 0.0

        self.susp_prev = None
        self.shifter = wt.ShiftDetector()

        self.shift_left = 0       # 换挡还要发几个咔哒
        self.shift_timer = 0.0
        self.g_lon = 0.0
        self._slip_n = 0
        self._imp_phase = 0.0
        self._shf_phase = 0.0
        self.last_impact_t = -1e9     # 冲击不应期，防止一帧一触发变成持续振动
        self.bump_gate = ContactGate()
        self.lat_gate = ContactGate()
        self.lon_gate = ContactGate()
        self.susp_gate = ContactGate()
        self.dv_gate = ContactGate()

        # 统计（自检与单测用）
        self.n_impacts = 0
        self.n_shifts = 0
        self.n_crashes = 0
        self.peak_g = 0.0        # 观测到的最大合成 G（标定用）
        self.peak_dv = 0.0       # 观测到的最大减速（m/s²，标定用）
        self._dv_log_window = {}  # 各模式独立保存 (秒, 已写行数)
        self.speed_prev = None
        self.dv_hist = []        # 最近几帧的减速率，用于算"近期平均"，是判撞的基线
        self._last_valid_t = None  # 最后一帧有效遥测的时间，用来量断流长度
        self._skip_crash = False   # 断流恢复后的第一帧只建基线，不判撞
        self.last_crash_t = -1e9
        self.t_crash = 0.0
        self.n_clipped = 0
        self.peak = 0.0

    def fire_crash(self, strength=1.0):
        """凭空放一次撞击（--test-crash 用，纯排查手段）。"""
        self.crash_left = self.crash_right = 1.0
        self.t_crash = max(self.t_crash, min(1.0, strength))
        self.n_crashes += 1

    def dv_avg(self):
        """近期平均减速率。历史不足时给 1.0，避免刚启动就被比值判定误触。"""
        if len(self.dv_hist) < 2:
            return 1.0
        return sum(self.dv_hist) / float(len(self.dv_hist))

    def _log_peak(self, kind, dv, g_lat, g_lon, susp_rate, speed, now):
        """记录标定数据；每个模式的 dv 样本每秒最多两条，撞击事件不受此限。"""
        mode = TEST_CRASH
        if kind == "dv":
            second = math.floor(now)
            prev_second, count = self._dv_log_window.get(mode, (None, 0))
            if second != prev_second:
                count = 0
            if count >= 2:
                return
        try:
            line = ("%s t=%.3f dv=%.1f g_lat=%.2f g_lon=%.2f susp_rate=%.2f speed=%.1f\n"
                    % (kind, now, dv, g_lat, g_lon, susp_rate, speed * 3.6))
            self.peak_sink(_log_path(), line)
        except OSError:
            return
        if kind == "dv":
            self._dv_log_window[mode] = (second, count + 1)

    # ---------------- 遥测输入

    def update(self, sig, now=None, *, shifted=None):
        """喂一帧 to_signals() 的结果。sig 为 None 表示无遥测 → 逐渐静音。"""
        if now is None:
            now = time.monotonic()
        # 空帧只让包络淡出。微分的两端都必须是有效遥测。
        dt = None if self._last_valid_t is None else now - self._last_valid_t
        if sig is None:
            self.t_engine = self.t_slip = 0.0
            self.t_road = [0.0, 0.0]
            if dt is not None and dt >= GAP_RESET_S:
                self._skip_crash = True
            return

        reset = self._skip_crash or (dt is not None and not 0 < dt < GAP_RESET_S)
        if reset:
            self.speed_prev = self.susp_prev = None
            self.dv_hist.clear()
            self.t_road = [0.0, 0.0]
            for gate in (self.bump_gate, self.lat_gate, self.lon_gate, self.susp_gate, self.dv_gate):
                gate.armed = True
                gate.onset = -math.inf
            if dt <= 0:
                self.last_crash_t = self.last_impact_t = -1e9
        self._skip_crash = False
        self._last_valid_t = now

        rpm = float(sig.get("rpm") or 0.0)
        ratio = float(sig.get("rpm_ratio") or 0.0)
        pedal = float(sig.get("pedal") or 0.0) / 255.0

        # 引擎：基频随转速，幅度看油门与转速
        self.f0_target = rpm / 60.0 * (self.cylinders / 2.0)
        load = 0.25 + 0.75 * min(1.0, ratio)
        self.t_engine = min(1.0, (0.35 + 0.65 * pedal) * load)

        # 路面：四轮悬挂行程变化率 → 左右两侧各自活跃度
        susp = sig.get("susp") or [0.0, 0.0, 0.0, 0.0]
        speed = max(0.0, float(sig.get("speed_kmh") or 0.0)) / 3.6
        act = [0.0, 0.0]
        if self.susp_prev is not None:
            # susp 顺序 FL,FR,RL,RR（wrc_telemetry.WHEEL_ORDER）
            d = [abs(susp[i] - self.susp_prev[i]) / dt for i in range(4)]
            act[0] = (d[0] + d[2]) / 2.0      # 左侧 FL+RL
            act[1] = (d[1] + d[3]) / 2.0      # 右侧 FR+RR
            speed_gate = min(1.0, speed / 12.0)   # 静止时不该有路面震
            for i in (0, 1):
                # 小幅行程保留原斜率，重颠簸平滑逼近上限。
                x = act[i] * 0.55 / 1.6
                self.t_road[i] = 1.6 * x / math.hypot(1.0, x) * speed_gate
        self.susp_prev = list(susp)

        # 打滑：轮速 − 车速 的超出量
        excess = 0.0
        if sig.get("wheel_valid", True):
            for w in sig.get("wheel_speed") or ():
                excess = max(excess, w * WHEEL_RADIUS_M - speed)
        self.t_slip = 0.0 if excess <= SLIP_EXCESS_MS else min(1.0, (excess - SLIP_EXCESS_MS) / 6.0)

        if not reset:
            self._update_contact(sig, speed, act, now, dt)
        self.speed_prev = speed

        # 实时模式消费已确认的换挡，离线回放使用相同的去抖规则。
        if shifted is None and sig.get("gear") is not None:
            shifted = self.shifter.update(sig["gear"], now)
        if shifted:
            self.shift_left = SHIFT_CLICKS
            self.shift_timer = 0.0
            self.n_shifts += 1

        self.g_lon = float(sig.get("g_lon") or 0.0)

    def _update_contact(self, sig, speed, act, now, dt):
        """每次接触立即起振，同一碰撞的后续遥测只允许增强。"""
        g_lat = abs(float(sig.get("g_lat") or 0.0))
        g_lon = abs(float(sig.get("g_lon") or 0.0))
        self.peak_g = max(self.peak_g, math.hypot(g_lat, g_lon))
        susp_peak = max(act)
        dv = dv_score = 0.0
        # 重刹车是持续减速。普通骤降需明显高于近期基线，大幅骤降直接通过。
        if self.speed_prev is not None and dt > 1e-4:
            dv = (self.speed_prev - speed) / dt
            self.peak_dv = max(self.peak_dv, dv)
            if dv >= CRASH_DV_MIN * 0.5:
                self._log_peak("dv", dv, g_lat, g_lon, susp_peak, speed, now)
            if dv >= CRASH_DV_HARD or dv >= CRASH_DV_RATIO * self.dv_avg():
                dv_score = dv / CRASH_DV_MIN
            self.dv_hist.append(dv)
            if len(self.dv_hist) > 6:
                self.dv_hist.pop(0)

        # 各通道必须逐帧推进，持续横向挤压不应挡住一次新的速度骤降。
        age = now - self.last_crash_t
        since = self.last_crash_t if age <= CRASH_MERGE_S else now
        bump = self.bump_gate.sample(susp_peak / SUSP_ACT_IMPACT, now, now)
        susp_score = self.susp_gate.sample(susp_peak / CRASH_SUSP_RATE, now, since)
        score = max(susp_score, self.lat_gate.sample(g_lat / CRASH_G_LAT, now, since),
                    self.lon_gate.sample(g_lon / CRASH_G_LON, now, since),
                    self.dv_gate.sample(dv_score, now, since))
        new_hit = score >= 1.0 and age >= CRASH_REFRACTORY
        if new_hit or (age <= CRASH_MERGE_S and score >= 1.0):
            compression = 1.0 - math.exp(-CRASH_STRENGTH_K * (score - 1.0))
            strength = CRASH_STRENGTH_MIN + (1.0 - CRASH_STRENGTH_MIN) * compression
            if new_hit:
                kind = "SUSP" if score == susp_score else "CRASH"
                self._log_peak(kind, dv, g_lat, g_lon, susp_peak, speed, now)
                self.last_crash_t = now
                self.n_crashes += 1
            if new_hit or strength > self.crash_strength:
                self._set_collision(strength, act, new_hit)

        # 同帧只发一个 55 Hz 脉冲。越过普通门槛的冲击按悬挂速率渐强。
        if (new_hit or bump) and now - self.last_impact_t >= IMPACT_REFRACTORY:
            if new_hit:
                self.t_impact = self.crash_strength
                self.impact_left, self.impact_right = self.crash_left, self.crash_right
            else:
                self.t_impact = susp_peak / math.hypot(IMPACT_RATE_SPAN, susp_peak)
                self.impact_left, self.impact_right = contact_balance(act, 0.65)
            self.last_impact_t = now
            self.n_impacts += 1

    def _set_collision(self, strength, act, new_hit):
        if new_hit or self.t_crash > 0:
            # 尚未渲染的同一批遥测，可以直接替换为最强的一帧。
            self.t_crash = strength
            if self.crash_mode != "classic":
                self.crash_left, self.crash_right = contact_balance(act, 0.30)
            if not new_hit and self.t_impact:
                self.t_impact = strength
                self.impact_left, self.impact_right = self.crash_left, self.crash_right
        elif self.crash_mode != "classic":
            # 已起振时保留方向、相位与起振时刻，防止重新点火产生接缝。
            self.crash_target = strength ** CRASH_LEVEL_EXP
        self.crash_strength = strength

    # ---------------- 波形生成

    def render(self, n):
        """生成 n 个 3 kHz 立体声帧，返回交错列表 [L,R,L,R,...]。"""
        out = [0.0] * (n * 2)
        fs = float(self.fs)
        c = self.coeff
        decay_impact = math.exp(-1.0 / (0.075 * fs))    # 75 ms
        decay_shift = math.exp(-1.0 / (0.025 * fs))     # 25 ms：给 120 Hz 留够周期，频谱更集中
        enhanced = self.crash_mode != "classic"
        decay_crash = math.exp(-1.0 / (CRASH_LOW_TAU * fs))   # 低频体：时间常数见 CRASH_LOW_TAU
        decay_crash_hi = math.exp(-1.0 / (CRASH_HI_TAU * fs))  # 高频瞬态
        soft_knee = self.limit * 0.85                   # 软膝起点
        dt = 1.0 / fs

        o = 0
        peak = self.peak
        clipped = 0
        for _ in range(n):
            # --- 包络平滑
            if self.t_impact > 0.0:          # 冲击是脉冲：直接点火，之后自己衰减
                self.e_impact = self.t_impact
                self.t_impact = 0.0
            if self.t_crash > 0.0:           # 低频体与高频瞬态同时点火
                self.e_crash = self.e_crash_hi = self.t_crash
                if enhanced:
                    # 首次触发从零相位出发。适度抬高较弱撞击，保留力度分级。
                    self._crs_phase = self._crs_hi_phase = 0.0
                    self.crash_target = self.crash_level = self.t_crash ** CRASH_LEVEL_EXP
                    self.crash_age = 0
                    self.e_crash = self.e_crash_hi = self.crash_level
                self.crash_hi_t = CRASH_HI_BOOST_T
                self.t_crash = 0.0
            self.e_engine = smooth(self.e_engine, self.t_engine, c)
            self.e_road[0] = smooth(self.e_road[0], self.t_road[0], c)
            self.e_road[1] = smooth(self.e_road[1], self.t_road[1], c)
            self.e_slip = smooth(self.e_slip, self.t_slip, c * 1.6)
            self.f0 = smooth(self.f0, self.f0_target, c * 0.5)

            # --- 引擎：基频 + 谐波
            eng = 0.0
            if self.e_engine > 1e-4 and self.f0 > 1e-3:
                f_use = engine_frequency(self.f0)
                ph = self.phase * 2.0 * math.pi
                for k in range(1, ENGINE_HARMONICS + 1):
                    eng += math.sin(ph * k) / (k ** 1.3)
                eng *= self.e_engine * 0.9
                self.phase += f_use * dt
                if self.phase >= 1.0:
                    self.phase -= 1.0
            eng = self.lp_engine.process(eng)

            # --- 路面：白噪过低通，左右各自包络
            nz = self.noise.next()
            road_l = self.lp_road[0].process(nz) * self.e_road[0] * 3.0
            road_r = self.lp_road[1].process(-nz) * self.e_road[1] * 3.0

            # --- 打滑：更亮的摩擦噪声 + 25 Hz 颤动
            sl = self.lp_slip.process(nz * 0.7) * self.e_slip * 2.2
            trem = 0.6 + 0.4 * math.sin(2.0 * math.pi * 25.0 * dt * self._slip_n)
            self._slip_n += 1

            # --- 冲击：55 Hz 衰减脉冲
            imp = 0.0
            if self.e_impact > 1e-4:
                self._imp_phase += 55.0 * dt
                imp = math.sin(2.0 * math.pi * self._imp_phase) * self.e_impact
                self.e_impact *= decay_impact
            imp = self.lp_impact.process(imp)

            # --- 撞击：低频体提供重击，高频瞬态提供短促起音。
            crs = 0.0
            if self.e_crash > 0.0:
                self._crs_phase = (self._crs_phase + CRASH_LOW_HZ * dt) % 1.0
                crs = math.sin(2.0 * math.pi * self._crs_phase) * CRASH_LOW_AMP * self.e_crash
                if enhanced:
                    # 保持重击的主体，给瞬态留出余量，不靠持续限幅增大震感。
                    crs *= CRASH_BODY_GAIN
                    self.crash_age += 1
                    if self.crash_target > self.crash_level:
                        rise = (self.crash_target - self.crash_level) * self.crash_rise
                        self.crash_level += rise
                        self.e_crash_hi += rise
                        self.e_crash = self.crash_level
                    # 擦碰缩短主体和尾音；重撞仍为 90 ms 保持 + 240 ms 释放。
                    duration = CRASH_RELEASE * (0.35 + 0.65 * self.crash_level)
                    release = (self.crash_age * dt - CRASH_HOLD * self.crash_level) / duration
                    if release >= 1.0:
                        self.e_crash = 0.0
                    elif release > 0.0:
                        self.e_crash = self.crash_level * (0.5 + 0.5 * math.cos(math.pi * release))
                else:
                    self.e_crash *= decay_crash
                    if self.e_crash < CRASH_TAIL_FLOOR:
                        self.e_crash = 0.0
            if self.e_crash_hi > 0.0:
                self._crs_hi_phase = (self._crs_hi_phase + CRASH_HI_HZ * dt) % 1.0
                hi = (math.sin(2.0 * math.pi * self._crs_hi_phase) * CRASH_HI_AMP
                      + self.noise.next() * CRASH_HI_NOISE) * self.e_crash_hi
                if enhanced:
                    hi *= 0.65
                crs += hi * (CRASH_HI_BOOST if self.crash_hi_t > 0.0 else 1.0)
                self.e_crash_hi *= decay_crash_hi
                if self.e_crash_hi < 1e-2:
                    self.e_crash_hi = 0.0
            if self.crash_hi_t > 0.0:
                self.crash_hi_t -= dt
                if self.crash_hi_t < 1e-12:  # 消除浮点余量，避免多增强一帧
                    self.crash_hi_t = 0.0

            # --- 换挡：连续咔哒
            shf = 0.0
            if self.e_shift > 1e-4:
                # 咔哒基频 72 → 120 Hz：18 ms 的脉冲只能容纳 1.3 个 72 Hz 周期，
                # 脉冲越短频谱越宽，能量向下摊到 33–40 Hz（实测 <40 Hz 占 62.8%），
                # 那正是音圈推不动的区间，推不动就成机械噪声＝手柄发「滋啦」。
                self._shf_phase += 120.0 * dt
                shf = (math.sin(2.0 * math.pi * self._shf_phase) * 0.7
                       + self.noise.next() * 0.15) * self.e_shift
                self.e_shift *= decay_shift
                if self.e_shift < 1e-2:
                    self.e_shift = 0.0
            if self.shift_left > 0:
                self.shift_timer += dt
                # 咔哒间隔决定脉冲串的调制频率：20 ms 间隔的调制落在 50 Hz 以下，
            # 正好是音圈推不动的区间（实测 24.5% 的能量在 40 Hz 以下），
            # 推不动就变成机械噪声，听感是手柄发「滋啦」。压到 12 ms 后调制约 83 Hz，
            # 进入音圈能跟的频段，咔哒该有的机械感还在。
            if self.shift_timer >= SHIFT_CLICK_GAP:
                    self.shift_timer = 0.0
                    self.shift_left -= 1
                    self.e_shift = 1.0

            # --- 混音
            # 撞击瞬间把常态层压下去（duck）：只为把撞击推得更响是不够的，
            # 之前常态就顶在限幅上，撞击加进去只是从 0.99 变成 1.00，手上分不出来。
            crash_duck = 1.0 - CRASH_DUCK * self.e_crash
            if crash_duck < 0.2:
                crash_duck = 0.2
            # 换挡也走 duck：单靠抬权重会让五连咔哒叠上常态层、穿进 0.85 软膝，
            # 削平就是宽频杂音（听感「滋啦」）。改成换挡时让常态层退到 40%，
            # 换挡自身只受撞击 duck 影响，不被自己的 duck 压掉。
            shift_duck = 1.0 - SHIFT_DUCK * min(1.0, self.e_shift)
            if shift_duck < 0.2:
                shift_duck = 0.2
            duck = crash_duck * shift_duck
            base = ((W_ENGINE * eng + W_SLIP * sl * trem) * duck
                    + W_SHIFT * shf * crash_duck)
            # 仅反转右侧碰撞层，保留引擎、换挡、路面和打滑的原始相位。
            left = (base + self.crash_left * W_CRASH * crs
                    + (W_ROAD * road_l + self.impact_left * W_IMPACT * imp) * duck)
            right = (base + self.crash_sign * self.crash_right * W_CRASH * crs
                     + (W_ROAD * road_r + self.impact_right * W_IMPACT * imp) * duck)
            l = self.dc[0].process(left * self.gain * MIX_GAIN)
            r = self.dc[1].process(right * self.gain * MIX_GAIN)
            # 软膝限幅：0.85 以下完全线性，之上平滑压到 ±limit。
            # 撞击层必须够狠，但硬削顶会产生新的杂音，所以用 tanh 过渡代替直接切平。
            if l > soft_knee or l < -soft_knee:
                l = _soft(l, self.limit, soft_knee)
                clipped += 1
            if r > soft_knee or r < -soft_knee:
                r = _soft(r, self.limit, soft_knee)
                clipped += 1
            if abs(l) > peak:
                peak = abs(l)
            if abs(r) > peak:
                peak = abs(r)
            out[o] = l
            out[o + 1] = r
            o += 2
        self.peak = peak
        self.n_clipped += clipped
        return out


class TwoPole(object):
    """两级一阶级联（12 dB/oct）。3 kHz 生成率下必须够陡，
    否则残留的近奈奎斯特能量会在 ×16 插值时敷衍成 2~4 kHz 的「滋啦」声。"""

    __slots__ = ("s1", "s2")

    def __init__(self, fs, cutoff):
        self.s1 = OnePole(fs, cutoff)
        self.s2 = OnePole(fs, cutoff)

    def process(self, x):
        return self.s2.process(self.s1.process(x))


class DcBlock(object):
    """一阶高通（DC 阻断）。音圈对超低频只能「噗噗」响、跟不动，
    而包络与冲击会带来慢变偏置，直接把线圈顶偏——既不出震感又出噪声。
    截止 35 Hz：低于此频段的能量对触觉没贡献，只会烧行程。"""

    __slots__ = ("a", "y", "x1")

    def __init__(self, fs, cutoff=35.0):
        self.a = 1.0 / (1.0 + 2.0 * math.pi * cutoff / fs)
        self.y = 0.0
        self.x1 = 0.0

    def process(self, x):
        self.y = self.a * (self.y + x - self.x1)
        self.x1 = x
        return self.y


def upsample(interleaved, factor=UPSAMPLE):
    """Catmull-Rom 三次插值到 48 kHz。

    线性插值的第一镜像只有约 −13 dB，对噪声类信号会漏出一片 1.5~4 kHz 的沙沙声；
    三次核在同样倍率下把镜像压到 −40 dB 以下，听感干净得多。
    """
    return _interpolate(interleaved, factor, 0, len(interleaved) // 2)


class StreamingUpsampler:
    """保留一个历史点，推迟最后两段，等下一块提供插值右邻点。"""

    def __init__(self, factor=UPSAMPLE):
        self.factor = factor
        self.tail = []

    def process(self, block):
        data = self.tail + list(block)
        if len(data) % 2:
            raise ValueError("需要交错的左右声道")
        # 首块左边界复制首点；之后尾部三帧中的第一帧已经输出。
        start = int(len(self.tail) == 6)
        stop = max(start, len(data) // 2 - 2)
        self.tail = data[-6:]
        return _interpolate(data, self.factor, start, stop)

    def flush(self):
        data, self.tail = self.tail, []
        return _interpolate(data, self.factor, int(len(data) == 6), len(data) // 2)


def _interpolate(interleaved, factor, start, stop):
    n = len(interleaved) // 2
    left = interleaved[0::2]
    right = interleaved[1::2]
    out = [0.0] * ((stop - start) * factor * 2)
    for ch, c in ((0, left), (1, right)):
        o = ch
        for i in range(start, stop):
            p0 = c[i - 1] if i > 0 else c[0]
            p1 = c[i]
            p2 = c[i + 1] if i + 1 < n else c[-1]
            p3 = c[i + 2] if i + 2 < n else c[-1]
            d1 = -p0 + p2
            d2 = 2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3
            d3 = -p0 + 3.0 * p1 - 3.0 * p2 + p3
            two_p1 = 2.0 * p1
            lo = p1 if p1 < p2 else p2
            hi = p2 if p1 < p2 else p1
            for k in range(1, factor + 1):
                t = k / float(factor)
                t2 = t * t
                v = 0.5 * (two_p1 + d1 * t + d2 * t2 + d3 * t2 * t)
                # 夹在本段两端样本之间：三次核在端点会过冲，过冲会白吃限幅余量
                if v < lo:
                    v = lo
                elif v > hi:
                    v = hi
                out[o] = v
                o += 2
    return out


# ------------------------------------------------------------------ WAV 读写（4 声道：1/2 喇叭，3/4 音圈）

def write_device_wav(path, interleaved_stereo, fs=FS_OUT):
    """按真实写入格式存：4 声道 16-bit，声道 1/2 静音，3/4 放触觉。"""
    frames = len(interleaved_stereo) // 2
    buf = bytearray()
    for i in range(frames):
        h = interleaved_stereo[2 * i]
        hr = interleaved_stereo[2 * i + 1]
        buf += struct.pack("<hhhh", 0, 0, _s16(h), _s16(hr))
    with wave.open(path, "wb") as w:
        w.setnchannels(4)
        w.setsampwidth(2)
        w.setframerate(fs)
        w.writeframes(bytes(buf))
    return frames


def write_preview_wav(path, interleaved_stereo, fs=FS_OUT):
    """两声道试听版：普通播放器能直接放（4 声道文件的前两声道是静音，听不出东西）。"""
    frames = len(interleaved_stereo) // 2
    buf = bytearray()
    for i in range(frames):
        buf += struct.pack("<hh", _s16(interleaved_stereo[2 * i]),
                           _s16(interleaved_stereo[2 * i + 1]))
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(fs)
        w.writeframes(bytes(buf))
    return frames


def _s16(v):
    x = int(round(v * 32767.0))
    return 32767 if x > 32767 else (-32768 if x < -32768 else x)


def read_device_wav(path):
    with wave.open(path, "rb") as w:
        ch = w.getnchannels()
        n = w.getnframes()
        raw = w.readframes(n)
    vals = struct.unpack("<%dh" % (n * ch), raw)
    return ch, n, vals


def goertzel(samples, freq, fs=FS_OUT):
    """单频功率（不依赖 numpy），用来验基频对不对。"""
    k = 2.0 * math.cos(2.0 * math.pi * freq / fs)
    s1 = s2 = 0.0
    for x in samples:
        s0 = x + k * s1 - s2
        s2, s1 = s1, s0
    return (s1 * s1 + s2 * s2 - k * s1 * s2) / max(1, len(samples)) ** 2


# ------------------------------------------------------------------ 离线全链路

def run_offline(seconds=12.0, gain=1.0, path=None, preview=None):
    """假驾驶数据 → parse → to_signals → 合成 → 4 声道 WAV。不需要手柄/共享内存。"""
    import mock_patch

    synth = HapticSynth(gain=gain)
    per_frame = FS_GEN // 60                     # 每帧遥测对应 50 个低率样本
    total_frames = int(seconds * 60)
    low = []
    for i in range(total_frames):
        t = i / 60.0
        frame = wt.parse(mock_patch.build_frame(t, i))
        sig = wt.to_signals(frame, pedal=int(255 * min(1.0, 0.3 + 0.7 * (i % 60) / 60.0)),
                            brake=0)
        synth.update(sig, now=i / 60.0)
        low.extend(synth.render(max(1, per_frame)))
        if i % 60 == 0 and path is not None:
            sys.stdout.write(".")
            sys.stdout.flush()
    out = upsample(low)
    stats = {
        "seconds": len(out) / 2 / FS_OUT,
        "peak": round(synth.peak, 4),
        "clipped_samples": synth.n_clipped,
        "impacts": synth.n_impacts,
        "shifts": synth.n_shifts,
        "frames": len(out) // 2,
    }
    if path:
        write_device_wav(path, out)
    if preview:
        write_preview_wav(preview, out)
    return out, stats


def analyze(path):
    ch, n, vals = read_device_wav(path)
    if ch != 4:
        print("声道数不对：%d（应为 4）" % ch)
        return 8
    spk = [vals[i * 4 + 0] for i in range(n)] + [vals[i * 4 + 1] for i in range(n)]
    h_l = [vals[i * 4 + 2] / 32768.0 for i in range(n)]
    h_r = [vals[i * 4 + 3] / 32768.0 for i in range(n)]
    peak_spk = max((abs(v) for v in spk), default=0)
    peak_h = max(max(abs(v) for v in h_l), max(abs(v) for v in h_r))
    rms_h = math.sqrt(sum(v * v for v in h_l) / max(1, n))
    print("文件：%s" % path)
    print("  声道数 %d，帧数 %d（%.2f 秒）" % (ch, n, n / float(FS_OUT)))
    print("  声道 1/2 峰值：%d  %s" % (peak_spk, "OK 静音" if peak_spk == 0 else "!! 不该有内容"))
    print("  声道 3/4 峰值：%.4f  RMS：%.4f  %s"
          % (peak_h, rms_h, "OK 有内容" if peak_h > 0.01 else "!! 几乎是静音"))
    # 主频：在 60~300 Hz 里找能量最大值（引擎基频应落在这里）
    best = max(range(60, 301, 5), key=lambda f: goertzel(h_l[:min(n, FS_OUT)], f))
    print("  60~300 Hz 内能量峰：%d Hz（引擎基频应随转速变化）" % best)
    return 0


def selftest():
    print("B1 合成器自检（零依赖，无需手柄）")
    synth = HapticSynth()
    # 静止怠速
    sig_idle = {"rpm": 900.0, "rpm_max": 8000.0, "rpm_ratio": 0.11, "pedal": 0,
                "susp": [0.5, 0.5, 0.5, 0.5], "speed_kmh": 0.0,
                "wheel_speed": [0.0, 0.0, 0.0, 0.0], "gear": 1, "g_lon": 0.0}
    synth.update(sig_idle, now=0.0)
    low = synth.render(FS_GEN)
    print("  怠速 1 秒：基频目标 %.1f Hz，峰值 %.4f" % (synth.f0_target, synth.peak))
    out = upsample(low)
    for f in (30, 60, 100, 200):
        print("    %3d Hz 能量：%.2e" % (f, goertzel(out[:FS_OUT], f)))
    print("")
    print("全链路（假驾驶数据 6 秒）：")
    out2, stats = run_offline(6.0)
    print("")
    print("  %s" % stats)
    return 0


def run_device(seconds=0.0, gain=1.0, telemetry=None, frame_source=None, crash_mode="strong"):
    """真机：遥测 → 合成 → 写 DualSense 3/4 声道。需要 soundcard。

    telemetry 传 dr2_telemetry 时改走原生 UDP 源；缺省仍读 WRC 共享内存，
    行为与改造前完全一致。换挡检测与踏板仍复用 wrc_telemetry 的通用实现
    （两者只依赖 gear 值与手柄状态，与遥测数据源无关）。

    frame_source 用于 UDP 源：端口只能被一个 socket 绑定，主循环独占 reader，
    本函数从共享帧槽取最新帧，不要再开第二个 UdpReader。
    """
    try:
        import numpy  # noqa: F401
        import soundcard
    except Exception as exc:            # noqa: BLE001
        print("设备层不可用：%s" % exc)
        print("安装：pip install soundcard numpy")
        return 2

    import haptics_audio as ha
    spk = ha.find_haptic_endpoint(soundcard)
    if spk is None:
        print("没找到 4 声道端点（DualSense 未接 / 未走 USB）。先 python haptics_audio.py --list")
        return 3
    print("输出端点：%s（%s 声道）" % (spk.name, spk.channels))

    tm = telemetry or wt
    # UDP 端口只能被一个 socket 绑定，主循环会把自己的帧槽传进来共用；
    # 没传时才自己开数据源（WRC 共享内存可多进程读，不受此限）。
    reader = frame_source if frame_source is not None else (
        tm.UdpReader() if hasattr(tm, "UdpReader") else tm.ShmReader())
    shifter = wt.ShiftDetector()
    stream = StreamingUpsampler()
    t0 = time.monotonic()
    frames_written = 0
    last_test = -1e9
    frame_cursor = None                      # 单调时间戳游标：每帧按 pdt 前进，不倒退、不压缩
    block = FS_GEN // 60                     # 50 样本 ≈ 16.7 ms，跟遥测同拍
    # 关键：设备缓冲给到 4 块（约 67 ms）。之前按 16.7 ms 一块喂，主线程一抖就欠载，
    # 欠载的表现就是「滋啦滋啦」的掉音，同时把震感削掉——缓冲太小是罪魁。
    device_blocks = 4
    writer = PeakWriter()
    try:
        synth = HapticSynth(gain=gain, peak_sink=writer.submit, crash_mode=crash_mode)
        with spk.player(samplerate=FS_OUT, channels=4,
                        blocksize=block * UPSAMPLE * device_blocks) as play:
            while True:
                now = time.monotonic()
                if TEST_CRASH and (now - last_test) >= 2.5:
                    synth.fire_crash(1.0)
                    last_test = now
                    print("测试撞击：已触发一次（现场听感用）", flush=True)
                # 帧槽可能一次攒了多帧（主循环 60 Hz 读 79.8 Hz 的源，一轮排空几包）。
                # 只取最新一帧会把中间帧的换挡与撞击丢掉——瞬时事件没有第二次机会。
                drain_fn = getattr(reader, "drain", None)
                batch = drain_fn() if callable(drain_fn) else None
                if not isinstance(batch, (list, tuple)):
                    batch = None
                if batch is None:
                    frame = reader.read()
                    batch = [] if frame is None else [frame]
                if not batch:
                    synth.update(None, now)
                    frame_cursor = None
                else:
                    # 一批可能攒了多帧（主循环 60 Hz 读 79.8 Hz 的源，一轮排空几包）。
                    # 用单调游标给每帧派时间戳，间隔恒为真实遥测周期 pdt：
                    #   · 整批共用一个 now → dt 撞到 1 ms 下限；
                    #   · 按 now 均分 → 积压时 dt 被压到 4 ms；
                    #   · 从 now 往前倒推 → 跨批时间倒流。
                    # 这三种都会把 |Δsusp|/dt 与 Δspeed/dt 放大数倍，
                    # 实测把低速过坎（车速 20 km/h、susp_rate 30~78）误判成撞墙 11 次。
                    pdt = getattr(reader, "packet_dt", 0.0)
                    pdt = float(pdt) if isinstance(pdt, (int, float)) else 0.0
                    if pdt <= 0.0:
                        times = [now] * len(batch)
                    else:
                        if frame_cursor is None or frame_cursor < now - 1.0:
                            frame_cursor = now - (len(batch) - 1) * pdt
                        times = []
                        for _ in batch:
                            times.append(frame_cursor)
                            frame_cursor += pdt
                    for frame, t_i in zip(batch, times):
                        sig = tm.to_signals(frame, *wt.pad_pedals(_pad()))
                        shifted = shifter.update(sig["gear"], t_i)
                        synth.update(sig, t_i, shifted=shifted)
                low = synth.render(block)
                STATUS["crashes"] = synth.n_crashes
                STATUS["peak_g"] = synth.peak_g
                STATUS["peak_dv"] = synth.peak_dv
                up = stream.process(low)
                finished = seconds and (now - t0) >= seconds
                if finished:
                    up.extend(stream.flush())
                # 4 声道交错：1/2 静音，3/4 触觉
                out = []
                for i in range(0, len(up), 2):
                    out.extend((0.0, 0.0, up[i], up[i + 1]))
                play.play(numpy.asarray(out, dtype=numpy.float32).reshape(-1, 4),
                          samplerate=FS_OUT)
                frames_written += block
                if finished:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        writer.close()
        close = getattr(reader, "close", None)
        if close is not None:
            close()
    dur = max(1e-6, time.monotonic() - t0)
    print("结束：%.1f 秒，冲击 %d 次，换挡 %d 次，峰值 %.3f"
          % (dur, synth.n_impacts, synth.n_shifts, synth.peak))
    return 0


_DPAD = None


def _pad():
    """真机模式下的手柄对象；没有 pydualsense 时返回空壳（踏板视为 0）。"""
    global _DPAD
    if _DPAD is not None:
        return _DPAD
    try:
        import pydualsense
        _DPAD = pydualsense.pydualsense()
        _DPAD.init()
    except Exception:                   # noqa: BLE001

        class _Stub(object):
            class state(object):
                R2 = 0
                L2 = 0
        _DPAD = _Stub()
    return _DPAD


def main():
    ap = argparse.ArgumentParser(description="DualSense 音圈触觉（B1 遥测合成）")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--wav", metavar="路径", help="离线生成 4 声道 WAV")
    ap.add_argument("--preview", metavar="路径", help="同时导出两声道试听版 WAV")
    ap.add_argument("--analyze", metavar="路径", help="验证 WAV：1/2 静音、3/4 有内容")
    ap.add_argument("--device", action="store_true", help="真机写音圈（需 soundcard）")
    ap.add_argument("-s", "--seconds", type=float, default=12.0)
    ap.add_argument("--gain", type=float, default=1.0)
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if args.analyze:
        return analyze(args.analyze)
    if args.device:
        return run_device(0.0 if args.seconds <= 0 else args.seconds, gain=args.gain)
    if args.wav:
        out, stats = run_offline(args.seconds, gain=args.gain, path=args.wav,
                                 preview=args.preview)
        print("")
        print("已写 %s：%s" % (args.wav, stats))
        if args.preview:
            print("试听版：%s（两声道，普通播放器能直接放）" % args.preview)
        return 0
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
