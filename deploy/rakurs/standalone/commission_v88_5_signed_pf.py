"""Revise only register 621's signed percent interpretation, preserving history.

V105.3 p.43 describes factor*1000, whereas observed LV frames contain
two's complement values 65145..65268 and 64536, as well as +1000.
This is a signed register report, not independently certified site cos(phi).
No Modbus I/O, no historical UPDATE/DELETE, no checkpoint reset.
"""
import argparse
import json
import sys
from datetime import timedelta
from .verified_decode import parse_json, rule_revision, decode_binding, write_decoded
from .decoder_worker import FRAME_SQL, verified_frame, identity_for

OLD={"mode":"numeric","signed":False,"scale":"0.1","minimum":"0","maximum":"100"}
NEW={**OLD,"signed":True,"minimum":"-100"}
EXPECTED={1:"2603200763",2:"2509010154"}

def revised(binding):
    old=parse_json(binding["rule_json"])
    identity=parse_json(binding["identity_words_json"])
    if (binding["device_id"] not in EXPECTED or
        EXPECTED[binding["device_id"]]!=binding["serial_number"] or
        binding["signal_id"] is not None or binding["function_code"]!=3 or
        binding["start_address"]!=621 or binding["word_count"]!=1 or
        binding["field_unit"]!="%" or binding["enabled"]!=1 or old not in (OLD,NEW)):
        raise ValueError("Unexpected PF binding; no automatic change")
    def revision(rule):
        return rule_revision(rule,identity,binding["serial_number"],3,621,1)
    if binding["mapping_revision"]!=revision(old):
        raise ValueError("PF mapping hash mismatch")
    return dict(binding,rule_json=NEW,mapping_revision=revision(NEW))

IDENTITY_ADDRESSES={3,4,5,6,7,11,12,14,15,17,18,19,20}

def new_binding(device,field_id,identity):
    if (device["id"] not in EXPECTED or EXPECTED[device["id"]]!=device["serial_number"] or
        set(identity)!={str(a) for a in IDENTITY_ADDRESSES}):
        return None
    if any(type(w) is not int or not 0<=w<=65535 for w in identity.values()):
        return None
    try:
        serial=b"".join(identity[str(a)].to_bytes(2,"big") for a in range(3,8)).decode("ascii")
    except UnicodeDecodeError:
        return None
    if serial!=device["serial_number"]:return None
    return dict(device_id=device["id"],field_id=field_id,signal_id=None,serial_number=serial,
        function_code=3,start_address=621,word_count=1,rule_json=NEW,identity_words_json=identity,
        field_unit="%",signal_unit=None,enabled=1,mapping_revision=rule_revision(NEW,identity,serial,3,621,1))

