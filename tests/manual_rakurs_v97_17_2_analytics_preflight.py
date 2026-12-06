"""Manual read-only preflight. Args: active app.py, candidate app.py, YYYY-MM-DD.

Exercises actual SQL selection, report functions and endpoint limit contracts.
Synthetic dense replay never writes into the archive.
"""
import ast
import json
import resource
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from decimal import Decimal

from standalone import app as web


def emit(label, data):
    print(label, json.dumps(data, default=str, ensure_ascii=False), flush=True)


def namespace(path, query):
    names = {"analytics_sample_rows", "inverter_analytics", "parallel_anomalies",
             "anomaly_sample_rows"}
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            node.decorator_list = []
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and
                t.id == "INVERTER_ANALYTICS_LIMIT" for t in node.targets):
            nodes.append(node)
    assert len(nodes) == 5
    ns = dict(vars(web))
    ns["rows"] = query
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns


def quality_fixture(candidate, start, end):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
        CREATE TABLE rakurs_signals(id INTEGER,signal_key TEXT,unit TEXT);
        CREATE TABLE rakurs_samples(device_id INTEGER,signal_id INTEGER,
            observed_at_utc TEXT,value_decimal NUMERIC,quality TEXT);
        INSERT INTO rakurs_signals VALUES(1,'pv_power','kW');
        """)
        for i, quality, value in ((1,"good",0),(2,"bad",99),(3,None,77),(4,"good",2)):
            db.execute("INSERT INTO rakurs_samples VALUES(1,1,?,?,?)",
                       ((start+timedelta(seconds=i)).isoformat(),value,quality))
        def query(sql,args=()):
            args=tuple(v.isoformat() if isinstance(v,datetime) else v for v in args)
            sql=sql.replace("STRAIGHT_JOIN","JOIN").replace("%s","?")
            return [dict(r) for r in db.execute(sql,args)]
        ns=namespace(candidate,query)
        devices=[{"id":1,"slot_no":1,"device_key":"fixture"}]
        for flags in ({},{"legacy":True},{"v74":True}):
            rows=ns["analytics_sample_rows"](devices,("pv_power",),start,end,**flags)
            assert [r["v"] for r in rows]==[0,None,None,2], rows
            for r in rows:
                r["t"]=datetime.fromisoformat(r["t"])
            report=web.inverter_analytics_report(rows,devices,start,end)
            assert report["invalid_samples"]==2
            assert report["inverters"][0]["pv"]["count"]==2
            assert report["inverters"][0]["pv"]["max"]==Decimal(2)
        ns["INVERTER_ANALYTICS_LIMIT"]=2
        assert len(ns["analytics_sample_rows"](devices,("pv_power",),start,end))==3
        emit("QUALITY_AND_LIMIT_FIXTURE","PASS")
    finally:
        db.close()


def main():
    old_path,new_path,day_text=sys.argv[1:]
    day=datetime.strptime(day_text,"%Y-%m-%d")
    buckets=web.profile_bounds(day,"day")
    start,end=buckets[0][0],buckets[-1][1]
    quality_fixture(new_path,start,end)
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    assert {d["id"] for d in devices}=={1,2}
    profile={"period":"day","date":day_text,"sources":{},"buckets":[
        {"start":lo,"end":hi,"label":label,"local_key":key,"channels":{}}
        for lo,hi,label,key in buckets]}
    # Counter analysis is deliberately excluded from this scoped comparison.
    # The real sample rows and sample diagnostics are not simulated.
    db=web.open_db()
    timings=[]
    started=monotonic()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            assert sql.startswith("SELECT ")
            t=monotonic()
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME(5000) */ "+sql[7:],args)
                result=list(cur.fetchall())
            timings.append((monotonic()-t)*1000)
            return result
        old,new=namespace(old_path,query),namespace(new_path,query)
        assert old["INVERTER_ANALYTICS_LIMIT"]==100000
        assert new["INVERTER_ANALYTICS_LIMIT"]==200000
        for name,keys in (("inverter",web.INVERTER_ANALYTICS_KEYS),
                          ("anomaly",web.ANOMALY_SAMPLE_KEYS)):
            a=old["analytics_sample_rows"](devices,keys,start,end)
            b=new["analytics_sample_rows"](devices,keys,start,end)
            assert 0<len(a)==len(b)<=100000
            def key(r):
                return r["device_id"],r["signal_key"],r["t"]
            assert sorted(a,key=key)==sorted(b,key=key),name
            if name=="inverter":
                left=web.inverter_analytics_report(a,devices,start,end)
                right=web.inverter_analytics_report(b,devices,start,end)
            else:
                left=web.anomaly_report(profile,devices,a,[])
                right=web.anomaly_report(profile,devices,b,[])
            assert left==right,name
            emit("REAL_ARCHIVE_PARITY",{"module":name,"rows":len(b),"state":right["state"],
                "invalid_samples":right["invalid_samples"]})
            del a,left,right
        # 3x replay on original timestamps plus tiny deterministic shifts.
        # Verify no duplicate device/signal/timestamp and no invented boundary.
        dense=[dict(r,t=r["t"]+timedelta(microseconds=i)) for i in range(3) for r in b]
        assert 100000<len(dense)<=new["INVERTER_ANALYTICS_LIMIT"]
        assert len({(r["device_id"],r["signal_key"],r["t"]) for r in dense})==len(dense)
        assert all(start<=r["t"]<end for r in dense)
        del b
        dense.sort(key=lambda r:r["t"])
        inv=[r for r in dense if r["signal_key"] in web.INVERTER_ANALYTICS_KEYS]
        for name,rows in (("inverter",inv),("anomaly",dense)):
            t=monotonic()
            if name=="inverter":
                result=web.inverter_analytics_report(rows,devices,start,end)
                assert result["state"]=="available"
            else:
                result=web.anomaly_report(profile,devices,rows,[])
                assert result["sample_state"]=="available"
                assert result["evaluated"]["sample_quality"]==len(rows)
            emit("DENSE_SYNTHETIC",{"module":name,"rows":len(rows),
                "elapsed_seconds":round(monotonic()-t,3),"invalid":result["invalid_samples"],
                "process_peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})
        # Exercise actual route-level overflow without DB reads. Never
        # compute statistics over the over-limit sentinel list.
        new.update(parallel_registered_devices=lambda:devices,
                   analytics_sample_rows=lambda *args:[None]*200001,
                   anomaly_counter_inputs=lambda *args:(profile,[]),
                   timed_stage=lambda label,fn,*args:fn(*args))
        with web.app.test_request_context("/api/v1/parallel/inverter-analytics",query_string={"date":day_text}):
            response=new["inverter_analytics"]().get_json()
            assert response["state"]=="sample_limit" and response["limit"]==200000
        with web.app.test_request_context("/api/v1/parallel/anomalies",query_string={"date":day_text,"period":"day"}):
            response=new["parallel_anomalies"]().get_json()
            assert response["sample_state"]=="sample_limit"
        emit("ROUTE_OVERFLOW","PASS")
        emit("PERFORMANCE",{"selects":len(timings),"max_sql_ms":round(max(timings),3),
                            "elapsed_seconds":round(monotonic()-started,3)})
        print("V97_17_2_ANALYTICS_PREFLIGHT=PASS",flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()


if __name__=="__main__":
    main()
