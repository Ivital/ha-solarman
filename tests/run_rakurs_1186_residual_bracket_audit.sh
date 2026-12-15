#!/usr/bin/env bash
# Read-only retrospective qualification of residual incident identity gaps.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 3 ]]
[[ -f "$1" && -f "$2" && -f "$3" ]]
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
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" 4<"$2" 5<"$3" <<'PY'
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



POLICY="historical_bracket_600_v1"
LIMIT_SECONDS=600
IDENTITY_ADDRESSES=frozenset((3,4,5,6,7,11,12,14,15,17,18,19,20))


def accepted_identity(frame,expected,proof,cache):
    """Check actual source frames, not the diagnostic flags alone."""
    if set(expected)!=IDENTITY_ADDRESSES or any(type(v) is not int or not 0<=v<=65535
                                               for v in expected.values()):
        return None
    if frame["device_id"] not in (1,2) or frame["slave_id"]!=frame["device_id"]:
        return None
    if frame["transport"] not in ("gateway","modbus-tcp"):
        return None
    if len(proof)!=len(expected) or {x["address"] for x in proof}!=set(expected):
        return None
    stamp=frame["captured_at_utc"]
    oldest=latest=stamp
    sources=[]
    identity={}
    for item in proof:
        address=item["address"]
        detail={"address":address,"expected_word":expected[address]}
        for side in ("before","after"):
            record=item[side]
            if not record or record["matches"] is not True:
                return None
            source=cache.get(record["frame_id"])
            if not source or source["frame_id"]!=record["frame_id"] or any(
                source[k]!=frame[k] for k in ("device_id","slave_id","serial_number","transport")
            ) or source["function_code"]!=3:
                return None
            at=source["captured_at_utc"]
            if side=="before":
                if not at<stamp or not source["poll_id"]<frame["poll_id"]:
                    return None
                oldest=min(oldest,at)
            else:
                if not stamp<at or not frame["poll_id"]<source["poll_id"]:
                    return None
                latest=max(latest,at)
            offset=address-source["start_address"]
            if not 0<=offset<len(source["words"]) or source["words"][offset]!=expected[address]:
                return None
            detail[side]={"frame_id":source["frame_id"],"poll_id":source["poll_id"],
                          "observed_at_utc":at.isoformat()+"Z","raw_uint16":source["words"][offset]}
        sources.append(detail)
        identity[str(address)]=expected[address]
    span=(latest-oldest).total_seconds()
    if not 0<span<=LIMIT_SECONDS:
        return None
    return identity,{"policy":POLICY,"span_seconds":span,"frame_id":frame["frame_id"],
                     "poll_id":frame["poll_id"],"device_id":frame["device_id"],
                     "slave_id":frame["slave_id"],"observed_at_utc":stamp.isoformat()+"Z",
                     "sources":sources}


import json,os
from collections import Counter,defaultdict
from datetime import datetime,timedelta
from standalone.app import open_db
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for,SOURCE_SQL
from standalone.verified_decode import (parse_json,approved_identity_variants,approved_mapping_revisions,
    binding_span,decode_binding,rule_revision)
from standalone.counter_estimates import SITE_COUNTERS

