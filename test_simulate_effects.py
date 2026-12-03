# -*- coding: utf-8 -*-
"""test_simulate_effects.py — 扳机手感逻辑单测（不需要手柄）

覆盖本次改动的两条：
  * 车轮打滑 → R2 撤掉阻力，只留低阻力脉冲
  * 车轮抱死 → L2 走 GT7 式 catch-and-release（抓—放节律），不是恒定震

本机没装 pydualsense，先写桩模块再导入 simulate。
"""

import os
import sys
import unittest
from unittest.mock import patch

# ---- 桩模块：只为让 simulate 能 import ----
STUB = os.path.join(os.environ.get("TMPDIR", os.environ.get("TEMP", ".")),
                    "stub_pydualsense")
os.makedirs(STUB, exist_ok=True)
_stub_path = os.path.join(STUB, "pydualsense.py")
if not os.path.exists(_stub_path) or os.path.getsize(_stub_path) < 100:
    with open(_stub_path, "w", encoding="utf-8") as fh:
        fh.write('''from enum import IntFlag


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
''')
if STUB not in sys.path:
    sys.path.insert(0, STUB)

import simulate as sim          # noqa: E402


class FakeState(object):
    """顶替 Engine / TelemetryState 的最小状态。"""

    def __init__(self, slip=False, lock=False, shift_until=0.0, rev_until=0.0):
        self.slip = slip
        self.lock = lock
        self.shift_until = shift_until
        self.rev_until = rev_until


def sweep(fn, seconds=1.0, hz=60.0):
    """按 60 Hz 采样一秒，返回 [(t, 结果), ...]。"""
    n = int(seconds * hz)
    return [(i / hz, fn(i / hz)) for i in range(n)]


class TestTriggerScale(unittest.TestCase):
    def test_scale_changes_only_the_force_byte(self):
        # 100% 的期望值来自改动前实际写入的字节（旧 apply_effect 会取 int）。
        cases = (
            ("THROTTLE", lambda: sim.effect_for_r2(FakeState(), 250, 0.5, 0), sim.MODE_RIGID, 0, 8, 5),
            ("SHIFT", lambda: sim.effect_for_r2(FakeState(shift_until=1), 250, 0.99, 0), sim.MODE_VIBRATE, 10, 255, 178),
            ("REDLINE", lambda: sim.effect_for_r2(FakeState(), 250, 0.99, 0), sim.MODE_VIBRATE, 30, 12, 8),
            ("SLIP", lambda: sim.effect_for_r2(FakeState(slip=True), 250, 0.5, 0), sim.MODE_RIGID, 0, 6, 4),
            ("BRAKE", lambda: sim.effect_for_l2(FakeState(), 250, 0), sim.MODE_RIGID, 0, 80, 56),
            ("ABS", lambda: sim.effect_for_l2(FakeState(lock=True), 250, 0), sim.MODE_RIGID, 0, 80, 56),
            ("ABS_REL", lambda: sim.effect_for_l2(FakeState(lock=True), 250, 0.05), sim.MODE_RIGID, 0, 9, 6),
        )
        for tag, effect, mode, p0, original, scaled in cases:
            for scale, expected in ((1.0, original), (0.70, scaled), (0.0, 0)):
                if tag == "SHIFT":
                    # 换挡参与缩放但有 SHIFT_SCALE_FLOOR 下限：离散事件要压得过
                    # 常态阻力，又不该在低力度下维持满幅猛顶。
                    expected = int(original * max(scale, sim.SHIFT_SCALE_FLOOR))
                with self.subTest(tag=tag, scale=scale), patch.object(sim, "TRIGGER_FORCE_SCALE", scale):
                    result = effect()
                    self.assertEqual(result, (mode, p0, expected, tag))
                    self.assertIs(type(result[2]), int)


class TestThrottleRegression(unittest.TestCase):
    """验证默认缩放下的油门阻力。"""

    def test_full_throttle_force(self):
        st = FakeState()
        mode, p0, p1, tag = sim.effect_for_r2(st, 255, 0.5, 1.0)
        self.assertEqual(tag, "THROTTLE")
        self.assertEqual(mode, sim.MODE_RIGID)
        self.assertEqual(p1, 5)   # 70% 默认力度下的满油门阻力

    def test_deadzone_force(self):
        st = FakeState()
        _, _, p1, tag = sim.effect_for_r2(st, 0, 0.2, 1.0)
        self.assertEqual(tag, "THROTTLE")
        self.assertEqual(p1, 0)

    def test_engine_without_slip_attr(self):
        """Engine 对象没有 slip/lock 属性，不能因此崩掉。"""

        class Bare(object):
            shift_until = 0.0
            rev_until = 0.0

        _, _, p1, tag = sim.effect_for_r2(Bare(), 200, 0.4, 1.0)
        self.assertEqual(tag, "THROTTLE")


