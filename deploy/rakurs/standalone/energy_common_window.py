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


def estimate_window(streams,lo,hi,*,site_grid=None,include_extrema=False,net_only=False):
    """Legacy eight-stream estimate or explicitly selected GEN-inclusive boundary.

    A missing master GEN/CT stream excludes its time instead of assuming zero.
    Native and external-CT scenarios are never substituted for each other.
    """
    if net_only and site_grid is None:
        raise ValueError("Net-only calculation is restricted to site V2")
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
    extrema={ch:[None,None] for ch in groups} if include_extrema else None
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
        # Site V2 publishes net channels only. Preserve every common knot,
        # interpolation, Decimal operation and direction split of the net.
        if not net_only:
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
            if include_extrema:
                low,high=extrema[ch]
                extrema[ch]=[min(a,b) if low is None else min(low,a,b),max(a,b) if high is None else max(high,a,b)]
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
    if include_extrema:
        result["covered_extrema_kw"]={ch:{"minimum":v[0],"maximum":v[1]} for ch,v in extrema.items()}
    if not n:
        return result
    def directional(v):
        return {"positive_kwh":v[0],"negative_kwh":v[1]}
    result["net"]={ch:directional(net[ch]) for ch in groups}
    if not net_only:
        result["branches"]={str(did):{ch:directional(v) for (slot,ch),v in branch.items() if slot==did}
                            for did in (1,2)}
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


def battery_net_report(streams,lo,hi,capacity=None):
    """Two battery power streams only. Positive discharge, negative charge.

    Split the signed sum at zero; opposite branch flows cancel before
    integrating. Active durations describe the linear estimate, not BMS
    switching times. No PV/GEN/grid dependency and no inferred SOH.
    """
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Expected bounded battery window")
    if capacity is not None:
        capacity=D(str(capacity))
        if not capacity.is_finite() or capacity<=0:
            raise ValueError("Invalid scenario capacity")
    keys=((1,"battery"),(2,"battery"))
    points={k:streams.get(k,[]) for k in keys}
    times={k:[p[0] for p in v] for k,v in points.items()}
    if any(any(b<=a for a,b in zip(ts,ts[1:])) for ts in times.values()):
        raise ValueError("Duplicate or unordered battery samples")
    knots=sorted({lo,hi}|{t for ts in times.values() for t in ts if lo<t<hi})
    cursors={k:_SegmentCursor(points[k],times[k],False) for k in keys}
    covered=charge=discharge=gross_charge=gross_discharge=D(0)
    durations={"charge":D(0),"discharge":D(0),"idle":D(0)}
    minimum=maximum=None
    segments=0
    for left,right in zip(knots,knots[1:]):
        pairs=[cursors[k].pair(left,right) for k in keys]
        if any(p is None for p in pairs):
            continue
        dt=seconds(right-left)
        a=pairs[0][0]+pairs[1][0]
        b=pairs[0][1]+pairs[1][1]
        pos,neg=signed_area(a,b,dt)
        discharge+=pos;charge+=neg
        for x,y in pairs:
            p,n=signed_area(x,y,dt)
            gross_discharge+=p;gross_charge+=n
        if a==b==0:
            durations["idle"]+=dt
        elif min(a,b)>=0:
            durations["discharge"]+=dt
        elif max(a,b)<=0:
            durations["charge"]+=dt
        else:
            first=dt*abs(a)/(abs(a)+abs(b))
            durations["discharge" if a>0 else "charge"]+=first
            durations["charge" if a>0 else "discharge"]+=dt-first
        minimum=min(a,b) if minimum is None else min(minimum,a,b)
        maximum=max(a,b) if maximum is None else max(maximum,a,b)
        covered+=dt;segments+=1
    expected=seconds(hi-lo)
    throughput=charge+discharge
    gross=gross_charge+gross_discharge
    return {"method":"battery_two_branch_net_v1","state":"estimated" if segments else "unavailable",
            "first":lo,"last":hi,"covered_seconds":covered,"excluded_seconds":expected-covered,
            "coverage_pct":100*covered/expected,"segments":segments,
            "capacity_kwh":capacity,"capacity_basis":"scenario_nominal_or_user" if capacity else None,
            "aggregation_verified":False,"physical_capacity_verified":False,
            "physical_efficiency_verified":False,"sign_verified":False,"soh_pct":None,
            "net_charge_kwh":charge if segments else None,"net_discharge_kwh":discharge if segments else None,
            "net_throughput_kwh":throughput if segments else None,
            "gross_branch_charge_kwh":gross_charge if segments else None,
            "gross_branch_discharge_kwh":gross_discharge if segments else None,
            "gross_branch_throughput_kwh":gross if segments else None,
            "opposing_flow_turnover_kwh":max(D(0),gross-throughput) if segments else None,
            "net_charge_balance_kwh":charge-discharge if segments else None,
            "equivalent_cycles_estimate":throughput/(2*capacity) if segments and capacity is not None else None,
            "discharge_to_charge_pct":100*discharge/charge if segments and charge>0 else None,
            "active_seconds":durations if segments else None,
            "mean_active_charge_kw":charge*3600/durations["charge"] if durations["charge"] else None,
            "mean_active_discharge_kw":discharge*3600/durations["discharge"] if durations["discharge"] else None,
            "mean_signed_kw":(discharge-charge)*3600/covered if covered else None,
            "minimum_signed_kw":minimum,"maximum_signed_kw":maximum}
