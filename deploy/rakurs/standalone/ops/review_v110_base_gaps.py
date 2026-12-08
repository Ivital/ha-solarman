#!/usr/bin/env python3
"""Targeted read-only review of unresolved base fields; no Modbus operations."""
import json
from collections import Counter
from flask import g
from standalone.app import app,open_db,rows,one,parallel_registered_devices,latest_modbus_fields,physical_metadata_reports
from time import monotonic
import pymysql

def emit(label,value):
    print(label,json.dumps(value,default=str,ensure_ascii=False,separators=(",",":")),flush=True)

CONTEXT=(22,61,80,129,210,211,212,213,214,215,216,217,218,219,220,221,222,223,551,587,588,589,590,591,592,593,594)
REPORT_KEYS=("bms_current","battery_alarm","battery_fault","battery_bms_type")
def addresses(field):
    r=field["registers_json"]
    r=json.loads(r) if isinstance(r,str) else r
    if not isinstance(r,list) or any(type(a) is not int for a in r):raise ValueError("Unexpected register inventory")
    return r

def review(d,now):
    did,slot=d["id"],d["slot_no"]
    data=latest_modbus_fields(did)
    by={f["field_key"]:f for f in data}
    gaps=[f for f in data if not f["physical_verified"] and not (f["group_name"].startswith("Battery ") and f["group_name"][8:].isdigit())]
    assert len(by)==len(data)==624
    raw={}
    targets=sorted(set(CONTEXT).union(a for f in gaps for a in addresses(f)))
    for address in targets:
        samples=rows("SELECT raw_uint16,observed_at_utc,frame_id FROM rakurs_modbus_register_samples "
                    "FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=3 "
                    "AND register_address=%s AND observed_at_utc<=%s "
                    "AND quality='good' AND ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                    "ORDER BY observed_at_utc DESC LIMIT 12",(did,address,now))
        raw[address]=samples
    for key in ("p3_0011","p3_0012","p3_0153","p3_0119","p3_0208","p3_0209","p3_0210","p3_0211"):
        f=by[key]
        emit("REFERENCE_FIELD",{"slot":slot,**{k:f[k] for k in ("field_key","field_name","value_decimal","value_text","physical_verified","observed_at_utc","registers_json")}})
    for f in gaps:
        a=addresses(f)
        latest={str(n):raw[n][0] if raw[n] else None for n in a}
        ids={r["frame_id"] for r in latest.values() if r is not None}
        emit("GAP_REVIEW",{"slot":slot,"key":f["field_key"],"name":f["field_name"],"derived":bool(f["derived"]),
            "binding_active":bool(f["binding_active"]),"registers":a,"latest_raw":latest,
            "one_frame":bool(a) and all(r is not None for r in latest.values()) and len(ids)==1})
    for a in CONTEXT:
        s=raw[a]
        emit("RAW_CONTEXT",{"slot":slot,"address":a,"sample_count":len(s),
            "latest":s[0] if s else None,"word_frequency":dict(Counter(str(x["raw_uint16"]) for x in s)),
            "oldest":s[-1]["observed_at_utc"] if s else None})
    try:
        reports=physical_metadata_reports(did,REPORT_KEYS)
        emit("METADATA_REPORTS",{"slot":slot,"values":reports})
    except pymysql.MySQLError as exc:
        if not exc.args or exc.args[0]!=3024:raise
        emit("METADATA_REPORTS",{"slot":slot,"state":"query_timeout"})
    emit("GAP_REVIEW_COMPLETE",{"slot":slot,"base_gaps":len(gaps),"raw_addresses":len(targets)})

def main():
    started=monotonic()
    with app.app_context():
        db=open_db()
        try:
            g.mysql=db
            with db.cursor() as c:
                c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            now=one("SELECT UTC_TIMESTAMP(6) AS now_utc")["now_utc"]
            devices=parallel_registered_devices()
            assert [d["slot_no"] for d in devices]==[1,2]
            assert all(d["member_verified"] and d["transport_verified"] and d["kind"]=="inverter" for d in devices)
            for d in devices:review(d,now)
        finally:
            db.rollback()
            g.pop("mysql",None)
            db.close()
    emit("ELAPSED_SECONDS",round(monotonic()-started,3))
    print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")
    print("RAKURS_V110_BASE_GAP_REVIEW=COMPLETE")

if __name__=="__main__":main()
