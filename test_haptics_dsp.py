# -*- coding: utf-8 -*-
"""haptics_audio.py 的 DSP 单测 —— 纯标准库，不需要声卡/手柄/任何依赖。

验的是「波形经过链路之后到底变成什么」，不是形状对不对：
  * 60 Hz（路面低频主体）必须近似原样通过
  * 1 kHz 以上（人声/引擎高频）必须被压到听不见的幅度
  * 分块处理必须与整块处理等价（状态连续，不能每块归零）
  * 限幅必须生效，增益开大不能冲爆 3/4 声道
"""

import math
import unittest

import haptics_audio as ha


def sine(freq, seconds, fs=48000, amp=0.4, channels=2):
    n = int(fs * seconds)
    out = []
    for i in range(n):
        v = amp * math.sin(2.0 * math.pi * freq * i / fs)
        for _ in range(channels):
            out.append(v)
    return out


def rms(values):
    if not values:
        return 0.0
    return math.sqrt(sum(v * v for v in values) / len(values))


def settle(values, skip_frac=0.5):
    return values[int(len(values) * skip_frac):]


class TestFilterResponse(unittest.TestCase):
    def test_monotonic_rolloff(self):
        """幅频响应必须单调下降，不能出现回升（回升=设计错或有混叠混进来）。"""
        prev = None
        for f in (30, 60, 100, 150, 300, 600, 1000, 1380):
            g = ha.filter_response_db(3000.0, 150.0, 0.70710678, f, order=2)
            if prev is not None:
                self.assertLess(g, prev + 0.01, "%d Hz 处增益回升了" % f)
            prev = g

    def test_cutoff_is_minus_6db(self):
        """两级二阶巴特沃斯在截止点合起来是 -6 dB。"""
        g = ha.filter_response_db(3000.0, 150.0, 0.70710678, 150.0, order=2)
        self.assertAlmostEqual(g, -6.0, delta=0.6)


class TestPassBand(unittest.TestCase):
    def test_60hz_passes_through_pipeline(self):
        """60 Hz 正弦过完整链路（抽取+低通+插值），幅度保留 85% 以上。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        out = p.process_block(sine(60, 2.0, amp=0.4), channels=2)
        got = rms(settle(out[::2]))
        want = 0.4 / math.sqrt(2)
        self.assertGreater(got, want * 0.85, "60 Hz 被削太多：%.4f vs %.4f" % (got, want))
        self.assertLess(got, want * 1.15, "60 Hz 被放大：%.4f vs %.4f" % (got, want))

    def test_1000hz_suppressed(self):
        """1 kHz 必须被压到 -40 dB 以下（0.4 → <0.004）。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        out = p.process_block(sine(1000, 2.0, amp=0.4), channels=2)
        got = rms(settle(out[::2]))
        self.assertLess(got, 0.004, "1 kHz 没压住：%.5f" % got)

    def test_2400hz_suppressed(self):
        """2.4 kHz 同理（这一段靠抽取前的盒式平均顶住）。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        out = p.process_block(sine(2400, 2.0, amp=0.4), channels=2)
        got = rms(settle(out[::2]))
        self.assertLess(got, 0.01, "2.4 kHz 漏了：%.5f" % got)


class TestBlockContinuity(unittest.TestCase):
    def test_blocks_equal_whole(self):
        """分 480 样本一块处理，结果必须与一次整块处理基本一致。"""
        sig = sine(80, 0.5, amp=0.3)
        whole = ha.HapticProcessor(fs=48000, cutoff=150.0).process_block(sig, channels=2)

        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        parts = []
        step = 480 * 2
        for i in range(0, len(sig), step):
            parts.extend(p.process_block(sig[i:i + step], channels=2))

        self.assertEqual(len(whole), len(parts))
        diff = max(abs(a - b) for a, b in zip(whole[len(whole) // 2:],
                                              parts[len(parts) // 2:]))
        self.assertLess(diff, 1e-9, "分块与整块不一致，差 %.3e（状态没接上）" % diff)


class TestLimiter(unittest.TestCase):
    def test_gain_clipped(self):
        """增益 8 倍也不许超过限幅值——3/4 声道冲爆会变成刺耳的爆音。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0, gain=8.0, limit=1.0)
        out = p.process_block(sine(60, 1.0, amp=0.9), channels=2)
        peak = max(abs(v) for v in out)
        self.assertLessEqual(peak, 1.0 + 1e-9, "限幅失效，峰值 %.3f" % peak)

    def test_silence_stays_silent(self):
        """静音输入必须输出绝对静音，不能有直流泄漏或自激。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        out = p.process_block([0.0] * 48000, channels=2)
        self.assertEqual(max(abs(v) for v in out), 0.0)


class TestChannels(unittest.TestCase):
    def test_stereo_independent(self):
        """左右声道必须各走各的状态：只喂左声道，右边必须是 0。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        sig = []
        for i in range(48000):
            sig.append(0.5 * math.sin(2.0 * math.pi * 60 * i / 48000.0))
            sig.append(0.0)
        out = p.process_block(sig, channels=2)
        left = rms(settle(out[0::2]))
        right = rms(settle(out[1::2]))
        self.assertGreater(left, 0.05)
        self.assertEqual(right, 0.0)

    def test_mono_input_duplicated(self):
        """单声道输入要复制到两侧，不能只出一边。"""
        p = ha.HapticProcessor(fs=48000, cutoff=150.0)
        sig = [0.5 * math.sin(2.0 * math.pi * 60 * i / 48000.0) for i in range(48000)]
        out = p.process_block(sig, channels=1)
        self.assertGreater(rms(settle(out[0::2])), 0.05)
        self.assertGreater(rms(settle(out[1::2])), 0.05)

    def test_returns_two_channels_per_frame(self):
        """输出长度必须是输入帧数的两倍（固定写 3/4 两个声道）。"""
        p = ha.HapticProcessor(fs=48000)
        out = p.process_block([0.0] * (480 * 2), channels=2)
        self.assertEqual(len(out), 960)


