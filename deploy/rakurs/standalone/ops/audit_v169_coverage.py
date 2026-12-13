"""V169: bounded read-only coverage of every catalog field and raw address.

Indexed latest reads per key, on one consistent snapshot. No equipment I/O,
binding writes, replay, checkpoint change, or claim that raw words prove
register semantics. A latest raw row is not a complete historical search.
"""
import argparse
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from time import perf_counter

from standalone.verified_decode import binding_span

SOURCES = {"rakurs_full_scan", "rakurs_poll_worker"}
CHUNK = 32

def emit(label, value):
    print(label, json.dumps(value, ensure_ascii=False, default=str), flush=True)

def parse(value):
    return json.loads(value) if isinstance(value, str) else value

def addresses(value):
    v = parse(value)
    if not isinstance(v, list) or any(type(a) is not int or not 0 <= a <= 65535 for a in v):
        raise ValueError("Invalid catalog register list")
    return set(v)

def layouts(field):
    v = parse(field["register_sets_json"])
    if not isinstance(v, list):
        raise ValueError("Invalid register sets")
    return [addresses(x) for x in v if x]

def chunks(seq):
    for i in range(0, len(seq), CHUNK):
        yield seq[i:i+CHUNK]

def physical_metadata(row, did):
    return (row.get("fingerprint") is not None and row.get("slave_id") == did
            and row.get("transport") in ("gateway", "modbus-tcp")
            and row.get("poll_source") in SOURCES and row.get("poll_quality") == "good"
            and row.get("poll_status") == "complete"
            and row.get("request_count") == row.get("response_count")
            and (row.get("response_count") or 0) > 0 and row.get("exception_count") == 0
            and row.get("frame_status") == "ok"
            and row.get("captured_at_utc") == row.get("observed_at_utc")
            and row.get("function_code") in (3, 4))

def sample_state(row, binding, did):
    if not row or row.get("observed_at_utc") is None:
        return "bound_no_record" if binding else "unbound_no_record"
    if not binding:
        return "unbound_stored"
    if (row.get("quality") == "good" and row.get("ingest_source") == "rakurs_verified_decoder"
            and (row.get("value_decimal") is not None or row.get("value_text") is not None)
            and row.get("evidence_revision") == binding["mapping_revision"]
            and row.get("evidence_signal_id") == binding["signal_id"]
            and row.get("function_code") == binding["function_code"]
            and physical_metadata(row, did)
            and row.get("start_address") is not None and row.get("requested_count") is not None
            and row["start_address"] <= binding["start_address"]
            and binding["start_address"] + binding_span(binding) <= row["start_address"] + row["requested_count"]):
        return "bound_current_evidence"
    return "bound_unverified_latest"

def raw_state(field, raw):
    union = addresses(field["registers_json"])
    sets = layouts(field)
    if not union:
        return "no_direct_register", 0, 0
    present = union.intersection(raw)
    # Alternative layouts must not be combined into a synthetic read.
    # This is an observed latest-frame candidate, not proof of semantics.
    for layout in sets:
        if layout and layout.issubset(raw):
            if len({raw[a]["frame_id"] for a in layout}) == 1:
                return "same_latest_frame_candidate", len(present), len(union)
    if any(layout and layout.issubset(raw) for layout in sets):
        return "layout_addresses_seen_separate_frames", len(present), len(union)
    return ("some_addresses_seen" if present else "no_recent_raw"), len(present), len(union)

