"""Separate V2 derived rollup persistence. Explicit import only, no DDL/grants."""
import argparse
from datetime import date,timedelta
import json
import os
import sys
import re
from pathlib import Path

from .site_rollup import SCHEMA,validate,record,aggregate,site_period_dates,interval_profile
from .site_history import load,source_signature
from .energy_period_rollup import utc_midnight,utc_value,period_dates,ZONE
from .energy_integral_audit import select_bindings
from .energy_rollup_store import canonical,MAX_BUNDLE_BYTES,MAX_DAYS,WRITER

TABLE="rakurs_site_daily_rollups_v2"
READER="rakurs_rollup_reader"
REPLAY_TABLE="rakurs_historical_replay_evidence"

def prepare(bundle):
    if bundle.get("schema")!=SCHEMA:raise ValueError("Invalid V2 bundle")
    records=bundle["records"]
    if not isinstance(records,list) or not 1<=len(records)<=MAX_DAYS:raise ValueError("Bounded bundle required")
    out=[];seen=set();signatures=set()
    for row in records:
        day=date.fromisoformat(row["date"])
        if day in seen:raise ValueError("Duplicate day")
        seen.add(day)
        last,sig=validate(row,day)
        snapshot=utc_value(row["source_cutoff_utc"])
        first=utc_midnight(day)
        if last!=min(snapshot,utc_midnight(day+timedelta(days=1))):
            raise ValueError("Cannot persist incomplete historical snapshot")
        signatures.add(sig)
        out.append((day,snapshot,first,last,sig,canonical(row)))
    if len(signatures)!=1:raise ValueError("Mixed source signatures")
    return sorted(out)

def store(db,bundle):
    records=prepare(bundle)
    counts=dict(inserted=0,updated=0,unchanged=0,older_skipped=0)
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION")
            c.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=c.fetchone()["utc"]
            for row in records:
                day,snapshot,first,last,sig,payload=row
                if snapshot>now:raise ValueError("Future snapshot")
                c.execute("SELECT snapshot_utc,window_start_utc,window_end_utc,source_signature,report_json "
                          "FROM "+TABLE+" WHERE local_day=%s FOR UPDATE",(day,))
                old=c.fetchone()
                if old is None:
                    c.execute("INSERT INTO "+TABLE+" (local_day,snapshot_utc,window_start_utc,window_end_utc,source_signature,report_json) VALUES (%s,%s,%s,%s,%s,%s)",row)
                    counts["inserted"]+=1
                elif old["snapshot_utc"]>snapshot:
                    counts["older_skipped"]+=1
                elif old["snapshot_utc"]==snapshot:
                    if (old["window_start_utc"],old["window_end_utc"],old["source_signature"],json.loads(old["report_json"]))!=(first,last,sig,json.loads(payload)):
                        raise ValueError("Conflicting snapshot")
                    counts["unchanged"]+=1
                else:
                    if old["window_end_utc"]>last or old["window_start_utc"]!=first:
                        raise ValueError("Cutoff regression")
                    c.execute("UPDATE "+TABLE+" SET snapshot_utc=%s,window_start_utc=%s,window_end_utc=%s,source_signature=%s,report_json=%s WHERE local_day=%s",(snapshot,first,last,sig,payload,day))
                    counts["updated"]+=1
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return counts

