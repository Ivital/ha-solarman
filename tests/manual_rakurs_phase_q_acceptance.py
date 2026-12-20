"""Live phase-Q commissioning: read-only archive evidence, no equipment I/O."""
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone

if os.geteuid()==0 or len(sys.argv)!=5:
    raise SystemExit("Usage: run as rakurs: WEB_PID START_UTC FAST_INTERVAL COUNTERS_YES_NO")
pid,stamp,period,counters=sys.argv[1:]
if not pid.isdigit() or int(pid)<=1 or not period.isdigit() or not 10<=int(period)<=60 or counters not in ("YES","NO"):
    raise SystemExit("Invalid acceptance parameters")
period=int(period)
start=datetime.fromisoformat(stamp)
now=datetime.now(timezone.utc).replace(tzinfo=None)
if start.tzinfo is not None or not 0<=(now-start).total_seconds()<=360:
    raise SystemExit("Acceptance window must be bounded UTC")
keys={b"RAKURS_DB_USER",b"RAKURS_DB_PASSWORD_FILE",b"RAKURS_MYSQL_REQUIRE_TLS",b"RAKURS_MYSQL_CA_FILE"}
with open("/proc/"+pid+"/environ","rb") as env:
    for item in env.read().split(b"\0"):
        k,sep,v=item.partition(b"=")
        if sep and k in keys:
            os.environ[os.fsdecode(k)]=os.fsdecode(v)
from standalone.app import open_db
from standalone.archive_integrity import phase_vector_q

db=open_db()
def query(sql,args=()):
    if not sql.startswith("SELECT "):
        raise ValueError("Only SELECT is permitted")
    if "MAX_EXECUTION_TIME" not in sql:
        sql="SELECT /*+ MAX_EXECUTION_TIME(1500) */ "+sql[7:]
    with db.cursor() as c:
        c.execute(sql,args)
        return list(c.fetchall())

def one(uid,slot,address,count):
    rows=query("""SELECT p.poll_uid,p.observed_at_utc,p.status,p.quality,f.id AS frame_id,f.status AS frame_status
      FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f
      ON f.poll_id=p.id AND f.device_id=p.device_id AND f.sequence_no=1
      JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
      WHERE p.poll_uid=%s AND p.device_id=%s AND p.slave_id=%s
      AND p.transport='gateway' AND p.ingest_source='rakurs_full_scan'
      AND p.request_count=1 AND p.response_count=1 AND p.exception_count=0
      AND f.function_code=3 AND f.start_address=%s AND f.requested_count=%s
      AND f.captured_at_utc=p.observed_at_utc LIMIT 2""",(uid,slot,slot,address,count))
    return rows[0] if len(rows)==1 and rows[0]["status"]=="complete" and rows[0]["quality"]=="good" and rows[0]["frame_status"]=="ok" else None

def assess(slot):
    rows=query("""SELECT p.poll_uid,p.observed_at_utc,p.status,p.quality,f.id AS frame_id,f.status AS frame_status
      FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time)
      JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id AND f.sequence_no=1
      WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s
      AND p.ingest_source='rakurs_full_scan' AND p.poll_uid LIKE 'v100p!_%%' ESCAPE '!'
      AND f.function_code=3 AND f.start_address=584 AND f.requested_count=125
      ORDER BY p.observed_at_utc,p.id LIMIT 65""",(slot,start,now))
    if len(rows)>64:
        raise ValueError("Too many physical frames in bounded window")
    good=[r for r in rows if r["status"]=="complete" and r["quality"]=="good" and r["frame_status"]=="ok"
          and re.fullmatch(r"v100p_[0-9a-f]{32}_"+f"{slot:02d}",r["poll_uid"])]
    skews=[];bms=0;api_ok=0;mature_ok=0;last=None
    for r in good:
        batch=r["poll_uid"][:-3]
        q=one("v100q_"+batch[6:]+f"_{slot:02d}",slot,708,8)
        if one(batch+f"_{slot+2:02d}",slot,210,8):
            bms+=1
        # Permit a bounded trailing incomplete cycle while the owner is still
        # running; otherwise a missing Q is counted as missing, never zero.
        mature=(now-r["observed_at_utc"]).total_seconds()>=6
        if not q:
            continue
        dt=(q["observed_at_utc"]-r["observed_at_utc"]).total_seconds()
        if not 0<=dt<=5:
            continue
        scopes=("grid","output") if slot==1 else ("output",)
        reports={}
        for scope in scopes:
            report=phase_vector_q(query,slot,r["observed_at_utc"],scope)
            if not report:
                break
            if report["frame_id"]!=q["frame_id"]:
                exact=phase_vector_q(query,slot,q["observed_at_utc"],scope)
                if not exact or exact["frame_id"]!=q["frame_id"]:
                    break
            reports[scope]=report
        if len(reports)!=len(scopes):
            continue
        api_ok+=1;mature_ok+=int(mature);skews.append(dt);last=reports
    matured=sum((now-r["observed_at_utc"]).total_seconds()>=6 for r in good)
    ratio=mature_ok/max(1,matured)
    missing=matured-mature_ok
    # A commissioned counter lane may intentionally take one fast interval
    # in three. It must win over the companion, not be counted as a failure
    # of physical Q verification. Keep the actual coverage visible.
    minimum=0.60 if counters=="YES" else 0.75
    latest_age=(now-good[-1]["observed_at_utc"]).total_seconds() if good else math.inf
    counter=query("""SELECT COUNT(*) n FROM rakurs_modbus_poll_runs p FORCE INDEX(ix_modbus_poll_device_time)
      JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id
      WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s
      AND p.quality='good' AND p.status='complete' AND f.status='ok' AND f.function_code=3
      AND f.start_address=500 AND f.requested_count=43""",(slot,start,now))[0]["n"]
    print(f"SLOT={slot} CORE_ATTEMPTS={len(rows)} CORE_GOOD={len(good)} BMS_GOOD={bms} COUNTER_GOOD={counter}")
    print(f"SLOT={slot} Q_MATCHED={api_ok} Q_MATURED_MATCHED={mature_ok} Q_MATURED={matured} Q_MISSING={missing} COVERAGE={ratio:.3f} MIN_COVERAGE={minimum:.2f} MAX_SKEW_SECONDS={max(skews,default=-1):.6f} CORE_AGE_SECONDS={latest_age:.3f}")
    if last:
        print("SLOT",slot,"VERIFIED_RAW_S16",{k:v["raw_s16"] for k,v in last.items()})
    return (matured>=2 and len(good)>=2 and len(good)>=math.ceil(0.8*len(rows)) and bms>=max(2,matured)
            and mature_ok>=2 and ratio>=minimum and latest_age<=max(30,2*period)
            and (counters=="NO" or counter>=1))

try:
    with db.cursor() as c:
        c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    results=[assess(slot) for slot in (1,2)]
    print("MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0")
    print("PHASE_Q_LIVE_ACCEPTANCE="+("PASS" if all(results) else "FAIL"))
    if not all(results):
        raise SystemExit(1)
finally:
    db.rollback()
    db.close()
