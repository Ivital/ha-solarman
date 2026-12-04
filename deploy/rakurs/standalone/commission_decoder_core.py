"""Site-specific first decoding profile: documented directly readable fields.

Default is a read-only review. --apply inserts only eligible mappings on both
known physical devices; no equipment traffic, no raw archive modifications.
Never promotes calculated powers, BMS absent channels or shared aggregates.
"""
import argparse
import json
from datetime import timedelta
from .commission_production_pair import connect, EXPECTED
from .decoder_worker import FRAME_SQL, verified_frame, identity_for
from .verified_decode import decode_binding, rule_revision, dashboard_value, DecodeError

DEFINITIONS=json.loads("[{\"field_key\":\"p3_0004\",\"name\":\"Device Serial Number\",\"addresses\":[3,4,5,6,7],\"unit\":null,\"signal_key\":null,\"rule\":{\"mode\":\"ascii\",\"byte_order\":\"big\"}},{\"field_key\":\"p3_0021\",\"name\":\"Battery Capacity\",\"addresses\":[102],\"unit\":\"Ah\",\"signal_key\":null,\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"1\",\"maximum\":\"3000\"}},{\"field_key\":\"p3_0155\",\"name\":\"Battery\",\"addresses\":[588],\"unit\":\"%\",\"signal_key\":\"battery_soc\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"100\"}},{\"field_key\":\"p3_0154\",\"name\":\"Battery Voltage\",\"addresses\":[587],\"unit\":\"V\",\"signal_key\":\"battery_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"0\",\"maximum\":\"80\"}},{\"field_key\":\"p3_0162\",\"name\":\"Grid L1 Voltage\",\"addresses\":[598],\"unit\":\"V\",\"signal_key\":\"grid_l1_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0163\",\"name\":\"Grid L2 Voltage\",\"addresses\":[599],\"unit\":\"V\",\"signal_key\":\"grid_l2_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0164\",\"name\":\"Grid L3 Voltage\",\"addresses\":[600],\"unit\":\"V\",\"signal_key\":\"grid_l3_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0185\",\"name\":\"Output L1 Voltage\",\"addresses\":[627],\"unit\":\"V\",\"signal_key\":\"output_l1_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0186\",\"name\":\"Output L2 Voltage\",\"addresses\":[628],\"unit\":\"V\",\"signal_key\":\"output_l2_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0187\",\"name\":\"Output L3 Voltage\",\"addresses\":[629],\"unit\":\"V\",\"signal_key\":\"output_l3_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0201\",\"name\":\"Load L1 Voltage\",\"addresses\":[644],\"unit\":\"V\",\"signal_key\":\"load_l1_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0202\",\"name\":\"Load L2 Voltage\",\"addresses\":[645],\"unit\":\"V\",\"signal_key\":\"load_l2_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0203\",\"name\":\"Load L3 Voltage\",\"addresses\":[646],\"unit\":\"V\",\"signal_key\":\"load_l3_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\"}},{\"field_key\":\"p3_0169\",\"name\":\"Grid Frequency\",\"addresses\":[609],\"unit\":\"Hz\",\"signal_key\":\"grid_frequency\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"0\",\"maximum\":\"70\"}},{\"field_key\":\"p3_0196\",\"name\":\"Output Frequency\",\"addresses\":[638],\"unit\":\"Hz\",\"signal_key\":\"output_frequency\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"0\",\"maximum\":\"70\"}},{\"field_key\":\"p3_0212\",\"name\":\"Load Frequency\",\"addresses\":[655],\"unit\":\"Hz\",\"signal_key\":\"load_frequency\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"0\",\"maximum\":\"70\"}},{\"field_key\":\"p3_0170\",\"name\":\"Internal CT1 Current\",\"addresses\":[610],\"unit\":\"A\",\"signal_key\":\"ct1_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0173\",\"name\":\"External CT1 Current\",\"addresses\":[613],\"unit\":\"A\",\"signal_key\":null,\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0188\",\"name\":\"Output L1 Current\",\"addresses\":[630],\"unit\":\"A\",\"signal_key\":\"output_l1_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0171\",\"name\":\"Internal CT2 Current\",\"addresses\":[611],\"unit\":\"A\",\"signal_key\":\"ct2_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0174\",\"name\":\"External CT2 Current\",\"addresses\":[614],\"unit\":\"A\",\"signal_key\":null,\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0189\",\"name\":\"Output L2 Current\",\"addresses\":[631],\"unit\":\"A\",\"signal_key\":\"output_l2_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0172\",\"name\":\"Internal CT3 Current\",\"addresses\":[612],\"unit\":\"A\",\"signal_key\":\"ct3_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0175\",\"name\":\"External CT3 Current\",\"addresses\":[615],\"unit\":\"A\",\"signal_key\":null,\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0190\",\"name\":\"Output L3 Current\",\"addresses\":[632],\"unit\":\"A\",\"signal_key\":\"output_l3_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.01\",\"minimum\":\"-300\",\"maximum\":\"300\"}},{\"field_key\":\"p3_0225\",\"name\":\"PV1 Voltage\",\"addresses\":[676],\"unit\":\"V\",\"signal_key\":\"pv1_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"1000\"}},{\"field_key\":\"p3_0226\",\"name\":\"PV1 Current\",\"addresses\":[677],\"unit\":\"A\",\"signal_key\":\"pv1_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"100\"}},{\"field_key\":\"p3_0227\",\"name\":\"PV2 Voltage\",\"addresses\":[678],\"unit\":\"V\",\"signal_key\":\"pv2_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"1000\"}},{\"field_key\":\"p3_0228\",\"name\":\"PV2 Current\",\"addresses\":[679],\"unit\":\"A\",\"signal_key\":\"pv2_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"100\"}},{\"field_key\":\"p3_0126\",\"name\":\"Today Battery Charge\",\"addresses\":[514],\"unit\":\"kWh\",\"signal_key\":\"battery_charge_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0128\",\"name\":\"Total Battery Charge\",\"addresses\":[516,517],\"unit\":\"kWh\",\"signal_key\":\"battery_charge_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0127\",\"name\":\"Today Battery Discharge\",\"addresses\":[515],\"unit\":\"kWh\",\"signal_key\":\"battery_discharge_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0129\",\"name\":\"Total Battery Discharge\",\"addresses\":[518,519],\"unit\":\"kWh\",\"signal_key\":\"battery_discharge_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0132\",\"name\":\"Today Energy Import\",\"addresses\":[520],\"unit\":\"kWh\",\"signal_key\":\"grid_import_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0134\",\"name\":\"Total Energy Import\",\"addresses\":[522,523],\"unit\":\"kWh\",\"signal_key\":\"grid_import_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0133\",\"name\":\"Today Energy Export\",\"addresses\":[521],\"unit\":\"kWh\",\"signal_key\":\"grid_export_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0135\",\"name\":\"Total Energy Export\",\"addresses\":[524,525],\"unit\":\"kWh\",\"signal_key\":\"grid_export_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0136\",\"name\":\"Today Load Consumption\",\"addresses\":[526],\"unit\":\"kWh\",\"signal_key\":\"load_energy_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0137\",\"name\":\"Total Load Consumption\",\"addresses\":[527,528],\"unit\":\"kWh\",\"signal_key\":\"load_energy_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0146\",\"name\":\"Device State\",\"addresses\":[500],\"unit\":null,\"signal_key\":null,\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"5\"}},{\"field_key\":\"p3_0148\",\"name\":\"Device Relay\",\"addresses\":[552],\"unit\":null,\"signal_key\":null,\"rule\":{\"mode\":\"bitmask\"}},{\"field_key\":\"p3_0151\",\"name\":\"Device Alarm\",\"addresses\":[553,554],\"unit\":null,\"signal_key\":null,\"rule\":{\"mode\":\"bitmask\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0152\",\"name\":\"Device Fault\",\"addresses\":[555,556,557,558],\"unit\":null,\"signal_key\":null,\"rule\":{\"mode\":\"bitmask\",\"word_order\":[3,2,1,0]}},{\"field_key\":\"p3_0221\",\"name\":\"PV1 Power\",\"addresses\":[672],\"unit\":\"W\",\"signal_key\":\"pv1_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"20000\"}},{\"field_key\":\"p3_0222\",\"name\":\"PV2 Power\",\"addresses\":[673],\"unit\":\"W\",\"signal_key\":\"pv2_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"20000\"}},{\"field_key\":\"p3_0153\",\"name\":\"Battery Temperature\",\"addresses\":[586],\"unit\":\"°C\",\"signal_key\":\"battery_temperature\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"offset\":\"-100\",\"minimum\":\"-40\",\"maximum\":\"100\",\"invalid_words\":[[65535]]}}]")
EVIDENCE="Deye P3 source profile + V105.3 candidate review; LV model; CRC-validated archived frame; no shared aggregation or sign approval"

