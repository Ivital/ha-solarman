"""Read-only exact-source A/B for split grid readers and hourly cache.

No deployment. For grid, compare the complete report from the new full-day
reader with the old reader in separately bounded 2-hour portions inside the
same consistent MySQL snapshot. For cached energy, reconstruct raw reports
at each saved cutoff (late archive inserts may legitimately prevent parity).
"""
import ast
import hashlib
import json
import sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo

from standalone import app as web
from standalone import archive_integrity as ai
from standalone import counter_calendar as cc
from standalone import daily_report_cache as cache

def emit(event,**data):
    print(event,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def extract(path,name,module):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"),filename=path)
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
    node.decorator_list=[]
    ns=dict(vars(module))
    exec(compile(ast.Module(body=[node],type_ignores=[]),path,"exec"),ns)
    return ns[name]

def canonical(value):
    return json.dumps(web.serialize(value),sort_keys=True,separators=(",",":"),ensure_ascii=False)

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def grid_check(candidate,device,lo,hi):
    slot=device["slot_no"]
    db=web.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            timings=[]
            def read(sql,args):
                begin=perf_counter()
                cur.execute(sql,args)
                data=list(cur.fetchall())
                timings.append({"ms":round((perf_counter()-begin)*1000,2),"rows":len(data),
                                "stage":"fields" if "e.poll_id,e.frame_id" in sql else "polls" if "p.id AS poll_id" in sql else "reference"})
                return data
            bindings=ai.day_bindings(read,device,ai.GRID_DAY_FIELDS)
            timings.clear()
            begin=perf_counter()
            data=candidate(read,slot,bindings,lo,hi)
            report=ai.grid_records(data.values())
            report["timeline"]=ai.grid_timeline(report["records"],lo,hi)
            elapsed=round((perf_counter()-begin)*1000,2)
            emit("GRID_CANDIDATE",slot=slot,elapsed_ms=elapsed,queries=timings,
                 observed=report["observed"],rejected=report["rejected"],digest=digest(report),
                 voltage_digest=report["voltage_digest"])
            timings.clear()
            begin=perf_counter()
            baseline={}
            start=lo
            while start<hi:
                end=min(hi,start+timedelta(hours=2))
                batch=ai.day_frames(read,slot,bindings,start,end,fields=ai.GRID_DAY_FIELDS)
                if baseline.keys() & batch.keys():
                    raise ValueError("Duplicate reference cycle")
                baseline.update(batch)
                start=end
            expected=ai.grid_records(baseline.values())
            expected["timeline"]=ai.grid_timeline(expected["records"],lo,hi)
            equal=canonical(expected)==canonical(report)
            emit("GRID_EQUIVALENCE",slot=slot,state="PASS" if equal else "FAIL",
                 reference_ms=round((perf_counter()-begin)*1000,2),candidate_ms=elapsed,
                 observed=expected["observed"],rejected=expected["rejected"],
                 reference_digest=digest(expected),candidate_digest=digest(report),queries=timings)
            return equal
    except Exception as exc:
        emit("GRID_ERROR",slot=slot,error_type=type(exc).__name__,
             errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None,
             reason=str(exc)[:160])
        return False
    finally:
        try:db.rollback()
        finally:db.close()

def raw_at_cutoff(day,cutoff):
    original=web.open_db
    class Cursor:
        def __init__(self,cur):self.cur=cur
        def __enter__(self):self.cur.__enter__();return self
        def __exit__(self,*args):return self.cur.__exit__(*args)
        def __getattr__(self,key):return getattr(self.cur,key)
        def execute(self,sql,args=None):
            if sql=="SELECT UTC_TIMESTAMP(6) AS cutoff":
                return self.cur.execute("SELECT CAST(%s AS DATETIME(6)) AS cutoff",(cutoff,))
            return self.cur.execute(sql,args)
    class DB:
        def __init__(self,db):self.db=db
        def cursor(self,*args,**kw):return Cursor(self.db.cursor(*args,**kw))
        def __getattr__(self,key):return getattr(self.db,key)
    def open_read():
        db=original()
        try:
            with db.cursor() as cur:cur.execute("SET SESSION TRANSACTION READ ONLY")
            return DB(db)
        except BaseException:
            db.close()
            raise
    with patch.object(web,"open_db",open_read),web.app.test_request_context(
            "/api/v1/energy/hourly?fresh=1&method=branch-calendar-v1"):
        return web.bounded_counter_profile(day,"day",compare=True,calendar=True,branch_sum=True)

def hourly_check(project,devices):
    path=cache.configured_path()
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    reports=[]
    references=[]
    ok=True
    for day in (today-timedelta(days=1),today):
        selected=datetime.combine(day,datetime.min.time())
        report=cache.read_report(path,"energy",selected,devices,web.profile_bounds(selected,"day")) if path else None
        if report is None:
            emit("HOURLY_SAME_CUTOFF",day=day,state="CACHE_MISS")
            ok=False
            continue
        cutoff=datetime.fromisoformat(report["cutoff_utc"].replace("Z","+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
        begin=perf_counter()
        try:
            ref=raw_at_cutoff(selected,cutoff)
            expected=cc.hourly_branch_report(ref)
            got=project(report)
            cache_meta=got.pop("report_cache")
            equal=canonical(got)==canonical(expected)
            emit("HOURLY_SAME_CUTOFF",day=day,state="PASS" if equal else "DIFFERENT",
                 cutoff=cutoff,raw_ms=round((perf_counter()-begin)*1000,2),
                 candidate_digest=digest(got),reference_digest=digest(expected),
                 cache_metadata=cache_meta)
            ok=ok and equal
            reports.append(report);references.append(ref)
        except Exception as exc:
            emit("HOURLY_SAME_CUTOFF",day=day,state="ERROR",error_type=type(exc).__name__,
                 errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None)
            ok=False
    if len(reports)==2:
        got=project(reports[1],reports[0])
        got.pop("report_cache")
        equal=canonical(got)==canonical(cc.hourly_branch_report(references[1],references[0]))
        emit("HOURLY_COMPARISON_EQUIVALENCE",state="PASS" if equal else "DIFFERENT",
             days=[r["date"] for r in reports])
        ok=ok and equal
    else:
        ok=False
    return ok

def main():
    indexed=extract(sys.argv[1],"grid_day_indexed_frames",ai)
    project=extract(sys.argv[2],"hourly_cached_branch_report",cc)
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    pair=ai.physical_pair(devices)
    if pair is None:raise ValueError("Expected verified pair")
    lo=datetime(2026,12,15,22)
    hi=datetime(2026,12,16,21,18,28,402152)
    emit("AUDIT_SCOPE",grid_start=lo,grid_end=hi,slots=[1,2],
         note="Fixed archived window, exact snapshot parity; hourly source cutoff fixed to cache metadata.")
    grid=[grid_check(indexed,pair[slot],lo,hi) for slot in (1,2)]
    hourly=hourly_check(project,devices)
    emit("ACCEPTANCE",grid=grid,hourly=hourly)
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0\nRAKURS_GRID_INDEXED_ACCEPTANCE="+("PASS" if all(grid) and hourly else "INCOMPLETE"),flush=True)
    if not all(grid) or not hourly:sys.exit(1)

if __name__=="__main__":
    main()