class TestDecimEdge(unittest.TestCase):
    def test_decim_one(self):
        """decim=1 时链路依然成立（不做抽取，直接低通）。"""
        p = ha.HapticProcessor(fs=48000, decim=1, cutoff=150.0)
        out = p.process_block(sine(60, 0.5, amp=0.4), channels=2)
        self.assertGreater(rms(settle(out[::2])), 0.2)

    def test_odd_block_length(self):
        """块长不是抽取倍数整数倍时不许崩、不许越界。"""
        p = ha.HapticProcessor(fs=48000, decim=16)
        out = p.process_block([0.1] * (77 * 2), channels=2)
        self.assertEqual(len(out), 77 * 2)

class TestStreamingInterpolator(unittest.TestCase):
    def test_equivalent_to_whole_buffer(self):
        import random
        import haptics_synth as hs
        rng = random.Random(42)
        waves = [[math.sin(2*math.pi*f*i/3000) for i in range(511)]
                 for f in (75, 120, 200)]
        waves += [[math.sin(0.001*i*i) for i in range(511)],
                  [rng.uniform(-1, 1) for _ in range(511)],
                  [float(i == 49) for i in range(511)]]
        for wave in waves:
            stereo = [v for pair in zip(wave, reversed(wave)) for v in pair]
            expected = hs.upsample(stereo)
            for block in (1, 17, 50, 100):
                stream = hs.StreamingUpsampler()
                actual = []
                for start in range(0, len(stereo), block*2):
                    actual.extend(stream.process(stereo[start:start+block*2]))
                actual.extend(stream.flush())
                self.assertEqual(len(actual), len(expected))
                self.assertTrue(actual == expected, '跨块波形与整段不一致')
                self.assertEqual(stream.flush(), [])

    def test_short_tail(self):
        import haptics_synth as hs
        for n in (1, 2):
            stream = hs.StreamingUpsampler(4)
            self.assertEqual(stream.process([1, -1]*n), [])
            self.assertEqual(stream.flush(), [1, -1]*n*4)

if __name__ == "__main__":
    unittest.main(verbosity=2)
