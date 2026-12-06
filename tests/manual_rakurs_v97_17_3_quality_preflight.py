"""Manual acceptance: active app.py, staged app.py, YYYY-MM-DD.
No fixture writes: shadow source tables with SELECT-only CTEs on the same
read-only MySQL session. Counter quality is fail-closed per window.
"""
import ast
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic

from standalone import app as web

COUNTERS=("profile_counter_rows","calendar_counter_batch_rows","hourly_counter_rows",
          "hourly_counter_batch_rows","hourly_counter_segment_rows")
BATTERY=("hourly_battery_sample_rows","battery_sample_rows")
ROUTES=("load_profile","grid_day","battery_history","daily_pv_readings","energy","solar_calendar")
NAMES=set(COUNTERS+BATTERY+ROUTES)


def emit(label,data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)


def namespace(path,query):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"))
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in NAMES]
    assert len(nodes)==len(NAMES)
    for node in nodes:
        node.decorator_list=[]
    ns=dict(vars(web))
    ns.update(rows=query,one=lambda sql,args=():next(iter(query(sql,args)),None))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),"exec"),ns)
    return ns


def calls(ns,buckets,keys):
    req=[(1,keys),(2,keys)]
    return [
        (COUNTERS[0],ns[COUNTERS[0]](1,keys,buckets)),
        (COUNTERS[1],ns[COUNTERS[1]](req,buckets)),
        (COUNTERS[2],ns[COUNTERS[2]](1,keys,buckets)),
        (COUNTERS[3],ns[COUNTERS[3]](req,buckets)),
        (COUNTERS[4],ns[COUNTERS[4]]([(1,keys,0),(2,keys,0)],buckets)),
        (BATTERY[0],ns[BATTERY[0]](1,buckets)),
        (BATTERY[1],ns[BATTERY[1]](1,buckets)),
    ]


def fixture(query,old_path,new_path,buckets):
    lo,hi,_,_=buckets[0]
    keys=("load_energy_total","pv_energy_total","grid_import_total","grid_export_total",
          "battery_charge_total","battery_discharge_total")
    catalog=keys+("battery_soc",)
    signal_sql=" UNION ALL ".join("SELECT %s AS id,%s AS signal_key,%s AS unit" for _ in catalog)
    signal_args=tuple(v for i,k in enumerate(catalog,1) for v in (i,k,"%" if k=="battery_soc" else "kWh"))
    records=[]
    definitions=[
        [(0,"good"),(99,"bad"),(2,"good")],
        [(0,"good"),(1,"good"),(2,"good")],
        [(0,"good"),(-1,"good"),(2,"good")],
        [(3,"good"),(1,"good"),(2,"good")],
        [(0,"good"),(1,None),(2,"good")],
        [(0,"good"),(None,"good"),(2,"good")],
        [(0,"good"),(99,"bad"),(20,"good")],
    ]
    for sid,values in enumerate(definitions,1):
        for i,(v,q) in enumerate(values):
            records.append((1,sid,lo+timedelta(minutes=10+10*i),v,q))
    sample_sql=" UNION ALL ".join("SELECT %s AS device_id,%s AS signal_id,CAST(%s AS DATETIME(6)) AS observed_at_utc,CAST(%s AS DECIMAL(24,9)) AS value_decimal,%s AS quality" for _ in records)
    prefix="WITH rakurs_signals AS ("+signal_sql+"), rakurs_samples AS ("+sample_sql+")"
    prefix_args=signal_args+tuple(v for r in records for v in r)
    def run(sql,args=()):
        assert sql.startswith(("WITH ","SELECT "))
        return query(prefix+(", "+sql[5:] if sql.startswith("WITH ") else " "+sql),prefix_args+tuple(args))
    ns=namespace(new_path,run)
    expected=dict(zip(keys,("invalid","partial","invalid","reset","invalid","invalid")))
    for name,rows in calls(ns,buckets[:1],keys):
        if name in COUNTERS:
            result={r["signal_key"]:web.profile_reading(r,lo,hi) for r in rows}
            assert {k:r["status"] for k,r in result.items()}==expected,(name,result)
            assert result["pv_energy_total"]["value"]==Decimal(2)
            assert all(result[k]["value"] is None for k in keys if k!="pv_energy_total")
            assert all(r["n"]==3 for r in rows)
        else:
            assert len(rows)==1
            stat=web.battery_statistics(rows)
            assert stat["samples"]==3 and stat["valid_samples"]==2
            assert stat["invalid_samples"]==1 and stat["min"]==0 and stat["max"]==20 and stat["mean"]==10
        emit("FIXTURE_PASS",name)
    ns["selected_overview_device_id"]=lambda:1
    def iso(t):
        return t.isoformat(timespec="microseconds")+"Z"
    with web.app.test_request_context("/api/v1/energy",query_string={"period":"range","start":iso(lo),"end":iso(hi)}):
        data=ns["energy"]().get_json()
        result={r["key"]:r for r in data["counters"]}
        assert set(result)==set(keys)
        assert Decimal(str(result["pv_energy_total"]["value"]))==2
        assert all(result[k]["value"] is None for k in keys if k!="pv_energy_total")
        emit("FIXTURE_PASS","energy")
    # Confirm scope of the remaining SQL guards without executing large historical ranges.
    source=ast.parse(Path(new_path).read_text(encoding="utf-8"))
    for node in source.body:
        if isinstance(node,ast.FunctionDef) and node.name in {"load_profile","grid_day","battery_history","daily_pv_readings","solar_calendar"}:
            assert any(isinstance(n,ast.Constant) and isinstance(n.value,str) and "m.quality='good'" in n.value for n in ast.walk(node)),node.name
            emit("SQL_GUARD_PRESENT",node.name)


def main():
    old_path,new_path,day_text=sys.argv[1:]
    buckets=web.profile_bounds(datetime.strptime(day_text,"%Y-%m-%d"),"day")
    db=web.open_db()
    timings=[]
    started=monotonic()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            assert sql.startswith(("WITH ","SELECT "))
            t=monotonic()
            with db.cursor() as cur:
                cur.execute(sql,args)
                result=list(cur.fetchall())
            timings.append((monotonic()-t)*1000)
            return result
        fixture(query,old_path,new_path,buckets)
        old,new=namespace(old_path,query),namespace(new_path,query)
        keys=tuple(web.ENERGY_COUNTERS)
        left=calls(old,buckets,keys)
        right=calls(new,buckets,keys)
        def ordered(rows):
            return sorted(rows,key=lambda r:(r.get("device_id",1),r["bucket"],r["signal_key"]))
        for (name,a),(other,b) in zip(left,right):
            assert name==other and a and ordered(a)==ordered(b),name
            emit("REAL_ARCHIVE_PARITY",{"function":name,"rows":len(a)})
        emit("PERFORMANCE",{"selects":len(timings),"max_sql_ms":round(max(timings),3),
                            "elapsed_seconds":round(monotonic()-started,3)})
        print("V97_17_3_QUALITY_PREFLIGHT=PASS",flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()


if __name__=="__main__":
    main()
