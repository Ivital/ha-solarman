"""Calendar summaries of complete hourly counter windows, not scaled totals.

A day/month/year subtotal may be available while its full-period value is
unknown. PV and common balance are summed only over their respective joint
hours. Exact and interpolated hours retain independent counts.
"""
from datetime import timedelta
from decimal import Decimal
from .counter_estimates import BALANCE_KEYS, COUNTERS, complete, balance

ZERO=Decimal(0)
METHOD="bounded_linear_counter_boundary_v1"


def hourly_windows(buckets):
    out=[]
    for lo,hi,*_ in buckets:
        t=lo
        while t<hi:
            end=t+timedelta(hours=1)
            if end>hi:raise ValueError("Non-hour calendar boundary")
            out.append((t,end,t.isoformat(),t.isoformat()))
            t=end
    if len(out)>8784:raise ValueError("Calendar hour limit")
    return out


def subtotal(readings):
    if not readings:raise ValueError("Empty hour list")
    exact=sum(r["state"]=="exact" and complete(r) for r in readings)
    estimated=sum(r["state"]=="estimated" and complete(r) for r in readings)
    count=exact+estimated
    available=sum((r["value"] for r in readings if complete(r)),ZERO) if count else None
    expected=len(readings)
    state=("exact" if exact==expected else "estimated" if count==expected else
           "future" if all(r["state"]=="future" for r in readings) else
           "partial" if count or any(r["covered_seconds"] or r["state"]=="partial" for r in readings) else
           "invalid" if any(r["state"]=="invalid" for r in readings) else
           "reset" if any(r["state"]=="reset" for r in readings) else "missing")
    return {"state":state,"value":available if count==expected else None,
            "available_kwh":available,"exact_hours":exact,"estimated_hours":estimated,
            "complete_hours":count,"expected_hours":expected,"complete_seconds":count*3600,
            "covered_seconds":sum(r["covered_seconds"] for r in readings),
            "future_hours":sum(r["state"]=="future" for r in readings),
            "coverage_pct":round(100*count/expected,4)}


def joint_pv(row):
    a,b=(row["channels"][k] for k in ("pv1","pv2"))
    if complete(a) and complete(b):
        return {"state":"exact" if a["state"]==b["state"]=="exact" else "estimated",
                "value":a["value"]+b["value"],"covered_seconds":3600}
    # Intersection of partial coverage is unknown; do not report it as common.
    state="future" if a["state"]==b["state"]=="future" else "missing"
    return {"state":state,"value":None,"covered_seconds":0}


def branch_sum_reading(a,b):
    """Sum branch counter deltas only over one fully covered common hour."""
    if complete(a) and complete(b) and all(r.get("covered_seconds")==3600 for r in (a,b)):
        return {"state":"exact" if a["state"]==b["state"]=="exact" else "estimated",
                "value":a["value"]+b["value"],"covered_seconds":3600}
    states={a.get("state"),b.get("state")}
    return {"state":"future" if states=={"future"} else "invalid" if "invalid" in states else
            "reset" if "reset" in states else "partial" if any(r.get("covered_seconds",0) for r in (a,b)) else "missing",
            "value":None,"covered_seconds":0}


def branch_hourly(hourly):
    """Preserve separate reports; never substitute a missing peer with zero."""
    if not all("secondary_shared" in row for row in hourly["buckets"]):
        raise ValueError("Both counter branches are required")
    sources=dict(hourly["sources"])
    for key in COUNTERS[1:]:
        sources[key]={"slots":[1,2],"key":key,"scope":"branch_sum_hypothesis",
                      "primary":hourly["sources"].get(key)}
    rows=[]
    for row in hourly["buckets"]:
        channels=dict(row["channels"])
        for key in COUNTERS[1:]:
            channels[key]=branch_sum_reading(channels[key],row["secondary_shared"].get(key,{}))
        rows.append({**row,"channels":channels,"primary_branch":row["channels"]})
    return {**hourly,"buckets":rows,"sources":sources,
            "scope":"two_branch_gross_counter_sum_estimate",
            "aggregation_verified":False,"physical_loss_verified":False}


