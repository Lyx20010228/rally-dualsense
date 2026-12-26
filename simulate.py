# -*- coding: utf-8 -*-
"""DualSense 自适应扳机。run.py 接入遥测，单独运行时使用模拟引擎。

Feel parameters and the effect-priority chain are taken from the reference
implementation HamzaYslmn/Forza-Horizon-DualSense-Python
(src/modules/config/settings.py and src/modules/forzahorizon/effects.py),
which is the de-facto tuned standard for racing adaptive triggers.

Force domain is raw 0..255 (NOT 0..100).
R2 effect priority, loudest wins:
    1. gear-shift burst   - one-shot on every shift
    2. wheel slip         - resistance withdrawn, only weak pulses left
    3. rev-limiter buzz   - rpm/max_rpm above REV_RATIO
    4. throttle resistance- progressive pedal curve with grip feedback
L2:
    brake resistance ramps with pedal travel (18 -> 80)
    wheel lock -> ABS catch-and-release at ABS_HZ (GT7-style), not a constant buzz

力度曲线在缩放成 HID 字节之前计算。预警与抓地恢复由 TelemetryState 驱动。
"""
import os, sys, time
from pydualsense import pydualsense, TriggerModes

TRIGGER_FORCE_SCALE = 0.70

# ---- R2 throttle resistance (raw 0..255 domain) ----
ACCEL_DEADZONE     = 50      # ignore pedal byte below this
THROTTLE_BASELINE  = 1       # force at deadzone exit
THROTTLE_MAX_FORCE = 8       # force just before the end wall
THROTTLE_CURVE     = 1.4     # 默认 70% 量化后，半油门 2、四分之三 3、到底 5
SLIP_RELIEF        = 0.60    # 滑移到达门槛时，连续阻力退到约四成
WALL_AT            = 250     # byte treated as full throttle

# ---- L2 brake resistance ----
BRAKE_BASELINE     = 18
BRAKE_MAX_FORCE    = 80
BRAKE_CURVE        = 2.2     # 前段轻，保留后段加压空间
LOCK_RELIEF        = 0.24    # 抱死前先轻微松动，留出与 ABS 的反差

# ---- gear-shift burst ----
SHIFT_FREQ         = 10
SHIFT_AMP          = 255
SHIFT_SCALE_FLOOR  = 0.55  # 换挡力度的缩放下限：换挡是离散事件，必须明显高于常态阻力，
                           # 但不该固定满幅——扳机整体降力度后，255 会变成「猛顶」
SHIFT_MS           = 140.0   # 换挡脉冲时长：DR2 一次换挡动作约 200ms，100ms 只盖到一半
SHIFT_HOLD_MS      = 40.0    # 保留第一下，剩余时间平滑松开

# ---- rev-limiter buzz ----
REV_RATIO          = 0.93    # fraction of max rpm that fires the buzz
REV_FREQ           = 30
REV_AMP            = 12
REV_HOLD_MS        = 120.0

# ---- 车轮打滑：右扳机撤掉阻力，只留低阻力脉冲 ----
# 打滑时油门扳机不该还有"负载感"——那是牵引力还在的错觉。
# rigid_pulse：阻力在 0 与 SLIP_PULSE_FORCE 之间高频率开关，几乎自由但一阵阵顶手。
# vibrate    ：改用扳机马达低幅度震动（Pulse_B），阻力彻底为零。
SLIP_STYLE         = "rigid_pulse"
SLIP_PULSE_HZ      = 14      # 低阻力脉冲频率
SLIP_PULSE_DUTY    = 0.45    # 高电平（有阻力）占空比
SLIP_PULSE_FORCE   = 6       # 脉冲时的阻力，0~255 域里属极轻
SLIP_FREQ          = 22      # vibrate 风格用
SLIP_AMP           = 16

# ---- 车轮抱死：ABS 式 catch-and-release ----
# 参照 GT7 的做法：不是恒定震，而是抓—放—抓—放的节律，让手上读出"抓地力边界"。
ABS_HZ             = 15      # 每秒抓放次数（真车 ABS 约 10~15 Hz）
ABS_DUTY           = 0.45    # "抓"的占空比
ABS_RELEASE_RATIO  = 0.12    # "放"的那一瞬只剩这个比例的阻力
BRAKE_DEADZONE     = 20      # 刹车字节死区
# 可读到刹车开度时始终要求踩下。此开关只控制信号缺失时是否禁用 ABS。
ABS_REQUIRES_BRAKE = False

# ---- engine simulator (placeholder for real telemetry) ----
IDLE_RPM           = 1000
MAX_RPM            = 7500
GEAR_SECONDS       = 3.0     # time from low to redline in one gear
GEAR_TOP           = 6
RPM_RATIO_LOW      = 0.42    # rpm right after a shift
ACCEL_LOW          = 60      # pedal byte right after a shift
UPDATE_HZ          = 60

MODE_RIGID   = TriggerModes.Rigid       # 0x01 static resistance
MODE_VIBRATE = TriggerModes.Pulse_B     # 0x06 simple vibration (freq, amp)


