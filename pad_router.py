"""Single DualSense output. Only the device thread owns HID writes and release."""
from collections import deque
import math
import threading
import time

from feedback_stream import FrameSlot
import haptics_synth as hs
from wrc_telemetry import TRIGGER_TIMEOUT_S


class Sony:
    def __init__(self, api, library, sim):
        self.api, self.sim = api, sim
        self.raw = api.open_pad(library)
        self.label = "DualSense Edge" if getattr(self.raw, "is_edge", False) else "DualSense"
        self.transport = self.raw.conType.name
        self.off = (sim.TriggerModes.Off, 0, 0, "OFF")

    @property
    def state(self):
        return self.raw.state

    def poll(self):
        if not self.raw.connected or not self.raw.report_thread.is_alive():
            raise OSError("DualSense 已断开")

    def send(self, r2, l2):
        self.api.push(self.sim, self.raw, r2, l2)

    def release(self):
        for _ in range(3):
            self.send(self.off, self.off)

    def close(self):
        closer = threading.Thread(target=self.api.close_pad, args=(self.raw,), daemon=True)
        closer.start()
        closer.join(.25)


class Link:
    """Latest command only. A stale game, stalled parent or switch must release the triggers."""
    def __init__(self, stop, opener, *, once=False, retry=.65):
        self.stop, self.opener, self.once, self.retry = stop, opener, once, retry
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.wake = threading.Event()
        self.ready = threading.Event()
        self.parking = threading.Event()
        self.lock = threading.Lock()
        self.pad = self.error = self.fault = None
        self.last_sent = False
        self.pending = None

    def park(self):
        with self.lock:
            self.pending = None
            if self.pad is not None:
                self.parking.set()
                self.wake.set()

    def send(self, pad, r2, l2, stamp):
        with self.lock:
            if pad is self.pad and pad is not None and not self.parking.is_set():
                self.pending = (pad, r2, l2, stamp + TRIGGER_TIMEOUT_S)
                self.wake.set()

    def _worker(self):
        while not self.stop.is_set():
            dev = None
            armed = False
            deadline = 0.
            try:
                dev = self.opener()
                with self.lock:
                    self.error = self.fault = self.pending = None
                    self.pad = dev
                self.ready.set()
                while not self.stop.is_set():
                    left = max(0., deadline - time.monotonic()) if deadline else .008
                    self.wake.wait(min(.008, left))
                    self.wake.clear()
                    if self.stop.is_set():
                        break
                    dev.poll()
                    with self.lock:
                        pending, self.pending = self.pending, None
                        park = self.parking.is_set()
                    now = time.monotonic()
                    if park:
                        if armed:
                            dev.release()
                        deadline = 0.
                        armed = self.last_sent = False
                        self.parking.clear()
                    elif pending and pending[0] is dev and now < pending[3]:
                        armed = True
                        dev.send(pending[1], pending[2])
                        deadline = pending[3]
                        self.last_sent = True
                    elif deadline and now >= deadline:
                        dev.release()
                        deadline = 0.
                        armed = self.last_sent = False
            except Exception as exc:
                self.error = str(exc)
            finally:
                with self.lock:
                    self.pad = self.pending = None
                    self.last_sent = False
                    if dev is not None:
                        self.parking.set()
                if dev is not None:
                    try:
                        if armed:
                            dev.release()
                    except Exception as exc:
                        self.fault = str(exc) or "release"
                    try:
                        dev.close()
                    except Exception as exc:
                        self.error = str(exc)
                self.parking.clear()
                self.ready.set()
            if self.once:
                break
            self.stop.wait(self.retry)

    def finish(self):
        self.stop.set()
        self.wake.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=1.5)


