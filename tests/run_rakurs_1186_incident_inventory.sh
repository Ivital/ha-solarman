#!/usr/bin/env bash
# Bounded read-only incident inventory; no deployment or archive modifications.
set -Eeuo pipefail
[[ $EUID == 0 ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - <<'PY'
import json
from collections import Counter, defaultdict
from datetime import datetime,timedelta
from standalone.app import open_db
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import approved_mapping_revisions,binding_span,parse_json,decode_binding
from standalone.counter_estimates import SITE_COUNTERS

START=datetime(2026,12,15,10,5)
END=datetime(2026,12,15,11,35)
APPROVAL=1339955
UPPER=1340720
PAGE=32

def existing_evidence(cur,ids):
    if not ids:
        return set()
    cur.execute("SELECT e.frame_id,e.field_id,e.mapping_revision,e.signal_id,"
                "e.poll_id,e.device_id,e.observed_at_utc "
                "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                "WHERE e.frame_id IN ("+",".join(["%s"]*len(ids))+") AND s.quality='good' "
                "AND s.ingest_source='rakurs_verified_decoder' LIMIT "+str(len(ids)*624+1),ids)
    rows=cur.fetchall()
    if len(rows)>len(ids)*624:
        raise ValueError("Evidence overflow")
    return {(r["frame_id"],r["field_id"],r["mapping_revision"],r["signal_id"],
             r["poll_id"],r["device_id"],r["observed_at_utc"]) for r in rows}



def emit(event,**data):
    print(event,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def marks(ids):
    return ",".join(["%s"]*len(ids))

db=open_db()
try:
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        def query(sql,args=()):
            c.execute(sql,args)
            return c.fetchall()
        def begin():
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        begin()
        checkpoint=query("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
        if checkpoint<UPPER:
            raise ValueError("Acceptance checkpoint not reached")
        bindings=query("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                       "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                       "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                       "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                       "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                       "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                       "AND m.member_verified=1 AND m.transport_verified=1")
        assert dict(Counter(b["device_id"] for b in bindings))=={1:220,2:206}
        revisions={(b["device_id"],b["field_id"]):approved_mapping_revisions(b) for b in bindings}
        assert all({b["signal_key"] for b in bindings if b["device_id"]==did and b["signal_key"] in SITE_COUNTERS}
                   ==set(SITE_COUNTERS) for did in (1,2))
        db.rollback()
        emit("INCIDENT_SCOPE",start_utc=START,end_utc_exclusive=END,approval_poll=APPROVAL,
             through_poll=UPPER,current_checkpoint=checkpoint,mode="metadata_inventory_with_bounded_strict_samples")
        shapes={}
        totals=defaultdict(Counter)
        by_field=Counter()
        samples_seen=set()
        sampled=Counter()
        lo=START
        while lo<END:
            hi=min(lo+timedelta(minutes=5),END)
            for did in (1,2):
                begin()
                polls=query("SELECT id FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                            "WHERE device_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s AND id<=%s "
                            "ORDER BY observed_at_utc,id LIMIT 4097",(did,lo,hi,UPPER))
                if len(polls)>4096:raise ValueError("Poll window limit exceeded")
                ids=tuple(r["id"] for r in polls)
                db.rollback()
                window=Counter()
                examples={}
                for offset in range(0,len(ids),PAGE):
                    page=ids[offset:offset+PAGE]
                    begin()
                    rows=query("SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,p.slave_id,"
                               "f.captured_at_utc,f.function_code,f.start_address,f.requested_count "
                               "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f "
                               "ON p.id=f.poll_id AND p.device_id=f.device_id "
                               "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                               "WHERE p.id IN ("+marks(page)+") AND p.quality='good' AND f.status='ok' "
                               "AND p.slave_id=p.device_id AND p.transport IN ('gateway','modbus-tcp') "
                               "AND f.function_code IN (3,4) "
                               "AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                               "ORDER BY p.id,f.sequence_no LIMIT 513",page)
                    if len(rows)>512:raise ValueError("Frame window limit exceeded")
                    evidence=existing_evidence(c,tuple(f["frame_id"] for f in rows))
                    for frame in rows:
                        phase="before_or_at_approval" if frame["poll_id"]<=APPROVAL else "after_approval"
                        stat=totals[did,phase]
                        stat["frames"]+=1
                        window["frames"]+=1
                        shape=tuple(frame[k] for k in ("device_id","function_code","start_address","requested_count"))
                        if shape not in shapes:
                            shapes[shape]=[b for b in bindings if b["device_id"]==did
                                and b["function_code"]==frame["function_code"]
                                and frame["start_address"]<=b["start_address"]
                                and b["start_address"]+binding_span(b)<=frame["start_address"]+frame["requested_count"]]
                        candidates=shapes[shape]
                        stat["candidate_fields"]+=len(candidates)
                        missing=[b for b in candidates if not any(
                            (frame["frame_id"],b["field_id"],rev,b["signal_id"],frame["poll_id"],did,
                             frame["captured_at_utc"]) in evidence
                            for rev in revisions[did,b["field_id"]])]
                        if not missing:continue
                        counters=[b["signal_key"] for b in missing if b["signal_key"] in SITE_COUNTERS]
                        other=len(missing)-len(counters)
                        for stats in (stat,window):
                            stats.update({"candidate_frames":1,"missing_fields":len(missing),
                                          "missing_counter_fields":len(counters),"missing_other_fields":other})
                        for b in missing:
                            by_field[did,phase,b["field_id"],b["field_key"],b["signal_key"]]+=1
                        emit("INCIDENT_CANDIDATE",device=did,phase=phase,frame_id=frame["frame_id"],
                             poll_id=frame["poll_id"],at=frame["captured_at_utc"],
                             missing_fields=len(missing),missing_counters=counters,other_fields=other)
                        key=(phase,shape,tuple(b["field_id"] for b in missing))
                        if key not in examples and len(examples)<12:
                            examples[key]=(frame,missing)
                    db.rollback()
                # A bounded sample only: exact strict decode, no inference, no writes.
                for key,(frame,missing) in examples.items():
                    samplekey=(did,key)
                    if samplekey in samples_seen:continue
                    if sampled[did]>=48:break
                    begin()
                    raw=query(FRAME_SQL+"WHERE f.id=%s",(frame["frame_id"],))
                    if len(raw)!=1:raise ValueError("Missing verified frame source")
                    verified=verified_frame(c,raw[0])
                    addresses={int(k) for b in missing for k in parse_json(b["identity_words_json"])}
                    identity=identity_for(c,verified,addresses)
                    states=Counter()
                    details=[]
                    for b in missing:
                        result=decode_binding(b,verified,identity)
                        state=result["state"] if result else "identity_or_rule_rejected"
                        states[state]+=1
                        if state!="good" or b["signal_key"] in SITE_COUNTERS:
                            details.append(dict(field_id=b["field_id"],field_key=b["field_key"],
                                                signal_key=b["signal_key"],state=state))
                    emit("STRICT_SAMPLE",device=did,phase=key[0],frame_id=frame["frame_id"],
                         poll_id=frame["poll_id"],at=frame["captured_at_utc"],states=dict(states),
                         identity_words=len(identity),details=details)
                    db.rollback()
                    samples_seen.add(samplekey)
                    sampled[did]+=1
                emit("INCIDENT_WINDOW",device=did,start_utc=lo,end_utc=hi,polls=len(ids),**window)
            lo=hi
        for (did,phase,field,key,signal),n in sorted(by_field.items(),key=lambda item:(item[0][0],item[0][1],item[0][2])):
            emit("INCIDENT_FIELD",device=did,phase=phase,field_id=field,field_key=key,signal_key=signal,
                 missing_evidence=n,is_counter=signal in SITE_COUNTERS)
        for (did,phase),stats in sorted(totals.items()):
            emit("INCIDENT_DEVICE_SUMMARY",device=did,phase=phase,**stats)
        emit("INCIDENT_SUMMARY",strict_samples=dict(sampled),candidate_only=True,
             note="Missing evidence is not proof of recoverability; strict samples are not extrapolated")
        print("MYSQL_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")
        print("INCIDENT_INVENTORY=COMPLETE")
finally:
    if db.open:db.close()
PY
