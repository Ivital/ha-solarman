"""V1062: explicit retrospective recovery of 350 same-profile fields.

Default is read-only plan. Apply requires the separately installed journal
schema, an exact manifest digest, an exclusive local receipt, and explicit
operator authorization. No change to the live decoder or Modbus acquisition.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path

DIGEST = "c4f443bf4a8e3f97719177a8b776dd56629b0a0db14f593b6ec18b301dc70395"
CHECKPOINT = 1619199
POLICY = "v1062_same_approved_profile_brackets_900s"
JOURNAL = "rakurs_historical_replay_evidence"
SOURCE = "rakurs_verified_decoder"
COUNTS = {"proposed_same_profile":350, "startup_future_only_review":14,
          "equivalent_values_revision_ambiguous":67,
          "unapproved_identity_quarantine":68, "pf_document_only":5}
SCHEMA = """-- Use existing ops/v141_historical_replay_evidence.sql.
-- Do not create a second provenance table.
-- DBA must verify exact table schema and narrowly scoped grants.
""".strip()

def canonical(x):
    return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=False,default=str)

def digest(x):
    return sha256(canonical(x).encode()).hexdigest()

def emit(tag, **data):
    print(tag,canonical(data),flush=True)

def load_manifest(path):
    lines=Path(path).read_text(encoding="utf-8").splitlines()
    if "V1062_MANIFEST_AUDIT=COMPLETE" not in lines:
        raise ValueError("Incomplete manifest")
    rows=[json.loads(x.split(" ",1)[1]) for x in lines if x.startswith("V1062_MANIFEST_ROW ")]
    if len(rows)!=504 or digest(rows)!=DIGEST or Counter(x["classification"] for x in rows)!=COUNTS:
        raise ValueError("Manifest differs from the reviewed V1062 scope")
    if len({(r["device"],r["field_id"],r["at_utc"]) for r in rows})!=504:
        raise ValueError("Duplicate field key")
    if any(r["write_authorized"] is not False for r in rows):
        raise ValueError("Unexpected input authorization")
    chosen=[r for r in rows if r["classification"]=="proposed_same_profile"]
    keys=[(r["device"],r["signal_id"],r["at_utc"]) for r in chosen if r["signal_id"] is not None]
    if len(keys)!=332 or len(set(keys))!=332 or len({r["frame"] for r in chosen})!=36:
        raise ValueError("Unexpected target count")
    return chosen

def exact_value(a,b):
    return (a is None and b is None) or (a is not None and b is not None and Decimal(str(a))==Decimal(str(b)))

def save_receipt(path, body):
    # Exclusive durable receipt. Never overwrite a previous attempt.
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        f.write(canonical(body)+"\n")
        f.flush()
        os.fsync(f.fileno())
    parent=os.open(str(Path(path).resolve().parent),os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(parent)
    finally:os.close(parent)

def recheck(c,rows,*,journal_exists):
    from standalone.decoder_worker import FRAME_SQL, verified_frame
    from standalone.verified_decode import (decode_binding, dashboard_value, parse_json,
        approved_mapping_revisions)
    cache={}
    identity_cache={}
    def frame(fid):
        if fid not in cache:
            c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
            raw=c.fetchone()
            if not raw:raise ValueError("Missing frame")
            cache[fid]=verified_frame(c,raw)
        return cache[fid]
    c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "JOIN rakurs_parallel_members p ON p.device_id=d.id LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
        "WHERE b.enabled=1 AND d.kind='inverter' AND p.member_kind='physical' "
        "AND p.member_verified=1 AND p.transport_verified=1")
    bindings={(b["device_id"],b["field_id"]):b for b in c.fetchall()}
    def nearest(target,source_ids,before):
        key=(target["frame_id"],before,tuple(sorted(source_ids.items())))
        if key in identity_cache:return identity_cache[key]
        ts=target["captured_at_utc"]
        lo,hi=(ts-timedelta(seconds=900),ts) if before else (ts,ts+timedelta(seconds=900))
        order="DESC" if before else "ASC"
        words={};ages=[]
        for address,fid in sorted(source_ids.items()):
            a=int(address)
            c.execute("SELECT frame_id,raw_uint16,observed_at_utc FROM rakurs_modbus_register_samples "
                "WHERE device_id=%s AND function_code=3 AND register_address=%s "
                "AND observed_at_utc BETWEEN %s AND %s AND quality='good' "
                "AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "ORDER BY observed_at_utc "+order+",poll_id "+order+",frame_id "+order+" LIMIT 1",
                (target["device_id"],a,lo,hi))
            r=c.fetchone()
            if not r or r["frame_id"]!=fid:raise ValueError("Nearest identity evidence changed")
            src=frame(fid)
            if (src["device_id"],src["slave_id"],src["serial_number"],src["function_code"],src["captured_at_utc"])!=(
                target["device_id"],target["slave_id"],target["serial_number"],3,r["observed_at_utc"]):
                raise ValueError("Identity source differs")
            if src["transport"]!=target["transport"] or (
                before and not (src["captured_at_utc"]<ts and src["poll_id"]<target["poll_id"])) or (
                not before and not (src["captured_at_utc"]>ts and src["poll_id"]>target["poll_id"])):
                raise ValueError("Identity source order/transport mismatch")
            off=a-src["start_address"]
            if not 0<=off<len(src["words"]) or src["words"][off]!=r["raw_uint16"]:
                raise ValueError("Identity raw mismatch")
            words[address]=src["words"][off]
            ages.append(abs((src["captured_at_utc"]-ts).total_seconds()))
        identity_cache[key]=(words,max(ages,default=None))
        return identity_cache[key]
    plan=[]
    for r in rows:
        target=frame(r["frame"])
        d,field,ts=r["device"],r["field_id"],datetime.fromisoformat(r["at_utc"])
        b=bindings[d,field]
        if (target["device_id"],target["slave_id"],target["poll_id"],target["captured_at_utc"],target["function_code"])!=(d,d,r["poll"],ts,3) or r["poll"]>CHECKPOINT:
            raise ValueError("Target frame changed")
        if b["field_key"]!=r["field"] or b["signal_id"]!=r["signal_id"]:
            raise ValueError("Binding key changed")
        before,age_before=nearest(target,r["before_source_frames"],True)
        after,age_after=nearest(target,r["after_source_frames"],False)
        expected=parse_json(b["identity_words_json"])
        if set(before)!=set(expected) or before!=after or age_before!=r["max_before_seconds"] or age_after!=r["max_after_seconds"]:
            raise ValueError("Identity endpoints differ")
        a=decode_binding(b,target,before)
        z=decode_binding(b,target,after)
        if not a or a!=z or a["state"]!="good" or a["mapping_revision"] not in approved_mapping_revisions(b):
            raise ValueError("Unapproved or inconsistent decoding")
        value=dashboard_value(a["value_decimal"],b["field_unit"],b["signal_unit"]) if b["signal_id"] is not None else None
        for x in (r["before"],r["after"]):
            if (x["revision"]!=a["mapping_revision"] or x["words"]!=a["words"] or
                x["text"]!=a["value_text"] or not exact_value(x["field"],a["value_decimal"]) or
                not exact_value(x["signal"],value)):
                raise ValueError("Manifest values changed")
        c.execute("SELECT frame_id,poll_id,signal_id,mapping_revision FROM rakurs_decoded_evidence "
            "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",(d,field,ts))
        ev=c.fetchone()
        c.execute("SELECT value_decimal,value_text,raw_registers_json,quality,ingest_source FROM rakurs_modbus_field_samples "
            "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",(d,field,ts))
        fs=c.fetchone()
        ss=None
        if b["signal_id"] is not None:
            c.execute("SELECT value_decimal,quality,ingest_source FROM rakurs_samples "
                "WHERE device_id=%s AND signal_id=%s AND observed_at_utc=%s",(d,b["signal_id"],ts))
            ss=c.fetchone()
        proof=dict(manifest_row=r,manifest_sha256=DIGEST,policy=POLICY,identity_equal=True)
        ph=digest(proof)
        j=None
        if journal_exists:
            c.execute("SELECT frame_id,poll_id,device_id,observed_at_utc,mapping_revision,policy,proof_json "
                "FROM "+JOURNAL+" WHERE frame_id=%s AND field_id=%s",(r["frame"],field))
            j=c.fetchone()
        status="insert"
        if any(x is not None for x in (ev,fs,ss,j)):
            if (not ev or not fs or not j or
                (ev["frame_id"],ev["poll_id"],ev["signal_id"],ev["mapping_revision"])!=(r["frame"],r["poll"],b["signal_id"],a["mapping_revision"]) or
                fs["quality"]!="good" or fs["ingest_source"]!=SOURCE or not exact_value(fs["value_decimal"],a["value_decimal"]) or
                fs["value_text"]!=a["value_text"] or parse_json(fs["raw_registers_json"])!=a["words"] or
                (j["frame_id"],j["poll_id"],j["device_id"],j["observed_at_utc"],j["mapping_revision"],j["policy"])!=(
                    r["frame"],r["poll"],d,ts,a["mapping_revision"],POLICY) or digest(parse_json(j["proof_json"]))!=ph or
                (b["signal_id"] is not None and (not ss or ss["quality"]!="good" or ss["ingest_source"]!=SOURCE or not exact_value(ss["value_decimal"],value)))):
                raise ValueError("Existing or partial/conflicting publication; no overwrite: "+str((d,field,ts)))
            status="already_applied"
        plan.append(dict(row=r,binding=b,target=target,decoded=a,proof=proof,proof_hash=ph,status=status))
    return plan

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--schema",action="store_true")
    p.add_argument("--manifest")
    p.add_argument("--apply",action="store_true")
    p.add_argument("--decoder-preflight",action="store_true")
    p.add_argument("--approve-manifest")
    p.add_argument("--receipt")
    args=p.parse_args()
    if args.schema:
        if args.apply:raise ValueError("Schema print cannot apply")
        print(SCHEMA)
        return
    if not args.manifest:raise ValueError("Manifest required")
    rows=load_manifest(args.manifest)
    if args.apply and (args.approve_manifest!=DIGEST or not args.receipt):
        raise PermissionError("Exact manifest approval and exclusive receipt required")
    if args.apply or args.decoder_preflight:
        from standalone.decoder_worker import connect
        db=connect()
    else:
        from standalone import app
        db=app.open_db()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
            c.execute("SET SESSION innodb_lock_wait_timeout=5")
            if not args.apply:
                c.execute("SET SESSION TRANSACTION READ ONLY")
                c.execute("START TRANSACTION READ ONLY")
            else:
                db.begin()
                # Same checkpoint lock as live decoder; never update it.
                c.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
                if c.fetchone()["last_poll_id"]<CHECKPOINT:raise ValueError("Checkpoint regressed")
            c.execute("SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME IN ('rakurs_modbus_field_samples','rakurs_samples','rakurs_decoded_evidence',%s)",(JOURNAL,))
            engines={r["TABLE_NAME"]:r["ENGINE"] for r in c.fetchall()}
            if any(engines.get(t)!="InnoDB" for t in ("rakurs_modbus_field_samples","rakurs_samples","rakurs_decoded_evidence")):
                raise ValueError("Transactional storage required")
            exists=JOURNAL in engines
            if (args.apply or args.decoder_preflight) and engines.get(JOURNAL)!="InnoDB":
                raise ValueError("Install and review journal schema first")
            if exists:
                c.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",(JOURNAL,))
                if {x["COLUMN_NAME"] for x in c.fetchall()}!={"frame_id","field_id","device_id","poll_id","observed_at_utc","mapping_revision","policy","proof_json","replayed_at_utc"}:
                    raise ValueError("Unexpected V141 journal schema")
                c.execute("SELECT COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX",(JOURNAL,))
                if [x["COLUMN_NAME"] for x in c.fetchall()]!=["frame_id","field_id"]:
                    raise ValueError("Unexpected journal primary key")
            if args.decoder_preflight:
                c.execute("SHOW GRANTS FOR CURRENT_USER")
                grants=[str(next(iter(x.values()))) for x in c.fetchall()]
                emit("V1062_DECODER_GRANTS",grants=grants)
            plan=recheck(c,rows,journal_exists=exists)
            counts=Counter(x["status"] for x in plan)
            emit("V1062_APPLY_PLAN",manifest_sha256=DIGEST,counts=dict(counts),
                 target_fields=350,target_signals=332,journal_exists=exists,apply=args.apply)
            if not args.apply:
                db.rollback()
                print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1062_APPLY_PREFLIGHT=COMPLETE")
                return
            pending=[x for x in plan if x["status"]=="insert"]
            # Lock exact binding rows; reject any concurrent rule/identity change.
            for d,f in sorted({(x["binding"]["device_id"],x["binding"]["field_id"]) for x in plan}):
                expected=next(x["binding"] for x in plan if (x["binding"]["device_id"],x["binding"]["field_id"])==(d,f))
                c.execute("SELECT * FROM rakurs_decoder_bindings WHERE device_id=%s AND field_id=%s FOR SHARE",(d,f))
                actual=c.fetchone()
                if not actual or any(actual[k]!=expected[k] for k in actual):
                    raise ValueError("Binding changed during recovery")
            save_receipt(args.receipt,dict(manifest_sha256=DIGEST,policy=POLICY,
                state="precommit",targets=[dict(row=x["row"],proof_sha256=x["proof_hash"],
                prior_state="absent" if x["status"]=="insert" else "already_applied") for x in plan]))
            from standalone.verified_decode import write_decoded
            for x in pending:
                r,b,t,a=x["row"],x["binding"],x["target"],x["decoded"]
                if not write_decoded(db,b,t,a):raise ValueError("Unexpected existing decoded evidence")
                c.execute("INSERT INTO "+JOURNAL+" (frame_id,field_id,device_id,poll_id,observed_at_utc,"
                    "mapping_revision,policy,proof_json,replayed_at_utc) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))",
                    (r["frame"],r["field_id"],r["device"],r["poll"],t["captured_at_utc"],
                    a["mapping_revision"],POLICY,canonical(x["proof"])))
                if c.rowcount!=1:raise ValueError("Journal insert failed")
            checked=recheck(c,rows,journal_exists=True)
            if any(x["status"]!="already_applied" for x in checked):
                raise ValueError("Transactional acceptance failed")
            db.commit()
            emit("V1062_APPLY_COMMITTED",fields=len(pending),signals=sum(x["binding"]["signal_id"] is not None for x in pending),
                evidence=len(pending),journal=len(pending),verified_fields=len(checked))
            print("MODBUS_COMMANDS_SENT=0\nV1062_APPLY=COMPLETE")
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

if __name__=="__main__":main()
