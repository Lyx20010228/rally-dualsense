"""Loopback exercise. Private mapping and local ephemeral port, no controller I/O."""
import sys,pathlib,os
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]))
from types import SimpleNamespace as NS
from unittest.mock import patch
import mmap,struct,threading,time,socket,json,collections
import studio,run,settings,pad_router as pr,dr2_telemetry as dr,wrc_telemetry as wt,mock_patch

writes=[]
counts=collections.Counter()
def write(l2,r2):
    writes.append((time.monotonic(),l2.mode,l2.force,r2.mode,r2.force))
    counts["sony"]+=1


class Trigger:
    def setMode(self,m):self.mode=m
    def setForce(self,k,f):
        if k==1:self.force=f
class DummySony:
    state=NS(L2=True,L2_value=47,R2=True,R2_value=195,LX=0,LY=0,RX=0,RY=0,cross=False)
    states=[1]
    report_thread=NS(is_alive=lambda:True)
    connected=True
    is_edge=False
    conType=NS(name='USB')
    triggerL,triggerR=Trigger(),Trigger()
    def prepareReport(self):
        return self.triggerL,self.triggerR

    def writeReport(self,arg):
        write(*arg)
    def close(self):self.connected=False

def wait_at(t):time.sleep(max(0,t-time.monotonic()))

mapping=r"Local\RallyDS-Offline-"+str(os.getpid())
win=wt.ShmReader
stop=threading.Event()
ds=DummySony()
games=NS(older=False,running=('wrc7',),installed={})
prefs=settings.Preferences()
sim=run.load_effects()
with mmap.mmap(-1,wt.FRAME_SIZE,tagname=mapping) as buf, \
     patch.object(wt,'ShmReader',side_effect=lambda:win(mapping)), \
     patch.object(dr,"UDP_PORT",0), patch.object(run,'open_pad',return_value=ds):
    router=pr.Router(run,object(),sim,False,1.6,'strong',stop)
    source=studio.Source()
    engine=studio.Engine(run,router,source,games,prefs)
    router.start()
    assert router.port.ready.wait(1)
    switches=[]
    before=None
    try:
        start=time.monotonic()
        for j in range(186):
            wait_at(start+j/60)
            if j==120:games.running=('wrc9',)
            buf[:]=mock_patch.build_frame(6.25+j/60,2*j+2)
            buf[:4]=struct.pack("<I",2*j+2)
            now=time.monotonic()
            engine.tick(now)
            d=engine.snapshot(now)
            if d["live"]:
                assert d["active"]=="dualsense"
                if d["source"]!=before:
                    switches.append([j,d["source"]])
                    before=d["source"]
                counts["live_"+d["source"]]+=1
            if j==118:assert d["source"]=="wrc7" and d["throttle"]==76
            if j==150:assert d["source"]=="wrc9"
        assert [g for j,g in switches]==["wrc7","wrc9"]
        assert any(rm==sim.MODE_VIBRATE and rf>0 for _,_,_,rm,rf in writes)
        games.running=('dr2',)
        engine.tick(time.monotonic())
        assert source.key=='dr2'
        switches.append([186,source.key])
        address=source.reader._socket.getsockname()
        stop_at=[]
        def send():
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as udp:
                base=time.monotonic()
                for i in range(638):
                    at=i*dr.PACKET_DT
                    wait_at(base+at)
                    udp.sendto(mock_patch.build_dr2_frame(at),address)
                stop_at.append(time.monotonic())
        worker=threading.Thread(target=send)
        worker.start()
        start=time.monotonic()
        coverage=set()
        for j in range(514):
            wait_at(start+j/60)
            now=time.monotonic()
            engine.tick(now)
            snap=engine.snapshot(now)
            if snap["live"]:
                coverage.update((snap['rtTag'],snap['ltTag']))
                counts['dr2_ticks']+=1
            if snap['event']:counts[snap['event']]+=1
        worker.join()
        assert not snap['live'] and not snap['sent'] and snap['frames']==638,snap
        assert set(('SLIP','SHIFT','ABS','ABS_REL')).issubset(coverage),coverage
        reset_ms=round(1000*(next(t for t,lm,lf,rm,rf in writes if t>=stop_at[0]
                                   and lm==rm==sim.TriggerModes.Off)-stop_at[0]))
        assert 180<=reset_ms<=355,reset_ms
        assert all(lm==rm==sim.TriggerModes.Off and not lf and not rf
                   for _,lm,lf,rm,rf in writes[-3:])
        pulses=sum(rm==sim.MODE_VIBRATE and rf>0 for _,_,_,rm,rf in writes)
        assert pulses>0 and all(0<=rf<=255 and 0<=lf<=80 for _,_,lf,_,rf in writes)
        print(json.dumps(dict(switch=switches,counts=counts,pulses=pulses,udp=snap["frames"],
                              tags=sorted(coverage),release_ms=reset_ms,forces=[writes[-1][2],writes[-1][4]])))
    finally:
        engine.close()
