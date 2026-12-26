# -*- coding: utf-8 -*-
"""mock_patch.py — 假补丁（离线测试台）

用 CreateFileMappingW 造出与 WRC Telemetry Patch 同名的共享内存，按 96 字节
结构体以 60 Hz 灌入一段模拟行驶数据，让读取层（wrc_telemetry.py）和后续手感
逻辑在**不装游戏、不装补丁、不接手柄**的情况下也能开发和验收。

用法：
    python mock_patch.py                 # 一直灌，Ctrl+C 停
    python mock_patch.py --hold 8        # 灌 8 秒后退出
    python mock_patch.py --hold 8 --rate 30

跑法（两个窗口）：
    窗口 A: python wrc_telemetry.py --watch 6
    窗口 B: python mock_patch.py --hold 6
"""

import argparse
import ctypes
import math
import struct
import sys
import time

SHM_NAME = r"Local\WRC-8wSotWzFKAhBlbW10ZJBKaWMdWszbBXg"
FRAME = struct.Struct("<IIi3f3f3i4f4f4f")

GEARS = 5
GEAR_SECONDS = 2.6
REDLINE = 820.0          # 原生 1/10 单位 → 真值 8200
IDLE = 95.0              # → 950
CAR_TOP_MS = 42.0


def _rpm_ratio(t):
    """20 秒一个循环：加速换挡 → 高速 → 重刹 → 静止，返回 (gear, ratio, braking)"""
    cycle = t % 20.0
    if cycle < GEARS * GEAR_SECONDS:               # 加速段
        seg = int(cycle / GEAR_SECONDS)
        frac = (cycle - seg * GEAR_SECONDS) / GEAR_SECONDS
        ratio = 0.30 + 0.70 * frac
        return seg + 1, ratio, False
    rest = cycle - GEARS * GEAR_SECONDS            # 剩余 7 秒：刹车 + 静止
    if rest < 4.0:
        return GEARS, max(0.12, 1.0 - rest * 0.22), True
    return GEARS, 0.12, False


def build_frame(t, seq):
    gear, ratio, braking = _rpm_ratio(t)
    rpm = IDLE + (REDLINE - IDLE) * ratio

    # 换挡只让发动机转速回落。保持车速连续，避免每次升挡在回放中造出一次碰撞。
    cycle = t % 20.0
    drive = GEARS * GEAR_SECONDS
    if cycle < drive:
        v = CAR_TOP_MS * (0.04 + 0.96 * cycle / drive)
    else:
        v = CAR_TOP_MS * max(0.0, 1.0 - (cycle-drive) / 4.0)
    lateral = min(0.9, v*0.2) * math.sin(t * 0.8)

    # 加速度：纵向=挡位推进（加速段为正），垂直起伏
    a_forward = 6.0 * ratio if not braking else -14.0
    a_up = 1.6 * math.sin(t * 9.0)

    # 四轮轮速（原生顺序 FL,RL,RR,FR，单位 rad/s）
    radius = 0.32
    base = v / radius
    if braking and v > 3.0:
        wheel = base * 0.25          # 刹车：轮速远低于车速 → 抱死
    elif gear <= 2 and not braking:
        wheel = base * 1.55          # 低挡大油门：后轮空转 → 打滑
    else:
        wheel = base * 1.0
    # 前轮跟随车速；低挡大油门只有后轮空转 → 便于验证「逐轮」判定
    if gear <= 2 and not braking:
        fl = fr = base
        rl = rr = base * 1.9
    else:
        fl = fr = rl = rr = wheel
    # 左右微差，避免四轮完全相同的假象
    w = (fl * 1.01, rl * 1.02, rr * 0.98, fr * 0.99)

    # 悬挂行程（4 轮，原生 FL,RL,RR,FR）与当前位置
    travel = (0.20, 0.22, 0.22, 0.20)
    pos = tuple(tr * (0.5 + 0.35 * math.sin(t * 6.0 + i * 1.3))
                for i, tr in enumerate(travel))

    seq_odd = seq | 1
    return FRAME.pack(seq_odd, 1, gear + 1,          # gear 原生 +1（2 = 一挡）
                      lateral, 0.0, v,               # velocity 左/上/前
                      1.2 * math.sin(t), a_up, a_forward,
                      int(IDLE), int(REDLINE), int(rpm),
                      travel[0], travel[1], travel[2], travel[3],
                      pos[0], pos[1], pos[2], pos[3],
                      w[0], w[1], w[2], w[3])


