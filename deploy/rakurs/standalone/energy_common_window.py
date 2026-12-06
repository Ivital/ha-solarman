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
SIGNED_LOAD_DIAGNOSTIC_METHOD="diagnostic_signed_branch_load_nonnegative_net_bracket_v1"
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
        i=bisect_right(self.times,left)-1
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
        aa=(self.last_value if self.last_time==left else
            a+delta*seconds(left-t)/dt)
        bb=a+delta*seconds(right-t)/dt
        self.last_time=right
        self.last_value=bb
        return aa,bb


def nonnegative_load_fraction(pairs):
    """Fraction of a linear segment with nonnegative combined load.

    Retain only physically plausible net-load time under the diagnostic
    hypothesis. Clip all eight channels at the same zero crossing. This
    does not establish the physical meaning of an individual branch.
    """
    a,b=pairs[1,"load"]
    c,d=pairs[2,"load"]
    left,right=a+c,b+d
    if left>=0 and right>=0:
        return D(0),D(1)
    if left<=0 and right<=0:
        return D(0),D(0)
    crossing=-left/(right-left)
    return (crossing,D(1)) if left<0 else (D(0),crossing)


def estimate_window(streams,lo,hi,*,signed_load_diagnostic=False):
    if hi<=lo:
        raise ValueError("Invalid interval")
    points={k:streams.get(k,[]) for k in KEYS}
    times={k:[p[0] for p in v] for k,v in points.items()}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered samples")
    knots=sorted({lo,hi}|{t for ts in times.values() for t in ts if lo<t<hi})
    covered=D(0)
    n=0
    branch={k:[D(0),D(0)] for k in KEYS}
    net={ch:[D(0),D(0)] for ch in CHANNELS}
    cursors={k:_SegmentCursor(points[k],times[k],k[1]=="pv" or
                              (k[1]=="load" and not signed_load_diagnostic))
             for k in KEYS}
    negative_net_excluded=D(0)
    signed_branch_covered=D(0)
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
        if signed_load_diagnostic:
            start,end=nonnegative_load_fraction(pairs)
            fraction=end-start
            negative_net_excluded+=duration*(1-fraction)
            if fraction<=0:
                continue
            if fraction!=1:
                pairs={k:(a+(b-a)*start,a+(b-a)*end)
                       for k,(a,b) in pairs.items()}
                duration*=fraction
                # Preserve the analytic zero at a crossing despite Decimal
                # rounding of interpolated branch values.
                a,b=pairs[1,"load"]
                c,d=pairs[2,"load"]
                pairs[2,"load"]=(-a if start>0 else c,
                                 -b if end<1 else d)
            if min(*pairs[1,"load"],*pairs[2,"load"])<0:
                signed_branch_covered+=duration
        covered+=duration
        n+=1
        for k,(a,b) in pairs.items():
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
    if signed_load_diagnostic:
        result.update(method=SIGNED_LOAD_DIAGNOSTIC_METHOD,diagnostic_only=True,
                      negative_net_excluded_seconds=negative_net_excluded,
                      signed_branch_endpoint_covered_seconds=signed_branch_covered)
    if not n:
        return result
    def directional(v):
        return {"positive_kwh":v[0],"negative_kwh":v[1]}
    result["branches"]={str(did):{ch:directional(branch[did,ch]) for ch in CHANNELS}
                        for did in (1,2)}
    result["net"]={ch:directional(net[ch]) for ch in CHANNELS}
    result["directional_cancellation"]={}
    for ch in (("battery","grid","load") if signed_load_diagnostic else ("battery","grid")):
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


def common_report(streams,lo,hi,*,include_hours=True,signed_load_diagnostic=False):
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded common window")
    options={"signed_load_diagnostic":True} if signed_load_diagnostic else {}
    result=estimate_window(streams,lo,hi,**options)
    result["method"]=SIGNED_LOAD_DIAGNOSTIC_METHOD if signed_load_diagnostic else COVERAGE_METHOD
    result["grid_source"]="native_grid_report"
    result["physical_efficiency_verified"]=False
    if include_hours:
        hours=[]
        t=lo
        while t<hi:
            end=min(t+timedelta(hours=1),hi)
            hours.append(estimate_window(streams,t,end,**options))
            t=end
        result["hours"]=hours
    return result
