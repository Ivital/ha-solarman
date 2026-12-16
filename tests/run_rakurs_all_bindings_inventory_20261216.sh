#!/usr/bin/env bash
# Read-only full archive inventory: every current commissioned binding,
# exact field/evidence/signal presence for eligible archived frames.
set -Eeuo pipefail
[[ $EUID == 0 && $# -le 2 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - "$@" <<'PY'
import json, sys, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pymysql.err import OperationalError
from standalone import app as web
from standalone.verified_decode import approved_mapping_revisions, binding_span
from standalone.decoder_worker import SOURCE_SQL
from standalone.counter_estimates import SITE_COUNTERS

ZONE=ZoneInfo("Europe/Kyiv")
def emit(label, **kw):
    print(label,json.dumps(kw,default=str,ensure_ascii=False),flush=True)
def utc(value):
    d=datetime.fromisoformat(value)
    if d.tzinfo is None:raise ValueError("Explicit timezone required")
    return d.astimezone(timezone.utc).replace(tzinfo=None)
def local(t):
    return t.replace(tzinfo=timezone.utc).astimezone(ZONE).isoformat()
def marks(items):
    return ",".join(["%s"]*len(items))
def read(c,sql,args=()):
    if not sql.startswith("SELECT "):raise ValueError("SELECT only")
    c.execute(sql,args)
    return c.fetchall()
def begin(c):
    c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
def rows_for_hour(db,slot,a,b,upper):
    with db.cursor() as c:
        begin(c)
        try:
            rows=read(c,"SELECT id,quality,status FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                      "WHERE device_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s AND id<=%s "
                      "ORDER BY observed_at_utc,id LIMIT 10001",(slot,a,b,upper))
            if len(rows)>10000:raise ValueError("Poll hour bound exceeded")
            return rows
        finally:db.rollback()

def inspect(db,polls,bindings_by_device,shapes,revisions):
    stats=Counter();fields=Counter();issues=[]
    with db.cursor() as c:
        begin(c)
        try:
            ids=tuple(r["id"] for r in polls)
            stats["polls"]=len(ids)
            stats["good_polls"]=sum(r["quality"]=="good" for r in polls)
            frames=read(c,"SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,p.slave_id,"
                        "p.quality AS poll_quality,p.status AS poll_status,p.transport,p.ingest_source,"
                        "f.captured_at_utc,f.function_code,f.start_address,f.requested_count,"
                        "f.status AS frame_status,fp.poll_id AS fingerprint "
                        "FROM rakurs_modbus_poll_runs p STRAIGHT_JOIN rakurs_modbus_frames f "
                        "ON p.id=f.poll_id AND p.device_id=f.device_id "
                        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                        "WHERE p.id IN ("+marks(ids)+") ORDER BY p.id,f.sequence_no LIMIT 2049",ids)
            if len(frames)>2048:raise ValueError("Frame page bound exceeded")
            eligible=[]
            for f in frames:
                stats["frames"]+=1
                if f["frame_status"]!="ok":
                    stats["failed_frames"]+=1
                    continue
                if (f["poll_quality"]!="good" or f["fingerprint"] is None
                    or f["slave_id"]!=f["device_id"] or f["device_id"] not in (1,2)
                    or f["function_code"] not in (3,4)
                    or f["transport"] not in ("gateway","modbus-tcp")
                    or f["ingest_source"] not in ("rakurs_full_scan","rakurs_poll_worker")):
                    stats["excluded_metadata_frames"]+=1
                    continue
                shape=tuple(f[k] for k in ("device_id","function_code","start_address","requested_count"))
                if shape not in shapes:
                    shapes[shape]=[b for b in bindings_by_device[f["device_id"]]
                        if b["function_code"]==f["function_code"]
                        and f["start_address"]<=b["start_address"]
                        and b["start_address"]+b["_span"]<=f["start_address"]+f["requested_count"]]
                bs=shapes[shape]
                stats["eligible_frames"]+=1
                if not bs:
                    stats["no_binding_frames"]+=1
                    continue
                eligible.append((f,bs))
            if not eligible:return stats,fields,issues
            frame_ids=tuple(f["frame_id"] for f,bs in eligible)
            evidence=read(c,"SELECT e.frame_id,e.field_id,e.mapping_revision,e.signal_id,e.poll_id,"
                          "e.device_id,e.observed_at_utc,s.field_id AS present_field,"
                          "s.quality AS field_quality,s.ingest_source AS field_source,"
                          "m.signal_id AS present_signal,m.quality AS signal_quality,m.ingest_source AS signal_source "
                          "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                          "LEFT JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                          "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                          "LEFT JOIN rakurs_samples m ON m.device_id=e.device_id AND m.signal_id=e.signal_id "
                          "AND m.observed_at_utc=e.observed_at_utc "
                          "WHERE e.frame_id IN ("+marks(frame_ids)+") LIMIT "+str(len(frame_ids)*624+1),frame_ids)
            if len(evidence)>len(frame_ids)*624:raise ValueError("Evidence page bound exceeded")
            by_key=defaultdict(list)
            for e in evidence:by_key[e["frame_id"],e["field_id"]].append(e)
            for f,bs in eligible:
                problems=defaultdict(list)
                for b in bs:
                    did,field,sid=b["device_id"],b["field_id"],b["signal_id"]
                    stats["expected_fields"]+=1
                    stats["expected_signals"]+=sid is not None
                    found=by_key.get((f["frame_id"],field),[])
                    if not found:state="missing_evidence"
                    elif len(found)!=1:state="ambiguous_evidence"
                    else:
                        e=found[0]
                        if (e["device_id"],e["poll_id"],e["observed_at_utc"],e["signal_id"])!=(did,f["poll_id"],f["captured_at_utc"],sid) or e["mapping_revision"] not in revisions[did,field]:
                            state="evidence_mismatch"
                        elif e["present_field"] is None:state="missing_field_sample"
                        elif e["field_quality"]!="good" or e["field_source"]!="rakurs_verified_decoder":state="rejected_field_sample"
                        elif sid is not None and e["present_signal"] is None:state="missing_signal_sample"
                        elif sid is not None and (e["signal_quality"]!="good" or e["signal_source"]!="rakurs_verified_decoder"):state="rejected_signal_sample"
                        else:state="matching_metadata"
                    stats[state]+=1
                    if state!="matching_metadata":
                        fields[did,field,b["field_key"],b["signal_key"],state]+=1
                        problems[state].append(field)
                        if b["signal_key"] in SITE_COUNTERS:stats["unresolved_counter_fields"]+=1
                    else:stats["matching_signals"]+=sid is not None
                if problems:
                    stats["unresolved_frames"]+=1
                    issues.append(dict(frame_id=f["frame_id"],poll_id=f["poll_id"],device_id=f["device_id"],
                        at=f["captured_at_utc"],missing_fields=sum(map(len,problems.values())),
                        by_state=dict(problems)))
            return stats,fields,issues
        finally:db.rollback()

def bounded_page(db,polls,*args):
    try:return inspect(db,polls,*args)
    except OperationalError as exc:
        if exc.args[0] not in (1205,1213,3024) or len(polls)<=8:raise
        # No partial results are published before a full successful page.
        mid=len(polls)//2
        a,b,c=bounded_page(db,polls[:mid],*args)
        x,y,z=bounded_page(db,polls[mid:],*args)
        a.update(x);b.update(y);c.extend(z)
        return a,b,c

db=web.open_db()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin(cur)
        now=read(cur,"SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        upper=read(cur,"SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
        bindings=read(cur,"SELECT b.*,f.field_key,s.signal_key "
                      "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                      "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                      "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                      "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                      "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                      "AND m.member_verified=1 AND m.transport_verified=1")
        db.rollback()
    by_device=defaultdict(list)
    revisions={}
    for b in bindings:
        b["_span"]=binding_span(b)
        by_device[b["device_id"]].append(b)
        revisions[b["device_id"],b["field_id"]]=frozenset(approved_mapping_revisions(b))
    assert {k:len(v) for k,v in by_device.items()}=={1:220,2:206}
    first=utc(sys.argv[1]) if len(sys.argv)>1 else utc("2026-12-04T00:00:00+02:00")
    last=utc(sys.argv[2]) if len(sys.argv)>2 else (now-timedelta(minutes=5)).replace(minute=0,second=0,microsecond=0)
    if not first<last<=now or last-first>timedelta(days=14):raise ValueError("Unexpected archive range")
    if any(t.minute or t.second or t.microsecond for t in (first,last)):raise ValueError("Whole-hour bounds required")
    emit("FULL_INVENTORY_SCOPE",start=local(first),end=local(last),checkpoint=upper,
         binding_counts={k:len(v) for k,v in by_device.items()},mode="read_only",
         basis="good physical frame metadata and approved current variants; not value re-decode")
    a=first;total=Counter();all_fields=Counter();day_totals=defaultdict(Counter)
    errors=[];completed_hours=0;shapes={}
    while a<last:
        b=min(a+timedelta(hours=1),last)
        for slot in (1,2):
            t0=time.monotonic();hour=Counter();hf=Counter();ok=True
            try:
                polls=rows_for_hour(db,slot,a,b,upper)
                for start in range(0,len(polls),128):
                    page=polls[start:start+128]
                    try:
                        stats,fs,issues=bounded_page(db,page,by_device,shapes,revisions)
                    except Exception as exc:
                        db.rollback();ok=False
                        errors.append({"hour":local(a),"device":slot,"first_poll":page[0]["id"],"last_poll":page[-1]["id"],"error":repr(exc)})
                        emit("FULL_INVENTORY_ERROR",**errors[-1])
                        continue
                    hour.update(stats);hf.update(fs)
                    for issue in issues:emit("FULL_INVENTORY_FRAME",**issue)
                    time.sleep(.03)
                if ok:completed_hours+=1
                if hour["polls"]!=len(polls):ok=False
            except Exception as exc:
                db.rollback();ok=False
                errors.append({"hour":local(a),"device":slot,"error":repr(exc)})
                emit("FULL_INVENTORY_ERROR",**errors[-1])
            total.update(hour);all_fields.update(hf)
            day_totals[local(a)[:10],slot].update(hour)
            emit("FULL_INVENTORY_HOUR",hour=local(a),device=slot,complete=ok,
                 seconds=round(time.monotonic()-t0,3),stats=dict(hour))
        a=b
    for (d,slot),counts in sorted(day_totals.items()):
        emit("FULL_INVENTORY_DAY",date=d,device=slot,stats=dict(counts))
    for (slot,fid,key,signal,state),count in sorted(all_fields.items(),key=lambda x:(x[0][0],x[0][1],x[0][4])):
        emit("FULL_INVENTORY_FIELD",device=slot,field_id=fid,field_key=key,signal_key=signal,state=state,count=count)
    expected_hours=int((last-first).total_seconds()//3600)*2
    complete=not errors and completed_hours==expected_hours
    emit("FULL_INVENTORY_SUMMARY",complete=complete,completed_device_hours=completed_hours,
         expected_device_hours=expected_hours,checkpoint=upper,stats=dict(total),errors=len(errors),
         unresolved_fields=total["expected_fields"]-total["matching_metadata"],
         scope="raw frame metadata coverage only; not missing poll reconstruction or independent value proof")
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("FULL_BINDINGS_INVENTORY="+("COMPLETE" if complete else "INCOMPLETE"))
    raise SystemExit(not complete)
finally:db.close()
PY
