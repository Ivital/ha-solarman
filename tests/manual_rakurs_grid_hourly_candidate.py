"""Isolated read-only timings for verified grid, grid-state, and hourly cache.

The candidate is executed without deployment. Only the current service
read-only credentials are used; no files, schema, or archive records change.
"""
import ast
import json
import sys
from collections import defaultdict
from datetime import datetime,timedelta
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo
from standalone import app as m
from standalone import counter_calendar as cc
from standalone import daily_report_cache as cache

def emit(event,**data):
    print(event,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def extract(path,name,namespace):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"),filename=path)
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
    node.decorator_list=[]
    exec(compile(ast.Module(body=[node],type_ignores=[]),path,"exec"),namespace)
    return namespace[name]

def classify(sql):
    s=" ".join(sql.split())
    if "rakurs_decoder_bindings" in s and "LEFT JOIN" not in s:return "binding_catalog"
    if "AS frame_id" in s and "FROM rakurs_modbus_poll_runs p" in s:return "daily_frame_chunk"
    if "AS at_utc" in s and "FROM rakurs_modbus_field_samples s" in s:return "grid_field_evidence"
    if "archive_evidence_state" in s and "rakurs_samples m" in s:return "counter_evidence"
    if "UTC_TIMESTAMP" in s:return "source_cutoff"
    if "rakurs_modbus_poll_runs" in s:return "other_poll_evidence"
    if "rakurs_samples" in s:return "signal_archive"
    if "rakurs_modbus_field_samples" in s:return "field_archive"
    if "rakurs_" in s:return "other_select"
    return "session_or_other"

def run(name,url,fn):
    records=[]
    original=m.open_db
    class Cursor:
        def __init__(self,cur):self.cur=cur
        def __enter__(self):self.cur.__enter__();return self
        def __exit__(self,*args):return self.cur.__exit__(*args)
        def __getattr__(self,key):return getattr(self.cur,key)
        def execute(self,sql,args=None):
            t=perf_counter()
            stage=classify(sql)
            row={"stage":stage}
            try:
                result=self.cur.execute(sql,args)
                row["rows"]=self.cur.rowcount
                return result
            except Exception as exc:
                row["error_type"]=type(exc).__name__
                row["errno"]=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None
                raise
            finally:
                row["ms"]=round((perf_counter()-t)*1000,2)
                records.append(row)
    class DB:
        def __init__(self,db):self.db=db
        def cursor(self,*a,**kw):return Cursor(self.db.cursor(*a,**kw))
        def __getattr__(self,key):return getattr(self.db,key)
    def open_read():
        t=perf_counter()
        db=original()
        records.append({"stage":"connect","ms":round((perf_counter()-t)*1000,2)})
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            return DB(db)
        except BaseException:
            db.close()
            raise
    t=perf_counter()
    try:
        with patch.object(m,"open_db",open_read),m.app.test_request_context(url):
            data=fn().get_json()
        elapsed=round((perf_counter()-t)*1000,2)
        groups=defaultdict(lambda:{"calls":0,"ms":0,"rows":0})
        for row in records:
            g=groups[row["stage"]];g["calls"]+=1;g["ms"]+=row["ms"]
            if isinstance(row.get("rows"),int) and row["rows"]>=0:g["rows"]+=row["rows"]
        emit("INTERNAL_RESULT",name=name,elapsed_ms=elapsed,state=data.get("state"),
             reason=data.get("reason"),groups=dict(groups),queries=records,
             cache=data.get("report_cache"),hours=len(data.get("hours",[])),
             frames=len(data.get("frames",[])))
        return data,elapsed
    except Exception as exc:
        emit("INTERNAL_FAILURE",name=name,error_type=type(exc).__name__,
             errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None,queries=records)
        return None,None

def main():
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    day=today-timedelta(days=1)
    key=day.isoformat()
    fixed="2026-12-16"
    candidate=extract(sys.argv[1],"hourly_balance",dict(vars(m)))
    # The function's namespace must observe the instrumented connection
    # factory. Its other application dependencies resolve via installed m.
    project=extract(sys.argv[2],"hourly_cached_branch_report",dict(vars(cc)))
    from datetime import datetime as dt
    with m.app.app_context():
        devices=m.parallel_registered_devices()
    path=cache.configured_path()
    emit("AUDIT_SCOPE",grid_day=fixed,hourly_day=key,cache_configured=path is not None,
         cache_exists=bool(path and path.is_file()))
    run("verified_grid","/api/v1/grid/day?day="+fixed+"&slot=1&method=verified-v1",m.grid_day)
    run("grid_state","/api/v1/load/profile?day="+fixed+"&net=1&grid_state=only",m.load_profile)
    with patch.object(cc,"hourly_cached_branch_report",project,create=True):
        for selected in (day,today):
            url="/api/v1/energy/hourly?day="+selected.isoformat()+"&compare=0&method=branch-calendar-v1"
            fresh,raw_ms=run("hourly_fresh:"+selected.isoformat(),url+"&fresh=1",m.hourly_balance)
            proposed,new_ms=run("hourly_candidate:"+selected.isoformat(),url,candidate)
            if fresh is None or proposed is None:
                emit("HOURLY_CACHE_ACCEPTANCE",day=selected,state="ERROR")
                continue
            meta=proposed.get("report_cache")
            a={k:v for k,v in proposed.items() if k!="report_cache"}
            emit("HOURLY_CACHE_ACCEPTANCE",day=selected,cache_hit=bool(meta),
                 exact_payload_equal=a==fresh,fresh_ms=raw_ms,candidate_ms=new_ms,
                 note="Current-day source cutoffs may differ; equality must not be assumed.")
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0\nRAKURS_GRID_HOURLY_AUDIT=COMPLETE",flush=True)

if __name__=="__main__":
    main()
