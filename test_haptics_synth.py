# -*- coding: utf-8 -*-
"""haptics_synth.py（B1 遥测合成）单测 —— 零依赖，不需要手柄/声卡/游戏。

验的是「每个物理量到底有没有变成对应的振动」：
  * 转速 → 基频是否跟着变（Goertzel 单频能量比对，不是看形状）
  * 悬挂抖动 → 路面层是否起来；左右轮是否分侧
  * 轮速超车速 → 打滑层是否起来
  * 悬挂突变 → 冲击是否只算一次（不应期）
  * 挡位跳变 → 咔哒是否出现
  * 无遥测 → 是否真的静音
  * 增益开大 → 是否被限幅（不能冲爆 3/4 声道）
"""

import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import haptics_synth as hs


def setUpModule():
    # 本文件里的合成遥测一律写临时目录，不污染真机日志。
    log_dir = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(log_dir.cleanup)
    log_location = patch.object(hs, "__file__", os.path.join(log_dir.name, "haptics_synth.py"))
    log_location.start()
    unittest.addModuleCleanup(log_location.stop)


def sig(**kw):
    """构造一帧 to_signals() 形状的字典，默认是一台静止怠速的车。"""
    base = {
        "rpm": 900.0, "rpm_max": 8000.0, "rpm_ratio": 0.11, "pedal": 0,
        "susp": [0.5, 0.5, 0.5, 0.5], "speed_kmh": 0.0,
        "wheel_speed": [0.0, 0.0, 0.0, 0.0], "gear": 1, "g_lon": 0.0,
    }
    base.update(kw)
    return base


def render(synth, n=hs.FS_GEN, up=True):
    low = synth.render(n)
    return hs.upsample(low) if up else low


def energy(samples, freq, fs=hs.FS_OUT):
    return hs.goertzel(samples, freq, fs)


class TestEngineFrequency(unittest.TestCase):
    def test_f0_formula(self):
        """4 缸四冲程：3000 rpm → 100 Hz，6000 rpm → 200 Hz。"""
        s = hs.HapticSynth()
        s.update(sig(rpm=3000.0, rpm_ratio=0.375, pedal=200), now=0.0)
        self.assertAlmostEqual(s.f0_target, 100.0, delta=0.01)
        s.update(sig(rpm=6000.0, rpm_ratio=0.75, pedal=255), now=0.1)
        self.assertAlmostEqual(s.f0_target, 200.0, delta=0.01)

    def test_3000rpm_energy_peaks_at_100hz(self):
        s = hs.HapticSynth()
        s.update(sig(rpm=3000.0, rpm_ratio=0.375, pedal=200), now=0.0)
        out = render(s)
        left = out[0::2]
        e100 = energy(left, 100.0)
        e60 = energy(left, 60.0)
        e200 = energy(left, 200.0)
        self.assertGreater(e100, e60 * 3, "100 Hz 没有压过 60 Hz：%.2e vs %.2e" % (e100, e60))
        self.assertGreater(e100, e200, "基频应强于二次谐波：%.2e vs %.2e" % (e100, e200))

    def test_6000rpm_peak_moves_to_200hz(self):
        s = hs.HapticSynth()
        s.update(sig(rpm=6000.0, rpm_ratio=0.75, pedal=255), now=0.0)
        left = render(s)[0::2]
        self.assertGreater(energy(left, 200.0), energy(left, 100.0),
                           "转速翻倍后基频没上移")

    def test_engine_follows_throttle(self):
        """关油门时引擎层要弱于全油门（同样转速下）。"""
        a = hs.HapticSynth()
        a.update(sig(rpm=4000.0, rpm_ratio=0.5, pedal=0), now=0.0)
        a.render(hs.FS_GEN)
        b = hs.HapticSynth()
        b.update(sig(rpm=4000.0, rpm_ratio=0.5, pedal=255), now=0.0)
        b.render(hs.FS_GEN)
        self.assertGreater(b.e_engine, a.e_engine)


