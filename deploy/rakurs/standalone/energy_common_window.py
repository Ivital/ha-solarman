"""Estimate energy on the exact intersection of eight branch power streams.

No gap filling, counter summation, physical loss or efficiency certification.
Net directional energy is computed AFTER adding signed instantaneous branch
power, not by subtracting already integrated directional magnitudes.
"""
from bisect import bisect_right
from datetime import timedelta
from decimal import Decimal as D

from .energy_integral_audit import seconds, signed_area, MAX_POWER_GAP

COVERAGE_METHOD="common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2"
CHANNELS=("pv","load","battery","grid")
KEYS=tuple((did,ch) for did in (1,2) for ch in CHANNELS)


class _SegmentCursor:
    """Cache only the current original segment and its last interpolated endpoint.

    The same Decimal operations and order as the reference algorithm are used.
    No extrapolation or reuse across a changed source segment is allowed.
    """
    def __init__(self,points,times,nonnegative):
        self.points=points
        self.times=times
        self.nonnegative=nonnegative
        self.index=-2
        self.segment=None
        self.last_time=None
        self.last_value=None

    def pair(self,left,right):
        # The cursor only moves forward during a sorted knot walk.
        i=self.index
        if i<0 or i>=len(self.times) or left<self.times[i]:
            i=bisect_right(self.times,left)-1
        else:
            while i+1<len(self.times) and self.times[i+1]<=left:
                i+=1
        if i!=self.index:
            self.index=i
            self.segment=None
            self.last_time=None
            self.last_value=None
            if 0<=i<len(self.times)-1:
                t,a=self.points[i]
                u,b=self.points[i+1]
                dt=seconds(u-t)
                if (dt<=MAX_POWER_GAP and a.is_finite() and b.is_finite()
                        and (not self.nonnegative or min(a,b)>=0)):
                    self.segment=(t,u,a,b-a,dt)
        if self.segment is None:
            return None
        t,u,a,delta,dt=self.segment
        if right>u:
            return None
        if not delta:
            self.last_time=right
            self.last_value=a
            return a,a
        aa=(self.last_value if self.last_time==left else
            a+delta*seconds(left-t)/dt)
        bb=a+delta*seconds(right-t)/dt
        self.last_time=right
        self.last_value=bb
        return aa,bb


def estimate_window(streams,lo,hi,*,branch_channels=CHANNELS):
    if hi<=lo:
        raise ValueError("Invalid interval")
    points={k:streams.get(k,[]) for k in KEYS}
    times={k:[p[0] for p in v] for k,v in points.items()}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered samples")
    knots=sorted({lo,hi}|{t for ts in times.values() for t in ts if lo<t<hi})
    covered=D(0)
    n=0
    branch_keys=tuple(k for k in KEYS if k[1] in branch_channels)
    branch={k:[D(0),D(0)] for k in branch_keys}
    net={ch:[D(0),D(0)] for ch in CHANNELS}
    cursors={k:_SegmentCursor(points[k],times[k],k[1] in ("pv","load"))
             for k in KEYS}
    for left,right in zip(knots,knots[1:]):
        pairs={}
        for k in KEYS:
            pair=cursors[k].pair(left,right)
            if pair is None:
                break
            pairs[k]=pair
        if len(pairs)!=len(KEYS):
            continue
        duration=seconds(right-left)
        covered+=duration
        n+=1
        for k in branch_keys:
            a,b=pairs[k]
            pos,neg=signed_area(a,b,duration)
            branch[k][0]+=pos
            branch[k][1]+=neg
        for ch in CHANNELS:
            a,b=pairs[1,ch]
            c,d=pairs[2,ch]
            pos,neg=signed_area(a+c,b+d,duration)
            net[ch][0]+=pos
            net[ch][1]+=neg
    expected=seconds(hi-lo)
    result={"first":lo,"last":hi,"covered_seconds":covered,
            "excluded_seconds":expected-covered,"coverage_pct":covered*100/expected,
            "segments":n,"aggregation_verified":False,"physical_loss_verified":False,
            "state":"estimated" if n else "unavailable",
            "branches":None,"net":None,"directional_cancellation":None,
            "balance_residual_kwh":None}
    if not n:
        return result
    def directional(v):
        return {"positive_kwh":v[0],"negative_kwh":v[1]}
    result["branches"]={str(did):{ch:directional(branch[did,ch]) for ch in branch_channels}
                        for did in (1,2)}
    result["net"]={ch:directional(net[ch]) for ch in CHANNELS}
    result["directional_cancellation"]={}
    for ch in ("battery","grid"):
        if ch not in branch_channels:
            continue
        gross_pos=branch[1,ch][0]+branch[2,ch][0]
        gross_neg=branch[1,ch][1]+branch[2,ch][1]
        result["directional_cancellation"][ch]={
            "gross_positive_kwh":gross_pos,"gross_negative_kwh":gross_neg,
            "cancelled_positive_kwh":max(D(0),gross_pos-net[ch][0]),
            "cancelled_negative_kwh":max(D(0),gross_neg-net[ch][1])}
    # Existing V90/V96 sign hypothesis only. This is NOT conversion loss.
    result["balance_residual_kwh"]=(net["pv"][0]+net["battery"][0]-net["battery"][1]
        +net["grid"][0]-net["grid"][1]-net["load"][0])
    return result


def common_report(streams,lo,hi,*,include_hours=True):
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded common window")
    result=estimate_window(streams,lo,hi)
    result["method"]=COVERAGE_METHOD
    result["grid_source"]="native_grid_report"
    result["physical_efficiency_verified"]=False
    if include_hours:
        hours=[]
        t=lo
        while t<hi:
            end=min(t+timedelta(hours=1),hi)
            hours.append(estimate_window(streams,t,end))
            t=end
        result["hours"]=hours
    return result
