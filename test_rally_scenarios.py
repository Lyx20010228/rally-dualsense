"""行驶片段、冷启动和边界条件。无需 USB 或音频设备。"""

from collections import Counter
import math
from statistics import correlation
import unittest
from unittest.mock import patch

import dr2_telemetry as dr
import haptics_synth as hs
import mock_patch
import run
import wrc_telemetry as wt
from test_dr2_telemetry import load_capture


def make_synth(**kwargs):
    return hs.HapticSynth(peak_sink=lambda *_: None, gain=1.60, **kwargs)


def packet(i, clock=None, speed=20.0, gear=2, wheels=(20, 21, 20, 21), pos=0.0,
           rpm_limit=800, velocity=0.0):
    x = [0.0]*66
    x[0] = i*dr.PACKET_DT if clock is None else clock
    x[7], x[10], x[16] = speed, speed if gear >= 0 else -speed, 1.0
    x[17:21], x[21:25], x[25:29] = [pos]*4, [velocity]*4, wheels
    x[33], x[37], x[63] = gear, 450, rpm_limit
    return dr.parse(dr.FRAME.pack(*x), i+1, i*dr.PACKET_DT)


def rms(samples):
    return math.sqrt(sum(x*x for x in samples)/len(samples))


class TestDriveSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.two = load_capture("dr2_capture.csv")
        cls.four = load_capture("dr2_4wd.csv")

    def replay(self, rows, start=0, end=None, state=None, offset=0):
        adapter = state or dr.TelemetryState()
        s = make_synth()
        hits, counts = [], Counter()
        for i, (_, values) in enumerate(rows[start:end]):
            t = offset + i*dr.PACKET_DT
            f = adapter.update(dr.parse(dr.FRAME.pack(*values), i+1, t))
            sig = dr.to_signals(f)
            counts["valid"] += sig["wheel_valid"]
            counts["slip"] += sig["slip_any"]
            counts["lock"] += sig["lock_any"]
            s.update(sig, t)
            if s.n_crashes > len(hits):
                hits.append(start+i)
        return hits, counts, s

    def test_switch_vehicles_both_directions(self):
        expected = self.replay(self.two)[1]
        self.assertGreater(expected["valid"], 4000)
        state = dr.TelemetryState()
        first = self.replay(self.four, state=state)
        self.assertEqual(first[1]["valid"], 0)
        second = self.replay(self.two, state=state, offset=75)
        self.assertEqual(second[1], expected)
        self.assertEqual(second[0], [3180])
        third = self.replay(self.four, state=state, offset=152)
        self.assertEqual(third[1]["valid"], 0)
        self.assertEqual(state.session, 2)

    def test_pause_manual_reset_and_different_rev_limit(self):
        state = dr.TelemetryState()
        for i in range(40):
            f = state.update(packet(i))
        self.assertEqual(f.wheel_status, "ready")
        paused = state.update(packet(500, clock=0.52))
        self.assertEqual((paused.session, paused.wheel_status), (0, "ready"))
        # 一个异常限转值不能认定换车，连续多包变化才重新标定。
        self.assertEqual(state.update(packet(501, clock=0.54, rpm_limit=900)).session, 0)
        for i in range(502, 505):
            f = state.update(packet(i, clock=0.55+(i-502)*0.01, rpm_limit=900))
        self.assertEqual((f.session, f.wheel_status), (1, "checking"))
        state.reset()
        self.assertEqual(state.update(packet(510)).session, 2)

    def test_restart_without_pause_clears_gear_and_contact(self):
        state = dr.TelemetryState()
        grip = wt.TelemetryState()
        s = make_synth()
        for t, f in enumerate((packet(0, clock=99), packet(1, clock=0, gear=1, speed=1))):
            sig = dr.to_signals(state.update(f))
            grip.update(sig, t/60)
            s.update(sig, t/60)
        self.assertEqual((state.session, grip.shift_count, s.n_shifts, s.n_crashes), (1, 0, 0, 0))

    def test_signed_reverse_requires_vehicle_direction(self):
        state = dr.TelemetryState()
        for i in range(40):
            f = state.update(packet(i, gear=-1, wheels=(-22, -20, -21, -20)))
        self.assertTrue(dr.to_signals(f)["wheel_valid"])
        self.assertFalse(dr.to_signals(f)["lock_any"])
        self.assertEqual(f.wheel_speed, (-22, -20, -21, -20))
        for gear, wheels in ((1, (-20,)*4), (-1, (20,)*4)):
            f = state.update(packet(41, gear=gear, wheels=wheels))
            self.assertFalse(dr.to_signals(f)["wheel_valid"])

    def test_cold_attach_near_recorded_impacts(self):
        for rows, anchor in ((self.two, 3180), (self.four, 1291), (self.four, 4157)):
            for lead in (1, 3, 27, 29, 30, 31, 34, 39, 40, 41, 75, 110, 240):
                with self.subTest(anchor=anchor, lead=lead):
                    hits, _, s = self.replay(rows, anchor-lead, anchor+5)
                    self.assertEqual(hits, [anchor])
                    if anchor == 3180:
                        self.assertGreater(s.crash_strength, .99)

    def test_unused_suspension_range_and_recalibration(self):
        state = dr.TelemetryState()
        s = make_synth()
        for i in range(320):
            # 首次满量程、量程掉回 0、同一轮重新标定。
            f = state.update(packet(i, pos=min(1.0, i/29) if i < 300 else 3.0))
            s.update(dr.to_signals(f), i*dr.PACKET_DT)
            if i in (29, 300):
                self.assertEqual(f.susp_delta, (0.0,)*4)
        self.assertEqual((s.n_impacts, s.n_landings, s.n_crashes), (0, 0, 0))

    def test_no_false_landing_in_first_50_packets(self):
        for rows in (self.two, self.four):
            self.assertEqual(self.replay(rows, end=50)[2].n_landings, 0)

    def test_calibration_still_allows_velocity_impulse(self):
        s, state = make_synth(), dr.TelemetryState()
        for i in range(30):
            f = state.update(packet(i, speed=20 if i < 29 else 3, pos=i/29))
            s.update(dr.to_signals(f), i*dr.PACKET_DT)
        self.assertEqual(s.n_crashes, 1)
        self.assertEqual(s.last_event[:2], ("crash", "speed"))


