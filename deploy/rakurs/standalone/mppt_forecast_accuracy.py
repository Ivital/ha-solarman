"""Causal MPPT forecast vs common-window measured DC energy, read only.

An accuracy report is not a calibrated physical model. Until curtailment,
topology commissioning and sufficient independent validation are established,
no correction factor is published or applied.
"""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import os
import re
import stat
import time
from zoneinfo import ZoneInfo
from . import pv_forecast as pf
from .pv_profile import topology_summary

ZONE=ZoneInfo("Europe/Kyiv")
TABLE="rakurs_mppt_daily_rollups_v1"

def number(v):
    if isinstance(v,bool) or not isinstance(v,(str,int,float,Decimal)):return None
    try:
        x=float(v)
        return x if math.isfinite(x) and x>=0 else None
    except (ValueError,OverflowError,InvalidOperation):return None

def utc_hour(v):
    if not isinstance(v,str) or not v.endswith("Z"):raise ValueError("Expected UTC stamp")
    stamp=datetime.fromisoformat(v[:-1]+"+00:00").timestamp()
    if not math.isfinite(stamp) or stamp%3600:raise ValueError("Expected UTC hour")
    return int(stamp)

def inventory(config):
    return {(t["slot"],t["mppt"]):t["kwp"] for t in topology_summary(config["topology"])["trackers"] if t["strings"]>0}

def predictions(history,expected,now,lead_band="all"):
    """Select the latest complete causal snapshot for each completed UTC hour."""
    if lead_band not in pf.LEAD_BANDS:raise ValueError("Invalid lead band")
    selected={}
    for snap in pf.history_at(history,now):
        issued=snap["issued_at"];cycle=snap.get("model_cycle")
        rows=snap.get("mppt_rows")
        if type(cycle) is not int or cycle%21600 or not math.isfinite(issued) or not cycle<=issued<=now or not isinstance(rows,list) or len(rows)>192:continue
        hours={};bad=set()
        for row in rows:
            if not isinstance(row,list) or len(row)!=5:continue
            slot,mppt,start,kwp,value=row
            if type(start) is not int or start%3600 or start+3600>now or not pf.lead_matches(issued,start,lead_band):continue
            if type(slot) is not int or type(mppt) is not int:continue
            key=(slot,mppt)
            x=number(value)
            if key not in expected or number(kwp)!=expected[key] or x is None:
                bad.add(start);continue
            h=hours.setdefault(start,{})
            if key in h:bad.add(start)
            h[key]=x
        for start,values in hours.items():
            if start in bad or values.keys()!=expected.keys():continue
            old=selected.get(start)
            if old is None or issued>old["issued_at"]:
                selected[start]={"issued_at":issued,"model_cycle":cycle,"values":values}
            elif issued==old["issued_at"] and values!=old["values"]:
                raise ValueError("Conflicting issued forecast")
    return selected

def actual_hours(reports,expected,now):
    """Accept only complete common MPPT hours from matching derived reports."""
    out={}
    for r in reports:
        if (r.get("schema")!="rakurs-mppt-daily-rollup-v1" or r.get("method")!="verified_mppt_power_integral_full_hour_v1"
            or r.get("physical_energy_verified") is not False or r.get("max_gap_seconds")!=120
            or not re.fullmatch("[0-9a-f]{64}",r.get("source_signature",""))):
            raise ValueError("Unexpected actual report")
        trackers=r["trackers"];keys=[(t["slot"],t["mppt"]) for t in trackers]
        if len(keys)!=len(expected) or len(set(keys))!=len(keys) or {k:number(t["kwp"]) for k,t in zip(keys,trackers)}!=expected:
            continue
        day=datetime.strptime(r["date"],"%Y-%m-%d").date()
        lo=int(datetime.combine(day,datetime.min.time(),ZONE).timestamp())
        end=int(datetime.combine(day+timedelta(days=1),datetime.min.time(),ZONE).timestamp())
        hi=utc_hour(r["window_end_utc"])
        if utc_hour(r["window_start_utc"])!=lo or not lo<hi<=end or len(r["hours"])!=(hi-lo)//3600:raise ValueError("Invalid actual axis")
        for i,h in enumerate(r["hours"]):
            start=utc_hour(h["start_utc"])
            if start!=lo+i*3600 or utc_hour(h["end_utc"])!=start+3600:raise ValueError("Invalid actual hour")
            if start+3600>now or h["common_kwh"] is None:continue
            vals=h["values_kwh"]
            if len(vals)!=len(keys):raise ValueError("Invalid actual values")
            values={k:number(v) for k,v in zip(keys,vals)}
            if any(v is None for v in values.values()) or number(h["common_kwh"]) is None or not math.isclose(sum(values.values()),number(h["common_kwh"]),rel_tol=1e-10,abs_tol=1e-12):
                raise ValueError("False common actual hour")
            if start in out:raise ValueError("Duplicate actual hour")
            out[start]={"signature":r["source_signature"],"values":values}
    return out

def metrics(pairs):
    n=len(pairs)
    if not n:return {"matched_hours":0,"actual_kwh":None,"forecast_kwh":None,"mae_kwh":None,"rmse_kwh":None,"bias_kwh":None,"wape_pct":None}
    actual=math.fsum(a for a,p in pairs);forecast=math.fsum(p for a,p in pairs)
    absolute=math.fsum(abs(p-a) for a,p in pairs)
    return {"matched_hours":n,"actual_kwh":actual,"forecast_kwh":forecast,"mae_kwh":absolute/n,
            "rmse_kwh":math.sqrt(math.fsum((p-a)**2 for a,p in pairs)/n),
            "bias_kwh":(forecast-actual)/n,"wape_pct":100*absolute/actual if actual>0 else None}

