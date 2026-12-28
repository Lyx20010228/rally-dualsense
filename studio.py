"""RallyDS 桌面反馈引擎。界面只通过父进程的两条匿名管道通信。"""
from collections import deque
import json
from pathlib import Path
import queue
import sys
import threading
import time

import dr2_telemetry as dr
from feedback_stream import SignalStream, Diagnostics, WHEEL_LABELS
import haptics_synth as hs
import launcher
from pad_router import Router
from settings import Preferences, PRESETS
import wrc_telemetry as wt


def discover():
    libraries = launcher._steam_libraries(launcher._read_steam_path)
    status = {}
    for key, spec in launcher.GAMES.items():
        folder = launcher._game_in_libraries(libraries, key)
        installed = bool(folder and (Path(folder) / spec["exe"]).is_file())
        status[key] = ("missing" if not installed else "ready"
                       if launcher.patch_installed(folder, game=key) else "patch")
    return status


class Games:
    """进程扫描和 Steam 目录读取不占用输出时钟。"""
    def __init__(self, stop, *, check_legacy=True):
        self.refresh = threading.Event()
        self.stop = stop
        self.check_legacy = check_legacy
        self.installed = {}
        self.running = ()
        self.older = False
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def watch(self):
        check = 0
        while not self.stop.is_set():
            self.older = self.check_legacy and any(launcher.game_running(name) for name in
                             ("Rally-DualSense.exe", "WRC7-DualSense.exe"))
            self.running = tuple(k for k, spec in launcher.GAMES.items()
                                 if launcher.game_running(spec["exe"]))
            if self.refresh.is_set() or time.monotonic() >= check:
                self.refresh.clear()
                try:
                    self.installed = discover()
                except (ValueError, OSError):
                    self.installed = {}
                check = time.monotonic() + 60
            self.stop.wait(.6)