class TestRoadLayer(unittest.TestCase):
    def test_static_susp_no_road(self):
        """悬挂不动（平路）→ 路面层必须为 0。"""
        s = hs.HapticSynth()
        for i in range(10):
            s.update(sig(speed_kmh=60.0), now=i / 60.0)
        self.assertEqual(s.t_road, [0.0, 0.0])

    def test_oscillating_susp_raises_road(self):
        """悬挂在动 → 路面层起来。"""
        s = hs.HapticSynth()
        s.update(sig(susp=[0.5] * 4, speed_kmh=60.0), now=0.0)
        s.update(sig(susp=[0.62, 0.62, 0.62, 0.62], speed_kmh=60.0), now=0.0167)
        self.assertGreater(min(s.t_road), 0.0, "悬挂动了路面层还是 0")

    def test_left_right_split(self):
        """只有左侧两轮在动 → 左侧路面层起、右侧保持 0。"""
        s = hs.HapticSynth()
        s.update(sig(susp=[0.5, 0.5, 0.5, 0.5], speed_kmh=80.0), now=0.0)
        # susp 顺序 FL,FR,RL,RR → 前两个是左…不，是 FL,FR；左=0+2，右=1+3
        s.update(sig(susp=[0.70, 0.5, 0.70, 0.5], speed_kmh=80.0), now=0.0167)
        self.assertGreater(s.t_road[0], 0.0, "左轮动了左侧没起来")
        self.assertEqual(s.t_road[1], 0.0, "右轮没动右侧却起来了")

    def test_stationary_blocks_road(self):
        """车停着晃悬挂（比如原地压车）→ 路面层要压掉，不该震动。"""
        s = hs.HapticSynth()
        s.update(sig(susp=[0.5] * 4, speed_kmh=0.0), now=0.0)
        s.update(sig(susp=[0.75] * 4, speed_kmh=0.0), now=0.0167)
        self.assertEqual(s.t_road, [0.0, 0.0], "静止时不该有路面震动")


class TestSlipLayer(unittest.TestCase):
    def test_no_slip_below_threshold(self):
        s = hs.HapticSynth()
        # 轮速 ≈ 车速
        s.update(sig(speed_kmh=72.0, wheel_speed=[62.5, 62.5, 62.5, 62.5]), now=0.0)
        self.assertEqual(s.t_slip, 0.0)

    def test_slip_rises_with_excess(self):
        s = hs.HapticSynth()
        # 车速 72 km/h = 20 m/s；轮速 90 rad/s × 0.32 = 28.8 m/s → 超出 8.8
        s.update(sig(speed_kmh=72.0, wheel_speed=[90.0, 90.0, 90.0, 90.0]), now=0.0)
        self.assertGreater(s.t_slip, 0.5, "打滑量 8.8 m/s 却没起来：%r" % s.t_slip)


class TestImpact(unittest.TestCase):
    def test_susp_jump_triggers_once(self):
        s = hs.HapticSynth()
        s.update(sig(susp=[0.4] * 4), now=0.0)
        s.update(sig(susp=[0.8] * 4), now=0.0167)
        self.assertEqual(s.n_impacts, 1, "冲击没触发")

    def test_refractory_blocks_burst(self):
        """不应期内的连续突变只算一次——否则会变成持续振动而不是「硌一下」。"""
        s = hs.HapticSynth()
        s.update(sig(susp=[0.4] * 4), now=0.0)
        s.update(sig(susp=[0.8] * 4), now=0.0167)
        s.update(sig(susp=[0.4] * 4), now=0.0334)
        s.update(sig(susp=[0.8] * 4), now=0.0501)
        self.assertEqual(s.n_impacts, 1, "不应期失效，连报 %d 次" % s.n_impacts)

    def test_after_refractory_triggers_again(self):
        s = hs.HapticSynth()
        s.update(sig(susp=[0.4] * 4), now=0.0)
        s.update(sig(susp=[0.8] * 4), now=0.0167)
        s.update(sig(susp=[0.4] * 4), now=0.2)
        s.update(sig(susp=[0.8] * 4), now=0.3)
        self.assertEqual(s.n_impacts, 2, "过了不应期应该能再触发")

    def test_impact_produces_transient(self):
        """冲击必须真的在波形上冒出来（峰值高于无冲击时）。"""
        quiet = hs.HapticSynth()
        quiet.update(sig(susp=[0.5] * 4), now=0.0)
        quiet_peak = max(abs(v) for v in quiet.render(hs.FS_GEN))

        loud = hs.HapticSynth()
        loud.update(sig(susp=[0.4] * 4), now=0.0)
        loud.update(sig(susp=[0.9] * 4), now=0.0167)
        loud_peak = max(abs(v) for v in loud.render(hs.FS_GEN))
        self.assertGreater(loud_peak, quiet_peak * 1.5,
                           "有冲击时峰值 %.3f 没高过平路 %.3f" % (loud_peak, quiet_peak))


class TestShift(unittest.TestCase):
    def test_gear_change_counts(self):
        s = hs.HapticSynth()
        s.update(sig(gear=2), now=0.0)
        s.update(sig(gear=3), now=0.0167)
        self.assertEqual(s.n_shifts, 1)

    def test_same_gear_not_counted(self):
        s = hs.HapticSynth()
        for i in range(5):
            s.update(sig(gear=3), now=i / 60.0)
        self.assertEqual(s.n_shifts, 0)

    def test_clicks_sent(self):
        """换挡要发完整的一串咔哒，不是单个。次数由 SHIFT_CLICKS 决定。"""
        s = hs.HapticSynth()
        s.update(sig(gear=2), now=0.0)
        s.update(sig(gear=3), now=0.0167)
        self.assertEqual(s.shift_left, hs.SHIFT_CLICKS)
        s.render(int(hs.FS_GEN * 0.2))     # 0.2 秒够发完一整串
        self.assertEqual(s.shift_left, 0, "咔哒没发完")


