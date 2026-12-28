"""完全离线的仪表预览。仅生成 Frame，始终不持有真实设备、共享内存或 UDP 套接字。"""
import math
from types import SimpleNamespace

import dr2_telemetry as dr
import haptics_synth as hs
import mock_patch
from pad_router import AudioBus, Router, tune_synth
import wrc_telemetry as wt


class VirtualPort:
    def __init__(self, name):
        self.pad = SimpleNamespace(label=name, state=SimpleNamespace(L2=0, R2=0))
        self.parking = SimpleNamespace(is_set=lambda: False)
        self.thread = SimpleNamespace(is_alive=lambda: True)
        self.fault = self.error = None
        self.last_sent = False

    def park(self):
        self.last_sent = False

    def send(self, pad, r2, l2, stamp):
        # 无设备输出
        pass


class PreviewRouter(Router):
    def __init__(self, real):
        port = VirtualPort("DualSense")
        super().__init__(real.api, None, real.sim, False, real.gain, real.crash_mode, real.stop, port=port)
        self.voice = self.levels = None

    def bind(self, pad, stream, profile, enabled, now, event_sink, *, reset=False):
        ready = super().bind(pad, stream, profile, enabled, now, event_sink, reset=reset)
        if not self.enabled:
            self.voice = self.levels = None
        elif stream.audio is None:
            self.voice = hs.HapticSynth(gain=self.gain, peak_sink=lambda *_: None,
                                        event_sink=event_sink, crash_mode=self.crash_mode)
            self.levels = stream.audio = AudioBus(profile, event_sink)
        return ready

    def output(self, stream, sig, now, profile):
        r2, l2, levels = super().output(stream, sig, now, profile)
        if self.voice is not None and sig:
            self.levels.profile = profile
            tune_synth(self.voice, profile)
            for sample, stamp, shifted in self.levels.drain(now):
                self.voice.update(sample, stamp, shifted=shifted)
            self.levels.levels(self.voice.render(hs.FS_GEN//60))
            levels = self.levels.meters
        return r2, l2, levels


class Replay:
    error = ""

    def __init__(self, router, game):
        self.router, self.last_game = router, game
        self.key = None
        self.telemetry = wt
        self.reader = self

    def select(self, choice, running, now):
        game = self.last_game if choice == "auto" else choice
        if game == self.key:
            return False
        self.key = self.last_game = game
        self.telemetry = dr if game == "dr2" else wt
        self.start, self.seq = now, 0
        self.recalibrate()
        return True

    def recalibrate(self):
        self.dr_state = dr.TelemetryState()

    def read(self, now):
        t = now - self.start
        self.seq += 1
        if self.telemetry is dr:
            return [self.dr_state.update(dr.parse(mock_patch.build_dr2_frame(t), seq=self.seq, ts=t), now=now)]
        # 预览从短直道开始，包含抬油、刹车和低挡失去抓地。
        t = (t + 5.5) % 20
        brake = int(225 * math.sin((t-13)*math.pi/4)) if 13 < t < 17 else 0
        gas = round(145 + 76*math.sin(2.7*t) + 32*math.sin(4*t)) if t < 13 else 0
        self.router.pad.state = SimpleNamespace(L2=brake, R2=gas)
        return [wt.parse(mock_patch.build_frame(t, self.seq*2))]

    def close(self):
        pass
