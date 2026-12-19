#!/usr/bin/env python3
"""Benchmark the actual legacy latest SQL against batch latest on isolated MySQL 8.
The only writes are synthetic fixture creation on localhost port 3307.
"""
import json
import math
import statistics
import sys
import time
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import pymysql

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import app as module, parallel_blueprint as parallel_routes

OUT=Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True,exist_ok=True)
db=pymysql.connect(host="127.0.0.1",port=3307,user="bench",password="rakurs-isolated-ci-only",
                   database="rakurs_bench",cursorclass=pymysql.cursors.DictCursor,autocommit=True,read_timeout=30,write_timeout=30)
keys=module.PARALLEL_SIGNAL_KEYS
devices=[{"id":1,"device_key":"fixture_deye_1","slot_no":1,"model":module.PARALLEL_MODEL},
         {"id":2,"device_key":"fixture_deye_2","slot_no":2,"model":module.PARALLEL_MODEL}]
with db.cursor() as cur:
    cur.execute("SELECT DATABASE() AS db,VERSION() AS engine")
    server=cur.fetchone()
    assert server["db"]=="rakurs_bench"
    cur.execute("CREATE TABLE rakurs_devices(id BIGINT PRIMARY KEY,device_key VARCHAR(128) NOT NULL UNIQUE)")
    cur.execute("CREATE TABLE rakurs_signals(id BIGINT PRIMARY KEY,signal_key VARCHAR(128) UNIQUE,label_uk VARCHAR(128),unit VARCHAR(20))")
    cur.execute("CREATE TABLE rakurs_samples(device_id BIGINT NOT NULL,signal_id BIGINT NOT NULL,observed_at_utc DATETIME(6) NOT NULL,value_decimal DECIMAL(18,6),quality VARCHAR(32),ingest_source VARCHAR(80) NOT NULL DEFAULT 'ci_fixture',PRIMARY KEY(device_id,signal_id,observed_at_utc)) ENGINE=InnoDB")
    cur.executemany("INSERT INTO rakurs_devices VALUES(%s,%s)",[(1,"fixture_deye_1"),(2,"fixture_deye_2"),(3,"excluded")])
    cur.executemany("INSERT INTO rakurs_signals VALUES(%s,%s,%s,%s)",[(i,k,k,"%" if k=="battery_soc" else "кВт") for i,k in enumerate(keys,1)])
    cur.execute("SET SESSION max_execution_time=10000")
    cur.execute("SELECT @@max_execution_time AS limit_ms")
    assert cur.fetchone()["limit_ms"]==10000

start=datetime(2026,1,1)
count=0

def seed(previous, target):
    global count
    began=time.perf_counter()
    with db.cursor() as cur:
        for d in (1,2,3):
            for s in range(1,len(keys)+1):
                if d==2 and s==len(keys):
                    continue
                batch=[(d,s,start+timedelta(seconds=n,microseconds=d),
                        None if n==target-1 and s==1 and d==2 else d*100+s+n/1000,
                        "unknown" if n==target-1 else "good") for n in range(previous,target)]
                cur.executemany("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",batch)
                count+=len(batch)
        cur.execute("ANALYZE TABLE rakurs_samples")
        cur.fetchall()
    print("SQL_FIXTURE_READY="+json.dumps({"rows":count,"per_pair":target,"seed_ms":(time.perf_counter()-began)*1000}),flush=True)

observed=[]
def actual_rows(sql,params=()):
    observed.append((sql,params))
    with db.cursor() as cur:
        cur.execute(sql,params)
        return list(cur.fetchall())

def old():
    values={}
    for d in devices:
        sql=("SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.quality,m.observed_at_utc,d.device_key,m.ingest_source "
             "FROM rakurs_samples AS m JOIN rakurs_signals AS s ON s.id=m.signal_id "
             "JOIN rakurs_devices AS d ON d.id=m.device_id WHERE m.device_id=%s AND s.signal_key IN ("+
             ",".join(["%s"]*len(keys))+") AND m.observed_at_utc=(SELECT MAX(mx.observed_at_utc) "
             "FROM rakurs_samples AS mx WHERE mx.device_id=m.device_id AND mx.signal_id=m.signal_id) "
             "ORDER BY s.signal_key LIMIT 32")
        values[d["device_key"]]=module.serialize({r["signal_key"]:r for r in actual_rows(sql,(d["id"],)+keys)})
    return values

def new():
    with patch.object(module,"parallel_registered_devices",return_value=devices):
        with module.app.test_request_context("/api/v1/parallel/snapshot"):
            return {d["device_key"]:d["values"] for d in parallel_routes.parallel_snapshot().get_json()["devices"]}

