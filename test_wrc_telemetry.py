# -*- coding: utf-8 -*-
"""test_wrc_telemetry.py — 读取层纯函数单测（不需要游戏、补丁、手柄）

跑法：python -m unittest test_wrc_telemetry -v
"""

import struct
import unittest

import wrc_telemetry as wt


def make(seq=100, version=1, gear_native=3,
         velocity=(0.5, 0.1, 20.0), acceleration=(1.0, -0.2, 4.0),
         idle=95, maxrpm=820, rpm=600,
         travel=(0.20, 0.22, 0.22, 0.20),
         pos=(0.10, 0.11, 0.11, 0.10),
         wheel=(50.0, 60.0, 58.0, 51.0)):
    return wt.FRAME.pack(seq, version, gear_native,
                         *velocity, *acceleration, idle, maxrpm, rpm,
                         *travel, *pos, *wheel)


class TestLayout(unittest.TestCase):
    def test_frame_is_96_bytes(self):
        self.assertEqual(wt.FRAME_SIZE, 96)
        self.assertEqual(len(make()), 96)


class TestParse(unittest.TestCase):
    def test_valid(self):
        f = wt.parse(make())
        self.assertIsNotNone(f)
        self.assertEqual(f.version, 1)
        self.assertEqual(f.gear_native, 3)
        self.assertAlmostEqual(f.velocity[2], 20.0)
        self.assertEqual(f.wheel_raw[0], 50.0)

    def test_short(self):
        self.assertIsNone(wt.parse(b"\x00" * 95))

    def test_nan_rejected(self):
        self.assertIsNone(wt.parse(make(velocity=(0.0, 0.0, float("nan")))))

    def test_version_not_a_reject_reason(self):
        # 版本不符只标记，不丢帧（参考项目在这里静默失效）
        f = wt.parse(make(version=2))
        self.assertIsNotNone(f)
        self.assertFalse(wt.to_signals(f)["version_ok"])


class TestRpmScale(unittest.TestCase):
    def test_tenths_detected(self):
        self.assertEqual(wt.rpm_scale_of(820), 10.0)
        self.assertEqual(wt.rpm_scale_of(95), 10.0)

    def test_real_rpm_untouched(self):
        self.assertEqual(wt.rpm_scale_of(8200), 1.0)
        self.assertEqual(wt.rpm_scale_of(0), 1.0)

    def test_signals_scaled(self):
        s = wt.to_signals(wt.parse(make(maxrpm=820, rpm=600)))
        self.assertAlmostEqual(s["rpm"], 6000.0)
        self.assertAlmostEqual(s["rpm_max"], 8200.0)
        self.assertAlmostEqual(s["rpm_ratio"], 6000.0 / 8200.0, places=6)


class TestGear(unittest.TestCase):
    def test_mapping(self):
        for native, expect in ((0, -1), (1, 0), (2, 1), (6, 5)):
            self.assertEqual(wt.gear_dr2(native), expect)

    def test_label(self):
        self.assertEqual(wt.to_signals(wt.parse(make(gear_native=0)))["gear_label"], "R")
        self.assertEqual(wt.to_signals(wt.parse(make(gear_native=1)))["gear_label"], "N")
        self.assertEqual(wt.to_signals(wt.parse(make(gear_native=3)))["gear_label"], "2")


class TestWheelStates(unittest.TestCase):
    def test_lock(self):
        lock, slip = wt.wheel_states(20.0, [3.0, 20.0, 20.0, 20.0])
        self.assertTrue(lock[0])
        self.assertFalse(slip[0])

    def test_slip(self):
        lock, slip = wt.wheel_states(20.0, [20.0, 20.0, 40.0, 40.0])
        self.assertFalse(lock[2])
        self.assertTrue(slip[2])

    def test_all_four_locked_still_detected(self):
        # 四轮同时抱死：参考项目拿四轮均值当基准会判不出来，这里必须判得出
        lock, _ = wt.wheel_states(20.0, [4.0, 4.0, 4.0, 4.0])
        self.assertEqual(lock, [True, True, True, True])

    def test_standstill_spin(self):
        _, slip = wt.wheel_states(0.5, [0.0, 0.0, 8.0, 8.0])
        self.assertEqual(slip, [False, False, True, True])

    def test_normal_driving_no_flags(self):
        lock, slip = wt.wheel_states(20.0, [20.0, 20.0, 20.5, 19.8])
        self.assertEqual(lock, [False] * 4)
        self.assertEqual(slip, [False] * 4)


class TestSignals(unittest.TestCase):
    def test_pedal_passthrough_and_clamp(self):
        s = wt.to_signals(wt.parse(make()), pedal=200, brake=90)
        self.assertEqual(s["pedal"], 200)
        self.assertEqual(s["brake"], 90)
        s = wt.to_signals(wt.parse(make()), pedal=999, brake=-5)
        self.assertEqual(s["pedal"], 255)
        self.assertEqual(s["brake"], 0)

    def test_susp_order_and_fraction(self):
        # 原生 FL,RL,RR,FR = .10,.11,.11,.10 / travel .20,.22,.22,.20
        s = wt.to_signals(wt.parse(make()))
        self.assertAlmostEqual(s["susp"][0], 0.10 / 0.20)   # FL
        self.assertAlmostEqual(s["susp"][1], 0.10 / 0.20)   # FR
        self.assertAlmostEqual(s["susp"][2], 0.11 / 0.22)   # RL
        self.assertAlmostEqual(s["susp"][3], 0.11 / 0.22)   # RR

    def test_speed_excludes_vertical(self):
        s = wt.to_signals(wt.parse(make(velocity=(3.0, 4.0, 4.0))))
        self.assertAlmostEqual(s["speed_kmh"], 5.0 * 3.6, places=5)

    def test_none_frame(self):
        self.assertIsNone(wt.to_signals(None))

    def test_engine_tuple(self):
        s = wt.to_signals(wt.parse(make(pedal=None) if False else make()), pedal=123)
        self.assertEqual(wt.as_engine_tuple(s), (123, 6000, s["rpm_ratio"]))


class TestShiftDetector(unittest.TestCase):
    def test_fires_once_per_change(self):
        d = wt.ShiftDetector()
        self.assertFalse(d.update(1, now=0.0))
        self.assertTrue(d.update(2, now=1.0))
        self.assertFalse(d.update(2, now=1.1))
        self.assertTrue(d.update(3, now=2.0))
        self.assertEqual(d.count, 2)

    def test_debounce(self):
        d = wt.ShiftDetector(min_interval_ms=200)
        d.update(0, now=0.0)
        self.assertTrue(d.update(1, now=0.01))
        self.assertFalse(d.update(2, now=0.05))   # 太密，忽略
        self.assertTrue(d.update(2, now=0.30))


if __name__ == "__main__":
    unittest.main()
