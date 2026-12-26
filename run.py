"""WRC 7 遥测、DualSense 扳机和音圈的单进程入口。"""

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

import haptics_audio as ha
import haptics_synth as hs
import launcher
import mock_patch
import wrc_telemetry as wt

HZ = 60
NO_FRAME_S = 5.0
NEUTRAL_AFTER_S = wt.TRIGGER_TIMEOUT_S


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
    accel, _, ratio = state.update(sig, now)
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
        if hid.enumerate(vendor_id=0x054C, product_id=0x0CE6):
            pad = "已连接"
    except Exception:
        pad = "无法探测（hid 不可用）"
    spk = "未找到"
    try:
        import soundcard as sc
        for cand in sc.all_speakers():
            if "dualsense" in cand.name.lower():
                spk = f"已找到（{cand.name}，{cand.channels} ch）"
                break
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
    print("自检通过：未连接设备，未打开共享内存")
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
    state = wt.TelemetryState(shift_ms=sim.SHIFT_MS)
    synth = hs.HapticSynth(gain=gain, crash_mode=crash_mode, peak_sink=lambda *args: None)
    # 时间以两倍速扫过假驾驶场景，8 秒的 60 Hz 样本能覆盖第 13 秒后的重刹。
    ticks = max(1, round(seconds * HZ))
    counts = (Counter(), Counter())
    ranges = ({}, {})
    audio_samples = 0
    for i in range(ticks):
        now = i / HZ
        frame = wt.parse(mock_patch.build_frame(2.0 * now, i * 2))
        base = wt.to_signals(frame)
        # 假帧没有踏板；用模拟转速和减速信号生成离线踏板输入。
        braking = base["g_lon"] > 1.0
        sig = wt.to_signals(frame, pedal=0 if braking else int(base["rpm_ratio"] * 255),
                            brake=(180 + i % 76) if braking else 0)
        for tags, spans, (_, _, p1, tag) in zip(counts, ranges, calculate(sim, state, sig, now)):
            force = int(p1)
            lo, hi = spans.get(tag, (force, force))
            spans[tag] = min(lo, force), max(hi, force)
            tags[tag] += 1
        synth.update(sig, now)
        audio_samples += len(synth.render(hs.FS_GEN // HZ)) // 2

    print(f"离线演练：{ticks / HZ:g} 秒，{ticks} 帧，假驾驶时间两倍速，换挡 {state.shift_count} 次")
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


class FrameSlot:
    """主循环与音圈线程共用的帧队列。

    UDP 端口只能被一个 socket 绑定，两个 UdpReader 会争抢 20777：
    后建的那个直接 OSError，音圈整条线静音（实测症状就是手柄不震、
    撞墙与路面全无反馈）。所以主循环独占 reader，音圈从这里取。

    存的是队列而不是最新一帧：主循环 60 Hz 读 79.8 Hz 的源，一轮会排空
    几包，只留最后一帧会让中间帧里的换挡与撞击被直接覆盖——那是瞬时事件，
    错过就不会再出现。read() 仍保留给只看状态的调用方；音圈走 drain()。
    """

    packet_dt = 1.0 / 79.8   # DR2 遥测间隔，音圈按它还原一批帧各自的时间戳

    def __init__(self, maxlen=32):
        self._lock = threading.Lock()
        self._frames = deque(maxlen=maxlen)

    def put(self, frame):
        with self._lock:
            self._frames.append(frame)

    def read(self):
        """取最新一帧，不清空队列（兼容只看状态的调用方）。"""
        with self._lock:
            return self._frames[-1] if self._frames else None

    def drain(self):
        """取走全部待处理帧，按到达顺序返回；空则返回空列表。"""
        with self._lock:
            if not self._frames:
                return []
            out = list(self._frames)
            self._frames.clear()
            return out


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
    # 现有查找器可能选中其他多声道设备或双声道手柄；这里两项都要匹配。
    names = ("dualsense", "wireless controller", "无线控制器", "无线手柄")
    for speaker in soundcard.all_speakers():
        if not any(name in (speaker.name or "").casefold() for name in names):
            continue
        try:
            if int(speaker.channels) == 4:
                return AudioEndpoint(speaker, stop, playing)
        except Exception:
            continue
    return None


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


def crash_demo(gain):
    import numpy as np
    import soundcard
    endpoint = dualsense_endpoint(soundcard, threading.Event(), threading.Event())
    if endpoint is None:
        print("未发现四声道 DualSense。请用 USB 数据线连接并启用手柄音频设备。")
        return 3
    print(f"输出到 {endpoint.name}，请握住手柄。共五次，Ctrl+C 可停止。", flush=True)
    with endpoint.player(hs.FS_OUT, 4, 3200) as stream:
        for label, samples in crash_samples(gain):
            print(label, flush=True)
            data = np.zeros((hs.FS_OUT, 4), dtype=np.float32)
            data[:len(samples)//2, 2:] = np.asarray(samples).reshape(-1, 2)
            stream.play(data, hs.FS_OUT)
            time.sleep(0.6)
    print("对比完成。若左右检查都无反馈，请检查 USB 音频、静音状态和设备占用。")
    return 0


def audio_worker(pedals, seconds, gain, stop, playing, telemetry=None, frame_source=None,
                 crash_mode="strong"):
    old_pad = hs._DPAD
    old_finder = ha.find_haptic_endpoint
    ole32 = None
    initialized = False
    try:
        if os.name == "nt":
            # SoundCard 在导入线程初始化 COM；独立播放线程也需要初始化。
            ole32 = ctypes.windll.ole32
            status = ole32.CoInitializeEx(None, 0)
            if status < 0:
                raise OSError(f"音频线程无法初始化 COM：{status & 0xFFFFFFFF:#010x}")
            initialized = True
        hs._DPAD = pedals
        ha.find_haptic_endpoint = lambda sc: dualsense_endpoint(sc, stop, playing)
        rc = hs.run_device(seconds=seconds, gain=gain, telemetry=telemetry,
                           frame_source=frame_source, crash_mode=crash_mode)
        if rc:
            print(f"音圈通道已跳过，状态码 {rc}", flush=True)
    except Exception as exc:
        print(f"音圈通道已停用：{exc}", flush=True)
    finally:
        hs._DPAD = old_pad
        ha.find_haptic_endpoint = old_finder
        if initialized:
            ole32.CoUninitialize()


def open_pad(library):
    pad = library.pydualsense()
    original_write = pad.writeReport

    def write_report(report):
        # 两条 HID 写入路径都不能启用传统震动，否则会抢占 USB 音圈。
        if report and report[0] == 0x02:
            report[1] &= 0x0C
            report[2] = 0
        return original_write(report)

    pad.writeReport = write_report
    pad.init()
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
                    release(sim, pad, off)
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
        stats = getattr(hs, "STATUS", None) or {}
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


def live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *, trigger_scale=None, game="wrc7", crash_mode="strong"):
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
    pad = None
    audio_thread = None
    stop = threading.Event()
    audio_playing = threading.Event()
    reader = telemetry.UdpReader() if game == "dr2" else telemetry.ShmReader()
    # UDP 只能被一个 socket 绑定，主循环独占 reader，音圈从帧槽取最新帧。
    frame_slot = FrameSlot() if game == "dr2" else None
    off = (sim.TriggerModes.Off, 0, 0, "OFF")
    try:
        if pad_library is not None:
            try:
                pad = open_pad(pad_library)
                print(f"手柄扳机输出已启动：{HZ} Hz")
                global _console_handler
                _console_handler = install_console_cleanup(sim, pad, off)
            except Exception as exc:
                print(f"手柄通道已跳过：{exc}")
        pedals = Pedals(pad, telemetry)
        if audio_ready:
            audio_thread = threading.Thread(target=audio_worker,
                                            args=(pedals, seconds, gain, stop, audio_playing,
                                                  telemetry, frame_slot, crash_mode),
                                            daemon=True)
            audio_thread.start()

        # DR2 的帧标定由 UdpReader 完成；扳机状态消费两种源共用的 signals 字典。
        state = wt.TelemetryState(shift_ms=sim.SHIFT_MS)
        pending = deque(maxlen=1)  # 终端慢时只保留最新快照，主循环不等待。
        wait_hint = f"最多等 {wait:g} 秒" if wait else "不限时"
        idle_hint = (f"，连续 {idle_exit:g} 秒无新帧则退出" if idle_exit else "，常驻不退出")
        source_hint = "等待 UDP 数据包（进赛道才会发包）" if game == "dr2" else "等待共享内存遥测首帧"
        print(f"正在{source_hint}（{wait_hint}）{idle_hint}。"
              "任何时候都可以先开本程序再进游戏；关窗口或 Ctrl+C 停止。", flush=True)
        threading.Thread(target=status_worker, args=(pending, stop), daemon=True).start()
        start = next_tick = status_at = time.monotonic()
        last_new = None
        frames = status_frames = 0
        last_frame = last_sig = None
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
            got_frame = None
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
                got_frame = frame
                frames += 1
                warned_odd = warned_read = False
                if frame_slot is not None:
                    frame_slot.put(frame)
            if last_frame is not None and now - last_new >= NEUTRAL_AFTER_S:
                # 旧帧会在短断流期间复用，恢复首帧不可与上一段比较挡位或抓地力。
                state.update(None, now)
                last_frame = last_sig = None
            if got_frame is not None:
                last_frame, last_new = got_frame, now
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
            if last_frame is not None and now - last_new < NEUTRAL_AFTER_S:
                last_sig = pedals.signals(last_frame)
                r2, l2 = calculate(sim, state, last_sig, now)
            else:
                r2 = l2 = off
            if pad is not None:
                try:
                    push(sim, pad, r2, l2)
                except Exception as exc:
                    print(f"手柄输出失败，该通道已停用：{exc}")
                    release(sim, pad, off)
                    pad = None
            elapsed = now - status_at
            if elapsed >= 2.0:
                pending.append(((frames - status_frames) / elapsed, frames, last_sig,
                                r2, l2, pad is not None, audio_playing.is_set(),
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
            if pad is not None:
                release(sim, pad, off)
        finally:
            # 不调用可能等待手柄读线程的关闭方法。
            reader.close()
            if audio_thread is not None and audio_thread.ident is not None:
                audio_thread.join(timeout=0.5)
    return 0


class ChineseArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "参数无效，请用 --help 查看用法。\n")


def main():
    parser = ChineseArgumentParser(add_help=False, usage=argparse.SUPPRESS)
    parser.add_argument("-h", "--help", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", nargs="?", type=float, const=8.0)
    modes.add_argument("--crash-demo", action="store_true")
    modes.add_argument("--trigger-demo", action="store_true")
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
    parser.add_argument("--test-crash", action="store_true")
    parser.add_argument("--exit-with-game", action="store_true")
    game_choices = (*launcher.GAMES, "auto")
    parser.add_argument("--game", default="wrc7")
    args = parser.parse_args()
    if args.game not in game_choices:
        parser.exit(2, f"--game 参数无效，可选值：{'、'.join(game_choices)}。\n")
    if args.trigger_scale is not None and not 0.0 <= args.trigger_scale <= 1.0:
        parser.error("扳机力度缩放无效")
    if args.help:
        print("用法：run.py [--dry-run [秒数] | --selftest | --find-game | --crash-demo | --trigger-demo]"
              " [-s 秒数] [--wait 秒数] [--gain 增益]"
              " [--trigger-scale 比例] [--idle-exit 秒数] [--test-crash] [--exit-with-game]"
              f" [--game {{{','.join(game_choices)}}}]\n"
              "默认读取游戏遥测并输出；离线演练默认 8 秒，真机默认不限制时长。\n"
              "--trigger-scale 同时缩放 R2/L2 扳机力度（0.0~1.0，不传则用默认力度 0.70）。\n"
              "--wait 指定等待首帧的最长秒数（默认 0，不限时）。\n"
              "--idle-exit 指定无新遥测帧多久后自动退出（默认 0，常驻，只有手动关才退）。\n"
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
    return live(seconds, args.gain, args.wait, args.idle_exit,
                exit_with_game=args.exit_with_game, trigger_scale=args.trigger_scale, game=args.game,
                crash_mode=args.crash_mode)


if __name__ == "__main__":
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