def stable(data):
    return {d:{k:{f:v for f,v in r.items() if f not in {"age_seconds","freshness_state"}} for k,r in rs.items()} for d,rs in data.items()}

def summarize(t):
    return {"median_ms":statistics.median(t),"p95_ms":sorted(t)[math.ceil(.95*len(t))-1],"min_ms":min(t),"trials":len(t)}

def reference():
    # Independent bounded point lookup for each registered device and signal.
    result={}
    with db.cursor() as cur:
        for device in devices:
            values={}
            for key in keys:
                cur.execute("SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.quality,"
                            "m.observed_at_utc,d.device_key,m.ingest_source FROM rakurs_signals s "
                            "JOIN rakurs_samples m ON m.signal_id=s.id "
                            "JOIN rakurs_devices d ON d.id=m.device_id "
                            "WHERE d.id=%s AND s.signal_key=%s "
                            "ORDER BY m.observed_at_utc DESC LIMIT 1",(device["id"],key))
                row=cur.fetchone()
                if row:
                    values[key]=row
            result[device["device_key"]]=values
    return module.serialize(result)


def timed(fn):
    observed.clear()
    began=time.perf_counter()
    try:
        value=fn()
        return {"status":"ok","ms":(time.perf_counter()-began)*1000,
                "queries":list(observed),"value":value}
    except pymysql.MySQLError as exc:
        if exc.args[0]!=3024:  # MySQL ER_QUERY_TIMEOUT
            raise
        return {"status":"timeout","ms":(time.perf_counter()-began)*1000,
                "queries":list(observed),"value":None}


try:
    scenarios=[]
    previous=0
    for size,trials in ((256,5),(8000,3)):
        seed(previous,size)
        previous=size
        expected=reference()
        timing={"51":[],"52":[]}
        timeouts={"51":[],"52":[]}
        plans={}
        parity={"51":None,"52":None}
        with patch.object(module,"rows",side_effect=actual_rows):
            for trial in range(trials):
                functions=[("51",old),("52",new)]
                if trial%2:
                    functions.reverse()
                for label,fn in functions:
                    # A measured timeout is an outcome, not a number to average.
                    # Don't repeat an already timed-out legacy query.
                    if timeouts[label]:
                        continue
                    measurement=timed(fn)
                    plans.setdefault(label,measurement["queries"])
                    print("SQL_TRIAL="+json.dumps({"per_pair":size,"release":label,"trial":trial,
                                "status":measurement["status"],"ms":measurement["ms"]}),flush=True)
                    if measurement["status"]=="timeout":
                        timeouts[label].append(measurement["ms"])
                        continue
                    value=measurement["value"]
                    assert stable(value)==expected,(label,size,stable(value),expected)
                    assert value["fixture_deye_2"]["pv_power"]["value_decimal"] is None
                    assert keys[-1] not in value["fixture_deye_2"]
                    assert len(measurement["queries"])==(2 if label=="51" else 1)
                    parity[label]=True
                    timing[label].append(measurement["ms"])
        assert parity["52"] is True and not timeouts["52"],(size,timing,timeouts)
        if size==256:
            assert parity["51"] is True and not timeouts["51"],(size,timing,timeouts)
        explain={}
        with db.cursor() as cur:
            for label,queries in plans.items():
                explain[label]=[]
                for query,params in queries:
                    cur.execute("EXPLAIN FORMAT=JSON "+query,params)
                    explain[label].append(cur.fetchone())
        scenario={"per_pair":size,"synthetic_samples":count,"reference_parity":parity,
                  "timings":{k:summarize(v) if v else None for k,v in timing.items()},
                  "timeouts_ms":timeouts,"statement_limit_ms":10000,
                  "legacy_queries_observed":len(plans.get("51",[])),
                  "batch_queries_observed":len(plans.get("52",[])),"explain":explain}
        scenarios.append(scenario)
        report={"engine":server["engine"],"scenarios":scenarios}
        (OUT/"sql-comparison.json").write_text(json.dumps(report,indent=2,default=str))
        print("RAKURS_SQL_SCENARIO="+json.dumps({k:v for k,v in scenario.items() if k!="explain"}),flush=True)
    print("RAKURS_SQL_PERFORMANCE_COMPARISON="+json.dumps({"engine":server["engine"],
          "scenarios":[{k:v for k,v in s.items() if k!="explain"} for s in scenarios]}),flush=True)
finally:
    db.close()
