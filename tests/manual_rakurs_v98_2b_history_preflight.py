"""Read-only acceptance against a single consistent MySQL snapshot.
Args: staged app.py. No service restart, credential output or database writes.
"""
import ast
import json
import sys
from datetime import timedelta
from pathlib import Path
from time import monotonic
from standalone import app as web, core_blueprint as core_routes, parallel_blueprint as parallel_routes

def emit(label,data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def main():
    started=monotonic()
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    assert [d["slot_no"] for d in devices]==[1,2]
    assert len({d["id"] for d in devices})==2
    db=web.open_db()
    timings=[]
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            assert sql.startswith(("SELECT ","WITH ","EXPLAIN "))
            t=monotonic()
            with db.cursor() as cur:
                cur.execute(sql,args)
                result=list(cur.fetchall())
            timings.append((monotonic()-t)*1000)
            return result
        def one(sql,args=()):
            return next(iter(query(sql,args)),None)
        tree=ast.parse(Path(sys.argv[1]).read_text(encoding="utf-8"))
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="device_archive_end")
        ns=dict(vars(web),one=one,rows=query)
        exec(compile(ast.Module(body=[node],type_ignores=[]),"<candidate>","exec"),ns)
        ids=[r["id"] for r in query("SELECT id FROM rakurs_signals ORDER BY id")]
        anchors={}
        for dev in devices:
            did=dev["id"]
            t=monotonic()
            actual=ns["device_archive_end"](did)
            elapsed=(monotonic()-t)*1000
            # Independently read each signal's exact maximum in the same
            # read-only transaction. Do not execute the known slow correlated
            # production query again or allow a different device's timestamp.
            stamps=[]
            for offset in range(0,len(ids),32):
                chunk=ids[offset:offset+32]
                sql=" UNION ALL ".join("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples FORCE INDEX (PRIMARY) WHERE device_id=%s AND signal_id=%s" for _ in chunk)
                stamps.extend(r["stamp"] for r in query(sql,tuple(v for sid in chunk for v in (did,sid))) if r["stamp"] is not None)
            expected=max(stamps,default=None)
            assert actual is not None and actual==expected,(did,actual,expected)
            anchors[did]=actual
            emit("ANCHOR_PARITY",{"slot":dev["slot_no"],"device":did,"signals":len(ids),
                                  "stamp":actual,"elapsed_ms":round(elapsed,3),
                                  "budget_ms":1500,"within_budget":elapsed<=1500})
            assert elapsed<=1500,("archive anchor performance budget exceeded",did,elapsed)
        web.one=one
        web.rows=query
        web.device_archive_end=ns["device_archive_end"]
        web.parallel_registered_devices=lambda:devices
        def invoke(fn,path,args):
            with web.app.test_request_context(path,query_string=args):
                t=monotonic()
                response=fn()
                assert response.status_code==200
                data=response.get_json()
                emit("HISTORY_VIEW",{"path":path,"hours":args.get("hours"),"key":args["key"],"points":len(data["points"]),"elapsed_ms":round((monotonic()-t)*1000,3)})
                return data
        for dev in devices:
            for key,hours in (("inverter_temperature",24),("inverter_temperature",168),("pv_power",24)):
                args={"device":dev["device_key"],"key":key,"hours":hours,"anchor":"latest","resolution":"auto","format":"compact-v1"}
                a=invoke(core_routes.history,"/api/v1/history",args)
                b=invoke(parallel_routes.parallel_device_history,"/api/v1/parallel/history",args)
                assert a["primary_device_id"]==dev["id"] and b["device_key"]==dev["device_key"]
                for field in ("points","columns","resolution","start","end","sample_count"):
                    assert a[field]==b[field],field
                assert a["end"]==web.serialize(anchors[dev["id"]])
                assert a["start"]==web.serialize(anchors[dev["id"]]-timedelta(hours=hours))
                assert 0<len(a["points"])<=web.MAX_HISTORY
                assert a["point_format"]=="compact-v1"
                if key=="inverter_temperature":
                    quality=a["columns"].index("quality")
                    value=a["columns"].index("value_decimal")
                    assert any(r[quality]=="good" and r[value] is not None for r in a["points"])
                assert [r[0] for r in a["points"]]==sorted(r[0] for r in a["points"])
        emit("PERFORMANCE",{"queries":len(timings),"max_sql_ms":round(max(timings),3),"elapsed_seconds":round(monotonic()-started,3)})
        print("V98_2B_HISTORY_PREFLIGHT=PASS MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0 RESTARTS=0",flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()

if __name__=="__main__":
    main()
