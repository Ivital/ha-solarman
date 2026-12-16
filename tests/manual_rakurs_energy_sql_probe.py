#!/usr/bin/env python3
"""Bounded read-only SQL diagnostics against the installed RAKURS application.

Uses the existing service identity and TLS policy. No credentials or SQL
connection strings are printed. Session-only read-only and timeout settings.
No application routes, authentication writes, archive mutations or Modbus IO.
"""
from datetime import datetime, timedelta
from decimal import Decimal
from time import perf_counter
import json
import sys
from standalone import app as m

def emit(event, **values):
    print(event, json.dumps(values, default=str, ensure_ascii=False), flush=True)

def timed(name, fn, **meta):
    begin=perf_counter()
    try:
        result=fn()
        emit("SQL_RESULT", name=name, elapsed_ms=round((perf_counter()-begin)*1000,1),
             state="ok", result=result, **meta)
        return True,result
    except Exception as exc:
        emit("SQL_RESULT", name=name, elapsed_ms=round((perf_counter()-begin)*1000,1),
             state="error", error_type=type(exc).__name__,
             mysql_errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None,
             error=str(exc)[:220], **meta)
        return False,None

def plan_summary(value):
    found=[]
    def walk(x):
        if isinstance(x,dict):
            if "table_name" in x:
                found.append({k:x[k] for k in ("table_name","access_type","possible_keys","key",
                  "used_key_parts","rows_examined_per_scan","rows_produced_per_join","filtered") if k in x})
            for v in x.values():walk(v)
        elif isinstance(x,list):
            for v in x:walk(v)
    walk(value)
    return found

def session_query(sql,params=(),explain=False):
    with m.app.app_context():
        db=m.conn()
        with db.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("SET SESSION max_execution_time=4500")
            if explain:
                cur.execute("EXPLAIN FORMAT=JSON "+sql,params)
                return plan_summary(json.loads(next(iter(cur.fetchone().values()))))
            cur.execute(sql,params)
            return list(cur.fetchall())

def probe(name,sql,params,slot=None):
    timed(name+":plan",lambda:session_query(sql,params,True),slot=slot)
    return timed(name,lambda:session_query(sql,params),slot=slot)

MARKS=",".join("%s" for _ in m.ENERGY_COUNTERS)
ORIGINAL=(
    "WITH ordered AS ("
    "SELECT s.signal_key,s.unit,m.observed_at_utc,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS value_decimal,"
    "LAG(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS prev,"
    "FIRST_VALUE(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS opening_value,"
    "ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY m.observed_at_utc DESC) AS last_rank "
    "FROM rakurs_signals s JOIN rakurs_samples m ON m.signal_id=s.id "
    "WHERE m.device_id=%s AND s.signal_key IN ("+MARKS+") "
    "AND m.observed_at_utc BETWEEN %s AND %s) "
    "SELECT signal_key,unit,COUNT(*) AS samples,COUNT(value_decimal) AS valid_samples,MIN(observed_at_utc) AS first_at,"
    "MAX(observed_at_utc) AS last_at,MAX(CASE WHEN last_rank=1 THEN value_decimal END) AS closing_value,"
    "MAX(opening_value) AS opening_value,SUM(CASE WHEN prev>value_decimal THEN 1 ELSE 0 END) AS decreases "
    "FROM ordered GROUP BY signal_key,unit")
INDEXED=ORIGINAL.replace("rakurs_signals s JOIN rakurs_samples m ON",
                         "rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) ON")
LATEST="SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples WHERE device_id=%s"
INDEXED_LATEST=(
    "SELECT MAX(observed_at_utc) AS stamp FROM ("
    "SELECT (SELECT m.observed_at_utc FROM rakurs_samples m FORCE INDEX (PRIMARY) "
    "WHERE m.device_id=%s AND m.signal_id=s.id "
    "ORDER BY m.observed_at_utc DESC LIMIT 1) AS observed_at_utc "
    "FROM rakurs_signals s) AS latest_by_signal")

def daily_probe(device,start,end,slot):
    original_rows=m.rows
    def observed_rows(sql,params=()):
        # Call the installed daily query verbatim and expose only its
        # date/decimal evidence to diagnose the validation error.
        bounds=[params[i:i+3] for i in range(0,len(params)-2,3)]
        cut=params[-1]
        emit("DAILY_QUERY_BOUNDS",slot=slot,start=start,end=end,cutoff=cut,bounds=bounds)
        timed("daily_pv:plan",lambda:session_query(sql,params,True),slot=slot)
        ok,result=timed("daily_pv:raw",lambda:session_query(sql,params),slot=slot)
        if not ok:raise RuntimeError("Daily SQL failed; see SQL_RESULT")
        by_day={d:(lo,hi) for d,lo,hi in bounds}
        for item in result:
            raw=item.get("reading")
            if raw is None:continue
            try:
                data=json.loads(raw) if isinstance(raw,str) else raw
                value=Decimal(str(data["value"]))
                stamp=datetime.fromisoformat(data["observed_at"])
                lo,hi=by_day[item["day"]]
                emit("DAILY_VALIDATION",slot=slot,day=item["day"],value=value,stamp=stamp,
                     lower=lo,upper=hi,cutoff=cut,finite=value.is_finite(),
                     nonnegative=value.is_finite() and value>=0,
                     lower_ok=lo<=stamp,upper_ok=stamp<hi,cutoff_ok=stamp<=cut)
            except Exception as exc:
                emit("DAILY_PARSE_ERROR",slot=slot,day=item["day"],raw=raw,error=str(exc)[:200])
        return result
    m.rows=observed_rows
    try:
        timed("daily_pv:installed_validation",
              lambda:m.daily_pv_readings(device,start,end,details=True),slot=slot)
    finally:m.rows=original_rows

def main():
    emit("AUDIT_SCOPE",module=m.__file__,max_statement_ms=4500,
         note="Reconstructed 24-hour range near the observed failure; exact browser range was not logged.")
    with m.app.app_context():
        devices=m.parallel_registered_devices()
    if sorted(int(d["slot_no"]) for d in devices)!=[1,2]:
        raise RuntimeError("Expected two registered inverter slots")
    for table in ("rakurs_samples","rakurs_signals"):
        ok,data=timed("indexes:"+table,lambda:session_query("SHOW INDEX FROM "+table))
    timed("mysql_version",lambda:session_query("SELECT VERSION() AS version"))
    end=datetime.fromisoformat("2026-12-16T15:49:41.894999")
    start=end-timedelta(hours=24)
    for d in sorted(devices,key=lambda x:x["slot_no"]):
        slot=int(d["slot_no"]);device=d["id"]
        args=(device,)+m.ENERGY_COUNTERS+(start,end)
        ok,a=probe("latest_original",LATEST,(device,),slot)
        ko,b=probe("latest_indexed",INDEXED_LATEST,(device,),slot)
        emit("LATEST_EQUIVALENCE",slot=slot,equal=(a==b) if ok and ko else None)
        ok,a=probe("counters_original",ORIGINAL,args,slot)
        ko,b=probe("counters_indexed",INDEXED,args,slot)
        def canonical(rows):return sorted(rows,key=lambda r:(r["signal_key"],r["unit"]))
        emit("COUNTER_EQUIVALENCE",slot=slot,equal=(canonical(a)==canonical(b)) if ok and ko else None)
        daily_probe(device,start,end,slot)
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0\nRAKURS_ENERGY_SQL_PROBE=COMPLETE",flush=True)

if __name__=="__main__":
    main()
