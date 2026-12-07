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


def hourly_branch_report(current,previous=None):
    """Use the same calendar ledger for hourly graphs, with no invented meter readings.

    Comparisons use fully matched hours in both days, and match local hour
    plus UTC offset to avoid ambiguous DST folds.
    """
    from datetime import timezone
    from zoneinfo import ZoneInfo
    zone=ZoneInfo("Europe/Kyiv")
    if current.get("counter_scope")!="branch_gross_sum" or current.get("state") in ("sample_limit","unavailable"):
        return {"state":"unavailable","hours":[],"counter_scope":"branch_gross_sum"}
    if previous is not None and (previous.get("counter_scope")!="branch_gross_sum" or previous.get("state") in ("sample_limit","unavailable")):
        return {"state":"unavailable","hours":[],"counter_scope":"branch_gross_sum"}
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
            "aggregation_verified":False,"prior_day":previous["date"] if previous is not None else None}
