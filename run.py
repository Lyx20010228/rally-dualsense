"""DiRT Rally 2.0、WRC 7/9 的遥测、DualSense 扳机和音圈入口。"""

import argparse
from collections import Counter, deque
from contextlib import contextmanager
import ctypes
from enum import IntFlag
import math
import os
import sys
import threading
import time
from types import ModuleType

from feedback_stream import Diagnostics, FrameSlot, SignalStream, WHEEL_LABELS
import haptics_audio as ha
import haptics_synth as hs
import launcher
import mock_patch
import wrc_telemetry as wt

HZ = 60
RECONNECT_S = 2.0


class OfflineTriggerModes(IntFlag):
    Off = 0x00
    Rigid = 0x01
    Pulse_B = 0x06


def load_effects(pad_library=None, *, trigger_scale=None):
    if pad_library is not None:
        import simulate
    else:
        # 只给手感模块提供模式常量；不导入真库，也不伪造手柄设备。
        shim = ModuleType("pydualsense")
        shim.TriggerModes = OfflineTriggerModes
        shim.pydualsense = None
        original = sys.modules.get("pydualsense")
        sys.modules["pydualsense"] = shim
        try:
            import simulate
        finally:
            if original is None:
                sys.modules.pop("pydualsense", None)
            else:
                sys.modules["pydualsense"] = original
    if trigger_scale is not None:
        simulate.TRIGGER_FORCE_SCALE = trigger_scale
    return simulate


def load_outputs():
    pad_library = None
    try:
        import pydualsense as pad_library
        from pydualsense import TriggerModes, pydualsense as create_pad
    except Exception as exc:
        pad_library = None
        print(f"手柄依赖不可用：pip install pydualsense（{exc}）")
        if getattr(exc, "name", None) == "hidapi":
            print("手柄后端不可用：pip install hidapi-usb")

    numpy_ready = soundcard_ready = False
    try:
        import numpy
        numpy_ready = True
    except Exception as exc:
        print(f"音圈依赖不可用：pip install numpy（{exc}）")
    try:
        import soundcard
        soundcard_ready = True
    except Exception as exc:
        print(f"音圈依赖不可用：pip install soundcard（{exc}）")
    return pad_library, numpy_ready and soundcard_ready


def calculate(sim, state, sig, now):
    state.update(sig, now)
    return current_effects(sim, state, sig, now)


def current_effects(sim, state, sig, now):
    accel, ratio = sig["pedal"], sig["rpm_ratio"]
    if sim.TRIGGER_FORCE_SCALE == 0:
        # 显式关闭时使用 Off，连换挡的最低振幅也不下发。
        off = (sim.TriggerModes.Off, 0, 0, "OFF")
        return off, off
    return (sim.effect_for_r2(state, accel, ratio, now),
            sim.effect_for_l2(state, sig["brake"], now))


def probe_devices():
    """真实探测硬件：库能导入不等于手柄插着，发布物必须区分这两件事。"""
    pad = "未检测到"
    try:
        import hid
        if any(hid.enumerate(vendor_id=0x054C, product_id=pid) for pid in (0x0CE6, 0x0DF2)):
            pad = "已连接"
    except Exception:
        pad = "无法探测（hid 不可用）"
    spk = "未找到"
    try:
        import soundcard as sc
        endpoint = ha.find_haptic_endpoint(sc)
        if endpoint is not None:
            spk = f"已找到（{endpoint.name}，{endpoint.channels} ch）"
    except Exception:
        spk = "无法探测（soundcard 不可用）"
    return f"手柄={pad}，音圈端点={spk}"


def print_trigger_parameters(sim):
    print(f"参数表：油门阻力={sim.THROTTLE_BASELINE}~{sim.THROTTLE_MAX_FORCE}，"
          f"刹车阻力={sim.BRAKE_BASELINE}~{sim.BRAKE_MAX_FORCE}，"
          f"换挡={sim.SHIFT_MS:g} 毫秒，打滑={sim.SLIP_PULSE_HZ} Hz，ABS={sim.ABS_HZ} Hz，"
          f"扳机力度 {sim.TRIGGER_FORCE_SCALE:.0%}", flush=True)


def selftest(*, trigger_scale=None):
    pad_library, audio_ready = load_outputs()
    sim = load_effects(pad_library, trigger_scale=trigger_scale)
    print("模块导入通过：wrc_telemetry、simulate、haptics_synth、haptics_audio、mock_patch")
    print(f"参数表：HID={HZ} Hz，常驻（无新遥测帧不退出），"
          f"音圈采样率={hs.FS_GEN}/{hs.FS_OUT} Hz，输出声道=3/4")
    print_trigger_parameters(sim)
    print(f"输出依赖：手柄库={'可用' if pad_library else '跳过'}，音圈库={'可用' if audio_ready else '跳过'}")
    print(f"设备探测：{probe_devices()}")
    print(f"构建标记：{hs.BUILD}")
    print("软件自检结束，未向手柄写入数据，也未打开游戏遥测源。")
    return 0


