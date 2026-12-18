"""Add three independently corroborated V105.3 configuration/test-flag fields.

Review and apply only against the two installed physical SUN-20K-SG05LP3-EU-SM2
devices. No Modbus I/O, no existing mapping changes, no checkpoint reset, no
dashboard signal publication. Only the exact currently witnessed identity is
authorized; past firmware identities are not automatically approved.

V105.3 (2024-07-10), cross-checked against the supplied V105.7 revision log and pp.23–24,32: register 336 parallel word, 344 grid source word,
550 LCD test flag word. The archived wave-1 observations were respectively
0x0403/0x0801, 0/0, 0x0a00/0x0800. Independent site evidence: parallel
master/slave configuration with unit IDs 1/2, CT configuration and BMS CAN
on slot 1 only. These are configuration/test flags, not health assertions.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from standalone.commission_production_pair import connect, EXPECTED
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import (
    approved_identity_variants, binding_offsets, decode_binding, parse_json,
    rule_revision, write_decoded,
)

MODEL = "SUN-20K-SG05LP3-EU-SM2"
# Unknown/reserved bits are retained by the existing bitmask decoder.
FIELDS = {
    336: ("Parallel-1 configuration (V105.3)", "Parallel configuration", {
        "mode": "bitmask", "lookup": {
            "0": "Parallel enabled", "1": "Master",
            "8": "Phase code bit 0", "9": "Phase code bit 1",
            **{str(i): "Modbus SN bit "+str(i-10) for i in range(10,16)},
        }}),
    344: ("Grid measurement source configuration (V105.3)", "Grid configuration", {
        "mode": "bitmask", "lookup": {"0": "Meter selected (0 = CT)", "1": "Extra meter2 for grid tie enable", "2": "Extra meter2 for load enable"}}),
    550: ("LCD interface test flags (V105.3)", "Diagnostics", {
        "mode": "bitmask", "lookup": {
            "8": "Lithium interface RS485 test flag", "9": "Lithium interface CAN test flag",
            "10": "Key test flag", "11": "LCD interrupt flag",
        }}),
}
BASE_FIELDS=627
BASE_BINDINGS=426
NEW_FIELDS=len(FIELDS)
NEW_BINDINGS=2*NEW_FIELDS
SOURCE="V105.3 2024-07-10 / V105.7 2025-01-13 pp23-24,32 registers 336,344,550; wave1 archived CRC/MBAP and identity verification; physical pair/CT/CAN topology corroboration; configuration/test flags only"
RAW_SQL=(
    "SELECT frame_id,raw_uint16 FROM rakurs_modbus_register_samples "
    "FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s "
    "AND function_code=3 AND register_address=%s AND quality='good' "
    "AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
    "ORDER BY observed_at_utc DESC,poll_id DESC,frame_id DESC LIMIT 1"
)

def field_key(address):
    return f"v1053_{address:04d}"

def topology_ok(device, address, raw):
    # Require the independently corroborated bits; do not infer health
    # or freeze unrelated/reserved bits to their observed values.
    if device not in (1,2) or type(raw) is not int or not 0 <= raw <= 65535:
        return False
    if address == 336:
        return (bool(raw & 1) and bool(raw & 2)==(device==1)
                and (raw>>8)&3==0 and (raw>>10)&63==device)
    if address == 344:
        return raw & 1 == 0
    if address == 550:
        return bool(raw & 512)==(device==1)
    return False

def emit(label, **values):
    print(label, json.dumps(values,default=str,ensure_ascii=False), flush=True)

def inventory(cur):
    cur.execute("SELECT d.id,d.serial_number,d.model,p.modbus_address FROM rakurs_devices d "
                "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                "WHERE d.kind='inverter' AND p.member_kind='physical' "
                "AND p.member_verified=1 AND p.transport_verified=1 ORDER BY d.id")
    devices=list(cur.fetchall())
    if ({d["id"]:d["serial_number"] for d in devices}!=EXPECTED
            or any(d["model"]!=MODEL or d["modbus_address"]!=d["id"] for d in devices)):
        raise ValueError("Unexpected physical device identity")
    cur.execute("SELECT COUNT(*) n FROM rakurs_modbus_fields")
    count=cur.fetchone()["n"]
    cur.execute("SELECT * FROM rakurs_decoder_bindings ORDER BY device_id,field_id")
    existing=list(cur.fetchall())
    if count!=BASE_FIELDS or len(existing)!=BASE_BINDINGS or any(not b["enabled"] for b in existing):
        raise ValueError("Expected exact 627-field/426-binding baseline; refuse repeated or conflicting apply")
    cur.execute("SELECT id,field_key FROM rakurs_modbus_fields WHERE field_key IN (%s,%s,%s)",
                tuple(field_key(a) for a in FIELDS))
    if cur.fetchall():
        raise ValueError("New catalog key already exists")
    return devices,existing

def prepare(cur):
    devices,existing=inventory(cur)
    by_device=defaultdict(list)
    for b in existing:
        by_device[b["device_id"]].append(b)
    plans=[]
    for d in devices:
        did=d["id"]
        used={b["start_address"]+i for b in by_device[did] if b["function_code"]==3
              for i in binding_offsets(b)}
        if used & FIELDS.keys():
            raise ValueError("Address overlap with existing decoder bindings")
        known={}
        for b in by_device[did]:
            for identity in (parse_json(b["identity_words_json"]),
                             *(i for i,_ in approved_identity_variants(b))):
                known[json.dumps(identity,sort_keys=True)]=identity
        addrs={int(k) for identity in known.values() for k in identity}
        cache={}
        for a,(name,group,rule) in FIELDS.items():
            cur.execute(RAW_SQL,(did,a))
            row=cur.fetchone()
            if not row:
                raise ValueError(f"No physical raw word for {did}/{a}")
            fid=row["frame_id"]
            if fid not in cache:
                cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                f=cur.fetchone()
                if not f or f["device_id"]!=did or f["slave_id"]!=did:
                    raise ValueError("Frame device mismatch")
                f=verified_frame(cur,f)
                cache[fid]=(f,identity_for(cur,f,addrs))
            frame,identity=cache[fid]
            now=datetime.now(timezone.utc).replace(tzinfo=None)
            if not timedelta(0)<=now-frame["captured_at_utc"]<=timedelta(minutes=30):
                raise ValueError(f"Stale/future frame for {did}/{a}")
            off=a-frame["start_address"]
            if not 0<=off<len(frame["words"]):
                raise ValueError("Frame address mismatch")
            raw=frame["words"][off]
            if raw!=row["raw_uint16"] or not topology_ok(did,a,raw):
                raise ValueError(f"Topology or raw evidence mismatch for {did}/{a}")
            matches=[v for v in known.values() if all(identity.get(k)==n for k,n in v.items())]
            if not matches:
                raise ValueError(f"Unapproved current identity for {did}/{a}")
            # Use the most complete matching previously approved identity.
            chosen=max(matches,key=lambda v:(len(v),json.dumps(v,sort_keys=True)))
            b=dict(device_id=did,field_id=None,signal_id=None,serial_number=d["serial_number"],
                   function_code=3,start_address=a,word_count=1,rule_json=rule,
                   identity_words_json=chosen,field_unit=None,signal_unit=None)
            b["mapping_revision"]=rule_revision(rule,chosen,d["serial_number"],3,a,1)
            decoded=decode_binding(b,frame,identity)
            if not decoded or decoded["state"]!="good":
                raise ValueError("Candidate decoding rejected")
            plans.append((a,b,frame,decoded))
            emit("TOPOLOGY_PLAN",device=did,address=a,field_key=field_key(a),
                 raw=raw,value=decoded["value_text"],frame_id=fid,at_utc=frame["captured_at_utc"],
                 mapping_revision=b["mapping_revision"],signal=None)
    if len(plans)!=NEW_BINDINGS:
        raise ValueError("Incomplete plan")
    return existing,plans

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if args.apply:
        from standalone import verified_decode
        if Path(verified_decode.__file__).read_bytes()!=Path("/opt/rakurs-decoder/standalone/verified_decode.py").read_bytes():
            raise ValueError("Installed decoder implementation mismatch")
        print("Type APPROVE-V1053-TOPOLOGY: ",end="",file=sys.stderr,flush=True)
        with open("/dev/tty") as tty:
            if tty.readline().strip()!="APPROVE-V1053-TOPOLOGY":
                raise PermissionError("Explicit apply approval required")
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
            cur.execute("START TRANSACTION READ ONLY")
            existing,plans=prepare(cur)
        db.rollback()
        if not args.apply:
            emit("TOPOLOGY_REVIEW",new_fields=NEW_FIELDS,new_bindings=NEW_BINDINGS,
                 mysql_writes=0,modbus_commands_sent=0,result="PASS")
            return
        db.begin()
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            checkpoint=cur.fetchone()
            if not checkpoint:
                raise ValueError("Missing decoder checkpoint")
            cur.execute("SELECT * FROM rakurs_decoder_bindings ORDER BY device_id,field_id FOR UPDATE")
            if list(cur.fetchall())!=existing:
                raise ValueError("Bindings changed since read-only review")
            cur.execute("SELECT COUNT(*) n FROM rakurs_modbus_fields")
            if cur.fetchone()["n"]!=BASE_FIELDS:
                raise ValueError("Catalog changed since review")
            ids={}
            for a,(name,group,rule) in FIELDS.items():
                cur.execute("INSERT INTO rakurs_modbus_fields (field_key,profile_name,group_name,field_name,"
                            "platform,unit,rule_code,scale_definition,registers_json,register_sets_json,"
                            "derived,verified,created_at_utc) VALUES (%s,'DEYE V105.3',%s,%s,'sensor',NULL,"
                            "'bitmask',NULL,%s,%s,0,0,UTC_TIMESTAMP(6))",
                            (field_key(a),group,name,json.dumps([a]),json.dumps([[a]])))
                ids[a]=cur.lastrowid
            for a,b,frame,decoded in plans:
                b["field_id"]=ids[a]
                cur.execute("INSERT INTO rakurs_decoder_bindings (device_id,field_id,signal_id,serial_number,"
                            "mapping_revision,function_code,start_address,word_count,rule_json,identity_words_json,"
                            "evidence_note,approved_at_utc,enabled) VALUES (%s,%s,NULL,%s,%s,3,%s,1,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                            (b["device_id"],b["field_id"],b["serial_number"],b["mapping_revision"],a,
                             json.dumps(b["rule_json"]),json.dumps(b["identity_words_json"]),SOURCE))
                if not write_decoded(db,b,frame,decoded):
                    raise ValueError("Expected one new verified seed sample")
            cur.execute("SELECT COUNT(*) n FROM rakurs_modbus_fields")
            if cur.fetchone()["n"]!=BASE_FIELDS+NEW_FIELDS:
                raise ValueError("Unexpected catalog count")
            cur.execute("SELECT COUNT(*) n FROM rakurs_decoder_bindings WHERE enabled=1")
            if cur.fetchone()["n"]!=BASE_BINDINGS+NEW_BINDINGS:
                raise ValueError("Unexpected binding count")
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
            if cur.fetchone()!=checkpoint:
                raise ValueError("Checkpoint changed inside transaction")
        db.commit()
        emit("TOPOLOGY_APPLIED",new_fields=NEW_FIELDS,new_bindings=NEW_BINDINGS,
             seed_samples=NEW_BINDINGS,checkpoint_preserved=checkpoint["last_poll_id"],
             existing_bindings_changed=0,modbus_commands_sent=0,result="PASS")
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

if __name__=="__main__":
    main()
