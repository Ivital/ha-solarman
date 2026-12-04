"""Project commissioned measurements into the existing signal archive.

No equipment writes, no checkpoint reset. Existing numeric samples are never
updated or deleted. A same-time incompatible legacy row is retained and counted.
Shared powers remain per-inverter reports, not certified site totals.
"""
import argparse
import json
import sys
from decimal import Decimal
from .commission_production_pair import connect, EXPECTED
from .commission_decoder_core import review
from .verified_decode import dashboard_value, binding_span, parse_json, decode_binding, write_decoded
from .decoder_worker import FRAME_SQL, verified_frame, identity_for
from datetime import timedelta

EXISTING = json.loads("{\"p3_0021\":\"battery_capacity\",\"p3_0156\":\"battery_power\",\"p3_0160\":\"battery_current\",\"p3_0165\":\"ct1_power\",\"p3_0166\":\"ct2_power\",\"p3_0167\":\"ct3_power\",\"p3_0176\":\"external_ct1_power\",\"p3_0177\":\"external_ct2_power\",\"p3_0178\":\"external_ct3_power\",\"p3_0191\":\"output_l1_power\",\"p3_0192\":\"output_l2_power\",\"p3_0193\":\"output_l3_power\",\"p3_0208\":\"load_consumption_l1_power\",\"p3_0209\":\"load_consumption_l2_power\",\"p3_0210\":\"load_consumption_l3_power\",\"p3_0211\":\"load_power\"}")
NEW = json.loads("[{\"field_key\":\"p3_0140\",\"name\":\"Today Production\",\"addresses\":[529],\"unit\":\"kWh\",\"signal_key\":\"pv_energy_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0141\",\"name\":\"Total Production\",\"addresses\":[534,535],\"unit\":\"kWh\",\"signal_key\":\"pv_energy_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0138\",\"name\":\"Generator Energy - today\",\"addresses\":[536],\"unit\":\"kWh\",\"signal_key\":\"generator_energy_today\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"6553.4\"}},{\"field_key\":\"p3_0139\",\"name\":\"Generator Energy\",\"addresses\":[537,538],\"unit\":\"kWh\",\"signal_key\":\"generator_energy_total\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"429496729.4\",\"word_order\":[1,0]}},{\"field_key\":\"p3_0144\",\"name\":\"DC Temperature\",\"addresses\":[540],\"unit\":\"°C\",\"signal_key\":\"dc_temperature\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.1\",\"minimum\":\"-40\",\"maximum\":\"150\",\"offset\":\"-100\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0145\",\"name\":\"Temperature\",\"addresses\":[541],\"unit\":\"°C\",\"signal_key\":\"inverter_temperature\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"0.1\",\"minimum\":\"-40\",\"maximum\":\"150\",\"offset\":\"-100\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0181\",\"name\":\"Grid L1 Power\",\"addresses\":[622,687],\"unit\":\"W\",\"signal_key\":\"grid_l1_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,65]}},{\"field_key\":\"p3_0182\",\"name\":\"Grid L2 Power\",\"addresses\":[623,688],\"unit\":\"W\",\"signal_key\":\"grid_l2_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,65]}},{\"field_key\":\"p3_0183\",\"name\":\"Grid L3 Power\",\"addresses\":[624,689],\"unit\":\"W\",\"signal_key\":\"grid_l3_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,65]}},{\"field_key\":\"p3_0184\",\"name\":\"Grid Power\",\"addresses\":[625,690],\"unit\":\"W\",\"signal_key\":\"grid_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,65]}},{\"field_key\":\"p3_0197\",\"name\":\"Load UPS L1 Power\",\"addresses\":[640,696],\"unit\":\"W\",\"signal_key\":\"ups_l1_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,56]}},{\"field_key\":\"p3_0198\",\"name\":\"Load UPS L2 Power\",\"addresses\":[641,697],\"unit\":\"W\",\"signal_key\":\"ups_l2_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,56]}},{\"field_key\":\"p3_0199\",\"name\":\"Load UPS L3 Power\",\"addresses\":[642,698],\"unit\":\"W\",\"signal_key\":\"ups_l3_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,56]}},{\"field_key\":\"p3_0200\",\"name\":\"Load UPS Power\",\"addresses\":[643,699],\"unit\":\"W\",\"signal_key\":\"ups_power\",\"rule\":{\"mode\":\"numeric\",\"signed\":true,\"scale\":\"1\",\"minimum\":\"-120000\",\"maximum\":\"120000\",\"word_order\":[1,0],\"word_offsets\":[0,56]}},{\"field_key\":\"p3_0213\",\"name\":\"Generator L1 Voltage\",\"addresses\":[661],\"unit\":\"V\",\"signal_key\":\"generator_l1_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0214\",\"name\":\"Generator L2 Voltage\",\"addresses\":[662],\"unit\":\"V\",\"signal_key\":\"generator_l2_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0215\",\"name\":\"Generator L3 Voltage\",\"addresses\":[663],\"unit\":\"V\",\"signal_key\":\"generator_l3_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.1\",\"minimum\":\"0\",\"maximum\":\"400\",\"invalid_words\":[[65535]]}}]")

