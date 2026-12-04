"""Read-only physical coverage audit. Run with the existing decoder or web user.
No equipment traffic, no configuration changes, no checkpoint reset.
The capture inventory is explicitly limited to the last 24 hours.
"""
import argparse
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path
CATALOG_RANGES = (
    (0, 36),
    (59, 430),
    (480, 493),
    (499, 560),
    (583, 730),
    (738, 739),
    (800, 800),
    (1000, 1007),
    (1012, 1018),
    (1024, 1024),
    (1030, 1030),
    (1036, 1050),
    (1100, 1101),
    (1104, 1114),
    (1117, 1121),
    (10000, 10083),
    (10085, 10086),
    (10088, 10088),
    (10092, 10101),
    (10108, 10121),
    (10123, 10124),
    (10126, 10126),
    (10130, 10139),
    (10146, 10159),
    (10161, 10162),
    (10164, 10164),
    (10168, 10177),
    (10184, 10197),
    (10199, 10200),
    (10202, 10202),
    (10206, 10215),
    (10222, 10235),
    (10237, 10238),
    (10240, 10240),
    (10244, 10253),
    (10260, 10273),
    (10275, 10276),
    (10278, 10278),
    (10282, 10291),
    (10298, 10311),
    (10313, 10314),
    (10316, 10316),
    (10320, 10329),
    (10336, 10349),
    (10351, 10352),
    (10354, 10354),
    (10358, 10367),
    (10374, 10387),
    (10389, 10390),
    (10392, 10392),
    (10396, 10405),
    (10412, 10425),
    (10427, 10428),
    (10430, 10430),
    (10434, 10443),
    (10450, 10463),
    (10465, 10466),
    (10468, 10468),
    (10472, 10481),
    (10488, 10501),
    (10503, 10504),
    (10506, 10506),
    (10510, 10519),
    (10526, 10539),
    (10541, 10542),
    (10544, 10544),
    (10548, 10557),
    (10564, 10577),
    (10579, 10580),
    (10582, 10582),
    (10586, 10595),
    (10602, 10615),
    (10617, 10618),
    (10620, 10620),
    (10624, 10633),
    (10640, 10653),
    (10655, 10656),
    (10658, 10658),
    (10662, 10671),
    (10678, 10691),
    (10693, 10694),
    (10696, 10696),
    (10700, 10709),
    (10716, 10729),
    (10731, 10732),
    (10734, 10734),
    (10738, 10747),
    (10754, 10767),
    (10769, 10770),
    (10772, 10772),
    (10776, 10785),
    (20000, 20010),
)

def emit(kind, data):
    print(kind, json.dumps(data,default=str,ensure_ascii=False,sort_keys=True),flush=True)

