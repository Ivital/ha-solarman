"""Live-equivalence acceptance of short-lived successful grid report caching.

Run candidate function bodies against the installed backend; do not deploy.
Read-only MySQL sessions and exact historical dates. No archive changes.
"""
import ast
import hashlib
import json
import os
import sys
from collections import OrderedDict
from datetime import date
from pathlib import Path
from time import perf_counter
from threading import Lock
from unittest.mock import patch
from standalone import app as m

NAMES={"cached_read","cached_grid_report","grid_day","load_profile"}
DAY="2026-12-16"

def emit(event,**data):
    print(event,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=False)

def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()

def equivalent_data(data):
    # Runtime diagnostic timings are not measurement data.
    return {k:v for k,v in data.items() if k!="archive_performance"}

def main():
    path=sys.argv[1]
    tree=ast.parse(Path(path).read_text(encoding="utf-8"),filename=path)
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in NAMES]
    assert {n.name for n in nodes}==NAMES
    for node in nodes:node.decorator_list=[]
    ns=dict(vars(m))
    ns["_READ_CACHE"]=OrderedDict()
    ns["_READ_CACHE_LOCK"]=Lock()
    exec(compile(ast.Module(body=nodes,type_ignores=[]),path,"exec"),ns)
    original=m.open_db
    def open_read():
        db=original()
        try:
            with db.cursor() as cur:cur.execute("SET SESSION TRANSACTION READ ONLY")
            return db
        except BaseException:
            db.close()
            raise
    ns["open_db"]=open_read
    def call(name,fn,url):
        started=perf_counter()
        try:
            with m.app.test_request_context(url):
                response=fn()
                data=response.get_json()
                mode=m.g.get("read_cache_state")
            elapsed=round((perf_counter()-started)*1000,2)
            emit("GRID_CACHE_CALL",case=name,ms=elapsed,status=response.status_code,
                 state=data.get("state"),mode=mode,frames=len(data.get("frames",[])),
                 observed=data.get("observed"),digest=digest(data))
            return data,elapsed,mode
        except Exception as exc:
            emit("GRID_CACHE_ERROR",case=name,error_type=type(exc).__name__,
                 errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None)
            return {},None,None
    cases=[
        ("grid_1","grid_day","/api/v1/grid/day?day="+DAY+"&slot=1&method=verified-v1"),
        ("grid_2","grid_day","/api/v1/grid/day?day="+DAY+"&slot=2&method=verified-v1"),
        ("grid_state","load_profile","/api/v1/load/profile?day="+DAY+"&net=1&grid_state=only")
    ]
    passed=[]
    with patch.object(m,"open_db",open_read),patch.dict(os.environ,{"RAKURS_GRID_REPORT_CACHE_SECONDS":"15"}):
        for label,name,url in cases:
            # Start with a cold application cache, not a forced MySQL cache flush.
            ns["_READ_CACHE"].clear()
            reference,ref_ms,_=call(label+":installed",getattr(m,name),url+"&fresh=1")
            cold,cold_ms,cold_mode=call(label+":cold",ns[name],url)
            warm,warm_ms,warm_mode=call(label+":warm",ns[name],url)
            bypass,bypass_ms,bypass_mode=call(label+":fresh",ns[name],url+"&fresh=1")
            states=[d.get("state") for d in (reference,cold,warm,bypass)]
            exact=all(s=="available" for s in states) and cold==warm and (
                equivalent_data(reference)==equivalent_data(cold)==equivalent_data(bypass))
            ok=exact and (cold_mode,warm_mode,bypass_mode)==("miss","hit","bypass")
            emit("GRID_CACHE_EQUIVALENCE",case=label,state="PASS" if ok else "FAIL",
                 exact=exact,modes=[cold_mode,warm_mode,bypass_mode],states=states,
                 installed_ms=ref_ms,cold_ms=cold_ms,warm_ms=warm_ms,fresh_ms=bypass_ms)
            passed.append(ok)
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0",flush=True)
    emit("GRID_CACHE_ACCEPTANCE",cases=passed)
    print("RAKURS_GRID_REPEAT_CACHE="+("PASS" if all(passed) else "INCOMPLETE"),flush=True)
    if not all(passed):sys.exit(1)

if __name__=="__main__":
    main()