class TestFeedbackContinuity(unittest.TestCase):
    def setUp(self):
        self.sim = run.load_effects()

    def drive(self, state, t, speed, wheels, brake=False):
        lock, slip = wt.wheel_states(speed, wheels)
        sig = dict(gear=1, rpm=3000, rpm_ratio=.45, speed_kmh=speed*3.6,
                   wheel_speed=[x/wt.WHEEL_RADIUS_M for x in wheels],
                   lock_any=any(lock), slip_any=any(slip), brake_valid=True,
                   brake=255 if brake else 0, pedal=0 if brake else 255)
        return run.calculate(self.sim, state, sig, t)

    def test_no_force_step_at_two_meters_per_second(self):
        for wheels, brake in [([1.94, 2.04, 3, 3.2], False), ([1.2, 1.25, 1.95, 2], True)]:
            state = wt.TelemetryState()
            out = [self.drive(state, i/60, speed, wheels, brake)[int(brake)]
                   for i, speed in enumerate([1.99, 2.01]*12)]
            self.assertEqual(len(set(out)), 1)
            self.assertEqual(out[0][2], 56 if brake else 5)

    def test_abs_has_support_and_fades_to_stop(self):
        values = [self.drive(wt.TelemetryState(), 0, speed, [0]*4, True)[1][2]
                  for speed in (10, 4, 3.5, 3.0, 2.5, 2.0, 1.0)]
        self.assertEqual(values, sorted(values))
        self.assertEqual((values[0], values[-1]), (16, 56))
        self.assertGreaterEqual(len(set(values)), 5)

    def test_spin_and_grip_share_thresholds(self):
        for speed, fast, slip in [(0, 9, True), (5, 7, True), (20, 24, False), (20, 29, True)]:
            wheels = [speed]*3 + [fast]
            r, _ = self.drive(wt.TelemetryState(), 0, speed, wheels)
            s = make_synth()
            s.update(dict(speed_kmh=speed*3.6, wheel_speed=[x/wt.WHEEL_RADIUS_M for x in wheels]), 0)
            self.assertEqual((r[-1] == "SLIP", s.t_slip > 0), (slip, slip))

    def test_mid_travel_warning_survives_quantization(self):
        state = wt.TelemetryState()
        for pedal in (115, 155, 195):
            state.slip_level = 0.0
            baseline = self.sim.effect_for_r2(state, pedal, 0.5, 0)[2]
            state.slip_level = 0.30
            self.assertEqual(self.sim.effect_for_r2(state, pedal, 0.5, 0)[2], baseline-1)

    def test_shift_scales_continuously_with_master(self):
        amps = []
        for level in (0, .01, .35, .55, .70, 1):
            with patch.object(self.sim, "TRIGGER_FORCE_SCALE", level):
                state = wt.TelemetryState()
                state.shift_until = 0.14
                amps.append(self.sim.effect_for_r2(state, 255, .3, 0)[2])
        self.assertEqual(amps, [0, 2, 89, 140, 178, 255])

    def test_audio_resets_shift_and_limits_clock_jitter(self):
        s = make_synth()
        s.update(dict(gear=3, speed_kmh=72, susp=[0]*4), 0)
        s.update(dict(gear=3, speed_kmh=71.46, susp=[.05]*4), .001)
        self.assertEqual(s.n_crashes, 0)
        s.update(None, .5)
        s.update(dict(gear=1), .7)
        self.assertEqual((s.n_shifts, s.n_crashes), (0, 0))

    def test_weak_scrape_does_not_mask_a_hard_wall(self):
        s = make_synth()
        s.update(dict(speed_kmh=72, g_lat=2.1), 0)
        s.render(240)
        s.update(dict(speed_kmh=0), .08)
        self.assertEqual(s.n_crashes, 2)
        reference = make_synth()
        reference.update(dict(speed_kmh=72), 0)
        reference.update(dict(speed_kmh=0), .08)
        self.assertGreater(reference.crash_strength, .90)
        self.assertAlmostEqual(s.crash_strength, reference.crash_strength)