def query(cur, sql, args=()):
    cur.execute(sql,args)
    return cur.fetchall()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("catalog",type=Path)
    parser.add_argument("--web",action="store_true")
    args=parser.parse_args()
    catalog=json.loads(args.catalog.read_text())
    fields=catalog["field_definitions"]
    assert len(fields)==624
    if args.web:
        from standalone.app import open_db
        db=open_db()
    else:
        from standalone.decoder_worker import connect, FRAME_SQL, verified_frame
        from standalone.verified_decode import binding_span
        db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            now=query(cur,"SELECT UTC_TIMESTAMP(6) AS now_utc")[0]["now_utc"]
            since=now-timedelta(hours=24)
            fresh=now-timedelta(seconds=120)
            emit("AUDIT_WINDOW",dict(now=now,since=since))
            devices=query(cur,"SELECT d.id,d.device_key,d.serial_number,d.model,m.slot_no,m.parallel_role,m.modbus_address "
                "FROM rakurs_devices d JOIN rakurs_parallel_members m ON m.device_id=d.id "
                "WHERE d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1 "
                "ORDER BY m.slot_no")
            assert len(devices)==2 and {d["slot_no"] for d in devices}=={1,2},devices
            if args.web:
                for d in devices:
                    data=query(cur,"SELECT s.signal_key,s.unit,x.value_decimal,x.raw_value,x.quality,x.ingest_source,x.observed_at_utc "
                        "FROM rakurs_signals s LEFT JOIN rakurs_samples x ON x.device_id=%s AND x.signal_id=s.id "
                        "AND x.observed_at_utc=(SELECT y.observed_at_utc FROM rakurs_samples y WHERE y.device_id=%s AND y.signal_id=s.id "
                        "ORDER BY y.observed_at_utc DESC LIMIT 1) ORDER BY s.signal_key",(d["id"],d["id"]))
                    counts=Counter()
                    for x in data:
                        has=x["value_decimal"] is not None or x["raw_value"] is not None
                        physical=has and x["quality"]=="good" and x["ingest_source"]=="rakurs_verified_decoder"
                        state=("fresh_physical" if physical and fresh<=x["observed_at_utc"]<=now else
                               "older_physical" if physical else "other_source" if has else "no_value")
                        counts[state]+=1
                        emit("SIGNAL",dict(device=d["slot_no"],state=state,**x))
                    emit("SIGNAL_SUMMARY",dict(device=d["slot_no"],counts=counts))
                return
            emit("CHECKPOINT",query(cur,"SELECT last_poll_id,updated_at_utc,(SELECT MAX(id) FROM rakurs_modbus_poll_runs) AS newest_poll_id FROM rakurs_decoder_progress WHERE id=1"))
            definitions={f["key"]:f for f in fields}
            p3={a for f in fields for a in f["registers"]}
            # Full-sweep address plan is from the same audited commit.
            planned={a for lo,hi in CATALOG_RANGES for a in range(lo,hi+1)}
            assert len(planned)==1280 and p3<=planned
            for d in devices:
                device=d["id"]
                emit("DEVICE",d)
                spans=query(cur,"SELECT f.function_code,f.start_address,f.requested_count,f.status,f.exception_code,p.quality,"
                    "COUNT(*) AS attempts,MAX(f.captured_at_utc) AS last_utc,MAX(f.id) AS frame_id "
                    "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                    "WHERE f.device_id=%s AND f.captured_at_utc BETWEEN %s AND %s "
                    "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') AND f.function_code IN (3,4) "
                    "GROUP BY f.function_code,f.start_address,f.requested_count,f.status,f.exception_code,p.quality",
                    (device,since,now))
                good={3:[],4:[]}
                covered={3:set(),4:set()}
                attempted={3:set(),4:set()}
                recent={3:set(),4:set()}
                for g in spans:
                    fc=g["function_code"]; start=g["start_address"]; count=g["requested_count"]
                    if start is None or not count or count>125:
                        emit("INVALID_SPAN",dict(device=d["slot_no"],**g))
                        continue
                    addresses=set(range(start,start+count))
                    attempted[fc].update(addresses)
                    if g["status"]=="ok" and g["quality"]=="good":
                        # Verify an actual representative frame of each successful span.
                        raw=query(cur,FRAME_SQL+"WHERE f.id=%s",(g["frame_id"],))
                        try:
                            assert len(raw)==1
                            frame=verified_frame(cur,raw[0])
                            assert frame["device_id"]==device and frame["slave_id"]==d["modbus_address"]
                        except Exception as exc:
                            emit("FRAME_REJECTED",dict(device=d["slot_no"],error=type(exc).__name__,**g))
                            continue
                        covered[fc].update(addresses)
                        good[fc].append((start,start+count-1))
                        if fresh<=frame["captured_at_utc"]<=now:recent[fc].update(addresses)
                    emit("SPAN",dict(device=d["slot_no"],**g))
                emit("REGISTER_SUMMARY",dict(device=d["slot_no"],planned=len(planned),p3=len(p3),
                    attempted_fc03=len(planned&attempted[3]),verified_fc03=len(planned&covered[3]),
                    p3_verified_fc03=len(p3&covered[3]),recent_fc03=len(planned&recent[3]),
                    unobserved=sorted(planned-covered[3]),not_attempted=sorted(planned-attempted[3]),
                    attempted_no_verified=sorted((planned&attempted[3])-covered[3]),
                    fc04_verified=sorted(covered[4])))
                bindings=query(cur,"SELECT f.field_key,b.*,s.signal_key,"
                    "(SELECT MAX(e.observed_at_utc) FROM rakurs_decoded_evidence e WHERE e.device_id=b.device_id "
                    "AND e.field_id=b.field_id AND e.mapping_revision=b.mapping_revision) AS last_decoded "
                    "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                    "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.device_id=%s",(device,))
                mapping={b["field_key"]:b for b in bindings}
                counts=Counter()
                group_counts={}
                for f in fields:
                    b=mapping.get(f["key"])
                    layouts=[set(a) for a in f["register_sets"] if a]
                    atomic=any(any(lo<=min(layout) and max(layout)<=hi for lo,hi in good[3]) for layout in layouts)
                    seen=any(layout<=covered[3] for layout in layouts)
                    if b and b["enabled"] and b["serial_number"]==d["serial_number"]:
                        last=b["last_decoded"]
                        state=("decoded_fresh" if last and fresh<=last<=now else
                               "decoded_older" if last else "binding_no_evidence")
                        span=binding_span(b)
                        binding_atomic=any(lo<=b["start_address"] and b["start_address"]+span-1<=hi
                                           for lo,hi in good[b["function_code"]])
                    else:
                        state=("derived_review" if f["derived"] else "candidate_atomic" if atomic else
                               "candidate_words_separate" if seen else "no_complete_layout_24h")
                        binding_atomic=None
                    counts[state]+=1
                    group_counts.setdefault(f["group"],Counter())[state]+=1
                    emit("FIELD",dict(device=d["slot_no"],key=f["key"],group=f["group"],name=f["name"],
                        unit=f["unit"],register_sets=f["register_sets"],rule=f["rule"],scale=f["scale"],
                        candidate_atomic=atomic,derived=f["derived"],state=state,
                        binding_enabled=bool(b and b["enabled"]),binding_atomic=binding_atomic,
                        signal=b["signal_key"] if b else None,last_decoded=b["last_decoded"] if b else None))
                emit("FIELD_SUMMARY",dict(device=d["slot_no"],counts=counts,groups=group_counts,
                    total=len(fields),bindings=len(bindings),enabled=sum(bool(b["enabled"]) for b in bindings),
                    mapped=sum(bool(b["enabled"] and b["signal_id"] is not None) for b in bindings)))
                extra=sorted(set(mapping)-set(definitions))
                emit("BINDINGS_OUTSIDE_CATALOG",dict(device=d["slot_no"],keys=extra))
    finally:
        db.rollback()
        db.close()
        print("MYSQL_WRITES=0 MODBUS_COMMANDS=0",flush=True)

if __name__=="__main__":
    main()
