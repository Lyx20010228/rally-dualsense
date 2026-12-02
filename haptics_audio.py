# -*- coding: utf-8 -*-
"""haptics_audio.py — B2 音圈触觉：游戏音频 → 低通 → DualSense 声道 3/4

原理（已核实，非推测）：DualSense 走 USB 时枚举成 4 声道 48 kHz 音频设备，
**声道 1/2 是耳机口/喇叭，声道 3/4 就是左右两只音圈马达**——触觉本质是音频。
所以把游戏声音低通到 150 Hz 以下写进 3/4 声道，音圈就会按波形振动。

分工：扳机管「手上的阻力」，这里管「身体的震动」。两者互不干扰。

依赖策略（重要）：
  * DSP 核心（低通、抽取、插值、限幅）**纯标准库**，随时可跑、可验。
  * 设备层（WASAPI loopback 抓取 + 4 声道渲染）需要 `soundcard`（内含 numpy）。
    没有时不会崩，只打印缺失并给安装命令。

用法：
    python haptics_audio.py --list        # 列音频端点（找 DualSense 的 4 声道口）
    python haptics_audio.py --bench       # 纯 DSP 吞吐自检，不需要任何依赖
    python haptics_audio.py --selftest    # 当前环境能力体检
    python haptics_audio.py --run 20      # 跑 20 秒：抓系统声音 → 音圈
"""

import argparse
import array
import ctypes
import math
import struct
import sys
import time

# ------------------------------------------------------------------ DSP 核心

class Biquad(object):
    """二阶 IIR 低通（RBJ cookbook）。逐样本处理，纯浮点，无第三方依赖。"""

    __slots__ = ("b0", "b1", "b2", "a1", "a2", "x1", "x2", "y1", "y2")

    def __init__(self, b0, b1, b2, a0, a1, a2):
        self.b0, self.b1, self.b2 = b0 / a0, b1 / a0, b2 / a0
        self.a1, self.a2 = a1 / a0, a2 / a0
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0

    @classmethod
    def lowpass(cls, fs, cutoff, q=0.70710678):
        w0 = 2.0 * math.pi * cutoff / fs
        cw, sw = math.cos(w0), math.sin(w0)
        alpha = sw / (2.0 * q)
        b0 = (1.0 - cw) / 2.0
        b1 = 1.0 - cw
        b2 = b0
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha
        return cls(b0, b1, b2, a0, a1, a2)

    def process(self, x):
        y = (self.b0 * x + self.b1 * self.x1 + self.b2 * self.x2
             - self.a1 * self.y1 - self.a2 * self.y2)
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y

    def reset(self):
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0


def db(x):
    return 20.0 * math.log10(max(x, 1e-12))


def filter_response_db(fs, cutoff, q, freq, order=2):
    """单频增益（dB），用于验滤波器的实际衰减，不依赖任何库。"""
    z = complex(math.cos(2 * math.pi * freq / fs), math.sin(2 * math.pi * freq / fs))
    # 在 z 平面直接求 H(z) = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2)
    f = Biquad.lowpass(fs, cutoff, q)
    zi = 1.0 / z
    h = (f.b0 + f.b1 * zi + f.b2 * zi * zi) / (1.0 + f.a1 * zi + f.a2 * zi * zi)
    return db(abs(h) ** order)


