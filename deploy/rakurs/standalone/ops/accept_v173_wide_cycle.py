#!/usr/bin/env python3
"""V173 engineering evidence: exact completed paired wide cycle, read-only.

Uses the commissioned decoder's actual wire and causal identity checks.
Not an all-catalog coverage claim, not an independent physical calibration.
No equipment IO, no decoder checkpoint, no writes, no historical fallback.
"""
import argparse
import json
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from time import monotonic

from standalone import paired_snapshot as pair
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import (binding_span, decode_binding,
                                        dashboard_value, parse_json, DecodeError)

MAX_BINDINGS=2000
MAX_SECONDS=25
DECODER="rakurs_verified_decoder"
UID=re.compile(r"v100p_[0-9a-f]{32}_04")


def compare(binding, frame, decoded, stored):
    """Distinguish absent/invalid evidence from actual mismatch."""
    evidence=stored.get("evidence_frame_id")
    present=stored.get("sample_stamp") is not None
    if decoded is None:
        return "PARTIAL","identity_or_mapping_not_confirmed"
    if decoded["state"]!="good":
        if present or evidence is not None:
            return "FAIL","invalid_raw_has_persisted_value"
        return "PARTIAL",decoded["state"]
    if not present or evidence is None:
        return "PARTIAL","exact_sample_or_evidence_missing"
    if (stored["evidence_frame_id"]!=frame["frame_id"] or
            stored["evidence_poll_id"]!=frame["poll_id"] or
            stored["evidence_revision"]!=decoded["mapping_revision"] or
            stored["evidence_signal_id"]!=binding["signal_id"] or
            stored["sample_stamp"]!=frame["captured_at_utc"] or
            stored["sample_quality"]!="good" or stored["sample_source"]!=DECODER):
        return "FAIL","provenance_mismatch"
    if (stored["sample_decimal"]!=decoded["value_decimal"] or
            stored["sample_text"]!=decoded["value_text"] or
            parse_json(stored["sample_words"])!=decoded["words"]):
        return "FAIL","decoded_field_mismatch"
    if binding["signal_id"] is not None:
        expected=dashboard_value(decoded["value_decimal"],binding["field_unit"],binding["signal_unit"])
        if stored.get("signal_stamp") is None:
            return "PARTIAL","dashboard_sample_missing"
        if (stored["signal_stamp"]!=frame["captured_at_utc"] or
                stored["signal_decimal"]!=expected or
                stored["signal_quality"]!="good" or stored["signal_source"]!=DECODER):
            return "FAIL","dashboard_sample_mismatch"
    return "PASS","exact_raw_decode_db_match"


