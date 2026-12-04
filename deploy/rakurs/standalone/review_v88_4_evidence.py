"""Read-only evidence for the remaining P3 and document-only V105.3 addresses.

Representative wire-verified FC03 frames per span from the last 24 hours.
No Modbus traffic, no archive mutations, no assumptions about absent hardware.
Separate chronological wide-frame observations help review parallel AC semantics.
"""
import argparse
from collections import Counter
from datetime import timedelta
import json
from pathlib import Path

def emit(kind, **data):
    print(kind,json.dumps(data,default=str,ensure_ascii=False,sort_keys=True),flush=True)

def read_rows(cur, sql, args=()):
    cur.execute(sql,args)
    return cur.fetchall()

def words_for(frame, addresses):
    start=frame["start_address"]
    offsets=[a-start for a in addresses]
    if not addresses or any(i<0 or i>=len(frame["words"]) for i in offsets):
        return None
    return [frame["words"][i] for i in offsets]

def signed32(low, high):
    raw=(high<<16)|low
    return raw-(1<<32) if raw>=1<<31 else raw

def ac_reports(frame):
    # Existing commissioned LV P3 low/high layout; diagnostics only.
    groups={"grid":(622,687),"output":(633,691),"load":(650,656),
            "internal_ct":(604,700),"external_ct":(616,705),"ups":(640,696),
            "gen_port":(664,668)}
    result={}
    for label,(lo,hi) in groups.items():
        reports=[]
        for i in range(4):
            words=words_for(frame,[lo+i,hi+i])
            if words is None:return None
            reports.append(signed32(*words))
        result[label]=reports
        result[label+"_phase_residual_w"]=reports[3]-sum(reports[:3])
    result["local_balance_w"]=result["grid"][3]+result["output"][3]-result["load"][3]
    result["pv_input_words"]=words_for(frame,[672,673,674,675])
    result["pf_raw"]=words_for(frame,[621])
    return result

def main():
    from standalone.decoder_worker import connect,FRAME_SQL,verified_frame
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog",type=Path)
    parser.add_argument("reference",type=Path)
    args=parser.parse_args()
    fields=json.loads(args.catalog.read_text())["field_definitions"]
    reference=json.loads(args.reference.read_text())["entries"]
    if len(fields)!=624 or len({e["address"] for e in reference})!=1280:
        raise ValueError("Unexpected catalog/reference size")
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            now=read_rows(cur,"SELECT UTC_TIMESTAMP(6) AS t")[0]["t"]
            since=now-timedelta(hours=24)
            emit("WINDOW",since=since,until=now)
            devices=read_rows(cur,"SELECT d.id,d.serial_number,m.slot_no,m.modbus_address "
               "FROM rakurs_devices d JOIN rakurs_parallel_members m ON m.device_id=d.id "
               "WHERE d.kind='inverter' AND m.member_kind='physical' "
               "AND m.member_verified=1 AND m.transport_verified=1 ORDER BY m.slot_no")
            if {(x["slot_no"],x["serial_number"],x["modbus_address"]) for x in devices}!={
                 (1,"2603200763",1),(2,"2509010154",2)}:
                raise ValueError("Unexpected physical pair")
            for d in devices:
                did=d["id"]
                slot=d["slot_no"]
                bindings=read_rows(cur,"SELECT f.field_key FROM rakurs_decoder_bindings b "
                    "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                    "WHERE b.device_id=%s AND b.serial_number=%s AND b.enabled=1",(did,d["serial_number"]))
                active={b["field_key"] for b in bindings}
                # One representative per successful request span, not a full raw archive scan.
                spans=read_rows(cur,"SELECT MAX(f.id) AS frame_id "
                    "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                    "WHERE f.device_id=%s AND p.slave_id=%s AND f.captured_at_utc BETWEEN %s AND %s "
                    "AND p.quality='good' AND f.status='ok' AND f.function_code=3 "
                    "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                    "GROUP BY f.start_address,f.requested_count",(did,d["modbus_address"],since,now))
                frames=[]
                for item in spans:
                    rows=read_rows(cur,FRAME_SQL+"WHERE f.id=%s",(item["frame_id"],))
                    if len(rows)!=1:raise ValueError("Missing frame evidence")
                    frame=verified_frame(cur,rows[0])
                    if frame["device_id"]!=did or frame["slave_id"]!=d["modbus_address"]:
                        raise ValueError("Frame identity mismatch")
                    frames.append(frame)
                frames.sort(key=lambda x:(x["captured_at_utc"],x["frame_id"]),reverse=True)
                latest={}
                for frame in frames:
                    for i,w in enumerate(frame["words"]):
                        latest.setdefault(frame["start_address"]+i,(w,frame))
                counts=Counter()
                for f in fields:
                    if f["key"] in active:continue
                    layouts=[]
                    for addresses in f["register_sets"]:
                        for frame in frames:
                            words=words_for(frame,addresses)
                            if words is not None:
                                layouts.append(dict(addresses=addresses,raw_uint16=words,
                                    frame_id=frame["frame_id"],stamp=frame["captured_at_utc"]))
                                break
                    state="raw_candidate" if layouts else "no_complete_layout"
                    if not f["register_sets"]:state="derived"
                    counts[state]+=1
                    if layouts:
                        emit("UNBOUND_P3",slot=slot,key=f["key"],name=f["name"],unit=f["unit"],
                             layouts=layouts,scale=f["scale"],rule=f["rule"])
                doc_only=[e for e in reference if e["origin"]=="document_only"]
                extra=0
                for e in doc_only:
                    found=latest.get(e["address"])
                    if found:
                        w,frame=found
                        emit("V105_3_RAW",slot=slot,address=e["address"],zone=e["zone"],raw_uint16=w,
                            frame_id=frame["frame_id"],stamp=frame["captured_at_utc"])
                        extra+=1
                emit("DEVICE_SUMMARY",slot=slot,active=len(active),representative_frames=len(frames),
                     raw_addresses=len(latest),document_only_observed=extra,document_only_total=len(doc_only),
                     remaining=dict(counts),register22=latest.get(22,(None,None))[0])
                # Keep independently captured timestamps. Do not sum the two inverters here.
                wide=read_rows(cur,FRAME_SQL+"WHERE p.device_id=%s AND p.slave_id=%s "
                    "AND p.quality='good' AND f.status='ok' AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                    "AND f.function_code=3 AND f.start_address=604 AND f.requested_count=105 "
                    "AND f.captured_at_utc BETWEEN %s AND %s ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 60",
                    (did,d["modbus_address"],now-timedelta(hours=2),now))
                for raw in reversed(wide):
                    frame=verified_frame(cur,raw)
                    result=ac_reports(frame)
                    if result is None:raise ValueError("Incomplete wide frame")
                    emit("AC_REPORT",slot=slot,frame_id=frame["frame_id"],stamp=frame["captured_at_utc"],**result)
        db.rollback()
        print("V88_4_EVIDENCE=PASS MYSQL_WRITES=0 MODBUS_COMMANDS=0",flush=True)
    finally:
        db.close()

if __name__=="__main__":
    main()
