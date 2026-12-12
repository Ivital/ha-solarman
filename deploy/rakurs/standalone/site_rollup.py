"""Versioned, derived site daily/period summaries; no persistent writes.

A v1 battery/energy rollup cannot stand in for a GEN-inclusive v2 day.
Aggregate only disjoint local-day snapshots with equal source signatures.
"""
from datetime import date,timedelta
from decimal import Decimal as D
import re

from .energy_period_rollup import utc_midnight,utc_value,period_dates,finite
from .energy_integral_audit import seconds
from .site_history import METHOD,SCOPES,CHANNELS

SCHEMA="rakurs-site-daily-rollup-v2"
TOL=D("0.000000001")

def site_period_dates(day,period):
    return (day,day+timedelta(days=1)) if period=="day" else period_dates(day,period)

def record(day,report):
    lo=utc_midnight(day)
    hi=utc_midnight(day+timedelta(days=1))
    if report.get("method")!=METHOD or utc_value(report["start"])!=lo:
        raise ValueError("Incompatible history source or day")
    last=utc_value(report["end"])
    if not lo<last<=hi:
        raise ValueError("Day bounds")
    data={"schema":SCHEMA,"date":day.isoformat(),"first":lo,"last":last,
          "source_signature":report["source_signature"],"source_cutoff_utc":report["source_cutoff_utc"],
          "scenarios":{scope:{k:v for k,v in report["scenarios"][scope].items() if k!="buckets"} for scope in SCOPES}}
    # Optional extension: old readers and summary-only rows remain compatible.
    from .site_history_materialized import encode,PayloadTooLarge
    try:
        data["history_buckets"]=encode(report)
    except PayloadTooLarge:
        data["history_buckets_omitted"]="payload_limit"
    validate(data,day)
    return data

def validate(row,day,*,decoded_history=None):
    if row.get("schema")!=SCHEMA or row.get("date")!=day.isoformat():
        raise ValueError("Wrong day/schema")
    sig=row.get("source_signature")
    if not isinstance(sig,str) or not re.fullmatch("[a-f0-9]{64}",sig):
        raise ValueError("Missing signature")
    first,last=utc_value(row["first"]),utc_value(row["last"])
    if first!=utc_midnight(day) or not first<last<=utc_midnight(day+timedelta(days=1)):
        raise ValueError("Invalid day bounds")
    if utc_value(row["source_cutoff_utc"])<last:
        raise ValueError("Cutoff precedes data")
    elapsed=seconds(last-first)
    if set(row["scenarios"])!=set(SCOPES):raise ValueError("Invalid scopes")
    for scope,s in row["scenarios"].items():
        if s["grid_source"]!=scope:raise ValueError("Wrong scope")
        c=finite(s["covered_seconds"])
        if not 0<=c<=elapsed or abs(c+finite(s["excluded_seconds"])-elapsed)>TOL:
            raise ValueError("Invalid support")
        if abs(finite(s["coverage_pct"])-100*c/elapsed)>TOL:
            raise ValueError("Invalid coverage")
        if not c:
            if s["state"]!="unavailable" or any(s[k] is not None for k in ("totals","incoming_kwh","outgoing_kwh","residual_kwh")):
                raise ValueError("Unsupported energy must be null")
            continue
        if s["state"]!="estimated" or set(s["totals"])!=set(CHANNELS):
            raise ValueError("Invalid totals")
        v={}
        for ch,x in s["totals"].items():
            if set(x)!={"positive_kwh","negative_kwh"}:raise ValueError("Invalid directions")
            v[ch]=[finite(x[k]) for k in ("positive_kwh","negative_kwh")]
            if min(v[ch])<0:raise ValueError("Negative magnitude")
        if v["pv"][1]!=0 or v["load"][1]!=0:
            raise ValueError("Unexpected reverse load/PV")
        incoming=v["pv"][0]+v["battery"][0]+v["grid"][0]+v["generator"][0]
        outgoing=v["load"][0]+v["battery"][1]+v["grid"][1]+v["generator"][1]
        if any(abs(finite(s[k])-x)>TOL for k,x in (("incoming_kwh",incoming),("outgoing_kwh",outgoing),("residual_kwh",incoming-outgoing))):
            raise ValueError("Inconsistent residual")
    if "history_buckets" in row:
        from .site_history_materialized import decode
        decoded=decode(row)
        if decoded_history is not None:decoded_history.update(decoded)
    return last,sig

def aggregate(records,day,period,as_of,signature):
    if not isinstance(signature,str) or not re.fullmatch("[a-f0-9]{64}",signature):
        raise ValueError("Current signature required")
    start,end=site_period_dates(day,period)
    opening,closing=utc_midnight(start),utc_midnight(end)
    as_of=utc_value(as_of)
    cutoff=max(opening,min(closing,as_of))
    indexed={}
    for row in records:
        d=date.fromisoformat(row["date"])
        if not start<=d<end or d in indexed:raise ValueError("Unexpected day")
        last,sig=validate(row,d)
        if sig!=signature:raise ValueError("Incompatible mapping revision")
        if utc_value(row["source_cutoff_utc"])>as_of:raise ValueError("Future snapshot")
        indexed[d]=row
    scenarios={}
    elapsed=seconds(cutoff-opening)
    for scope in SCOPES:
        covered=D(0); available=0
        totals={ch:{"positive_kwh":D(0),"negative_kwh":D(0)} for ch in CHANNELS}
        incoming=outgoing=D(0)
        days=[]
        d=start
        while d<end and utc_midnight(d)<cutoff:
            lo=utc_midnight(d)
            full=utc_midnight(d+timedelta(days=1))
            hi=min(full,cutoff)
            r=indexed.get(d)
            state="missing"; c=D(0)
            if r:
                last=utc_value(r["last"])
                if last>hi:raise ValueError("Day beyond requested cutoff")
                if hi==full and last!=full:
                    state="needs_rebuild"
                else:
                    s=r["scenarios"][scope]
                    c=finite(s["covered_seconds"])
                    state=s["state"]
                    if c:
                        available+=1; covered+=c
                        incoming+=finite(s["incoming_kwh"]);outgoing+=finite(s["outgoing_kwh"])
                        for ch in CHANNELS:
                            for k in totals[ch]:totals[ch][k]+=finite(s["totals"][ch][k])
            days.append({"date":d.isoformat(),"state":state,"elapsed_seconds":seconds(hi-lo),"covered_seconds":c,
                         "data_end_utc":utc_value(r["last"]) if r and state!="needs_rebuild" else None,
                         "snapshot_utc":utc_value(r["source_cutoff_utc"]) if r and state!="needs_rebuild" else None})
            d+=timedelta(days=1)
        scenarios[scope]={"state":"estimated" if covered else "unavailable",
            "covered_seconds":covered,"excluded_seconds":elapsed-covered,
            "coverage_pct":100*covered/elapsed if elapsed else None,"available_days":available,
            "elapsed_days":len(days),"days":days,"totals":totals if covered else None,
            "incoming_kwh":incoming if covered else None,"outgoing_kwh":outgoing if covered else None,
            "residual_kwh":incoming-outgoing if covered else None}
    return {"schema":SCHEMA,"method":METHOD,"date":day.isoformat(),"period":period,
        "first":opening,"last":cutoff,"period_end":closing,"elapsed_seconds":elapsed,
        "source_signature":signature,"scope":"covered_segments_only",
        "sign_verified":False,"aggregation_verified":False,"physical_loss_verified":False,
        "scenarios":scenarios}