def review(db, definitions=None, *, lookback_minutes=30, skip_fields=()):
    if type(lookback_minutes) is not int or not 1<=lookback_minutes<=1440:
        raise ValueError("Invalid review window")
    definitions=DEFINITIONS if definitions is None else definitions
    plans=[]
    with db.cursor() as cur:
        cur.execute("SELECT d.id,d.serial_number,d.model,p.modbus_address FROM rakurs_devices d "
                    "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                    "WHERE d.kind='inverter' AND p.member_kind='physical' "
                    "AND p.member_verified=1 AND p.transport_verified=1 ORDER BY d.id")
        devices=cur.fetchall()
        if {d["id"]:d["serial_number"] for d in devices}!=EXPECTED:
            raise ValueError("Unexpected physical pair")
        for d in devices:
            if d["modbus_address"]!=d["id"] or d["model"]!="SUN-20K-SG05LP3-EU-SM2":
                raise ValueError("Unexpected model or slave")
            cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND f.status='ok' "
                        "AND p.quality='good' AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                        "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 1",(d["id"],d["id"]))
            last=cur.fetchone()
            if not last:
                raise ValueError("Missing real archive")
            identity=identity_for(cur,last,{3,4,5,6,7,11,12,14,15,17,18,19,20})
            if set(identity)!={str(a) for a in (3,4,5,6,7,11,12,14,15,17,18,19,20)}:
                raise ValueError("Incomplete recent identity")
            if b"".join(identity[str(a)].to_bytes(2,"big") for a in range(3,8)).decode("ascii")!=d["serial_number"]:
                raise ValueError("Serial mismatch")
            print("IDENTITY",d["id"],json.dumps(identity,sort_keys=True))
            for f in definitions:
                if (d["id"],f["field_key"]) in skip_fields:
                    continue
                start=min(f["addresses"]);count=len(f["addresses"])
                span=max(f["addresses"])-start+1
                if f["rule"].get("word_offsets",list(range(count)))!=[a-start for a in f["addresses"]]:
                    raise ValueError("Definition offsets mismatch")
                cur.execute("SELECT id,field_name,unit FROM rakurs_modbus_fields WHERE field_key=%s",(f["field_key"],))
                field=cur.fetchone()
                if not field or field["field_name"]!=f["name"] or field["unit"]!=f["unit"]:
                    raise ValueError("Catalog mismatch "+f["field_key"])
                signal=None
                if f["signal_key"]:
                    cur.execute("SELECT id,unit FROM rakurs_signals WHERE signal_key=%s",(f["signal_key"],))
                    signal=cur.fetchone()
                    if not signal:
                        raise ValueError("Signal missing "+f["signal_key"])
                cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s AND f.status='ok' "
                            "AND p.quality='good' AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                            "AND f.function_code=3 AND f.start_address<=%s AND f.start_address+f.requested_count>=%s "
                            "AND f.captured_at_utc>=%s ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 1",
                            (d["id"],d["id"],start,start+span,last["captured_at_utc"]-timedelta(minutes=lookback_minutes)))
                frame=cur.fetchone()
                if not frame:
                    print("DEFER",d["id"],f["name"],"no recent complete frame");continue
                frame=verified_frame(cur,frame)
                binding=dict(device_id=d["id"],field_id=field["id"],signal_id=signal["id"] if signal else None,
                    serial_number=d["serial_number"],function_code=3,start_address=start,word_count=count,
                    rule_json=f["rule"],identity_words_json=identity,field_unit=field["unit"],
                    signal_unit=signal["unit"] if signal else None)
                binding["mapping_revision"]=rule_revision(f["rule"],identity,d["serial_number"],3,start,count)
                result=decode_binding(binding,frame,identity_for(cur,frame,{int(a) for a in identity}))
                if not result or result["state"]!="good":
                    print("DEFER",d["id"],f["name"],"identity/quality/range");continue
                if signal:
                    try:
                        dashboard_value(result["value_decimal"],field["unit"],signal["unit"])
                    except DecodeError:
                        print("DEFER",d["id"],f["name"],"incompatible signal unit");continue
                print("REVIEW",d["id"],f["name"],str(result["value_decimal"]),result["value_text"],"frame",frame["frame_id"])
                plans.append(binding)
    return plans

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply",action="store_true")
    args=ap.parse_args()
    if args.apply:
        import sys
        with open("/dev/tty","r") as tty:
            print("Type APPROVE-PHYSICAL-CORE after reviewing the read-only report: ",end="",file=sys.stderr,flush=True)
            if tty.readline().strip()!="APPROVE-PHYSICAL-CORE":
                raise PermissionError("Explicit operator approval required")
    db=connect()
    try:
        db.begin()
        plans=review(db)
        for device_id in EXPECTED:
            print("ELIGIBLE",device_id,sum(b["device_id"]==device_id for b in plans))
        if not args.apply:
            db.rollback()
            print("DECODER_REVIEW=PASS MYSQL_WRITES=0")
            return
        if any(sum(b["device_id"]==d and b["signal_id"] is not None for b in plans)<10 for d in EXPECTED):
            raise ValueError("At least ten eligible numeric signals per physical device required")
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            if not cur.fetchone():
                raise ValueError("Decoder migration missing")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings")
            if cur.fetchone()["n"]:
                raise ValueError("Existing mappings: refuse overwrite; explicit review required")
            for b in plans:
                cur.execute("INSERT INTO rakurs_decoder_bindings "
                    "(device_id,field_id,signal_id,serial_number,mapping_revision,function_code,start_address,word_count,"
                    "rule_json,identity_words_json,evidence_note,approved_at_utc,enabled) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                    (b["device_id"],b["field_id"],b["signal_id"],b["serial_number"],b["mapping_revision"],3,
                     b["start_address"],b["word_count"],json.dumps(b["rule_json"]),json.dumps(b["identity_words_json"]),EVIDENCE))
            cur.execute("UPDATE rakurs_decoder_progress SET last_poll_id=0,updated_at_utc=UTC_TIMESTAMP(6) WHERE id=1")
        db.commit()
        print("DECODER_BINDINGS_APPROVED="+str(len(plans)))
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

if __name__=="__main__":main()