def calendar_report(hourly,calendar,*,branch_sum=False):
    """Return both per-channel and common-hour subtotals at requested resolution."""
    hours=hourly["buckets"]
    expected=hourly_windows(calendar)
    if [(h["start"],h["end"]) for h in hours]!=[(lo,hi) for lo,hi,*_ in expected]:
        raise ValueError("Inconsistent hourly calendar")
    if hourly["method"]!=METHOD:raise ValueError("Unexpected method")
    if hourly["errors"]:
        return {**hourly,"state":"sample_limit","buckets":[],"reason":"incomplete_query"}
    branch_comparison=balance(hourly)["shared_comparison"] if branch_sum else None
    if branch_sum:
        hourly=branch_hourly(hourly)
    report=balance(hourly)
    if branch_sum:
        report["shared_comparison"]=branch_comparison
    grouped=[]
    offset=0
    for lo,hi,label,local_key in calendar:
        n=int((hi-lo).total_seconds()//3600)
        rows=report["buckets"][offset:offset+n]
        offset+=n
        channels={k:subtotal([r["channels"][k] for r in rows]) for k in BALANCE_KEYS}
        channels["pv"]=subtotal([branch_sum_reading(r["channels"]["pv1"],r["channels"]["pv2"]) if branch_sum else joint_pv(r) for r in rows])
        matched=[r for r in rows if r["balance"] is not None]
        count=len(matched)
        common={k:sum((r["channels"][k]["value"] for r in matched),ZERO) for k in BALANCE_KEYS} if count else None
        if common is not None:common["pv"]=common["pv1"]+common["pv2"]
        exact=sum(r["state"]=="exact" for r in matched)
        item={"start":lo,"end":hi,"label":label,"local_key":local_key,
              "method":METHOD,"channels":channels,"expected_hours":n,
              "common":{"channels":common,"exact_hours":exact,"estimated_hours":count-exact,
                        "matched_hours":count,"expected_hours":n,"matched_seconds":count*3600,
                        "coverage_pct":round(100*count/n,4)},
              "state":"exact" if exact==n else "estimated" if count==n else "partial" if count else
                      "future" if all(r["state"]=="future" for r in rows) else "incomplete",
              "balance":None}
        if common is not None:
            incoming=common["pv"]+common["grid_import_total"]+common["battery_discharge_total"]
            outgoing=common["load_energy_total"]+common["grid_export_total"]+common["battery_charge_total"]
            item["balance"]={"incoming_kwh":incoming,"outgoing_kwh":outgoing,
                             "residual_kwh":incoming-outgoing,"seconds":count*3600}
        if rows and "secondary_shared" in rows[0]:
            item["secondary_shared"]={k:subtotal([r["secondary_shared"][k] for r in rows]) for k in COUNTERS[1:]}
        if branch_sum:
            item["counter_scope"]="branch_gross_sum"
            item["primary_branch"]={k:subtotal([r["primary_branch"][k] for r in rows]) for k in COUNTERS[1:]}
        grouped.append(item)
    s=report["summary"]
    v=s["channels"]
    peaks=[{"average_kw":r["channels"]["load_energy_total"]["value"],"first_at":r["start"],
            "last_at":r["end"]} for r in report["buckets"] if r["balance"] is not None]
    consumption={"mean_load_kw":v["load_energy_total"]*3600/Decimal(str(s["matched_seconds"])) if v else None,
                 "peak_interval_load":max(peaks,key=lambda p:p["average_kw"]) if peaks else None,
                 "net_grid_import_kwh":v["grid_import_total"]-v["grid_export_total"] if v else None,
                 "pv_to_load_energy_ratio_pct":100*(v["pv1"]+v["pv2"])/v["load_energy_total"] if v and v["load_energy_total"]>0 else None}
    # No allocation bounds from interpolated data: the exact legacy endpoint
    # remains available, and physical attribution is not confirmed.
    return {**report,"buckets":grouped,"summary":{**s,"resolution":"hour",
                "expected_buckets":len(hours),"matched_buckets":s["matched_intervals"],
                "full_buckets":s["matched_intervals"]},
            "consumption":consumption,
            "allocation_bounds_state":"not_evaluated_for_estimated_windows",
            "allocation_bounds_exact_method_available":not branch_sum,
            **({"counter_scope":"branch_gross_sum","physical_scope_verified":False,
                "shared_comparison_semantics":"independent_branch_deltas_not_duplicate_reports"} if branch_sum else {})}


def hourly_branch_report(current,previous=None,comparison_error=None):
    """Use the same calendar ledger for hourly graphs, with no invented meter readings.

    Comparisons use fully matched hours in both days, and match local hour
    plus UTC offset to avoid ambiguous DST folds.
    """
    from datetime import timezone
    from zoneinfo import ZoneInfo
    zone=ZoneInfo("Europe/Kyiv")
    if current.get("counter_scope")!="branch_gross_sum" or current.get("state") in ("sample_limit","unavailable"):
        return {"state":"unavailable","hours":[],"counter_scope":"branch_gross_sum"}
    # A failed or missing comparison day must not hide the current day: report it as a comparison state.
    comparison_state,comparison_reason="not_requested",None
    if comparison_error is not None:
        comparison_state,comparison_reason="unavailable",comparison_error
        previous=None
    elif previous is not None:
        if previous.get("counter_scope")!="branch_gross_sum" or previous.get("state") in ("sample_limit","unavailable"):
            comparison_state,comparison_reason="unavailable",previous.get("state") or "invalid_report"
            previous=None
        else:
            comparison_state="available"
    prior={b["local_key"]:b for b in previous["buckets"]} if previous is not None else {}
    hours=[]
    keys=("pv",*COUNTERS[1:])
    for b in current["buckets"]:
        local=b["start"].replace(tzinfo=timezone.utc).astimezone(zone)
        match=prior.get(b["local_key"])
        comparisons={}
        if b["common"]["matched_hours"]==1 and match and match["common"]["matched_hours"]==1:
            for k in keys:
                comparisons[k]={"current":b["common"]["channels"][k],"previous":match["common"]["channels"][k],
                                "seconds":3600,"first_at":b["start"],"last_at":b["end"],
                                "prior_first":match["start"],"prior_last":match["end"]}
        hours.append({**b,"offset":local.strftime("%z"),"comparison":comparisons})
    return {"hours":hours,"summary":current["summary"],"state":current["state"],
            "counter_scope":"branch_gross_sum","physical_scope_verified":False,
            "aggregation_verified":False,"prior_day":previous["date"] if previous is not None else None,
            "comparison_state":comparison_state,"comparison_reason":comparison_reason}


def hourly_cached_branch_report(current, previous=None):
    """Project the already validated serialized daily report without new estimates.

    Caller must use daily_report_cache.read_report for identity, age, code,
    and calendar checks. Only hour coordinates need decoding for the existing
    projection; all counter decimals and evidence/coverage fields stay intact.
    """
    from datetime import datetime, timezone

    def restore(report):
        if (report.get("state") != "available" or report.get("period") != "day"
                or report.get("method") != METHOD or report.get("errors") != []
                or report.get("counter_scope") != "branch_gross_sum"
                or report.get("physical_scope_verified") is not False
                or report.get("aggregation_verified") is not False):
            raise ValueError("Unexpected cached hourly report")
        meta=report["report_cache"]
        if meta["origin"]!="materialized_daily_report":
            raise ValueError("Unexpected cache origin")
        def utc_stamp(value):
            stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
            if stamp.tzinfo is None or stamp.utcoffset()!=timedelta(0):
                raise ValueError("Cached hourly coordinate is not UTC")
            return stamp.astimezone(timezone.utc).replace(tzinfo=None)
        cutoff=utc_stamp(report["cutoff_utc"])
        rows=[]
        for row in report["buckets"]:
            lo,hi=utc_stamp(row["start"]),utc_stamp(row["end"])
            if hi-lo!=timedelta(hours=1) or (rows and rows[-1]["end"]!=lo):
                raise ValueError("Invalid cached hour boundary")
            rows.append({**row,"start":lo,"end":hi})
        if len(rows) not in (23,24,25):
            raise ValueError("Invalid cached day length")
        return {**report,"buckets":rows}, {**meta,"source_cutoff_utc":cutoff}

    report, current_meta=restore(current)
    prior,prior_meta=restore(previous) if previous is not None else (None,None)
    if prior is not None and (report["buckets"][0]["start"]!=prior["buckets"][-1]["end"]):
        raise ValueError("Cached comparison days are not adjacent")
    result=hourly_branch_report(report,prior)
    if result["state"]!="available":
        raise ValueError("Cached hourly projection unavailable")
    return {**result,"report_cache":{"origin":"materialized_daily_report",
                    "current":current_meta,"previous":prior_meta}}


def battery_branch_calendar(calendar,results,errors,capacity=None,*,cutoff=None):
    """Gross battery counter energy on the intersection of four streams.

    Do not require unrelated PV or load streams; do not infer net battery
    throughput or physical cycles from gross branch throughput.
    """
    keys=("battery_charge_total","battery_discharge_total")
    hours=hourly_windows(calendar)
    empty={"state":"missing","value":None,"covered_seconds":0}
    streams={(slot,k):results.get((slot,k),[empty]*len(hours)) for slot in (1,2) for k in keys}
    if any(len(v)!=len(hours) for v in streams.values()):raise ValueError("Invalid battery hour inventory")
    totals={k:ZERO for k in keys}
    branches={slot:{k:ZERO for k in keys} for slot in (1,2)}
    activity={"charge_only":0,"discharge_only":0,"both":0,"idle":0}
    matched=exact=offset=0
    out=[]
    for lo,hi,label,local_key in calendar:
        n=int((hi-lo).total_seconds()//3600)
        joint=[]
        for i in range(offset,offset+n):
            raw={sk:stream[i] for sk,stream in streams.items()}
            if errors or (cutoff is not None and hours[i][1]>cutoff) or not all(complete(r) and r["covered_seconds"]==3600 for r in raw.values()):continue
            values={k:raw[1,k]["value"]+raw[2,k]["value"] for k in keys}
            for k,v in values.items():totals[k]+=v
            for (slot,k),r in raw.items():branches[slot][k]+=r["value"]
            a,b=(values[k] for k in keys)
            activity["both" if a>0 and b>0 else "charge_only" if a>0 else "discharge_only" if b>0 else "idle"]+=1
            is_exact=all(r["state"]=="exact" for r in raw.values())
            joint.append((a,b,is_exact))
        offset+=n
        count=len(joint)
        e=sum(r[2] for r in joint)
        exact+=e;matched+=count
        energy=None
        if count:
            charge=sum((r[0] for r in joint),ZERO);discharge=sum((r[1] for r in joint),ZERO)
            energy={"charge_kwh":charge,"discharge_kwh":discharge,"throughput_kwh":charge+discharge,
                    "net_charge_kwh":charge-discharge,"seconds":count*3600}
        out.append({"start":lo,"end":hi,"label":label,"local_key":local_key,
                    "state":"exact" if e==n else "estimated" if count==n else "partial" if count else "incomplete",
                    "matched_hours":count,"expected_hours":n,"exact_hours":e,"estimated_hours":count-e,
                    "energy":energy})
    a,b=(totals[k] for k in keys)
    elapsed=len(hours) if cutoff is None else sum(hi<=cutoff for lo,hi,*_ in hours)
    future=0 if cutoff is None else sum(lo>=cutoff for lo,hi,*_ in hours)
    ongoing=len(hours)-elapsed-future
    summary={"matched_intervals":matched,"full_intervals":matched,"expected_intervals":elapsed,
             "calendar_intervals":len(hours),"future_intervals":future,"ongoing_intervals":ongoing,
             "matched_seconds":matched*3600,"expected_seconds":elapsed*3600,
             "exact_intervals":exact,"estimated_intervals":matched-exact,
             "coverage_pct":round(100*matched/elapsed,4) if elapsed else 0,
             "charge_kwh":a if matched else None,"discharge_kwh":b if matched else None,
             "throughput_kwh":a+b if matched else None,"net_charge_kwh":a-b if matched else None,
             "equivalent_full_cycles":(a+b)/(2*capacity) if matched and capacity is not None else None,
             "discharge_to_charge_pct":100*b/a if matched and a>0 else None}
    return {"state":"sample_limit" if errors else "available" if matched else "no_data",
            "counter_scope":"branch_gross_sum","aggregation_verified":False,"physical_scope_verified":False,
            "physical_efficiency_verified":False,"physical_capacity_verified":False,
            "system_equivalent_full_cycles":None,"capacity_kwh":capacity,
            "method":"branch_calendar_battery_counter_v1","summary":summary,"buckets":out,
            "branch_totals":[{"slot":slot,"charge_kwh":v[keys[0]] if matched else None,
                              "discharge_kwh":v[keys[1]] if matched else None,
                              "matched_hours":matched} for slot,v in branches.items()],
            "operation":{"interval_counts":activity,"excluded":{"missing_or_invalid":elapsed-matched,"unaligned":0},
                         "mean_charge_kw":a/matched if matched else None,
                         "mean_discharge_kw":b/matched if matched else None,
                         "mean_throughput_kw":(a+b)/matched if matched else None}}


def branch_night_history(history,target,results,errors,minimum=3):
    """Median of two-branch load sums, never sum independent medians."""
    from statistics import median
    from datetime import timezone
    from zoneinfo import ZoneInfo
    zone=ZoneInfo("Europe/Kyiv")
    def key(t):
        local=t.replace(tzinfo=timezone.utc).astimezone(zone)
        return local.hour,local.fold
    groups={}
    a,b=(results.get((slot,"load_energy_total"),[]) for slot in (1,2))
    if not errors and len(a)==len(b)==len(history):
        for i,(lo,hi,*_) in enumerate(history):
            r=branch_sum_reading(a[i],b[i])
            if complete(r):groups.setdefault(key(lo),[]).append(r["value"])
    return [{"start":lo,"end":hi,"label":label,"local_key":local_key,
             "history_samples":len(values),"load_kwh":float(median(values)) if len(values)>=minimum else None}
            for lo,hi,label,local_key in target for values in [groups.get(key(lo),[])]]


def site_counter_calendar(calendar,cutoff,results,errors):
    """GEN-inclusive gross branch counter hypotheses, not net meter energy.

    Two GEN scopes remain separate. A complete hour requires all selected
    streams for that scope; a measured zero is valid, a missing peer is not.
    Reverse GEN energy is not available from the increasing input counter.
    """
    from .counter_estimates import SITE_COUNTERS
    from .paired_snapshot import balance_flows
    hours=hourly_windows(calendar)
    if not hours:
        raise ValueError("Empty site calendar")
    keys=tuple((slot,k) for slot in (1,2) for k in SITE_COUNTERS)
    missing={"state":"missing","value":None,"covered_seconds":0}
    streams={k:results.get(k,[missing]*len(hours)) for k in keys}
    if any(len(v)!=len(hours) for v in streams.values()):
        raise ValueError("Invalid site counter inventory")
    scenarios={}
    from datetime import timezone
    from zoneinfo import ZoneInfo
    zone=ZoneInfo("Europe/Kyiv")
    for scope in ("master_only","branch_sum"):
        selected=tuple(k for k in keys if k!=(2,"generator_energy_total") or scope=="branch_sum")
        rows=[]
        totals={k:ZERO for k in SITE_COUNTERS}
        matched=exact=0
        failed=any(k in errors for k in selected)
        for i,(lo,hi,label,local_key) in enumerate(hours):
            raw={k:streams[k][i] for k in selected}
            state="future" if lo>=cutoff else "ongoing" if hi>cutoff else "incomplete"
            local=lo.replace(tzinfo=timezone.utc).astimezone(zone)
            item={"start":lo,"end":hi,"label":local.strftime("%d.%m %H:%M %z"),
                  "local_key":local.isoformat(),"offset":local.strftime("%z"),"fold":local.fold,
                  "state":state,"channels":None,"balance":None}
            if not failed and hi<=cutoff and all(
                complete(r) and r.get("covered_seconds")==3600 and
                r["value"].is_finite() and r["value"]>=0 for r in raw.values()):
                v={k:sum((raw[sk]["value"] for sk in selected if sk[1]==k),ZERO)
                   for k in SITE_COUNTERS}
                b=balance_flows(pv=v["pv_energy_total"],load=v["load_energy_total"],
                    battery_charge=v["battery_charge_total"],battery_discharge=v["battery_discharge_total"],
                    grid_import=v["grid_import_total"],grid_export=v["grid_export_total"],
                    generator_input=v["generator_energy_total"],generator_reverse=ZERO)
                is_exact=all(r["state"]=="exact" for r in raw.values())
                matched+=1;exact+=int(is_exact)
                item.update(state="exact" if is_exact else "estimated",channels=v,
                    balance={"incoming_kwh":b["incoming"],"outgoing_kwh":b["outgoing"],
                             "residual_kwh":b["residual"],"seconds":3600})
                for k in totals:totals[k]+=v[k]
            rows.append(item)
        elapsed=sum(hi<=cutoff for lo,hi,*_ in hours)
        future=sum(lo>=cutoff for lo,hi,*_ in hours)
        ongoing=len(hours)-elapsed-future
        summary={"matched_hours":matched,"exact_hours":exact,"estimated_hours":matched-exact,
                 "elapsed_complete_hours":elapsed,"calendar_hours":len(hours),
                 "future_hours":future,"ongoing_hours":ongoing,
                 "coverage_pct":round(100*matched/elapsed,4) if elapsed else None,
                 "channels":totals if matched else None,
                 "incoming_kwh":None,"outgoing_kwh":None,"residual_kwh":None}
        if matched:
            for key in ("incoming_kwh","outgoing_kwh","residual_kwh"):
                summary[key]=sum((r["balance"][key] for r in rows if r["balance"] is not None),ZERO)
        scenarios[scope]={"state":"sample_limit" if failed else "available" if matched else "no_matched_intervals",
                          "generator_scope":scope,"summary":summary,"hours":rows}
    return {"method":"site_counter_calendar_v1","cutoff_utc":cutoff,
            "counter_scope":"branch_gross_sum_hypothesis","generator_reverse_measured":False,
            "aggregation_verified":False,"physical_loss_verified":False,
            "physical_efficiency_verified":False,"scenarios":scenarios}
