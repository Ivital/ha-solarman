#!/usr/bin/env bash
# Retrospective identity qualification only. No writes or Modbus.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" <<'PY'
import json, os
from collections import Counter, defaultdict
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL, SOURCE_SQL, verified_frame, identity_for
from standalone.verified_decode import (parse_json,approved_identity_variants,binding_span,
                                        decode_binding,dashboard_value,decode_words,binding_offsets,approved_mapping_revisions)
from pymysql.err import OperationalError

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



def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)

inventory={};source_summary=None;source_scope=None
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if line.startswith("FULL_INVENTORY_FRAME "):
            row=json.loads(line.split(" ",1)[1])
            fid=row["frame_id"]
            if fid in inventory:raise ValueError("Duplicate frame")
            if sum(map(len,row["by_state"].values()))!=row["missing_fields"]:raise ValueError("Invalid field count")
            inventory[fid]=row
        elif line.startswith("FULL_INVENTORY_SUMMARY "):source_summary=json.loads(line.split(" ",1)[1])
        elif line.startswith("FULL_INVENTORY_SCOPE "):source_scope=json.loads(line.split(" ",1)[1])
assert source_summary and source_summary["complete"] and source_summary["errors"]==0
assert len(inventory)==source_summary["stats"]["unresolved_frames"]==785
assert sum(r["missing_fields"] for r in inventory.values())==source_summary["unresolved_fields"]==2884
assert source_scope["checkpoint"]==source_summary["checkpoint"]==1592956
assert source_scope["start"]=="2026-12-17T00:00:00+02:00"
assert source_scope["end"]=="2026-12-17T14:00:00+02:00"
assert source_summary["completed_device_hours"]==source_summary["expected_device_hours"]==28
for r in inventory.values():
    assert r["device_id"] in (1,2) and set(r["by_state"])=={"missing_evidence"}
    assert datetime(2026,12,16,22)<=datetime.fromisoformat(r["at"])<datetime(2026,12,17,12)
assert sum(r["by_state"]=={"missing_evidence":[119]} and r["device_id"]==1 for r in inventory.values())==714
assert sum(r["missing_fields"] for r in inventory.values() if r["device_id"]==2)==1972
ids=set(inventory)
raw_histogram=Counter();by_field=Counter();by_date=Counter()
db=web.open_db()
errors=[];totals=Counter();site_totals=Counter()
def query(sql,args=()):
    if not sql.startswith("SELECT "):raise ValueError("SELECT only")
    cur.execute(sql,args)
    return cur.fetchall()
def one(sql,args=()):
    rows=query(sql,args)
    if len(rows)!=1:raise ValueError("Expected one row")
    return rows[0]
def begin():
    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
def source(fid,cache):
    if fid not in cache:
        cache[fid]=verified_frame(cur,one(FRAME_SQL+"WHERE f.id=%s",(fid,)))
    return cache[fid]
def nearest(frame,addr,before,cache):
    stamp=frame["captured_at_utc"]
    # Wider search only to quantify missing proof. Eligibility remains 600 seconds.
    lo,hi=(stamp-timedelta(hours=1),stamp) if before else (stamp,stamp+timedelta(hours=1))
    op="<" if before else ">"
    order="DESC" if before else "ASC"
    rows=query("SELECT r.frame_id FROM rakurs_modbus_register_samples r "
        "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
        "AND r.observed_at_utc BETWEEN %s AND %s AND r.observed_at_utc"+op+"%s "
        "AND r.quality='good' AND r.ingest_source IN "+SOURCE_SQL+
        " ORDER BY r.observed_at_utc "+order+",r.poll_id "+order+",r.frame_id "+order+" LIMIT 1",
        (frame["device_id"],addr,lo,hi,stamp))
    if not rows:return None
    x=source(rows[0]["frame_id"],cache)
    offset=addr-x["start_address"]
    if not 0<=offset<len(x["words"]):raise ValueError("Source register span mismatch")
    if any(x[k]!=frame[k] for k in ("device_id","slave_id","serial_number","transport")):
        raise ValueError("Source device identity mismatch")
    return {"frame_id":x["frame_id"],"poll_id":x["poll_id"],"at":x["captured_at_utc"],"word":x["words"][offset]}
def variants(b):
    return [(parse_json(b["identity_words_json"]),b["mapping_revision"]),*approved_identity_variants(b)]
