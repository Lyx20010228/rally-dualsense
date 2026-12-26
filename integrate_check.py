# -*- coding: utf-8 -*-
"""integrate_check.py — 全链自检：假补丁 → 读取层 → 手感层（不含 HID 硬件）

本机没装 pydualsense、也不接手柄时可以跑：用 scratch 里的桩模块顶替
pydualsense，只验证「数据 → 特效参数」这段逻辑是否接得上。

跑法：python integrate_check.py [秒数]
"""

import ctypes
import os
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STUB = os.path.join(os.environ.get("TMPDIR", os.environ.get("TEMP", ".")),
                    "stub_pydualsense")
os.makedirs(STUB, exist_ok=True)
with open(os.path.join(STUB, "pydualsense.py"), "w", encoding="utf-8") as fh:
    fh.write('''# 桩模块：只为在没有手柄/没装依赖的机器上跑通逻辑
from enum import IntFlag


class TriggerModes(IntFlag):
    Off = 0x00
    Rigid = 0x01
    Pulse_B = 0x06


class _Trig(object):
    def __init__(self):
        self.mode = TriggerModes.Off
        self.force = [0] * 7

    def setMode(self, m):
        self.mode = m

    def setForce(self, i, v):
        self.force[i] = v


class _State(object):
    R2 = 0
    L2 = 0


class pydualsense(object):
    def __init__(self):
        self.triggerR = _Trig()
        self.triggerL = _Trig()
        self.state = _State()

    def init(self):
        pass

    def determineConnectionType(self):
        return 1

    def prepareReport(self):
        return None

    def writeReport(self, r):
        pass
''')

sys.path.insert(0, STUB)
sys.path.insert(0, HERE)

import mock_patch          # noqa: E402
import simulate            # noqa: E402
import wrc_telemetry as wt  # noqa: E402


def start_mock(name):
    k32 = ctypes.windll.kernel32
    k32.CreateFileMappingW.restype = ctypes.c_void_p
    k32.MapViewOfFile.restype = ctypes.c_void_p
    h = k32.CreateFileMappingW(ctypes.c_void_p(-1), None, 4, 0,
                               wt.FRAME_SIZE, name)
    view = k32.MapViewOfFile(h, 0xF001F, 0, 0, 0)
    if not view:
        raise RuntimeError("假补丁创建共享内存失败")

    def writer():
        seq = 0
        t0 = time.monotonic()
        while True:
            t = time.monotonic() - t0
            seq += 2
            ctypes.memmove(view, mock_patch.build_frame(t, seq), wt.FRAME_SIZE)
            ctypes.memmove(view, struct.pack("<I", seq), 4)
            time.sleep(1 / 60.0)

    threading.Thread(target=writer, daemon=True).start()


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    # 独立的共享内存，避免测试帧串入正在运行的游戏。
    name = rf"Local\RallyDualSenseTest-{os.getpid()}"
    start_mock(name)
    time.sleep(0.3)

    reader = wt.ShmReader(name)
    state = wt.TelemetryState(shift_ms=simulate.SHIFT_MS)

    tags = {}
    l2_tags = {}
    forces = []
    modes = {}
    frames = 0
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        frame = reader.read()
        if frame is None:
            time.sleep(0.005)
            continue
        frames += 1
        now = time.monotonic() - t0
        # 没有真手柄：用转速比当踏板字节，只为驱动 ramp()，数值本身无意义
        pedal = int(255 * wt.to_signals(frame)["rpm_ratio"])
        sig = wt.to_signals(frame, pedal=pedal)  # 模拟缺少真手柄踏板的 WRC
        accel, rpm, rpm_ratio = state.update(sig, now)
        mode, p0, p1, tag = simulate.effect_for_r2(state, accel, rpm_ratio, now)
        tags[tag] = tags.get(tag, 0) + 1
        modes[str(mode)] = modes.get(str(mode), 0) + 1
        if tag == "THROTTLE":
            forces.append(p1)
        # 左扳机：假数据里没有真踏板，喂 0（真机上取 pad.state.L2）
        mode_l, p0_l, p1_l, tag_l = simulate.effect_for_l2(state, 0, now)
        l2_tags[tag_l] = l2_tags.get(tag_l, 0) + 1
        time.sleep(1 / 60.0)
    reader.close()

    fps = frames / seconds
    print("帧数 %d / %.1fs = %.1f Hz" % (frames, seconds, fps))
    print("换挡脉冲 %d 次，最后换到档位 %s" % (state.shift_count, state.last_shift_gear))
    print("特效标签分布：%s" % tags)
    print("左扳机标签分布：%s" % l2_tags)
    print("模式分布：%s" % modes)
    max_force = int(simulate.THROTTLE_MAX_FORCE * simulate.TRIGGER_FORCE_SCALE)
    if forces:
        print(f"油门阻力字节：{min(forces)} .. {max(forces)}（缩放后范围 0 .. {max_force}）")
    else:
        print("!! 没走到 THROTTLE 分支")

    ok = True
    if tags.get("SHIFT", 0) == 0:
        print("!! 没触发换挡震动"); ok = False
    if tags.get("THROTTLE", 0) == 0:
        print("!! 没走到油门阻力"); ok = False
    if tags.get("SLIP", 0) == 0:
        print("!! 没触发打滑撤阻"); ok = False
    if l2_tags.get("ABS", 0) == 0 or l2_tags.get("ABS_REL", 0) == 0:
        print("!! 没触发抱死 ABS 抓放"); ok = False
    if tags.get("REDLINE", 0) == 0:
        print("（红线震动未出现：本轮转速比未越过 %.2f）" % simulate.REV_RATIO)
    if forces and (min(forces) < 0 or max(forces) > max_force):
        print("!! 阻力越界"); ok = False
    if fps < 40:
        print("!! 取数频率过低"); ok = False
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
