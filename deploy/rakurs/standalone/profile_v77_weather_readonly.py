#!/usr/bin/env python3
"""V77 audit only: full expected UTC archive coverage and causal PV matching.
Run as rakurs with the installed V76 app. No provider requests, cache updates,
SQL data writes, service restarts or Modbus access. Never emit secrets or samples.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
from zoneinfo import ZoneInfo

UTC=timezone.utc


def emit(kind, value):
    print(json.dumps({"kind":kind, **value}, ensure_ascii=False, sort_keys=True), flush=True)


def missing_runs(stamps):
    """Compact missing UTC hours into inclusive ranges."""
    runs=[]
    for t in stamps:
        if runs and t==runs[-1][1]+3600:
            runs[-1][1]=t
        else:
            runs.append([t,t])
    return runs


def archive_audit(nasa, ws, source, path, table, columns, first, last, site):
    lo=nasa.utc_day_start(first)
    hi=nasa.utc_day_start(last+timedelta(days=1))
    fields=("rows",*columns)
    expected=(hi-lo)//3600
    if not 0<expected<=3*366*24:
        raise ValueError("Invalid audit horizon")
    for attempt in range(3):
        try:
            identity=ws.archive_identity(path)
            con=nasa.connect_read(path)
            try:
                if site is not None:
                    nasa.verify_site(con,site)
                bounds=con.execute("SELECT count(*),min(stamp),max(stamp) FROM "+table).fetchone()
                actual={}
                for row in con.execute("SELECT stamp,"+",".join(c+" IS NOT NULL" for c in columns)
                                       +" FROM "+table+" WHERE stamp>=? AND stamp<? ORDER BY stamp",(lo,hi)):
                    actual[row[0]]=row[1:]
                misaligned=sum(1 for t in actual if type(t) is not int or t%3600)
                reliability=None
                if table=="solar":
                    reliability=dict(zip(("zero","partial","full","invalid"),con.execute(
                        "SELECT count(CASE WHEN reliability=0 THEN 1 END),"
                        "count(CASE WHEN reliability>0 AND reliability<1 THEN 1 END),"
                        "count(CASE WHEN reliability=1 THEN 1 END),"
                        "count(CASE WHEN reliability<0 OR reliability>1 OR reliability IS NULL THEN 1 END)"
                        " FROM solar WHERE stamp>=? AND stamp<?",(lo,hi)).fetchone()))
            finally:
                con.close()
            if ws.archive_identity(path)!=identity:
                continue
            monthly=defaultdict(Counter)
            missing={k:[] for k in fields}
            for t in range(lo,hi,3600):
                month=datetime.fromtimestamp(t,UTC).strftime("%Y-%m")
                monthly[month]["expected"]+=1
                flags=actual.get(t)
                for k,ok in zip(fields,(False,)*len(fields) if flags is None else (True,*flags)):
                    if ok:monthly[month][k]+=1
                    else:missing[k].append(t)
            emit("archive_summary",{"source":source,"first_expected":nasa.iso(lo),"last_expected":nasa.iso(hi-3600),
                "expected_hours":expected,"archive_rows_all":bounds[0],
                "first_stored":nasa.iso(bounds[1]) if bounds[1] is not None else None,
                "last_stored":nasa.iso(bounds[2]) if bounds[2] is not None else None,
                "misaligned_rows_in_window":misaligned,"site_verified":site is not None,
                "reliability":reliability,"fields":{k:{"missing":len(v),"available":expected-len(v)} for k,v in missing.items()}})
            for month,counts in sorted(monthly.items()):
                emit("archive_month",{"source":source,"month":month,"expected":counts["expected"],
                    "missing":{k:counts["expected"]-counts[k] for k in fields}})
            for k,values in missing.items():
                runs=missing_runs(values)
                emit("archive_gaps",{"source":source,"field":k,"total_runs":len(runs),
                    "largest_12":[{"first":nasa.iso(a),"last":nasa.iso(b),"hours":(b-a)//3600+1}
                        for a,b in sorted(runs,key=lambda r:(-(r[1]-r[0]),r[0]))[:12]]})
            return True
        except FileNotFoundError:
            emit("archive_unavailable",{"source":source,"reason":"not_imported"})
            return False
        except (OSError,ValueError,sqlite3.Error,TypeError,KeyError,OverflowError):
            emit("archive_unavailable",{"source":source,"reason":"read_or_identity_error"})
            return False
    emit("archive_unavailable",{"source":source,"reason":"concurrent_publication"})
    return False


def main():
    from standalone import app as m
    from standalone import weather_history as nasa, solar_resource as cams
    from standalone import weather_status as ws, solar_forecast as met, pv_forecast as pv
    from standalone import weather_run

    if os.environ.get("RAKURS_DB_USER")!="rakurs_web" or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":
        raise SystemExit("STOP: dedicated web account and mandatory TLS required")
    now=datetime.now(UTC)
    site=None
    try:
        site=met.load_config()
        emit("site",{"state":"configured" if site else "not_configured"})
    except (OSError,ValueError,TypeError,KeyError):
        emit("site",{"state":"configuration_error"})
    results=[]
    for source,path,table,cols,lag in (
        ("NASA",nasa.DB,"weather",nasa.COLS,8),("CAMS",cams.DB,"solar",cams.COLS,1)):
        results.append(archive_audit(nasa,ws,source,path,table,cols,nasa.FIRST-timedelta(days=1),
                                    now.date()-timedelta(days=lag),site))
    emit("weather_jobs",{"jobs":{k:weather_run.read_receipt(k,now) for k in weather_run.KINDS}})
    emit("met_cache",ws.forecast_cache_status(now.timestamp()))
    emit("pv_readiness",pv.forecast_readiness())
    state,predictions,details=pv.forecast_history_details(now.timestamp())
    emit("pv_history",{"state":state,"diagnostics":details})
    # Audit every local day overlapping the retained seven-day history,
    # including today. Count strict full windows independently of forecasts.
    today=now.astimezone(ZoneInfo("Europe/Kyiv")).date()
    with m.app.test_request_context():
        db=m.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION max_execution_time=10000")
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                cur.execute("SELECT CURRENT_USER() AS account")
                if cur.fetchone()["account"].split("@",1)[0]!="rakurs_web":
                    raise SystemExit("STOP: unexpected database account")
                cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                if not cur.fetchone()["Value"]:
                    raise SystemExit("STOP: TLS not negotiated")
            devices=m.parallel_registered_devices()
            if [int(d["slot_no"]) for d in devices]!=[1,2]:
                raise SystemExit("STOP: expected two registered slots")
            totals={1:Counter(),2:Counter()}
            for offset in range(7,-1,-1):
                day=today-timedelta(days=offset)
                buckets=m.profile_bounds(datetime.combine(day,datetime.min.time()),"day")
                for d in devices:
                    slot=int(d["slot_no"])
                    rows={int(r["bucket"]):r for r in m.hourly_counter_rows(d["id"],["pv_energy_total"],buckets)}
                    counts=Counter()
                    reasons=Counter()
                    for i,(lo,hi,*_) in enumerate(buckets):
                        if hi.replace(tzinfo=UTC)>now:continue
                        counts["completed_hours"]+=1
                        pred=(slot,int(lo.replace(tzinfo=UTC).timestamp())) in predictions
                        reading=m.profile_reading(rows.get(i),lo,hi)
                        window=m.counter_window(reading)
                        full=reading["status"]=="full" and window is not None and window[:2]==(lo,hi)
                        if full:counts["full_archive_hours"]+=1
                        if pred:counts["forecast_hours"]+=1
                        if pred and full:counts["matched_hours"]+=1
                        if pred and not full:reasons[reading["status"] if reading["status"]!="full" else "invalid_window"]+=1
                        counts["archive_"+reading["status"]]+=1
                    totals[slot].update(counts)
                    emit("pv_day",{"date":day.isoformat(),"slot":slot,"counts":dict(counts),"unmatched_forecast_reasons":dict(reasons)})
            emit("pv_totals",{"slots":[{"slot":s,**totals[s]} for s in (1,2)],"archive_provenance_verified":False})
        finally:
            db.rollback()
    emit("audit_result",{"archive_reads_complete":all(results),"mysql_readonly":True,
        "provider_requests":0,"modbus_commands":0,"mysql_data_writes":0})
    print("RAKURS_V77_WEATHER_AUDIT=COMPLETE")


if __name__=="__main__":
    main()