def vacant_keys(frame,bs):
    did=frame["device_id"];at=frame["captured_at_utc"]
    def occupied(table,col,keys):
        out=set()
        for key in sorted(set(keys)):
            rows=query("SELECT "+col+" FROM "+table+" FORCE INDEX (PRIMARY)"
                       +" WHERE device_id=%s AND "+col+"=%s AND observed_at_utc=%s",
                       (did,key,at))
            if rows:out.add(key)
        return out
    fields=[b["field_id"] for b in bs]
    signals=[b["signal_id"] for b in bs if b["signal_id"] is not None]
    e=occupied("rakurs_decoded_evidence","field_id",fields)
    f=occupied("rakurs_modbus_field_samples","field_id",fields)
    s=occupied("rakurs_samples","signal_id",signals)
    return e,f,s

def check_frame(fid):
    begin()
    frame=source(fid,{})
    row=inventory[fid]
    if (frame["poll_id"]>checkpoint or frame["poll_id"]>source_scope["checkpoint"] or
        frame["poll_id"]!=row["poll_id"] or frame["device_id"]!=row["device_id"] or
        frame["captured_at_utc"]!=datetime.fromisoformat(row["at"])):
        raise ValueError("Frame inventory identity mismatch")
    did=frame["device_id"]
    bs=[b for b in bindings if b["device_id"]==did and b["function_code"]==frame["function_code"]
        and frame["start_address"]<=b["start_address"]
        and b["start_address"]+binding_span(b)<=frame["start_address"]+frame["requested_count"]]
    target={field:state for state,fields in row["by_state"].items() for field in fields}
    if len(target)!=row["missing_fields"]:raise ValueError("Duplicate target fields")
    bs=[b for b in bs if b["field_id"] in target]
    if len(bs)!=len(target):raise ValueError("Missing target binding")
    e,f,s=vacant_keys(frame,bs)
    states=Counter();site=Counter();qualified=[];details=[];pending=[]
    def record(b,state,words=None):
        field=b["field_id"]
        states[state]+=1
        details.append((b,state,words))
    for b in bs:
        field=b["field_id"];sid=b["signal_id"]
        off=b["start_address"]-frame["start_address"]
        words=[frame["words"][off+i] for i in binding_offsets(b)]
        if target[field]=="evidence_mismatch":
            actual=query("SELECT frame_id,poll_id,signal_id,mapping_revision FROM rakurs_decoded_evidence "
                         "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",
                         (did,field,frame["captured_at_utc"]))
            emit("EVIDENCE_REVIEW",frame_id=fid,field_id=field,device=did,at=frame["captured_at_utc"],
                 actual=actual,expected_poll=frame["poll_id"],expected_signal=sid,
                 approved_revisions=approved_mapping_revisions(b),raw_words=words)
            record(b,"evidence_conflict_review",words);continue
        if field in e:
            record(b,"evidence_now_present_review",words);continue
        if field in f or (sid is not None and sid in s):
            record(b,"occupied_conflict",words);continue
        number,value,raw_state=decode_words(words,parse_json(b["rule_json"]))
        if raw_state!="good":
            # Conditional on the current rule; not proof of historical identity.
            record(b,"current_rule_rejected_"+raw_state,words)
        else:pending.append(b)
    bs=pending
    addresses={int(k) for b in bs for k in parse_json(b["identity_words_json"])}
    strict={};pair={};cache={};span=None;changed=[];both=False
    if bs:
        if addresses!=IDENTITY_ADDRESSES:raise ValueError("Unexpected identity inventory")
        strict=identity_for(cur,frame,addresses)
        # Do not look up retrospective identity when all current rules strictly decode.
        if any(decode_binding(b,frame,strict) is None for b in bs):
            pair={a:(nearest(frame,a,True,cache),nearest(frame,a,False,cache)) for a in sorted(addresses)}
            observed=[x for lr in pair.values() for x in lr if x]
            both=all(a and b for a,b in pair.values())
            span=(max(x["at"] for x in observed)-min(x["at"] for x in observed)).total_seconds() if both else None
            changed=[a for a,(l,r) in pair.items() if l and r and l["word"]!=r["word"]]
    for b in bs:
        field=b["field_id"];sid=b["signal_id"];v=None;proof=None
        if field in f or (sid is not None and sid in s):state="occupied_conflict"
        else:
            v=decode_binding(b,frame,strict)
            if v is not None and v["state"]=="good":state="strict_good_vacant"
            elif v is not None:state="strict_value_rejected"
            else:
                matches=[];outside=False
                for expected,rev in variants(b):
                    if set(map(int,expected))!=addresses or any(expected.get(k)!=word for k,word in strict.items()):continue
                    wanted={int(k):v for k,v in expected.items()}
                    if not both or any(l["word"]!=wanted[a] or r["word"]!=wanted[a] for a,(l,r) in pair.items()):continue
                    if span is not None and span>LIMIT_SECONDS:
                        outside=True;continue
                    evidence=[{"address":a,"before":{"frame_id":l["frame_id"],"matches":True},
                               "after":{"frame_id":r["frame_id"],"matches":True}} for a,(l,r) in pair.items()]
                    accepted=accepted_identity(frame,wanted,evidence,cache)
                    if accepted:matches.append((accepted,rev))
                if len(matches)>1:state="ambiguous_identity"
                elif len(matches)==1:
                    (identity,proof),rev=matches[0]
                    v=decode_binding(b,frame,identity)
                    state=("bracket_good_vacant" if v and v["state"]=="good" and v["mapping_revision"]==rev else "bracket_value_rejected")
                elif outside:state="matching_brackets_outside_600s"
                elif changed:state="identity_changed_between_brackets"
                elif not both:state="missing_bracket_observations"
                else:state="identity_not_approved_or_proof_rejected"
        if state in ("strict_good_vacant","bracket_good_vacant"):
            sv=dashboard_value(v["value_decimal"],b["field_unit"],b["signal_unit"]) if sid is not None else None
            if sv is not None and (abs(sv)>=D("1000000000000000") or sv!=sv.quantize(D(".000000001"))):
                state="signal_precision_rejected"
            else:
                qualified.append(dict(frame_id=fid,poll_id=frame["poll_id"],device=did,field_id=field,signal_id=sid,
                    signal_key=b["signal_key"],at=frame["captured_at_utc"],value=v["value_decimal"],text_value=v["value_text"],
                    raw_words=v["words"],mapping_revision=v["mapping_revision"],signal_value=sv,policy=state,proof=proof))
        record(b,state,v["words"] if v else None)
    db.rollback()
    if sum(states.values())!=len(target):raise ValueError("Incomplete field accounting")
    for r in qualified:emit("RECOVERY_QUALIFIED_FIELD",**r)
    totals.update(states)
    for b,state,words in details:
        field=b["field_id"]
        by_field[did,field,b["field_key"],state]+=1
        by_date[frame["captured_at_utc"].date().isoformat(),state]+=1
        if did==1 and field==119:
            raw_histogram[state,tuple(words or ())]+=1
    emit("RECOVERY_FRAME",frame_id=fid,device=did,at=frame["captured_at_utc"],fields=len(target),
         strict_addresses=len(strict),span_seconds=span,changed_addresses=changed,states=dict(states))
    if pair:
        emit("RETRO_IDENTITY_PROOF",frame_id=fid,addresses=[{"address":a,"before":l,"after":r} for a,(l,r) in pair.items()])