# Aggregate BMS fields are commissioned only when a plausible real pack
# voltage is captured. No individual module/cell inference from zero words.
BMS = json.loads("[{\"field_key\":\"p3_0113\",\"name\":\"Battery BMS Charging Voltage\",\"addresses\":[210],\"unit\":\"V\",\"signal_key\":\"bms_charge_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"40\",\"maximum\":\"80\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0114\",\"name\":\"Battery BMS Discharging Voltage\",\"addresses\":[211],\"unit\":\"V\",\"signal_key\":\"bms_discharge_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"40\",\"maximum\":\"80\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0115\",\"name\":\"Battery BMS Charging Current\",\"addresses\":[212],\"unit\":\"A\",\"signal_key\":\"bms_charge_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"1000\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0116\",\"name\":\"Battery BMS Discharging Current\",\"addresses\":[213],\"unit\":\"A\",\"signal_key\":\"bms_discharge_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"1000\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0117\",\"name\":\"Battery BMS SOC\",\"addresses\":[214],\"unit\":\"%\",\"signal_key\":\"bms_soc\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"100\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0118\",\"name\":\"Battery BMS Voltage\",\"addresses\":[215],\"unit\":\"V\",\"signal_key\":\"bms_voltage\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"0.01\",\"minimum\":\"40\",\"maximum\":\"80\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0120\",\"name\":\"Battery BMS Max Charging Current\",\"addresses\":[218],\"unit\":\"A\",\"signal_key\":\"bms_max_charge_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"1000\",\"invalid_words\":[[65535]]}},{\"field_key\":\"p3_0121\",\"name\":\"Battery BMS Max Discharging Current\",\"addresses\":[219],\"unit\":\"A\",\"signal_key\":\"bms_max_discharge_current\",\"rule\":{\"mode\":\"numeric\",\"signed\":false,\"scale\":\"1\",\"minimum\":\"0\",\"maximum\":\"1000\",\"invalid_words\":[[65535]]}}]")

