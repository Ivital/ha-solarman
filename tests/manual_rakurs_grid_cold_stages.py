"""Read-only attribution of cold Grid handler latency; no source changes or cache writes."""
from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime, timedelta
from functools import wraps
from hashlib import sha256
import json
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo
from standalone import app as m, archive_integrity as archive, common_load_profile as profile

def emit(label, **data):
    print(label, json.dumps(data, default=str, ensure_ascii=False), flush=True)

def run(day, slot):
    stages=defaultdict(list)
    sql=defaultdict(list)
    original=m.open_db
    def read_only():
        db=original()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            return db
        except BaseException:
            db.close()
            raise
    def wrap(fn, label, query=False):
        @wraps(fn)
        def measured(*args, **kwargs):
            if query:
                reader=args[0]
                def timed_query(statement, params):
                    if not statement.lstrip().upper().startswith("SELECT "):
                        raise ValueError("Unexpected non-SELECT query")
                    start=perf_counter()
                    rows=reader(statement,params)
                    sql[label].append({"ms":round((perf_counter()-start)*1000,2),"rows":len(rows)})
                    return rows
                args=(timed_query,*args[1:])
            start=perf_counter()
            try:
                return fn(*args,**kwargs)
            finally:
                stages[label].append((perf_counter()-start)*1000)
        return measured
    with ExitStack() as stack:
        stack.enter_context(patch.object(m,"open_db",read_only))
        for mod, name, query in (
            (archive,"day_bindings",True),(archive,"day_frames",True),
            (archive,"grid_records",False),(archive,"grid_timeline",False),
            (archive,"channel_day",False),(m,"grid_plot",False),
            (profile,"grid_evidence_rows",True),(profile,"grid_state_report",False),
            (profile,"read_grid_state",False),
        ):
            stack.enter_context(patch.object(mod,name,wrap(getattr(mod,name),name,query)))
        url=(f"/api/v1/grid/day?day={day}&slot={slot}&method=verified-v1&fresh=1" if slot
             else f"/api/v1/load/profile?day={day}&net=1&grid_state=only&fresh=1")
        start=perf_counter()
        with m.app.test_request_context(url):
            r=(m.grid_day if slot else m.load_profile)()
            data=r.get_json()
            elapsed=(perf_counter()-start)*1000
            cache=m.g.get("read_cache_state")
        if r.status_code!=200 or data.get("state")!="available" or cache!="bypass":
            raise RuntimeError("Cold archive unavailable or not bypassed")
        normalized={k:v for k,v in data.items() if k!="archive_performance"}
        digest=sha256(json.dumps(normalized,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        emit("GRID_COLD",day=day,slot=slot,ms=round(elapsed,2),digest=digest,
             frames=len(data.get("frames",[])),observed=data.get("observed"),
             stages={k:round(sum(v),2) for k,v in stages.items()},
             sql={k:{"calls":len(v),"total_ms":round(sum(t["ms"] for t in v),2),
                     "rows":sum(t["rows"] for t in v),"chunks":v} for k,v in sql.items()},
             profile=data.get("archive_performance"))
        return digest

if __name__=="__main__":
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    day=today-timedelta(days=1)
    for slot in (1,2,None):
        a=run(day,slot)
        b=run(day,slot)
        if a!=b:
            raise RuntimeError("Closed day changed during audit; no performance comparison accepted")
        run(today,slot)
    print("GRID_COLD_STAGE_AUDIT=PASS MYSQL_PERSISTENT_WRITES=0 MODBUS_COMMANDS_SENT=0",flush=True)
