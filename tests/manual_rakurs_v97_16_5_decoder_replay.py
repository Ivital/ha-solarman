"""Read-only sampled replay, no collector, no decoder writes.

Run under the existing web read-only account with the pinned release module
directory as argv[1]. Independent arithmetic uses the commissioned rule, not
decode_words. This does not certify physical semantics or re-establish
historical serial/firmware identity from the original identity frames.
"""
import ast
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic

from standalone.app import open_db

MODULES = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(MODULES))
from modbus_wire import verify_read

D = Decimal
SOURCE = "rakurs_verified_decoder"
RAW = {"rakurs_full_scan", "rakurs_poll_worker"}


def emit(label, value):
    print(label, json.dumps(value, default=str, ensure_ascii=False), flush=True)


def parse(value):
    return json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value


def chunks(values, size):
    for i in range(0, len(values), size):
        yield values[i:i+size]


def marks(values):
    return ",".join(["%s"]*len(values))


def independent(words, rule):
    """Recalculate previously accepted values; invalid states fail closed."""
    assert words and all(type(w) is int and 0 <= w <= 65535 for w in words)
    assert words not in rule.get("invalid_words", [])
    order = rule.get("word_order", list(range(len(words))))
    assert sorted(order) == list(range(len(words)))
    seq = [words[i] for i in order]
    raw_bytes = b"".join(w.to_bytes(2, "big") for w in seq)
    raw = int.from_bytes(raw_bytes, "big")
    mode = rule["mode"]
    if mode in {"numeric", "sum_words"}:
        signed = rule["signed"]
        assert type(signed) is bool
        if mode == "sum_words":
            assert not set(seq).intersection(rule.get("invalid_components", []))
            n = sum(int.from_bytes(w.to_bytes(2, "big"), "big", signed=signed) for w in seq)
        else:
            n = int.from_bytes(raw_bytes, "big", signed=signed)
        scale = D(str(rule["scale"]))
        assert scale.is_finite() and scale != 0
        value = D(n)*scale + D(str(rule.get("offset", 0)))
        assert value.is_finite() and abs(value) < D("1e15")
        assert value == value.quantize(D(".000000001"))
        assert rule.get("minimum") is None or value >= D(str(rule["minimum"]))
        assert rule.get("maximum") is None or value <= D(str(rule["maximum"]))
        return value, None
    if mode == "deye_bms_current":
        assert order == [0, 1, 2]
        soc, voltage, current = seq
        assert 0 <= soc <= 100 and 4000 <= voltage <= 8000 and current not in (0, 65535)
        n = int.from_bytes(current.to_bytes(2, "big"), "big", signed=True)
        assert abs(n) <= 1000
        return D(n), None
    if mode == "deye_clock":
        assert order == [0, 1, 2]
        yy, month, day, hour, minute, second = raw_bytes
        assert yy <= 99
        return None, datetime(2000+yy, month, day, hour, minute, second).isoformat(timespec="seconds")
    if mode == "ascii":
        text = b"".join(w.to_bytes(2, rule["byte_order"]) for w in seq).rstrip(b"\x00").decode("ascii")
        assert all(32 <= ord(c) <= 126 for c in text)
        return None, text
    if mode == "hex":
        return None, raw_bytes.hex().upper()
    if mode == "enum":
        return None, rule["lookup"][str(raw)]
    if mode == "bitmask":
        active = [i for i in range(len(raw_bytes)*8) if raw & (1 << i)]
        return None, json.dumps({"raw": "0x"+raw_bytes.hex().upper(), "bits": active,
            "labels": [rule.get("lookup", {}).get(str(i), f"bit {i}") for i in active]},
            ensure_ascii=False, separators=(",", ":"))
    if mode == "bit":
        assert 0 <= rule["bit"] < len(raw_bytes)*8
        return D((raw >> rule["bit"]) & 1), None
    raise ValueError("Unknown rule mode")


def convert(value, source, target):
    aliases = {"В":"V", "А":"A", "Гц":"Hz", "кВт":"kW", "Вт":"W",
               "кВт·год":"kWh", "кВт·г":"kWh", "А·год":"Ah", "А·г":"Ah"}
    source, target = aliases.get(source, source), aliases.get(target, target)
    assert value is not None and source is not None and target is not None
    if source == target:
        return value
    if (source, target) == ("W", "kW"):
        return value / D(1000)
    if (source, target) == ("kW", "W"):
        return value * D(1000)
    raise ValueError("Incompatible signal units")


