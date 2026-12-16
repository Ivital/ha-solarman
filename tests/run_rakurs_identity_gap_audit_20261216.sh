#!/usr/bin/env bash
# Investigate identity sampling intervals without changing replay eligibility.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
printf '%s  %s\n' 219cd888670219e47fe615a6e0ff0caeff70a2dcd7d6e4442476e5a84faf16b9 "$1" | sha256sum -c -
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" <<'PY'
import json,os
from collections import Counter,defaultdict
from datetime import datetime,timedelta
from standalone import app as web
from standalone.decoder_worker import verified_frame
from pymysql.err import OperationalError

A={3,4,5,6,7,11,12,14,15,17,18,19,20}
STATE="matching_brackets_outside_600s"
TRANSITION="identity_changed_between_brackets"
rows={};proofs={};summary=None
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if line.startswith("RECOVERY_FRAME "):
            r=json.loads(line.split(" ",1)[1])
            if r["states"].get(STATE) or r["states"].get(TRANSITION):
                rows[r["frame_id"]]=r
        elif line.startswith("RETRO_IDENTITY_PROOF "):
            r=json.loads(line.split(" ",1)[1])
            proofs[r["frame_id"]]=r["addresses"]
        elif line.startswith("RECOVERY_SUMMARY "):
            summary=json.loads(line.split(" ",1)[1])
assert summary and not summary["errors"] and summary["classified_fields"]==6616
assert sum(r["states"].get(STATE,0) for r in rows.values())==1856
assert sum(r["states"].get(TRANSITION,0) for r in rows.values())==763
windows=defaultdict(list)
for fid,r in rows.items():
    proof=proofs[fid]
    assert {x["address"] for x in proof}==A and all(x["before"] and x["after"] for x in proof)
    lo=min(datetime.fromisoformat(x["before"]["at"]) for x in proof)
    hi=max(datetime.fromisoformat(x["after"]["at"]) for x in proof)
    kind=STATE if r["states"].get(STATE) else TRANSITION
    assert lo<datetime.fromisoformat(r["at"])<hi
    assert 0<(hi-lo).total_seconds()<=7200
    windows[kind,r["device"],lo,hi].append(fid)
assert sum(k[0]==STATE for k in windows)==33
assert sum(r["states"].get(STATE,0)>0 for r in rows.values())==143
assert sum(r["states"].get(TRANSITION,0)>0 for r in rows.values())==41

def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)

SQL=("SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,d.serial_number,"
     "p.slave_id,p.transport,p.quality,p.ingest_source,p.status AS poll_status,"
     "p.request_count,p.response_count,p.exception_count,"
     "f.captured_at_utc,f.function_code,f.start_address,f.requested_count,"
     "f.status,f.request_bytes,f.response_bytes,fp.poll_id AS fingerprint_poll "
     "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
     "STRAIGHT_JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
     "JOIN rakurs_devices d ON d.id=p.device_id "
     "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
     "WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s "
     "AND f.captured_at_utc BETWEEN %s AND %s "
     "AND f.function_code=3 AND f.start_address<=20 "
     "AND f.start_address+f.requested_count>3 "
     "ORDER BY f.captured_at_utc,f.id")
