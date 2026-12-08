#!/usr/bin/env python3
"""V124: inspect archived candidate words, never commission or write.

Select bounded recent frames, independently verify wire and raw words using
the production decoder, and show exact alternate register sets. A zero,
sentinel, or plausible number is not evidence of the field's meaning.
"""
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from standalone import app as web
from standalone.decoder_worker import FRAME_SQL, verified_frame

CANDIDATES=(14,16,30,*range(113,126),142,143,147,153,195,
            *range(204,208),*range(233,245))
KEYS={f"p3_{i:04d}" for i in CANDIDATES}
SAMPLE_COUNT=5
FRAME_CAP=3000
SELECTED_CAP=200

def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=False,default=str),flush=True)

def parsed(v):
    return json.loads(v) if isinstance(v,(str,bytes)) else v

def main():
    with web.app.app_context():
        db=web.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                hi=cur.fetchone()["utc"]
                lo=hi-timedelta(minutes=15)
                devices=web.parallel_registered_devices()
                assert len(devices)==2 and {d["slot_no"] for d in devices}=={1,2}
                cur.execute("SELECT id,field_key,field_name,unit,group_name,register_sets_json,rule_code,scale_definition "
                            "FROM rakurs_modbus_fields ORDER BY id LIMIT 701")
                catalog=list(cur.fetchall())
                assert len(catalog)==624
                emit("WINDOW",{"start":lo,"end":hi})
                for d in devices:
                    did,slot=d["id"],d["slot_no"]
                    latest=web.latest_modbus_fields(did)
                    coverage=web.modbus_coverage(latest)
                    missing={r["field_key"] for r in latest if r["coverage_state"]=="missing"}
                    candidates=[r for r in catalog if r["field_key"] in KEYS & missing]
                    cur.execute("SELECT f.id AS frame_id,f.start_address,f.requested_count,f.captured_at_utc "
                                "FROM rakurs_modbus_frames f FORCE INDEX (ix_modbus_frames_device_time) "
                                "JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                                "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                                "WHERE f.device_id=%s AND p.slave_id=%s AND f.captured_at_utc>=%s "
                                "AND f.captured_at_utc<%s AND f.function_code=3 AND f.status='ok' "
                                "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                                "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT %s",
                                (did,d["modbus_address"],lo,hi,FRAME_CAP+1))
                    meta=list(cur.fetchall())
                    if len(meta)>FRAME_CAP:raise ValueError("Frame limit exceeded")
                    def matching(addresses):
                        if not addresses:return []
                        a,b=min(addresses),max(addresses)
                        return [r["frame_id"] for r in meta if r["start_address"]<=a and
                                b<r["start_address"]+r["requested_count"]][:SAMPLE_COUNT]
                    groups={(r["field_key"],tuple(g)):matching(g)
                            for r in candidates for g in parsed(r["register_sets_json"]) if g}
                    controls={"identity_mppt":[22],"bms_core":list(range(210,218)),
                              "bms_limits":[218,219],"bms_flags":[220,221,222,223],
                              "battery_core":[586,587,588,590,591,592,594],
                              "pv5_8":list(range(719,731))}
                    control_ids={k:matching(v) for k,v in controls.items()}
                    selected={fid for ids in (*groups.values(),*control_ids.values()) for fid in ids}
                    if len(selected)>SELECTED_CAP:raise ValueError("Selected frame limit exceeded")
                    frames={}
                    for fid in sorted(selected):
                        cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                        row=cur.fetchone()
                        if not row or row["device_id"]!=did or row["slave_id"]!=d["modbus_address"]:
                            raise ValueError("Frame identity mismatch")
                        frames[fid]=verified_frame(cur,row)
                    def samples(addresses,ids):
                        return [{"frame":fid,"at":frames[fid]["captured_at_utc"],
                                 "words":[frames[fid]["words"][a-frames[fid]["start_address"]] for a in addresses]}
                                for fid in ids]
                    cur.execute("SELECT f.field_key,b.start_address,b.word_count,b.function_code,b.rule_json,"
                                "b.enabled,s.signal_key FROM rakurs_decoder_bindings b "
                                "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                                "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.device_id=%s",(did,))
                    bindings=list(cur.fetchall())
                    for b in bindings:
                        b["rule_json"]=parsed(b["rule_json"])
                    emit("SLOT_SUMMARY",{"slot":slot,"coverage":coverage,"candidate_count":len(candidates),
                                         "wire_verified_frames":len(frames)})
                    for r in candidates:
                        key=r["field_key"]
                        alternatives=[]
                        for g in parsed(r["register_sets_json"]):
                            if not g:continue
                            ids=groups[(key,tuple(g))]
                            ss=samples(g,ids)
                            overlaps=[]
                            for b in bindings:
                                if not b["enabled"] or b["function_code"]!=3:continue
                                start=b["start_address"]
                                offsets=b["rule_json"].get("word_offsets",list(range(b["word_count"])))
                                if set(g)&{start+x for x in offsets}:
                                    overlaps.append({"field":b["field_key"],"signal":b["signal_key"],
                                                     "rule":b["rule_json"],"start":start})
                            alternatives.append({"addresses":g,"samples":ss,"distinct_word_tuples":len({tuple(s["words"]) for s in ss}),
                                                 "zero_tuples":sum(all(x==0 for x in s["words"]) for s in ss),
                                                 "ffff_words":sum(x==65535 for s in ss for x in s["words"]),
                                                 "existing_mapping_overlaps":overlaps})
                        emit("CANDIDATE",{"slot":slot,"key":key,"name":r["field_name"],"unit":r["unit"],
                                          "group":r["group_name"],"catalog_rule":r["rule_code"],
                                          "catalog_scale":r["scale_definition"],"alternatives":alternatives})
                    for k,g in controls.items():
                        emit("CONTROL",{"slot":slot,"kind":k,"addresses":g,"samples":samples(g,control_ids[k])})
                    for b in bindings:
                        if b["field_key"] in KEYS or b["field_key"] in ("p3_0011","p3_0012","p3_0154","p3_0155"):
                            emit("EXISTING_BINDING",{"slot":slot,**b})
                print("RAKURS_V124_WORD_REVIEW=COMPLETE",flush=True)
        finally:
            db.rollback()

if __name__=="__main__":
    main()
