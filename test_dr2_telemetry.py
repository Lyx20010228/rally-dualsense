"""用两驱和四驱实测 CSV 验证 DR2 遥测，不需要启动游戏或连接手柄。"""

import csv
import gzip
import math
import os
import select
import socket
import struct
import time
import unittest

import dr2_telemetry as dr2
import wrc_telemetry as wrc

def load_capture(filename):
    """读实测回放数据。

    仓库里存的是 gzip 压缩的 fixtures/，外面克隆下来直接能跑；
    本机老路径留作兜底，方便没压缩的原始抓包直接替换。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "fixtures", filename + ".gz"),
        os.path.join(here, "fixtures", filename),
        "E:/hermes/cache/scratch/" + filename,
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", newline="", encoding="utf-8-sig") as sample:
            rows = csv.reader(sample)
            if next(rows) != ["t"] + [f"f{i}" for i in range(66)]:
                raise ValueError("DR2 实测 CSV 的字段布局不符")
            return [(float(row[0]), tuple(map(float, row[1:]))) for row in rows]
    raise FileNotFoundError(
        "找不到实测回放数据，应位于 fixtures/ 下：" + "、".join(os.path.basename(c) for c in candidates[:2])
    )


class TestDR2Telemetry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_capture("dr2_4wd.csv")

    def packet(self, index, changes=None):
        values = list(self.rows[index][1])
        for field, value in (changes or {}).items():
            values[field] = value
        # 测试编码独立于适配器的 Struct 定义。
        return struct.pack("<66f", *values)

    def frame(self, index, changes=None):
        frame = dr2.parse(self.packet(index, changes), seq=index + 1, ts=self.rows[index][0])
        self.assertIsNotNone(frame, f"实测帧 {index} 解析失败")
        return frame

    def test_wheel_validity(self):
        state = dr2.TelemetryState()
        for i in range(dr2.WHEEL_WARMUP):
            f = state.update(self.frame(i, {25: 15, 26: 14, 27: 15, 28: 14}))
            self.assertIs(dr2.to_signals(f)["wheel_valid"], i+1 >= dr2.WHEEL_WARMUP)
        for i, speed in enumerate((0, 15), dr2.WHEEL_WARMUP):
            f = state.update(self.frame(i, dict.fromkeys(range(25, 29), speed)))
            self.assertIs(dr2.to_signals(f)["wheel_valid"], speed > 0)

    def test_frame_layout_and_units(self):
        """按字段索引解析，负悬挂偏移和原生轮序均保留。"""
        # 选一帧四轮轮速不全相同的实测数据，避免错误重排被对称值掩盖。
        index = next(i for i, (_, v) in enumerate(self.rows) if len(set(v[25:29])) == 4)
        f = self.frame(index)
        v = struct.unpack("<66f", self.packet(index))
        self.assertEqual((dr2.PACKET_SIZE, dr2.FIELD_COUNT, dr2.FRAME.format, dr2.SAMPLE_HZ),
                         (264, 66, "<66f", 80.0))
        self.assertEqual(f.speed, v[7])
        self.assertEqual(f.velocity, v[8:11])
        self.assertTrue(any(x < 0 for x in f.susp_position))
        self.assertEqual(f.susp_position, v[17:21])
        self.assertEqual(f.susp_velocity, v[21:25])
        self.assertEqual(dr2.to_signals(f)["wheel_speed"],
                         [w / dr2.WHEEL_RADIUS_M for w in v[25:29]])
        self.assertEqual((f.throttle, f.steering, f.brakes, f.clutch), v[29:33])
        self.assertEqual((f.g_lat, f.g_lon, f.rpm, f.max_rpm), (v[34], v[35], v[37], v[63]))
        self.assertEqual(f.brake_temp, v[50:54])

    def test_rejects_bad_datagrams(self):
        """丢弃截断包、异版本包及核心字段非有限值。"""
        packet = self.packet(600)
        for data in (b"", packet[:-1], packet + bytes(4), packet + bytes(8),
                     self.packet(600, {7: math.nan}), self.packet(600, {33: math.inf}),
                     self.packet(600, {21: -math.inf})):
            with self.subTest(size=len(data)):
                self.assertIsNone(dr2.parse(data))
        self.assertIsNone(dr2.to_signals(None))
        self.assertIsNone(dr2.TelemetryState().update(None))

    def test_signal_contract_matches_wrc(self):
        """输出逐键对齐 WRC，RPM、车速和 G 保持契约单位。"""
        wrc_keys = wrc.to_signals(wrc.parse(bytes(wrc.FRAME_SIZE))).keys()
        f = self.frame(600)
        sig = dr2.to_signals(f)
        self.assertEqual(sig.keys(), wrc_keys)
        self.assertEqual(sig["gear_label"], "3")
        self.assertAlmostEqual(sig["rpm"], 4863.16, places=2)
        self.assertAlmostEqual(sig["rpm_max"], 7749.26, places=2)
        self.assertAlmostEqual(sig["rpm_ratio"], 4863.16 / 7749.26, places=6)
        self.assertEqual(sig["rpm_scale"], 10.0)
        self.assertEqual(sig["rpm_idle"], 0.0)
        self.assertAlmostEqual(sig["speed_kmh"], 75.49344, places=4)
        self.assertAlmostEqual(sig["g_lat"], 0.820856, places=6)
        self.assertAlmostEqual(sig["g_lon"], -0.25464, places=6)
        self.assertAlmostEqual(dr2.to_signals(f, g_lon_flip=False)["g_lon"],
                               0.25464, places=6)
        self.assertEqual(sig["g_vert"], 0.0)
        self.assertIs(sig["version_ok"], True)
        self.assertEqual((sig["seq"], sig["ts"]), (601, self.rows[600][0]))

    def test_gears_and_rpm_fallback(self):
        """倒挡、空挡、前进档不做偏移，无最大 RPM 时使用兜底值。"""
        for index, gear, label in ((1559, -1, "R"), (5, 0, "N"), (0, 1, "1"), (398, 4, "4")):
            with self.subTest(gear=gear):
                s = dr2.to_signals(self.frame(index))
                self.assertEqual((s["gear"], s["gear_label"]), (gear, label))
        for maximum in (0.0, -1.0):
            s = dr2.to_signals(self.frame(600, {63: maximum}))
            self.assertEqual(s["rpm_max"], 8000.0)
            self.assertAlmostEqual(s["rpm_ratio"], 4863.16 / 8000, places=6)
        self.assertEqual(dr2.to_signals(self.frame(600, {63: 1}))['rpm_ratio'], 1.2)

    def test_live_pedals_take_priority(self):
        """遥测零开度也是有效值；仅在缺失时使用手柄值。"""
        for index, expected in ((600, (255, 0)), (1648, (0, 255))):
            s = dr2.to_signals(self.frame(index), pedal=80, brake=60)
            self.assertEqual((s["pedal"], s["brake"]), expected)
        s = dr2.to_signals(self.frame(600, {29: 0.5, 31: 0.25}))
        self.assertEqual((s["pedal"], s["brake"]), (127, 63))
        f = self.frame(600, {29: math.nan, 31: math.inf})
        s = dr2.to_signals(f, pedal=80, brake=60)
        self.assertEqual((s["pedal"], s["brake"]), (80, 60))
        s = dr2.to_signals(f, pedal=999, brake=-1)
        self.assertEqual((s["pedal"], s["brake"]), (255, 0))

    def test_wheel_frame_gate_and_absolute_thresholds(self):
        """轮速未更新时拦截；有有效轮速时按车速切换判据。"""
        cases = (
            (10, (0, 0.25, 0.5, 20), False, (), ()),
            (10, (0, 0.5, 0.5, 20), True, (0, 1, 2), (3,)),
            (10, (6.5, 7, 13.5, 14), True, (0,), (3,)),
            (2, (0, 1, 5, 6), True, (), (3,)),
        )
        state = dr2.TelemetryState()
        for i in range(dr2.WHEEL_WARMUP):
            state.update(self.frame(i, {25: 10, 26: 11, 27: 10, 28: 12}))
        for index, (speed, wheels, valid, lock, slip) in enumerate(cases, dr2.WHEEL_WARMUP):
            with self.subTest(speed=speed, wheels=wheels):
                changes = {7: speed, **{25 + i: w for i, w in enumerate(wheels)}}
                f = state.update(self.frame(index, changes))
                s = dr2.to_signals(f)
                self.assertIs(f.wheel_frame_valid, valid)
                self.assertFalse(f.wheel_fake)
                self.assertEqual(s["wheel_speed"],
                                 [w / dr2.WHEEL_RADIUS_M for w in wheels])
                self.assertEqual(s["lock"], [i in lock for i in range(4)])
                self.assertEqual(s["slip"], [i in slip for i in range(4)])
                self.assertIs(s["lock_any"], bool(lock))
                self.assertIs(s["slip_any"], bool(slip))

    def test_real_2wd_crash_wheel_states(self):
        """用撞墙前一个完整窗口及撞墙帧验证规格 9.4。"""
        rows = load_capture("dr2_capture.csv")
        state = dr2.TelemetryState()
        expected = {3182: (39.899, [False] * 4, [True, True, False, False]),
                    # 低速收车 2.17 m/s，最快轮 4.04 m/s，不再因越过 2 m/s 突然抓放。
                    3184: (39.923, [False] * 4, [False] * 4)}
        for i in range(3182 - 400, 3185):
            ts, values = rows[i]
            f = state.update(dr2.parse(struct.pack("<66f", *values), seq=i + 1, ts=ts))
            if i in expected:
                with self.subTest(index=i):
                    offset, lock, slip = expected[i]
                    self.assertAlmostEqual(ts - rows[0][0], offset, places=3)
                    self.assertTrue(f.wheel_frame_valid)
                    self.assertFalse(f.wheel_fake)
                    s = dr2.to_signals(f)
                    self.assertEqual(s["lock"], lock)
                    self.assertEqual(s["slip"], slip)

    def test_vehicle_gate_recovers_only_when_reliable(self):
        """400 个有效样本中，同速 >20% 时禁用，低于 10% 才能恢复。"""
        state = dr2.TelemetryState()
        same = {7: 10, 25: 15, 26: 15, 27: 15, 28: 15}
        varied = {7: 10, 25: 15, 26: 10, 27: 10, 28: 10}
        for i in range(900):
            f = state.update(self.frame(i, same if 400 <= i <= 480 else varied))
            blocked = 480 <= i < 841
            self.assertIs(f.wheel_fake, blocked, f"第 {i + 1} 帧")
            self.assertIs(dr2.to_signals(f)["slip_any"], i+1 >= dr2.WHEEL_WARMUP and not blocked)

    def test_stationary_packets_cannot_poison_gate(self):
        state = dr2.TelemetryState()
        for i in range(107):
            state.update(self.frame(i, dict.fromkeys(range(25, 29), 0)))
        f = state.update(self.frame(107, dict.fromkeys(range(25, 29), 15)))
        self.assertFalse(f.wheel_fake)
        self.assertEqual(f.wheel_status, "checking")
        self.assertFalse(dr2.to_signals(f)["slip_any"])
        for i in range(108, 108 + dr2.WHEEL_WARMUP):
            f = state.update(self.frame(i, {7: 10, 25: 15, 26: 11, 27: 10, 28: 9}))
        self.assertTrue(dr2.to_signals(f)["slip_any"])

    def test_position_calibration_warmup_and_eviction(self):
        """逐轮标定；第 30 帧生效，第 241 帧淘汰第 1 帧。"""
        state = dr2.TelemetryState()
        positions = []
        for i in range(241):
            f = state.update(self.frame(i))
            positions.append(f.susp_position)
            if i < 29:
                self.assertEqual(dr2.to_signals(f)["susp"], [0.5] * 4)
            if i in (29, 239, 240):
                wheels = list(zip(*positions[-240:]))
                expected = [0.5 if max(w) - min(w) < 1.0 else
                            (w[-1] - min(w)) / (max(w) - min(w)) for w in wheels]
                self.assertEqual(dr2.to_signals(f)["susp"], expected)
                self.assertGreater(len(set(expected)), 1)
        full_fl = [p[0] for p in positions]
        self.assertNotEqual(min(full_fl), min(full_fl[1:]))
        self.assertEqual(dr2.to_signals(f), dr2.to_signals(f))
        self.assertEqual(dr2.to_signals(dr2.TelemetryState().update(self.frame(240)))["susp"],
                         [0.5] * 4)

    def test_position_small_span_stays_neutral(self):
        """负偏移加不到 1 mm 的变化时保持中性；恰好 1 mm 可以标定。"""
        state = dr2.TelemetryState()
        for i in range(30):
            f = state.update(self.frame(i, {17: -20 + 0.25 * (i % 2), 18: -20 + i % 2}))
        self.assertEqual(f.susp[:2], (0.5, 1.0))

    def test_velocity_uses_absolute_rolling_percentile(self):
        """悬挂速度按每轮绝对值第 95 分位归一化，翻转符号结果不变。"""
        state, mirrored = dr2.TelemetryState(), dr2.TelemetryState()
        velocities = []
        for i in range(241):
            f = state.update(self.frame(i))
            velocities.append(f.susp_velocity)
            other = mirrored.update(self.frame(i, {21 + j: -v for j, v in enumerate(f.susp_velocity)}))
            self.assertEqual(f.susp_speed, other.susp_speed)
            if i in (19, 239, 240):
                for wheel, history in zip(f.susp_speed, zip(*velocities[-240:])):
                    # 20 个样本排除最大的 1 个，240 个样本排除最大的 12 个。
                    skip = 1 if i == 19 else 12
                    reference = sorted(map(abs, history), reverse=True)[skip]
                    expected = min(1.0, abs(history[-1]) / reference) if reference else 0.0
                    self.assertAlmostEqual(wheel, expected)
        zero = dr2.TelemetryState().update(self.frame(0, dict.fromkeys(range(21, 25), 0)))
        self.assertEqual(zero.susp_speed, (0.0,) * 4)

    def test_real_crash_and_refractory(self):
        """四驱撞墙触发；0.45 秒内第二次骤减被抑制，期满可以再触发。"""
        state = dr2.TelemetryState()
        events = [i for i in range(4155, 4165) if state.update(self.frame(i)).crash]
        self.assertEqual(events, [4157])
        state.update(self.frame(4156), now=self.rows[4157][0] + 0.4)
        self.assertFalse(state.update(self.frame(4157), now=self.rows[4157][0] + 0.4125).crash)
        state.update(self.frame(4156), now=self.rows[4157][0] + 0.5)
        self.assertTrue(state.update(self.frame(4157), now=self.rows[4157][0] + 0.5125).crash)

    def test_crash_requires_both_conditions_and_deceleration(self):
        """重刹和大悬挂冲程不误报；速度上升及无正时间差也不触发。"""
        for indices in (range(1648, 1656),):
            state = dr2.TelemetryState()
            self.assertFalse(any(state.update(self.frame(i)).crash for i in indices))
        # 1289~1298 原本列在「不误报」里，但那一段是真实落地冲击：速度在
        # 0.12 秒内从 24.05 掉到 19.64，悬挂速度冲到 1295，dv 连续 45~67。
        # CRASH_DV 降到 60 之后 1291 会触发一次，后续重复由 0.45s 不应期压住。
        # 这是预期行为，不是大悬挂冲程误报。
        state = dr2.TelemetryState()
        fired = [i for i in range(1289, 1298) if state.update(self.frame(i)).crash]
        self.assertEqual(fired, [1291])
        state = dr2.TelemetryState()
        state.update(self.frame(4156))
        f = self.frame(4157, {21: -250, 22: 250, 23: 0, 24: 0})
        self.assertFalse(state.update(f).crash)
        state = dr2.TelemetryState()
        state.update(self.frame(4156), now=1.0)
        self.assertFalse(state.update(self.frame(4157), now=1.0).crash)
        self.assertFalse(state.update(self.frame(4157, {7: 45}), now=1.0125).crash)
        # 只改速度差，用精确的 0.125 秒验证 60 阈值边界：
        # dv=112 已过硬门槛，dv=57.6 不该触发。
        for speed, expected in ((16.0, True), (22.5, True), (22.8, False)):
            state = dr2.TelemetryState()
            state.update(self.frame(4156, {7: 30}), now=0.0)
            self.assertIs(state.update(self.frame(4157, {7: speed}), now=0.125).crash, expected)

    def test_udp_loopback(self):
        """实际走本机 UDP：合法包可读，异版本丢弃，收包序号继续递增。"""
        with dr2.UdpReader() as reader, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            self.assertIsNone(reader.read())
            # 每批发送后等待可读，避免把调度延迟误当作没有数据报。
            for index, extra, seq in ((600, 0, 1), (600, 4, None), (600, 8, None), (4157, 0, 4)):
                start = time.time()
                sender.sendto(self.packet(index) + bytes(extra), ("127.0.0.1", 20777))
                ready, _, _ = select.select([reader._socket], [], [], 1.0)
                self.assertTrue(ready, "本机 UDP 未在等待期内收到数据报")
                f = reader.read()
                if seq is None:
                    self.assertIsNone(f)
                else:
                    self.assertIsNotNone(f)
                    self.assertEqual(f.seq, seq)
                    self.assertGreaterEqual(f.ts, start)
                    self.assertLessEqual(f.ts, time.time())
                    self.assertAlmostEqual(f.speed, self.rows[index][1][7], places=5)
        self.assertIsNone(reader.read())

    def test_full_capture_replay(self):
        """离线回放 5463 帧，验证信号数值有界且撞击只落在既定两帧。"""
        self.assertEqual(len(self.rows), 5463)
        state = dr2.TelemetryState()
        crashes, peak_speed = [], 0.0
        first_fake = None
        for i in range(len(self.rows)):
            f = state.update(self.frame(i))
            s = dr2.to_signals(f)
            if f.wheel_fake and first_fake is None:
                first_fake = f.seq
            if first_fake is not None:
                self.assertTrue(f.wheel_fake)
            self.assertEqual(s["lock"], [False] * 4, f"第 {f.seq} 帧")
            self.assertEqual(s["slip"], [False] * 4, f"第 {f.seq} 帧")
            self.assertFalse(s["lock_any"] or s["slip_any"])
            self.assertTrue(all(0.0 <= x <= 1.0 for x in s["susp"] + list(f.susp_speed)))
            self.assertTrue(all(math.isfinite(s[k]) for k in ("rpm", "speed_kmh", "g_lat", "g_lon")))
            self.assertTrue(0 <= s["pedal"] <= 255 and 0 <= s["brake"] <= 255)
            self.assertGreaterEqual(s["speed_kmh"], 0.0)
            peak_speed = max(peak_speed, s["speed_kmh"])
            if f.crash:
                crashes.append(i)
        self.assertEqual(first_fake, 107 + dr2.WHEEL_WARMUP)
        self.assertAlmostEqual(peak_speed, 96.49332, places=3)
        # 4157 是原来的重度撞击；1291 是 CRASH_DV 从 150 降到 60 之后
        # 才救回来的中等撞击（悬挂速度 756 已过硬门槛）。
        self.assertEqual(crashes, [1291, 4157])

class TestSynthReplay(unittest.TestCase):
    def test_crash_frames_match_recordings(self):
        import haptics_synth as hs
        for filename, expected in [('dr2_capture.csv', [3180]), ('dr2_4wd.csv', [1291, 4157])]:
            with self.subTest(capture=filename):
                state = dr2.TelemetryState()
                synth = hs.HapticSynth(peak_sink=lambda *args: None)
                events = []
                for i, (ts, values) in enumerate(load_capture(filename)):
                    frame = dr2.parse(struct.pack("<66f", *values), seq=i+1, ts=ts)
                    synth.update(dr2.to_signals(state.update(frame)), i * dr2.PACKET_DT)
                    if synth.n_crashes > len(events):
                        events.append(i)
                self.assertEqual(events, expected)