class TestSlipRightTrigger(unittest.TestCase):
    def test_slip_withdraws_resistance(self):
        """打滑时阻力必须远低于正常油门阻力，并且有一半时间是 0。"""
        st = FakeState(slip=True)
        forces = [r[2] for _, r in sweep(lambda t: sim.effect_for_r2(st, 255, 0.8, t))]
        self.assertEqual(min(forces), 0, "打滑时没有『完全无阻力』的时刻")
        self.assertEqual(max(forces), 4, "打滑脉冲未按默认比例缩放")
        normal_force = sim.effect_for_r2(FakeState(), 255, 0.8, 0)[2]
        self.assertLess(max(forces), normal_force,
                        "打滑时阻力不该还比正常油门高")

    def test_slip_is_pulsing(self):
        """必须真的在脉冲：一分钟内两个状态都要出现，占空比接近设定。"""
        st = FakeState(slip=True)
        res = sweep(lambda t: sim.effect_for_r2(st, 255, 0.8, t))
        highs = [r for _, r in res if r[2] > 0]
        lows = [r for _, r in res if r[2] == 0]
        self.assertGreater(len(highs), 0, "全程无阻力，没有脉冲")
        self.assertGreater(len(lows), 0, "全程有阻力，等于没撤阻")
        duty = len(highs) / float(len(res))
        self.assertAlmostEqual(duty, sim.SLIP_PULSE_DUTY, delta=0.1,
                               msg="脉冲占空比 %.2f 偏离设定 %.2f" % (duty, sim.SLIP_PULSE_DUTY))

    def test_slip_tag(self):
        st = FakeState(slip=True)
        _, _, _, tag = sim.effect_for_r2(st, 255, 0.8, 1.0)
        self.assertEqual(tag, "SLIP")

    def test_slip_beats_redline(self):
        """打滑优先于红线震动：轮上在空转，先让手上知道没抓地。"""
        st = FakeState(slip=True)
        _, _, _, tag = sim.effect_for_r2(st, 255, 0.99, 1.0)
        self.assertEqual(tag, "SLIP")

    def test_shift_beats_slip(self):
        """换挡冲击优先级最高。"""
        st = FakeState(slip=True, shift_until=5.0)
        _, _, _, tag = sim.effect_for_r2(st, 255, 0.99, 1.0)
        self.assertEqual(tag, "SHIFT")

    def test_vibrate_style(self):
        """切到 vibrate 风格时应该是 Pulse_B 低幅度震动。"""
        old = sim.SLIP_STYLE
        try:
            sim.SLIP_STYLE = "vibrate"
            st = FakeState(slip=True)
            mode, p0, p1, tag = sim.effect_for_r2(st, 255, 0.8, 1.0)
            self.assertEqual(tag, "SLIP")
            self.assertEqual(mode, sim.MODE_VIBRATE)
            self.assertEqual(p1, 11)
            self.assertLess(p1, 178 / 4, "震动幅度不该接近换挡的满幅")
        finally:
            sim.SLIP_STYLE = old


class TestBrakeProgressive(unittest.TestCase):
    def test_ramp_monotonic(self):
        st = FakeState()
        last = -1.0
        for brake in (0, 40, 80, 120, 180, 230, 255):
            _, _, p1, _ = sim.effect_for_l2(st, brake, 1.0)
            self.assertGreaterEqual(p1, last - 1e-9, "刹车阻力不单调")
            last = p1

    def test_zero_pedal_baseline(self):
        st = FakeState()
        _, _, p1, tag = sim.effect_for_l2(st, 0, 1.0)
        self.assertEqual(tag, "BRAKE")
        self.assertEqual(p1, 12)  # 70% 默认力度下的刹车起效阻力

    def test_full_pedal_max(self):
        st = FakeState()
        _, _, p1, _ = sim.effect_for_l2(st, 255, 1.0)
        self.assertEqual(p1, 56)  # 70% 默认力度下的满刹阻力