class HapticProcessor(object):
    """立体声 48 kHz → 低通包络 → 立体声 48 kHz 音圈信号。

    链路：抽取（盒式平均）→ 双二阶低通 ×order → 限幅 → 线性插值回原采样率。
    只保留 150 Hz 以下，正是音圈最能还原、也最像「路面/引擎」的频段。
    """

    def __init__(self, fs=48000, decim=16, cutoff=150.0, q=0.70710678,
                 order=2, gain=1.0, limit=1.0):
        self.fs = fs
        self.decim = max(1, int(decim))
        self.fs_low = float(fs) / self.decim
        self.order = order
        self.cutoff = cutoff
        self.q = q
        self.gain = gain
        self.limit = limit
        self.filters = [[Biquad.lowpass(self.fs_low, cutoff, q) for _ in range(order)]
                        for _ in range(2)]
        self.prev = [0.0, 0.0]      # 上一低率样本（插值起点）
        self.last = [0.0, 0.0]

    def reset(self):
        for side in self.filters:
            for f in side:
                f.reset()
        self.prev = [0.0, 0.0]
        self.last = [0.0, 0.0]

    def _limit(self, v):
        if v > self.limit:
            return self.limit
        if v < -self.limit:
            return -self.limit
        return v

    def process_low(self, l, r):
        """处理一对低率样本，返回限幅后的 (l, r)。"""
        out = []
        for i, x in enumerate((l, r)):
            chain = self.filters[i]
            # 盒式平均已在抽取时做过；这里逐级低通
            y = x
            for f in chain:
                y = f.process(y)
            out.append(self._limit(y * self.gain))
        return out[0], out[1]

    def process_block(self, interleaved, channels=2, interp=True):
        """48 kHz 交错浮点（-1..1）→ 同长度交错浮点（写 3/4 声道用）。

        纯 Python 实现，够快（实测吞吐见 --bench）；numpy 在时由调用方另走快路径。
        """
        n = len(interleaved) // channels
        decim = self.decim
        out = [0.0] * (n * 2)
        if channels == 1:
            get = lambda idx: (interleaved[idx], interleaved[idx])
        elif channels == 2:
            get = lambda idx: (interleaved[2 * idx], interleaved[2 * idx + 1])
        else:
            # 多声道只取前两声道（游戏环绕里的后置不参与触觉）
            get = lambda idx: (interleaved[channels * idx],
                               interleaved[channels * idx + 1])

        prev_l, prev_r = self.prev
        o = 0
        for i in range(0, n, decim):
            # 盒式平均做粗抗混叠
            acc_l = acc_r = 0.0
            cnt = 0
            for j in range(i, min(i + decim, n)):
                l, r = get(j)
                acc_l += l
                acc_r += r
                cnt += 1
            if cnt:
                cur_l, cur_r = self.process_low(acc_l / cnt, acc_r / cnt)
            else:
                cur_l, cur_r = prev_l, prev_r
            if interp:
                # 线性插值回 48 kHz，避免零阶保持带出的阶梯噪声
                for k in range(cnt):
                    a = (k + 1.0) / cnt
                    out[o] = prev_l + (cur_l - prev_l) * a
                    out[o + 1] = prev_r + (cur_r - prev_r) * a
                    o += 2
            else:
                for k in range(cnt):
                    out[o] = cur_l
                    out[o + 1] = cur_r
                    o += 2
            prev_l, prev_r = cur_l, cur_r
        self.prev = [prev_l, prev_r]
        self.last = [prev_l, prev_r]
        return out

    def rms(self):
        l, r = self.last
        return math.sqrt((l * l + r * r) / 2.0)


# ------------------------------------------------------------------ 设备层（需 soundcard）

def _load_backend():
    try:
        import numpy  # noqa: F401
        import soundcard
        return soundcard, numpy
    except Exception as exc:      # noqa: BLE001
        return None, exc


def list_endpoints():
    sc, _ = _load_backend()
    if sc is None:
        return None
    rows = []
    for spk in sc.all_speakers():
        try:
            ch = spk.channels
        except Exception:         # noqa: BLE001
            ch = "?"
        rows.append((spk.name, ch, spk.id))
    return rows


def find_haptic_endpoint(sc, want_min_channels=4):
    """找 DualSense 的 4 声道端点。名字匹配 + 声道数兜底。"""
    cands = []
    for spk in sc.all_speakers():
        name = (spk.name or "")
        try:
            ch = int(spk.channels)
        except Exception:         # noqa: BLE001
            ch = 0
        if ch >= want_min_channels:
            cands.append(spk)
        elif "dualsense" in name.lower() or "wireless controller" in name.lower():
            cands.append(spk)
    return cands[0] if cands else None


def default_loopback(sc):
    """默认输出设备的 loopback（游戏声音从这抓）。"""
    spk = sc.default_speaker()
    return sc.get_microphone(id=str(spk.name), include_loopback=True), spk


# ------------------------------------------------------------------ 主循环

def run(seconds=0.0, cutoff=150.0, gain=1.0, fs=48000, block_ms=10.0,
        verbose=True):
    sc, err = _load_backend()
    if sc is None:
        print("设备层不可用：%s" % err)
        print("安装：pip install soundcard numpy")
        return 2

    haptic = find_haptic_endpoint(sc)
    if haptic is None:
        print("没找到 4 声道端点（DualSense 未接 / 未走 USB）。先 --list 看一眼。")
        return 3
    mic, spk = default_loopback(sc)
    if verbose:
        print("抓取：%s（默认输出 loopback）" % spk.name)
        print("输出：%s（%s 声道，写 3/4 = 音圈）" % (haptic.name, haptic.channels))

    proc = HapticProcessor(fs=fs, cutoff=cutoff, gain=gain)
    blocksize = int(fs * block_ms / 1000.0)
    t0 = time.monotonic()
    frames = 0
    try:
        with mic.recorder(samplerate=fs, blocksize=blocksize, channels=2) as rec, \
                haptic.player(samplerate=fs, channels=4, blocksize=blocksize) as play:
            while True:
                buf = rec.record(numframes=blocksize)      # numpy (n, 2)
                mono = buf.reshape(-1).tolist()
                low = proc.process_block(mono, channels=2)
                # 组 4 声道：1/2 留 0（不干扰耳机/喇叭），3/4 放触觉
                out = []
                for i in range(0, len(low), 2):
                    out.extend((0.0, 0.0, low[i], low[i + 1]))
                play.play(out, samplerate=fs)
                frames += blocksize
                if seconds and (time.monotonic() - t0) >= seconds:
                    break
    except KeyboardInterrupt:
        pass
    dur = max(1e-6, time.monotonic() - t0)
    print("结束：%.1f 秒，%d 帧，%.0f Hz 实际，末次 RMS %.4f"
          % (dur, frames, frames / dur, proc.rms()))
    return 0