def game_label(game):
    if game == "auto":
        names = " / ".join(spec["display_name"] for spec in launcher.GAMES.values() if not spec.get("udp"))
        return f"自动检测（{names}）"
    return launcher.GAMES[game]["display_name"]


def dry_run(seconds, gain, *, trigger_scale=None, game="wrc7", crash_mode="strong"):
    if game != "wrc7":
        print(f"游戏={game_label(game)}", flush=True)
    sim = load_effects(trigger_scale=trigger_scale)
    print_trigger_parameters(sim)
    synth = hs.HapticSynth(gain=gain, crash_mode=crash_mode, peak_sink=lambda *args: None)
    ticks = max(1, round(seconds * HZ))
    counts = (Counter(), Counter())
    ranges = ({}, {})
    audio_samples = 0
    source_packets = 0
    if game == "dr2":
        import dr2_telemetry as dr2
        adapter = dr2.TelemetryState()
        slot = FrameSlot()
        pedals = Pedals(None, dr2)
        stream = SignalStream(sim.SHIFT_MS, slot, dr2.PACKET_DT)
        state = stream.state
    else:
        state = wt.TelemetryState(shift_ms=sim.SHIFT_MS)
    for i in range(ticks):
        now = i / HZ
        if game == "dr2":
            batch = []
            while source_packets*dr2.PACKET_DT <= now + 1e-9:
                stamp = source_packets * dr2.PACKET_DT
                source_packets += 1
                frame = dr2.parse(mock_patch.build_dr2_frame(stamp), seq=source_packets, ts=stamp)
                batch.append(adapter.update(frame))
            sig = stream.receive(batch, pedals, now)
            effects = current_effects(sim, state, sig, now)
            for sample, stamp, shifted in slot.drain(now):
                synth.update(sample, stamp, shifted=shifted)
        else:
            # WRC 演练按两倍速扫过第 13 秒开始的重刹。
            frame = wt.parse(mock_patch.build_frame(2.0 * now, i * 2))
            base = wt.to_signals(frame)
            braking = base["g_lon"] > 1.0
            sig = wt.to_signals(frame, pedal=0 if braking else int(base["rpm_ratio"] * 255),
                                brake=(180 + i % 76) if braking else 0)
            effects = calculate(sim, state, sig, now)
            sig["slip_level"] = state.slip_level
            synth.update(sig, now, shifted=state.shifted)
        for tags, spans, (_, _, p1, tag) in zip(counts, ranges, effects):
            force = int(p1)
            lo, hi = spans.get(tag, (force, force))
            spans[tag] = min(lo, force), max(hi, force)
            tags[tag] += 1
        audio_samples += len(synth.render(hs.FS_GEN // HZ)) // 2

    protocol = f"DR2 264 字节模拟包 {source_packets} 个" if game == "dr2" else "WRC 模拟帧，两倍速"
    print(f"离线演练：{ticks / HZ:g} 秒，{ticks} 帧，{protocol}，换挡 {state.shift_count} 次")
    print(f"触觉事件：撞击 {synth.n_crashes}，落地 {synth.n_landings}，擦碰 {synth.n_scrapes}")
    for name, tags, spans in zip(("R2", "L2"), counts, ranges):
        summary = "，".join(f"{tag}={tags[tag]}（{spans[tag][0]}~{spans[tag][1]}）" for tag in sorted(tags))
        print(f"{name} 共 {sum(tags.values())} 次，标签次数（力值或振幅字节范围）：{summary}")
    print(f"音圈合成已调用 {ticks} 次，生成 {audio_samples} 帧立体声，峰值 {synth.peak:.4f}；未写设备")
    return 0


class Pedals:
    """让扳机和现有音圈入口共用已打开的手柄。"""

    def __init__(self, pad, telemetry=None):
        self.pad = pad
        self.telemetry = telemetry or wt
        self.state = self

    def value(self, key):
        state = getattr(self.pad, "state", None)
        value = getattr(state, key, None)
        # 部分版本的 R2/L2 是布尔按键，同名 _value 字段才是模拟开度。
        if isinstance(value, bool):
            value = getattr(state, key + "_value", None)
        return value if type(value) in (int, float) and math.isfinite(value) else None

    @property
    def R2(self):
        return self.value("R2")

    @property
    def L2(self):
        return self.value("L2")

    def signals(self, frame):
        values = {"pedal": self.R2, "brake": self.L2}
        return self.telemetry.to_signals(frame, **{k: v for k, v in values.items() if v is not None})


class AudioEndpoint:
    def __init__(self, speaker, stop, playing):
        self.speaker = speaker
        self.stop = stop
        self.playing = playing
        self.name = speaker.name
        self.channels = speaker.channels

    @contextmanager
    def player(self, samplerate, channels, blocksize):
        with self.speaker.player(samplerate=samplerate, channels=channels, blocksize=blocksize) as stream:
            def play(data, samplerate):
                if self.stop.is_set():
                    # 让已有设备循环走其正常退出路径，关闭音频流和共享内存。
                    raise KeyboardInterrupt
                # 采样率已在打开流时指定，SoundCard 的流接口只接收数据。
                stream.play(data)
                if not self.playing.is_set():
                    self.playing.set()

            try:
                yield type("播放流", (), {"play": staticmethod(play)})()
            finally:
                self.playing.clear()


def dualsense_endpoint(soundcard, stop, playing):
    speaker = ha.find_haptic_endpoint(soundcard)
    return AudioEndpoint(speaker, stop, playing) if speaker is not None else None


def crash_samples(gain):
    """先分侧确认通道，再以相同种子和输入对比三种碰撞。"""
    for label, mode, side in (("左握把", "strong", 0), ("右握把", "strong", 1),
                              ("A 原版", "classic", None), ("B 加强同相（默认）", "strong", None),
                              ("C 加强反相", "reverse", None)):
        synth = hs.HapticSynth(gain=gain, crash_mode=mode)
        synth.fire_crash(0.25 if side is not None else 1.0)
        samples = hs.upsample(synth.render(hs.FS_GEN // 2))
        if side is not None:
            samples[1-side::2] = [0.0] * (len(samples) // 2)
        yield label, samples


def road_samples(gain, crash_mode="strong"):
    """短驾驶片段只驱动实际遥测算法，不向设备直接灌预制震动。"""
    scenes = ("平整柏油", "细碎石", "粗碎石", "左侧路肩", "右侧路肩", "落地回弹", "左侧擦碰", "正面撞墙")
    for scene, label in enumerate(scenes):
        noise = hs.Noise(20261227)
        synth = hs.HapticSynth(gain=gain, crash_mode=crash_mode, peak_sink=lambda *_: None)
        low = []
        for i in range(84):
            pos = [0.5]*4
            sig = dict(speed_kmh=80, susp=pos)
            if 9 <= i < 63:
                if scene < 3:
                    amplitude = (0.002, 0.045, 0.09)[scene]
                    pos[:] = [0.5+noise.next()*amplitude for _ in pos]
                    if scene == 2 and i in (16, 28, 35, 52):
                        pos[i % 3] += 0.20
                elif scene in (3, 4):
                    side = scene-3
                    if 18 <= i < 22:
                        pos[side] += 0.30
                    if 25 <= i < 29:
                        pos[side+2] += 0.26
                elif scene == 5 and 21 <= i < 25:
                    pos[:] = [0.85]*4
                    sig["g_vert"] = 2.4
                elif scene == 6:
                    pos[0] = pos[2] = 0.5 + 0.064*math.sin(1.7*i)
                    sig["g_lat"] = 1.9
            if scene == 7 and i >= 21:
                sig["speed_kmh"] = 12.0
            synth.update(sig, i/HZ)
            low.extend(synth.render(hs.FS_GEN//HZ))
        yield label, hs.upsample(low)


def crash_demo(gain):
    return play_demo(crash_samples(gain), "共五次")


def play_demo(scenes, description):
    import numpy as np
    import soundcard
    endpoint = dualsense_endpoint(soundcard, threading.Event(), threading.Event())
    if endpoint is None:
        print("未发现四声道 DualSense。请用 USB 数据线连接并启用手柄音频设备。")
        return 3
    print(f"输出到 {endpoint.name}，请握住手柄。{description}，Ctrl+C 可停止。", flush=True)
    with endpoint.player(hs.FS_OUT, 4, 3200) as stream:
        for label, samples in scenes:
            print(label, flush=True)
            data = np.zeros((max(hs.FS_OUT, len(samples)//2), 4), dtype=np.float32)
            data[:len(samples)//2, 2:] = np.asarray(samples).reshape(-1, 2)
            stream.play(data, hs.FS_OUT)
            time.sleep(0.6)
    print("体验完成。若左右都无反馈，请检查 USB 音频、静音状态和设备占用。")
    return 0


def audio_worker(gain, stop, playing, frame_source, crash_mode="strong"):
    """握把设备单独重连。只打开匹配的端点，每次重开都丢弃积压事件。"""
    ole32 = None
    initialized = False
    try:
        if os.name == "nt":
            ole32 = ctypes.windll.ole32
            status = ole32.CoInitializeEx(None, 0)
            if status < 0:
                raise OSError(f"音频线程无法初始化 COM：{status & 0xFFFFFFFF:#010x}")
            initialized = True
        import soundcard
        warned = False
        while not stop.is_set():
            try:
                endpoint = dualsense_endpoint(soundcard, stop, playing)
                if endpoint is None:
                    raise OSError("未找到四声道 DualSense 音频端点")
                frame_source.clear()
                warned = False
                rc = hs.run_device(gain=gain, frame_source=frame_source,
                                   crash_mode=crash_mode, endpoint=endpoint)
                if rc == 0:
                    return
                raise OSError(f"音圈返回状态码 {rc}")
            except KeyboardInterrupt:
                return
            except Exception as exc:
                if not warned:
                    print(f"握把等待重连（{exc}）。", flush=True)
                    warned = True
            finally:
                playing.clear()
            stop.wait(RECONNECT_S)
    except Exception as exc:
        print(f"音圈通道无法启动（{exc}）。", flush=True)
    finally:
        if initialized:
            ole32.CoUninitialize()


def close_pad(pad):
    """仅从设备工作线程调用，避免读线程或底层设备卡住遥测循环。"""
    try:
        pad.close()
    except Exception:
        # 初始化中断时库可能还没有创建 report_thread。
        try:
            pad.device.close()
        except Exception:
            pass


class TriggerLink:
    """设备枚举、初始化和写入都在后台进行。每次连接只发送新收到的反馈。"""

    def __init__(self, library, sim, off, stop):
        self.library, self.sim, self.off, self.stop = library, sim, off, stop
        self.pad = None
        self.last_sent = False
        self._pending = deque(maxlen=1)
        self._wake = threading.Event()
        self.thread = threading.Thread(target=self._worker, daemon=True)

    def send(self, r2, l2):
        if self.pad is not None:
            self._pending.append((r2, l2))
            self._wake.set()

    def _worker(self):
        warned = False
        while not self.stop.is_set():
            pad = None
            try:
                pad = open_pad(self.library)
                self._pending.clear()
                self._wake.clear()
                self.pad = pad
                print(f"手柄已连接，扳机输出 {HZ} Hz。", flush=True)
                while not self.stop.is_set():
                    self._wake.wait(wt.TRIGGER_TIMEOUT_S)
                    self._wake.clear()
                    if self.stop.is_set():
                        break
                    reader = getattr(pad, "report_thread", None)
                    if not getattr(pad, "connected", True) or (reader is not None and not reader.is_alive()):
                        raise OSError("手柄已断开")
                    try:
                        r2, l2 = self._pending.pop()
                    except IndexError:
                        r2 = l2 = self.off  # 主线程无响应也主动释放
                    push(self.sim, pad, r2, l2)
                    warned = False
                    self.last_sent = True
            except Exception as exc:
                if not warned:
                    print(f"扳机等待重连（{exc}）。", flush=True)
                    warned = True
            finally:
                self.pad = None
                self.last_sent = False
                if pad is not None:
                    if getattr(pad, "connected", True):
                        release(self.sim, pad, self.off)
                    # 旧设备的底层读取可能阻塞，不能拖住下一次 USB 重连。
                    closer = threading.Thread(target=close_pad, args=(pad,), daemon=True)
                    closer.start()
                    closer.join(timeout=0.25)
            self.stop.wait(RECONNECT_S)

    def finish(self):
        self.stop.set()
        self._wake.set()
        self.thread.join(timeout=0.75)


def open_pad(library):
    pad = library.pydualsense()
    original_write = pad.writeReport

    def write_report(report):
        # pydualsense 每读一份输入就想回写一次。主程序按 60 Hz 一次写完两边，
        # 避免后台线程抢发尚未更新完整的扳机字节和过期指令。
        if threading.current_thread() is getattr(pad, "report_thread", None):
            return
        # USB HID 只设置两侧扳机，保留音圈输出。
        if report and report[0] == 0x02:
            report[1] &= 0x0C
            report[2] = 0
        return original_write(report)

    pad.writeReport = write_report
    try:
        pad.init()
    except Exception:
        close_pad(pad)
        raise
    return pad


def push(sim, pad, r2, l2):
    sim.apply_effect(pad.triggerR, *r2[:3])
    sim.apply_effect(pad.triggerL, *l2[:3])
    pad.writeReport(pad.prepareReport())


def release(sim, pad, off):
    for attempt in range(3):
        try:
            push(sim, pad, off, off)
        except Exception as exc:
            print(f"未能确认扳机已释放：{exc}")
            return
        if attempt < 2:
            time.sleep(1.0 / HZ)


def demo_signals(t, pedal, brake):
    """模拟四轮相对车速，踏板开度来自手柄，复用游戏中的整条扳机计算链。"""
    ratio = 1.0
    if t < 4:
        label = "缓慢扣下 R2 和 L2，感受两种渐进阻力。"
    elif t < 8:
        label = "保持油门，感受 R2 减阻、打滑脉冲和恢复。"
        if t < 7:
            ratio += min(0.45, (t - 4) * 0.22)
    elif t < 11:
        label = "继续扣住 R2，感受两次换挡。"
    else:
        label = "松开 R2，扣住 L2，感受抱死前的减阻和 ABS 抓放。"
        if 12 <= t < 15:
            ratio -= min(0.45, (t - 12) * 0.22)
    speed = 20.0
    wheels = [speed * ratio] * 4
    lock, slip = wt.wheel_states(speed, wheels)
    return label, dict(pedal=pedal, brake=brake, brake_valid=True, rpm=4000, rpm_ratio=0.5,
                       gear=2 + int(t >= 8.5) + int(t >= 10), speed_kmh=speed * 3.6,
                       wheel_speed=[w / wt.WHEEL_RADIUS_M for w in wheels],
                       slip_any=any(slip), lock_any=any(lock))


def trigger_demo(trigger_scale):
    try:
        import pydualsense
        sim = load_effects(pydualsense, trigger_scale=trigger_scale)
        pad = open_pad(pydualsense)
    except Exception as exc:
        print(f"无法打开 DualSense，请检查 USB 连接和手柄依赖（{exc}）。")
        return 3
    off = (sim.TriggerModes.Off, 0, 0, "OFF")
    try:
        global _console_handler
        _console_handler = install_console_cleanup(sim, pad, off)
        pedals = Pedals(pad)
        state = wt.TelemetryState(shift_ms=sim.SHIFT_MS)
        print("扳机测试共 16 秒，可按 Ctrl+C 停止。", flush=True)
        previous = None
        start = time.monotonic()
        while (t := time.monotonic() - start) < 16:
            label, sig = demo_signals(t, pedals.R2 or 0, pedals.L2 or 0)
            if label != previous:
                print(label, flush=True)
                previous = label
            push(sim, pad, *calculate(sim, state, sig, t))
            time.sleep(1.0 / HZ)
    finally:
        release(sim, pad, off)
    return 0


_console_handler = None


def install_console_cleanup(sim, pad, off):
    """点窗口 X 关控制台时，Windows 直接终止进程，finally 来不及执行。

    DS5 的自适应扳机是持久状态，只认 Off 指令或断电——所以程序被强关后
    扳机会停在最后一个效果上，手感上就是「窗口都关了还在顶」。这里注册
    控制台事件回调，在系统给出的约 5 秒清理窗口内把两个扳机复位。
    返回值必须一直持有，否则回调被回收，事件就没人接。
    """
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        prototype = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _on_event(event):
            # 2 = CLOSE（点 X / 关窗）, 5 = LOGOFF, 6 = SHUTDOWN
            if event in (2, 5, 6):
                try:
                    if isinstance(pad, TriggerLink):
                        pad.stop.set()
                    current = pad.pad if isinstance(pad, TriggerLink) else pad
                    if current is not None:
                        release(sim, current, off)
                except Exception:
                    pass
                return 1
            return 0

        callback = prototype(_on_event)
        if not ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True):
            return None
        return callback
    except Exception:
        return None


def status_worker(pending, stop):
    stdout = sys.stdout
    buffer = getattr(stdout, "buffer", None)
    raw = getattr(buffer, "raw", buffer)
    while not stop.wait(0.05):
        try:
            hz, frames, sig, r2, l2, sent, playing, first_wait, detected_game = pending.pop()
        except IndexError:
            continue
        gear, rpm, ratio = ("—", "—", "—") if sig is None else (
            sig["gear_label"], f"{sig['rpm']:.0f} rpm", f"{sig['rpm_ratio']:.1%}")
        line = (f"状态：取帧 {hz:.1f} Hz｜已读 {frames} 帧｜档位 {gear}｜转速 {rpm}｜转速比 {ratio}｜"
                f"R2 {r2[3]} 力度 {int(r2[2])}｜L2 {l2[3]} 力度 {int(l2[2])}｜"
                f"扳机{'已下发' if sent else '未下发'}｜音圈{'运行中' if playing else '未运行'}")
        if sig is not None:
            line += f"｜轮速{WHEEL_LABELS.get(sig.get('wheel_status'), '未知')}"
        stats = getattr(hs, "STATUS", None) or {}
        if stats.get("landings") or stats.get("scrapes"):
            line += f"｜落地 {stats['landings']} 次｜擦碰 {stats['scrapes']} 次"
        if stats.get("crashes"):
            line += f"｜撞击 {stats['crashes']} 次（观测峰值 {stats['peak_g']:.1f} G / 减速 {stats['peak_dv']:.0f} m/s2）"
        if first_wait is not None:
            line += f"｜已等待 {first_wait:.0f} 秒，仍在等首帧"
        if detected_game is not None:
            line += f"｜游戏={game_label(detected_game)}"
        try:
            if raw is None:
                print(line, file=stdout, flush=True)
            else:
                # 绕过共享缓冲锁：慢终端不能借状态行卡住主线程的其他提示。
                data = (line + os.linesep).encode(stdout.encoding, errors="backslashreplace")
                while data:
                    written = raw.write(data)
                    if not written:
                        break
                    data = data[written:]
        except (OSError, ValueError):
            return


def console_key():
    """仅读取本程序的活动控制台，不注册全局按键。"""
    if os.name == "nt" and sys.stdin is not None and sys.stdin.isatty():
        import msvcrt
        if msvcrt.kbhit():
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                msvcrt.getwch()
            else:
                return key.lower()
    return None


def live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *,
         trigger_scale=None, game="wrc7", crash_mode="strong", udp_forward=None):
    telemetry = wt
    if game == "dr2":
        import dr2_telemetry as telemetry

    game_exe = launcher.GAMES[game]["exe"] if game != "auto" else None
    game_target = game_exe or "任何已知 WRC 游戏进程"
    print(f"Rally-DualSense 构建 {hs.BUILD}（碰撞模式 {crash_mode}）", flush=True)
    if game != "wrc7":
        print(f"游戏={game_label(game)}", flush=True)
    pad_library, audio_ready = load_outputs()
    sim = load_effects(pad_library, trigger_scale=trigger_scale)
    print_trigger_parameters(sim)
    audio_thread = None
    link = None
    stop = threading.Event()
    audio_playing = threading.Event()
    diagnostics = Diagnostics(game, hs.BUILD)
    off = (sim.TriggerModes.Off, 0, 0, "OFF")
    if game == "dr2":
        try:
            reader = telemetry.UdpReader(udp_forward) if udp_forward else telemetry.UdpReader()
        except OSError as exc:
            import errno
            if exc.errno not in (errno.EADDRINUSE, 10048):
                raise
            print("本机 UDP 20777 已被占用。请检查是否重复启动程序，"
                  "或按 README 的 SimHub 说明设置单向转发。", flush=True)
            return 2
        if udp_forward:
            print(f"DR2 已启用本机 UDP 转发，127.0.0.1:{udp_forward}。", flush=True)
    else:
        reader = telemetry.ShmReader()
    frame_slot = FrameSlot(diagnostics.event) if audio_ready else None
    stream = SignalStream(sim.SHIFT_MS, frame_slot, getattr(telemetry, "PACKET_DT", 0.0))
    pedals = Pedals(None, telemetry)
    try:
        if pad_library is not None:
            link = TriggerLink(pad_library, sim, off, stop)
            link.thread.start()
            global _console_handler
            _console_handler = install_console_cleanup(sim, link, off)
        if audio_ready:
            audio_thread = threading.Thread(target=audio_worker,
                                            args=(gain, stop, audio_playing, frame_slot, crash_mode),
                                            daemon=True)
            audio_thread.start()

        pending = deque(maxlen=1)  # 终端慢时只保留最新快照，主循环不等待。
        wait_hint = f"最多等 {wait:g} 秒" if wait else "不限时"
        idle_hint = (f"，连续 {idle_exit:g} 秒无新帧则退出" if idle_exit else "，常驻不退出")
        source_hint = "等待 UDP 数据包（进赛道才会发包）" if game == "dr2" else "等待共享内存遥测首帧"
        print(f"正在{source_hint}（{wait_hint}）{idle_hint}。"
              "任何时候都可以先开本程序再进游戏；关窗口或 Ctrl+C 停止。", flush=True)
        print("在本窗口按 D 保存最近五秒的反馈摘要。"
              + ("按 R 重新标定轮速和悬挂。" if game == "dr2" else ""), flush=True)
        threading.Thread(target=status_worker, args=(pending, stop), daemon=True).start()
        start = next_tick = status_at = time.monotonic()
        last_new = None
        frames = status_frames = 0
        last_sig = None
        warned_odd = False
        warned_read = False
        next_game_check = start
        game_absent_since = None
        detected_game = None
        while True:
            now = time.monotonic()
            # 进程快照比读遥测慢，不能跟着每帧取；游戏重现就重新计时。
            if (exit_with_game or game == "auto") and now >= next_game_check:
                next_game_check = now + 2.0
                if game == "auto":
                    detected_game = launcher.running_game()
                    running = detected_game is not None
                else:
                    running = launcher.game_running(game_exe)
                if exit_with_game:
                    if running:
                        game_absent_since = None
                    elif game_absent_since is None:
                        game_absent_since = now
                    elif now - game_absent_since >= launcher.GAME_GRACE:
                        print(f"连续 {launcher.GAME_GRACE:g} 秒未检测到 {game_target}，自动退出。",
                              flush=True)
                        break
            # 主循环 60 Hz，DR2 遥测 79.8 Hz：每轮只读一包会持续积压，
            # 实测包龄能堆到 17 秒，撞击在队列里被抹平、换挡比画面晚十几秒。
            # 按 reader.drain_max 排空到生产速率（WRC 是共享内存，没有队列，保持 1）。
            drain_max = getattr(reader, "drain_max", 1)
            if not isinstance(drain_max, int) or drain_max < 1:
                drain_max = 4
            key = console_key()
            if key == "d":
                diagnostics.export(now)
            elif key == "r" and game == "dr2":
                reader.recalibrate()
                stream.reset(now)
                print("正在重新标定轮速和悬挂。", flush=True)
            batch = []
            for _ in range(drain_max):
                try:
                    frame = reader.read()
                except Exception as exc:   # 游戏退出会回收共享内存，常驻进程不能跟着死
                    if not warned_read:
                        print(f"读取遥测失败（{exc}），继续等待游戏，不退出。", flush=True)
                        warned_read = True
                    frame = None
                    break
                if frame is None:
                    break
                batch.append(frame)
                frames += 1
                warned_odd = warned_read = False
            if batch:
                last_new = now
            elif getattr(reader, "stuck_odd", False) and not warned_odd:
                print("遥测序号持续为奇数，读到了半帧；等待补丁恢复。", flush=True)
                warned_odd = True
            if last_new is None:
                if wait and now - start >= wait:
                    print(f"等待首帧已达 {wait:g} 秒，自动退出。")
                    break
            elif idle_exit and now - last_new >= idle_exit:
                print(f"连续 {idle_exit:g} 秒没有新遥测帧，自动退出。")
                break
            if seconds and now - start >= seconds:
                print("已达到指定运行时长，退出。")
                break
            pedals.pad = link.pad if link is not None else None
            last_sig = stream.receive(batch, pedals, now)
            if last_sig is not None:
                r2, l2 = current_effects(sim, stream.state, last_sig, max(now, stream.cursor))
            else:
                r2 = l2 = off
            if link is not None:
                link.send(r2, l2)
            sent = link is not None and link.last_sent
            diagnostics.report(now, last_sig, r2, l2, sent, audio_playing.is_set())
            elapsed = now - status_at
            if elapsed >= 2.0:
                pending.append(((frames - status_frames) / elapsed, frames, last_sig,
                                r2, l2, sent, audio_playing.is_set(),
                                now - start if last_new is None else None, detected_game))
                status_at, status_frames = now, frames
            next_tick += 1.0 / HZ
            delay = next_tick - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_tick = time.monotonic()
    finally:
        stop.set()
        try:
            if link is not None:
                link.finish()
        finally:
            reader.close()
            if audio_thread is not None and audio_thread.ident is not None:
                audio_thread.join(timeout=1.5)
            if udp_forward:
                print(f"本机已转发 {reader.forwarded} 包，发送失败 {reader.forward_errors} 包。")
    return 0


class ChineseArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "参数无效，请用 --help 查看用法。\n")


def main():
    parser = ChineseArgumentParser(add_help=False, usage=argparse.SUPPRESS)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("-V", "--version", action="version", version=f"Rally DualSense {hs.BUILD}")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", nargs="?", type=float, const=8.0)
    modes.add_argument("--crash-demo", action="store_true")
    modes.add_argument("--trigger-demo", action="store_true")
    modes.add_argument("--road-demo", action="store_true")
    parser.add_argument("--crash-mode", choices=hs.CRASH_MODES, default="strong")
    modes.add_argument("--selftest", action="store_true")
    modes.add_argument("--find-game", action="store_true")
    parser.add_argument("-s", "--seconds", type=float)
    parser.add_argument("--wait", type=float, default=0.0)
    parser.add_argument("--gain", type=float, default=1.60)
    # 默认 None：不传就沿用 simulate.TRIGGER_FORCE_SCALE。
    # 这里写死数字会把模块默认值盖掉——改 simulate.py 等于白改（v0.2.3 踩过）。
    parser.add_argument("--trigger-scale", type=float, default=None, metavar="0~1")
    parser.add_argument("--idle-exit", type=float, default=0.0)
    parser.add_argument("--udp-forward", type=int, metavar="PORT")
    parser.add_argument("--test-crash", action="store_true")
    parser.add_argument("--exit-with-game", action="store_true")
    game_choices = (*launcher.GAMES, "auto")
    parser.add_argument("--game", default="wrc7")
    modes.add_argument("--studio", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.game not in game_choices:
        parser.exit(2, f"--game 参数无效，可选值：{'、'.join(game_choices)}。\n")
    if args.trigger_scale is not None and not 0.0 <= args.trigger_scale <= 1.0:
        parser.error("扳机力度缩放无效")
    options = {}
    if args.udp_forward is not None:
        import dr2_telemetry as dr2
        if (args.game != "dr2" or not dr2.valid_forward_port(args.udp_forward)
                or args.dry_run is not None or args.crash_demo or args.trigger_demo
                or args.find_game or args.selftest or args.road_demo):
            parser.exit(2, "--udp-forward 仅限 DR2 实时模式，端口 1024~65535，不能是 20777。\n")
        options["udp_forward"] = args.udp_forward
    if args.help:
        print("用法：run.py [--version] [--dry-run [秒数] | --selftest | --find-game | --crash-demo | --trigger-demo | --road-demo]"
              " [-s 秒数] [--wait 秒数] [--gain 增益]"
              " [--udp-forward 端口] [--trigger-scale 比例] [--idle-exit 秒数] [--test-crash] [--exit-with-game]"
              f" [--game {{{','.join(game_choices)}}}]\n"
              "默认读取游戏遥测并输出；离线演练默认 8 秒，真机默认不限制时长。\n"
              "--trigger-scale 同时缩放 R2/L2 扳机力度（0.0~1.0，不传则用默认力度 0.70）。\n"
              "--udp-forward 端口 仅 DR2 实时模式把遥测转发至本机另一端口，默认关闭。\n"
              "--wait 指定等待首帧的最长秒数（默认 0，不限时）。\n"
              "--idle-exit 指定无新遥测帧多久后自动退出（默认 0，常驻，只有手动关才退）。\n"
              "--road-demo 无需游戏，测试路面、左右路肩、落地、擦碰与正面撞击。\n"
              "--crash-demo 无需游戏，依次测试左右握把、原版、加强同相和加强反相。\n"
              "--trigger-demo 无需游戏，按提示操作扳机，体验打滑、换挡和抱死。\n"
              "--crash-mode strong（默认加强）、classic（原版）、reverse（右侧碰撞反相）。\n"
              "--test-crash 每 2.5 秒凭空触发一次撞击震动，用来确认撞击层是否出声。\n"
              "--find-game 只查找游戏目录与遥测补丁，不启动设备。\n"
              f"--game 可选 {'、'.join(game_choices)}（默认 wrc7；auto 仅匹配 WRC；DR2 必须显式选择）。\n"
              f"--exit-with-game 连续 {launcher.GAME_GRACE:g} 秒未检测到游戏进程时退出。")
        return 0
    if args.find_game:
        for key, spec in launcher.GAMES.items():
            game_dir = launcher.find_game_dir(key)
            print(f"游戏={spec['display_name']}")
            print(f"游戏目录：{game_dir or '未找到'}")
            print(launcher.telemetry_status(game_dir, key))
        return 0
    offline = args.dry_run is not None
    seconds = args.seconds if args.seconds is not None else (args.dry_run if offline else 0.0)
    if not math.isfinite(seconds) or seconds < 0 or (offline and seconds == 0):
        parser.error("秒数无效")
    if not math.isfinite(args.wait) or args.wait < 0:
        parser.error("首帧等待秒数无效")
    if not math.isfinite(args.idle_exit) or args.idle_exit < 0:
        parser.error("空闲退出秒数无效")
    if not math.isfinite(args.gain) or args.gain < 0:
        parser.error("增益无效")
    if args.road_demo:
        return play_demo(road_samples(args.gain, args.crash_mode), "共八段")
    if args.crash_demo:
        return crash_demo(args.gain)
    if args.trigger_demo:
        return trigger_demo(args.trigger_scale)
    if args.test_crash:
        hs.TEST_CRASH = True
        print("测试模式：每 2.5 秒凭空触发一次撞击震动，用于确认撞击层到底有没有出声。", flush=True)
    if args.selftest:
        return selftest(trigger_scale=args.trigger_scale)
    if offline:
        return dry_run(seconds, args.gain, trigger_scale=args.trigger_scale, game=args.game,
                       crash_mode=args.crash_mode)
    if args.studio:
        import studio
        return studio.run(sys.modules[__name__], args)
    return live(seconds, args.gain, args.wait, args.idle_exit,
                exit_with_game=args.exit_with_game, trigger_scale=args.trigger_scale, game=args.game,
                crash_mode=args.crash_mode, **options)


if __name__ == "__main__":
    # Windows 便携版重定向到文件或管道时默认沿用本地代码页，与 UTF-8 启动菜单不一致。
    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        rc = main()
    except SystemExit as exc:
        rc = exc.code
    except KeyboardInterrupt:
        print("已停止。")
        rc = 0
    except Exception as exc:
        print(f"运行失败：{type(exc).__name__}：{exc}", file=sys.stderr)
        rc = 2
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(rc)