class TestAbsCatchRelease(unittest.TestCase):
    def test_lock_produces_two_states(self):
        """抱死时必须是"抓"和"放"两个状态交替，不是恒定阻力。"""
        st = FakeState(lock=True)
        res = sweep(lambda t: sim.effect_for_l2(st, 200, t))
        tags = set(r[3] for _, r in res)
        self.assertEqual(tags, {"ABS", "ABS_REL"},
                         "抱死时没有出现抓放两种状态：%r" % tags)

    def test_release_is_much_lighter(self):
        """放的那一瞬阻力必须明显低于抓的时候——否则手上读不出边界。"""
        st = FakeState(lock=True)
        forces_grab, forces_rel = [], []
        for _, r in sweep(lambda t: sim.effect_for_l2(st, 200, t)):
            (forces_grab if r[3] == "ABS" else forces_rel).append(r[2])
        self.assertGreater(min(forces_grab), max(forces_rel) * 3,
                           "抓放落差太小：抓最小 %.1f，放最大 %.1f"
                           % (min(forces_grab), max(forces_rel)))
        self.assertLessEqual(max(forces_rel), 12.0, "放开时还有明显阻力")

    def test_abs_rate_matches_setting(self):
        """一秒内的"抓"次数应接近 ABS_HZ（真车 ABS 约 10~15 Hz）。"""
        st = FakeState(lock=True)
        res = sweep(lambda t: sim.effect_for_l2(st, 200, t), seconds=1.0)
        edges = 0
        prev = None
        for _, r in res:
            cur = r[3] == "ABS"
            if prev is False and cur:
                edges += 1
            if prev is None:
                prev = cur
            else:
                prev = cur
        self.assertGreaterEqual(edges, sim.ABS_HZ - 3,
                                "抓的次数 %d 太少，节律不明显" % edges)
        self.assertLessEqual(edges, sim.ABS_HZ + 3,
                             "抓的次数 %d 太多，会糊成持续震" % edges)

    def test_no_lock_no_abs(self):
        st = FakeState(lock=False)
        tags = set(r[3] for _, r in sweep(lambda t: sim.effect_for_l2(st, 200, t)))
        self.assertEqual(tags, {"BRAKE"})

    def test_lock_triggers_abs_without_brake_byte(self):
        """遥测帧没有踏板通道（brake 恒 0），抱死也必须能进 ABS，否则这功能永远死着。"""
        st = FakeState(lock=True)
        tags = set(r[3] for _, r in sweep(lambda t: sim.effect_for_l2(st, 0, t)))
        self.assertEqual(tags, {"ABS", "ABS_REL"})

    def test_abs_requires_brake_switch(self):
        """打开 ABS_REQUIRES_BRAKE 后，没踩刹车就不许抖。"""
        old = sim.ABS_REQUIRES_BRAKE
        try:
            sim.ABS_REQUIRES_BRAKE = True
            st = FakeState(lock=True)
            tags = set(r[3] for _, r in sweep(lambda t: sim.effect_for_l2(st, 0, t)))
            self.assertEqual(tags, {"BRAKE"}, "没踩刹车却在 ABS 抖动")
        finally:
            sim.ABS_REQUIRES_BRAKE = old

    def test_abs_never_exceeds_brake_force(self):
        st = FakeState(lock=True)
        for _, r in sweep(lambda t: sim.effect_for_l2(st, 200, t)):
            self.assertLessEqual(r[2], sim.BRAKE_MAX_FORCE + 1e-9)


class TestPulseGate(unittest.TestCase):
    def test_duty_ratio(self):
        """脉冲门的高电平占比要接近 duty。"""
        n = 2000
        highs = sum(1 for i in range(n) if sim.pulse_high(i / 1000.0, 20, 0.4))
        self.assertAlmostEqual(highs / float(n), 0.4, delta=0.03)

    def test_alternates(self):
        vals = [sim.pulse_high(i / 60.0, 15, 0.45) for i in range(60)]
        self.assertIn(True, vals)
        self.assertIn(False, vals)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestDefaultTriggerScale(unittest.TestCase):
    """默认扳机力度是整个文件的隐含基准。

    本文件里所有绝对力度断言（5 / 4 / 11 / 12 / 56）都按 70% 写死，
    改 TRIGGER_FORCE_SCALE 会让它们一起失效——这条先跳出来点名，省得逐个猜。
    """

    def test_default_scale_is_seventy_percent(self):
        self.assertAlmostEqual(sim.TRIGGER_FORCE_SCALE, 0.70,
                               msg="默认力度改了，请同步本文件里的绝对力度断言")

    def test_cli_override_still_works(self):
        """--trigger-scale 必须能盖过默认值，否则现场调不了力度。"""
        with patch.object(sim, "TRIGGER_FORCE_SCALE", 0.50):
            base = sim.effect_for_l2(FakeState(), 255, 1.0)[2]
        with patch.object(sim, "TRIGGER_FORCE_SCALE", 0.80):
            higher = sim.effect_for_l2(FakeState(), 255, 1.0)[2]
        self.assertGreater(higher, base)