def main():
    started = monotonic()
    times = []
    db = open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

        def read(sql, args=()):
            assert sql.startswith("SELECT ")
            t = monotonic()
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME(2500) */ "+sql[7:], args)
                data = list(cur.fetchall())
            times.append((monotonic()-t)*1000)
            return data

        now = read("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi = now - timedelta(seconds=120)
        lo = hi - timedelta(minutes=30)
        emit("AUDIT_WINDOW", {"start":lo, "end":hi})
        bindings = read(
            "SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit,"
            "s.signal_key,pm.modbus_address FROM rakurs_decoder_bindings b "
            "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
            "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
            "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
            "JOIN rakurs_parallel_members pm ON pm.device_id=d.id "
            "WHERE b.enabled=1 AND d.kind='inverter' AND pm.member_kind='physical' "
            "AND pm.member_verified=1 AND pm.transport_verified=1 AND d.id IN (1,2) "
            "ORDER BY b.device_id,b.field_id")
        by_key = {(b["device_id"],b["field_id"]):b for b in bindings}
        counts = Counter(b["device_id"] for b in bindings)
        assert len(by_key) == len(bindings) and counts == {1:215,2:202}, counts
        emit("ACTIVE_BINDINGS",counts)
        evidence = []
        branch = ("(SELECT device_id,field_id,signal_id,observed_at_utc,frame_id,poll_id,mapping_revision "
                  "FROM rakurs_decoded_evidence FORCE INDEX (PRIMARY) WHERE device_id=%s AND field_id=%s "
                  "AND observed_at_utc BETWEEN %s AND %s AND mapping_revision=%s "
                  "ORDER BY observed_at_utc DESC LIMIT 3)")
        for batch in chunks(bindings,24):
            args = tuple(v for b in batch for v in (b["device_id"],b["field_id"],lo,hi,b["mapping_revision"]))
            evidence.extend(read(
                "SELECT e.*,m.value_decimal AS stored_number,m.value_text AS stored_text,"
                "m.raw_registers_json,m.quality AS field_quality,m.ingest_source AS field_source,"
                "s.value_decimal AS signal_value,s.quality AS signal_quality,s.ingest_source AS signal_source "
                "FROM ("+" UNION ALL ".join(branch for _ in batch)+") AS e "
                "LEFT JOIN rakurs_modbus_field_samples m ON m.device_id=e.device_id AND m.field_id=e.field_id "
                "AND m.observed_at_utc=e.observed_at_utc "
                "LEFT JOIN rakurs_samples s ON s.device_id=e.device_id AND s.signal_id=e.signal_id "
                "AND s.observed_at_utc=e.observed_at_utc", args))
        assert len(evidence)<=3*len(bindings)
        sampled = Counter((e["device_id"],e["field_id"]) for e in evidence)
        missing = [{"device_id":b["device_id"],"field":b["field_key"]} for k,b in by_key.items() if not sampled[k]]
        emit("SAMPLE_COVERAGE",{"samples":len(evidence),"fields":len(sampled),"missing":missing,
                               "samples_per_field":Counter(sampled.values())})
        frame_ids = sorted({e["frame_id"] for e in evidence})
        frames, raw = {}, defaultdict(list)
        for batch in chunks(frame_ids,48):
            for f in read(
                "SELECT f.id AS frame_id,f.poll_id,f.device_id,f.captured_at_utc,f.function_code,"
                "f.start_address,f.requested_count,f.status,f.request_bytes,f.response_bytes,"
                "p.slave_id,p.transport,p.quality,p.ingest_source FROM rakurs_modbus_frames f "
                "JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                "WHERE f.id IN ("+marks(batch)+")", tuple(batch)):
                assert f["frame_id"] not in frames
                frames[f["frame_id"]]=f
            for r in read(
                "SELECT frame_id,poll_id,device_id,register_address,raw_uint16,observed_at_utc,"
                "function_code,quality,ingest_source FROM rakurs_modbus_register_samples "
                "WHERE frame_id IN ("+marks(batch)+") ORDER BY frame_id,register_address", tuple(batch)):
                raw[r["frame_id"]].append(r)
        assert set(frames)==set(frame_ids)==set(raw)
        words_by_frame={}
        for fid,f in frames.items():
            records=raw[fid]
            assert f["status"]=="ok" and f["quality"]=="good" and f["ingest_source"] in RAW
            assert f["function_code"] in (3,4)
            assert [r["register_address"] for r in records]==list(range(f["start_address"],f["start_address"]+f["requested_count"])),fid
            assert all(r["poll_id"]==f["poll_id"] and r["device_id"]==f["device_id"] and
                       r["observed_at_utc"]==f["captured_at_utc"] and r["function_code"]==f["function_code"] and
                       r["quality"]==f["quality"] and r["ingest_source"]==f["ingest_source"] for r in records),fid
            words=[r["raw_uint16"] for r in records]
            verify_read(transport=f["transport"],slave=f["slave_id"],fc=f["function_code"],
                        address=f["start_address"],count=f["requested_count"],status="ok",
                        request=bytes(f["request_bytes"]),response=bytes(f["response_bytes"]),
                        words=words,bits=[],wire_format="rtu" if f["transport"]=="gateway" else None)
            words_by_frame[fid]=words
        emit("WIRE_REPLAY",{"frames":len(frames),"raw_words":sum(map(len,words_by_frame.values()))})
        failures=[]
        modes=Counter()
        good=Counter()
        signal_matches=Counter()
        for e in evidence:
            b=by_key[e["device_id"],e["field_id"]]
            f=frames[e["frame_id"]]
            try:
                rule=parse(b["rule_json"])
                identity=parse(b["identity_words_json"])
                canonical=json.dumps({"rule":rule,"identity":identity,"serial":b["serial_number"],
                    "function":b["function_code"],"start":b["start_address"],"count":b["word_count"]},
                    sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)
                assert hashlib.sha256(canonical.encode()).hexdigest()==b["mapping_revision"]==e["mapping_revision"],"revision"
                assert e["signal_id"]==b["signal_id"],"signal identity"
                assert f["device_id"]==e["device_id"] and f["poll_id"]==e["poll_id"] and f["captured_at_utc"]==e["observed_at_utc"],"frame identity"
                assert f["slave_id"]==b["modbus_address"] and f["function_code"]==b["function_code"],"slave/function"
                offsets=rule.get("word_offsets",list(range(b["word_count"])))
                assert len(offsets)==b["word_count"] and offsets==sorted(set(offsets)) and offsets[0]==0
                indices=[b["start_address"]-f["start_address"]+o for o in offsets]
                assert all(0<=i<len(words_by_frame[e["frame_id"]]) for i in indices),"span"
                words=[words_by_frame[e["frame_id"]][i] for i in indices]
                assert words==parse(e["raw_registers_json"]),"stored raw words"
                number,text=independent(words,rule)
                assert e["field_quality"]=="good" and e["field_source"]==SOURCE,"field provenance"
                assert number==e["stored_number"],"numeric value"
                assert text==e["stored_text"],"text value"
                if b["signal_id"] is not None:
                    assert e["signal_quality"]=="good" and e["signal_source"]==SOURCE,"signal provenance"
                    assert convert(number,b["field_unit"],b["signal_unit"])==e["signal_value"],"signal conversion"
                    signal_matches[b["device_id"]]+=1
                modes[rule["mode"]]+=1
                good[b["device_id"]]+=1
            except (AssertionError,ValueError,TypeError,KeyError,ArithmeticError) as exc:
                failures.append({"device_id":b["device_id"],"field":b["field_key"],"frame_id":e["frame_id"],
                                 "reason":str(exc)[:160]})
        emit("REPLAY_RESULT",{"matched_samples":good,"signal_matches":signal_matches,
                              "modes":modes,"failures":failures})
        tree=ast.parse((MODULES/"full_register_scan.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.Assign) and
                  any(isinstance(t,ast.Name) and t.id=="CATALOG_RANGES" for t in n.targets))
        catalog={a for first,last in ast.literal_eval(node.value) for a in range(first,last+1)}
        extended={a for a in catalog if a>=10000}
        assert len(extended)==594 and len(catalog-extended)==686
        for did in (1,2):
            rec=read("SELECT start_address,requested_count,COUNT(*) AS attempts,SUM(status='ok') AS successes "
                     "FROM rakurs_modbus_frames WHERE device_id=%s AND function_code=3 AND start_address>=10000 "
                     "AND captured_at_utc BETWEEN %s AND %s GROUP BY start_address,requested_count",
                     (did,now-timedelta(days=7),now))
            attempted,success=set(),set()
            for r in rec:
                span=set(range(r["start_address"],r["start_address"]+r["requested_count"]))
                attempted.update(span)
                if r["successes"]:
                    success.update(span)
            emit("EXTENDED_COVERAGE",{"device_id":did,"catalog":len(extended),
                  "attempted":len(attempted & extended),"successful":len(success & extended),
                  "remaining":sorted(extended-attempted),"attempts":sum(r["attempts"] for r in rec)})
        emit("PERFORMANCE",{"selects":len(times),"maximum_sql_ms":round(max(times),3),
                            "elapsed_seconds":round(monotonic()-started,3)})
        assert not missing and not failures and sum(good.values())==len(evidence)
        print("V97_16_5_SAMPLED_DECODER_REPLAY=PASS",flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()


if __name__=="__main__":
    main()
