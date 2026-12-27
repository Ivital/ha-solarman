"""Pure temporal analytics; never changes measurement timestamps or source data.

Cross-device pairs are statistical matches, not proof of a physical capture.
Counter boundary interpolation is a separate estimate, not a measured delta.
"""
from bisect import bisect_left
from datetime import timedelta
from decimal import Decimal

MAX_PAIR_SKEW_SECONDS = 2
TEMPERATURE_PAIR_SKEW_SECONDS = 30
MAX_COUNTER_GAP_SECONDS = 120
COUNTER_UNITS = frozenset(("кВт·год","кВт⋅год","кВт*год","kWh","кВт·г"))
ZERO = Decimal(0)


def mutual_pairs(left, right, max_skew_seconds=MAX_PAIR_SKEW_SECONDS, *, slow_temperature=False):
    """Sorted unique (timestamp,value) series. Reject ties and non-mutual
    candidates. O(n log n), no duplicate matches or interpolation."""
    cap=TEMPERATURE_PAIR_SKEW_SECONDS if slow_temperature else MAX_PAIR_SKEW_SECONDS
    if not 0 <= max_skew_seconds <= cap:
        raise ValueError("Pair tolerance outside supported bounds")
    a=list(left); b=list(right)
    for seq in (a,b):
        if any(x[0]>=y[0] for x,y in zip(seq,seq[1:])):
            raise ValueError("Series timestamps must be strictly increasing")
    at=[x[0] for x in a]; bt=[x[0] for x in b]
    limit=timedelta(seconds=max_skew_seconds)
    def nearest(ts,t):
        i=bisect_left(ts,t)
        candidates=[(abs(ts[j]-t),j) for j in (i-1,i) if 0<=j<len(ts)]
        candidates.sort()
        if not candidates or candidates[0][0]>limit:return None
        if len(candidates)==2 and candidates[0][0]==candidates[1][0]:return None
        return candidates[0][1]
    out=[]
    for i,(t,v) in enumerate(a):
        j=nearest(bt,t)
        if j is not None and nearest(at,bt[j])==i:
            out.append((t,v,b[j][0],b[j][1]))
    return out


def paired_signal_frames(ordered_frames,key):
    left=[];right=[]
    for stamp,frame in ordered_frames:
        if (1,key) in frame:left.append((stamp,frame[1,key]))
        if (2,key) in frame:right.append((stamp,frame[2,key]))
    slow=key=="inverter_temperature"
    return mutual_pairs(left,right,TEMPERATURE_PAIR_SKEW_SECONDS if slow else MAX_PAIR_SKEW_SECONDS,slow_temperature=slow)


def microseconds(delta):
    return (delta.days*86400+delta.seconds)*1000000+delta.microseconds


def counter_value(value,unit):
    if unit not in COUNTER_UNITS or value is None:return None
    try:
        result=Decimal(str(value))
        return result if result.is_finite() and result>=ZERO else None
    except (ValueError,ArithmeticError):
        return None


# B24. One quantum of a Deye 0.1 kWh counter on each endpoint: a single step of a slowly
# changing counter is never itself a physical-rate violation.
COUNTER_QUANTUM_KWH=Decimal("0.2")


def implausible_step(v0,v1,dt_us,max_kw):
    """True when a counter rises faster than the device can deliver (plus two counter quanta).

    dt_us must run from the moment the counter last CHANGED, not from the previous sample:
    Deye import/charge counters are sometimes updated only every few minutes, and a 1 kWh step
    after a 10-minute plateau is 6 kW, not 120 kW (live archive, 21.12.2026)."""
    if max_kw is None or v0 is None or v1 is None or v1<=v0:
        return False
    return v1-v0>Decimal(str(max_kw))*Decimal(dt_us)/Decimal(3600000000)+COUNTER_QUANTUM_KWH