def build_dr2_frame(t):
    """8 秒 DR2 演练。按 extradata=3 布局独立编码，不开 UDP 端口。"""
    phase = t % 8.0
    x = [0.0] * 66
    x[0] = t
    speed = min(28.0, 3.0+5.0*phase) - max(0.0, phase-5.0)*7.0
    if phase >= 6.8:
        speed = 0.0
    x[7] = x[10] = speed
    x[11], x[16] = 1.0, 1.0
    for i in range(4):
        x[17+i] = 20.0 + 2.0*math.sin(phase*14+i)
        x[21+i] = 28.0*math.cos(phase*14+i)
        if 3.70 <= phase < 4.0 or phase >= 6.85:
            x[17+i], x[21+i] = 20.0, 0.0
        if 4.0 <= phase < 4.04:
            x[17+i], x[21+i] = 29.0, 600.0
        if 4.6 <= phase < 4.92 and i in (0, 2):
            x[17+i] += 3.0 * math.sin(phase*60)
            x[21+i] += 180.0 * math.cos(phase*60)
        if 6.8 <= phase < 6.85:
            x[17+i], x[21+i] = 14.0, -500.0
        ratio = 1.0 + (i-1.5)*0.012
        if i >= 2 and 0.5 <= phase <= 1.8:
            ratio += min(0.6, (phase-0.5)*0.8)
        if i < 2 and 5.2 <= phase < 6.6:
            ratio -= min(0.65, (phase-5.2)*0.8)
        x[25+i] = speed * ratio
    x[29] = 0.9 if phase < 5.0 else 0.0
    x[31] = 0.88 if 5.0 <= phase < 6.8 else 0.0
    x[33] = 1 + int(phase >= 1.9) + int(phase >= 3.4)
    x[34] = 1.9 if 4.6 <= phase < 4.92 else 0.0
    x[35] = -0.71 if x[31] else 0.0
    x[37] = 100.0 if not speed else 800.0 * min(0.99, 0.32 + (phase % 1.7)*0.41)
    x[63] = 800.0
    return struct.pack("<66f", *x)


def main():
    ap = argparse.ArgumentParser(description="假补丁共享内存灌数据")
    ap.add_argument("--hold", type=float, default=0.0, help="灌多少秒后退出（0=一直）")
    ap.add_argument("--rate", type=float, default=60.0, help="写入频率 Hz")
    args = ap.parse_args()

    k32 = ctypes.windll.kernel32
    k32.CreateFileMappingW.restype = ctypes.c_void_p
    k32.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_uint32, ctypes.c_uint32,
                                       ctypes.c_uint32, ctypes.c_wchar_p]
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                  ctypes.c_uint32, ctypes.c_uint32,
                                  ctypes.c_size_t]
    PAGE_READWRITE = 0x04
    FILE_MAP_ALL = 0xF001F

    h = k32.CreateFileMappingW(ctypes.c_void_p(-1), None, PAGE_READWRITE, 0,
                               FRAME.size, SHM_NAME)
    if not h:
        print("CreateFileMappingW 失败，GetLastError=%d" % k32.GetLastError())
        return 1
    view = k32.MapViewOfFile(h, FILE_MAP_ALL, 0, 0, 0)
    if not view:
        print("MapViewOfFile 失败")
        return 1
    print("假补丁就绪：%s  %d Hz  %s"
          % (SHM_NAME, args.rate,
             ("%.1f 秒" % args.hold) if args.hold else "一直运行（Ctrl+C）"))

    t0 = time.monotonic()
    seq = 0
    period = 1.0 / max(1.0, args.rate)
    next_t = t0
    try:
        while True:
            t = time.monotonic() - t0
            seq += 2
            ctypes.memmove(view, build_frame(t, seq), FRAME.size)
            ctypes.memmove(view, struct.pack("<I", seq), 4)   # 偶数 = 稳定
            if args.hold and t >= args.hold:
                break
            next_t += period
            sleep = next_t - time.monotonic()
            if sleep > 0:
                time.sleep(sleep)
    except KeyboardInterrupt:
        pass
    print("假补丁退出，共写 %d 帧" % (seq // 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
