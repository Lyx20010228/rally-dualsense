"""从遥测到实际输出的回归场景。全部使用单调时间，不连接设备。"""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import dr2_telemetry as dr
import haptics_synth as hs
import run
import wrc_telemetry as wt


def synth(**kwargs):
    return hs.HapticSynth(gain=1.6, peak_sink=lambda *args: None, **kwargs)


def rms(samples):
    return math.sqrt(sum(x * x for x in samples) / len(samples))


class TestContact(unittest.TestCase):
    def test_batched_contact_uses_heaviest_peak(self):
        def hit(precursor):
            s = synth()
            s.update(dict(speed_kmh=100), 0)
            s.update(dict(speed_kmh=100, g_lat=precursor), 0.02)
            s.update(dict(speed_kmh=70), 0.04)
            self.assertEqual((s.n_crashes, s.n_impacts), (1, 1))
            return s.render(1200)

        self.assertTrue(hit(2.1) == hit(0))

    def test_stronger_followup_without_restart(self):
        for mode in ("strong", "reverse"):
            s = synth(crash_mode=mode)
            s.update(dict(g_lat=2.1), 1)
            first = s.render(60)
            s.update(dict(g_lat=8), 1.02)
            second = s.render(300)
            self.assertEqual(s.n_crashes, 1)
            self.assertEqual(s.crash_age, 360)
            self.assertGreater(rms(second), 1.5 * rms(first))
            self.assertLess(abs(second[0] - first[-2]), 0.25)
            s.render(700)
            self.assertEqual(s.e_crash, 0)

    def test_sustained_contact_needs_release(self):
        s = synth()
        for i in range(300):
            s.update(dict(g_lat=2.1 if i % 5 else 1.99), i / 60)
            s.render(50)
        self.assertEqual(s.n_crashes, 1)
        s.update(dict(g_lat=0), 5)
        s.update(dict(g_lat=3), 5.02)
        self.assertEqual(s.n_crashes, 2)

    def test_independent_hit_during_sustained_side_load(self):
        s = synth()
        for i in range(30):
            s.update(dict(g_lat=8.0), i / 60)
            s.render(50)
        s.update(dict(g_lat=8.0, g_lon=2.7), 0.50)
        s.update(dict(g_lat=8.0, g_lon=2.8), 0.52)
        self.assertEqual(s.n_crashes, 2)
        self.assertLess(s.t_crash, 0.4)

    def test_light_scrape_has_short_tail_and_heavy_hit_keeps_body(self):
        tails = []
        for g in (2.1, 3.6, 8):
            s = synth()
            s.update(dict(g_lat=g), 1)
            y = s.render(1200)
            tails.append(rms(y[1200:1800]))
            self.assertLessEqual(max(map(abs, y)), 1)
        self.assertLess(tails[0], 0.01)
        self.assertTrue(tails[0] < tails[1] < tails[2])
        self.assertGreater(tails[2], 0.15)

    def test_bumps_are_graded_and_localized(self):
        levels = []
        for rate in (3.2, 8, 20):
            s = synth()
            s.update(dict(susp=[0]*4), 0)
            s.update(dict(susp=[rate*0.02, 0]*2), 0.02)
            y = s.render(300)
            self.assertEqual((s.n_impacts, s.n_crashes), (1, 0))
            self.assertGreater(rms(y[::2]), 1.5 * rms(y[1::2]))
            levels.append(rms(y))
        self.assertTrue(levels[0] < levels[1] < levels[2])

    def test_persistent_roughness_is_texture_not_a_pulse_train(self):
        s = synth()
        for i in range(60):
            s.update(dict(speed_kmh=75, susp=[0.1 * (i % 2)] * 4), i / 60)
        self.assertEqual(s.n_impacts, 1)
        self.assertGreater(s.t_road[0], 0)
        s.update(dict(speed_kmh=75, susp=[0.1] * 4), 1)
        s.update(dict(speed_kmh=75, susp=[0.4] * 4), 1.02)
        self.assertEqual(s.n_impacts, 2)