# ------------------------------------------------------------------ 自检

def bench(seconds=3.0, fs=48000):
    """纯 DSP 吞吐：造一段粉噪样的信号，量处理速度相对实时的倍数。"""
    n = int(fs * seconds)
    tone = []
    for i in range(n):
        t = i / fs
        v = (0.4 * math.sin(2 * math.pi * 60 * t)
             + 0.3 * math.sin(2 * math.pi * 800 * t)
             + 0.2 * math.sin(2 * math.pi * 2400 * t))
        tone.append(v)
        tone.append(v)
    proc = HapticProcessor(fs=fs, cutoff=150.0)
    t0 = time.perf_counter()
    out = proc.process_block(tone, channels=2)
    dt = time.perf_counter() - t0
    rtf = seconds / dt
    print("DSP 吞吐：%.2f 秒音频处理耗时 %.3f 秒 → 实时率 ×%.1f" % (seconds, dt, rtf))
    print("结论：%s" % ("纯 Python 够用，不装 numpy 也能跑"
                       if rtf >= 5 else "偏慢，建议装 numpy 走向量化快路径"))
    # 顺带验滤波器的实际幅频响应（低率域，只能在 0~Nyquist 内取值）
    nyq = proc.fs_low / 2.0
    print("")
    print("滤波器响应（在 %.0f Hz 低率域上测，截止 %.0f Hz，二阶 ×2 级）："
          % (proc.fs_low, proc.cutoff))
    for f in (30, 60, 100, 150, 300, 800, 1380):
        print("  %5d Hz : %7.1f dB" % (f, filter_response_db(proc.fs_low, proc.cutoff,
                                                            proc.q, f, order=2)))
    print("  注：低率 Nyquist = %.0f Hz，其上内容由抽取前盒式平均压制（约 -29 dB @2.9 kHz）"
          % nyq)
    # 时域验证：60 Hz 应通过，高频应几乎消失
    low = out[::2]
    half = n // 2
    tail = low[half:]
    rms_all = math.sqrt(sum(v * v for v in tail) / max(1, len(tail)))
    print("")
    print("输出 RMS（应 > 0，说明 60 Hz 分量通过）：%.4f" % rms_all)
    return rtf


def selftest():
    print("Python %s" % sys.version.split()[0])
    sc, extra = _load_backend()
    if sc is None:
        print("设备层：缺失（%s）" % extra)
        print("  安装：pip install soundcard numpy")
    else:
        print("设备层：soundcard 可用")
        rows = list_endpoints() or []
        print("  音频端点 %d 个：" % len(rows))
        for name, ch, _ in rows:
            flag = "  <-- 可能是 DualSense" if isinstance(ch, int) and ch >= 4 else ""
            print("    %-45s %s ch%s" % (name[:45], ch, flag))
        h = find_haptic_endpoint(sc)
        print("  4 声道端点：%s" % (h.name if h else "未找到（DualSense 没接或没走 USB）"))
    print("")
    bench(1.0)
    return 0


def main():
    ap = argparse.ArgumentParser(description="DualSense 音圈触觉（B2 音频直采）")
    ap.add_argument("--list", action="store_true", help="列音频端点")
    ap.add_argument("--bench", action="store_true", help="DSP 吞吐与滤波响应自检")
    ap.add_argument("--selftest", action="store_true", help="环境体检")
    ap.add_argument("--run", type=float, default=0.0, metavar="秒",
                    help="实际运行（0=一直跑）")
    ap.add_argument("--cutoff", type=float, default=150.0, help="低通截止 Hz")
    ap.add_argument("--gain", type=float, default=1.0, help="触觉增益")
    args = ap.parse_args()

    if args.list:
        rows = list_endpoints()
        if rows is None:
            print("设备层不可用，先 pip install soundcard numpy")
            return 2
        for name, ch, ident in rows:
            print("%-45s %s ch  %s" % (name[:45], ch, ident))
        return 0
    if args.bench:
        bench(2.0)
        return 0
    if args.selftest:
        return selftest()
    return run(args.run, cutoff=args.cutoff, gain=args.gain)


if __name__ == "__main__":
    sys.exit(main())
