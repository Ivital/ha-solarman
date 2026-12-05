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
            cur.execute("SELECT b.*,f.unit AS field_unit FROM rakurs_decoder_bindings b "
                "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                "WHERE f.field_key='p3_0180' AND d.kind='inverter' AND m.member_kind='physical' "
                "AND m.member_verified=1 AND m.transport_verified=1 AND m.modbus_address=d.id "
                "ORDER BY b.device_id"+(" FOR UPDATE" if args.apply else ""))
            bindings=cur.fetchall()
            if {b["device_id"]:b["serial_number"] for b in bindings}!=EXPECTED or len(bindings)!=2:
                raise ValueError("Unexpected PF binding pair")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            count=cur.fetchone()["n"]
            applied=0
            for b in bindings:
                candidate=revised(b)
                device,field=b["device_id"],b["field_id"]
                if b["mapping_revision"]==candidate["mapping_revision"]:
                    print("PF_ALREADY_REVISED",device,flush=True);continue
                # Old evidence must be behind checkpoint, otherwise replay of
                # that exact poll under a different rule would conflict.
                cur.execute("SELECT MAX(poll_id) AS last FROM rakurs_decoded_evidence WHERE device_id=%s AND field_id=%s",
                            (device,field))
                last=cur.fetchone()["last"]
                if last is not None and last>checkpoint:
                    print("PF_DEFER_PENDING_EVIDENCE",device,last,checkpoint,flush=True);continue
                cur.execute("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_modbus_field_samples WHERE device_id=%s AND field_id=%s",
                            (device,field))
                stamp=cur.fetchone()["stamp"]
                cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND p.quality='good' "
                    "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                    "AND f.status='ok' AND f.function_code=3 AND f.start_address<=621 "
                    "AND f.start_address+f.requested_count>621 "
                    "AND f.captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL 10 MINUTE "
                    "AND (%s IS NULL OR f.captured_at_utc>%s) "
                    "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 8",(device,device,stamp,stamp))
                frames=cur.fetchall()
                match=None
                for raw in frames:
                    frame=verified_frame(cur,raw)
                    identity=identity_for(cur,frame,{int(a) for a in parse_json(b["identity_words_json"])})
                    result=decode_binding(candidate,frame,identity)
                    if result and result["state"]=="good":
                        match=(frame,result);break
                if match is None:
                    print("PF_DEFER_NO_NEW_VERIFIED_FRAME",device,flush=True);continue
                frame,result=match
                print("PF_REVIEW",device,"raw",result["words"],"signed_percent",str(result["value_decimal"]),
                      "frame",frame["frame_id"],"stamp",frame["captured_at_utc"],flush=True)
                if not args.apply:continue
                # Keep all old samples/evidence unchanged. Seed only a newer
                # timestamp with new mapping revision before atomic commit.
                cur.execute("UPDATE rakurs_decoder_bindings SET rule_json=%s,mapping_revision=%s,"
                    "evidence_note=%s,approved_at_utc=UTC_TIMESTAMP(6) WHERE device_id=%s AND field_id=%s "
                    "AND mapping_revision=%s AND enabled=1",
                    (json.dumps(NEW),candidate["mapping_revision"],
                     "V88.5 signed FC03 register 621 report; V105.3 scale and physical two's complement evidence; not site PF",
                     device,field,b["mapping_revision"]))
                if cur.rowcount!=1 or not write_decoded(db,candidate,frame,result):
                    raise ValueError("PF update/seed not atomic")
                applied+=1
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            if cur.fetchone()["n"]!=count:
                raise ValueError("Binding count changed")
        if args.apply:db.commit()
        else:db.rollback()
        print("PF_REVISION_APPLIED",applied,"BINDINGS_RETAINED",count,
              "CHECKPOINT_PRESERVED",checkpoint,"MODBUS_COMMANDS=0",flush=True)
    except BaseException:
        db.rollback()
        raise
    finally:db.close()

if __name__=="__main__":main()