class TestPedalFeel(unittest.TestCase):
    def setUp(self):
        self.sim = run.load_effects()
        self.state = wt.TelemetryState(shift_ms=self.sim.SHIFT_MS)

    def drive(self, now, wheel_ratio=1.0, **changes):
        sig = dict(pedal=255, brake=255, brake_valid=True, gear=2, rpm=3000, rpm_ratio=0.5,
                   wheel_speed=[20 * wheel_ratio / wt.WHEEL_RADIUS_M] * 4, speed_kmh=72,
                   slip_any=wheel_ratio > wt.SLIP_RATIO, lock_any=wheel_ratio < wt.LOCK_RATIO)
        sig.update(changes)
        return run.calculate(self.sim, self.state, sig, now)

    def test_default_force_has_usable_middle_range(self):
        forces = [tuple(e[2] for e in self.drive(i/60, pedal=i, brake=i)) for i in range(256)]
        self.assertEqual((forces[0], forces[-1]), ((0, 12), (5, 56)))
        for side in zip(*forces):
            self.assertEqual(tuple(sorted(side)), side)
        self.assertTrue(1 <= forces[128][0] < forces[192][0] < 5)
        self.assertTrue(16 <= forces[128][1] < forces[192][1] < 45)

    def test_grip_loss_and_recovery(self):
        base = self.drive(0)[0][2]
        light = self.drive(0.02, 1.31)[0][2]
        self.assertTrue(0 < light < base)
        self.assertEqual(self.drive(0.04, 1.6)[0][3], "SLIP")
        self.assertLess(self.drive(0.06)[0][2], base)
        self.assertEqual(self.drive(0.23)[0][2], base)
        self.assertEqual(self.drive(0.25, 1.6, pedal=0)[0][2], 0)
        self.assertEqual(self.drive(0.27, 1.6, wheel_valid=False)[0][2], base)

    def test_abs_knows_released_from_unavailable(self):
        frame = dr.parse(bytes(264))
        self.assertTrue(dr.to_signals(frame)["brake_valid"])
        wrc = wt.parse(bytes(wt.FRAME_SIZE))
        self.assertFalse(wt.to_signals(wrc)["brake_valid"])
        pad = SimpleNamespace(state=SimpleNamespace(L2=False, L2_value=0))
        self.assertTrue(run.Pedals(pad).signals(wrc)["brake_valid"])
        self.assertEqual(self.drive(0, 0.4, brake=0)[1][3], "BRAKE")
        self.assertIn(self.drive(0.02, 0.4, brake=0, brake_valid=False)[1][3],
                      ("ABS", "ABS_REL"))

    def test_prelock_and_pulses_are_tied_to_contact(self):
        base = self.drive(0)[1][2]
        near = self.drive(0.02, 0.75)[1]
        self.assertTrue(0.65 * base < near[2] < base)
        self.assertNotIn(near[3], ("ABS", "ABS_REL"))
        self.assertEqual(self.drive(0.04, 0.75, wheel_valid=False)[1][2], base)
        sequences = []
        for start in (1.0, 20.036):
            seq = [self.drive(start+i/60, 0.5)[1][3] for i in range(12)]
            self.assertEqual(set(seq), {"ABS", "ABS_REL"})
            sequences.append(seq)
        self.assertEqual(*sequences)

    def test_shift_punch_decays_and_wins_over_slip(self):
        self.drive(0)
        early, late = [self.drive(t, 1.6, gear=3, rpm_ratio=1)[0] for t in (0.02, 0.13)]
        self.assertEqual((early[3], late[3]), ("SHIFT", "SHIFT"))
        self.assertGreater(early[2], late[2])
        self.assertEqual(self.drive(0.18, 1.6, gear=3)[0][3], "SLIP")

    def test_threshold_noise_does_not_restart_abs_or_slip(self):
        brake = [self.drive(i/60, 0.699 if i % 2 == 0 else 0.701)[1][3] for i in range(12)]
        self.assertEqual(brake[0], "ABS_REL")
        self.assertEqual(set(brake), {"ABS_REL", "ABS"})
        throttle = [self.drive(1+i/60, 1.351 if i % 2 == 0 else 1.349)[0] for i in range(12)]
        self.assertEqual(throttle[0][2], 0)
        self.assertEqual({item[3] for item in throttle}, {"SLIP"})
        self.assertGreater(max(item[2] for item in throttle), 0)
        self.assertEqual(self.drive(1.2, 1.28)[0][3], "THROTTLE")

    def test_demo_uses_ordinary_effects_and_respects_zero(self):
        tags = set()
        for i in range(16 * run.HZ):
            now = i / run.HZ
            _, sig = run.demo_signals(now, 255, 255)
            tags.update(e[3] for e in run.calculate(self.sim, self.state, sig, now))
        self.assertEqual(tags, {"THROTTLE", "BRAKE", "SLIP", "SHIFT", "ABS", "ABS_REL"})
        self.assertEqual(self.state.shift_count, 2)
        with patch.object(self.sim, "TRIGGER_FORCE_SCALE", 0):
            for mode, p0, p1, tag in self.drive(16, 0.3, gear=5):
                self.assertEqual((mode, p0, p1, tag), (self.sim.TriggerModes.Off, 0, 0, "OFF"))

    def test_demo_always_releases_on_interruption(self):
        pad = SimpleNamespace(state=SimpleNamespace(R2=True, R2_value=255, L2=False, L2_value=0))
        with patch.dict("sys.modules", pydualsense=SimpleNamespace()), \
                patch.object(run, "open_pad", return_value=pad), \
                patch.object(run, "install_console_cleanup"), patch("builtins.print"), \
                patch.object(run, "push", side_effect=KeyboardInterrupt) as push, \
                patch.object(run, "release") as release:
            with self.assertRaises(KeyboardInterrupt):
                run.trigger_demo(None)
        self.assertEqual(push.call_args.args[2][2], 5)
        release.assert_called_once_with(self.sim, pad, (self.sim.TriggerModes.Off, 0, 0, "OFF"))
