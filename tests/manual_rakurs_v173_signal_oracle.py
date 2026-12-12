"""Read-only V173: diagnose the two signal A/B mismatches against PK MAX.
Run using installed RAKURS Python and dedicated read-only DB account.
No application files changed, no hardware IO. Physical fields already had
exact equality in the first production A/B; retain the current outer gates.
"""
import json
from time import perf_counter
from collections import Counter
from copy import deepcopy
from standalone import app as m

def emit(name,data):
    print(name,json.dumps(data,default=str,ensure_ascii=False,sort_keys=True),flush=True)

def norm(rows):
    return Counter(json.dumps(r,default=str,sort_keys=True) for r in rows)

def run():
    db=m.conn()
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        cur.execute("SELECT @@transaction_isolation AS session_isolation, UTC_TIMESTAMP(6) AS cutoff")
        context=cur.fetchone()
    # Freeze the evidence cutoff across all statements as well as the MVCC snapshot.
    cutoff=context["cutoff"].strftime("%Y-%m-%d %H:%M:%S.%f")
    emit("SQL_CONTEXT",context)
    def read(sql,params=()):
        if not sql.lstrip().upper().startswith("SELECT "):
            raise ValueError("Read-only SELECT required")
        sql=sql.replace("UTC_TIMESTAMP(6)","CAST('"+cutoff+"' AS DATETIME(6))")
        with db.cursor() as cur:
            cur.execute(sql,params)
            return list(cur.fetchall())
    captures=[]
    original=m.rows
    def capture(sql,params=()):
        start=perf_counter()
        result=read(sql,params)
        if "AS latest_signal" in sql:
            kind="selected" if "m.raw_value" in sql else "parallel"
            captures.append((kind,sql,tuple(params),deepcopy(result),(perf_counter()-start)*1000))
        elif ("STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY)" in sql
              and "mx.observed_at_utc DESC LIMIT 1" in sql):
            captures.append(("selected",sql,tuple(params),deepcopy(result),(perf_counter()-start)*1000))
        return result
    try:
        m.rows=capture
        devices=m.parallel_registered_devices()
        if len(devices)!=2:
            raise ValueError("Expected two registered devices")
        master=next(d for d in devices if d["slot_no"]==1)
        m.parallel_latest_batch(devices,include_mppt=True,include_generator=True)
        m.current_selected_signal_rows(master["id"],(
            "load_power","load_energy_today","load_consumption_l1_power",
            "load_consumption_l2_power","load_consumption_l3_power",
            "load_l1_voltage","load_l2_voltage","load_l3_voltage","load_frequency"))
        if len(captures)!=2:
            raise ValueError("Unexpected number of captured SQL paths")
        summary=[]
        for kind,sql,params,old,old_ms in captures:
            start=perf_counter()
            numeric="WHERE mx.device_id=%s AND mx.signal_id=%s" in sql
            if numeric:
                count=sql.count("AS latest_signal")
                ids=list(zip(params[:2*count:2],params[1:2*count:2]))
                extra=params[2*count:]
                signal_ids=tuple(dict.fromkeys(sid for _,sid in ids))
                catalog=read("SELECT id,signal_key FROM rakurs_signals WHERE id IN ("+
                             ",".join(["%s"]*len(signal_ids))+")",signal_ids)
                lookup={r["signal_key"]:r["id"] for r in catalog}
            else:
                pairs=(list(zip(params[::2],params[1::2])) if kind=="parallel"
                       else [(params[0],k) for k in params[2:]])
                keys=tuple(sorted({k for _,k in pairs}))
                catalog=read("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+
                             ",".join(["%s"]*len(keys))+")",keys)
                lookup={r["signal_key"]:r["id"] for r in catalog}
                ids=[(did,lookup[k]) for did,k in pairs if k in lookup]
                extra=params[2:] if kind=="selected" else ()
            if not ids:
                raise ValueError("Missing signal catalog")
            raw=",mx.raw_value" if kind=="selected" else ""
            select=("SELECT * FROM (SELECT mx.device_id,mx.signal_id,mx.value_decimal,mx.quality,"
                    "mx.observed_at_utc,mx.ingest_source"+raw+" FROM rakurs_samples mx FORCE INDEX (PRIMARY) "
                    "WHERE mx.device_id=%s AND mx.signal_id=%s ")
            branch=select+"ORDER BY mx.observed_at_utc DESC LIMIT 1) AS latest_signal"
            max_branch=select+("AND mx.observed_at_utc=(SELECT MAX(z.observed_at_utc) "
                               "FROM rakurs_samples z FORCE INDEX (PRIMARY) "
                               "WHERE z.device_id=%s AND z.signal_id=%s)) AS latest_signal")
            if kind=="selected":
                prefix=("SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.raw_value,"
                        "m.quality,m.observed_at_utc,m.ingest_source FROM (")
                suffix=(") AS m STRAIGHT_JOIN rakurs_signals s ON s.id=m.signal_id "+
                        sql[sql.index("WHERE (NOT (m.ingest_source"):])
            else:
                pre,sep,rest=sql.partition("FROM (")
                if not sep:raise ValueError("Missing derived table")
                _,sep,suf=rest.rpartition(") AS m ")
                if not sep:raise ValueError("Missing outer evidence")
                prefix=pre+"FROM ("
                suffix=") AS m "+suf
            args=tuple(v for pair in ids for v in pair)
            candidate=read(prefix+" UNION ALL ".join(branch for _ in ids)+suffix,args+extra)
            new_ms=(perf_counter()-start)*1000
            # Independent aggregate of the exact PK prefix, then exact timestamp
            # equality join with the same original outer evidence predicate.
            max_args=tuple(v for pair in ids for v in pair+pair)
            truth=read(prefix+" UNION ALL ".join(max_branch for _ in ids)+suffix,max_args+extra)
            def key(r):
                return (r.get("device_key",master["device_key"]),r["signal_key"])
            a,b,c=({key(r):r for r in rows} for rows in (old,candidate,truth))
            if any(len(index)!=len(rows) for index,rows in ((a,old),(b,candidate),(c,truth))):
                raise ValueError("Duplicate signal result")
            fields=("observed_at_utc","value_decimal","raw_value","quality","ingest_source","unit","label_uk")
            for k in sorted(set(a)|set(b)|set(c)):
                if a.get(k)==b.get(k)==c.get(k):
                    continue
                def slim(r):
                    return None if r is None else {f:r.get(f) for f in fields if f in r}
                did=next(d["id"] for d in devices if d["device_key"]==k[0])
                sid=lookup[k[1]]
                pk=read("SELECT observed_at_utc,value_decimal,raw_value,quality,ingest_source "
                        "FROM rakurs_samples FORCE INDEX (PRIMARY) WHERE device_id=%s AND signal_id=%s "
                        "AND observed_at_utc=(SELECT MAX(z.observed_at_utc) FROM rakurs_samples z "
                        "FORCE INDEX (PRIMARY) WHERE z.device_id=%s AND z.signal_id=%s)",
                        (did,sid,did,sid))
                emit("SQL_DIFF",dict(kind=kind,device=k[0],signal=k[1],baseline=slim(a.get(k)),
                     candidate=slim(b.get(k)),max_with_evidence=slim(c.get(k)),primary_latest=pk))
            result=dict(kind=kind,baseline_ms=round(old_ms,2),candidate_ms=round(new_ms,2),
                        baseline_rows=len(old),candidate_rows=len(candidate),max_rows=len(truth),
                        baseline_equals_candidate=norm(old)==norm(candidate),
                        baseline_equals_max=norm(old)==norm(truth),
                        candidate_equals_max=norm(candidate)==norm(truth))
            summary.append(result)
            emit("SQL_SIGNAL_ORACLE",result)
        emit("SQL_SIGNAL_SUMMARY",summary)
        print("SQL_SIGNAL_ORACLE="+("PASS" if all(r["candidate_equals_max"] for r in summary) else "REVIEW_REQUIRED"))
    finally:
        m.rows=original
        db.rollback()
        print("MYSQL_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")

if __name__=="__main__":
    with m.app.app_context():
        run()
