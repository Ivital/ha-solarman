"""Append physically reviewed signed32 power fields, preserving existing bindings.

Default review is read-only. Shared grid/load/battery semantics are not approved.
Only directly measured per-inverter output total maps to a dashboard signal.
"""
import argparse
import json
import sys
from .commission_production_pair import connect, EXPECTED
from .commission_decoder_core import review, DEFINITIONS

def definitions():
    result=[]
    groups=(
        (165,604,700,("Internal CT1 Power","Internal CT2 Power","Internal CT3 Power","Internal Power")),
        (176,616,705,("External CT1 Power","External CT2 Power","External CT3 Power","External Power")),
        (191,633,691,("Output L1 Power","Output L2 Power","Output L3 Power","Power")),
        (208,650,656,("Load Consumption L1 Power","Load Consumption L2 Power","Load Consumption L3 Power","Load Consumption Power")),
    )
    for field,low,high,names in groups:
        for i,name in enumerate(names):
            result.append(dict(field_key=f"p3_{field+i:04d}",name=name,
                addresses=[low+i,high+i],unit="W",
                signal_key="output_power" if field==191 and i==3 else None,
                rule=dict(mode="numeric",signed=True,scale="1",minimum="-120000",maximum="120000",
                          word_order=[1,0],word_offsets=[0,high-low])))
    result.append(next(f for f in DEFINITIONS if f["field_key"]=="p3_0021"))
    return result

def input_definitions():
    # All four LV PV registers belong to one inverter, not two shared nodes.
    # Current is the signed sum of both battery channels specified by P3.
    # Battery power and current remain Modbus-only until direction and scope
    # are compared against the physical installation.
    return [
        dict(field_key="p3_0220",name="PV Power",addresses=[672,673,674,675],
             unit="W",signal_key="pv_power",
             rule=dict(mode="sum_words",signed=False,scale="1",minimum="0",
                       maximum="40000",invalid_components=[65535])),
        dict(field_key="p3_0156",name="Battery Power",addresses=[590],
             unit="W",signal_key=None,
             rule=dict(mode="numeric",signed=True,scale="1",minimum="-32000",maximum="32000")),
        dict(field_key="p3_0160",name="Battery Current",addresses=[591,594],
             unit="A",signal_key=None,
             rule=dict(mode="sum_words",signed=True,scale="0.01",minimum="-1000",maximum="1000",
                       word_offsets=[0,3])),
    ]


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply",action="store_true")
    ap.add_argument("--energy-inputs",action="store_true")
    args=ap.parse_args()
    profile=input_definitions() if args.energy_inputs else definitions()
    db=connect()
    try:
        db.begin()
        with db.cursor() as cur:
            if not args.apply:
                cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings")
            before=cur.fetchone()["n"]
        plans=review(db,profile)
        required=len(profile)
        for device in EXPECTED:
            n=sum(b["device_id"]==device for b in plans)
            print("POWER_ELIGIBLE",device,n,"OF",required,flush=True)
            if n!=required:
                raise ValueError("Incomplete power review; no changes")
        if not args.apply:
            db.rollback()
            print("POWER_REVIEW=PASS MYSQL_WRITES=0")
            return
        print("Type APPROVE-POWER-FIELDS to append reviewed fields (no shared aggregates): ",
              end="",file=sys.stderr,flush=True)
        with open("/dev/tty","r") as tty:
            if tty.readline().strip()!="APPROVE-POWER-FIELDS":
                raise PermissionError("Explicit operator approval required")
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            if not cur.fetchone():
                raise ValueError("Decoder migration missing")
            cur.execute("SELECT device_id,field_id,signal_id,mapping_revision,enabled FROM rakurs_decoder_bindings FOR UPDATE")
            existing=cur.fetchall()
            if len(existing)!=before or before<(123 if args.energy_inputs else 89):
                raise ValueError("Unexpected existing profile size or concurrent edit")
            by_field={(b["device_id"],b["field_id"]):b for b in existing}
            by_signal={(b["device_id"],b["signal_id"]) for b in existing if b["signal_id"] is not None}
            added=0
            for b in plans:
                key=(b["device_id"],b["field_id"])
                previous=by_field.get(key)
                if previous:
                    if (previous["mapping_revision"],previous["signal_id"],previous["enabled"])!=(b["mapping_revision"],b["signal_id"],1):
                        raise ValueError("Conflicting existing mapping")
                    continue
                if b["signal_id"] is not None and (b["device_id"],b["signal_id"]) in by_signal:
                    raise ValueError("Conflicting existing signal")
                cur.execute("INSERT INTO rakurs_decoder_bindings "
                    "(device_id,field_id,signal_id,serial_number,mapping_revision,function_code,start_address,word_count,"
                    "rule_json,identity_words_json,evidence_note,approved_at_utc,enabled) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                    (b["device_id"],b["field_id"],b["signal_id"],b["serial_number"],b["mapping_revision"],3,
                     b["start_address"],b["word_count"],json.dumps(b["rule_json"]),json.dumps(b["identity_words_json"]),
                     "V86.7 LV input profile; single-frame P3 components; no shared topology or directional approval" if args.energy_inputs else
                     "V86.5 physical atomic frame; V105.3 and P3 layout; no shared topology or directional approval"))
                added+=1
            if added:
                cur.execute("UPDATE rakurs_decoder_progress SET last_poll_id=0,updated_at_utc=UTC_TIMESTAMP(6) WHERE id=1")
        db.commit()
        print("POWER_BINDINGS_ADDED="+str(added))
        print("POWER_BINDINGS_TOTAL="+str(before+added))
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

if __name__=="__main__":
    main()
