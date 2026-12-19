"""V98.1 server acceptance. Args: candidate app.py, completed Kyiv day.
Calls actual view functions in isolated Flask request contexts, not HTTP auth.
No Modbus, network weather refresh, or archive writes.
"""
import ast
import json
import sys
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic

from standalone import app as web, grid_load_blueprint as grid_load_routes, battery_blueprint as battery_routes, weather_pv_blueprint as weather_pv_routes, parallel_blueprint as parallel_routes
from standalone.common_load_profile import validated_hours, METHOD
from standalone.energy_period_rollup import utc_midnight, utc_value, validate_report

def emit(label, value):
    print(label,json.dumps(value,default=str,ensure_ascii=False),flush=True)

def extract(path,query,devices):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"))
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="hourly_balance")
    node.decorator_list=[]
    ns=dict(vars(web))
    ns.update(rows=query,parallel_registered_devices=lambda:devices)
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),"exec"),ns)
    return ns["hourly_balance"]

def invoke(fn,path,args):
    started=monotonic()
    with web.app.test_request_context(path,query_string=args):
        response=fn()
        assert response.status_code==200,(path,response.status_code)
        data=response.get_json()
        assert isinstance(data,dict),path
        emit("VIEW",{"path":path,"elapsed_ms":round((monotonic()-started)*1000,2),
                     "bytes":len(response.get_data()),"state":data.get("state"),
                     "reason":data.get("reason"),"db_reads":web.g.get("db_read_count",0)})
        return data

