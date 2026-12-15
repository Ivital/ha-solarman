"""Counter-first hourly ledger arithmetic; no database or Modbus I/O.

Inputs must be independently qualified physical boundary readings and
ordinary observations of ONE device and ONE cumulative signal. UTC is naive,
as in the MySQL archive. A scheduled boundary labels a real read; it does
not change its physical timestamp. Never distribute a multi-hour delta.
"""
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import chain
from .temporal_alignment import MAX_COUNTER_GAP_SECONDS

HOUR=timedelta(hours=1)
WINDOW=timedelta(seconds=30)
ZERO=Decimal(0)


def _utc(t):
    if not isinstance(t,datetime) or t.tzinfo is not None:
        raise ValueError("Expected naive archive UTC")
    return t


def _hour(t):
    t=_utc(t)
    if t.minute or t.second or t.microsecond:
        raise ValueError("Expected UTC calendar-hour boundary")
    return t


def _value(v):
    if not isinstance(v,Decimal) or not v.is_finite() or v<ZERO:
        raise ValueError("Expected nonnegative finite Decimal counter")
    return v


def _revision(r):
    if not isinstance(r,str) or not r:
        raise ValueError("Missing verified counter mapping revision")
    return r


def ledger(opening,closing,cutoff,boundaries,observations=()):
    """Return disjoint observed spans plus missing/ongoing/future hours.

    boundaries: (scheduled_hour, actual_read_at, Decimal kWh, revision).
    observations: (actual_read_at, Decimal kWh or None, revision or None).
    Both inventories MUST be restricted to one physical counter stream.
    The caller must verify physical frames, mapping, units and batch uniqueness.
    Identical duplicated ordinary samples can be collapsed; conflicting
    observations and duplicate calendar boundaries are never silently chosen.
    A positive span over a telemetry gap is retained, but continuity is
    explicitly unverified. Known resets/decreases or mapping changes block it.
    No rollover correction without an independently approved modulus.
    """
    opening,closing,cutoff=_hour(opening),_hour(closing),_utc(cutoff)
    if not opening<closing or closing-opening>timedelta(days=366):
        raise ValueError("Calendar range exceeds one year")
    points={}
    for label,at,value,revision in boundaries:
        label,at=_hour(label),_utc(at)
        if (not opening<=label<=closing or not label<=at<label+WINDOW
                or at>cutoff or label in points):
            raise ValueError("Ambiguous, late or out-of-range boundary")
        points[label]=(at,_value(value),_revision(revision))

    evidence={}
    # Include actual endpoints even if ordinary inventory did not repeat them.
    for at,v,rev in chain(observations,points.values()):
        at=_utc(at)
        if at>cutoff:
            raise ValueError("Evidence beyond snapshot cutoff")
        if v is not None:
            _value(v);_revision(rev)
        reading=(v,rev) if v is not None else (None,None)
        if at in evidence and evidence[at]!=reading:
            evidence[at]=(None,None)
        else:
            evidence[at]=reading
    stamps=sorted(evidence)
    spans=[]
    by_hour={}
    labels=sorted(points)
    for lo,hi in zip(labels,labels[1:]):
        a,av,ar=points[lo];b,bv,br=points[hi]
        n=(hi-lo)//HOUR
        sample_stamps=stamps[bisect_left(stamps,a):bisect_right(stamps,b)]
        last_at=None;last_value=None;last_revision=None
        barriers=set();uncertain=set()
        if ar!=br:
            barriers.add("mapping_change")
        if bv<av:
            barriers.add("counter_decrease")
        for t in sample_stamps:
            v,rev=evidence[t]
            if v is None:
                uncertain.add("invalid_or_conflicting_observation")
                continue
            if last_at is not None:
                if rev!=last_revision:
                    barriers.add("mapping_change")
                elif v<last_value:
                    barriers.add("counter_decrease")
                if (t-last_at).total_seconds()>MAX_COUNTER_GAP_SECONDS:
                    uncertain.add("telemetry_gap")
            last_at,last_value,last_revision=t,v,rev
        if evidence.get(a)!=(av,ar) or evidence.get(b)!=(bv,br):
            barriers.add("conflicting_boundary_evidence")
        state="blocked" if barriers else "continuity_unverified" if uncertain else "continuity_supported"
        span={"start":lo,"end":hi,"first_read_at":a,"last_read_at":b,
              "first_value_kwh":av,"last_value_kwh":bv,
              "hours":n,"actual_seconds":(b-a).total_seconds(),
              "delta_kwh":None if barriers else bv-av,
              "state":state,"reasons":sorted(barriers|uncertain),
              "allocation":"single_hour" if n==1 else "unallocated_multi_hour"}
        spans.append(span)
        for j in range(n):
            by_hour[lo+j*HOUR]=span

    rows=[]
    t=opening
    while t<closing:
        end=t+HOUR
        span=by_hour.get(t)
        state="future" if t>=cutoff else "ongoing" if end>cutoff else "missing"
        value=None
        if span is not None:
            if span["state"]=="blocked":
                state="blocked"
            elif span["hours"]!=1:
                state="unallocated"
            else:
                state=span["state"];value=span["delta_kwh"]
        rows.append({"start":t,"end":end,"state":state,"value_kwh":value,
                     "span_start":span["start"] if span else None,
                     "span_end":span["end"] if span else None})
        t=end

    usable=[s for s in spans if s["delta_kwh"] is not None]
    supported=[s for s in usable if s["state"]=="continuity_supported"]
    observed_hours=sum(s["hours"] for s in usable)
    supported_hours=sum(s["hours"] for s in supported)
    elapsed=sum(r["end"]<=cutoff for r in rows)
    total=sum((s["delta_kwh"] for s in usable),ZERO) if usable else None
    # Exact calendar allocation is not claimed: boundary reads can be up
    # to 30 seconds late. Full elapsed-span support is distinct from all
    # individual hourly allocations being present.
    return {"method":"hour_boundary_counter_ledger_v1","cutoff_utc":cutoff,
            "opening":opening,"closing":closing,"spans":spans,"hours":rows,
            "summary":{"observed_delta_kwh":total,
                       "continuity_supported_delta_kwh":sum((s["delta_kwh"] for s in supported),ZERO) if supported else None,
                       "observed_span_hours":observed_hours,"continuity_supported_hours":supported_hours,
                       "unallocated_hours":sum(s["hours"] for s in usable if s["hours"]>1),
                       "elapsed_hours":elapsed,"calendar_hours":len(rows),
                       "boundary_count":len(points),
                       "elapsed_span_complete":bool(elapsed and observed_hours==elapsed),
                       "elapsed_continuity_supported":bool(elapsed and supported_hours==elapsed),
                       "period_delta_kwh":total if observed_hours==len(rows) else None,
                       "period_continuity_supported":bool(supported_hours==len(rows)),
                       "boundary_time_exact":bool(points) and all(at==label for label,(at,_,_) in points.items())}}