db=web.open_db()
errors=[];totals=Counter()
def inspect(key,fids):
    kind,device,lo,hi=key
    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    try:
        cur.execute(SQL,(device,lo-timedelta(seconds=60),hi+timedelta(seconds=60),lo,hi))
        attempts=cur.fetchall()
        observations={};counts=Counter();span_counts=Counter();invalid=[]
        for raw in attempts:
            addresses=A.intersection(range(raw["start_address"],raw["start_address"]+raw["requested_count"]))
            if not addresses:continue
            fid=raw["frame_id"]
            status=str(raw["status"])
            counts["recorded_identity_attempts"]+=1
            span_counts[raw["start_address"],raw["requested_count"],status]+=1
            if (status!="ok" or raw["quality"]!="good" or raw["fingerprint_poll"] is None
                or raw["slave_id"]!=device or raw["transport"] not in ("gateway","modbus-tcp")
                or raw["ingest_source"] not in ("rakurs_poll_worker","rakurs_full_scan")):
                counts["not_verified"]+=1
                invalid.append(dict(frame_id=fid,at=raw["captured_at_utc"],status=status,
                    poll_status=raw["poll_status"],quality=raw["quality"],address=raw["start_address"],
                    count=raw["requested_count"],response_bytes=len(raw["response_bytes"] or b""),
                    fingerprint=raw["fingerprint_poll"] is not None))
                continue
            try:
                verified=verified_frame(cur,raw)
            except OperationalError:
                raise
            except Exception as exc:
                counts["raw_verification_error"]+=1
                invalid.append(dict(frame_id=fid,at=raw["captured_at_utc"],error=repr(exc)))
                continue
            observations[fid]=dict(at=raw["captured_at_utc"],poll_id=raw["poll_id"],
                words={a:verified["words"][a-raw["start_address"]] for a in sorted(addresses)})
            counts["verified_identity_attempts"]+=1
        unexpected=[];missing=[];source_ids=set()
        for fid in fids:
            for pair in proofs[fid]:
                address=pair["address"]
                before,after=pair["before"],pair["after"]
                t0,t1=datetime.fromisoformat(before["at"]),datetime.fromisoformat(after["at"])
                for x in (before,after):
                    source_ids.add(x["frame_id"])
                    a=observations.get(x["frame_id"])
                    if not a or a["at"]!=datetime.fromisoformat(x["at"]) or a["poll_id"]!=x["poll_id"] or a["words"].get(address)!=x["word"]:
                        missing.append(dict(target_frame=fid,address=address,source_frame=x["frame_id"]))
                for sid,o in observations.items():
                    if t0<o["at"]<t1 and address in o["words"]:
                        unexpected.append(dict(target_frame=fid,address=address,source_frame=sid,
                            at=o["at"],word=o["words"][address],before=before["word"],after=after["word"]))
        # Do not confuse missing requests with recorded failed requests.
        # Windows overlap, therefore counts are window observations, not global unique frames.
        fields=sum(rows[fid]["states"].get(kind,0) for fid in fids)
        emit("IDENTITY_WINDOW",kind=kind,device=device,lo=lo,hi=hi,span_seconds=(hi-lo).total_seconds(),
             frames=len(fids),fields=fields,frame_ids=fids,counts=dict(counts),
             request_spans=[dict(start=a,count=n,status=s,attempts=v) for (a,n,s),v in sorted(span_counts.items())],
             source_frames=len(source_ids),missing_proof_sources=missing,interior_observations=unexpected,
             failed_or_unverified=invalid,eligibility="unchanged")
        for fid,o in sorted(observations.items()):
            emit("IDENTITY_OBSERVATION",device=device,frame_id=fid,**o)
        totals.update(windows=1,fields=fields,target_frames=len(fids),
                      missing_proof_sources=len(missing),interior_observations=len(unexpected))
        totals.update(counts)
        if missing or unexpected or counts["raw_verification_error"]:
            errors.append(dict(device=device,lo=lo,hi=hi,reason="source_or_nearest_observation_discrepancy"))
    finally:
        db.rollback()

try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        for key,fids in sorted(windows.items()):
            for attempt in (1,2):
                try:
                    inspect(key,fids)
                    break
                except Exception as exc:
                    db.rollback()
                    if attempt==1 and isinstance(exc,OperationalError) and exc.args[0] in (1205,1213,3024):
                        emit("IDENTITY_WINDOW_RETRY",device=key[1],lo=key[2],error=repr(exc))
                        continue
                    errors.append(dict(device=key[1],lo=key[2],hi=key[3],error=repr(exc)))
                    emit("IDENTITY_WINDOW_ERROR",**errors[-1]);break
finally:db.close()
complete=not errors and totals["target_frames"]==184 and totals["fields"]==2619 and totals["windows"]==len(windows)
emit("IDENTITY_GAP_SUMMARY",complete=complete,expected_windows=len(windows),
     stats=dict(totals),errors=errors,policy="historical_bracket_600_v1",
     limit_seconds=600,mode="read_only",attempt_counts_scope="per_window_not_unique")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("IDENTITY_GAP_AUDIT="+("PASS" if complete else "REVIEW"))
raise SystemExit(not complete)
PY
