"""V126.2 additive commissioning plan, V105.3 pp10,22,37-39.

Dry run reads only. Apply requires explicit approval, an installed decoder
supporting the two new modes, and a pinned release. The global checkpoint
and existing bindings are preserved. No equipment I/O.
"""
import argparse
import json
import sys
from datetime import timedelta
from .commission_production_pair import connect,EXPECTED
from .decoder_worker import FRAME_SQL,verified_frame,identity_for
from .verified_decode import decode_binding,rule_revision
from .commission_dashboard_signals import seed_new

NEW_KEY="v1053_0217"
NEW_METADATA={
    NEW_KEY: ("BMS","Battery BMS Temperature (V105.3)","°C","contextual","0.1","temperature","measurement",[217]),
    "v1053_0512": ("Generator","Generator Total Operating Hours (V105.3)","h","numeric","0.1","duration","total_increasing",[512,513]),
    "v1053_0539": ("Generator","Generator Daily Operating Hours (V105.3)","h","numeric","0.1","duration","measurement",[539]),
}
FIELDS=(
    ("p3_0016", "(unnamed switch)", None, [80],
     {"mode":"enum","lookup":{"0":"Switch disabled","1":"Switch enabled"}}, (1,2)),
    ("p3_0147", "(unnamed switch)", None, [551],
     {"mode":"deye_switch_status"}, (1,2)),
    (NEW_KEY, "Battery BMS Temperature (V105.3)", "°C", [214,215,217],
     {"mode":"deye_bms_temperature","word_offsets":[0,1,3]}, (1,)),
    ("v1053_0512", "Generator Total Operating Hours (V105.3)", "h", [512,513],
     {"mode":"numeric","signed":False,"scale":"0.1","word_order":[1,0],
      "minimum":"0","maximum":"429496729.4","invalid_words":[[65535,65535]]}, (1,2)),
    ("v1053_0539", "Generator Daily Operating Hours (V105.3)", "h", [539],
     {"mode":"numeric","signed":False,"scale":"0.1",
      "minimum":"0","maximum":"24","invalid_words":[[65535]]}, (1,2)),
)
EXPECTED_NEW_BINDINGS=9
EXPECTED_NEW_FIELDS=3
IDENTITY_ADDRESSES={3,4,5,6,7,11,12,14,15,17,18,19,20}
EVIDENCE="V126.2 V105.3 pp10,22,37-39; verified archived frame; operator confirms CAN on slot 1 and generator operating hours; per-device report, no aggregation"

