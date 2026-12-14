#!/usr/bin/env python3
"""V166 286,305–308: targeted archived identity/status projection inventory.
No hardware reads, no changes, no repeat of full wire replay.
"""
import argparse
import ast
from pathlib import Path
from time import monotonic
from collections import Counter
from decimal import Decimal
import json
import re
from standalone import app as m
from standalone.archive_integrity import selected_words, P3_STATES
from standalone.verified_decode import decode_words, parse_json, rule_revision

IDENTITY={f"p3_{n:04d}" for n in range(1,13)}
BMS={f"p3_{n:04d}" for n in range(122,126)}
STATUS={f"p3_{n:04d}" for n in range(146,153)}
KEYS=IDENTITY|BMS|STATUS
SENSITIVE={"p3_0004"}


def emit(tag, **item):
    print(tag,json.dumps(item,default=str,ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-app",type=Path,required=True)
    args=parser.parse_args()
    # Evaluate only the reviewed function in this short-lived diagnostic process.
    # Never replace or import an entire installed app, nor restart a service.
    tree=ast.parse(args.candidate_app.read_text(encoding="utf-8"))
    funcs=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="physical_metadata_reports"]
    if len(funcs)!=1 or funcs[0].decorator_list:
        raise ValueError("Unexpected candidate definition")
    exec(compile(ast.Module(body=funcs,type_ignores=[]),str(args.candidate_app),"exec"),m.__dict__)
    print("CANDIDATE_METADATA_QUERY=IN_PROCESS_ONLY",flush=True)
    with m.app.app_context():
        db=m.conn()
        try:
            with db.cursor() as c:
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                c.execute("SELECT UTC_TIMESTAMP(6) AS now_utc")
                cutoff=c.fetchone()["now_utc"]
                seen=set()
                for d in m.parallel_registered_devices():
                    slot=d["slot_no"]
                    if (slot not in (1,2) or d["device_key"]!=f"deye_inverter_{slot}" or
                        d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or
                        d["member_verified"]!=1 or d["transport_verified"]!=1):
                        continue
                    if slot in seen:
                        raise ValueError("Duplicate verified slot")
                    seen.add(slot)
                    rows=m.latest_modbus_fields(d["id"])
                    selected=[r for r in rows if r["field_key"] in KEYS]
                    if len({r["field_key"] for r in selected})!=len(selected):
                        raise ValueError("Duplicate catalog key")
                    names=[v[0] for k,v in m.METADATA_REPORTS.items() if k in KEYS]
                    started=monotonic()
                    projected=m.physical_metadata_reports(d["id"],names)
                    elapsed=round(1000*(monotonic()-started),2)
                    emit("METADATA_QUERY",slot=slot,requested=len(names),returned=len(projected),elapsed_ms=elapsed,limit_ms=3000,result="PASS" if elapsed<=3000 else "REVIEW")
                    counts=Counter()
                    for r in selected:
                        key=r["field_key"]
                        group="identity" if key in IDENTITY else "bms" if key in BMS else "status"
                        limit=300 if group=="identity" else 600 if group=="bms" else 120
                        stamp=r["observed_at_utc"]
                        age=(cutoff-stamp).total_seconds() if stamp is not None else None
                        words=selected_words(r)
                        state="missing" if stamp is None else "unverified"
                        item=dict(slot=slot,key=key,name=r["field_name"],group=group,
                                  addresses=words,fc=r["binding_fc"],active=bool(r["binding_active"]),
                                  age_s=age,limit_s=limit,observed_at_utc=stamp)
                        if r["physical_verified"] and words and r["binding_fc"]==3 and age is not None and age>=0:
                            c.execute("SELECT /*+ MAX_EXECUTION_TIME(1800) */ b.rule_json,b.identity_words_json,"
                                "b.serial_number,b.function_code,b.start_address,b.word_count,b.mapping_revision,"
                                "s.raw_registers_json,s.value_decimal,s.value_text,e.frame_id,e.poll_id,e.mapping_revision AS revision "
                                "FROM rakurs_modbus_fields f JOIN rakurs_decoder_bindings b ON b.field_id=f.id "
                                "JOIN rakurs_modbus_field_samples s FORCE INDEX(PRIMARY) ON s.device_id=b.device_id "
                                "AND s.field_id=b.field_id AND s.observed_at_utc=%s "
                                "JOIN rakurs_decoded_evidence e ON e.device_id=s.device_id AND e.field_id=s.field_id "
                                "AND e.observed_at_utc=s.observed_at_utc "
                                "WHERE b.device_id=%s AND b.enabled=1 AND f.field_key=%s LIMIT 2",
                                (stamp,d["id"],key))
                            records=c.fetchall()
                            state="stored_evidence_mismatch"
                            if len(records)==1:
                                raw=records[0]
                                rule=parse_json(raw["rule_json"])
                                raw_words=parse_json(raw["raw_registers_json"])
                                revision=rule_revision(rule,parse_json(raw["identity_words_json"]),raw["serial_number"],
                                    raw["function_code"],raw["start_address"],raw["word_count"])
                                item["rule_mode"]=rule["mode"]
                                ok=(revision==raw["revision"]==raw["mapping_revision"]==r["evidence_mapping_revision"]
                                    and raw["frame_id"]==r["evidence_frame_id"] and raw["poll_id"]==r["evidence_poll_id"]
                                    and isinstance(raw_words,list) and len(raw_words)==len(words)
                                    and all(type(v) is int and 0<=v<=65535 for v in raw_words))
                                if ok:
                                    num,txt,quality=decode_words(raw_words,rule)
                                    ok=(quality=="good" and num==raw["value_decimal"]==r["value_decimal"]
                                        and txt==raw["value_text"]==r["value_text"])
                                    state=("fresh" if age<=limit else "archived") if ok else "decode_mismatch"
                                    if ok:
                                        item.update(frame_id=raw["frame_id"],poll_id=raw["poll_id"],
                                                    revision=revision,stored_word_decode_matches=True)
                                        if key in SENSITIVE:
                                            item["serial_matches_registered"]=txt==raw["serial_number"]
                                        else:
                                            item.update(value_decimal=num,value_text=txt)
                                        if rule["mode"]=="bitmask":
                                            mask=json.loads(txt)
                                            value=int(mask["raw"],16)
                                            item.update(mask_raw=mask["raw"],set_bits=mask["bits"],
                                                bits_match=[i for i in range(16*len(words)) if value&(1<<i)]==mask["bits"],
                                                labels_reference_only=mask["labels"])
                                        if key=="p3_0146" and num is not None:
                                            item["state_reference"]=P3_STATES.get(int(num))
                        metadata=m.METADATA_REPORTS.get(key)
                        if metadata:
                            signal,kind=metadata
                            p=projected.get(signal)
                            item["projection_key"]=signal
                            item["projection_state"]=("missing" if not p else
                                "same_capture" if p["observed_at_utc"]==stamp else "different_capture")
                            if p:
                                item["projection_at_utc"]=p["observed_at_utc"]
                                if key not in SENSITIVE:
                                    item["projection_raw"]=p.get("raw_value")
                                    item["projection_decimal"]=p.get("value_decimal")
                        item["state"]=state
                        item["firmware_semantics_verified"]=False
                        counts[state]+=1
                        emit("DEVICE_FIELD",**item)
                    emit("DEVICE_SLOT",slot=slot,counts=dict(counts),
                         catalog_missing=sorted(KEYS-{r["field_key"] for r in selected}),
                         projected_keys=sorted(projected),cutoff_utc=cutoff,
                         wire_replayed=False,atomic_device_snapshot=False)
                if seen!={1,2}:
                    raise ValueError("Verified pair incomplete")
        finally:
            if db.open:
                db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("RAKURS_V166_DEVICE_DIAGNOSTICS_INVENTORY=COMPLETE G7=OPEN")


if __name__=="__main__":
    main()
