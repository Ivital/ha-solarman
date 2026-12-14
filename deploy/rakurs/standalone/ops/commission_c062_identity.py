#!/usr/bin/env python3
"""Approve the reviewed MASTER C060 -> C062 exact identity, without replacing history.

--prepare-schema adds a nullable JSON column only. No profile is approved.
--approve requires the new reader and decoder code installed from green main.
No Modbus I/O, no checkpoint reset, no existing sample/evidence writes.
"""
import argparse
import json
import os
from datetime import timedelta
from pathlib import Path
from standalone.commission_production_pair import connect, EXPECTED
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import parse_json, rule_revision

IDENTITY={str(a) for a in (3,4,5,6,7,11,12,14,15,17,18,19,20)}
COUNT=220
OLD=49248
NEW=49250

def require_approval(token):
    print("Type "+token+": ",end="",flush=True)
    with open("/dev/tty",encoding="utf-8") as tty:
        if tty.readline().strip()!=token:
            raise PermissionError("Explicit operator approval required")

def candidate(binding, observed, frame_id, approved_at):
    if (binding["device_id"]!=1 or binding["enabled"]!=1
            or binding["serial_number"]!=EXPECTED[1]):
        raise ValueError("Unexpected MASTER binding")
    old=parse_json(binding["identity_words_json"])
    rule=parse_json(binding["rule_json"])
    if not isinstance(old,dict) or set(old)!=IDENTITY or old["18"]!=OLD:
        raise ValueError("Unexpected canonical C060 identity")
    if any(type(v) is not int or not 0<=v<=65535 for v in old.values()):
        raise ValueError("Invalid identity word")
    if b"".join(old[str(a)].to_bytes(2,"big") for a in range(3,8)).decode("ascii")!=binding["serial_number"]:
        raise ValueError("Canonical serial mismatch")
    expected={**old,"18":NEW}
    if observed!=expected:
        raise ValueError("C062 identity differs in more than the approved register")
    args=(binding["serial_number"],binding["function_code"],binding["start_address"],binding["word_count"])
    base=rule_revision(rule,old,*args)
    if base!=binding["mapping_revision"]:
        raise ValueError("Canonical mapping revision mismatch")
    revision=rule_revision(rule,expected,*args)
    return {"base_revision":base,"mapping_revision":revision,"identity":expected,
            "approval":"C060-to-C062 exact communication firmware identity; 220/220 candidate fields reviewed",
            "identity_frame_id":frame_id,"approved_at_utc":str(approved_at)}

def column_exists(cur):
    cur.execute("SELECT DATA_TYPE AS kind FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rakurs_decoder_bindings' "
                "AND COLUMN_NAME='identity_variants_json'")
    row=cur.fetchone()
    if row and row["kind"].lower()!="json":
        raise ValueError("Unexpected identity variant column type")
    return bool(row)

def prepare(db):
    with db.cursor() as cur:
        if column_exists(cur):
            print("C062_SCHEMA=ALREADY_PRESENT");return
        require_approval("PREPARE-C062-SCHEMA")
        cur.execute("ALTER TABLE rakurs_decoder_bindings ADD COLUMN identity_variants_json JSON NULL, ALGORITHM=INSTANT")
        if not column_exists(cur):
            raise ValueError("Schema not visible after ALTER")
    print("C062_SCHEMA=PASS")
    print("PROFILE_APPROVALS_WRITTEN=0")

