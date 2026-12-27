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
from .temporal_alignment import MAX_COUNTER_GAP_SECONDS, implausible_step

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


def ledger(opening,closing,cutoff,boundaries,observations=(),max_kw=None):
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
        last_at=None;last_value=None;last_revision=None;changed_at=None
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
            gap=last_at is not None and (t-last_at).total_seconds()>MAX_COUNTER_GAP_SECONDS
            if last_at is not None:
                if rev!=last_revision:
                    barriers.add("mapping_change")
                elif v<last_value:
                    barriers.add("counter_decrease")
                elif not gap and implausible_step(last_value,v,int((t-changed_at).total_seconds()*1000000),max_kw):
                    # Measured from when the counter last changed: Deye updates some counters
                    # only every few minutes (B24, live archive 21.12.2026).
                    barriers.add("implausible_rate")
                if gap:
                    uncertain.add("telemetry_gap")
            if last_at is None or gap or rev!=last_revision or v!=last_value:
                changed_at=t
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


# One common inventory, not a second measurement source. The branch sum is
# deliberately a hypothesis until shared-flow semantics are qualified across
# operating modes. GEN accumulated input is summed, reverse energy is unknown.
SITE_KEYS=("pv_energy_total","load_energy_total","grid_import_total",
           "grid_export_total","battery_charge_total","battery_discharge_total",
           "generator_energy_total")


def common_balance(streams):
    """Aggregate only identical disjoint boundary spans across all 14 streams.

    A multi-hour delta can contribute to a supported period subtotal once,
    but never to an individual hour. Conditional deltas remain separately
    identifiable; a blocked channel cannot be silently substituted by zero.
    """
    required={(slot,key) for slot in (1,2) for key in SITE_KEYS}
    index={}
    for stream in streams:
        k=(stream["slot"],stream["signal_key"])
        if k in index or k not in required:
            raise ValueError("Unexpected common counter stream")
        index[k]=stream
    if set(index)!=required:
        raise ValueError("Incomplete common counter inventory")
    first=index[1,SITE_KEYS[0]]
    opening,closing,cutoff=first["opening"],first["closing"],first["cutoff_utc"]
    indexed={}
    for k,s in index.items():
        if (s["opening"],s["closing"],s["cutoff_utc"])!=(opening,closing,cutoff):
            raise ValueError("Incompatible counter calendars")
        prior=opening
        spans={}
        for span in s["spans"]:
            lo,hi=_hour(span["start"]),_hour(span["end"])
            if not prior<=lo<hi<=closing or span["hours"]!=(hi-lo)//HOUR:
                raise ValueError("Overlapping or invalid counter spans")
            prior=hi
            if span["state"] not in ("blocked","continuity_unverified","continuity_supported"):
                raise ValueError("Invalid counter continuity state")
            if span["state"]=="blocked":
                if span["delta_kwh"] is not None:
                    raise ValueError("Blocked counter contains a delta")
            else:
                _value(span["delta_kwh"])
            spans[lo,hi]=span
        indexed[k]=spans
    # Reader uses one qualified pair per boundary, shared by every stream.
    # Reject a mismatched inventory rather than summing mismatched supports.
    windows=set(indexed[1,SITE_KEYS[0]])
    if any(set(v)!=windows for v in indexed.values()):
        raise ValueError("Mismatched common counter spans")

    def totals(values):
        v={key:sum((values[slot,key] for slot in (1,2)),ZERO) for key in SITE_KEYS}
        v["pv1"]=values[1,"pv_energy_total"]
        v["pv2"]=values[2,"pv_energy_total"]
        incoming=v["pv_energy_total"]+v["grid_import_total"]+v["battery_discharge_total"]+v["generator_energy_total"]
        outgoing=v["load_energy_total"]+v["grid_export_total"]+v["battery_charge_total"]
        return {"channels":v,"incoming_kwh":incoming,"outgoing_kwh":outgoing,
                "residual_kwh":incoming-outgoing,
                "residual_pct":100*(incoming-outgoing)/max(incoming,outgoing) if max(incoming,outgoing)>0 else None}

    rows=[]
    supported={k:ZERO for k in required}
    conditional={k:ZERO for k in required}
    hours_supported=hours_conditional=hours_unallocated=hours_blocked=0
    for lo,hi in sorted(windows):
        spans={k:indexed[k][lo,hi] for k in required}
        for slot in (1,2):
            timestamps={(spans[slot,key]["first_read_at"],spans[slot,key]["last_read_at"]) for key in SITE_KEYS}
            if len(timestamps)!=1:
                raise ValueError("Counter fields do not share physical endpoints")
        n=(hi-lo)//HOUR
        states={s["state"] for s in spans.values()}
        state=("blocked" if "blocked" in states else
               "continuity_unverified" if "continuity_unverified" in states else "continuity_supported")
        row={"start":lo,"end":hi,"hours":n,"state":state,
             "allocation":"single_hour" if n==1 else "unallocated_multi_hour",
             "balance":None,"branch_deltas":None,
             "affected_streams":[{"slot":slot,"signal_key":key,"state":s["state"],"reasons":s["reasons"]}
                                 for (slot,key),s in sorted(spans.items()) if s["state"]!="continuity_supported"]}
        if state=="blocked":
            hours_blocked+=n
        else:
            values={k:s["delta_kwh"] for k,s in spans.items()}
            row["balance"]=totals(values)
            row["branch_deltas"]={str(slot):{key:values[slot,key] for key in SITE_KEYS} for slot in (1,2)}
            target=supported if state=="continuity_supported" else conditional
            for k,v in values.items():target[k]+=v
            if state=="continuity_supported":
                hours_supported+=n
            else:
                hours_conditional+=n
            if n>1:hours_unallocated+=n
        rows.append(row)
    elapsed=sum(r["end"]<=cutoff for r in first["hours"])
    calendar_hours=(closing-opening)//HOUR
    return {"method":"common_hour_boundary_counter_v1","counter_scope":"branch_gross_sum_hypothesis",
            "generator_source":"both_cumulative_reports","generator_reverse_measured":False,
            "aggregation_verified":False,"physical_loss_verified":False,
            "opening":opening,"closing":closing,"cutoff_utc":cutoff,"spans":rows,
            "summary":{"supported_hours":hours_supported,"conditional_hours":hours_conditional,
                       "blocked_hours":hours_blocked,"unallocated_hours":hours_unallocated,
                       "missing_elapsed_hours":max(0,elapsed-hours_supported-hours_conditional-hours_blocked),
                       "elapsed_hours":elapsed,"calendar_hours":calendar_hours,
                       "coverage_pct":100*hours_supported/elapsed if elapsed else None,
                       "supported_balance":totals(supported) if hours_supported else None,
                       "conditional_balance":totals(conditional) if hours_conditional else None,
                       "elapsed_complete":bool(elapsed and hours_supported==elapsed),
                       "period_complete":hours_supported==calendar_hours}}
