"""Read-only plan and timing comparison of the original grid day SQL.

Keep both versions inside one consistent read-only snapshot per slot.
Only force an existing frame index whose leftmost columns match the join.
Do not add indexes, change server settings, or raise query timeouts.
"""
import json
import re
from datetime import datetime,timedelta
from time import perf_counter
from standalone import app as web
from standalone import archive_integrity as ai

LO=datetime(2026,12,15,22)
HI=datetime(2026,12,16,21,18,28,402152)

def emit(event,**data):
    print(event,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def index_inventory(cur,table):
    cur.execute("SHOW INDEX FROM "+table)
    result={}
    for row in cur.fetchall():
        result.setdefault(row["Key_name"],[]).append((row["Seq_in_index"],row["Column_name"]))
    return {key:[col for _,col in sorted(cols)] for key,cols in result.items()}

def plan_nodes(value):
    found=[]
    if isinstance(value,dict):
        if "table_name" in value:
            found.append({k:value[k] for k in ("table_name","access_type","key","used_key_parts","rows_examined_per_scan","rows_produced_per_join","filtered") if k in value})
        for child in value.values():found.extend(plan_nodes(child))
    elif isinstance(value,list):
        for child in value:found.extend(plan_nodes(child))
    return found

def audit(device):
    slot=device["slot_no"]
    db=web.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            indexes={t:index_inventory(cur,t) for t in ("rakurs_modbus_frames","rakurs_modbus_poll_fingerprints","rakurs_modbus_poll_runs","rakurs_decoded_evidence","rakurs_modbus_field_samples")}
            emit("INDEX_INVENTORY",slot=slot,indexes=indexes)
            # Find a pre-existing index that matches the original f join.
            frame_indexes=indexes["rakurs_modbus_frames"]
            choices=[k for k,v in frame_indexes.items() if v and v[0]=="poll_id" and
                     re.fullmatch(r"[A-Za-z0-9_]+",k)]
            choices.sort(key=lambda k:(
                -sum(c in ("poll_id","device_id","sequence_no") for c in frame_indexes[k][:3]),
                len(frame_indexes[k]),k))
            if not choices:
                emit("GRID_INDEX_VARIANT",slot=slot,state="NO_MATCHING_INDEX")
                return False
            force=choices[0]
            emit("GRID_INDEX_VARIANT",slot=slot,index=force,columns=frame_indexes[force])
            def plain(sql,params):
                cur.execute(sql,params)
                return list(cur.fetchall())
            bindings=ai.day_bindings(plain,device,ai.GRID_DAY_FIELDS)
            aggregate={"original":{},"forced":{}}
            times={"original":[],"forced":[]}
            failures=[]
            start=LO
            n=0
            while start<HI:
                end=min(HI,start+timedelta(hours=2));n+=1
                for version in (("original","forced") if n%2 else ("forced","original")):
                    def read(sql,params):
                        if version=="forced":
                            before="LEFT JOIN rakurs_modbus_frames f ON"
                            if sql.count(before)!=1:raise ValueError("Unexpected frame join")
                            sql=sql.replace(before,"LEFT JOIN rakurs_modbus_frames f FORCE INDEX ("+force+") ON")
                        began=perf_counter()
                        try:
                            cur.execute(sql,params)
                            data=list(cur.fetchall())
                        except Exception as exc:
                            emit("GRID_SQL_ERROR",slot=slot,chunk=n,version=version,
                                 start=start,end=end,ms=round((perf_counter()-began)*1000,2),
                                 error_type=type(exc).__name__,errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None)
                            raise
                        elapsed=round((perf_counter()-began)*1000,2)
                        times[version].append(elapsed)
                        emit("GRID_SQL_CHUNK",slot=slot,chunk=n,version=version,ms=elapsed,rows=len(data))
                        if n==1 or elapsed>400:
                            try:
                                cur.execute("EXPLAIN FORMAT=JSON "+sql,params)
                                doc=json.loads(next(iter(cur.fetchone().values())))
                                emit("GRID_SQL_PLAN",slot=slot,chunk=n,version=version,nodes=plan_nodes(doc))
                            except Exception as exc:
                                emit("GRID_EXPLAIN_ERROR",slot=slot,chunk=n,version=version,error_type=type(exc).__name__)
                        return data
                    try:
                        data=ai.day_frames(read,slot,bindings,start,end,fields=ai.GRID_DAY_FIELDS)
                        if aggregate[version].keys() & data.keys():raise ValueError("Duplicate frame")
                        aggregate[version].update(data)
                    except Exception as exc:
                        failures.append((n,version,type(exc).__name__))
                        if exc.args and exc.args[0] in (2006,2013):raise
                start=end
            equivalent=not failures and aggregate["original"]==aggregate["forced"]
            emit("GRID_PLAN_SUMMARY",slot=slot,state="PASS" if equivalent else "INCOMPLETE",
                 equal=equivalent,rows={k:len(v) for k,v in aggregate.items()},
                 sql_total_ms={k:round(sum(v),2) for k,v in times.items()},
                 worst_ms={k:max(v,default=None) for k,v in times.items()},
                 failures=failures)
            return equivalent
    except Exception as exc:
        emit("GRID_PLAN_ABORT",slot=slot,error_type=type(exc).__name__,errno=exc.args[0] if exc.args and isinstance(exc.args[0],int) else None)
        return False
    finally:
        try:db.rollback()
        finally:db.close()

def main():
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    pair=ai.physical_pair(devices)
    if pair is None:raise ValueError("Expected verified pair")
    emit("AUDIT_SCOPE",start=LO,end=HI,max_concurrency=1,notes="Original versus existing index hint, exact rows, alternating query order")
    status=[audit(pair[slot]) for slot in (1,2)]
    emit("GRID_PLAN_ACCEPTANCE",slots=status)
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0\nRAKURS_GRID_SQL_PLAN=COMPLETE",flush=True)

if __name__=="__main__":
    main()