def counter_intervals(points,buckets,cutoff,max_gap_seconds=MAX_COUNTER_GAP_SECONDS,max_kw=None):
    """Intersect adjacent counter segments with contiguous calendar buckets.

    Each positive-duration valid segment contributes only its overlap.
    Any bad value, decrease, duplicate timestamp or excessive gap breaks
    coverage; missing time is never extrapolated. An exact reading at a
    boundary is not an interpolated reading. Future buckets stay separate.
    Partial results expose observed/estimated covered energy, not total energy.
    max_kw (B24): a rise above the device's physical rate is a barrier ("implausible_rate"),
    never averaged into a bucket; the raw samples stay in the archive.
    """
    if not 0<max_gap_seconds<=MAX_COUNTER_GAP_SECONDS:
        raise ValueError("Invalid counter gap")
    if any(lo>=hi for lo,hi,*_ in buckets) or any(a[1]!=b[0] for a,b in zip(buckets,buckets[1:])):
        raise ValueError("Expected contiguous buckets")
    # Duplicate/conflicting timestamps are barriers, not silently dropped.
    unique=[]
    for point in points:
        if len(point)==2:t,v=point;revision=None
        elif len(point)==3:t,v,revision=point
        else:raise ValueError("Invalid counter sample shape")
        if t>cutoff:raise ValueError("Counter point beyond snapshot cutoff")
        if unique and t<unique[-1][0]:raise ValueError("Unsorted counter series")
        if unique and t==unique[-1][0]:
            unique[-1]=(t,None,None)
        else:unique.append((t,v,revision))
    acc=[{"covered_us":0,"covered_kwh":ZERO,"interpolated":False,
          "segments":0,"max_gap_seconds":None,"first_at":None,"last_at":None,"reasons":set()} for _ in buckets]
    j=0
    gap_us=int(max_gap_seconds*1000000)
    plateau=unique[0][0] if unique else None   # when the counter last took its current value
    for (t0,v0,rev0),(t1,v1,rev1) in zip(unique,unique[1:]):
        dt=microseconds(t1-t0)
        if dt<=0:raise ValueError("Nonpositive segment")
        reason=("invalid" if v0 is None or v1 is None else
                "mapping_change" if rev0!=rev1 else
                "reset" if v1<v0 else "gap" if dt>gap_us else
                "implausible_rate" if implausible_step(v0,v1,microseconds(t1-plateau),max_kw) else None)
        if reason is not None or v1!=v0:
            plateau=t1
        while j<len(buckets) and buckets[j][1]<=t0:j+=1
        k=j
        while k<len(buckets) and buckets[k][0]<t1:
            lo,hi,*_=buckets[k]
            a,b=max(lo,t0),min(hi,t1)
            overlap=microseconds(b-a)
            if overlap>0:
                row=acc[k]
                if reason:
                    row["reasons"].add(reason)
                else:
                    row["covered_us"]+=overlap
                    row["covered_kwh"]+=(v1-v0)*Decimal(overlap)/Decimal(dt)
                    row["interpolated"]|=a!=t0 or b!=t1
                    row["segments"]+=1
                    # Archive navigation must target a real sample inside the
                    # half-open bucket, never an interpolated boundary.
                    for stamp in (t0,t1):
                        if lo<=stamp<hi:
                            if row["first_at"] is None or stamp<row["first_at"]:
                                row["first_at"]=stamp
                            if row["last_at"] is None or stamp>row["last_at"]:
                                row["last_at"]=stamp
                    gap=dt/1000000
                    old=row["max_gap_seconds"]
                    row["max_gap_seconds"]=gap if old is None else max(old,gap)
            k+=1
    out=[]
    for (lo,hi,*_),row in zip(buckets,acc):
        duration=microseconds(hi-lo)
        covered=row["covered_us"]
        if not 0<=covered<=duration:raise ValueError("Overlapping counter coverage")
        if lo>=cutoff:state="future"
        elif covered==duration:state="estimated" if row["interpolated"] else "exact"
        elif covered:state="partial"
        elif "invalid" in row["reasons"] or "implausible_rate" in row["reasons"]:state="invalid"
        elif "reset" in row["reasons"]:state="reset"
        else:state="missing"
        out.append({"state":state,"value":row["covered_kwh"] if state in ("exact","estimated") else None,
                    "covered_kwh":row["covered_kwh"] if covered else None,
                    "covered_seconds":covered/1000000,"expected_seconds":duration/1000000,
                    "coverage_pct":round(100*covered/duration,4),
                    "boundary_interpolated":row["interpolated"],"segments":row["segments"],
                    "max_gap_seconds":row["max_gap_seconds"],"first_at":row["first_at"],"last_at":row["last_at"],"reasons":sorted(row["reasons"])})
    return out

def inverter_comparison_preview(frames, keys):
    """Independent minute extrema plus a full-resolution statistical temperature peak.
    Never synthesize a common timestamp or use power events as temperature samples.
    """
    series={}
    for stamp,frame in sorted(frames.items()):
        for (slot,key),value in frame.items():
            if slot in (1,2) and key in keys:
                series.setdefault((slot,key),[]).append((stamp,value))
    selected=set()
    for points in series.values():
        buckets={}
        for stamp,value in points:
            buckets.setdefault(stamp.replace(second=0,microsecond=0),[]).append((stamp,value))
        for group in buckets.values():
            selected.update((group[0][0],group[-1][0],
                             min(group,key=lambda p:p[1])[0],max(group,key=lambda p:p[1])[0]))
        # Preserve both boundaries of actual gaps even after minute thinning.
        for (lo,_),(hi,_) in zip(points,points[1:]):
            if (hi-lo).total_seconds()>180:
                selected.update((lo,hi))
    left,right=series.get((1,"inverter_temperature"),[]),series.get((2,"inverter_temperature"),[])
    pairs=mutual_pairs(left,right,TEMPERATURE_PAIR_SKEW_SECONDS,slow_temperature=True)
    peak=None
    if pairs:
        t,a,u,b=max(pairs,key=lambda p:abs(p[1]-p[3]))
        selected.update((t,u))
        peak={"slot1_at":t,"slot2_at":u,"slot1_value":a,"slot2_value":b,
              "delta_c":abs(a-b),"skew_seconds":abs((t-u).total_seconds())}
    return {"frames":[{"t":stamp,"v":[frames[stamp].get((slot,key)) for key in keys for slot in (1,2)]}
                      for stamp in sorted(selected)],
            "peak":max(peak["slot1_at"],peak["slot2_at"]) if peak else None,
            "peak_pair":peak,"temperature_pairs":len(pairs),
            "temperature_pair_tolerance_seconds":TEMPERATURE_PAIR_SKEW_SECONDS}

