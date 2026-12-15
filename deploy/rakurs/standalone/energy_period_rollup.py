"""Build and reduce bounded daily energy snapshots without rereading raw history.

The CLI writes JSON to stdout, never MySQL. It is a commissioning tool, not a
production cache or an independently verified energy meter. Historical
snapshots can become stale if the decoder backfills; rebuild affected dates.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

from .energy_common_window import KEYS
from .energy_integral_audit import seconds
from .energy_net_analytics import COVERAGE_METHOD, load_day
from .paired_snapshot import physical_pair

SCHEMA="rakurs-energy-daily-rollup-v1"
ZONE=ZoneInfo("Europe/Kyiv")
TOL=D("0.000000001")
FIELDS=("net_charge_kwh","net_discharge_kwh","gross_branch_throughput_kwh",
        "pv_kwh","load_kwh","grid_import_estimate_kwh","grid_export_candidate_kwh",
        "balance_residual_kwh")
FLAGS=("aggregation_verified","physical_loss_verified","physical_efficiency_verified",
       "physical_capacity_verified")


def utc_midnight(day):
    return datetime.combine(day,time.min,ZONE).astimezone(timezone.utc).replace(tzinfo=None)


def utc_value(v):
    t=v if isinstance(v,datetime) else datetime.fromisoformat(v)
    if t.tzinfo is not None:
        t=t.astimezone(timezone.utc).replace(tzinfo=None)
    return t


def finite(value):
    if isinstance(value,bool):
        raise ValueError("Boolean is not a quantity")
    result=D(str(value))
    if not result.is_finite():
        raise ValueError("Nonfinite quantity")
    return result


def source_signature(devices,streams):
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Unverified physical pair")
    keys=[(s["device_id"],s["channel"]) for s in streams]
    if len(keys)!=len(KEYS) or set(keys)!=set(KEYS):
        raise ValueError("Incomplete or ambiguous power stream bindings")
    if any(not s.get("field_key") or not s.get("mapping_revision") for s in streams):
        raise ValueError("Missing mapping provenance")
    payload={"schema":SCHEMA,"method":COVERAGE_METHOD,
             "devices":[[i,pair[i]["device_key"],pair[i]["serial_number"]] for i in (1,2)],
             "streams":sorted([s["device_id"],s["channel"],s["field_key"],s["mapping_revision"]]
                              for s in streams)}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def day_record(day,report):
    return {"schema":SCHEMA,"date":day.isoformat(),"report":report}


def period_dates(day,period):
    if period=="month":
        start=day.replace(day=1)
        end=(start+timedelta(days=32)).replace(day=1)
    elif period=="year":
        start=day.replace(month=1,day=1)
        end=start.replace(year=start.year+1)
    else:
        raise ValueError("Expected month or year")
    return start,end


def validate_report(report,lo,hi):
    if report.get("state")!="estimated" or report.get("estimated") is not True:
        raise ValueError("Expected estimated daily report")
    if any(report.get(k) is not False for k in FLAGS):
        raise ValueError("Unexpected physical verification claim")
    if (report.get("method")!=COVERAGE_METHOD or report.get("scope")!="covered_segments_only"
            or report.get("grid_source")!="native_grid_report"):
        raise ValueError("Different energy method or scope")
    signature=report.get("source_signature","")
    if not isinstance(signature,str) or not re.fullmatch("[0-9a-f]{64}",signature):
        raise ValueError("Missing source signature")
    first,last=utc_value(report["first"]),utc_value(report["last"])
    if first!=lo or not lo<last<=hi:
        raise ValueError("Invalid daily bounds")
    span=seconds(last-first)
    covered=finite(report["covered_seconds"])
    excluded=finite(report["excluded_seconds"])
    if not 0<covered<=span or excluded<0 or abs(covered+excluded-span)>TOL:
        raise ValueError("Inconsistent coverage")
    if abs(finite(report["coverage_pct"])-covered*100/span)>TOL:
        raise ValueError("Inconsistent coverage percentage")
    totals={k:finite(report[k]) for k in FIELDS}
    if any(v<0 for k,v in totals.items() if k!="balance_residual_kwh"):
        raise ValueError("Negative directional energy")
    charge,discharge=totals["net_charge_kwh"],totals["net_discharge_kwh"]
    gross=totals["gross_branch_throughput_kwh"]
    residual=(totals["pv_kwh"]+totals["grid_import_estimate_kwh"]+discharge
              -totals["load_kwh"]-totals["grid_export_candidate_kwh"]-charge)
    if (abs(finite(report["net_throughput_kwh"])-charge-discharge)>TOL
            or gross+TOL<charge+discharge
            or abs(totals["balance_residual_kwh"]-residual)>TOL):
        raise ValueError("Inconsistent daily energy")
    if "load_profile" in report:
        from .common_load_profile import validated_hours
        hours=validated_hours(report["load_profile"],lo,last)
        if D(len(hours)*3600)>covered+TOL:
            raise ValueError("Hourly load profile exceeds common coverage")
    return signature,last,covered,totals


def aggregate(records,day,period,as_of,capacity=None,expected_signature=None):
    """Sum disjoint Kyiv days, report missing time, reject mixed provenance.

    Current partial-day snapshots may be older than as_of. Their uncovered
    tail is counted as missing. Historical partial snapshots must be rebuilt.
    """
    as_of=utc_value(as_of)
    start,end=period_dates(day,period)
    opening,closing=utc_midnight(start),utc_midnight(end)
    cutoff=max(opening,min(closing,as_of))
    if capacity is not None:
        capacity=finite(capacity)
        if not D(".01")<=capacity<=D("10000"):
            raise ValueError("Invalid capacity")
    index={}
    for row in records:
        if row.get("schema")!=SCHEMA:
            raise ValueError("Unsupported rollup schema")
        d=date.fromisoformat(row["date"])
        if d in index:
            raise ValueError("Duplicate daily snapshot")
        index[d]=row["report"]
    totals={k:D(0) for k in FIELDS}
    signature=expected_signature
    covered=D(0)
    valid_days=missing_days=0
    days=[]
    d=start
    while d<end and utc_midnight(d)<cutoff:
        lo=utc_midnight(d)
        full_end=utc_midnight(d+timedelta(days=1))
        hi=min(full_end,cutoff)
        span=seconds(hi-lo)
        report=index.get(d)
        row={"date":d.isoformat(),"elapsed_seconds":span,"covered_seconds":D(0),
             "state":"missing"}
        if report and report.get("state")=="estimated":
            sig,last,c,values=validate_report(report,lo,hi)
            if hi==full_end and last!=full_end:
                row["state"]="needs_rebuild"
            else:
                if signature is None:
                    signature=sig
                if sig!=signature:
                    raise ValueError("Mixed source signatures; rebuild incompatible days")
                for k,v in values.items():
                    totals[k]+=v
                covered+=c
                valid_days+=1
                row.update(state="estimated",covered_seconds=c,source_cutoff=last,
                           net_charge_kwh=values["net_charge_kwh"],
                           net_discharge_kwh=values["net_discharge_kwh"])
        if row["state"]!="estimated":
            missing_days+=1
        days.append(row)
        d+=timedelta(days=1)
    elapsed=seconds(cutoff-opening)
    out={"schema":SCHEMA,"period":period,"date":day.isoformat(),"first":opening,"last":cutoff,
         "as_of":as_of,"period_end":closing,"elapsed_seconds":elapsed,
         "covered_seconds":covered,"excluded_seconds":elapsed-covered,
         "coverage_pct":covered*100/elapsed if elapsed else None,
         "calendar_days":(end-start).days,"elapsed_days":len(days),
         "available_days":valid_days,"missing_days":missing_days,"source_signature":signature,
         "state":"estimated" if valid_days else "unavailable","estimated":True,
         "scope":"covered_segments_only","method":COVERAGE_METHOD,
         "capacity_kwh":capacity,"days":days,**{k:False for k in FLAGS},
         **{k:None for k in FIELDS},"net_throughput_kwh":None,
         "net_charge_balance_kwh":None,"opposing_flow_turnover_kwh":None,
         "equivalent_cycles_estimate":None}
    if valid_days:
        charge,discharge=totals["net_charge_kwh"],totals["net_discharge_kwh"]
        turnover=charge+discharge
        out.update(totals,net_throughput_kwh=turnover,net_charge_balance_kwh=charge-discharge,
                   opposing_flow_turnover_kwh=max(D(0),totals["gross_branch_throughput_kwh"]-turnover),
                   equivalent_cycles_estimate=turnover/(2*capacity) if capacity is not None else None)
    return out


def build(first,last):
    from flask import g
    from .app import app,open_db,parallel_registered_devices,rows
    if not first<=last<=first+timedelta(days=2):
        raise ValueError("One invocation may build at most three days")
    records=[]
    with app.app_context():
        db=open_db()
        g.mysql=db
        try:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            devices=parallel_registered_devices()
            as_of=rows("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        finally:
            db.rollback()
    d=first
    while d<=last:
        lo=utc_midnight(d)
        hi=min(utc_midnight(d+timedelta(days=1)),as_of)
        if hi<=lo:
            raise ValueError("Future date")
        report=load_day(open_db,devices,lo,hi,None,include_provenance=True,include_load_profile=True,background_rollup=True)
        records.append(day_record(d,report))
        d+=timedelta(days=1)
    # Do not silently combine dates observed under different mapping revisions.
    signatures={r["report"]["source_signature"] for r in records
                if r["report"].get("state")=="estimated"}
    if len(signatures)>1:
        raise ValueError("Source mapping changed during snapshot build")
    return {"schema":SCHEMA,"as_of":as_of,"records":records}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="action",required=True)
    make=commands.add_parser("build")
    make.add_argument("--from",dest="first",required=True,type=date.fromisoformat)
    make.add_argument("--through",dest="last",required=True,type=date.fromisoformat)
    reduce=commands.add_parser("reduce")
    reduce.add_argument("--period",choices=("month","year"),required=True)
    reduce.add_argument("--date",required=True,type=date.fromisoformat)
    reduce.add_argument("--capacity-kwh",type=D)
    reduce.add_argument("--as-of",type=utc_value)
    reduce.add_argument("bundles",nargs="+",type=Path)
    args=parser.parse_args()
    if args.action=="build":
        out=build(args.first,args.last)
    else:
        if sum(str(p)=="-" for p in args.bundles)>1:
            raise ValueError("Only one stdin bundle is allowed")
        bundles=[json.load(sys.stdin) if str(p)=="-" else json.loads(p.read_text())
                 for p in args.bundles]
        if any(b["schema"]!=SCHEMA for b in bundles):
            raise ValueError("Unsupported bundle")
        as_of=args.as_of if args.as_of is not None else max(utc_value(b["as_of"]) for b in bundles)
        out=aggregate([r for b in bundles for r in b["records"]],args.date,args.period,as_of,args.capacity_kwh)
    print(json.dumps(out,ensure_ascii=False,default=str))


if __name__=="__main__":
    main()
