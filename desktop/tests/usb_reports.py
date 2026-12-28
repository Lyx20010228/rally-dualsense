"""Route real USB HID reports into memory. No physical access."""
from pathlib import Path
from types import SimpleNamespace as NS
import sys,json
root=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root))
import pydualsense as ds
import run,wrc_telemetry as wt,pad_router
sim=run.load_effects(ds)
messages=[]
class Capture(ds.pydualsense):
    def init(self):
        self.state=ds.DSState()
        self.light,self.audio=ds.DSLight(),ds.DSAudio()
        self.triggerR,self.triggerL=ds.DSTrigger(),ds.DSTrigger()
        self.device=NS(read=lambda n:[0]*64)
        self.conType=self.determineConnectionType()
        self.is_edge=False
        self.connected=True
        self.report_thread=NS(is_alive=lambda:True)
    def writeReport(self,out):
        messages.append(bytes(out))
pad=pad_router.Sony(run,NS(pydualsense=Capture),sim)
state=wt.TelemetryState(sim.SHIFT_MS)
def drive(t,pedal=255,brake=255,rev=.7):
    r=sim.effect_for_r2(state,pedal,rev,t,scale=.7)
    l=sim.effect_for_l2(state,brake,t,scale=.7)
    pad.send(r,l)
    data=messages[-1]
    assert len(data)==64 and data[0:3]==b'\x02\x0c\x00'
    assert tuple(data[11:14])==(r[0].value,r[1],r[2])
    assert tuple(data[22:25])==(l[0].value,l[1],l[2])
    return r,l
assert [x[2] for x in drive(1)]==[5,56]
state.shift_until=2.14
assert drive(2)[0][3]=='SHIFT'
assert tuple(messages[-1][11:14])==(6,10,178)
shift=list(messages[-1][11:14])
assert drive(3,rev=.99)[0][3]=='REDLINE'
redline=list(messages[-1][11:14])
assert redline==[6,30,8]
state.lock=True
state.lock_weight=1
state.lock_since=4
abs_values=set()
for i in range(60):
    r,l=drive(4+i/60)
    abs_values.add(messages[-1][24])
    assert messages[-1][11]==1
assert abs_values=={16,56},abs_values
pad.release()
assert all(not any(q[11:32]) for q in messages[-3:])
print(json.dumps(dict(outputs=len(messages),shift=shift,redline=redline,abs_bytes=sorted(abs_values),released=True,io='memory only')))
