"""回环 UDP、设备恢复和共享时序。不会向真实手柄发指令。"""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import select
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import dr2_telemetry as dr
import feedback_stream as fs
import haptics_synth as hs
import mock_patch
import run
import wrc_telemetry as wt


class TestRelay(unittest.TestCase):
    def test_busy_input_port_explains_how_to_share(self):
        with patch.object(run, "load_outputs", return_value=(None, False)), \
                patch.object(dr, "UdpReader", side_effect=OSError(10048, "busy")), \
                patch("builtins.print") as output:
            self.assertEqual(run.live(.05, 1.6, game="dr2"), 2)
        self.assertIn("20777", output.call_args.args[0])
        self.assertIn("SimHub", output.call_args.args[0])

    def test_only_valid_original_datagrams_reach_loopback(self):
        good = mock_patch.build_dr2_frame(1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as target, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            target.bind((dr.UDP_HOST, 0))
            target.settimeout(1.0)
            with dr.UdpReader(target.getsockname()[1]) as source:
                for data in (good[:-1], good + bytes(4), good):
                    game.sendto(data, (dr.UDP_HOST, dr.UDP_PORT))
                    self.assertTrue(select.select([source._socket], [], [], 1)[0])
                    f = source.read()
                    if data != good:
                        self.assertIsNone(f)
                self.assertEqual(f.seq, 3)
                self.assertEqual(target.recvfrom(65535)[0], good)
                self.assertEqual((source.forwarded, source.forward_errors), (1, 0))
                self.assertFalse(select.select([target], [], [], 0)[0])
                source.recalibrate()
                self.assertEqual(source._state.session, 1)
            self.assertIsNone(source._output)
            self.assertIsNone(source.read())

    def test_forward_errors_do_not_break_controller(self):
        reader, relay = Mock(), Mock()
        reader.recvfrom.return_value = (mock_patch.build_dr2_frame(1), (dr.UDP_HOST, 1234))
        relay.sendto.side_effect = BlockingIOError
        with patch.object(dr.socket, "socket", side_effect=[reader, relay]), dr.UdpReader(20778) as src:
            self.assertIsNotNone(src.read())
            self.assertEqual(src.forward_errors, 1)
            self.assertEqual(relay.sendto.call_args.args[1], ("127.0.0.1", 20778))
        relay.close.assert_called_once()
        reader.close.assert_called_once()

    def test_no_relay_or_bad_target(self):
        with dr.UdpReader() as reader:
            self.assertIsNone(reader._output)
        for port in (-1, 80, dr.UDP_PORT, 65536):
            with self.assertRaises(ValueError):
                dr.UdpReader(port)
        for extra in (["--game", "dr2", "--dry-run"], ["--game", "wrc9"], ["--game", "auto"]):
            with patch.object(sys, "argv", ["run.py", "--udp-forward", "20778", *extra]), \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                run.main()
            self.assertEqual(error.exception.code, 2)
        with patch.object(sys, "argv", ["run.py", "--game", "dr2", "--udp-forward", "20778"]), \
                patch.object(run, "live", return_value=0) as live:
            self.assertEqual(run.main(), 0)
            self.assertEqual(live.call_args.kwargs["udp_forward"], 20778)


class TestStream(unittest.TestCase):
    def test_shared_gear_transition_in_middle_packet_and_long_gap(self):
        slot = fs.FrameSlot()
        pipe = fs.SignalStream(140, slot, dr.PACKET_DT)
        s = hs.HapticSynth(peak_sink=lambda *_: None)
        def feed(gears, t):
            samples = [dict(gear=gear, pedal=127, rpm=5000, rpm_ratio=.6, speed_kmh=60)
                       for gear in gears]
            sig = pipe.receive(samples, NS(signals=dict), t)
            for sample, stamp, shifted in slot.drain(t):
                s.update(sample, stamp, shifted=shifted)
            return sig

        feed([2], 0)
        feed([3, 2], .025)
        self.assertEqual((s.n_shifts, pipe.state.shift_count), (1, 1))
        self.assertIsNone(feed([], .6))
        feed([1], .7)
        self.assertEqual((s.n_shifts, pipe.state.shift_count), (1, 1))

    def test_stale_sample_is_not_replayed_on_reconnect(self):
        slot = fs.FrameSlot()
        slot.put({"gear": 3}, 0, True)
        slot.put({"gear": 4}, .49, False)
        self.assertEqual(slot.drain(.5), [({"gear": 4}, .49, False)])
        self.assertEqual(slot.drain(.5), [])

    def test_brake_release_during_a_short_gap(self):
        frame = wt.parse(mock_patch.build_frame(14, 2))
        pad = NS(state=NS(R2=0, L2=255))
        controls = run.Pedals(pad)
        pipe = fs.SignalStream(140)
        sim = run.load_effects()
        sig = pipe.receive([frame], controls, 0)
        self.assertTrue(pipe.state.lock)
        self.assertEqual(run.current_effects(sim, pipe.state, sig, 0)[1][3], "ABS_REL")
        pad.state.L2 = 0
        sig = pipe.receive([], controls, .02)
        self.assertEqual(run.current_effects(sim, pipe.state, sig, .02)[1][3], "BRAKE")
        self.assertIsNone(pipe.receive([], controls, .26))

    def test_feedback_export_is_bounded_and_contains_no_raw_identifiers(self):
        d = fs.Diagnostics("dr2", hs.BUILD)
        sig = dict(session=1, gear=3, speed_kmh=70.23, wheel_status="ready",
                   pedal=123, brake=0, secret="not-to-be-serialized")
        cmd = (1, 2, 3, "BRAKE")
        for i in range(0, 601):
            d.report(i/60, sig, cmd, cmd, True, True)
        d.event(4, "crash", "speed", 1, "center")
        d.event(9, "bump", "suspension", .5, "left")
        out = d.snapshot(10)
        self.assertEqual(len(out["reports"]), 301)
        self.assertEqual(out["events"], [[-1000, "bump", "suspension", .5, "left"]])
        self.assertNotIn("not-to-be-serialized", json.dumps(out))
        with tempfile.TemporaryDirectory() as root, patch.object(fs, "__file__", str(Path(root)/"app.py")), \
                patch("builtins.print"):
            d.export(10)
            self.assertTrue(d._writing.acquire(timeout=2))
            d._writing.release()
            paths = list(Path(root).glob("feedback-*.json"))
            self.assertEqual(len(paths), 1)
            self.assertEqual(json.loads(paths[0].read_text(encoding="utf-8")), out)


class TestReconnect(unittest.TestCase):
    def test_selftest_and_runtime_agree_on_supported_devices(self):
        for name, channels, expected in (("Wireless Controller", 4, True), ("无线控制器", 4, True),
                                         ("DualSense", 2, False), ("普通音箱", 4, False),
                                         ("DualSense", 4, True), ("无线手柄", 6, False)):
            sc = NS(all_speakers=lambda: [NS(name=name, channels=channels)])
            with patch.dict(sys.modules, soundcard=sc, hid=NS(enumerate=lambda **kw: [])):
                self.assertEqual(name in run.probe_devices(), expected)
                self.assertEqual(run.dualsense_endpoint(sc, None, None) is not None, expected)

    def test_hid_report_thread_only_reads_and_usb_writes_use_trigger_bits(self):
        # 原始 writer 在 open_pad 内已绑定，用真实后台线程替身验证调用来源。
        original = Mock()
        fake = NS(writeReport=original, init=Mock(), report_thread=threading.current_thread())
        pad = run.open_pad(NS(pydualsense=lambda: fake))
        pad.writeReport([2, 255, 255])
        original.assert_not_called()
        pad.report_thread = None
        pad.writeReport([2, 255, 255])
        original.assert_called_once_with([2, 12, 0])

    def test_hid_reopens_after_write_failure_and_releases(self):
        first, second = Mock(connected=True), Mock(connected=True)
        attempts = [OSError("unplugged"), first, second]
        stop = threading.Event()
        sent = threading.Event()
        off = (0, 0, 0, "OFF")
        cmd = (1, 0, 4, "THROTTLE")
        def push(sim, pad, r2, l2):
            if pad is first:
                raise OSError("lost device")
            if pad is second and r2 == cmd:
                sent.set()

        link = run.TriggerLink(None, None, off, stop)
        with patch.object(run, "RECONNECT_S", .005), \
                patch.object(run, "open_pad", side_effect=attempts) as op, \
                patch.object(run, "push", side_effect=push) as sender, patch("builtins.print"):
            link.thread.start()
            try:
                until = time.monotonic()+2
                while not sent.is_set() and time.monotonic() < until:
                    link.send(cmd, off)
                    sent.wait(.005)
                self.assertTrue(sent.is_set())
            finally:
                link.finish()
            self.assertFalse(link.thread.is_alive())
            self.assertEqual(op.call_count, 3)
            self.assertEqual(sender.call_args.args[-2:], (off, off))
            first.close.assert_called_once()
            second.close.assert_called_once()

    def test_audio_retries_while_hid_remains_independent(self):
        playing, stop = threading.Event(), threading.Event()
        slot = fs.FrameSlot()
        endpoint = NS(name="DualSense", channels=4)
        slot.put({"gear": 1}, 0, True)
        with patch.dict(sys.modules, soundcard=NS()), patch.object(run, "RECONNECT_S", .005), \
                patch.object(run, "dualsense_endpoint", side_effect=[None, endpoint, endpoint]), \
                patch.object(hs, "run_device", side_effect=[OSError("USB"), 0]) as player, \
                patch("builtins.print"):
            t = threading.Thread(target=run.audio_worker, args=(1.60, stop, playing, slot))
            t.start()
            t.join(timeout=2)
            stop.set()
            self.assertFalse(t.is_alive())
            self.assertEqual(player.call_count, 2)
            self.assertIs(player.call_args.kwargs["endpoint"], endpoint)
        self.assertFalse(playing.is_set())
        self.assertEqual(slot.drain(0), [])
