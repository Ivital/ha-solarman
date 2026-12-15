#!/usr/bin/env bash
# Read-only qualification of exact historical slot-2 1186/C060 variant. No approval or archive writes.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 ]]
[[ -f "$1" ]]
# Read candidate list as invoking service user through an already-open fd.
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" <<'PY'
import json,os
from collections import Counter
from datetime import datetime
from standalone.app import open_db
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import approved_mapping_revisions,approved_identity_variants,binding_span,parse_json,decode_binding,rule_revision
from standalone.counter_estimates import SITE_COUNTERS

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

candidates={}
complete=False
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if line.strip()=="INCIDENT_INVENTORY=COMPLETE":
            complete=True
        if not line.startswith("INCIDENT_CANDIDATE "):continue
        r=json.loads(line.split(" ",1)[1])
        fid=r["frame_id"]
        if type(fid) is not int or fid<=0 or fid in candidates:
            raise ValueError("Duplicate or invalid frame")
        if not 0<r["poll_id"]<=1340720 or r["device"] not in (1,2):
            raise ValueError("Candidate outside incident bounds")
        if not datetime(2026,12,15,10,5)<=datetime.fromisoformat(r["at"])<datetime(2026,12,15,11,35):
            raise ValueError("Candidate timestamp outside incident")
        candidates[fid]=r
if not complete or len(candidates)!=3190 or sum(r["missing_fields"] for r in candidates.values())!=57688:
    raise ValueError("Input is not the complete accepted incident inventory")
if sum(len(r["missing_counters"]) for r in candidates.values())!=1536:
    raise ValueError("Counter inventory mismatch")

def query(c,sql,args=()):
    c.execute(sql,args)
    return c.fetchall()

def begin(c):
    c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