def ramp(value, deadzone, baseline, max_force, curve, ceiling):
    """deadzone..ceiling -> baseline..max_force, curve = exponent."""
    if value < deadzone:
        return baseline
    r = min(1.0, (value - deadzone) / max(1.0, ceiling - deadzone))
    return baseline + (max_force - baseline) * (r ** curve)


def pulse_high(now, hz, duty):
    """节律门：返回 True 表示处在"用力/抓"的半周期。

    抱死与打滑都靠它把恒定值变成一阵阵的节律——手上读得出边界，
    而不是一团糊住的持续震动。60 Hz 下发报告足够表现 15 Hz。
    """
    # 消除大单调时钟相减在整周期边界产生的浮点误差。
    return (now * hz + 1e-8) % 1.0 < duty


def _pulse_time(now, start, hz):
    """从失去抓地的那一刻先松手，短暂抱死也能感受到。兼容没有起始时间的模拟器。"""
    return now if start is None else now - start + 0.5 / hz


def slip_effect(now, pedal_force=THROTTLE_MAX_FORCE):
    """打滑：阻力撤掉，只留低阻力脉冲（或低幅度震动，看 SLIP_STYLE）。"""
    if SLIP_STYLE == "vibrate":
        return MODE_VIBRATE, SLIP_FREQ, SLIP_AMP, "SLIP"
    # 小油门打滑时也只能减阻，避免轮子空转反而更顶手。
    ceiling = min(SLIP_PULSE_FORCE, pedal_force * 0.75)
    force = ceiling if pulse_high(now, SLIP_PULSE_HZ, SLIP_PULSE_DUTY) else 0
    return MODE_RIGID, 0, force, "SLIP"


class Engine:
    """Toy engine: one gear at a time, revs up, redlines, shifts."""

    def __init__(self):
        self.gear = 1
        self.t_in_gear = 0.0
        self.shift_until = 0.0
        self.rev_until = 0.0
        self.shifts = 0

    def update(self, dt, now):
        shift_end = self.shift_until
        if now < shift_end:
            pass
        elif self.t_in_gear >= GEAR_SECONDS:
            self.shift_until = now + SHIFT_MS / 1000.0
            self.shifts += 1
            self.gear = self.gear % GEAR_TOP + 1
            self.t_in_gear = 0.0
        else:
            self.t_in_gear += dt

        p = min(1.0, self.t_in_gear / GEAR_SECONDS)
        accel = int(round(ACCEL_LOW + (255 - ACCEL_LOW) * p))
        rpm_ratio = RPM_RATIO_LOW + (1.0 - RPM_RATIO_LOW) * p
        rpm = int(round(IDLE_RPM + (MAX_RPM - IDLE_RPM) * rpm_ratio))
        if now < self.shift_until:
            rpm = int(round(IDLE_RPM + (MAX_RPM - IDLE_RPM) * RPM_RATIO_LOW))
            accel = ACCEL_LOW
            rpm_ratio = RPM_RATIO_LOW
        return accel, rpm, rpm_ratio


def _scale_force(force):
    """Scale only p1 (resistance or vibration amplitude), not p0."""
    return max(0, min(255, int(force * TRIGGER_FORCE_SCALE)))


def effect_for_r2(state, accel, rpm_ratio, now):
    """Return (mode, p0, scaled force byte, tag) for the throttle trigger."""
    mode, p0, force, tag = _raw_effect_for_r2(state, accel, rpm_ratio, now)
    if tag == "SHIFT":
        # 换挡是唯一必须压过一切的反馈，所以给缩放设下限，但不固定满幅。
        # 固定 255 的代价在 v0.2.3 显形了：扳机整体降到 0.50 后，换挡仍是满刹
        # （40）的六倍多，手上感觉是「猛顶」而不是「咔一下」。
        # 完全跟着缩放又会弱到被常态阻力盖掉，因此取 max(缩放, SHIFT_SCALE_FLOOR)。
        eff = int(force * max(TRIGGER_FORCE_SCALE, SHIFT_SCALE_FLOOR))
        return mode, p0, max(0, min(255, eff)), tag
    return mode, p0, _scale_force(force), tag


def _raw_effect_for_r2(state, accel, rpm_ratio, now):
    """Return (mode, p0, p1, tag). Priority: shift > slip > redline > throttle.

    state 需要 shift_until / rev_until；可选的 slip=True 表示车轮在打滑
    （wrc_telemetry.TelemetryState 会带，模拟器的 Engine 没有则视为不打滑）。
    """
    if now < state.shift_until:
        state.rev_until = 0.0
        duration = getattr(state, "shift_ms", SHIFT_MS)
        release = max(1.0, duration - SHIFT_HOLD_MS)
        remaining = min(1.0, (state.shift_until - now) * 1000.0 / release)
        envelope = remaining * remaining * (3.0 - 2.0 * remaining)
        return MODE_VIBRATE, SHIFT_FREQ, SHIFT_AMP * envelope, "SHIFT"
    force = ramp(accel, ACCEL_DEADZONE, THROTTLE_BASELINE,
                 THROTTLE_MAX_FORCE, THROTTLE_CURVE, WALL_AT)
    if getattr(state, "slip", False):
        state.rev_until = 0.0
        start = getattr(state, "slip_since", None)
        return slip_effect(_pulse_time(now, start, SLIP_PULSE_HZ), force)
    if rpm_ratio > REV_RATIO:
        state.rev_until = now + REV_HOLD_MS / 1000.0
    if now < state.rev_until:
        return MODE_VIBRATE, REV_FREQ, REV_AMP, "REDLINE"
    force *= 1.0 - SLIP_RELIEF * getattr(state, "slip_level", 0.0)
    return MODE_RIGID, 0, force, "THROTTLE"


