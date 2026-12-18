"""Run only the proposed energy functions against the installed read-only backend.

The candidate code is read from the pinned Git commit, without installing or
starting any application. Compare every returned day with a separate literal
primary-key lookup. Never replace, insert, update or delete archive records.
"""
import ast
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from urllib.parse import urlencode

from standalone import app as m

START = datetime(2026, 12, 15, 15, 49, 41, 894999)
END = START + timedelta(days=1)
NOW = datetime(2026, 12, 16, 18)
MIDNIGHT = datetime(2026, 12, 15, 22)
def emit(event, **data):
    print(event, json.dumps(data, default=str, ensure_ascii=False), flush=True)

def session_policy():
    with m.conn().cursor() as cur:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        cur.execute("SET SESSION max_execution_time=4500")

def main():
    source = Path(sys.argv[1])
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    names = {"daily_pv_readings", "energy"}
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in selected} == names
    for node in selected:
        node.decorator_list = []
    namespace = dict(vars(m))
    exec(compile(ast.Module(body=selected,type_ignores=[]),str(source),"exec"),namespace)
    calls = []
    def measure(kind, query):
        def read(sql, params=()):
            start = perf_counter()
            try:
                return query(sql,params)
            finally:
                row = {"kind":kind,"duration_ms":round((perf_counter()-start)*1000,1),
                       "full_archive_max":sql.startswith("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples"),
                       "presence":sql.startswith("SELECT 1 AS present"),
                       "daily": "pv_energy_today" in sql}
                calls.append(row)
                emit("CANDIDATE_QUERY", **row)
        return read
    namespace["rows"] = measure("rows",m.rows)
    namespace["one"] = measure("one",m.one)

    with m.app.app_context():
        session_policy()
        devices = m.parallel_registered_devices()
        signal = m.one("SELECT id,unit FROM rakurs_signals WHERE signal_key=%s",("pv_energy_today",))
    assert sorted(int(d["slot_no"]) for d in devices)==[1,2]
    assert signal and signal["unit"] in {"кВт·год","кВт⋅год","кВт*год","kWh","кВт·г"}

    for d in sorted(devices,key=lambda r:r["slot_no"]):
        slot=int(d["slot_no"])
        url="/api/v1/energy?"+urlencode({"device":d["device_key"],"period":"range",
            "start":START.isoformat()+"Z","end":END.isoformat()+"Z","daily_details":"1"})
        calls.clear()
        with m.app.test_request_context(url):
            session_policy()
            start=perf_counter()
            payload=namespace["energy"]().get_json()
            elapsed=round((perf_counter()-start)*1000,1)
        assert payload["anchor"]==END.isoformat()+"Z",payload
        assert payload["start"]==START.isoformat()+"Z",payload
        assert len(payload["daily_details"])==2,payload
        assert sum(x["presence"] for x in calls)==1,calls
        assert not any(x["full_archive_max"] for x in calls),calls
        emit("CANDIDATE_RANGE",slot=slot,elapsed_ms=elapsed,
             counters=payload["counters"],daily=payload["daily_details"])
        # Independent constant predicates, no subquery, CTE, or calendar join.
        with m.app.app_context():
            session_policy()
            for row, (lo, hi) in zip(payload["daily_details"],
                [(START,MIDNIGHT),(MIDNIGHT,MIDNIGHT+timedelta(days=1))]):
                ref=m.one("SELECT value_decimal,observed_at_utc FROM rakurs_samples FORCE INDEX (PRIMARY) "
                    "WHERE device_id=%s AND signal_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s "
                    "AND observed_at_utc<=%s AND quality='good' AND value_decimal>=0 "
                    "ORDER BY observed_at_utc DESC LIMIT 1",(d["id"],signal["id"],lo,hi,END))
                actual=(Decimal(row["value"]),datetime.fromisoformat(row["observed_at_utc"].replace("Z",""))) if row["value"] is not None else None
                expected=(ref["value_decimal"],ref["observed_at_utc"]) if ref else None
                assert actual==expected,(slot,row,ref)
                if actual:
                    assert lo<=actual[1]<hi and actual[1]<=END
                emit("CANDIDATE_DAY_MATCH",slot=slot,day=row["day"],actual=actual,expected=expected)
            legacy=namespace["daily_pv_readings"](d["id"],START,END)
            assert legacy==[{"day":r["day"],"value":Decimal(r["value"])}
                            for r in payload["daily_details"] if r["value"] is not None],legacy
        emit("CANDIDATE_SLOT",slot=slot,state="PASS")
    print("MYSQL_PERSISTENT_WRITES=0\nMODBUS_COMMANDS_SENT=0\nRAKURS_ENERGY_RANGE_CANDIDATE=PASS",flush=True)

if __name__=="__main__":
    main()
