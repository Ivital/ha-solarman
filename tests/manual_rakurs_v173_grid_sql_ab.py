"""Pre-deploy A/B of grid evidence queries against the same read-only snapshot.
Usage: run under dedicated web database account, positional Kyiv calendar day.
No HTTP, no cache write, no Modbus. Compare exact rows including invalid ones.
"""
from datetime import date,datetime,timedelta
from time import perf_counter
from collections import Counter
import json,sys
from standalone import app as m
from standalone.common_load_profile import grid_evidence_rows,GRID_GAP,grid_state_report
from standalone.energy_period_rollup import utc_midnight
from standalone.paired_snapshot import physical_pair

def emit(label,data):
    print(label,json.dumps(data,default=str,sort_keys=True),flush=True)

def normalized(rows):
    return Counter(json.dumps(r,default=str,sort_keys=True) for r in rows)

def main():
    day=date.fromisoformat(sys.argv[1])
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    db=m.conn()
    original=m.rows
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=4500")
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
        def read(sql,args=()):
            if not sql.startswith("SELECT "):
                raise ValueError("Read-only SELECT required")
            with db.cursor() as cur:
                cur.execute(sql,args)
                return list(cur.fetchall())
        m.rows=read
        pair=physical_pair(m.parallel_registered_devices())
        if pair is None or hi>now:
            raise ValueError("Expected commissioned pair and closed Kyiv day")
        def run(hints):
            durations=[]
            def query(sql,args):
                if hints:
                    for table,alias in (("rakurs_decoded_evidence","e"),("rakurs_modbus_frames","f"),
                                        ("rakurs_modbus_poll_runs","p"),("rakurs_modbus_poll_fingerprints","fp")):
                        token="LEFT JOIN "+table+" "+alias+" ON "
                        sql=sql.replace(token,token.replace(" ON "," FORCE INDEX (PRIMARY) ON "))
                start=perf_counter()
                result=read(sql,args)
                durations.append(round((perf_counter()-start)*1000,2))
                return result
            start=perf_counter()
            result=grid_evidence_rows(query,pair[1]["serial_number"],lo-GRID_GAP,hi+GRID_GAP)
            elapsed=(perf_counter()-start)*1000
            emit("GRID_SQL",dict(primary_joins=hints,elapsed_ms=round(elapsed,2),
                per_query_ms=durations,rows=len(result),invalid=sum(r["frame_id"] is None for r in result)))
            return result,elapsed
        old,a=run(False)
        new,b=run(True)
        equal=normalized(old)==normalized(new)
        if not old or not equal:
            raise RuntimeError("Missing or different evidence rows")
        # A complete evidence set still must preserve unknown/transition gates.
        ref=grid_state_report(old,{"buckets":[]},lo,hi,now)
        candidate=grid_state_report(new,{"buckets":[]},lo,hi,now)
        if ref!=candidate:
            raise RuntimeError("Classification mismatch")
        emit("GRID_SQL_AB",dict(exact_equality=equal,classification_equal=True,
             baseline_ms=round(a,2),candidate_ms=round(b,2),speedup=round(a/max(b,0.001),3)))
        print("GRID_SQL_AB=PASS")
    finally:
        m.rows=original
        db.rollback()
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0")

if __name__=="__main__":
    with m.app.app_context():
        main()