class TestSilence(unittest.TestCase):
    def test_none_signal_decays_to_silence(self):
        """没有遥测（游戏没开/补丁没装）→ 必须静下来，不能一直震。"""
        s = hs.HapticSynth()
        s.update(sig(rpm=5000.0, rpm_ratio=0.6, pedal=255), now=0.0)
        s.render(hs.FS_GEN)
        s.update(None, now=1.0)
        out = s.render(hs.FS_GEN * 2)
        # 淡出允许有 ~100 ms 过渡（突然截断会出咔哒声），之后必须彻底静下来
        tail = out[len(out) // 4:]
        peak = max(abs(v) for v in tail)
        self.assertLess(peak, 1e-3, "断掉遥测 0.5 秒后仍在振：峰值 %.4f" % peak)

    def test_silence_has_no_dc(self):
        s = hs.HapticSynth()
        s.update(None, now=0.0)
        out = s.render(hs.FS_GEN)
        self.assertEqual(max(abs(v) for v in out), 0.0)


class TestLimiter(unittest.TestCase):
    def test_gain_never_exceeds_limit(self):
        s = hs.HapticSynth(gain=6.0)
        s.update(sig(rpm=7000.0, rpm_ratio=0.9, pedal=255, speed_kmh=120.0,
                     susp=[0.9] * 4), now=0.0)
        s.update(sig(rpm=7000.0, rpm_ratio=0.9, pedal=255, speed_kmh=120.0,
                     susp=[0.3] * 4), now=0.0167)
        out = s.render(hs.FS_GEN)
        self.assertLessEqual(max(abs(v) for v in out), hs.MASTER_LIMIT + 1e-9)
        self.assertGreater(s.n_clipped, 0, "这么高的增益应该已经触到限幅了")


class TestUpsample(unittest.TestCase):
    def test_length(self):
        low = [0.0] * (100 * 2)
        self.assertEqual(len(hs.upsample(low, 16)), 100 * 16 * 2)

    def test_endpoints_hit_samples(self):
        """三次插值必须穿过原始样本：每个区段末端要精确落在下一个 3 kHz 样本上。"""
        low = [0.0, 0.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0]   # 4 帧：0,1,2,3（左右同道）
        up = hs.upsample(low, 16)
        # 区段 i 的 t=1 落在样本 i+1 上，索引 = i*32 + 30
        self.assertAlmostEqual(up[0 * 32 + 30], 1.0, delta=1e-9)
        self.assertAlmostEqual(up[1 * 32 + 30], 2.0, delta=1e-9)
        self.assertAlmostEqual(up[2 * 32 + 30], 3.0, delta=1e-9)
        # 单调爬升不允许过冲
        self.assertLessEqual(max(up[0::2]), 3.0 + 1e-9)

    def test_image_rejection(self):
        """200 Hz 正弦 ×16 插值后，2.8 kHz 镜像必须被压到 −50 dB 以下。

        线性插值只有约 −13 dB，正是「滋啦」声的来源；三次核应该干净得多。
        """
        import math
        n = 3000                      # 1 秒 3 kHz，200 Hz 与 2800 Hz 都是整数频点
        low = []
        for i in range(n):
            v = math.sin(2.0 * math.pi * 200.0 * i / hs.FS_GEN)
            low.extend((v, v))
        up = hs.upsample(low, 16)
        left = up[0::2]
        e_tone = energy(left, 200.0, hs.FS_OUT)
        e_image = energy(left, 2800.0, hs.FS_OUT)
        ratio_db = 10.0 * math.log10((e_image + 1e-30) / (e_tone + 1e-30))
        self.assertLess(ratio_db, -50.0, "镜像只有 %.1f dB，带限不够" % ratio_db)


class TestWavRoundtrip(unittest.TestCase):
    def test_4ch_layout(self):
        """4 声道 16-bit：1/2 必须严格静音，3/4 必须有内容。"""
        s = hs.HapticSynth()
        s.update(sig(rpm=4000.0, rpm_ratio=0.5, pedal=220), now=0.0)
        out = render(s, n=int(hs.FS_GEN * 0.2))
        path = os.path.join(tempfile.gettempdir(), "hsynth_roundtrip.wav")
        frames = hs.write_device_wav(path, out)
        ch, n, vals = hs.read_device_wav(path)
        try:
            self.assertEqual(ch, 4)
            self.assertEqual(n, frames)
            spk = max(abs(vals[i * 4]) for i in range(n))
            spk2 = max(abs(vals[i * 4 + 1]) for i in range(n))
            hap = max(abs(vals[i * 4 + 2]) for i in range(n))
            self.assertEqual(spk, 0, "声道 1 不是静音")
            self.assertEqual(spk2, 0, "声道 2 不是静音")
            self.assertGreater(hap, 100, "声道 3 几乎没有内容：%d" % hap)
        finally:
            os.unlink(path)


class TestDeterminism(unittest.TestCase):
    def test_same_seed_same_waveform(self):
        """同 seed 必须出同一波形（否则手感无法复现、没法标定）。"""
        a = hs.HapticSynth(seed=777)
        b = hs.HapticSynth(seed=777)
        for s in (a, b):
            s.update(sig(rpm=3500.0, rpm_ratio=0.44, pedal=180, speed_kmh=50.0,
                         susp=[0.55, 0.5, 0.6, 0.52]), now=0.0)
        self.assertEqual(a.render(500), b.render(500))


class TestGoertzel(unittest.TestCase):
    def test_detects_tone(self):
        fs = hs.FS_OUT
        tone = [math.sin(2 * math.pi * 100 * i / fs) for i in range(fs)]
        self.assertGreater(hs.goertzel(tone, 100.0), hs.goertzel(tone, 150.0) * 10)


class TestCrash(unittest.TestCase):
    """撞墙/撞树必须有强反馈：大 G 或速度骤降触发，普通刹车不许误触。"""

    def test_lateral_g_triggers_crash(self):
        s = hs.HapticSynth()
        s.update(sig(speed_kmh=60.0, g_lat=0.2), now=0.0)
        s.update(sig(speed_kmh=59.0, g_lat=3.0), now=0.02)   # 横向 3 g → 撞了
        self.assertEqual(s.n_crashes, 1)
        self.assertGreater(s.t_crash, 0.0)
        self.assertGreaterEqual(s.peak_g, 3.0)

    def test_speed_impulse_triggers_crash(self):
        """一帧之内速度被打掉——这是撞墙的特征，不依赖加速度字段。"""
        s = hs.HapticSynth()
        for i in range(6):                        # 先跑几帧，建立"近期平均减速"基线
            s.update(sig(speed_kmh=80.0 - 0.2 * i), now=0.02 * i)
        s.update(sig(speed_kmh=20.0), now=0.14)   # 撞墙：一帧掉 60 km/h
        self.assertEqual(s.n_crashes, 1)
        self.assertGreater(s.peak_dv, hs.CRASH_DV)

    def test_hard_braking_is_not_crash(self):
        """持续重刹车（1.5 g）单帧减速并不比平均高，不许当撞击。"""
        s = hs.HapticSynth()
        for i in range(60):
            s.update(sig(speed_kmh=100.0 - 0.55 * i, g_lon=1.5), now=0.02 * i)
        self.assertEqual(s.n_crashes, 0)

    def test_braking_and_bumpy_road_do_not_trigger(self):
        """普通刹车（1.2 g、减速 6 m/s²）与颠簸不许当撞击。"""
        s = hs.HapticSynth()
        s.update(sig(speed_kmh=100.0, g_lon=0.1), now=0.0)
        s.update(sig(speed_kmh=99.9, g_lon=1.2), now=0.02)
        s.update(sig(speed_kmh=99.8, g_lon=1.2, susp=[0.6, 0.4, 0.6, 0.4]), now=0.04)
        self.assertEqual(s.n_crashes, 0)

    def test_crash_is_louder_than_normal_driving(self):
        """撞击的能量必须明显压过常态行驶，否则手上感觉不出来。"""
        quiet = hs.HapticSynth()
        quiet.update(sig(rpm=3000.0, rpm_ratio=0.4, pedal=100, speed_kmh=80.0), now=0.0)
        base_pk = max(abs(v) for v in quiet.render(800, ))

        hit = hs.HapticSynth()
        hit.update(sig(rpm=3000.0, rpm_ratio=0.4, pedal=100, speed_kmh=80.0), now=0.0)
        hit.update(sig(rpm=7000.0, rpm_ratio=0.9, pedal=0, speed_kmh=80.0, g_lat=4.0), now=0.02)
        crash_pk = max(abs(v) for v in hit.render(800))
        self.assertGreater(crash_pk, base_pk * 1.5)

    def test_susp_jolt_triggers_crash(self):
        """悬挂被剧烈打穿（蹭墙/撞树）也要出撞击级反馈，哪怕速度变化不大。"""
        s = hs.HapticSynth()
        s.update(sig(speed_kmh=45.0, susp=[0.1, 0.1, 0.1, 0.1]), now=0.0)
        s.update(sig(speed_kmh=44.0, susp=[1.2, 0.1, 1.2, 0.1]), now=0.02)   # 变化率极大
        self.assertEqual(s.n_crashes, 1)
        self.assertGreater(s.t_crash, 0.5)

    def test_headroom_left_for_crash(self):
        """常态行驶不许把输出顶到天花板——顶到了，撞击就再也听不出来。

        真机就是这么栽的：MIX_GAIN 过大，常态已贴着限幅，撞墙只是 0.99→1.00。
        """
        s = hs.HapticSynth(gain=1.60)
        for i in range(90):
            s.update(sig(rpm=7000.0, rpm_ratio=0.9, pedal=255, speed_kmh=150.0,
                         susp=[0.9, 0.2, 0.8, 0.3], g_lat=0.6, g_lon=0.5), now=0.0167 * i)
        normal_peak = max(abs(v) for v in s.render(hs.FS_GEN))
        self.assertLess(normal_peak, 0.60, "常态占了太多动态余量，撞击做不出对比")
        self.assertEqual(s.n_crashes, 0)

        s2 = hs.HapticSynth(gain=1.60)
        for i in range(20):
            s2.update(sig(rpm=7000.0, rpm_ratio=0.9, pedal=255, speed_kmh=150.0), now=0.0167 * i)
        s2.update(sig(rpm=5000.0, rpm_ratio=0.65, pedal=0, speed_kmh=20.0), now=0.0167 * 20)
        crash_peak = max(abs(v) for v in s2.render(hs.FS_GEN // 4))
        self.assertGreater(crash_peak, normal_peak * 2.5, "撞击没有明显压过常态")

    def test_real_crash_dv_triggers(self):
        """真机日志里的撞击量级（dv=184~573 m/s²）必须命中。"""
        for dv_kmh in (60.0, 150.0, 400.0):
            s = hs.HapticSynth()
            s.update(sig(speed_kmh=120.0), now=0.0)
            dt = 0.0167
            after = 120.0 - dv_kmh * 3.6 * dt          # dv(m/s²) → 一帧掉多少 km/h
            s.update(sig(speed_kmh=max(0.0, after)), now=dt)
            self.assertEqual(s.n_crashes, 1, "dv=%.0f m/s² 没判成撞击" % dv_kmh)

    def test_normal_jitter_not_crash(self):
        """真机常态每帧掉 8~14 m/s² —— 不许判撞（下限已抬到 60）。"""
        s = hs.HapticSynth()
        for i in range(120):
            s.update(sig(speed_kmh=126.0 - 0.5 * (i % 7)), now=0.0167 * i)
        self.assertEqual(s.n_crashes, 0)

    def test_refractory_limits_crash_rate(self):
        s = hs.HapticSynth()
        for i in range(10):
            s.update(sig(speed_kmh=60.0, g_lat=4.0), now=0.02 * i)
        self.assertEqual(s.n_crashes, 1)


class TestCrashTransient(unittest.TestCase):
    def test_classic_envelopes_end_within_400_ms(self):
        s = hs.HapticSynth(crash_mode="classic")
        s.fire_crash()
        s.render(1)
        self.assertGreater(s.e_crash, 0.99)
        s.render(round(s.fs * hs.CRASH_LOW_TAU) - 1)
        self.assertAlmostEqual(s.e_crash, math.exp(-1.0), places=8)
        s.render(round(s.fs * (0.400 - hs.CRASH_LOW_TAU)))
        self.assertEqual(s.e_crash, 0.0)
        self.assertEqual(s.e_crash_hi, 0.0)

    def test_transient_has_30_ms_onset_boost(self):
        s = hs.HapticSynth(seed=777, gain=0.1, crash_mode="classic")
        s.fire_crash()
        out = s.render(1)
        self.assertGreater(s.e_crash_hi, 0.0)
        self.assertAlmostEqual(s.e_crash_hi, math.exp(-1.0 / (0.020 * s.fs)))
        # 起音增强样本数由 CRASH_HI_BOOST_T 决定，多渲染一段覆盖"增强已结束"的样本
        boost_n = int(round(hs.CRASH_HI_BOOST_T * s.fs))
        out += s.render(boost_n + 60)

        noise = hs.Noise(777)
        dc = hs.DcBlock(s.fs)
        for i, actual in enumerate(out[0::2]):
            with self.subTest(sample=i):
                noise.next()  # shared generator's road/slip draw
                t = i / s.fs
                phase_t = (i + 1) / s.fs
                low = (hs.CRASH_LOW_AMP * math.sin(math.tau * hs.CRASH_LOW_HZ * phase_t)
                       * math.exp(-t / hs.CRASH_LOW_TAU))
                high = (hs.CRASH_HI_AMP * math.sin(math.tau * hs.CRASH_HI_HZ * phase_t)
                        + hs.CRASH_HI_NOISE * noise.next())
                high *= math.exp(-t / hs.CRASH_HI_TAU) * (hs.CRASH_HI_BOOST if i < boost_n else 1.0)
                self.assertAlmostEqual(actual, dc.process(hs.MIX_GAIN * 0.1 * hs.W_CRASH * (low + high)))

    def test_hard_dv_bypasses_high_base(self):
        for dv, expected in ((130.0, 1), (100.0, 0), (20.0, 0)):
            with self.subTest(dv=dv):
                s = hs.HapticSynth()
                s.update(sig(speed_kmh=120.0), now=0.0)
                s.dv_hist = [80.0] * 6  # old ratio gate would require dv >= 160
                s.update(sig(speed_kmh=120.0 - dv * 3.6 * 0.02), now=0.02)
                self.assertEqual(s.n_crashes, expected)

    def test_two_hard_hits_half_second_apart(self):
        s = hs.HapticSynth()
        s.update(sig(speed_kmh=120.0), now=0.0)
        s.update(sig(speed_kmh=110.0), now=0.02)
        self.assertEqual(s.n_crashes, 1)
        s.render(1)
        self.assertGreater(s.e_crash_hi, 0.0)
        s.update(sig(speed_kmh=100.0), now=0.04)  # inside refractory: must not retrigger
        self.assertEqual(s.n_crashes, 1)
        s.render(round(0.5 * s.fs) - 1)
        self.assertEqual((s.e_crash, s.e_crash_hi), (0.0, 0.0))
        s.update(sig(speed_kmh=100.0), now=0.50)
        s.update(sig(speed_kmh=90.0), now=0.52)
        self.assertEqual(s.n_crashes, 2)
        s.render(1)
        self.assertGreater(s.e_crash_hi, 0.0)

    def test_dv_logs_non_peaks_with_per_second_limit_and_split_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(hs, "__file__", tmp + "/synth.py"):
            s = hs.HapticSynth()
            speed = 80.0  # m/s
            s.update(sig(speed_kmh=speed * 3.6), now=0.0)
            with patch.object(hs, "TEST_CRASH", True):
                speed -= 2000.0 * 0.02
                s.update(sig(speed_kmh=speed * 3.6), now=0.02)
            self.assertFalse((Path(tmp) / "crash_peaks.log").exists())

            with patch.object(hs, "TEST_CRASH", False):
                then = 0.02
                for now, dv in ((0.04, 29.0), (0.06, 40.0), (0.08, 35.0),
                                (0.10, 32.0), (0.60, 0.0), (1.01, 31.0)):
                    speed -= dv * (now - then)
                    s.update(sig(speed_kmh=speed * 3.6), now=now)
                    then = now
            self.assertAlmostEqual(s.peak_dv, 2000.0)

            header = r"^# session start \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"
            for name, expected in (("crash_peaks_selftest.log", [2000.0]),
                                   ("crash_peaks.log", [40.0, 35.0, 31.0])):
                with self.subTest(log=name):
                    lines = (Path(tmp) / name).read_text(encoding="utf-8").splitlines()
                    self.assertRegex(lines[0], header)
                    self.assertFalse(any(line.startswith("# session start") for line in lines[1:]))
                    dv_lines = [float(line.split("dv=")[1].split()[0])
                                for line in lines if line.startswith("dv ")]
                    self.assertEqual(dv_lines, expected)


class TestIdleLift(unittest.TestCase):
    """怠速基频（4 缸 900 rpm ≈ 30 Hz）超出音圈跟随能力，必须被平滑上抬。"""

    def test_idle_engine_lands_above_40hz(self):
        s = hs.HapticSynth()
        s.update(sig(rpm=900.0, rpm_ratio=0.11, pedal=0), now=0.0)
        for i in range(1, 40):
            s.update(sig(rpm=900.0, rpm_ratio=0.11, pedal=0), now=0.02 * i)
        out = hs.upsample(s.render(hs.FS_GEN), hs.FS_OUT // hs.FS_GEN)
        left = out[0::2]
        f0 = 900.0 / 60.0 * (s.cylinders / 2.0)          # ≈ 30 Hz
        loud = hs.goertzel(left, f0)
        lifted = max(hs.goertzel(left, f0 * 2.0), hs.goertzel(left, f0 * 1.8))
        self.assertGreater(lifted, loud, "基频没被上抬，怠速还是会「噗噗」响")

    def test_high_rpm_not_lifted(self):
        """高转速本来就跨过 60 Hz，不许动它的音高。"""
        s = hs.HapticSynth()
        s.update(sig(rpm=6000.0, rpm_ratio=0.75, pedal=200), now=0.0)
        for i in range(1, 40):
            s.update(sig(rpm=6000.0, rpm_ratio=0.75, pedal=200), now=0.02 * i)
        out = hs.upsample(s.render(hs.FS_GEN), hs.FS_OUT // hs.FS_GEN)
        left = out[0::2]
        f0 = 6000.0 / 60.0 * (s.cylinders / 2.0)          # = 200 Hz
        self.assertGreater(hs.goertzel(left, f0), hs.goertzel(left, f0 * 0.5 + 60.0))

class TestValidClock(unittest.TestCase):
    def test_short_gap(self):
        for final, crashes in [(102.6, 0), (18, 1)]:
            s = hs.HapticSynth()
            s.update(dict(speed_kmh=108), 1)
            for i in range(1, 9):
                s.update(None, 1 + i/60)
            s.update(dict(speed_kmh=final, susp=[0.3]*4), 1.15)
            self.assertAlmostEqual(s.peak_dv, (108-final)/3.6/0.15)
            self.assertEqual(s.n_crashes, crashes)
            self.assertAlmostEqual(s.t_road[0], s.t_road[1])
            self.assertGreater(s.t_road[0], 0)

    def test_discontinuities(self):
        for t in (1.0, 0.9, 1 + hs.GAP_RESET_S, 4):
            s = hs.HapticSynth()
            s.update(dict(speed_kmh=180), 1)
            s.update(dict(speed_kmh=30, susp=[1]*4, g_lat=5), t)
            self.assertEqual((s.n_crashes, s.n_impacts, s.peak_dv), (0, 0, 0))
            s.update(dict(speed_kmh=5, susp=[1]*4), t + 0.02)
            self.assertEqual(s.n_crashes, 1)

class TestCrashScale(unittest.TestCase):
    def test_severity_survives_mix(self):
        for channel in ('g_lat', 'g_lon', 'speed_kmh', 'susp'):
            with self.subTest(channel=channel):
                prev = (0, 0)
                for level in (1.05, 1.8, 3):
                    s = hs.HapticSynth()
                    s.update(dict(speed_kmh=180), 0)
                    signals = dict(g_lat=level*hs.CRASH_G_LAT, g_lon=level*hs.CRASH_G_LON,
                                   speed_kmh=180-level*hs.CRASH_DV_MIN*0.01*3.6,
                                   susp=[level*hs.CRASH_SUSP_RATE*0.01]*4)
                    s.update({**dict(speed_kmh=180), channel: signals[channel]}, 0.01)
                    self.assertEqual(s.n_crashes, 1)
                    y = s.render(s.fs//10)
                    rms = math.sqrt(sum(x*x for x in y)/len(y))
                    peak = max(map(abs, y))
                    self.assertGreater(rms, prev[0])
                    self.assertGreater(peak, prev[1])
                    if level < 3:
                        self.assertLess(s.n_clipped, len(y)*0.01)
                    prev = rms, peak

class TestEngineSweep(unittest.TestCase):
    def test_slow_and_fast_sweep(self):
        freq = [hs.engine_frequency(rpm / 30) for rpm in range(800, 7001)]
        self.assertTrue(all(0 < b-a < 0.07 for a, b in zip(freq, freq[1:])))
        self.assertEqual(hs.engine_frequency(100), 100)
        s = hs.HapticSynth()
        s.update(dict(rpm=900), 0)
        s.render(3000)
        s.update(dict(rpm=7000), 0.02)
        previous = 0
        for _ in range(600):
            phase = s.phase
            s.render(1)
            current = (s.phase-phase) % 1 * s.fs
            self.assertAlmostEqual(current, hs.engine_frequency(s.f0))
            self.assertGreaterEqual(current+1e-9, previous)
            previous = current

class TestShiftConsistency(unittest.TestCase):
    def test_bounce_and_downshifts(self):
        for frames, expected in [
            ([(1, 3), (1.1, 4), (1.15, 3), (1.18, 4), (1.25, 4)], 1),
            ([(1, 5), (1.1, 4), (1.23, 3), (1.37, 2)], 3),
            ([(1, 3), (1.1, 4), (1.13, 0), (1.16, 4), (1.3, 4)], 1),
        ]:
            s = hs.HapticSynth()
            detector = hs.wt.ShiftDetector()
            for t, gear in frames:
                s.update(dict(gear=gear), t)
                detector.update(gear, t)
                self.assertEqual(s.n_shifts, detector.count)
            self.assertEqual(s.n_shifts, expected)

    def test_external_event_wins(self):
        s = hs.HapticSynth()
        s.update(dict(gear=3), 1, shifted=False)
        s.update(dict(gear=4), 1.2, shifted=False)
        self.assertEqual(s.n_shifts, 0)
        s.update(dict(gear=4), 1.3, shifted=True)
        self.assertEqual(s.n_shifts, 1)

class TestRoadAndGrip(unittest.TestCase):
    def test_road_range(self):
        prev = 0
        for activity in (1, 2.9, 5, 8, 15):
            s = hs.HapticSynth()
            s.update(dict(speed_kmh=72), 0)
            s.update(dict(speed_kmh=72, susp=[activity*0.02]*4), 0.02)
            self.assertTrue(prev < s.t_road[0] < 1.6)
            prev = s.t_road[0]

    def test_untrusted_wheels(self):
        s = hs.HapticSynth()
        t = hs.wt.TelemetryState()
        for valid in (True, False, True):
            data = dict(gear=2, rpm=3000, pedal=170, rpm_ratio=0.4, speed_kmh=72,
                        wheel_speed=[140]*4, wheel_valid=valid, slip_any=True, lock_any=True)
            now = (s._last_valid_t or 0) + 0.02
            s.update(data, now)
            t.update(data, now)
            self.assertEqual((s.t_slip > 0, t.slip, t.lock), (valid,)*3)
        s.update(dict(speed_kmh=0, wheel_valid=False), 0.08)
        self.assertEqual(s.n_crashes, 1)

class TestPeakWriter(unittest.TestCase):
    def test_slow_disk_and_overflow(self):
        import threading
        started, release = threading.Event(), threading.Event()

        def slow(*args):
            started.set()
            release.wait(3)
            raise OSError("磁盘不可写")

        with patch.object(hs, "_write_peak", side_effect=slow):
            writer = hs.PeakWriter(capacity=2)
            try:
                s = hs.HapticSynth(peak_sink=writer.submit)
                s.update(dict(speed_kmh=180), 1)
                s.update(dict(speed_kmh=0), 1.02)
                self.assertTrue(started.wait(1))
                for i in range(100):
                    writer.submit("test", "ignored")
                self.assertGreater(writer.dropped, 0)
            finally:
                release.set()
                writer.close()
            self.assertFalse(writer.thread.is_alive())

    def test_close_drains_and_preserves_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "peaks.log")
            writer = hs.PeakWriter()
            with patch.object(hs, "_log_path", return_value=path):
                s = hs.HapticSynth(peak_sink=writer.submit)
                s.update(dict(speed_kmh=180), 1)
                s.update(dict(speed_kmh=0), 1.02)
            writer.close()
            lines = Path(path).read_text(encoding="utf8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[1].startswith("dv t=1.020 dv=2500.0"))
            self.assertTrue(lines[2].startswith("CRASH "))

class TestStrongCrash(unittest.TestCase):
    def test_stronger_body_and_clean_release(self):
        def body(mode):
            s = hs.HapticSynth(gain=1.6, crash_mode=mode)
            s.fire_crash()
            y = s.render(1200)
            self.assertLessEqual(max(map(abs, y)), 1.0)
            if mode == "strong":
                self.assertLess(max(map(abs, y[-60:])), 0.001)
            return math.sqrt(sum(v*v for v in y[:1200])/1200)
        self.assertGreater(body("strong"), 1.5 * body("classic"))

    def test_phase_and_unchanged_driving(self):
        a, b, c = [hs.HapticSynth(crash_mode=m) for m in ("strong", "reverse", "classic")]
        for synth in (a, b, c):
            synth.update(dict(rpm=3000, pedal=200, speed_kmh=90), 0)
        normal = a.render(200)
        self.assertEqual(normal, b.render(200))
        self.assertEqual(normal, c.render(200))
        inv = hs.HapticSynth(crash_mode="reverse")
        inv.fire_crash()
        y = inv.render(1200)
        self.assertEqual(y[::2], [-v for v in y[1::2]])

    def test_strength_and_chunk_independence(self):
        prev = 0
        for strength in (0.25, 0.5, 0.8, 1.0):
            a, b = hs.HapticSynth(gain=1.6), hs.HapticSynth(gain=1.6)
            a.fire_crash(strength)
            b.fire_crash(strength)
            y = a.render(1200)
            self.assertTrue(y == sum((b.render(50) for _ in range(24)), []))
            energy = sum(v*v for v in y)
            self.assertGreater(energy, prev)
            prev = energy

class TestCrashSide(unittest.TestCase):
    def test_only_clear_asymmetry_changes_balance(self):
        for susp, side in [([0.5, 0, 0.5, 0], 0), ([0, 0.5, 0, 0.5], 1),
                           ([0.5]*4, None), ([0.01, 0, 0, 0], None)]:
            s = hs.HapticSynth()
            s.update(dict(susp=[0]*4), 1)
            s.update(dict(g_lat=5, susp=susp), 1.02)
            y = s.render(600)
            energy = [sum(v*v for v in y[i::2]) for i in range(2)]
            if side is None:
                self.assertEqual(*energy)
            else:
                self.assertGreater(energy[side], 1.4*energy[1-side])
                self.assertGreater(energy[1-side], 0.3*energy[side])

if __name__ == "__main__":
    unittest.main(verbosity=2)