def evaluate(history,reports,expected,now,lead_band="all"):
    pred=predictions(history,expected,now,lead_band)
    actual=actual_hours(reports,expected,now)
    matched=sorted(pred.keys() & actual.keys())
    # Never pool different commissioned measurement signatures.
    groups={}
    for start in matched:groups.setdefault(actual[start]["signature"],[]).append(start)
    out=[]
    for signature,starts in groups.items():
        tracks=[]
        for key in sorted(expected):
            pairs=[(actual[s]["values"][key],pred[s]["values"][key]) for s in starts]
            tracks.append({"slot":key[0],"mppt":key[1],"kwp":expected[key],**metrics(pairs),
                           "daylight_pairs":sum(a>0 or p>0 for a,p in pairs)})
        site=metrics([(sum(actual[s]["values"].values()),sum(pred[s]["values"].values())) for s in starts])
        out.append({"source_signature":signature,"trackers":tracks,"site":site,
                    "local_days":len({datetime.fromtimestamp(s,ZONE).date() for s in starts})})
    return {"state":"available" if matched else "no_matched_hours","lead_band":lead_band,
            "forecast_hours":len(pred),"actual_common_hours":len(actual),"matched_hours":len(matched),
            "measurement_groups":out,"physical_energy_verified":False,"curtailment_verified":False,
            "geometry_identity_verified_for_actual":False,"calibration_applied":False,
            "calibration_state":"blocked_until_curtailment_and_geometry_evidence_and_independent_validation"}

def read_history(config,path=None):
    fd=os.open(path or pf.CACHE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"r",encoding="utf-8") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size>pf.MAX_CACHE_BYTES:raise ValueError("Invalid forecast cache")
        raw=json.load(f)
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    if raw.get("identity")!=identity:return []
    return raw.get("history",[])

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days",type=int,default=30)
    parser.add_argument("--lead-band",choices=tuple(pf.LEAD_BANDS),default="all")
    args=parser.parse_args()
    if not 1<=args.days<=30:parser.error("Days must be 1..30")
    if os.environ.get("RAKURS_DB_USER")!="rakurs_web" or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":
        raise ValueError("Explicit existing web reader and TLS required")
    now=time.time()
    config=pf.load_config()
    if not config or config.get("provider")!="noaa_gfs":
        print(json.dumps({"state":"noaa_not_configured","calibration_applied":False}));return
    try:history=read_history(config)
    except FileNotFoundError:history=[]
    expected=inventory(config)
    today=datetime.fromtimestamp(now,ZONE).date()
    first=today-timedelta(days=args.days-1)
    from .app import open_db,app,parallel_registered_devices
    db=open_db()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION READ ONLY")
            c.execute("SELECT /*+ MAX_EXECUTION_TIME(3000) */ local_day,report_json FROM "+TABLE+" WHERE local_day BETWEEN %s AND %s ORDER BY local_day LIMIT 31",(first,today))
            reports=[]
            for row in c.fetchall():
                r=json.loads(row["report_json"])
                if r["date"]!=row["local_day"].isoformat():raise ValueError("Actual date mismatch")
                reports.append(r)
        result=evaluate(history,reports,expected,now,args.lead_band)
        # Existing replay-guarded site materialization only. An unavailable
        # operating context cannot invalidate the independent accuracy report.
        from .mppt_operating_context import read_context
        from pymysql import MySQLError
        context={};devices=[];context_state={"state":"unavailable"}
        try:
            with app.app_context():
                devices=parallel_registered_devices()
            def query(sql,params=()):
                if not sql.startswith("SELECT "):raise ValueError("Expected read-only SELECT")
                with db.cursor() as c:
                    c.execute("SELECT /*+ MAX_EXECUTION_TIME(3000) */ "+sql[7:],params)
                    return list(c.fetchall())
            cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
            if first<today:
                context,context_state=read_context(query,devices,first,today,cutoff)
            else:context_state={"state":"no_completed_days"}
        except (MySQLError,ValueError,TypeError,KeyError,ArithmeticError,OSError) as exc:
            context_state={"state":"unavailable","error_type":type(exc).__name__}
    finally:
        try:db.rollback()
        finally:db.close()
    # Historical CAMS/NASA is a separate retrospective resource estimate, not
    # a NOAA forecast. Do local archive work after releasing the MySQL snapshot.
    from .mppt_historical_validation import historical_assessment
    result["historical_resource_validation"]=historical_assessment(config,reports,expected,now,operating_context=context)
    result["historical_resource_validation"]["operating_context_source"]=context_state
    from .mppt_field_evidence import run as field_evidence
    historical=result["historical_resource_validation"]
    starts=[s for group in historical["measurement_groups"]
            for s in group["operating_context"]["full_context_hour_starts_utc"]]
    try:
        historical["historical_operating_field_evidence"]=field_evidence(open_db,devices,starts)
    except (MySQLError,ValueError,TypeError,KeyError,ArithmeticError,OSError) as exc:
        historical["historical_operating_field_evidence"]={"state":"unavailable","error_type":type(exc).__name__,
            "curtailment_verified":False,"physical_calibration_eligible_hours":0}
    from .mppt_field_evidence import screen_comparison
    historical["constraint_screen"]=screen_comparison(historical)
    # Intermediate rows are for the exact join only; avoid duplicating the rolling window in the journal.
    for group in historical["measurement_groups"]:group.pop("daylight_comparison_hours",None)
    print(json.dumps(result,allow_nan=False,separators=(",",":")),flush=True)

if __name__=="__main__":main()