def run():
    db=open_db()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
            begin(c)
            checkpoint=query(c,"SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
            if checkpoint<1340720:raise ValueError("Checkpoint regressed")
            bindings=query(c,"SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                           "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                           "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                           "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                           "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                           "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                           "AND m.member_verified=1 AND m.transport_verified=1")
            assert dict(Counter(b["device_id"] for b in bindings))=={1:220,2:206}
            revisions={(b["device_id"],b["field_id"]):approved_mapping_revisions(b) for b in bindings}
            proposed={}
            for b in bindings:
                if b["device_id"]!=2:continue
                old=parse_json(b["identity_words_json"])
                assert old["15"]==4485 and old["18"]==49248
                candidate={**old,"15":4486}
                args=(b["serial_number"],b["function_code"],b["start_address"],b["word_count"])
                rule=parse_json(b["rule_json"])
                assert rule_revision(rule,old,*args)==b["mapping_revision"]
                rev=rule_revision(rule,candidate,*args)
                assert rev not in approved_mapping_revisions(b)
                variant={"base_revision":b["mapping_revision"],"identity":candidate,"mapping_revision":rev}
                virtual={**b,"identity_variants_json":[*(parse_json(b["identity_variants_json"]) or []),variant]}
                assert rev in approved_mapping_revisions(virtual)
                proposed[b["field_id"]]=(candidate,rev,virtual)
            assert len(proposed)==206
            db.rollback()
            qualification=Counter()
            qualified_fields=set()
            totals=Counter()
            by_device=Counter()
            by_identity=Counter()
            shapes={}
            ordered=sorted(candidates,key=lambda fid:(candidates[fid]["poll_id"],fid))
            for offset in range(0,len(ordered),8):
                ids=tuple(ordered[offset:offset+8])
                begin(c)
                rows=query(c,FRAME_SQL+"WHERE f.id IN ("+",".join(["%s"]*len(ids))+")",ids)
                if len(rows)!=len(ids):raise ValueError("Missing raw frames")
                evidence=existing_evidence(c,ids)
                for raw in rows:
                    fid=raw["frame_id"]
                    did=raw["device_id"]
                    original=candidates[fid]
                    if (raw["poll_id"]!=original["poll_id"] or did!=original["device"] or raw["slave_id"]!=did
                        or raw["captured_at_utc"]!=datetime.fromisoformat(original["at"])):
                        raise ValueError("Raw metadata mismatch")
                    shape=tuple(raw[k] for k in ("device_id","function_code","start_address","requested_count"))
                    if shape not in shapes:
                        shapes[shape]=[b for b in bindings if b["device_id"]==did
                            and b["function_code"]==raw["function_code"]
                            and raw["start_address"]<=b["start_address"]
                            and b["start_address"]+binding_span(b)<=raw["start_address"]+raw["requested_count"]]
                    missing=[b for b in shapes[shape] if not any(
                        (fid,b["field_id"],rev,b["signal_id"],raw["poll_id"],did,raw["captured_at_utc"]) in evidence
                        for rev in revisions[did,b["field_id"]])]
                    if len(missing)>original["missing_fields"]:
                        raise ValueError("New missing evidence or binding change")
                    totals["frames"]+=1
                    totals["already_present_since_inventory"]+=original["missing_fields"]-len(missing)
                    if not missing:continue
                    frame=verified_frame(c,raw)
                    expected={int(k) for b in missing for k in parse_json(b["identity_words_json"])}
                    identity=identity_for(c,frame,expected)
                    if not identity:identity={}
                    status=Counter()
                    eligible=[]
                    for b in missing:
                        old=parse_json(b["identity_words_json"])
                        variants=[old]+[i for i,_ in approved_identity_variants(b)]
                        best=min(variants,key=lambda i:sum(identity.get(str(k))!=v for k,v in i.items()))
                        absent=tuple(sorted(int(k) for k in best if str(k) not in identity))
                        different=tuple(sorted(int(k) for k,v in best.items() if str(k) in identity and identity[str(k)]!=v))
                        result=decode_binding(b,frame,identity)
                        if did==2 and not result:
                            candidate,rev,virtual=proposed[b["field_id"]]
                            if identity==candidate:
                                test=decode_binding(virtual,frame,identity)
                                qstate=test["state"] if test else "rejected"
                                qualification[qstate]+=1
                                if b["signal_key"] in SITE_COUNTERS:
                                    qualification["counter_"+qstate]+=1
                                if qstate=="good":
                                    assert test["mapping_revision"]==rev
                                    qualified_fields.add(b["field_id"])
                                    emit("HISTORICAL_VARIANT_FIELD",frame_id=fid,field_id=b["field_id"],
                                         poll_id=raw["poll_id"],at=raw["captured_at_utc"],
                                         mapping_revision=rev,counter=b["signal_key"] in SITE_COUNTERS)
                        if result and result["state"]=="good":
                            state="strict_good"
                            if result["mapping_revision"] not in revisions[did,b["field_id"]]:
                                raise ValueError("Unapproved mapping returned")
                            eligible.append(b["field_id"])
                        elif result:
                            state=result["state"]
                        elif absent:state="incomplete_identity"
                        elif different:state="unapproved_identity"
                        else:state="rule_rejected"
                        is_counter=b["signal_key"] in SITE_COUNTERS
                        status[state]+=1
                        totals[state]+=1
                        by_device[did,state,"counter" if is_counter else "other"]+=1
                        if state in ("incomplete_identity","unapproved_identity"):
                            by_identity[did,state,identity.get("15"),identity.get("18"),absent,different]+=1
                db.rollback()
                if offset%128==0 or offset+8>=len(ordered):
                    emit("STRICT_PROGRESS",processed=min(offset+8,len(ordered)),total=len(ordered))
            for (did,state,kind),n in sorted(by_device.items()):
                emit("STRICT_DEVICE",device=did,state=state,kind=kind,fields=n)
            for (did,state,r15,r18,absent,different),n in by_identity.items():
                emit("IDENTITY_BLOCKER",device=did,state=state,register15=None if r15 is None else hex(r15),
                     register18=None if r18 is None else hex(r18),missing_addresses=absent,
                     different_addresses=different,fields=n)
            assert totals["frames"]==3190
            assert sum(n for k,n in totals.items() if k!="frames")==57688
            emit("HISTORICAL_VARIANT_SUMMARY",device=2,bindings=len(proposed),
                 good_bindings=len(qualified_fields),unexamined_or_not_good=sorted(set(proposed)-qualified_fields),
                 candidate_states=dict(qualification),approved=False)
            emit("STRICT_PLAN_SUMMARY",**totals)
            print("MYSQL_WRITES=0")
            print("MODBUS_COMMANDS_SENT=0")
            print("HISTORICAL_VARIANT_QUALIFICATION=COMPLETE")
    finally:
        if db.open:db.close()

run()
PY
