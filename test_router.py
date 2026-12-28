"""Desktop DualSense adapter tests. No device, Steam or user profile is modified."""
from contextlib import redirect_stdout
import io
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import mock_patch
import pad_router as pr
import run
import settings
import studio
import wrc_telemetry as wt


class FakePad:
    def __init__(self, records):
        self.label = "DualSense"
        self.transport = "USB"
        self.state = NS(L2=160, R2=240)
        self.records = records
        self.gate = None
        self.started = threading.Event()
        self.stopped = threading.Event()
        self.closed = False
        self.fail = False

    def poll(self):
        if self.fail:
            raise OSError("unplugged")

    def send(self,r2,l2):
        self.records.append(("on",r2,l2))
        self.started.set()

    def release(self):
        if self.gate:
            self.gate.wait(.7)
        self.records.append(("reset",))
        self.stopped.set()

    def close(self):
        self.closed = True


class StreamSource:
    def __init__(self):
        self.key = self.last_game = "wrc7"
        self.telemetry = wt
        self.reader = self
        self.error = ""
        self.seq = 0
        self.mute = False

    def select(self,mode,running,now):
        return False

    def read(self,now):
        self.seq+=2
        return [] if self.mute else [wt.parse(mock_patch.build_frame(7+self.seq*.0001,self.seq))]

    def close(self):
        pass


