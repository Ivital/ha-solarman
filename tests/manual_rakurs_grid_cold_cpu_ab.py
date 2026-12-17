"""Compare installed and candidate Grid reports on closed days, no deploy."""
import ast
from contextlib import ExitStack
from datetime import datetime,timedelta
from functools import wraps
from hashlib import sha256
import json,sys
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo
from standalone import app as m, archive_integrity as archive, common_load_profile as profile

def emit(label, **data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def compile_functions(path, module, names, *, four_hours=False):
    text=Path(path).read_text()
    if four_hours:
        old="hours=2 if fields is GRID_DAY_FIELDS else 3"
        assert text.count(old)==1
        text=text.replace(old,"hours=4 if fields is GRID_DAY_FIELDS else 3")
    tree=ast.parse(text,filename=path)
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes}==set(names)
    ns=dict(vars(module))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),path,"exec"),ns)
    return {n:ns[n] for n in names}

def run(day,slot,mode,trial,variants):
    stages={}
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
    def timed(fn,label):
        @wraps(fn)
        def wrapped(*a,**kw):
            t=perf_counter()
            try:
                return fn(*a,**kw)
            finally:
                stages[label]=round((perf_counter()-t)*1000,2)
        return wrapped
    with ExitStack() as stack:
        stack.enter_context(patch.object(m,"open_db",read_only))
        funcs=variants[mode]
        for mod,name in ((profile,"voltage_state"),(profile,"grid_state_report"),
                         (archive,"grid_records"),(archive,"day_frames")):
            fn=funcs.get(name,getattr(mod,name))
            if name!="voltage_state":
                fn=timed(fn,name)
            stack.enter_context(patch.object(mod,name,fn))
        # Compiled grid_state_report has its own globals; bind it to the
        # candidate classifier too, not the installed function.
        if mode!="baseline":
            funcs["grid_state_report"].__globals__["voltage_state"]=profile.voltage_state
        url=(f"/api/v1/grid/day?day={day}&slot={slot}&method=verified-v1&fresh=1"
             if slot else f"/api/v1/load/profile?day={day}&net=1&grid_state=only&fresh=1")
        t=perf_counter()
        with m.app.test_request_context(url):
            response=(m.grid_day if slot else m.load_profile)()
            data=response.get_json()
            cache=m.g.get("read_cache_state")
        elapsed=round((perf_counter()-t)*1000,2)
        if response.status_code!=200 or data.get("state")!="available" or cache!="bypass":
            raise RuntimeError(f"{day}/{slot}/{mode}: unavailable or not bypassed")
        normalized={k:v for k,v in data.items() if k!="archive_performance"}
        digest=sha256(json.dumps(normalized,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        emit("GRID_COLD_AB",day=day,slot=slot,variant=mode,trial=trial,ms=elapsed,
             digest=digest,frames=len(data.get("frames",[])),observed=data.get("observed"),
             stages=stages,profile=data.get("archive_performance"))
        return digest,elapsed

def main():
    profile_path,archive_path=sys.argv[1:3]
    cpu=compile_functions(profile_path,profile,{"voltage_state","grid_state_report"})
    cpu.update(compile_functions(archive_path,archive,{"grid_records"}))
    four=dict(cpu)
    four.update(compile_functions(archive_path,archive,{"day_frames"},four_hours=True))
    variants={"baseline":{},"cpu":cpu,"cpu_4h":four}
    # Check threshold, missing, non-finite, Decimal and string semantics.
    from decimal import Decimal as D
    from itertools import product
    values=[None,D("NaN"),D("Infinity"),D("-1"),D("0"),D("30"),D("30.01"),
            D("179.99"),D("180"),D("260"),D("260.01"),D("400"),D("400.01"),"220",220,220.1]
    hz=[None,D("NaN"),D("0"),D("44.99"),D("45"),D("55"),D("55.01"),D("100"),D("101"),"50",50.1]
    count=0
    for a,b,c,f in product(values,values,values,hz):
        row=dict(zip(profile.GRID_FIELDS,(a,b,c,f)))
        if profile.voltage_state(row)!=cpu["voltage_state"](row):
            raise RuntimeError("Classifier mismatch")
        count+=1
    emit("GRID_CLASSIFIER_PARITY",cases=count,state="PASS")
    day=datetime.now(ZoneInfo("Europe/Kyiv")).date()-timedelta(days=1)
    for slot in (1,2,None):
        modes=["baseline","cpu"]+(["cpu_4h"] if slot else [])
        results={mode:[] for mode in modes}
        digests=set()
        for trial in (1,2,3):
            order=modes if trial==1 else modes[::-1] if trial==2 else modes[1:]+modes[:1]
            for mode in order:
                digest,ms=run(day,slot,mode,trial,variants)
                results[mode].append(ms)
                digests.add(digest)
        if len(digests)!=1:
            raise RuntimeError(f"Exact closed-day parity failed or archive changed: {slot}")
        emit("GRID_COLD_AB_SUMMARY",day=day,slot=slot,exact=True,
             median_ms={k:round(median(v),2) for k,v in results.items()})
    print("GRID_COLD_CPU_AB=PASS MYSQL_PERSISTENT_WRITES=0 MODBUS_COMMANDS_SENT=0",flush=True)

if __name__=="__main__":
    main()