REFERENCE = tuple(.17 * math.sin(2 * math.pi * 120 * (i // 2) / hs.FS_GEN)
                  for i in range(2 * (hs.FS_GEN // 60)))


def tune_synth(synth, profile):
    synth.road_scale = profile["road"] / 100
    synth.hit_scale = profile["hits"] / 100


class AudioBus(FrameSlot):
    def __init__(self, profile, event_sink):
        super().__init__(event_sink)
        self.profile = profile
        self.meters = (0, 0)
        self.stop = threading.Event()
        self.playing = threading.Event()

    def tune(self, synth):
        tune_synth(synth, self.profile)

    def levels(self, samples):
        profile = self.profile
        if "check_until" in profile:
            samples = ([REFERENCE[i % len(REFERENCE)] for i in range(len(samples))]
                       if time.monotonic() < profile["check_until"] else [0.] * len(samples))
        levels = []
        for side, name in enumerate(("left", "right")):
            multiplier = profile[name] / 100
            part = samples[side::2]
            if multiplier != 1:
                for index in range(side, len(samples), 2):
                    samples[index] = max(-1., min(1., samples[index] * multiplier))
                part = samples[side::2]
            rms = math.sqrt(sum(x*x for x in part) / max(1, len(part)))
            levels.append(min(100, round(100 * rms)))
        self.meters = tuple(levels)
        return samples


class Router:
    """HID and four-channel audio follow one device, one game and one clock."""
    def __init__(self, api, library, sim, audio_ready, gain, crash_mode, stop, *, port=None):
        self.api, self.sim, self.gain = api, sim, gain
        self.stop, self.crash_mode, self.audio_ready = stop, crash_mode, audio_ready
        self.port = port
        if self.port is None and library is not None:
            self.port = Link(stop, lambda: Sony(api, library, sim))
        self.pad = self.bus = self.thread = self.old_audio = None
        self.enabled = False
        self.off = (sim.TriggerModes.Off, 0, 0, "OFF")

    @property
    def connected(self):
        return self.port.pad if self.port else None

    def start(self):
        if self.port:
            self.port.thread.start()

    def park(self):
        if self.pad:
            self.port.park()
        if self.bus:
            self.bus.stop.set()
            self.bus.clear()
            self.old_audio = self.thread
        self.bus = self.thread = self.pad = None
        self.enabled = False

    def bind(self, pad, stream, profile, enabled, now, event_sink, *, reset=False):
        if reset or pad is not self.pad or enabled != self.enabled:
            stream.reset(now)
            stream.audio = None
            self.park()
            if self.port and self.port.parking.is_set():
                return False
            if self.connected is not pad:
                return False
            self.pad, self.enabled = pad, enabled
        if self.bus:
            self.bus.profile = profile
        elif enabled and getattr(pad, "transport", "") == "USB" and self.audio_ready and (
                not self.old_audio or not self.old_audio.is_alive()):
            self.bus = stream.audio = AudioBus(profile, event_sink)
            self.thread = threading.Thread(target=self.api.audio_worker,
                                           args=(self.gain, self.bus.stop, self.bus.playing,
                                                 self.bus, self.crash_mode), daemon=True)
            self.thread.start()
        return self.pad is pad and not (self.port and self.port.parking.is_set())

    def output(self, stream, sig, now, profile):
        if self.pad is None or not self.enabled or sig is None:
            if self.pad and self.port.last_sent:
                self.port.park()
            return self.off, self.off, (0, 0)
        at = max(now, stream.cursor)
        rt, lt = profile["rt"] / 100, profile["lt"] / 100
        state, sim = stream.state, self.sim
        r2 = sim.effect_for_r2(state, sig["pedal"], sig["rpm_ratio"], at, scale=rt) if rt else self.off
        l2 = sim.effect_for_l2(state, sig["brake"], at, scale=lt) if lt else self.off
        levels = self.bus.meters if self.bus and self.bus.playing.is_set() else (0, 0)
        stamp = stream.last_rx
        if "check_until" in profile:
            stamp = min(stamp, profile["check_until"] - TRIGGER_TIMEOUT_S)
        self.port.send(self.pad, r2, l2, stamp)
        return r2, l2, levels

    def finish(self):
        self.park()
        self.stop.set()
        if self.port:
            self.port.finish()
        if self.old_audio:
            self.old_audio.join(1.5)