try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin()
        checkpoint=one("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")["last_poll_id"]
        bindings=query("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                        "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                        "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                        "AND m.member_verified=1 AND m.transport_verified=1")
        db.rollback()
        assert len(bindings)==426
        assert checkpoint>=source_scope["checkpoint"]
        b119=next(b for b in bindings if (b["device_id"],b["field_id"])==(1,119))
        emit("REGISTER119_RULE",field_key=b119["field_key"],rule=parse_json(b119["rule_json"]),mapping_revision=b119["mapping_revision"])
        for fid in sorted(ids):
            for attempt in (1,2):
                try:check_frame(fid);break
                except Exception as exc:
                    db.rollback()
                    if attempt==1 and isinstance(exc,OperationalError) and exc.args[0] in (1205,1213,3024):
                        emit("RETRO_RETRY",frame_id=fid,error=repr(exc));continue
                    errors.append("frame_"+str(fid));emit("RETRO_ERROR",frame_id=fid,error=repr(exc));break
finally:db.close()
for (did,fid,key,state),count in sorted(by_field.items()):
    emit("RECOVERY_FIELD_SUMMARY",device=did,field_id=fid,field_key=key,state=state,count=count)
for (day,state),count in sorted(by_date.items()):
    emit("RECOVERY_DAY_SUMMARY",date_utc=day,state=state,count=count)
for (state,words),count in sorted(raw_histogram.items()):
    emit("REGISTER119_HISTOGRAM",state=state,raw_words=words,count=count)
if sum(totals.values())!=2884:errors.append("incomplete_field_accounting")
emit("RECOVERY_SUMMARY",frames=len(ids),expected_fields=2884,classified_fields=sum(totals.values()),
     states=dict(totals),errors=errors,policy=POLICY,limit_seconds=LIMIT_SECONDS,mode="read_only")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("FULL_RECOVERY_QUALIFICATION="+("INCOMPLETE" if errors else "COMPLETE"))
raise SystemExit(bool(errors))
PY