def main():
    candidate=Path(sys.argv[1])
    day=date.fromisoformat(sys.argv[2])
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    base=Path(web.__file__)
    started=monotonic()
    original_open=web.open_db
    def read_only_open():
        db=original_open()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            return db
        except BaseException:
            db.close()
            raise
    web.open_db=read_only_open
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    assert [(d["id"],d["slot_no"]) for d in devices]==[(1,1),(2,2)]
    db=read_only_open()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            assert sql.startswith(("SELECT ","WITH "))
            with db.cursor() as cur:
                cur.execute(sql,args)
                return list(cur.fetchall())
        # Shadow tables only within SELECT. Monotone bad-quality input would
        # previously produce a plausible but untrustworthy energy increment.
        samples=[]
        for delta in (0,1):
            start=lo-timedelta(days=delta)
            for did,sid in ((1,1),(2,1),(1,2)):
                for minute,value in ((10,0),(20,1),(30,2)):
                    quality="bad" if not delta and did==1 and minute==20 else "good"
                    samples.append((did,sid,start+timedelta(minutes=minute),value,quality))
            for minute in (10,20):
                samples.append((1,2,start+timedelta(hours=1,minutes=minute),0,"good"))
        prefix=("WITH rakurs_signals AS (SELECT 1 AS id,'pv_energy_total' AS signal_key,'kWh' AS unit "
                "UNION ALL SELECT 2,'load_energy_total','kWh'), rakurs_samples AS ("+
                " UNION ALL ".join("SELECT %s AS device_id,%s AS signal_id,CAST(%s AS DATETIME(6)) AS observed_at_utc,"
                "CAST(%s AS DECIMAL(24,9)) AS value_decimal,%s AS quality" for _ in samples)+") ")
        params=tuple(v for row in samples for v in row)
        def fixture_query(sql,args=()):
            return query(prefix+sql,params+tuple(args))
        args={"day":day.isoformat(),"compare":"1"}
        before=invoke(extract(base,fixture_query,devices),"/api/v1/energy/hourly",args)
        after=invoke(extract(candidate,fixture_query,devices),"/api/v1/energy/hourly",args)
        assert Decimal(before["hours"][0]["channels"]["pv1"]["value"])==2
        for key in ("pv1","load_energy_total"):
            assert after["hours"][0]["channels"][key]["status"]=="invalid"
            assert after["hours"][0]["channels"][key]["value"] is None
        assert Decimal(after["hours"][0]["channels"]["pv2"]["value"])==2
        assert Decimal(after["hours"][1]["channels"]["load_energy_total"]["value"])==0
        assert "pv" not in after["hours"][0]["comparison"]
        assert "load_energy_total" not in after["hours"][0]["comparison"]
        emit("HOURLY_QUALITY_FIXTURE","PASS")
        args={"day":day.isoformat()}
        a=invoke(extract(base,query,devices),"/api/v1/energy/hourly",args)
        b=invoke(extract(candidate,query,devices),"/api/v1/energy/hourly",args)
        assert a==b,"Completed good-quality archive changed"
        assert len(b["hours"])==int((hi-lo).total_seconds()/3600)
        emit("HOURLY_ARCHIVE_PARITY",len(b["hours"]))
        # The derived table already exists; no migrations or manual imports.
        records=query("SELECT local_day,snapshot_utc,window_end_utc,source_signature,report_json "
                      "FROM rakurs_energy_daily_rollups WHERE local_day >= %s AND local_day <= %s "
                      "ORDER BY local_day LIMIT 30",(day-timedelta(days=28),day+timedelta(days=1)))
        summaries=[]
        for r in records:
            d=r["local_day"]
            report=json.loads(r["report_json"])
            start=utc_midnight(d)
            end=min(utc_midnight(d+timedelta(days=1)),r["snapshot_utc"])
            sig,last,covered,_=validate_report(report,start,end)
            assert sig==r["source_signature"] and last==r["window_end_utc"]
            hours=validated_hours(report["load_profile"],start,last) if "load_profile" in report else []
            summaries.append({"day":d,"snapshot":r["snapshot_utc"],"source_signature":sig,
                              "profile_present":"load_profile" in report,"hours":len(hours),
                              "complete_day":last==utc_midnight(d+timedelta(days=1)),
                              "covered_seconds":covered})
        emit("PERSISTED_ROLLUPS",summaries)
    finally:
        try:
            db.rollback()
        finally:
            db.close()
    iso=lambda t:t.isoformat(timespec="microseconds")+"Z"
    params={"date":day.isoformat(),"period":"day"}
    dargs={"day":day.isoformat()}
    ranges={"start":iso(lo),"end":iso(hi)}
    checks=0
    def run(fn,path,args):
        nonlocal checks
        result=invoke(fn,path,args)
        checks+=1
        return result
    snapshot=run(parallel_routes.parallel_snapshot,"/api/v1/parallel/snapshot",{"paired":"1"})
    assert len(snapshot["devices"])==2 and snapshot["aggregation_verified"] is False
    emit("PAIRED_STATE",snapshot.get("paired_snapshot",{}).get("state"))
    for d in devices:
        args={"device":d["device_key"]}
        fields=run(parallel_routes.parallel_device_modbus,"/api/v1/parallel/modbus-fields",args)
        c=fields["coverage"]
        assert c["catalog"]==624 and c["active"]==c["verified"]==({1:215,2:202}[d["id"]])
        assert c["active_without_evidence"]==0
        emit("MODBUS_COVERAGE",{"slot":d["slot_no"],**c})
    load=run(grid_load_routes.load_profile,"/api/v1/load/profile",{**dargs,"net":"1"})
    assert load["method"]==METHOD and load["state"]=="estimated"
    assert load["aggregation_verified"] is False and load["estimated"] is True
    assert len(load["frames"])==int((hi-lo).total_seconds()/300)
    assert all((f["v"][0] is not None)==(f["state"]=="full") and f["v"][1:]==[None,None,None] for f in load["frames"])
    emit("COMMON_PROFILE",{"states":Counter(f["state"] for f in load["frames"]),
         "historical_profile_days":load["historical_profile_days"],"week_cells":len(load["hours"]),
         "reference_hours":len(load["band"])})
    grid=run(grid_load_routes.grid_day,"/api/v1/grid/day",dargs)
    assert all(len(f["v"])==6 for f in grid["frames"])
    assert all(0<=i<len(grid["frames"]) for i in grid["plot"])
    assert grid["peak"] is None or 0<=grid["peak"]<len(grid["frames"])
    cells=run(battery_routes.battery_history,"/api/v1/bms/history",ranges)
    assert "peak" in cells
    solar=run(weather_pv_routes.solar_calendar,"/api/v1/solar/calendar",{"month":day.strftime("%Y-%m")})
    assert "days" in solar and "kwp" in solar
    energy=run(grid_load_routes.energy_profile,"/api/v1/energy/profile",params)
    assert len(energy["buckets"])==int((hi-lo).total_seconds()/3600)
    assert energy["aggregation_verified"] is False
    balance=run(grid_load_routes.energy_balance,"/api/v1/energy/balance",params)
    battery=run(battery_routes.battery_analytics,"/api/v1/battery/analytics",{**params,"net":"1","compare":"1"})
    assert battery["common_energy_estimate"]["state"]=="estimated"
    assert battery["common_energy_estimate"]["aggregation_verified"] is False
    emit("ACCEPTANCE_SUMMARY",{"view_checks":checks,"elapsed_seconds":round(monotonic()-started,3),
         "persisted_profile_days":sum(r["profile_present"] for r in summaries)})
    print("V98_1_SERVER_ACCEPTANCE=PASS",flush=True)

if __name__=="__main__":
    main()
