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


def estimate_window(streams,lo,hi,*,site_grid=None):
    """Legacy eight-stream estimate or explicitly selected GEN-inclusive boundary.

    A missing master GEN/CT stream excludes its time instead of assuming zero.
    Native and external-CT scenarios are never substituted for each other.
    """
    if site_grid not in (None,"native_branch_sum","master_external_ct"):
        raise ValueError("Unknown grid boundary")
    groups={ch:((1,ch),(2,ch)) for ch in CHANNELS}
    if site_grid is not None:
        groups["generator"]=((1,"generator"),)
        if site_grid=="master_external_ct":
            groups["grid"]=((1,"external_ct"),)
    keys=tuple(k for group in groups.values() for k in group)
    # Keep legacy iteration order and rounding behavior.
    if site_grid is None:
        keys=KEYS
    if hi<=lo:
        raise ValueError("Invalid interval")
    points={k:streams.get(k,[]) for k in keys}
    times={k:[p[0] for p in v] for k,v in points.items()}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered samples")
    knots=sorted({lo,hi}|{t for ts in times.values() for t in ts if lo<t<hi})
    covered=D(0)
    n=0
    branch={k:[D(0),D(0)] for k in keys}
    net={ch:[D(0),D(0)] for ch in groups}
    cursors={k:_SegmentCursor(points[k],times[k],k[1] in ("pv","load"))
             for k in keys}
    for left,right in zip(knots,knots[1:]):
        pairs={}
        for k in keys:
            pair=cursors[k].pair(left,right)
            if pair is None:
                break
            pairs[k]=pair
        if len(pairs)!=len(keys):
            continue
        duration=seconds(right-left)
        covered+=duration
        n+=1
        for k,(a,b) in pairs.items():
            pos,neg=signed_area(a,b,duration)
            branch[k][0]+=pos
            branch[k][1]+=neg
        for ch,group in groups.items():
            a,b=pairs[group[0]]
            for k in group[1:]:
                c,d=pairs[k]
                a,b=a+c,b+d
            pos,neg=signed_area(a,b,duration)
            net[ch][0]+=pos
            net[ch][1]+=neg
    expected=seconds(hi-lo)
    result={"first":lo,"last":hi,"covered_seconds":covered,
            "excluded_seconds":expected-covered,"coverage_pct":covered*100/expected,
            "segments":n,"aggregation_verified":False,"physical_loss_verified":False,
            "state":"estimated" if n else "unavailable",
            "branches":None,"net":None,"directional_cancellation":None,
            "balance_residual_kwh":None}
    if site_grid is not None:
        result.update(method="common_covered_gen_inclusive_v1",
                      balance_scope="five_channel_site_hypothesis",
                      generator_source="master_only",generator_included=True,
                      grid_source=site_grid,sign_verified=False,
                      incoming_kwh=None,outgoing_kwh=None,
                      physical_efficiency_verified=False)
    if not n:
        return result
    def directional(v):
        return {"positive_kwh":v[0],"negative_kwh":v[1]}
    result["branches"]={str(did):{ch:directional(v) for (slot,ch),v in branch.items() if slot==did}
                        for did in (1,2)}
    result["net"]={ch:directional(net[ch]) for ch in groups}
    result["directional_cancellation"]={}
    for ch in ("battery","grid"):
        gross_pos=sum((branch[k][0] for k in groups[ch]),D(0))
        gross_neg=sum((branch[k][1] for k in groups[ch]),D(0))
        result["directional_cancellation"][ch]={
            "gross_positive_kwh":gross_pos,"gross_negative_kwh":gross_neg,
            "cancelled_positive_kwh":max(D(0),gross_pos-net[ch][0]),
            "cancelled_negative_kwh":max(D(0),gross_neg-net[ch][1])}
    if site_grid is None:
        # Preserve existing rollup v1 semantics. No GEN claim in this path.
        result["balance_residual_kwh"]=(net["pv"][0]+net["battery"][0]-net["battery"][1]
            +net["grid"][0]-net["grid"][1]-net["load"][0])
    else:
        from .paired_snapshot import balance_flows
        f=balance_flows(pv=net["pv"][0],load=net["load"][0],
                        battery_discharge=net["battery"][0],battery_charge=net["battery"][1],
                        grid_import=net["grid"][0],grid_export=net["grid"][1],
                        generator_input=net["generator"][0],generator_reverse=net["generator"][1])
        result.update(incoming_kwh=f["incoming"],outgoing_kwh=f["outgoing"],
                      balance_residual_kwh=f["residual"])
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


def site_report(streams,lo,hi,*,include_hours=True):
    """Separate time coverage for each uncommissioned site boundary."""
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded site window")
    scenarios={}
    for grid in ("native_branch_sum","master_external_ct"):
        result=estimate_window(streams,lo,hi,site_grid=grid)
        if include_hours:
            result["hours"]=[]
            t=lo
            while t<hi:
                end=min(t+timedelta(hours=1),hi)
                result["hours"].append(estimate_window(streams,t,end,site_grid=grid))
                t=end
        scenarios[grid]=result
    return {"method":"common_covered_gen_inclusive_v1","first":lo,"last":hi,
            "generator_source":"master_only","aggregation_verified":False,
            "physical_loss_verified":False,"sign_verified":False,"scenarios":scenarios}