def emit(label,**data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def read(cur,sql,args=()):
    cur.execute(sql,args)
    return cur.fetchall()

def load(fd,prefix,marker):
    rows=[]
    complete=False
    with os.fdopen(fd,encoding="utf-8") as f:
        for line in f:
            if line.strip()==marker:complete=True
            if line.startswith(prefix+" "):rows.append(json.loads(line.split(" ",1)[1]))
    if not complete:raise ValueError("Incomplete input "+prefix)
    return rows

inv=load(3,"INCIDENT_CANDIDATE","INCIDENT_INVENTORY=COMPLETE")
a=load(4,"STRICT_PLAN_FRAME","STRICT_REPLAY_PLAN=COMPLETE")
b=load(5,"HISTORICAL_VARIANT_FIELD","HISTORICAL_VARIANT_QUALIFICATION=COMPLETE")
if len(inv)!=3190 or sum(r["missing_fields"] for r in inv)!=57688 or len(a)!=2466 or sum(len(r["field_ids"]) for r in a)!=43716 or len(b)!=13439:
    raise ValueError("Unexpected input inventory")
known=defaultdict(set)
excluded=Counter()
for r in a:
    known[r["frame_id"]].update(r["field_ids"])
    excluded[r["frame_id"]]=r["states"].get("unverified_current_regime",0)
for r in b:
    if r["field_id"] in known[r["frame_id"]]:raise ValueError("Overlapping A/B plan")
    known[r["frame_id"]].add(r["field_id"])
if sum(map(len,known.values()))!=57155:raise ValueError("Duplicate plan records")
todo=[]
for r in inv:
    fid=r["frame_id"]
    residual=r["missing_fields"]-len(known[fid])-excluded[fid]
    if residual<0:raise ValueError("Inconsistent plan counts")
    if residual and r["poll_id"]<=1339955:todo.append(r)
emit("RESIDUAL_SCOPE",frames=len(todo),expected_incomplete=398,mode="read_only")

def nearest(cur,frame,address,before,cache):
    at=frame["captured_at_utc"]
    lo,hi=(at-timedelta(seconds=600),at) if before else (at,at+timedelta(seconds=600))
    direction="DESC" if before else "ASC"
    cmp="<" if before else ">"
    rows=read(cur,"SELECT r.frame_id FROM rakurs_modbus_register_samples r "
        "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
        "AND r.observed_at_utc BETWEEN %s AND %s AND r.observed_at_utc"+cmp+"%s "
        "AND r.quality='good' AND r.ingest_source IN "+SOURCE_SQL+
        " ORDER BY r.observed_at_utc "+direction+",r.poll_id "+direction+",r.frame_id "+direction+" LIMIT 1",
        (frame["device_id"],address,lo,hi,at))
    if not rows:return None
    fid=rows[0]["frame_id"]
    if fid not in cache:
        raw=read(cur,FRAME_SQL+"WHERE f.id=%s",(fid,))
        if len(raw)!=1:raise ValueError("Identity source absent")
        cache[fid]=verified_frame(cur,raw[0])
    source=cache[fid]
    offset=address-source["start_address"]
    if not 0<=offset<len(source["words"]):raise ValueError("Identity offset invalid")
    return fid,source["words"][offset]

db=open_db()
totals=Counter()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        bindings=read(cur,"SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
            "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
            "LEFT JOIN rakurs_signals s ON s.id=b.signal_id JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
            "JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE b.enabled=1 AND d.kind='inverter' "
            "AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1")
        assert dict(Counter(x["device_id"] for x in bindings))=={1:220,2:206}
        db.rollback()
        for row in sorted(todo,key=lambda r:r["poll_id"]):
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            fid=row["frame_id"]
            raws=read(cur,FRAME_SQL+"WHERE f.id=%s",(fid,))
            if len(raws)!=1:raise ValueError("Source frame absent")
            frame=verified_frame(cur,raws[0])
            if (frame["device_id"],frame["poll_id"],frame["captured_at_utc"])!=(row["device"],row["poll_id"],datetime.fromisoformat(row["at"])):
                raise ValueError("Source metadata changed")
            candidates=[x for x in bindings if x["device_id"]==row["device"] and x["field_id"] not in known[fid]
                and x["function_code"]==frame["function_code"] and frame["start_address"]<=x["start_address"]
                and x["start_address"]+binding_span(x)<=frame["start_address"]+frame["requested_count"]]
            evidence=existing_evidence(cur,(fid,))
            candidates=[x for x in candidates if not any((fid,x["field_id"],rev,x["signal_id"],frame["poll_id"],
                frame["device_id"],frame["captured_at_utc"]) in evidence for rev in approved_mapping_revisions(x))]
            if not candidates:
                db.rollback()
                continue
            strict=identity_for(cur,frame,set(IDENTITY_ADDRESSES)) or {}
            if len(strict)==len(IDENTITY_ADDRESSES):
                db.rollback()
                continue
            cache={}
            proof_words={addr:(nearest(cur,frame,addr,True,cache),nearest(cur,frame,addr,False,cache)) for addr in IDENTITY_ADDRESSES}
            for binding in candidates:
                old=parse_json(binding["identity_words_json"])
                variants=[(old,binding["mapping_revision"],binding,True)]
                variants.extend((i,rev,binding,True) for i,rev in approved_identity_variants(binding))
                if row["device"]==2:
                    proposed={**old,"15":4486,"18":49248}
                    rev=rule_revision(parse_json(binding["rule_json"]),proposed,binding["serial_number"],
                                      binding["function_code"],binding["start_address"],binding["word_count"])
                    if rev not in approved_mapping_revisions(binding):
                        v={**binding,"identity_variants_json":[*(parse_json(binding["identity_variants_json"]) or []),
                           {"identity":proposed,"mapping_revision":rev,"base_revision":binding["mapping_revision"]}]}
                        variants.append((proposed,rev,v,False))
                matches=[]
                for expected,rev,variant,approved in variants:
                    if any(expected.get(k)!=val for k,val in strict.items()):continue
                    expected_int={int(k):v for k,v in expected.items()}
                    proof=[]
                    for addr,(left,right) in proof_words.items():
                        proof.append({"address":addr,
                            "before":None if left is None else {"frame_id":left[0],"matches":left[1]==expected_int[addr]},
                            "after":None if right is None else {"frame_id":right[0],"matches":right[1]==expected_int[addr]}})
                    accepted=accepted_identity(frame,expected_int,proof,cache)
                    if accepted:
                        matches.append((accepted,rev,variant,approved))
                state="insufficient_brackets"
                if len(matches)==1:
                    ((identity,provenance),rev,variant,approved)=matches[0]
                    result=decode_binding(variant,frame,identity)
                    state="bracket_good" if result and result["state"]=="good" else "bracket_value_rejected"
                    if state=="bracket_good":
                        emit("RESIDUAL_BRACKET_FIELD",device=row["device"],frame_id=fid,field_id=binding["field_id"],
                            signal_key=binding["signal_key"],mapping_revision=rev,variant_already_approved=approved,
                            span_seconds=provenance["span_seconds"],source_frames=sorted(cache))
                elif len(matches)>1:state="ambiguous_brackets"
                totals[state]+=1
                if binding["signal_key"] in SITE_COUNTERS:totals["counter_"+state]+=1
            db.rollback()
        emit("RESIDUAL_SUMMARY",**totals,examined=sum(n for k,n in totals.items() if not k.startswith("counter_")),
            expected_incomplete=398,policy=POLICY,approved=False)
        print("MYSQL_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")
        print("RESIDUAL_BRACKET_AUDIT=COMPLETE")
finally:
    if db.open:db.close()
PY
