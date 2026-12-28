"""实时输入只解析一次。扳机和握把共享换挡事件、抓地力及会话边界。"""

from collections import deque
from datetime import datetime
import json
from pathlib import Path
import sys
import threading

import wrc_telemetry as wt


class FrameSlot:
    """非阻塞音圈队列，保留一轮排空过程中间包的短事件。"""

    def __init__(self, event_sink=None, maxlen=32):
        self.event_sink = event_sink
        self._lock = threading.Lock()
        self._frames = deque(maxlen=maxlen)

    def put(self, sig, timestamp, shifted):
        with self._lock:
            self._frames.append((sig, timestamp, shifted))

    def drain(self, now):
        with self._lock:
            batch = list(self._frames)
            self._frames.clear()
        return [sample for sample in batch if now - sample[1] < wt.TRIGGER_TIMEOUT_S]

    def clear(self):
        with self._lock:
            self._frames.clear()


class SignalStream:
    """按遥测时钟推进状态。HID 按输出时钟取当前踏板，不重复判定旧帧。"""

    def __init__(self, shift_ms, audio=None, packet_dt=0.0):
        self.state = wt.TelemetryState(shift_ms=shift_ms)
        self.audio = audio
        self.packet_dt = packet_dt
        self.last_rx = self.cursor = self.last_frame = self.sig = None

    def reset(self, now):
        self.state.update(None, now)
        self.last_rx = self.cursor = self.last_frame = self.sig = None
        if self.audio is not None:
            self.audio.clear()

    def _timestamps(self, count, now):
        # DR2 每轮 1~4 包。按固定周期拆开，不让主线程抖动放大位置差分。
        step = self.packet_dt
        if not step:
            return [now]
        start = now - (count-1)*step
        if self.cursor is not None:
            predicted = self.cursor + step
            if abs(start-predicted) <= 0.050:
                start = predicted
        return [start+i*step for i in range(count)]

    def receive(self, batch, pedals, now):
        if self.last_rx is not None and (now < self.last_rx or now-self.last_rx >= wt.TRIGGER_TIMEOUT_S):
            self.reset(now)
        if batch:
            self.last_rx = now
            for frame, stamp in zip(batch, self._timestamps(len(batch), now)):
                sig = pedals.signals(frame)
                if self.state.session is not None and self.state.session != sig.get("session", 0):
                    if self.audio is not None:
                        self.audio.clear()
                self.state.update(sig, stamp)
                sig["slip_level"] = self.state.slip_level
                if self.audio is not None:
                    self.audio.put(sig, stamp, self.state.shifted)
                self.cursor, self.last_frame, self.sig = stamp, frame, sig
        elif self.last_frame is not None:
            # WRC 踏板来自手柄。遥测短暂缺包时松开刹车仍应立即停止 ABS。
            self.sig = pedals.signals(self.last_frame)
            self.state.brake_valid = self.sig.get("brake_valid", False)
        return self.sig


WHEEL_LABELS = {"ready": "可用", "checking": "校验中", "unreliable": "不可靠",
                "invalid": "当前帧无效"}


class Diagnostics:
    """只记最近五秒反馈摘要。时间相对导出时刻，不存原始包、路径或设备标识。"""

    SECONDS = 5

    def __init__(self, game, build):
        self.game = game
        self.build = build
        self._events = deque(maxlen=512)
        self._reports = deque(maxlen=360)
        self._lock = threading.Lock()
        self._writing = threading.Lock()

    def event(self, stamp, kind, source, strength, direction):
        with self._lock:
            self._events.append((stamp, kind, source, strength, direction))

    def report(self, stamp, sig, r2, l2, pad, audio, grips=None, *, controller=None):
        if not sig:
            return
        self._reports.append((stamp, sig.get("session", 0), sig["gear"], round(sig["speed_kmh"], 2),
                              sig.get("wheel_status"), sig["pedal"], sig["brake"],
                              r2[-1], r2[2], l2[-1], l2[2], bool(pad), bool(audio),
                              *(grips or ()), *((controller,) if controller is not None else ())))

    def snapshot(self, now):
        def recent(rows):
            return [[round((t-now)*1000), *fields] for t, *fields in rows if now-t <= self.SECONDS]

        with self._lock:
            events = tuple(self._events)
        size = len(self._reports[-1]) if self._reports else 0
        extra = {15: ["left_pct", "right_pct"],
                 16: ["left_pct", "right_pct", "controller"]}.get(size, [])
        return dict(build=self.build, game=self.game,
                    report_fields=["ms", "session", "gear", "kmh", "wheels", "throttle", "brake",
                                   "r2", "r2_byte", "l2", "l2_byte", "hid", "audio"] + extra,
                    event_fields=["ms", "event", "source", "value", "side"],
                    reports=recent(self._reports), events=recent(events))

    def export(self, now, *, folder=None, result=None, preview=False):
        if not self._writing.acquire(blocking=False):
            return
        snapshot = self.snapshot(now)
        if preview:
            snapshot["preview"] = True
        thread = threading.Thread(target=self._save, args=(snapshot,folder,result), daemon=True)
        thread.start()

    def _save(self, snapshot, folder=None, result=None):
        try:
            base = sys.executable if getattr(sys, "frozen", False) else __file__
            location = Path(base).parent if folder is None else Path(folder)
            target = location / datetime.now().strftime("feedback-%Y%m%d-%H%M%S-%f.json")
            with target.open("x", encoding="utf-8") as fp:
                json.dump(snapshot, fp, ensure_ascii=False)
            print(f"已在程序目录保存最近五秒的反馈摘要 {target.name}", flush=True)
            if result:
                result("反馈摘要已保存到程序目录  " + target.name)
        except OSError as exc:
            print(f"写入反馈摘要失败（{exc}）。", flush=True)
            if result:
                result("导出失败，请检查程序目录写入权限")
        finally:
            self._writing.release()