class TestRouter(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.stop=threading.Event()
        self.events=[]
        self.ds=FakePad(self.events)
        self.current=self.ds
        self.port=pr.Link(self.stop,lambda:self.current,retry=.03)
        self.prefs=settings.Preferences()
        self.source=StreamSource()
        self.games=NS(older=False,running=("wrc7",),installed={})
        self.r=pr.Router(run,None,run.load_effects(),False,1.6,"strong",self.stop,port=self.port)
        self.engine=studio.Engine(run,self.r,self.source,self.games,self.prefs)
        self.r.start()
        self.addCleanup(self.engine.close)
        self.assertTrue(self.port.ready.wait(1))

    def tick(self):
        now=time.monotonic()
        self.engine.tick(now)
        return self.engine.snapshot(now)

    def spin(self,until,timeout=.75):
        start=time.monotonic()
        while not until():
            self.tick()
            time.sleep(.005)
            if time.monotonic()-start>timeout:
                self.fail("no transition")

    def test_standby_does_not_write_including_shutdown(self):
        self.source.mute=True
        for _ in range(5):
            self.tick()
        self.engine.close()
        self.assertEqual(self.events,[])
        self.assertTrue(self.ds.closed)

    def test_after_reconnect_old_sample_cannot_reach_new_hardware(self):
        self.spin(self.ds.started.is_set)
        self.source.mute=True
        self.current=FakePad(self.events)
        self.ds.fail=True
        self.spin(lambda:self.r.pad is self.current)
        self.assertTrue(self.ds.stopped.is_set() and self.ds.closed)
        self.assertFalse(self.current.started.is_set())
        self.port.send(self.ds,(),(),time.monotonic())
        self.assertFalse(self.current.started.wait(.04))
        self.source.mute=False
        self.spin(self.current.started.is_set)
        self.assertTrue(self.tick()["sent"])
        self.assertEqual(self.tick()["key"],"wrc7.dualsense")

    def test_slow_release_does_not_replay_pending_command(self):
        self.spin(self.ds.started.is_set)
        self.ds.gate=threading.Event()
        self.engine.command(dict(cmd="paused",value=True),time.monotonic())
        self.tick()
        self.assertTrue(self.port.parking.is_set())
        self.engine.command(dict(cmd="paused",value=False),time.monotonic())
        for _ in range(5):
            self.assertFalse(self.tick()["sent"])
            time.sleep(.006)
        self.ds.gate.set()
        self.spin(self.ds.stopped.is_set)
        self.spin(lambda:self.events[-1][0]=="on")
        self.assertEqual(sum(x[0]=="reset" for x in self.events),1)

    def test_expired_deadline_releases_during_engine_stall(self):
        self.spin(self.ds.started.is_set)
        self.assertTrue(self.ds.stopped.wait(.7))
        self.assertFalse(self.port.last_sent)

    def test_no_output_during_pause_or_old_backend(self):
        self.spin(self.ds.started.is_set)
        self.games.older=True
        self.spin(self.ds.stopped.is_set)
        n=len(self.events)
        self.assertTrue(self.tick()["live"])
        self.assertFalse(self.tick()["sent"])
        self.assertIn("旧版",self.tick()["error"])
        self.games.older=False
        self.prefs.paused=True
        self.assertFalse(self.tick()["sent"])
        self.assertEqual(n,len(self.events))

    def test_dualsense_trigger_zero_presets_independent(self):
        self.spin(self.ds.started.is_set)
        for name,other in (("rt","l2"),("lt","r2")):
            self.prefs.apply(dict(cmd="preset",key="wrc7.dualsense",value="normal"))
            self.engine.command(dict(cmd="tune",key="wrc7.dualsense",name=name,value=0),time.monotonic())
            data=self.tick()
            self.assertEqual(data[name+"Tag"],"OFF")
            self.assertGreater(data[other],0)

    def test_repeated_preview_and_game_changes_do_not_write(self):
        self.engine.command(dict(cmd="preview",value=True),time.monotonic())
        for game in ("wrc7","dr2","wrc9","wrc7"):
            self.engine.command(dict(cmd="game",value=game),time.monotonic())
            snap=self.tick()
            self.assertTrue(snap["preview"] and snap["live"])
            self.assertEqual(snap["key"],game+".dualsense")
            self.assertFalse(snap["sent"])
            self.assertEqual(self.events,[])
        self.engine.command(dict(cmd="preview",value=False),time.monotonic())
        self.spin(self.ds.started.is_set)
        self.assertFalse(self.tick()["preview"])

    def test_diagnostics_columns_consistent_and_no_identity(self):
        self.spin(self.ds.started.is_set)
        self.tick()
        info=self.engine.diagnostics.snapshot(time.monotonic())
        self.assertEqual(info["report_fields"][-3:],["left_pct","right_pct","controller"])
        self.assertTrue(info["reports"])
        self.assertTrue(all(len(x)==16 and x[-1]=="dualsense" for x in info["reports"]))

    def test_usb_audio_thread_not_started_for_bluetooth(self):
        self.ds.transport="BT"
        self.r.audio_ready=True
        self.spin(self.ds.started.is_set)
        self.assertIsNone(self.r.bus)
        self.assertEqual(self.tick()["detail"],"BT")

    def test_default_curve_equals_original_and_split_scale(self):
        sim=run.load_effects()
        sim.TRIGGER_FORCE_SCALE=.7
        state=wt.TelemetryState()
        for v in range(256):
            sig=dict(pedal=v,brake=v,rpm_ratio=.75)
            self.assertEqual(run.current_effects(sim,state,sig,1), (
                sim.effect_for_r2(state,v,.75,1,scale=.70),
                sim.effect_for_l2(state,v,1,scale=.70)))
        self.assertEqual(sim.effect_for_l2(state,255,1,scale=.50)[2],40)


class TestSony(unittest.TestCase):
    def test_usb_writes_both_triggers_and_releases(self):
        raw=NS(state=NS(L2_value=90),report_thread=Mock(),is_edge=True,connected=True,conType=NS(name="USB"))
        api=NS(open_pad=lambda _:raw,push=Mock(),close_pad=Mock())
        d=pr.Sony(api,None,run.load_effects())
        self.assertEqual(d.state.L2_value,90)
        raw.state=NS(L2_value=150)
        self.assertEqual(d.state.L2_value,150)
        self.assertEqual(d.label,"DualSense Edge")
        d.poll()
        d.send("one","two")
        d.release()
        self.assertEqual(api.push.call_count,4)
        self.assertEqual(api.push.call_args.args[2:],(d.off,d.off))
        raw.connected=False
        with self.assertRaises(OSError):d.poll()
        d.close()
        api.close_pad.assert_called_once_with(raw)

    def test_audio_balance_and_safe_limit(self):
        p=dict(settings.PRESETS["normal"])
        bus=pr.AudioBus(p,None)
        expected=[.11,-.3]*50
        self.assertEqual(bus.levels(expected[:]),expected)
        p.update(left=0,right=150)
        block=bus.levels([.5,-.8]*50)
        self.assertEqual(block,[0.,-1.]*50)
        self.assertEqual(bus.meters,(0,100))

    def test_check_reference_stops_on_its_own_clock(self):
        p=dict(settings.PRESETS["normal"],check_until=time.monotonic()+1,right=0)
        bus=pr.AudioBus(p,None)
        signal=bus.levels([0.]*100)
        self.assertGreater(max(signal[::2]),.16)
        self.assertFalse(any(signal[1::2]))
        p["check_until"]=time.monotonic()-1
        self.assertFalse(any(bus.levels([.2]*100)))


class TestHoldCheck(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.stop=threading.Event()
        self.events=[]
        self.ds=FakePad(self.events)
        port=pr.Link(self.stop,lambda:self.ds,once=True)
        self.r=pr.Router(run,None,run.load_effects(),False,1.6,"strong",self.stop,port=port)
        self.games=NS(older=False,running=(),installed={})
        self.p=settings.Preferences()
        self.engine=studio.Engine(run,self.r,studio.Source(),self.games,self.p)
        self.r.start()
        self.addCleanup(self.engine.close)
        self.assertTrue(port.ready.wait(1))
        self.tick()

    def tick(self,op=None,token="one"):
        now=time.monotonic()
        if op:
            self.engine.command(dict(cmd="check",value=op,name=token,key="wrc7.dualsense"),now)
        self.engine.tick(now)
        return self.engine.snapshot(now)

    def begin(self):
        self.tick("begin")
        for _ in range(12):
            if self.ds.started.wait(.005):
                return
            self.tick("keep")
        self.fail("check did not start")

    def test_test_is_opt_in_and_release_is_immediate(self):
        self.tick("keep")
        self.assertEqual(self.events,[])
        self.begin()
        data=self.tick("keep")
        self.assertFalse(data["live"])
        self.assertGreater(data["r2"],0)
        self.assertEqual(data["check"],"扳机")
        self.assertEqual(self.tick("end")["check"],"")
        self.assertTrue(self.ds.stopped.wait(.17))
        self.assertEqual(self.events[-1],("reset",))

    def test_hold_events_require_physical_input(self):
        check=studio.HoldCheck("wrc7.dualsense",self.ds,"hold",0)
        sim=run.load_effects()
        s=wt.TelemetryState(shift_ms=sim.SHIFT_MS)
        for pedal in (0,235):
            sig=dict(pedal=pedal,brake=pedal)
            check.effects(s,sig,1.51)
            r2=sim.effect_for_r2(s,pedal,0.,1.51)
            self.assertEqual(r2[3],"SHIFT" if pedal else "THROTTLE")
            if pedal:
                self.assertEqual(r2[0],sim.MODE_VIBRATE)
                self.assertGreater(r2[2],0)
            check.effects(s,sig,3.04)
            tags={sim.effect_for_l2(s,pedal,3+i/60)[3] for i in range(20)}
            self.assertEqual(tags,{"ABS","ABS_REL"} if pedal else {"BRAKE"})
            check.effects(s,sig,4.0)
            self.assertFalse(s.lock)

    def test_lost_heartbeat_does_not_restart(self):
        self.begin()
        self.assertTrue(self.ds.stopped.wait(.4))
        d=self.tick("keep")
        self.assertEqual(d["check"],"")
        self.assertEqual(d["r2"],0)
        self.assertFalse(d["sent"])

    def test_cap_and_cues(self):
        c=studio.HoldCheck("wrc7.dualsense",self.ds,"x",0)
        p=settings.PRESETS["normal"]
        for n in range(55):
            c.keep(n/10)
        self.assertEqual(c.expires,5)
        for instant,pattern in ((.1,(0,0)),(.6,(100,0)),(1.6,(0,0)),
                                (2.3,(0,100)),(3.7,(100,100)),(4.9,(0,0))):
            v=c.profile(p,instant)
            self.assertEqual((v["left"],v["right"]),pattern)

    def test_ignored_while_in_preview_paused_or_other_game_active(self):
        self.p.paused=True
        self.tick("begin")
        self.p.paused=False
        self.games.running=("dr2",)
        self.p.game="wrc7"
        self.tick("begin")
        self.games.running=()
        self.engine.set_preview(True,time.monotonic())
        self.tick("begin")
        self.assertEqual(self.events,[])
        self.assertIsNone(self.engine.check)

    def test_other_process_or_mismatched_keep_cannot_extend(self):
        self.begin()
        deadline=self.engine.check.expires
        self.tick("keep","stale-token")
        self.assertEqual(self.engine.check.expires,deadline)
        self.games.older=True
        self.assertFalse(self.tick("keep")["check"])
        self.assertTrue(self.ds.stopped.wait(.2))


if __name__=="__main__":
    unittest.main()