def raw_latest(m, did, inventory, start, now):
    result = {}
    branch = (
        "SELECT * FROM (SELECT r.device_id,r.function_code AS raw_fc,r.register_address,"
        "r.observed_at_utc,r.raw_uint16,r.poll_id,r.frame_id,r.quality AS raw_quality,"
        "r.ingest_source AS raw_source FROM rakurs_modbus_register_samples r "
        "FORCE INDEX (ix_raw_register_device_time) "
        "WHERE r.device_id=%s AND r.function_code=%s AND r.register_address=%s "
        "AND r.observed_at_utc BETWEEN %s AND %s "
        "ORDER BY r.observed_at_utc DESC,r.poll_id DESC,r.frame_id DESC LIMIT 1) AS seek"
    )
    for group in chunks(inventory):
        params = tuple(v for a, fc in group for v in (did, fc, a, start, now))
        rows = m.rows(
            "SELECT /*+ MAX_EXECUTION_TIME(1800) */ x.*,p.slave_id,p.transport,"
            "p.ingest_source AS poll_source,p.status AS poll_status,p.quality AS poll_quality,"
            "p.request_count,p.response_count,p.exception_count,fp.poll_id AS fingerprint,"
            "f.status AS frame_status,f.function_code,f.captured_at_utc,f.start_address,f.requested_count "
            "FROM (" + " UNION ALL ".join(branch for _ in group) + ") x "
            "LEFT JOIN rakurs_modbus_poll_runs p ON p.id=x.poll_id AND p.device_id=x.device_id "
            "LEFT JOIN rakurs_modbus_frames f ON f.id=x.frame_id AND f.poll_id=x.poll_id AND f.device_id=x.device_id "
            "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id", params)
        for r in rows:
            a = r["register_address"]
            if (physical_metadata(r, did) and r["raw_quality"] == "good"
                    and r["raw_source"] == r["poll_source"] and r["raw_fc"] == r["function_code"]
                    and r["start_address"] <= a < r["start_address"] + r["requested_count"]):
                result[a] = r
    return result

FIELD_BATCH = 8


def _latest_stamps(m, did, group):
    # Equality on the first two PK columns allows MySQL MIN/MAX optimization
    # on the third. Fetch timestamps only, without materializing derived tables.
    scalar = ("(SELECT MAX(observed_at_utc) FROM rakurs_modbus_field_samples "
              "FORCE INDEX (PRIMARY) WHERE device_id=%s AND field_id=%s)")
    cols = [f"{scalar} AS stamp_{i}" for i in range(len(group))]
    row, = m.rows("SELECT /*+ MAX_EXECUTION_TIME(1800) */ " + ", ".join(cols),
                  tuple(v for fid in group for v in (did, fid)))
    return [(fid, row[f"stamp_{i}"]) for i, fid in enumerate(group)]


def _exact_samples(m, did, keys):
    match = "(field_id=%s AND observed_at_utc=%s)"
    return m.rows(
        "SELECT /*+ MAX_EXECUTION_TIME(1800) */ device_id,field_id,observed_at_utc,"
        "quality,ingest_source,value_decimal,value_text FROM rakurs_modbus_field_samples "
        "FORCE INDEX (PRIMARY) WHERE device_id=%s AND (" +
        " OR ".join(match for _ in keys) + ")",
        (did,) + tuple(v for key in keys for v in key))


def _exact_evidence(m, did, keys):
    # Literal PK ranges avoid joining the entire evidence history to a
    # materialized UNION. Keep missing metadata distinct from absent samples.
    match = "(e.field_id=%s AND e.observed_at_utc=%s)"
    return m.rows(
        "SELECT /*+ MAX_EXECUTION_TIME(1800) */ e.device_id,e.field_id,e.observed_at_utc,"
        "e.mapping_revision AS evidence_revision,e.signal_id AS evidence_signal_id,"
        "e.poll_id,e.frame_id,p.slave_id,p.transport,p.ingest_source AS poll_source,"
        "p.status AS poll_status,p.quality AS poll_quality,p.request_count,p.response_count,"
        "p.exception_count,fp.poll_id AS fingerprint,f.status AS frame_status,f.function_code,"
        "f.captured_at_utc,f.start_address,f.requested_count "
        "FROM rakurs_decoded_evidence e FORCE INDEX (PRIMARY) "
        "LEFT JOIN rakurs_modbus_poll_runs p FORCE INDEX (PRIMARY) "
        "ON p.id=e.poll_id AND p.device_id=e.device_id "
        "LEFT JOIN rakurs_modbus_frames f FORCE INDEX (PRIMARY) "
        "ON f.id=e.frame_id AND f.poll_id=p.id AND f.device_id=e.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp FORCE INDEX (PRIMARY) ON fp.poll_id=p.id "
        "WHERE e.device_id=%s AND (" + " OR ".join(match for _ in keys) + ")",
        (did,) + tuple(v for key in keys for v in key))


