"""Read-only V1063_INCREMENTAL: compare historical decoder publications with archived words."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
import json
import time

from standalone import app
from standalone.decoder_worker import FRAME_SQL
from standalone.modbus_wire import verify_read
from standalone.verified_decode import (
    binding_offsets, binding_span, parse_json, decode_words,
    dashboard_value, approved_mapping_revisions,
)

ANCHORS = (587, 588, 590, 591, 594, 621, 627, 633, 636, 637)
TARGET = set(range(586, 598)) | {621} | set(range(627, 638)) | set(range(691, 696))
START = datetime(2026, 12, 17, 17, 30, 5, 47969)
END = None
SOURCE = "rakurs_verified_decoder"
BATCH = 32

def emit(label, **data):
    print(label, json.dumps(data, default=str, ensure_ascii=False), flush=True)

def marks(items):
    return ",".join(["%s"] * len(items))

def wire(f):
    response = bytes(f["response_bytes"])
    if f["transport"] in ("gateway", "rs485"):
        payload = response[3:-2]
    elif f["transport"] == "modbus-tcp":
        payload = response[9:]
    else:
        raise ValueError("Unexpected transport")
    if len(payload) != f["requested_count"] * 2:
        raise ValueError("Unexpected payload size")
    words = [int.from_bytes(payload[i:i+2], "big") for i in range(0, len(payload), 2)]
    verify_read(transport=f["transport"], slave=f["slave_id"], fc=f["function_code"],
        address=f["start_address"], count=f["requested_count"], status=f["status"],
        request=bytes(f["request_bytes"]), response=response, words=words, bits=[],
        wire_format="rtu" if f["transport"] == "gateway" else None)
    return words

def equal(a, b):
    if a is None or b is None:
        return a is b
    return Decimal(str(a)) == Decimal(str(b))

def compare(b, f, words, r):
    value, txt, quality = decode_words(words, b["rule"])
    if r["e_frame"] is None:
        if r["field_present"] is not None or r["signal_present"] is not None:
            return "sample_without_evidence"
        return "unpublished_candidate" if quality == "good" else "current_rule_rejects"
    if (r["e_frame"], r["e_poll"], r["e_signal"]) != (f["frame_id"], f["poll_id"], b["signal_id"]):
        return "different_evidence"
    if r["revision"] not in b["revisions"]:
        return "historical_revision_not_current"
    if quality != "good":
        return "current_rule_rejects_published"
    if r["field_present"] is None:
        return "field_missing"
    if r["field_quality"] != "good" or r["field_source"] != SOURCE:
        return "field_provenance_mismatch"
    if not equal(value, r["field_value"]) or txt != r["field_text"]:
        return "field_value_mismatch"
    if parse_json(r["field_words"]) != words:
        return "field_words_mismatch"
    if b["signal_id"] is not None:
        if r["signal_present"] is None:
            return "signal_missing"
        if r["signal_quality"] != "good" or r["signal_source"] != SOURCE:
            return "signal_provenance_mismatch"
        if not equal(dashboard_value(value, b["field_unit"], b["signal_unit"]), r["signal_value"]):
            return "signal_value_mismatch"
    return "matches_current_rule"

def main():
    global END
    db = app.open_db()
    started = time.monotonic()
    totals = defaultdict(Counter)
    fields = defaultdict(Counter)
    days = defaultdict(Counter)
    examples = Counter()
    bindings = defaultdict(dict)
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
            c.execute("SET SESSION TRANSACTION READ ONLY")
            c.execute("START TRANSACTION READ ONLY")
            c.execute("SELECT last_poll_id,UTC_TIMESTAMP(6) AS now_utc FROM rakurs_decoder_progress WHERE id=1")
            scope = c.fetchone()
            checkpoint = scope["last_poll_id"]
            END = scope["now_utc"]
            if not START < END <= START+timedelta(days=2):
                raise ValueError("V1063 incremental window outside bounded scope")
            c.execute("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                "JOIN rakurs_parallel_members p ON p.device_id=d.id "
                "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                "WHERE b.enabled=1 AND p.member_kind='physical' AND p.member_verified=1 "
                "AND p.transport_verified=1 AND d.kind='inverter' ORDER BY b.device_id,b.field_id")
            for b in c.fetchall():
                offsets = binding_offsets(b)
                if b["function_code"] != 3 or not TARGET.intersection(b["start_address"]+i for i in offsets):
                    continue
                b.update(offsets=offsets, span=binding_span(b), rule=parse_json(b["rule_json"]),
                         revisions=set(approved_mapping_revisions(b)))
                bindings[b["device_id"]][b["field_id"]] = b
                emit("V1063_INCREMENTAL_BINDING", device=b["device_id"], field=b["field_key"],
                     signal=b["signal_key"], addresses=[b["start_address"]+i for i in offsets],
                     rule=b["rule"], revisions=sorted(b["revisions"]))
            if set(bindings) != {1, 2}:
                raise ValueError("Expected two physical devices")
            db.rollback()
            emit("V1063_INCREMENTAL_SCOPE", start=START, end=END, checkpoint=checkpoint,
                 anchors=ANCHORS, identity_reverified=False, semantics_approved=False)
            t = START
            while t < END:
                until = min(t + timedelta(minutes=15), END)
                for d, bs in bindings.items():
                    counts = Counter()
                    fieldids = list(bs)
                    c.execute("START TRANSACTION READ ONLY")
                    try:
                        hits = defaultdict(dict)
                        for a in ANCHORS:
                            c.execute("SELECT frame_id,poll_id,observed_at_utc,raw_uint16 "
                                "FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) "
                                "WHERE device_id=%s AND function_code=3 AND register_address=%s "
                                "AND observed_at_utc >= %s AND observed_at_utc < %s AND quality='good' "
                                "AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')",
                                (d,a,t,until))
                            for r in c.fetchall():
                                if r["poll_id"] > checkpoint:
                                    counts["anchor_rows_after_checkpoint"] += 1
                                    continue
                                if a in hits[r["frame_id"]]:
                                    raise ValueError("Duplicate anchor")
                                hits[r["frame_id"]][a] = r
                        ids = sorted(hits)
                        for i in range(0,len(ids),BATCH):
                            batch = ids[i:i+BATCH]
                            c.execute(FRAME_SQL+"WHERE f.id IN ("+marks(batch)+")",tuple(batch))
                            frames = {f["frame_id"]:f for f in c.fetchall()}
                            if set(frames) != set(batch):
                                raise ValueError("Missing frame")
                            c.execute("SELECT f.id AS fid,b.field_id AS bid,e.frame_id AS e_frame,"
                                "e.poll_id AS e_poll,e.signal_id AS e_signal,e.mapping_revision AS revision,"
                                "s.field_id AS field_present,s.value_decimal AS field_value,"
                                "s.value_text AS field_text,s.raw_registers_json AS field_words,"
                                "s.quality AS field_quality,s.ingest_source AS field_source,"
                                "m.signal_id AS signal_present,m.value_decimal AS signal_value,"
                                "m.quality AS signal_quality,m.ingest_source AS signal_source "
                                "FROM rakurs_modbus_frames f FORCE INDEX (PRIMARY) "
                                "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.device_id=f.device_id "
                                "AND b.field_id IN ("+marks(fieldids)+") AND b.enabled=1 "
                                "AND b.function_code=f.function_code AND b.start_address>=f.start_address "
                                "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=f.device_id "
                                "AND e.field_id=b.field_id AND e.observed_at_utc=f.captured_at_utc "
                                "LEFT JOIN rakurs_modbus_field_samples s ON s.device_id=f.device_id "
                                "AND s.field_id=b.field_id AND s.observed_at_utc=f.captured_at_utc "
                                "LEFT JOIN rakurs_samples m ON m.device_id=f.device_id "
                                "AND m.signal_id=b.signal_id AND m.observed_at_utc=f.captured_at_utc "
                                "WHERE f.id IN ("+marks(batch)+") AND f.device_id=%s",
                                (*fieldids,*batch,d))
                            joined = {}
                            for r in c.fetchall():
                                key = (r["fid"],r["bid"])
                                if key in joined:
                                    raise ValueError("Ambiguous publication")
                                joined[key] = r
                            for fid in batch:
                                f = frames[fid]
                                if (f["device_id"] != d or f["slave_id"] != d or f["function_code"] != 3
                                        or f["quality"] != "good" or f["status"] != "ok"
                                        or f["ingest_source"] not in ("rakurs_poll_worker","rakurs_full_scan")):
                                    raise ValueError("Unexpected frame provenance")
                                w = wire(f)
                                for a,r in hits[fid].items():
                                    off = a-f["start_address"]
                                    if not 0 <= off < len(w) or w[off] != r["raw_uint16"] or f["poll_id"] != r["poll_id"] or f["captured_at_utc"] != r["observed_at_utc"]:
                                        raise ValueError("Anchor mismatch")
                                counts["wire_frames"] += 1
                                for bid,b in bs.items():
                                    off = b["start_address"]-f["start_address"]
                                    if off < 0 or off+b["span"] > len(w):
                                        continue
                                    words = [w[off+j] for j in b["offsets"]]
                                    row = joined[fid,bid]
                                    state = compare(b,f,words,row)
                                    counts["candidate_publications"] += 1
                                    counts[state] += 1
                                    fields[d,b["field_key"]][state] += 1
                                    key = (d,b["field_key"],state)
                                    if state != "matches_current_rule" and examples[key] < 3:
                                        emit("V1063_INCREMENTAL_EXAMPLE",device=d,field=b["field_key"],state=state,
                                             frame=fid,at=f["captured_at_utc"],words=words,
                                             field_value=row["field_value"],signal_value=row["signal_value"],
                                             revision=row["revision"])
                                        examples[key] += 1
                        if counts["wire_frames"] != len(ids):
                            raise ValueError("Incomplete frame count")
                    finally:
                        db.rollback()
                    totals[d].update(counts)
                    days[(t+timedelta(hours=2)).date(),d].update(counts)
                    emit("V1063_INCREMENTAL_WINDOW",device=d,start=t,end=until,counts=dict(counts),
                         elapsed=round(time.monotonic()-started,2))
                t=until
                time.sleep(.03)
            c.execute("START TRANSACTION READ ONLY")
            c.execute("SELECT device_id,field_id,mapping_revision,identity_variants_json,enabled "
                      "FROM rakurs_decoder_bindings WHERE device_id IN (1,2)")
            current={(r["device_id"],r["field_id"]):r for r in c.fetchall()}
            for d,bs in bindings.items():
                for bid,b in bs.items():
                    r=current[d,bid]
                    if not r["enabled"] or r["mapping_revision"] != b["mapping_revision"] or parse_json(r["identity_variants_json"]) != parse_json(b["identity_variants_json"]):
                        raise ValueError("Mapping changed during audit")
            db.rollback()
            for (day,d),counts in sorted(days.items()):
                emit("V1063_INCREMENTAL_DAY",date=day,device=d,counts=dict(counts))
            for (d,k),counts in sorted(fields.items()):
                emit("V1063_INCREMENTAL_FIELD",device=d,field=k,counts=dict(counts))
            for d,counts in totals.items():
                emit("V1063_INCREMENTAL_DEVICE",device=d,counts=dict(counts))
            emit("V1063_INCREMENTAL_SUMMARY",elapsed=round(time.monotonic()-started,2),checkpoint=checkpoint,
                 identity_reverified=False,semantic_approval=False,api_browser_acceptance=False)
            print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1063_INCREMENTAL_PUBLICATION_AUDIT=COMPLETE")
    finally:
        db.close()

if __name__ == "__main__":
    main()
