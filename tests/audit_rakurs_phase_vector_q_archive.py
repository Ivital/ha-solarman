"""Bounded archive-only Q audit for the exact live phase-vector selections.
Run as the existing RAKURS web service user with its MainPID as argv[1].
No device traffic, writes, deployments, config changes or service restarts.
"""
import os,sys,time
from datetime import datetime,timedelta
from collections import Counter
if os.geteuid()==0 or len(sys.argv)!=2 or not sys.argv[1].isdigit() or int(sys.argv[1])<=1:
    raise SystemExit("Run as rakurs with the active service MainPID")
# Use only the existing connection configuration. Never print it.
keys={b"RAKURS_DB_USER",b"RAKURS_DB_PASSWORD_FILE",b"RAKURS_MYSQL_REQUIRE_TLS",b"RAKURS_MYSQL_CA_FILE"}
with open("/proc/"+sys.argv[1]+"/environ","rb") as env:
    for item in env.read().split(b"\0"):
        k,sep,v=item.partition(b"=")
        if sep and k in keys:
            os.environ[os.fsdecode(k)]=os.fsdecode(v)
from standalone.app import open_db
from standalone.archive_integrity import phase_vector_q
from standalone.modbus_wire import verify_read
db=open_db()
def query(sql,args=()):
    assert sql.startswith("SELECT ")
    with db.cursor() as cur:
        cur.execute(sql,args)
        return list(cur.fetchall())
def trace(sql,args):
    t=time.monotonic()
    try:
        rows=query(sql,args)
        print("  API_QUERY",len(rows),round((time.monotonic()-t)*1000),"ms")
        return rows
    except Exception as e:
        print("  API_QUERY_ERROR",type(e).__name__,str(e)[:180])
        raise
def audit(slot,scope,ts,frame):
    at=datetime.fromisoformat(ts)
    start=710 if scope=="grid" else 713
    print("\nCASE",slot,scope,ts,"frame",frame)
    selected=query("""SELECT /*+ MAX_EXECUTION_TIME(1000) */ f.id,f.device_id,f.captured_at_utc,f.start_address,f.requested_count,p.observed_at_utc
        FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id WHERE f.id=%s""",(frame,))
    print("  SELECTED_UIP",selected)
    if len(selected)!=1 or selected[0]["device_id"]!=slot or selected[0]["captured_at_utc"]!=at:
        print("  SELECTED_UIP_MISMATCH")
    try:
        q=phase_vector_q(trace,slot,at,scope)
        print("  API_RESULT",q)
    except Exception as e:
        print("  API_RESULT_ERROR",type(e).__name__,str(e)[:180])
    rows=query("""SELECT /*+ MAX_EXECUTION_TIME(2500) */
      p.id poll_id,f.id frame_id,p.slave_id,p.transport,p.status poll_status,p.quality,
      p.ingest_source,p.request_count,p.response_count,p.exception_count,p.observed_at_utc,
      f.sequence_no,f.captured_at_utc,f.function_code,f.status frame_status,f.start_address,
      f.requested_count,f.request_bytes,f.response_bytes,fp.poll_id fingerprint
      FROM rakurs_modbus_poll_runs p FORCE INDEX(ix_modbus_poll_device_time)
      JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id
      LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
      WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s
      AND f.start_address<=715 AND f.start_address+f.requested_count>710
      LIMIT 100""",(slot,at-timedelta(seconds=45),at+timedelta(seconds=45)))
    rows.sort(key=lambda r:abs((r["captured_at_utc"]-at).total_seconds()))
    print("  NEAR_Q_FRAMES",len(rows),"skew_s",[round((r["captured_at_utc"]-at).total_seconds(),2) for r in rows[:12]])
    for f in rows[:3]:
        first=f["start_address"];count=f["requested_count"]
        raw=query("""SELECT /*+ MAX_EXECUTION_TIME(2000) */ register_address,raw_uint16,function_code,observed_at_utc,quality,ingest_source
        FROM rakurs_modbus_register_samples WHERE poll_id=%s AND frame_id=%s ORDER BY register_address LIMIT 126""",(f["poll_id"],f["frame_id"]))
        coverage=[w["register_address"] for w in raw]==list(range(first,first+count))
        qvals={w["register_address"]:w["raw_uint16"]-65536 if w["raw_uint16"]>=32768 else w["raw_uint16"] for w in raw if 710<=w["register_address"]<=715}
        formats=[]
        if coverage:
            for fmt in (("rtu","tcp") if f["transport"]=="gateway" else (None,)):
                try:
                    verify_read(transport=f["transport"],wire_format=fmt,slave=f["slave_id"],fc=3,address=first,count=count,status=f["frame_status"],request=bytes(f["request_bytes"]),response=bytes(f["response_bytes"]),words=[w["raw_uint16"] for w in raw],bits=[])
                    formats.append(fmt or f["transport"])
                except (ValueError,TypeError,KeyError,ArithmeticError):
                    pass
        print("  FRAME",f["frame_id"],"dt_s",round((f["captured_at_utc"]-at).total_seconds(),6),"range",first,count,"raw_s16",qvals,"coverage",coverage,"wire",formats,"fp",bool(f["fingerprint"]))
        print("  META",f["poll_status"],f["quality"],f["ingest_source"],f["transport"],f["slave_id"],f["sequence_no"],f["request_count"],f["response_count"],f["exception_count"],f["function_code"],f["frame_status"],"same_ts",f["observed_at_utc"]==f["captured_at_utc"],"raw_meta",Counter((w["quality"],w["ingest_source"],w["observed_at_utc"]==f["captured_at_utc"]) for w in raw))
    if not any(r["start_address"]<=start and r["start_address"]+r["requested_count"]>start+2 for r in rows):
        for addr in (start,start+1,start+2):
            r=query("""SELECT /*+ MAX_EXECUTION_TIME(2000) */ frame_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX(ix_raw_register_device_time)
            WHERE device_id=%s AND function_code=3 AND register_address=%s
              AND observed_at_utc<=%s ORDER BY observed_at_utc DESC LIMIT 1""",(slot,addr,at))
            print("  LATEST_BEFORE",addr,r)
            r=query("""SELECT /*+ MAX_EXECUTION_TIME(2000) */ frame_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX(ix_raw_register_device_time)
            WHERE device_id=%s AND function_code=3 AND register_address=%s
              AND observed_at_utc>=%s ORDER BY observed_at_utc ASC LIMIT 1""",(slot,addr,at))
            print("  EARLIEST_AFTER",addr,r)
try:
    with db.cursor() as c: c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    audit(1,"grid","2026-12-20 21:16:30.482963",2005278)
    audit(1,"output","2026-12-20 21:16:30.482963",2005278)
    audit(2,"output","2026-12-20 21:16:09.347958",2005252)
    audit(1,"grid","2026-12-20 01:14:27.850726",1898186)
    print("RAKURS_Q_READ_ONLY_AUDIT=COMPLETED")
    print("MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0")
finally:
    db.rollback()
    db.close()