def read_records(query,start,end,as_of,signature,*,include_history=False,decoded_history=None):
    if not start<end<=start+timedelta(days=366) or not re.fullmatch("[a-f0-9]{64}",signature):
        raise ValueError("Invalid period or signature")
    # Late retrospective evidence invalidates a day and both adjacent
    # interpolation brackets. Missing access to the provenance table is
    # deliberately an error, not permission to return stale results.
    # Calendar/month/year summaries must not transfer large bucket payloads.
    payload="r.report_json" if include_history else "JSON_REMOVE(r.report_json, '$.history_buckets') AS report_json"
    data=query("SELECT r.local_day,r.snapshot_utc,r.window_start_utc,r.window_end_utc,r.source_signature,"+payload+","
               "EXISTS (SELECT 1 FROM "+REPLAY_TABLE+" e WHERE e.device_id IN (1,2) "
               "AND e.observed_at_utc BETWEEN r.window_start_utc - INTERVAL 120 SECOND "
               "AND r.window_end_utc + INTERVAL 120 SECOND AND e.replayed_at_utc>=r.snapshot_utc "
               "AND e.replayed_at_utc<=%s) AS replay_dirty "
               "FROM "+TABLE+" r WHERE r.local_day >= %s AND r.local_day < %s "
               "AND r.source_signature=%s AND r.snapshot_utc<=%s ORDER BY r.local_day LIMIT 367",
               (as_of,start,end,signature,as_of))
    if len(data)>366:raise ValueError("Row budget")
    valid=[];dirty=[];seen=set()
    for raw in data:
        day=raw["local_day"]
        if not start<=day<end or day in seen or raw["source_signature"]!=signature:
            raise ValueError("Unexpected persisted record")
        seen.add(day)
        snapshot=utc_value(raw["snapshot_utc"])
        row=json.loads(raw["report_json"])
        decoded={} if decoded_history is not None else None
        last,sig=validate(row,day,decoded_history=decoded) if decoded is not None else validate(row,day)
        if (snapshot>as_of or sig!=signature or last!=utc_value(raw["window_end_utc"])
                or utc_midnight(day)!=utc_value(raw["window_start_utc"])
                or snapshot!=utc_value(row["source_cutoff_utc"])):
            raise ValueError("Persisted provenance mismatch")
        if raw["replay_dirty"]:dirty.append(day.isoformat())
        else:
            valid.append(row)
            if decoded_history is not None and decoded:decoded_history[day.isoformat()]=decoded
    return valid,dirty

def period_report(query,devices,day,period,*,include_profile=False):
    cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
    signature=source_signature(devices,select_bindings(query,devices,common_only=True,site_balance=True))
    start,end=site_period_dates(day,period)
    decoded={} if include_profile and period=="day" else None
    if decoded is not None:
        rows,dirty=read_records(query,start,end,cutoff,signature,include_history=True,decoded_history=decoded)
    else:
        rows,dirty=read_records(query,start,end,cutoff,signature)
    report=aggregate(rows,day,period,cutoff,signature)
    for s in report["scenarios"].values():
        for d in s["days"]:
            if d["date"] in dirty:d["state"]="replay_rebuild_required"
    if include_profile:
        for scope,s in report["scenarios"].items():
            s["profile"]=interval_profile(report,rows,decoded or {},scope)
        report["profile_method"]="same_persisted_site_snapshot_calendar_v1"
        report["coverage_basis"]="common_interpolated_power_segments"
        report["maximum_interpolation_gap_seconds"]=120
    return dict(report,cache="persisted_v2",replay_dirty_days=dirty,
                historical_replay_guard="recorded_provenance_and_120s_brackets",
                unlogged_replay_requires_explicit_rebuild=True)

def build(first,last):
    from .app import app,open_db,conn,parallel_registered_devices
    from datetime import datetime
    if not first<=last<=first+timedelta(days=MAX_DAYS-1) or last>datetime.now(ZONE).date():
        raise ValueError("At most three nonfuture days")
    with app.app_context():
        db=conn()
        with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
        try:devices=parallel_registered_devices()
        finally:db.rollback()
    rows=[]
    d=first
    while d<=last:
        report=load(open_db,devices,utc_midnight(d),utc_midnight(d+timedelta(days=1)),budget_seconds=20)
        rows.append(record(d,report))
        d+=timedelta(days=1)
    bundle={"schema":SCHEMA,"records":rows}
    prepare(bundle)
    return bundle

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build")
    b.add_argument("--from",dest="first",type=date.fromisoformat,required=True)
    b.add_argument("--through",dest="last",type=date.fromisoformat,required=True)
    for action in ("check","import"):
        p=sub.add_parser(action);p.add_argument("bundle")
    a=parser.parse_args()
    if a.action=="build":
        if os.environ.get("RAKURS_DB_USER")!=READER or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":
            raise RuntimeError("Dedicated TLS reader required")
        out=build(a.first,a.last)
    else:
        if a.bundle=="-":raw=sys.stdin.buffer.read(MAX_BUNDLE_BYTES+1)
        else:
            with Path(a.bundle).open("rb") as f:raw=f.read(MAX_BUNDLE_BYTES+1)
        if len(raw)>MAX_BUNDLE_BYTES:raise ValueError("Bundle limit")
        bundle=json.loads(raw)
        records=prepare(bundle)
        if a.action=="check":out={"validated_days":[str(r[0]) for r in records],"mysql_writes":0}
        else:
            if os.environ.get("RAKURS_DB_USER")!=WRITER or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":
                raise RuntimeError("Dedicated TLS writer required")
            from .app import open_db
            db=open_db()
            try:out=store(db,bundle)
            finally:db.close()
    print(json.dumps(out,default=str,allow_nan=False))

if __name__=="__main__":main()