def apply_existing(cur, b, signal):
    factor=dashboard_value(Decimal(1),b["field_unit"],signal["unit"])
    params=(b["device_id"],b["field_id"],b["mapping_revision"])
    source=(" FROM rakurs_modbus_field_samples m JOIN rakurs_decoded_evidence e "
            "ON e.device_id=m.device_id AND e.field_id=m.field_id AND e.observed_at_utc=m.observed_at_utc ")
    where=(" WHERE m.device_id=%s AND m.field_id=%s AND e.mapping_revision=%s "
           "AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' AND m.value_decimal IS NOT NULL ")
    cur.execute("SELECT COUNT(*) AS n, SUM(e.signal_id IS NOT NULL AND e.signal_id<>%s) AS conflicts,"
                "SUM(m.value_decimal*%s<>ROUND(m.value_decimal*%s,9)) AS precision_errors "
                +source+where,(signal["id"],factor,factor,*params))
    counts=cur.fetchone()
    if not counts["n"] or counts["n"]>20000 or counts["conflicts"] or counts["precision_errors"]:
        raise ValueError("Evidence, revision or precision conflict; no changes")
    cur.execute("INSERT INTO rakurs_samples "
                "(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source) "
                "SELECT m.device_id,%s,m.observed_at_utc,m.received_at_utc,m.value_decimal*%s,'good','rakurs_verified_decoder' "
                +source+"LEFT JOIN rakurs_samples x ON x.device_id=m.device_id AND x.signal_id=%s "
                "AND x.observed_at_utc=m.observed_at_utc "+where+"AND x.signal_id IS NULL",
                (signal["id"],factor,signal["id"],*params))
    inserted=cur.rowcount
    cur.execute("UPDATE rakurs_decoded_evidence e "
                "JOIN rakurs_modbus_field_samples m ON m.device_id=e.device_id AND m.field_id=e.field_id "
                "AND m.observed_at_utc=e.observed_at_utc "
                "JOIN rakurs_samples x ON x.device_id=m.device_id AND x.signal_id=%s "
                "AND x.observed_at_utc=m.observed_at_utc SET e.signal_id=%s "
                +where+"AND e.signal_id IS NULL AND x.quality='good' AND x.ingest_source='rakurs_verified_decoder' "
                "AND x.value_decimal=m.value_decimal*%s",
                (signal["id"],signal["id"],*params,factor))
    cur.execute("SELECT COUNT(*) AS n"+source+where+"AND e.signal_id IS NULL",params)
    collisions=cur.fetchone()["n"]
    cur.execute("UPDATE rakurs_decoder_bindings SET signal_id=%s "
                "WHERE device_id=%s AND field_id=%s AND signal_id IS NULL AND mapping_revision=%s",
                (signal["id"],*params))
    print("BACKFILL",b["device_id"],signal["signal_key"],"inserted",inserted,"legacy_collisions",collisions,flush=True)
    return inserted