def main():
    from .commission_production_pair import connect
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply",action="store_true")
    args=ap.parse_args()
    if args.apply:
        print("Type APPROVE-SIGNED-PF: ",end="",file=sys.stderr,flush=True)
        with open("/dev/tty") as tty:
            if tty.readline().strip()!="APPROVE-SIGNED-PF":
                raise PermissionError("Explicit approval required")
    db=connect()
    try:
        if not args.apply:
            with db.cursor() as cur:cur.execute("START TRANSACTION READ ONLY")
        else:db.begin()
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1"+(" FOR UPDATE" if args.apply else ""))
            checkpoint=cur.fetchone()["last_poll_id"]
            cur.execute("SELECT d.id,d.serial_number,d.model,m.modbus_address FROM rakurs_devices d "
                "JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE d.kind='inverter' "
                "AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1 "
                "ORDER BY d.id")
            devices=cur.fetchall()
            if (len(devices)!=2 or {d["id"]:d["serial_number"] for d in devices}!=EXPECTED or
                any(d["model"]!="SUN-20K-SG05LP3-EU-SM2" or d["modbus_address"]!=d["id"] for d in devices)):
                raise ValueError("Unexpected physical pair")
            cur.execute("SELECT id,field_name,unit FROM rakurs_modbus_fields WHERE field_key='p3_0180'")
            field=cur.fetchone()
            if not field or field["field_name"]!="Grid Power Factor" or field["unit"]!="%":
                raise ValueError("Unexpected PF catalog")
            cur.execute("SELECT b.*,f.unit AS field_unit FROM rakurs_decoder_bindings b "
                "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "WHERE f.id=%s ORDER BY b.device_id"+(" FOR UPDATE" if args.apply else ""), (field["id"],))
            bindings=cur.fetchall()
            if len(bindings)>2 or any(b["device_id"] not in EXPECTED for b in bindings):
                raise ValueError("Unexpected PF binding inventory")
            by_device={b["device_id"]:b for b in bindings}
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            count=cur.fetchone()["n"]
            print("PF_EXISTING_DEVICES",sorted(by_device),"ACTIVE_BEFORE",count,flush=True)
            applied=added=already=0
            for d in devices:
                device=d["id"]
                field_id=field["id"]
                b=by_device.get(device)
                candidate=revised(b) if b is not None else None
                if b is not None and b["mapping_revision"]==candidate["mapping_revision"]:
                    already+=1
                    print("PF_ALREADY_REVISED",device,flush=True);continue
                # Old evidence must be behind checkpoint, otherwise replay of
                # that exact poll under a different rule would conflict.
                cur.execute("SELECT MAX(poll_id) AS last FROM rakurs_decoded_evidence WHERE device_id=%s AND field_id=%s",
                            (device,field_id))
                last=cur.fetchone()["last"]
                if b is None and last is not None:
                    raise ValueError("Existing evidence without PF binding; manual review required")
                if last is not None and last>checkpoint:
                    print("PF_DEFER_PENDING_EVIDENCE",device,last,checkpoint,flush=True);continue
                cur.execute("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_modbus_field_samples WHERE device_id=%s AND field_id=%s",
                            (device,field_id))
                stamp=cur.fetchone()["stamp"]
                cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND p.quality='good' "
                    "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                    "AND f.status='ok' AND f.function_code=3 AND f.start_address<=621 "
                    "AND f.start_address+f.requested_count>621 "
                    "AND p.id<=%s AND f.captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL 10 MINUTE "
                    "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 8",(device,device,checkpoint))
                frames=cur.fetchall()
                match=None
                for raw in frames:
                    frame=verified_frame(cur,raw)
                    identity=identity_for(cur,frame,{int(a) for a in parse_json(b["identity_words_json"])} if b is not None else IDENTITY_ADDRESSES)
                    if b is None:
                        candidate=new_binding(d,field_id,identity)
                        if candidate is None:continue
                    result=decode_binding(candidate,frame,identity)
                    if result and result["state"]=="good" and (b is not None or stamp is None or frame["captured_at_utc"]>stamp):
                        match=(frame,result);break
                if match is None:
                    print("PF_DEFER_NO_NEW_VERIFIED_FRAME",device,flush=True);continue
                frame,result=match
                print("PF_REVIEW",device,"raw",result["words"],"signed_percent",str(result["value_decimal"]),
                      "frame",frame["frame_id"],"stamp",frame["captured_at_utc"],flush=True)
                if not args.apply:continue
                # Keep all old samples/evidence unchanged. Seed only a newer
                # timestamp with new mapping revision before atomic commit.
                note="V88.5 signed FC03 register 621 report; V105.3 scale and physical two's complement evidence; not site PF"
                if b is None:
                    cur.execute("INSERT INTO rakurs_decoder_bindings "
                        "(device_id,field_id,signal_id,serial_number,mapping_revision,function_code,start_address,word_count,"
                        "rule_json,identity_words_json,evidence_note,approved_at_utc,enabled) "
                        "VALUES (%s,%s,NULL,%s,%s,3,621,1,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                        (device,field_id,candidate["serial_number"],candidate["mapping_revision"],json.dumps(NEW),
                         json.dumps(candidate["identity_words_json"]),note))
                    added+=1
                else:
                    cur.execute("UPDATE rakurs_decoder_bindings SET rule_json=%s,mapping_revision=%s,"
                        "evidence_note=%s,approved_at_utc=UTC_TIMESTAMP(6) WHERE device_id=%s AND field_id=%s "
                        "AND mapping_revision=%s AND enabled=1",
                        (json.dumps(NEW),candidate["mapping_revision"],note,device,field_id,b["mapping_revision"]))
                if cur.rowcount!=1:
                    raise ValueError("PF binding write failed")
                if stamp is None or frame["captured_at_utc"]>stamp:
                    if not write_decoded(db,candidate,frame,result):
                        raise ValueError("PF update/seed not atomic")
                    print("PF_SEEDED",device,flush=True)
                elif b is not None:
                    # A fully caught-up decoder may already have archived the
                    # latest positive value under OLD. Do not overwrite it.
                    # The next physical poll will supply new-revision evidence.
                    print("PF_AWAIT_NEXT_FRAME",device,flush=True)
                else:
                    raise ValueError("New PF binding requires fresh evidence")
                applied+=1
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            after=cur.fetchone()["n"]
            if after!=count+added:
                raise ValueError("Unexpected binding count change")
            if args.apply and applied+already!=2:
                raise ValueError("PF pair incomplete; rolling back all changes")
        if args.apply:db.commit()
        else:db.rollback()
        print("PF_REVISION_APPLIED",applied,"NEW_BINDINGS",added,"TOTAL_ENABLED",after,"ALREADY_SIGNED",already,
              "CHECKPOINT_PRESERVED",checkpoint,"MODBUS_COMMANDS=0",flush=True)
    except BaseException:
        db.rollback()
        raise
    finally:db.close()

if __name__=="__main__":main()
