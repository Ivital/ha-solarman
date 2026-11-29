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
from standalone import app as module

OUT=Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True,exist_ok=True)
db=pymysql.connect(host="127.0.0.1",port=3307,user="bench",password="rakurs-isolated-ci-only",
                   database="rakurs_bench",cursorclass=pymysql.cursors.DictCursor,autocommit=True)
keys=module.PARALLEL_SIGNAL_KEYS
devices=[{"id":1,"device_key":"fixture_deye_1","slot_no":1,"model":module.PARALLEL_MODEL},
         {"id":2,"device_key":"fixture_deye_2","slot_no":2,"model":module.PARALLEL_MODEL}]
with db.cursor() as cur:
    cur.execute("SELECT DATABASE() AS db,VERSION() AS engine")
    server=cur.fetchone()
    assert server["db"]=="rakurs_bench"
    cur.execute("CREATE TABLE rakurs_devices(id BIGINT PRIMARY KEY,device_key VARCHAR(128) NOT NULL UNIQUE)")
    cur.execute("CREATE TABLE rakurs_signals(id BIGINT PRIMARY KEY,signal_key VARCHAR(128) UNIQUE,label_uk VARCHAR(128),unit VARCHAR(20))")
    cur.execute("CREATE TABLE rakurs_samples(device_id BIGINT NOT NULL,signal_id BIGINT NOT NULL,observed_at_utc DATETIME(6) NOT NULL,value_decimal DECIMAL(18,6),quality VARCHAR(32),PRIMARY KEY(device_id,signal_id,observed_at_utc)) ENGINE=InnoDB")
    cur.executemany("INSERT INTO rakurs_devices VALUES(%s,%s)",[(1,"fixture_deye_1"),(2,"fixture_deye_2"),(3,"excluded")])
    cur.executemany("INSERT INTO rakurs_signals VALUES(%s,%s,%s,%s)",[(i,k,k,"%" if k=="battery_soc" else "кВт") for i,k in enumerate(keys,1)])
    start=datetime(2026,1,1)
    count=0
    for d in (1,2,3):
        for s in range(1,len(keys)+1):
            if d==2 and s==len(keys):
                continue  # missing signal must not turn into zero
            rows=[(d,s,start+timedelta(seconds=n,microseconds=d),None if n==7999 and s==1 and d==2 else d*100+s+n/1000,"unknown" if n==7999 else "good") for n in range(8000)]
            cur.executemany("INSERT INTO rakurs_samples VALUES(%s,%s,%s,%s,%s)",rows)
            count+=len(rows)
    cur.execute("ANALYZE TABLE rakurs_samples")
    cur.fetchall()

observed=[]
def actual_rows(sql,params=()):
    observed.append((sql,params))
    with db.cursor() as cur:
        cur.execute(sql,params)
        return list(cur.fetchall())

def old():
    values={}
    for d in devices:
        with patch.object(module,"parallel_selected_device",return_value=d):
            with module.app.test_request_context("/api/v1/parallel/latest"):
                values[d["device_key"]]=module.parallel_device_latest().get_json()["values"]
    return values

def new():
    with patch.object(module,"parallel_registered_devices",return_value=devices):
        with module.app.test_request_context("/api/v1/parallel/snapshot"):
            return {d["device_key"]:d["values"] for d in module.parallel_snapshot().get_json()["devices"]}

def stable(data):
    return {d:{k:{f:v for f,v in r.items() if f not in {"age_seconds","freshness_state"}} for k,r in rs.items()} for d,rs in data.items()}

def summarize(t):
    return {"median_ms":statistics.median(t),"p95_ms":sorted(t)[math.ceil(.95*len(t))-1],"min_ms":min(t),"trials":len(t)}

try:
    with patch.object(module,"rows",side_effect=actual_rows):
        legacy=old()
        legacy_queries=list(observed)
        observed.clear()
        batch=new()
        batch_queries=list(observed)
        assert stable(legacy)==stable(batch),(stable(legacy),stable(batch))
        assert legacy["fixture_deye_2"]["pv_power"]["value_decimal"] is None
        assert keys[-1] not in batch["fixture_deye_2"]
        assert len(legacy_queries)==2 and len(batch_queries)==1
        timing={"51":[],"52":[]}
        for i in range(16):
            functions=[("51",old),("52",new)]
            if i%2:
                functions.reverse()
            for label,fn in functions:
                observed.clear()
                start=time.perf_counter()
                fn()
                timing[label].append((time.perf_counter()-start)*1000)
    plans={}
    for label,queries in [("51",legacy_queries),("52",batch_queries)]:
        with db.cursor() as cur:
            plans[label]=[]
            for query,params in queries:
                cur.execute("EXPLAIN FORMAT=JSON "+query,params)
                plans[label].append(cur.fetchone())
    report={"engine":server["engine"],"synthetic_samples":count,"legacy_queries":len(legacy_queries),"batch_queries":len(batch_queries),"values_equal":True,"timings":{k:summarize(v) for k,v in timing.items()},"explain":plans}
    (OUT/"sql-comparison.json").write_text(json.dumps(report,indent=2,default=str))
    print("RAKURS_SQL_PERFORMANCE_COMPARISON="+json.dumps({k:v for k,v in report.items() if k!="explain"}),flush=True)
finally:
    db.close()
