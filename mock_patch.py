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

    # 车速：跟着挡位与转速比走，刹车段快速衰减
    v = CAR_TOP_MS * (0.06 * gear + 0.14 * ratio)
    if braking:
        v *= max(0.0, 1.0 - (t % 20.0 - GEARS * GEAR_SECONDS) * 0.28)
    lateral = 0.9 * math.sin(t * 0.8)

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