def report(m, cycle=None):
    begin=monotonic()
    def check_budget():
        if monotonic()-begin>MAX_SECONDS:
            raise TimeoutError("V173 evidence budget exceeded")

    db=m.conn()
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            now=m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
            devices=m.parallel_registered_devices()
            if pair.physical_pair(devices) is None:
                return {"state":"PARTIAL","reason":"unverified_pair"}
            if cycle is None:
                # Latest completed capture (not latest successful decode). Five
                # seconds of grace for independent archive/decoder processes.
                last=m.one(
                    "SELECT poll_uid FROM rakurs_modbus_poll_runs "
                    "FORCE INDEX (ix_modbus_poll_device_time) "
                    "WHERE device_id=2 AND observed_at_utc BETWEEN %s AND %s "
                    "AND LEFT(poll_uid,6)='v100p_' AND RIGHT(poll_uid,3)='_04' "
                    "ORDER BY observed_at_utc DESC,id DESC LIMIT 1",
                    (now-timedelta(seconds=120),now-timedelta(seconds=5)))
                cycle=last["poll_uid"] if last else None
            if not isinstance(cycle,str) or UID.fullmatch(cycle) is None:
                return {"state":"PARTIAL","reason":"no_valid_completed_wide_cycle"}
            paired=pair.load_paired_snapshot(m.rows,devices,now,site_fields=True,batch_uid=cycle)
            if paired.get("wire_verified") is not True:
                return {"state":"PARTIAL","reason":paired.get("state"),"cycle":cycle}
            frame_ids=paired["frame_ids"]
            bindings=m.rows(
                "SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit,s.signal_key "
                "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                "WHERE b.enabled=1 AND b.device_id IN (1,2) ORDER BY b.device_id,b.field_id LIMIT %s",
                (MAX_BINDINGS+1,))
            if not bindings or len(bindings)>MAX_BINDINGS:
                raise ValueError("Unexpected enabled profile size")
            projected={r["device_id"]:r["fields"] for r in paired["devices"]}
            items=[]; seen=set(); frames=[]
            for fid in frame_ids:
                check_budget()
                cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                raw=cur.fetchone()
                if raw is None:
                    raise ValueError("Frame missing from consistent snapshot")
                frame=verified_frame(cur,raw)
                did=frame["device_id"]
                if frame["slave_id"]!=did:
                    raise ValueError("Frame unit identity mismatch")
                poll=m.one("SELECT status,quality,request_count,response_count,exception_count "
                           "FROM rakurs_modbus_poll_runs WHERE id=%s AND device_id=%s",
                           (frame["poll_id"],did))
                if (not poll or poll["status"]!="complete" or poll["quality"]!="good" or
                    poll["request_count"]!=1 or poll["response_count"]!=1 or poll["exception_count"]!=0):
                    raise ValueError("Incomplete archived poll")
                candidates=[b for b in bindings if b["device_id"]==did
                    and b["function_code"]==frame["function_code"]
                    and frame["start_address"]<=b["start_address"]
                    and b["start_address"]+binding_span(b)<=frame["start_address"]+len(frame["words"])]
                identity_addresses={int(k) for b in candidates for k in parse_json(b["identity_words_json"])}
                identity=identity_for(cur,frame,identity_addresses)
                check_budget()
                frames.append({"slot":did,"frame_id":fid,"poll_id":frame["poll_id"],
                    "start":frame["start_address"],"requested":frame["requested_count"],
                    "raw_words":len(frame["words"]),"at":frame["captured_at_utc"],
                    "identity_addresses_expected":len(identity_addresses),"identity_addresses_observed":len(identity)})
                # Single bounded query for exact timestamp (not latest values).
                stored_rows=m.rows(
                    "SELECT b.field_id,fs.observed_at_utc AS sample_stamp,fs.value_decimal AS sample_decimal,"
                    "fs.value_text AS sample_text,fs.raw_registers_json AS sample_words,"
                    "fs.quality AS sample_quality,fs.ingest_source AS sample_source,"
                    "e.frame_id AS evidence_frame_id,e.poll_id AS evidence_poll_id,"
                    "e.mapping_revision AS evidence_revision,e.signal_id AS evidence_signal_id,"
                    "ss.observed_at_utc AS signal_stamp,ss.value_decimal AS signal_decimal,"
                    "ss.quality AS signal_quality,ss.ingest_source AS signal_source "
                    "FROM rakurs_decoder_bindings b "
                    "LEFT JOIN rakurs_modbus_field_samples fs ON fs.device_id=b.device_id "
                    "AND fs.field_id=b.field_id AND fs.observed_at_utc=%s "
                    "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id "
                    "AND e.field_id=b.field_id AND e.observed_at_utc=%s "
                    "LEFT JOIN rakurs_samples ss ON ss.device_id=b.device_id "
                    "AND ss.signal_id=b.signal_id AND ss.observed_at_utc=%s "
                    "WHERE b.device_id=%s AND b.enabled=1 LIMIT %s",
                    (frame["captured_at_utc"],)*3+(did,MAX_BINDINGS+1))
                stored={r["field_id"]:r for r in stored_rows}
                if len(stored)!=len(stored_rows) or len(stored)>MAX_BINDINGS:
                    raise ValueError("Duplicate or excessive field evidence")
                for b in candidates:
                    check_budget()
                    key=(did,b["field_id"])
                    if key in seen:
                        raise ValueError("Ambiguous binding appears in two spans")
                    seen.add(key)
                    r=stored.get(b["field_id"],{})
                    try:
                        decoded=decode_binding(b,frame,identity)
                        state,reason=compare(b,frame,decoded,r)
                    except (DecodeError,ValueError,TypeError,KeyError,ArithmeticError):
                        decoded=None;state,reason="FAIL","invalid_decoder_or_storage_contract"
                    api=projected.get(did,{}).get(b["field_key"])
                    # Paired handler is deliberately a numeric subset of the
                    # full commissioned binding profile. Never claim HTTP/UI
                    # equality for fields that do not appear in this projection.
                    api_state="not_projected"
                    if api is not None:
                        api_state=("PASS" if decoded is not None and decoded["state"]=="good"
                            and api["value"]==decoded["value_decimal"] and api["frame_id"]==fid
                            and api["mapping_revision"]==b["mapping_revision"]
                            and api["observed_at_utc"]==frame["captured_at_utc"] else "FAIL")
                        if api_state=="FAIL":state,reason="FAIL","paired_projection_mismatch"
                    items.append({"slot":did,"field":b["field_key"],"signal":b["signal_key"],
                        "frame_id":fid,"at":frame["captured_at_utc"],"mapping_revision":b["mapping_revision"],
                        "raw_words":decoded["words"] if decoded else None,
                        "decoded":decoded["value_decimal"] if decoded else None,
                        "decoded_text":decoded["value_text"] if decoded else None,
                        "stored":r.get("sample_decimal"),"stored_text":r.get("sample_text"),
                        "dashboard_stored":r.get("signal_decimal"),"paired_projection":api.get("value") if api else None,
                        "projection_state":api_state,"state":state,"reason":reason})
            outside=[{"slot":b["device_id"],"field":b["field_key"]}
                     for b in bindings if (b["device_id"],b["field_id"]) not in seen]
            counts=Counter(i["state"] for i in items)
            per_slot={str(slot):dict(Counter(i["state"] for i in items if i["slot"]==slot)) for slot in (1,2)}
            core=pair.coherent_core(paired)
            state=("FAIL" if counts["FAIL"] else "PARTIAL" if counts["PARTIAL"] or
                   not core or not items else "PASS")
            return {"state":state,"scope":"exact_completed_wide_cycle_enabled_bindings",
                    "cycle":cycle,"first_at":paired["first_at"],"last_at":paired["at"],
                    "span_seconds":paired["span_seconds"],"frames":frames,"counts":dict(counts),
                    "per_slot":per_slot,"profile_enabled":len(bindings),"covered_bindings":len(seen),
                    "outside_cycle":outside,"core_available":core is not None,
                    "projection_counts":dict(Counter(i["projection_state"] for i in items)),
                    "fields":items,"all_catalog_verified":False,"physical_verified":False,
                    "http_ui_verified":False,"elapsed_ms":round((monotonic()-begin)*1000,2)}
        finally:
            db.rollback()


def main():
    from standalone import app as m
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sha",required=True)
    ap.add_argument("--cycle",help="Exact recent completed v100p_*_04 UID")
    args=ap.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}",args.sha):
        ap.error("Expected full release SHA")
    if args.cycle and not UID.fullmatch(args.cycle):
        ap.error("Expected exact wide cycle completion UID")
    with m.app.app_context():
        result=report(m,args.cycle)
    fields=result.pop("fields",[])
    for item in fields:
        print("G7_FIELD",json.dumps(item,default=str,ensure_ascii=False))
    print("G7_CYCLE",json.dumps({"release_sha":args.sha,**result},default=str,ensure_ascii=False))
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("G7_WIDE_CYCLE_EVIDENCE="+result["state"])
    if result["state"]=="FAIL":
        raise SystemExit(1)


if __name__=="__main__":
    main()