class Source:
    def __init__(self, forward=None, *, require_game=True):
        self.reader = self.key = None
        self.last_game = "wrc7"
        self.require_game = require_game
        self.forward = forward
        self.telemetry = wt
        self.error = ""
        self.retry = 0
        self.previous = ()
        self.seen = False

    def select(self, choice, running, now):
        new = [k for k in running if k not in self.previous]
        self.previous = running
        if choice == "auto":
            target = (new[0] if new else self.key if self.key in running
                      else next(iter(running), None))
        else:
            target = choice if not self.require_game or choice in running else None
        collision = target in ("wrc7", "wrc9") and "wrc7" in running and "wrc9" in running
        if collision:
            target = None
        if target:
            self.last_game = target
        elif choice != "auto":
            self.last_game = choice
        changed = target != self.key
        if changed:
            self.close()
            self.key = target
            self.telemetry = dr if target == "dr2" else wt
            self.retry = 0
        if not target:
            self.error = "两款 WRC 共用遥测，请先退出其中一款" if collision else ""
        elif self.reader is None and now >= self.retry:
            try:
                self.reader = (dr.UdpReader(self.forward) if target == "dr2" else wt.ShmReader())
                self.error = ""
                self.seen = False
            except OSError:
                self.error = ("UDP 20777 被占用，正在重试" if target == "dr2"
                              else "共享内存不可用，正在重试")
                self.retry = now + 1
        return changed

    def read(self, now):
        if self.reader is None:
            return []
        batch = []
        try:
            for _ in range(getattr(self.reader, "drain_max", 1)):
                frame = self.reader.read()
                if frame is None:
                    break
                # 共享内存里的第一帧可能属于上一个进程，等序号变化才采信。
                if self.telemetry is wt and not self.seen:
                    self.seen = True
                    continue
                batch.append(frame)
        except (OSError, ValueError, ArithmeticError):
            self.close()
            self.error = "读帧失败，正在重连"
            self.retry = now + 1
            return []
        if getattr(self.reader, "stuck_odd", False):
            self.error = "等待完整的遥测帧"
        elif batch:
            self.error = ""
        return batch

    def close(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        self.seen = False


class HoldCheck:
    """仅由前台窗口持续按住触发。心跳过期或目标变化后，必须重新按下才能再开。"""
    def __init__(self, key, pad, token, now):
        self.key, self.pad, self.token = key, pad, token
        self.started = now
        self.expires = now + .18
        self.stage = ""

    def keep(self, now):
        if now < self.expires:
            self.expires = min(now + .18, self.started + 5.)

    def effects(self, state, sig, now):
        # 在两段独立握把试感的间隙体验换挡和 ABS。只有扣住相应扳机时才触发。
        elapsed = now - self.started
        state.shift_until = 0.
        state.lock = False
        if 1.5 <= elapsed < 1.5 + state.shift_ms / 1000 and sig["pedal"] >= 32:
            state.shift_until = self.started + 1.5 + state.shift_ms / 1000
            self.stage = "换挡"
        if 3.0 <= elapsed < 3.4 and sig["brake"] >= 32:
            state.brake_valid = state.lock = True
            state.lock_weight = 1.
            state.lock_since = self.started + 3.
            self.stage = "ABS"

    def profile(self, values, now):
        elapsed = now - self.started
        left = .45 <= elapsed < 1.45 or 3.45 <= elapsed < 4.6
        right = 1.95 <= elapsed < 2.95 or 3.45 <= elapsed < 4.6
        self.stage = "双侧" if left and right else "左侧" if left else "右侧" if right else "扳机"
        return dict(values, left=values["left"] if left else 0, right=values["right"] if right else 0,
                    check_until=self.expires)


def device_message(port):
    if port is None:
        return "DualSense 组件不可用"
    if not port.thread.is_alive():
        return "DualSense 设备线程已退出，请重新打开程序"
    if port.fault:
        return "DualSense 未确认复位。若仍有阻力或震动，请重新连接手柄"
    if port.error and "No device detected" not in port.error:
        return "DualSense 连接失败，请检查 USB 连接和设备占用"
    return ""


class Engine:
    def __init__(self, api, router, source, games, prefs):
        self.api, self.router, self.source = api, router, source
        self.hardware, self.original = router, source
        self.preview = False
        self.check = None
        self.checking = False
        self.games, self.prefs = games, prefs
        self.events = deque(maxlen=12)
        self.times = deque(maxlen=256)
        self.diagnostics = Diagnostics("auto", hs.BUILD)
        self.stream = SignalStream(router.sim.SHIFT_MS)
        self.pedals = api.Pedals(None)
        self.frames = 0
        self.values = {}
        self.profile_key = None
        self.latest = None
        self.rebuild = False
        self.last_tick = None
        self.revision = 0

    def set_preview(self, active, now):
        if self.preview == active:
            return
        from preview import PreviewRouter, Replay
        self.stream.reset(now)
        self.router.park()
        self.check = None
        self.source.close()
        self.preview = active
        if active:
            self.router = PreviewRouter(self.hardware)
            self.source = Replay(self.router, self.original.last_game)
        else:
            self.router, self.source = self.hardware, self.original
            self.source.key = None
        self.times.clear()
        self.frames = 0
        self.diagnostics = Diagnostics("auto", hs.BUILD)
        self.rebuild = True

    def event(self, stamp, kind, origin, power, side):
        self.diagnostics.event(stamp, kind, origin, power, side)
        self.events.append((stamp, kind))

    def command(self, data, now):
        cmd = data.get("cmd")
        if cmd == "check":
            token, op = data.get("name"), data.get("value")
            if op == "end":
                self.check = None
            elif (op == "begin" and self.check is None and isinstance(token, str) and token
                  and data.get("key") == self.profile_key and self.router.pad is not None
                  and not self.preview and not self.prefs.paused and not self.games.running
                  and not self.games.older and not self.source.key):
                self.check = HoldCheck(self.profile_key, self.router.pad, token, now)
            elif op == "keep" and self.check and self.check.token == token:
                self.check.keep(now)
        elif cmd == "preview" and type(data.get("value")) is bool:
            self.set_preview(data["value"], now)
        elif cmd == "refresh":
            self.games.refresh.set()
        elif cmd == "export":
            self.diagnostics.export(now)
        elif cmd == "recalibrate" and self.source.key == "dr2" and self.source.reader:
            self.source.reader.recalibrate()
            self.rebuild = True
        elif self.prefs.apply(data):
            if cmd in ("game", "paused"):
                self.check = None
                self.rebuild = True
        if type(data.get("id")) is int:
            self.revision = data["id"]

    def tick(self, now):
        p, r, src = self.prefs, self.router, self.source
        changed = src.select(p.game, self.games.running, now)
        reset = self.rebuild or changed
        self.rebuild = False
        if self.last_tick is not None and now - self.last_tick >= wt.TRIGGER_TIMEOUT_S:
            # 唤醒或调试暂停后不处理排队的历史 UDP 包。
            if src.key == "dr2":
                src.close()
            reset = True
        if self.check and (now >= self.check.expires or self.games.running or self.games.older
                           or src.key or self.preview or p.paused or reset):
            self.check = None
        self.last_tick = now
        pad = r.connected
        if self.check and pad is not self.check.pad:
            self.check = None
        if self.checking != bool(self.check):
            self.checking = bool(self.check)
            changed = reset = True
        if self.pedals.telemetry is not src.telemetry:
            changed = reset = True
        if changed:
            self.frames = 0
            self.times.clear()
            self.stream.reset(now)
            self.stream = SignalStream(r.sim.SHIFT_MS, packet_dt=getattr(src.telemetry, "PACKET_DT", 0))
            self.diagnostics = Diagnostics("check" if self.check else src.key or "auto", hs.BUILD)
            self.pedals = self.api.Pedals(None, src.telemetry)
        key = src.last_game + ".dualsense"
        profile = p.profiles[key]
        if self.check:
            profile = self.check.profile(profile, now)
        if key != self.profile_key or pad is not r.pad or reset:
            self.events.clear()
            self.profile_key = key
        enabled = bool((src.reader or self.check) and not p.paused and pad and (self.preview or not self.games.older))
        ready = r.bind(pad, self.stream, profile, enabled, now, self.event, reset=reset)
        self.pedals.pad = r.pad
        batch = src.read(now)
        self.times.extend([now] * len(batch))
        while self.times and now - self.times[0] >= 1.:
            self.times.popleft()
        self.frames += len(batch)
        if self.check and ready:
            self.stream.cursor = self.stream.last_rx = now
            sig = dict(pedal=self.pedals.R2 or 0, brake=self.pedals.L2 or 0, rpm_ratio=0.,
                       gear=0, speed_kmh=0., brake_valid=True)
            self.check.effects(self.stream.state, sig, now)
        else:
            sig = self.stream.receive(batch if ready else [], self.pedals, now)
        r2, l2, levels = r.output(self.stream, sig, now, profile)
        sent = bool(r.pad and r.port.last_sent and sig and r.enabled)
        sound = bool(r.bus and r.bus.playing.is_set())
        self.diagnostics.report(now, sig, r2, l2, sent, sound, levels, controller="dualsense" if r.pad else "none")
        self.latest = sig
        self.values = dict(r2=r2[2], l2=l2[2], rtTag=r2[3], ltTag=l2[3], left=levels[0],
                           right=levels[1], sent=sent, sound=sound, ready=ready)

    def snapshot(self, now):
        sig, p, r, src = self.latest or {}, self.prefs, self.router, self.source
        profile = p.profiles[self.profile_key]
        preset = next((k for k, v in PRESETS.items() if profile == v), "custom")
        message = device_message(self.hardware.port)
        if self.games.older and not self.preview:
            message = "旧版反馈进程正在运行，本程序已暂停输出"
        if self.events:
            stamp, kind = self.events[-1]
            recent = kind if sig and now - stamp < .55 else ""
        else:
            recent = ""
        detail = getattr(r.pad, "transport", "") if r.pad else ""
        model = getattr(r.pad, "label", "DualSense") if r.pad else ""
        pedals = self.pedals
        return dict(self.values, version=hs.BUILD, rev=self.revision, model=model,
                    preview=self.preview, older=self.games.older, check=self.check.stage if self.check else "",
                    checkable=bool((r.pad or self.check) and not (self.preview or p.paused or self.games.running
                                                 or self.games.older or src.key)),
                    active="dualsense" if r.pad else "", detail=detail, game=p.game,
                    source=src.key or "", selected=src.last_game, installed=self.games.installed,
                    running=self.games.running, error=(src.error or p.error or message),
                    live=bool(sig) and not self.checking, hz=len(self.times) if sig else 0, frames=self.frames,
                    age=round(1000*(now-self.stream.last_rx)) if sig else -1, event=recent,
                    key=self.profile_key, profile=profile, preset=preset, custom=self.profile_key in p.custom,
                    paused=p.paused, theme=p.theme,
                    speed=round(sig.get("speed_kmh", 0)), gear=sig.get("gear_label", "—"),
                    rpm=round(sig.get("rpm", 0)), revs=round(sig.get("rpm_ratio", 0)*100),
                    wheels=WHEEL_LABELS.get(sig.get("wheel_status"), "—"),
                    throttle=round(sig.get("pedal", pedals.R2 or 0)*100/255),
                    brake=round(sig.get("brake", pedals.L2 or 0)*100/255),
                    lat=round(sig.get("g_lat", 0), 2), lon=round(sig.get("g_lon", 0), 2),
                    slip=round(100*self.stream.state.slip_level) if sig else 0,
                    lock=round(100*self.stream.state.lock_level) if sig else 0)

    def close(self):
        try:
            self.hardware.finish()
        finally:
            self.source.close()
            self.prefs.save()


class Bridge:
    """与原生窗口的匿名管道。读取和写入阻塞均不能拖住遥测或复位。"""
    def __init__(self, stop, root):
        self.stop = stop
        self.root = root
        self.commands = queue.Queue(maxsize=256)
        self.out = deque(maxlen=1)
        self.notify = threading.Event()
        self.notice = ""
        self.busy = False
        self.legacy = {}
        self.saved = queue.SimpleQueue()
        self.writer = threading.Thread(target=self.save, daemon=True)
        self.maintainer = None

    def start(self):
        self.writer.start()
        for worker in (self.receive, self.send):
            threading.Thread(target=worker, daemon=True).start()
        self.maintenance("scan")

    def receive(self):
        clean = False
        try:
            while not self.stop.is_set():
                line = sys.stdin.buffer.readline(4096)
                if not line or len(line) == 4096:
                    break
                try:
                    data = json.loads(line.decode("utf-8-sig"))
                except (ValueError, RecursionError):
                    continue
                if isinstance(data, dict):
                    if data.get("cmd") == "quit":
                        self.commands.put(data)
                        clean = True
                        break
                    self.commands.put(data)
        finally:
            if not clean:
                self.stop.set()

    def send(self):
        try:
            while not self.stop.is_set():
                self.notify.wait(.3)
                self.notify.clear()
                if self.out:
                    record = self.out.pop()
                    print("@RDS " + json.dumps(record, ensure_ascii=True, allow_nan=False,
                                              separators=(",", ":")), flush=True)
        except (BrokenPipeError, OSError, ValueError):
            self.stop.set()

    def save(self):
        # 写盘在辅助线程进行。最后一次保存由退出流程同步等待。
        while True:
            item = self.saved.get()
            if item is None:
                return
            prefs, payload = item
            prefs.store(payload)

    def maintenance(self, action):
        if self.busy:
            return
        self.busy = True
        def execute():
            try:
                import legacy
                self.legacy, self.notice = legacy.perform(action, self.root)
            except Exception:
                self.notice = "旧版设置无法读取，已保留原文件"
            finally:
                self.busy = False
        self.maintainer = threading.Thread(target=execute, daemon=True)
        self.maintainer.start()

    def publish(self, data):
        self.out.append(dict(data, notice=self.notice, legacy=self.legacy, working=self.busy))
        self.notify.set()


def run(api, args):
    stop = threading.Event()
    root = Path.cwd()
    bridge = Bridge(stop, root)
    prefs = Preferences(root / "settings.json")
    library, audio = api.load_outputs()
    sim = api.load_effects(library)
    games = Games(stop)
    source = Source(args.udp_forward, require_game=True)
    router = Router(api, library, sim, audio, args.gain, args.crash_mode, stop)
    engine = Engine(api, router, source, games, prefs)
    start = tick = display = time.monotonic()
    save_at = start + .35 if prefs.dirty else None
    try:
        games.thread.start()
        bridge.start()
        router.start()
        while not stop.is_set():
            now = time.monotonic()
            for _ in range(64):
                try:
                    data = bridge.commands.get_nowait()
                except queue.Empty:
                    break
                cmd = data.get("cmd")
                if cmd == "quit":
                    stop.set()
                    break
                elif cmd == "export":
                    engine.diagnostics.export(now, folder=root, preview=engine.preview,
                        result=lambda message: setattr(bridge, "notice", message))
                elif cmd in ("scan", "migrate", "restore"):
                    bridge.maintenance(cmd)
                elif cmd == "dismiss":
                    bridge.notice = ""
                else:
                    engine.command(data, now)
                if type(data.get("id")) is int:
                    engine.revision = data["id"]
                display = now
                if prefs.dirty:
                    save_at = now + .35
            if save_at is not None and now >= save_at:
                bridge.saved.put((prefs, prefs.pending()))
                save_at = None
            if stop.is_set():
                break
            engine.tick(now)
            if now >= display:
                data = engine.snapshot(now)
                bridge.publish(data)
                display = now + (.048 if data["live"] or data["active"] else .18)
            tick = max(tick+1/60, time.monotonic())
            # CPython 3.12 的 Windows sleep 使用高精度定时器，Event.wait 会被系统节拍取整。
            time.sleep(max(0, tick-time.monotonic()))
    finally:
        stop.set()
        try:
            bridge.saved.put(None)
            if bridge.writer.ident:
                bridge.writer.join()
            engine.close()
        finally:
            if bridge.maintainer:
                bridge.maintainer.join()
    return 0