def plans(cur):
    cur.execute("SELECT d.id,d.serial_number,d.model,p.modbus_address FROM rakurs_devices d "
                "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                "WHERE d.kind='inverter' AND p.member_kind='physical' "
                "AND p.member_verified=1 AND p.transport_verified=1 ORDER BY d.id")
    devices=list(cur.fetchall())
    if {d["id"]:d["serial_number"] for d in devices}!=EXPECTED:
        raise ValueError("Physical device identity mismatch")
    cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")
    if cur.fetchone()["n"]!=624:
        raise ValueError("Expected original 624-field catalog; refuse repeated or conflicting apply")
    cur.execute("SELECT device_id,field_id,signal_id,mapping_revision,enabled FROM rakurs_decoder_bindings ORDER BY device_id,field_id")
    existing=list(cur.fetchall())
    if len(existing)!=417 or any(not b["enabled"] for b in existing):
        raise ValueError("Expected exact V122 binding baseline")
    result=[]
    for d in devices:
        did=d["id"]
        if d["modbus_address"]!=did or d["model"]!="SUN-20K-SG05LP3-EU-SM2":
            raise ValueError("Model or slave mismatch")
        for key,name,unit,addresses,rule,slots in FIELDS:
            if did not in slots:continue
            cur.execute("SELECT id,field_name,unit FROM rakurs_modbus_fields WHERE field_key=%s",(key,))
            f=cur.fetchone()
            if key in NEW_METADATA:
                if f:raise ValueError("New field already exists")
                field_id=None
            else:
                if not f or f["field_name"]!=name or f["unit"]!=unit:
                    raise ValueError("Existing field metadata mismatch")
                field_id=f["id"]
                if any(b["device_id"]==did and b["field_id"]==field_id for b in existing):
                    raise ValueError("Existing binding conflict")
            start=min(addresses)
            cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND f.status='ok' "
                        "AND p.quality='good' AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                        "AND f.function_code=3 AND f.start_address<=%s "
                        "AND f.start_address+f.requested_count>%s "
                        "AND f.captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL 30 MINUTE "
                        "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 1",
                        (did,did,start,max(addresses)))
            raw=cur.fetchone()
            if not raw:raise ValueError("Missing recent frame "+key)
            frame=verified_frame(cur,raw)
            identity=identity_for(cur,frame,IDENTITY_ADDRESSES)
            if set(identity)!={str(a) for a in IDENTITY_ADDRESSES}:
                raise ValueError("Incomplete frame identity")
            serial=b"".join(identity[str(a)].to_bytes(2,"big") for a in range(3,8)).decode("ascii")
            if serial!=d["serial_number"]:raise ValueError("Archive serial mismatch")
            b=dict(device_id=did,field_id=field_id,signal_id=None,serial_number=serial,
                   function_code=3,start_address=start,word_count=len(addresses),
                   rule_json=rule,identity_words_json=identity,field_unit=unit,signal_unit=None)
            b["mapping_revision"]=rule_revision(rule,identity,serial,3,start,len(addresses))
            decoded=decode_binding(b,frame,identity)
            if not decoded or decoded["state"]!="good":
                raise ValueError("Candidate not eligible "+key)
            print("PLAN",did,key,str(decoded["value_decimal"]),decoded["value_text"],"frame",frame["frame_id"],flush=True)
            result.append((key,b))
    if len(result)!=EXPECTED_NEW_BINDINGS:raise ValueError("Expected nine candidate bindings")
    return existing,result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if args.apply:
        print("Type APPROVE-V126-DOCUMENT: ",end="",file=sys.stderr,flush=True)
        with open("/dev/tty") as tty:
            if tty.readline().strip()!="APPROVE-V126-DOCUMENT":
                raise PermissionError("Explicit operator approval required")
        # The deployment gate must verify both installed runtime copies first.
        from pathlib import Path
        from . import verified_decode
        expected=Path("/opt/rakurs-decoder/standalone/verified_decode.py")
        if expected.read_bytes()!=Path(verified_decode.__file__).read_bytes():
            raise ValueError("Installed decoder does not match commissioning implementation")
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            existing,ready=plans(cur)
        db.rollback()
        if not args.apply:
            print("V126_REVIEW=PASS NEW_FIELDS=3 NEW_BINDINGS=9 MYSQL_WRITES=0",flush=True)
            return
        db.begin()
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            checkpoint=cur.fetchone()
            if not checkpoint:raise ValueError("Missing decoder progress")
            cur.execute("SELECT device_id,field_id,signal_id,mapping_revision,enabled FROM rakurs_decoder_bindings ORDER BY device_id,field_id FOR UPDATE")
            if list(cur.fetchall())!=existing:raise ValueError("Bindings changed since review")
            new_ids={}
            for key,metadata in NEW_METADATA.items():
                cur.execute("SELECT id FROM rakurs_modbus_fields WHERE field_key=%s FOR UPDATE",(key,))
                if cur.fetchone():raise ValueError("Catalog conflict "+key)
                group,name,unit,mode,scale,cls,state,addresses=metadata
                cur.execute("INSERT INTO rakurs_modbus_fields (field_key,profile_name,group_name,field_name,platform,unit,"
                            "rule_code,scale_definition,class_name,state_class,registers_json,register_sets_json,derived,verified,created_at_utc) "
                            "VALUES (%s,'DEYE V105.3',%s,%s,'sensor',%s,%s,%s,%s,%s,%s,%s,0,0,UTC_TIMESTAMP(6))",
                            (key,group,name,unit,mode,scale,cls,state,json.dumps(addresses),json.dumps([addresses])))
                new_ids[key]=cur.lastrowid
            cache={}
            for key,b in ready:
                if key in new_ids:b["field_id"]=new_ids[key]
                cur.execute("INSERT INTO rakurs_decoder_bindings (device_id,field_id,signal_id,serial_number,"
                            "mapping_revision,function_code,start_address,word_count,rule_json,identity_words_json,"
                            "evidence_note,approved_at_utc,enabled) VALUES (%s,%s,NULL,%s,%s,3,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                            (b["device_id"],b["field_id"],b["serial_number"],b["mapping_revision"],b["start_address"],
                             b["word_count"],json.dumps(b["rule_json"]),json.dumps(b["identity_words_json"]),EVIDENCE))
                if not seed_new(db,cur,b,cache):raise ValueError("No verified seed "+key)
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            if cur.fetchone()["n"]!=426:raise ValueError("Unexpected binding count")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")
            if cur.fetchone()["n"]!=627:raise ValueError("Unexpected catalog count")
        db.commit()
        print("V126_APPLIED=PASS NEW_FIELDS=3 NEW_BINDINGS=9 CHECKPOINT_PRESERVED="+str(checkpoint["last_poll_id"]),flush=True)
    except BaseException:
        db.rollback()
        raise
    finally:db.close()

if __name__=="__main__":
    main()