class TestTerrain(unittest.TestCase):
    def test_two_sided_landing_rebound_and_decay(self):
        s = make_synth()
        for i in range(10):
            s.update(dict(speed_kmh=90, susp=[.15]*4), i/60)
        s.update(dict(speed_kmh=89, susp=[.55]*4), 10/60)
        s.update(dict(speed_kmh=89, susp=[.18]*4), 11/60)
        self.assertEqual((s.n_landings, s.n_crashes), (1, 0))
        s.t_road = [0.0, 0.0]
        y = s.render(1200)
        self.assertEqual(y[::2], y[1::2])
        self.assertGreater(rms(y[400:600]), .08)
        self.assertLess(rms(y[-100:]), .001)
        self.assertLessEqual(max(map(abs, y)), 1)

    def test_hard_wall_wins_over_vertical_impact(self):
        s = make_synth()
        s.update(dict(speed_kmh=90, susp=[0]*4), 0)
        s.update(dict(speed_kmh=10, susp=[.5]*4, g_vert=3), .02)
        self.assertEqual((s.n_landings, s.n_crashes), (0, 1))

    def test_sustained_scrape_is_directional_and_needs_evidence(self):
        for side in (0, 1):
            s = make_synth()
            for i in range(30):
                move = [0.0]*4
                move[side] = move[side+2] = .09 * (i % 2)
                s.update(dict(speed_kmh=90, g_lat=1.9, susp=move), i/60)
            self.assertEqual((s.n_scrapes, s.n_crashes), (1, 0))
            self.assertGreater(s.t_scrape[side], 0)
            self.assertEqual(s.t_scrape[1-side], 0)
            y = s.render(300)
            self.assertGreater(rms(y[side::2]), 2*rms(y[1-side::2]))
            s.update(dict(speed_kmh=90, g_lat=1.9, susp=move), .65)
            self.assertEqual(s.t_scrape, [0.0, 0.0])
        s = make_synth()
        for i in range(30):
            s.update(dict(speed_kmh=90, g_lat=1.9, susp=[.09*(i%2)]*4), i/60)
        self.assertEqual(s.n_scrapes, 0)

    def test_texture_has_detail_without_permanent_antiphase(self):
        levels = []
        for displacement in (0, .005, .03):
            s = make_synth()
            for i in range(25):
                s.update(dict(speed_kmh=80, susp=[displacement*(i%2)]*4), i/60)
            y = s.render(2400)
            levels.append(rms(y))
            if displacement:
                self.assertLess(abs(correlation(y[::2], y[1::2])), .8)
        self.assertEqual(levels[0], 0)
        self.assertGreater(levels[2], 2*levels[1])

    def test_dr2_demo_uses_the_real_parser(self):
        with patch.object(wt, "parse", side_effect=AssertionError("不能使用 WRC 布局")), \
             patch.object(dr, "parse", wraps=dr.parse) as parse, \
             patch("builtins.print") as output:
            self.assertEqual(run.dry_run(8, 1.6, game="dr2"), 0)
        self.assertEqual(parse.call_count, 638)
        output.assert_any_call("触觉事件：撞击 1，落地 1，擦碰 1")

    def test_road_demo_has_clear_sides_and_increasing_texture(self):
        values = []
        for label, samples in run.road_samples(1.6):
            self.assertEqual(len(samples), 2*hs.FS_OUT*84//run.HZ)
            self.assertTrue(max(map(abs, samples)) <= 1.0)
            values.append((rms(samples[0::2]), rms(samples[1::2])))
        self.assertEqual(len(values), 8)
        smooth, fine, coarse, left, right, landing, scrape, wall = values
        self.assertLess(max(smooth), min(fine)/5)
        self.assertLess(max(fine), min(coarse))
        self.assertGreater(left[0], left[1]*2)
        self.assertGreater(right[1], right[0]*2)
        self.assertGreater(scrape[0], scrape[1]*2)
        self.assertLess(max(landing), 1.20*min(landing))
        self.assertGreater(min(wall), 2*max(landing))

    def test_wrc_upshifts_do_not_invent_collisions(self):
        s = make_synth()
        for i in range(480):
            f = wt.parse(mock_patch.build_frame(2*i/60, i*2))
            s.update(wt.to_signals(f), i/60)
        self.assertEqual((s.n_shifts, s.n_crashes), (4, 0))
