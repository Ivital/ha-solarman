"""V1062: exact read-only recovery manifest and R12 archive inventory.

Inputs are the original, hash-pinned V1060/V1061 logs. No INSERT, UPDATE,
DELETE, replay, approval, or acquisition changes. A bracket-based result
is a proposed retrospective authorization, NOT a production decoder rule.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import json
import sys
import time

from standalone import app
from standalone.decoder_worker import FRAME_SQL, verified_frame
from standalone.verified_decode import decode_binding, dashboard_value, parse_json

HASHES = (
    "19fe66d608167cf090d6d19ac1fb8e4b2f720ee87e5f121a6c62960c84914050",
    "5e0d831c0605a1ad5f109fb3285f6a2e9640787540d875b429ede2b7b78e1e9d",
)
CHECKPOINT = 1619199
START = datetime(2026,12,3,22)
END = datetime(2026,12,17,17,30,5,47969)

def emit(tag, **kw):
    print(tag,json.dumps(kw,default=str,sort_keys=True,ensure_ascii=False),flush=True)

def read_log(path, digest, prefix, complete):
    data=Path(path).read_bytes()
    if sha256(data).hexdigest()!=digest:
        raise ValueError("Input log hash mismatch: "+str(path))
    lines=data.decode("utf-8").splitlines()
    if complete not in lines:
        raise ValueError("Incomplete input log")
    return [json.loads(line[len(prefix)+1:]) for line in lines if line.startswith(prefix+" ")]

def frame(c,fid,cache):
    if fid not in cache:
        c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
        raw=c.fetchone()
        if not raw:raise ValueError("Missing physical frame "+str(fid))
        cache[fid]=verified_frame(c,raw)
    return cache[fid]

def endpoint(c,target,brackets,side,cache):
    words={};source_ids={};ages=[]
    for address,pair in brackets.items():
        point=pair[side]
        if point is None:continue
        source=frame(c,point["frame"],cache)
        if (source["device_id"],source["slave_id"],source["serial_number"]) != (
                target["device_id"],target["slave_id"],target["serial_number"]):
            raise ValueError("Identity source mismatch")
        if source["function_code"]!=3 or str(source["captured_at_utc"])!=point["at"]:
            raise ValueError("Identity source metadata mismatch")
        age=(source["captured_at_utc"]-target["captured_at_utc"]).total_seconds()
        if abs(age-point["age_seconds"])>0.000001 or (side=="before" and age>0) or (side=="after" and age<0):
            raise ValueError("Identity source time mismatch")
        offset=int(address)-source["start_address"]
        if not 0<=offset<len(source["words"]):raise ValueError("Missing identity word")
        value=source["words"][offset]
        if point["value"]!="<redacted>" and point["value"]!=value:
            raise ValueError("Identity value changed")
        words[address]=value;source_ids[address]=source["frame_id"];ages.append(abs(age))
    return words,source_ids,max(ages,default=None)

def exact_rows(c,b,target):
    d=b["device_id"];ts=target["captured_at_utc"]
    c.execute("SELECT frame_id,poll_id,signal_id,mapping_revision FROM rakurs_decoded_evidence "
        "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",(d,b["field_id"],ts))
    e=c.fetchone()
    c.execute("SELECT value_decimal,value_text,raw_registers_json,quality,ingest_source FROM rakurs_modbus_field_samples "
        "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",(d,b["field_id"],ts))
    f=c.fetchone()
    s=None
    if b["signal_id"] is not None:
        c.execute("SELECT value_decimal,quality,ingest_source FROM rakurs_samples "
            "WHERE device_id=%s AND signal_id=%s AND observed_at_utc=%s",(d,b["signal_id"],ts))
        s=c.fetchone()
    return e,f,s

def result(b,target,identity):
    r=decode_binding(b,target,identity)
    if not r or r["state"]!="good":return None
    return dict(revision=r["mapping_revision"],words=r["words"],field=r["value_decimal"],
        text=r["value_text"],signal=dashboard_value(r["value_decimal"],b["field_unit"],b["signal_unit"])
        if b["signal_id"] is not None else None)

def same_values(a,b):
    return a is not None and b is not None and all(a[k]==b[k] for k in ("words","field","text","signal"))

def audit(c,entries,identities):
    c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "JOIN rakurs_parallel_members p ON p.device_id=d.id "
        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
        "WHERE b.enabled=1 AND d.kind='inverter' AND p.member_kind='physical' "
        "AND p.member_verified=1 AND p.transport_verified=1")
    bindings={(b["device_id"],b["field_id"]):b for b in c.fetchall()}
    grouped=defaultdict(list)
    for e in entries:grouped[e["frame"]].append(e)
    counts=Counter();signals=Counter();manifest=[]
    for fid,rows in sorted(grouped.items()):
        cache={}
        target=frame(c,fid,cache)
        item=identities[fid]
        if target["poll_id"]>CHECKPOINT or (target["device_id"],target["poll_id"],str(target["captured_at_utc"]))!=(
                item["device"],item["poll"],item["at"]):
            raise ValueError("Target differs from prior audit")
        prior,prior_ids,prior_age=endpoint(c,target,item["brackets"],"before",cache)
        later,later_ids,later_age=endpoint(c,target,item["brackets"],"after",cache)
        for e in rows:
            b=bindings[e["device"],e["field_id"]]
            if (e["device"],e["poll"],e["at_utc"],e["field"],e["signal_id"])!=(
                    target["device_id"],target["poll_id"],str(target["captured_at_utc"]),b["field_key"],b["signal_id"]):
                raise ValueError("Candidate key changed")
            ev,field,signal=exact_rows(c,b,target)
            a=result(b,target,prior)
            z=result(b,target,later)
            st=item["status"]
            plan="blocked"
            if e["state"]=="historical_revision_not_current":
                if (not ev or not field or ev["frame_id"]!=fid or ev["poll_id"]!=e["poll"] or
                    ev["mapping_revision"]!=e["stored_revision"] or ev["signal_id"]!=b["signal_id"] or
                    field["quality"]!="good" or field["ingest_source"]!="rakurs_verified_decoder" or
                    not same_values(a,z) or field["value_decimal"]!=a["field"] or
                    field["value_text"]!=a["text"] or parse_json(field["raw_registers_json"])!=a["words"]):
                    raise ValueError("Historical PF differs from V1060")
                plan="pf_document_only"
            else:
                if ev is not None or field is not None or signal is not None:
                    plan="existing_record_review"
                elif st=="matching_brackets_review_required" and same_values(a,z) and a["revision"]==z["revision"]:
                    if prior_age is not None and prior_age<=900 and later_age is not None and later_age<=900:
                        plan="proposed_same_profile"
                elif st=="future_only_review_required" and z and later_age is not None and later_age<=6:
                    plan="startup_future_only_review"
                elif item["group"]=="incomplete" and st=="identity_transition_or_mixed_observation" and same_values(a,z):
                    plan="equivalent_values_revision_ambiguous"
                elif item["group"]=="not_approved":
                    plan="unapproved_identity_quarantine"
            if (a and a["words"]!=e["words"]) or (z and z["words"]!=e["words"]):
                raise ValueError("Decoded words differ from V1060")
            counts[plan]+=1
            signals[plan]+=int(b["signal_id"] is not None)
            rec=dict(device=e["device"],field_id=e["field_id"],field=b["field_key"],signal_id=b["signal_id"],
                frame=fid,poll=e["poll"],at_utc=e["at_utc"],classification=plan,
                before=a,after=z,before_source_frames=prior_ids,after_source_frames=later_ids,
                max_before_seconds=prior_age,max_after_seconds=later_age,
                old_revision=e["stored_revision"],write_authorized=False)
            # Convert Decimals/datetimes before hashing; no serial words in output.
            rec=json.loads(json.dumps(rec,default=str))
            manifest.append(rec)
            emit("V1062_MANIFEST_ROW",**rec)
        emit("V1062_FRAME",frame=fid,processed_fields=len(rows),status=st)
    digest=sha256(json.dumps(manifest,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
    emit("V1062_MANIFEST",fields=len(manifest),counts=dict(counts),signal_counts=dict(signals),
         manifest_sha256=digest,proposed_max_bracket_age_seconds=900,write_authorized=False)
    return counts

def inventory(c):
    # Scan every stored good FC03 R12 observation in the fixed archive scope.
    # Other register families are deliberately not rescanned.
    counts=defaultdict(Counter);verified=Counter();events=[]
    a=START
    while a<END:
        end=min(a+timedelta(hours=1),END)
        for device in (1,2):
            c.execute("SELECT frame_id,poll_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples "
                "FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=3 "
                "AND register_address=12 AND observed_at_utc >= %s AND observed_at_utc < %s "
                "AND quality='good' AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "ORDER BY observed_at_utc,poll_id,frame_id",(device,a,end))
            rows=c.fetchall();cache={}
            for r in rows:
                if r["poll_id"]>CHECKPOINT:continue
                v=r["raw_uint16"]
                counts[device][v]+=1
                if v!=53770:
                    f=frame(c,r["frame_id"],cache)
                    off=12-f["start_address"]
                    if f["device_id"]!=device or f["slave_id"]!=device or f["poll_id"]!=r["poll_id"] or f["captured_at_utc"]!=r["observed_at_utc"] or not 0<=off<len(f["words"]) or f["words"][off]!=v:
                        raise ValueError("R12 raw/ADU mismatch")
                    verified[device,v]+=1
                    event=dict(device=device,frame=f["frame_id"],poll=f["poll_id"],at=f["captured_at_utc"],value=v,hex=hex(v),span=[f["start_address"],f["requested_count"]])
                    events.append(event)
                    emit("V1062_R12_EVENT",**event)
        a=end
        if a.minute==0 and a.hour%6==0:
            emit("V1062_R12_PROGRESS",end_utc=a,observations=sum(sum(x.values()) for x in counts.values()))
    emit("V1062_R12_SUMMARY",counts={d:dict(v) for d,v in counts.items()},
        nonstandard_wire_verified={str(k):v for k,v in verified.items()},events=len(events),
        complete_scope=True)

def main():
    if len(sys.argv)!=3:raise SystemExit("Expected original V1060 and V1061 log paths")
    entries=read_log(sys.argv[1],HASHES[0],"V1060_CANDIDATE","V1060_DRY_RUN=COMPLETE")
    identities_list=read_log(sys.argv[2],HASHES[1],"V1061_FRAME","V1061_IDENTITY_AUDIT=COMPLETE")
    identities={x["frame"]:x for x in identities_list}
    if len(entries)!=504 or len(identities_list)!=54 or len(identities)!=54 or set(identities)!={x["frame"] for x in entries}:
        raise ValueError("Input manifest scope mismatch")
    if len({(e["device"],e["field_id"],e["at_utc"]) for e in entries})!=504:
        raise ValueError("Duplicate candidate")
    db=app.open_db()
    t=time.monotonic()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
            c.execute("SET SESSION TRANSACTION READ ONLY")
            c.execute("START TRANSACTION READ ONLY")
            emit("V1062_SCOPE",candidate_fields=504,frames=54,checkpoint=CHECKPOINT,
                start_utc=START,end_utc=END,mode="read_only")
            try:counts=audit(c,entries,identities)
            finally:db.rollback()
            # Short transactions per archive scan are not required for writes,
            # but use autocommit for this fixed historical read-only inventory.
            db.autocommit(True)
            inventory(c)
            emit("V1062_SUMMARY",counts=dict(counts),elapsed=round(time.monotonic()-t,2),
                 write_authorized=False,raw_archive_changed=False,identity_policy_changed=False)
            print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1062_MANIFEST_AUDIT=COMPLETE")
    finally:db.close()

if __name__=="__main__":main()