def approve(db):
    # Fail before touching the profile if the installed shared decoder has no
    # exact identity variant implementation. Web deployment must precede approval.
    from standalone.verified_decode import approved_mapping_revisions
    for name in ("app.py","paired_snapshot.py","paired_history.py","energy_integral_audit.py","archive_integrity.py","common_load_profile.py"):
        source=Path("/opt/rakurs/standalone",name).read_text(encoding="utf-8")
        if "identity_variants_json" not in source:
            raise ValueError("Reader not deployed: "+name)
    require_approval("APPROVE-C062-PROFILE")
    db.begin()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2500")
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            position=cur.fetchone()
            if not position:raise ValueError("Missing decoder checkpoint")
            checkpoint=position["last_poll_id"]
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
            cur.execute("SELECT d.id,d.serial_number,d.model,p.modbus_address FROM rakurs_devices d "
                        "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                        "WHERE d.kind='inverter' AND p.member_kind='physical' "
                        "AND p.member_verified=1 AND p.transport_verified=1 ORDER BY d.id")
            devices=cur.fetchall()
            if ({d["id"]:d["serial_number"] for d in devices}!=EXPECTED
                    or any(d["modbus_address"]!=d["id"] or d["model"]!="SUN-20K-SG05LP3-EU-SM2" for d in devices)):
                raise ValueError("Unexpected physical pair")
            cur.execute("SELECT * FROM rakurs_decoder_bindings WHERE device_id=1 AND enabled=1 ORDER BY field_id FOR UPDATE")
            bindings=cur.fetchall()
            if len(bindings)!=COUNT:raise ValueError("Unexpected MASTER profile size")
            cur.execute(FRAME_SQL+"WHERE p.device_id=1 AND p.slave_id=1 AND p.id<=%s "
                        "AND p.observed_at_utc BETWEEN %s AND %s AND p.quality='good' "
                        "AND f.status='ok' AND f.function_code=3 AND f.start_address=584 AND f.requested_count=125 "
                        "ORDER BY p.observed_at_utc DESC,p.id DESC LIMIT 1",
                        (checkpoint,now-timedelta(minutes=2),now))
            raw=cur.fetchone()
            if not raw:raise ValueError("No recent completed MASTER frame behind checkpoint")
            frame=verified_frame(cur,raw)
            observed=identity_for(cur,frame,{int(k) for k in IDENTITY})
            plans=[]
            for binding in bindings:
                new=candidate(binding,observed,frame["frame_id"],now)
                existing=parse_json(binding["identity_variants_json"])
                if existing not in (None,[]):
                    revisions=approved_mapping_revisions(binding)
                    if len(revisions)!=2 or revisions[1]!=new["mapping_revision"]:
                        raise ValueError("Unexpected pre-existing identity variant; no overwrite")
                    plans.append((binding,None));continue
                variant=[new]
                if approved_mapping_revisions({**binding,"identity_variants_json":variant})!=(binding["mapping_revision"],new["mapping_revision"]):
                    raise ValueError("New identity revision validation failed")
                plans.append((binding,variant))
            count=sum(v is not None for _,v in plans)
            if count not in (0,COUNT):raise ValueError("Mixed activation; no partial approval")
            for binding,variant in plans:
                if variant is None:continue
                cur.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=%s "
                            "WHERE device_id=1 AND field_id=%s AND mapping_revision=%s AND enabled=1 "
                            "AND (identity_variants_json IS NULL OR JSON_LENGTH(identity_variants_json)=0)",
                            (json.dumps(variant,ensure_ascii=False),binding["field_id"],binding["mapping_revision"]))
                if cur.rowcount!=1:raise ValueError("Binding approval update failed")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE device_id=1 AND enabled=1 "
                        "AND JSON_LENGTH(identity_variants_json)=1")
            if cur.fetchone()["n"]!=COUNT:raise ValueError("Incomplete approval inventory")
        db.commit()
        print("C062_APPROVED_FIELDS="+str(COUNT))
        print("C062_NEW_APPROVALS="+str(count))
        print("BASE_C060_MAPPING_PRESERVED=PASS")
        print("DECODER_CHECKPOINT_UNCHANGED="+str(checkpoint))
        print("RAW_AND_DECODED_ARCHIVE_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")
        print("C062_PROFILE_APPROVAL=PASS")
    except BaseException:
        db.rollback();raise

def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--prepare-schema",action="store_true")
    g.add_argument("--approve",action="store_true")
    args=p.parse_args()
    db=connect()
    try:
        if args.prepare_schema:prepare(db)
        else:approve(db)
    finally:
        db.close()

if __name__=="__main__":
    main()
