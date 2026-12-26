"""扳机抓地力状态和遥测断流回归测试，不需要手柄。"""

import math
import unittest

import wrc_telemetry as wt


def signal(fast=1.0, slow=1.0, speed=20.0, **fields):
    # 四轮原始角速度，分别给左右两侧施加不同程度的打滑、抱死。
    wheels = [speed * ratio for ratio in (fast, 1.0, 1.0, slow)]
    lock, slip = wt.wheel_states(speed, wheels)
    sig = dict(gear=3, pedal=180, rpm=4000, rpm_ratio=0.5, speed_kmh=speed * 3.6,
               wheel_speed=[v / wt.WHEEL_RADIUS_M for v in wheels],
               lock_any=any(lock), slip_any=any(slip))
    sig.update(fields)
    return sig


class TestGrip(unittest.TestCase):
    def test_warning_before_hard_flags(self):
        state = wt.TelemetryState()
        for i, (fast, slow, expected) in enumerate(((1.20, 0.88, 0.0),
                                                   (1.285, 0.775, 0.5),
                                                   (1.50, 0.60, 1.0))):
            state.update(signal(fast, slow), i / 60)
            self.assertAlmostEqual(state.slip_level, expected)
            self.assertAlmostEqual(state.lock_level, expected)
            self.assertEqual((state.slip, state.lock), (i == 2, i == 2))

    def test_standstill_uses_only_spin_flag(self):
        state = wt.TelemetryState()
        state.update(signal(2.0, 0.0, speed=1.0), 0.0)
        self.assertEqual((state.slip_level, state.lock_level), (0.0, 0.0))
        state.update(signal(6.0, 0.0, speed=1.0), 0.01)
        self.assertEqual((state.slip_level, state.lock_level), (1.0, 0.0))

    def test_pulse_origins_independent_without_wheel_array(self):
        state = wt.TelemetryState()
        sig = dict(gear=3, pedal=100, rpm=4000, rpm_ratio=0.5, slip_any=True)
        state.update(sig, 0.0)
        state.update(dict(sig, lock_any=True), 0.02)
        self.assertEqual((state.slip_level, state.lock_level), (1.0, 1.0))
        self.assertEqual((state.slip_since, state.lock_since), (0.0, 0.02))
        state.update(dict(sig, slip_any=False, lock_any=True), 0.04)
        self.assertEqual((state.slip_since, state.lock_since), (None, 0.02))
        state.update(sig, 0.06)
        self.assertEqual((state.slip_since, state.lock_since), (0.06, None))

    def test_recovery_depends_on_elapsed_time(self):
        for ticks in ((0.045,), (0.005, 0.025, 0.045)):
            state = wt.TelemetryState()
            state.update(signal(1.5, 0.6), 0.0)
            for t in ticks:
                state.update(signal(), t)
            self.assertAlmostEqual(state.slip_level, math.exp(-1))
            self.assertAlmostEqual(state.lock_level, math.exp(-1))
            self.assertEqual((state.slip_since, state.lock_since), (None, None))
            state.update(signal(), 0.15)
            self.assertEqual((state.slip_level, state.lock_level), (0.0, 0.0))

    def test_untrusted_wheels_clear_grip_only(self):
        state = wt.TelemetryState()
        state.update(signal(1.5, 0.6), 0.0)
        self.assertFalse(state.brake_valid)
        state.update(signal(1.5, 0.6, gear=4, wheel_valid=False, brake_valid=True), 0.01)
        self.assertFalse(state.slip or state.lock)
        self.assertEqual((state.slip_level, state.lock_level), (0.0, 0.0))
        self.assertEqual((state.slip_since, state.lock_since), (None, None))
        self.assertTrue(state.brake_valid)
        self.assertEqual(state.shift_count, 1)

    def test_pause_and_clock_rollback_reset_effects_but_keep_count(self):
        for resume in (None, 1.25, 0.5):
            with self.subTest(resume=resume):
                state = wt.TelemetryState()
                state.update(signal(), 0.9)
                state.update(signal(1.5, 0.6, gear=4, brake_valid=True), 1.0)
                state.rev_until = 1.12
                if resume is None:
                    self.assertEqual(state.update(None, 1.01), (0, 0, 0.0))
                    self.assertFalse(state.brake_valid)
                    resume = 1.02
                state.update(signal(gear=2), resume)
                self.assertEqual((state.shift_until, state.rev_until), (0.0, 0.0))
                self.assertEqual((state.slip_level, state.lock_level), (0.0, 0.0))
                self.assertEqual(state.shift_count, 1)
                state.update(signal(gear=3), resume + 0.02)
                self.assertEqual(state.shift_count, 2)
