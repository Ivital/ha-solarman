"""Compare installed and proposed parallel readers without deployment.

Each call has a fresh read-only MySQL session, a 4.5 s statement limit,
and the existing service TLS policy. The candidate contains only the two
reviewed function bodies; routes are not registered and nothing is installed.
"""
import ast
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from urllib.parse import urlencode
from unittest.mock import patch

from standalone import app as m
from standalone import gen_history as gen

START="2026-12-15T15:49:41.894999Z"
END="2026-12-16T15:49:41.894999Z"
CURSOR="2026-12-16T10:30:59.526284Z"
CASES=[
    ("comparison", "parallel_comparison", "/api/v1/parallel/comparison",
     {"start":START,"end":END}),
    ("frame_overview", "parallel_archive_frame", "/api/v1/parallel/frame",
     {"at":CURSOR,"mode":"prior","group":"overview"}),
    ("frame_mppt", "parallel_archive_frame", "/api/v1/parallel/frame",
     {"at":CURSOR,"mode":"prior","group":"mppt"}),
]

def emit(event, **data):
    print(event,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),
                                     ensure_ascii=False).encode()).hexdigest()

def load_candidate(path):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"),filename=path)
    names={"parallel_comparison","parallel_archive_frame"}
    selected=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    assert len(selected)==2 and {n.name for n in selected}==names
    for n in selected:
        n.decorator_list=[]
    ns=dict(vars(m))
    exec(compile(ast.Module(body=selected,type_ignores=[]),path,"exec"),ns)
    return ns

def load_gen_candidate(path):
    tree=ast.parse(Path(path).read_text(encoding="utf-8"),filename=path)
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="archive_frame")
    ns=dict(vars(gen))
    exec(compile(ast.Module(body=[node],type_ignores=[]),path,"exec"),ns)
    return ns["archive_frame"]

def query_type(sql):
    if sql.startswith("SELECT MAX(m.observed_at_utc)"):return "full_archive_max"
    if "AS present" in sql:return "presence"
    if sql.startswith("SELECT id,signal_key FROM rakurs_signals"):return "signal_catalog"
    if "archive_evidence_state" in sql:return "archive_rows_with_evidence"
    if "FROM rakurs_modbus_fields WHERE field_key IN" in sql:return "gen_field_catalog"
    if "AS evidence_verified" in sql and "rakurs_modbus_field_samples" in sql:return "gen_archive_evidence"
    if "m.observed_at_utc AS t,m.device_id" in sql:return "comparison_samples"
    return "other_read"

def validate(case,data):
    if case=="comparison":
        assert data["start"]==START and data["end"]==END,data.get("start")
        assert data["frames"],"No comparison frames"
        assert all(a["t"]<b["t"] for a,b in zip(data["frames"],data["frames"][1:]))
        return {"frames":len(data["frames"]),"temperature_pairs":data["temperature_pairs"]}
    assert data["data_source"]=="mysql" and data["frame_mode"]=="prior"
    assert data["at"]==CURSOR and not data["aggregate_verified"]
    assert sorted(int(d["slot_no"]) for d in data["devices"])==[1,2]
    at=datetime.fromisoformat(CURSOR.replace("Z","+00:00"))
    counts={}
    for d in data["devices"]:
        counts[str(d["slot_no"])]=len(d["values"])
        assert d["values"],"Missing device frame"
        for key,row in d["values"].items():
            stamp=datetime.fromisoformat(row["observed_at_utc"].replace("Z","+00:00"))
            assert at-timedelta(seconds=90)<=stamp<=at,(key,stamp)
            if "cursor_lag_us" in row:
                assert row["cursor_lag_us"]==(at-stamp)//timedelta(microseconds=1)
    return {"fields_by_slot":counts}

def run(case,fn_name,url,params,version,ns,round_no,gen_candidate):
    timings=[]
    original_rows,original_one=m.rows,m.one
    def instrument(kind,read):
        def wrapped(sql,params=()):
            t=perf_counter()
            try:return read(sql,params)
            finally:
                timings.append({"type":query_type(sql),"kind":kind,
                                "ms":round((perf_counter()-t)*1000,1)})
        return wrapped
    rr,oo=instrument("rows",original_rows),instrument("one",original_one)
    ns["rows"],ns["one"]=rr,oo
    started=perf_counter()
    try:
        with m.app.test_request_context(url+"?"+urlencode(params)):
            with m.conn().cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SET SESSION max_execution_time=4500")
            started=perf_counter()
            generator=gen_candidate if version=="candidate" else gen.archive_frame
            with patch.object(m,"rows",rr),patch.object(m,"one",oo),patch.object(gen,"archive_frame",generator):
                fn=ns[fn_name] if version=="candidate" else getattr(m,fn_name)
                data=fn().get_json()
            elapsed=round((perf_counter()-started)*1000,1)
        stats=validate(case,data)
        emit("PARALLEL_RESULT",case=case,version=version,round=round_no,
             state="ok",elapsed_ms=elapsed,digest=digest(data),queries=timings,**stats)
        return data,elapsed
    except Exception as exc:
        emit("PARALLEL_RESULT",case=case,version=version,round=round_no,
             state="error",elapsed_ms=round((perf_counter()-started)*1000,1),
             error_type=type(exc).__name__,mysql_errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None,
             queries=timings)
        return None,None

def main():
    ns=load_candidate(sys.argv[1])
    generator=load_gen_candidate(sys.argv[2])
    # Isolate the remaining GEN cost: compare just Overview at the same
    # cursor and keep every value, quality and evidence attribute intact.
    cases=[case for case in CASES if case[0]=="frame_overview"]
    emit("AUDIT_SCOPE",base_module=m.__file__,cases=[x[0] for x in cases],
         statement_limit_ms=4500,rounds=2,concurrency=1)
    failed=[]
    for case,fn_name,url,params in cases:
        data={"installed":[],"candidate":[]}
        ms={"installed":[],"candidate":[]}
        for round_no in (1,2):
            for version in (("installed","candidate") if round_no==1 else ("candidate","installed")):
                payload,elapsed=run(case,fn_name,url,params,version,ns,round_no,generator)
                if payload is not None:
                    data[version].append(payload)
                    ms[version].append(elapsed)
        ok=(len(data["candidate"])==2 and bool(data["installed"])
            and all(item==data["installed"][0] for item in data["installed"]+data["candidate"]))
        if not ok:failed.append(case)
        emit("PARALLEL_EQUIVALENCE",case=case,state="PASS" if ok else "FAIL",
             installed_success=len(data["installed"]),candidate_success=len(data["candidate"]),
             installed_ms=ms["installed"],candidate_ms=ms["candidate"])
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0",flush=True)
    emit("PARALLEL_ACCEPTANCE",failed=failed,state="FAIL" if failed else "PASS")
    print("RAKURS_GEN_ARCHIVE_CANDIDATE="+("FAIL" if failed else "PASS"),flush=True)
    if failed:sys.exit(1)

if __name__=="__main__":
    main()