def effect_for_l2(state, brake, now):
    """Return (mode, p0, p1, tag) for the brake trigger.

    平时：阻力随刹车行程渐进上升（BRAKE_BASELINE → BRAKE_MAX_FORCE）。
    抱死：GT7 那套 catch-and-release —— 15 Hz 在"抓住"与"松开"之间开关，
    手上读出的是抓地力边界，而不是一团持续震动。
    """
    force = ramp(brake, BRAKE_DEADZONE, BRAKE_BASELINE,
                 BRAKE_MAX_FORCE, BRAKE_CURVE, WALL_AT)
    tag = "BRAKE"
    pressed = brake >= BRAKE_DEADZONE
    fallback = not getattr(state, "brake_valid", False) and not ABS_REQUIRES_BRAKE
    if getattr(state, "lock", False) and (pressed or fallback):
        start = getattr(state, "lock_since", None)
        if pulse_high(_pulse_time(now, start, ABS_HZ), ABS_HZ, ABS_DUTY):
            tag = "ABS"
        else:
            force = max(2.0, force * ABS_RELEASE_RATIO)
            tag = "ABS_REL"
    elif pressed:
        force *= 1.0 - LOCK_RELIEF * getattr(state, "lock_level", 0.0)
    return MODE_RIGID, 0, _scale_force(force), tag


def apply_effect(trig, mode, p0, p1):
    trig.setMode(mode)
    for i in range(7):
        trig.setForce(i, 0)
    trig.setForce(0, int(p0))
    trig.setForce(1, int(p1))


def main():
    pad = pydualsense()
    try:
        pad.init()
    except Exception as e:
        print("!! cannot open DualSense:", e, flush=True)
        print("   plug the controller in by USB and run again", flush=True)
        return 3

    print("connection = %s   (1 = USB)" % pad.determineConnectionType(), flush=True)
    print("Hold R2. It stays light, gets firm near the end, buzzes at", flush=True)
    print("redline and thumps on every shift. L2 has a constant brake feel.", flush=True)
    print("Ctrl+C to stop.", flush=True)
    print("", flush=True)

    eng = Engine()
    limit = float(sys.argv[1]) if len(sys.argv) > 1 else 0.0
    t0 = time.time()
    last = t0
    last_print = -1.0
    period = 1.0 / UPDATE_HZ
    try:
        while True:
            now = time.time()
            dt = now - last
            last = now
            t = now - t0

            prev_shift = eng.shift_until
            accel, rpm, rpm_ratio = eng.update(dt, t)
            if eng.shift_until > prev_shift:
                print("      >>> GEAR SHIFT -> gear %d   burst %dHz amp %d for %.0fms"
                      % (eng.gear, SHIFT_FREQ, SHIFT_AMP, SHIFT_MS), flush=True)
            mode, p0, p1, tag = effect_for_r2(eng, accel, rpm_ratio, t)
            apply_effect(pad.triggerR, mode, p0, p1)

            # L2：模拟器没有刹车输入，brake 取手柄实值则直接接上；
            # 没有手柄读值时喂 0，表现与原来"恒定轻阻力"一致。
            inputs = getattr(pad, "state", None)
            brake = int(getattr(inputs, "L2_value", getattr(inputs, "L2", 0)) or 0)
            mode_l, p0_l, p1_l, tag_l = effect_for_l2(eng, brake, t)
            apply_effect(pad.triggerL, mode_l, p0_l, p1_l)

            pad.writeReport(pad.prepareReport())

            if t - last_print >= 0.25:
                last_print = t
                print("t=%6.2fs  gear=%d  rpm=%5d (%3d%%)  accel=%3d  R2=%-8s %3d/%-3d  L2=%-7s %3d"
                      % (t, eng.gear, rpm, rpm_ratio * 100, accel, tag, p0, p1,
                         tag_l, p1_l), flush=True)
            if limit and t >= limit:
                print("duration %.1fs reached" % limit, flush=True)
                break
            time.sleep(period)
    except KeyboardInterrupt:
        print("", flush=True)
        print("stopping ...", flush=True)
    finally:
        for tg in (pad.triggerR, pad.triggerL):
            tg.setMode(TriggerModes.Off)
            for fi in range(7):
                tg.setForce(fi, 0)
        try:
            for _ in range(3):
                pad.writeReport(pad.prepareReport())
                time.sleep(0.05)
        except Exception:
            pass
        print("triggers released", flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 2
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)