def seed_new(db,cur,b,cache,*,lookback_minutes=30):
    if type(lookback_minutes) is not int or not 1<=lookback_minutes<=1440:
        raise ValueError("Invalid seed window")
    # Backfill only recent verified physical frames for newly approved fields;
    # never reset the global live position or splice separate wire responses.
    cur.execute(FRAME_SQL+"WHERE p.device_id=%s AND p.quality='good' "
                "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "AND f.status='ok' AND f.function_code=3 AND f.start_address<=%s "
                "AND f.start_address+f.requested_count>=%s "
                "AND f.captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL %s MINUTE "
                "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 4",
                (b["device_id"],b["start_address"],b["start_address"]+binding_span(b),lookback_minutes))
    frames=cur.fetchall()
    written=0
    for raw in reversed(frames):
        key=(raw['frame_id'],tuple(sorted(int(k) for k in parse_json(b['identity_words_json']))))
        if key not in cache:
            frame=verified_frame(cur,raw)
            cache[key]=(frame,identity_for(cur,frame,set(key[1])))
        frame,identity=cache[key]
        result=decode_binding(b,frame,identity)
        written+=int(write_decoded(db,b,frame,result))
    print("NEW_SEED",b["device_id"],b["start_address"],written,flush=True)
    return written

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if args.apply:
        print("Type APPROVE-DASHBOARD-HISTORY: ",end="",file=sys.stderr,flush=True)
        with open("/dev/tty") as tty:
            if tty.readline().strip()!="APPROVE-DASHBOARD-HISTORY":
                raise PermissionError("Approval required")
    db=connect()
    try:
        if not args.apply:
            with db.cursor() as cur:cur.execute("START TRANSACTION READ ONLY")
        else:db.begin()
        with db.cursor() as cur:
            # Serialize with decoder; never reset or advance its checkpoint.
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1"+(" FOR UPDATE" if args.apply else ""))
            checkpoint=cur.fetchone()["last_poll_id"]
            plans=review(db,NEW)
            bms=review(db,BMS)
            bms_devices={b['device_id'] for b in bms if b['start_address']==215}
            plans.extend(b for b in bms if b['device_id'] in bms_devices)
            print('BMS_PRESENT_DEVICES',sorted(bms_devices),flush=True)
            cur.execute("SELECT b.*,f.field_key,f.unit AS field_unit FROM rakurs_decoder_bindings b "
                        "JOIN rakurs_modbus_fields f ON f.id=b.field_id JOIN rakurs_devices d ON d.id=b.device_id "
                        "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                        "WHERE b.enabled=1 AND d.serial_number=b.serial_number AND d.kind='inverter' "
                        "AND p.member_kind='physical' AND p.member_verified=1 AND p.transport_verified=1")
            bindings=cur.fetchall()
            if {b["device_id"]:b["serial_number"] for b in bindings}!=EXPECTED:
                raise ValueError("Unexpected physical membership")
            by_field={(b["device_id"],b["field_key"]):b for b in bindings}
            used={(b["device_id"],b["signal_id"]) for b in bindings if b["signal_id"] is not None}
            ready=[]
            for device in EXPECTED:
                for field,key in EXISTING.items():
                    b=by_field.get((device,field))
                    if not b:raise ValueError("Missing commissioned field "+field)
                    cur.execute("SELECT id,signal_key,unit FROM rakurs_signals WHERE signal_key=%s",(key,))
                    signal=cur.fetchone()
                    if not signal:raise ValueError("Missing signal "+key)
                    dashboard_value(Decimal(1),b["field_unit"],signal["unit"])
                    if b["signal_id"] not in (None,signal["id"]) or (b["signal_id"] is None and (device,signal["id"]) in used):
                        raise ValueError("Signal mapping conflict "+key)
                    ready.append((b,signal))
                    print("MAP",device,field,key,flush=True)
            print("EXISTING_READY",len(ready),"NEW_ELIGIBLE",len(plans),"CHECKPOINT",checkpoint,flush=True)
            if not args.apply:
                db.rollback()
                print("DASHBOARD_REVIEW=PASS MYSQL_WRITES=0")
                return
            inserted=sum(apply_existing(cur,b,s) for b,s in ready)
            added=0
            seed_cache={}
            for b in plans:
                field=next(f["field_key"] for f in NEW+BMS if f["signal_key"] and f["addresses"][0]==b["start_address"])
                previous=by_field.get((b["device_id"],field))
                if previous:
                    if previous["mapping_revision"]!=b["mapping_revision"] or previous["signal_id"]!=b["signal_id"]:
                        raise ValueError("Existing new-profile conflict")
                    continue
                if (b["device_id"],b["signal_id"]) in used:
                    raise ValueError("New signal already mapped")
                cur.execute("INSERT INTO rakurs_decoder_bindings "
                            "(device_id,field_id,signal_id,serial_number,mapping_revision,function_code,start_address,word_count,"
                            "rule_json,identity_words_json,evidence_note,approved_at_utc,enabled) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                            (b["device_id"],b["field_id"],b["signal_id"],b["serial_number"],b["mapping_revision"],3,
                             b["start_address"],b["word_count"],json.dumps(b["rule_json"]),json.dumps(b["identity_words_json"]),
                             "V86.9 reviewed physical P3 field; per-inverter report; no site aggregate approval"))
                added+=1
                seed_new(db,cur,b,seed_cache)
        db.commit()
        print("DASHBOARD_HISTORY=PASS INSERTED",inserted,"NEW_BINDINGS",added,"CHECKPOINT_PRESERVED",checkpoint,flush=True)
    except BaseException:
        db.rollback()
        raise
    finally:db.close()

if __name__=="__main__":
    main()