def field_latest(m, did, field_ids, *, stats=None, unresolved=None, deadline=None):
    """Use a read-only snapshot. Partial results require an explicit unresolved map."""
    if len(set(field_ids)) != len(field_ids):
        raise ValueError("Duplicate field IDs")
    result = {}
    width = FIELD_BATCH
    timeouts = 0
    elapsed = Counter()

    def skip(group, reason):
        if unresolved is None:
            raise TimeoutError(reason)
        for key in group:
            unresolved[key[0] if isinstance(key, tuple) else key] = reason

    def read(query, group):
        nonlocal timeouts, width
        rows = []
        pos = 0
        while pos < len(group):
            if deadline is not None and perf_counter() >= deadline:
                skip(group[pos:], "slot_budget")
                break
            part = group[pos:pos+width]
            started = perf_counter()
            try:
                rows.extend(query(m, did, part))
            except Exception as exc:
                if not exc.args or exc.args[0] != 3024:
                    raise
                timeouts += 1
                if stats is not None:
                    stats.update(timeouts=timeouts, last_timeout_stage=query.__name__,
                                 last_timeout_size=len(part))
                if len(part) > 1:
                    # Retain the reduced width for all later batches in this slot.
                    width = max(1, len(part)//2)
                    continue
                if unresolved is None:
                    raise
                skip(part, "mysql_3024" + query.__name__)
            finally:
                elapsed[query.__name__] += perf_counter() - started
            pos += len(part)
        return rows

    offset = 0
    while offset < len(field_ids):
        group = field_ids[offset:offset+width]
        offset += len(group)
        stamps = read(_latest_stamps, group)
        keys = [(fid, t) for fid, t in stamps if t is not None]
        pending = set(keys)
        for row in read(_exact_samples, keys):
            key = row["field_id"], row["observed_at_utc"]
            if row["device_id"] != did or key not in pending:
                raise ValueError("Unexpected latest sample key")
            pending.remove(key)
            result[key[0]] = row
        if any(not unresolved or fid not in unresolved for fid, t in pending):
            raise ValueError("Latest sample vanished within snapshot")
        keys = [key for key in keys if key not in pending]
        pending = set(keys)
        for row in read(_exact_evidence, keys):
            key = row["field_id"], row["observed_at_utc"]
            if row["device_id"] != did or key not in pending:
                raise ValueError("Unexpected evidence key")
            pending.remove(key)
            result[key[0]].update(row)
    if stats is not None:
        stats.update(final_batch=width, stage_ms={k: round(v*1000) for k,v in elapsed.items()})
    return result


def audit(m, hours, full=False):
    root = Path(__file__).resolve().parents[2]
    catalog = json.loads((root / "modbus_full_catalog.json").read_text(encoding="utf-8"))
    reference = json.loads((root / "standalone/static/register-reference-v1053.json").read_text(encoding="utf-8"))
    profile = {r["key"]: r for r in catalog["field_definitions"]}
    profile_addresses = {a for r in profile.values() for a in r["registers"]}
    reference_addresses = {r["address"] for r in reference["entries"]}
    fields = m.rows("SELECT id,field_key,group_name,field_name,unit,platform,derived,"
                    "registers_json,register_sets_json FROM rakurs_modbus_fields ORDER BY id LIMIT 1001")
    inventory = m.rows("SELECT address,function_code FROM rakurs_modbus_register_inventory ORDER BY address LIMIT 2001")
    if len(fields) > 1000 or len(inventory) > 2000:
        raise ValueError("Unexpected catalog size; refuse unbounded audit")
    db_keys = {r["field_key"] for r in fields}
    field_addresses = set().union(*(addresses(r["registers_json"]) for r in fields))
    inventory_addresses = {r["address"] for r in inventory}
    now = m.one("SELECT UTC_TIMESTAMP(6) AS now_utc")["now_utc"]
    start = now - timedelta(hours=hours)
    emit("CATALOG_RECONCILIATION", {
        "profile_fields": len(profile), "db_fields": len(fields),
        "profile_addresses": len(profile_addresses), "db_field_addresses": len(field_addresses),
        "reference_addresses": len(reference_addresses), "inventory_addresses": len(inventory_addresses),
        "db_only_fields": sorted(db_keys-profile.keys()),
        "profile_only_fields": sorted(profile.keys()-db_keys),
        "db_only_field_addresses": sorted(field_addresses-profile_addresses),
        "profile_only_addresses": sorted(profile_addresses-field_addresses),
        "inventory_missing_union": sorted((field_addresses|reference_addresses)-inventory_addresses),
        "inventory_extra_union": sorted(inventory_addresses-(field_addresses|reference_addresses))
    })
    emit("RAW_WINDOW", {"start":start,"end":now,"hours":hours})
    devices = m.parallel_registered_devices()
    pair = {d["id"]: d for d in devices if d.get("member_verified")==1 and d.get("transport_verified")==1}
    if set(pair) != {1,2} or any(pair[n].get("slot_no") != n or pair[n].get("modbus_address") != n for n in pair):
        raise ValueError("Unverified pair")
    bindings = m.rows("SELECT device_id,field_id,signal_id,serial_number,mapping_revision,function_code,"
                      "start_address,word_count,rule_json FROM rakurs_decoder_bindings WHERE enabled=1 LIMIT 2001")
    if len(bindings)>2000:
        raise ValueError("Unexpected binding count")
    requests = [(r["address"],r["function_code"]) for r in inventory if r["function_code"] in (3,4)]
    for did in (1,2):
        begin = perf_counter()
        approved = {b["field_id"]:b for b in bindings if b["device_id"]==did
                    and b["serial_number"]==pair[did]["serial_number"]}
        raw = raw_latest(m,did,requests,start,now)
        samples = field_latest(m,did,[r["id"] for r in fields])
        counts = Counter()
        groups = defaultdict(Counter)
        candidates = []
        for f in fields:
            fid = f["id"]
            binding = approved.get(fid)
            sample = samples.get(fid)
            state = sample_state(sample,binding,did)
            rstate, seen, total = raw_state(f,raw)
            counts[state] += 1
            groups[f["group_name"]][state] += 1
            item = {"device":did,"field":f["field_key"],"name":f["field_name"],"group":f["group_name"],
                    "state":state,"raw_state":rstate,"raw_seen":seen,"raw_total":total,
                    "addresses":sorted(addresses(f["registers_json"])),
                    "latest":sample.get("observed_at_utc") if sample else None}
            if not binding and rstate in ("same_latest_frame_candidate","layout_addresses_seen_separate_frames"):
                candidates.append(item)
            if full:
                emit("FIELD_COVERAGE",item)
            if f["field_key"] in ("p3_0114","p3_0119","p3_0157","v1053_0217"):
                emit("BMS_FIELD",item)
        emit("DEVICE_COVERAGE", {"device":did,"bindings":len(approved),"raw_confirmed_addresses":len(raw),
                                "raw_inventory_requested":len(requests),"states":dict(counts),
                                "elapsed_ms":round((perf_counter()-begin)*1000,2)})
        for group, stats in sorted(groups.items()):
            emit("GROUP_COVERAGE",{"device":did,"group":group,**dict(stats)})
        for item in candidates:
            emit("RAW_UNBOUND_CANDIDATE",item)
        extended = sorted(a for a in inventory_addresses if a>=10000)
        ext_good = [a for a in extended if a in raw]
        emit("EXTENDED_RAW", {"device":did,"inventory":len(extended),"observed":len(ext_good),
                             "observed_addresses":ext_good,
                             "zero_words":sum(raw[a]["raw_uint16"]==0 for a in ext_good),
                             "ffff_words":sum(raw[a]["raw_uint16"]==65535 for a in ext_good)})
        emit("BMS_RAW_LATEST", {"device":did,"words":[
            {"address":a,"word":raw[a]["raw_uint16"],"frame_id":raw[a]["frame_id"],
             "observed_at_utc":raw[a]["observed_at_utc"]}
            for a in range(210,224) if a in raw]})
        emit("PACK_RAW_LATEST", {"device":did,"words":[
            {"address":a,"word":raw[a]["raw_uint16"],"frame_id":raw[a]["frame_id"],
             "observed_at_utc":raw[a]["observed_at_utc"]}
            for a in (10002,10003,10005,10006,10007,10009,10010,10013,10014,10015,10016,
                      *(10048+38*n for n in range(6))) if a in raw]})

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hours", type=int, default=168)
    ap.add_argument("--full", action="store_true")
    args = ap.parse_args()
    if not 1<=args.hours<=168:
        ap.error("hours must be in 1..168")
    from standalone import app as m
    with m.app.app_context():
        db = m.conn()
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
            cur.execute("START TRANSACTION READ ONLY")
        print("MYSQL_TRANSACTION=READ_ONLY",flush=True)
        try:
            audit(m,args.hours,args.full)
        finally:
            db.rollback()
            print("MYSQL_READ_ONLY_TRANSACTION=ROLLED_BACK",flush=True)
    print("V169_COVERAGE_INVENTORY=COMPLETE",flush=True)

if __name__=="__main__":
    main()
