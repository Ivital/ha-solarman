"""Read-only GEN history: master operational reports, sum of two counter reports."""
from datetime import timedelta
from decimal import Decimal
from time import monotonic
from zoneinfo import ZoneInfo
from datetime import timezone
from .mppt_history import grid_start, STEP, MAX_WINDOW

FIELDS = {
    "generator_power": ("p3_0219", "W", "кВт"),
    "generator_l1_power": ("p3_0216", "W", "кВт"),
    "generator_l2_power": ("p3_0217", "W", "кВт"),
    "generator_l3_power": ("p3_0218", "W", "кВт"),
    "generator_l1_voltage": ("p3_0213", "V", "В"),
    "generator_l2_voltage": ("p3_0214", "V", "В"),
    "generator_l3_voltage": ("p3_0215", "V", "В"),
    "generator_energy_today": ("p3_0138", "kWh", "кВт·год"),
    "generator_energy_total": ("p3_0139", "kWh", "кВт·год"),
    "generator_status": ("p3_0150", None, "біт"),
    "generator_total_hours": ("v1053_0512", "h", "год"),
    "generator_day_hours": ("v1053_0539", "h", "год"),
}


COUNTERS = frozenset(("generator_energy_today","generator_energy_total","generator_total_hours","generator_day_hours"))
DAILY = frozenset(("generator_energy_today","generator_day_hours"))
MAX_COUNTER_SKEW_SECONDS = 120


def combine(key, reports):
    first = reports.get("1", {})
    if key not in COUNTERS:
        return dict(first) if first.get("state") == "recorded" else {"state":"missing","value_decimal":None,"sample_at_utc":None}
    second = reports.get("2", {})
    missing = {"state":"missing","value_decimal":None,"sample_at_utc":None,"sample_times_utc":[]}
    if any(r.get("state") != "recorded" for r in (first,second)):
        return missing
    times = [r["sample_at_utc"] for r in (first,second)]
    if abs((times[1]-times[0]).total_seconds()) > MAX_COUNTER_SKEW_SECONDS:
        return missing
    if key in DAILY:
        days = [t.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).date() for t in times]
        if days[0] != days[1]:
            return missing
    return {"state":"recorded","value_decimal":first["value_decimal"]+second["value_decimal"],
            "sample_at_utc":None,"sample_times_utc":times}


def point(key, row, left, right):
    missing = {"state":"missing","sample_at_utc":None,"value_decimal":None}
    if not row or not row.get("evidence_verified") or row.get("quality") != "good":
        return missing
    if row.get("ingest_source") != "rakurs_verified_decoder":
        return missing
    _, source_unit, _ = FIELDS[key]
    stamp, value = row.get("observed_at_utc"), row.get("value_decimal")
    if row.get("unit") != source_unit or value is None or stamp is None or not left <= stamp < right:
        return missing
    value = Decimal(str(value))
    if not value.is_finite() or (source_unit != "W" and value < 0):
        return missing
    if key == "generator_status" and value not in (0,1):
        return missing
    return {"state":"recorded","sample_at_utc":stamp,
            "value_decimal":value / 1000 if source_unit == "W" else value}


def load_history(open_db, devices, key, lo, hi):
    if key not in FIELDS or not lo < hi <= lo + MAX_WINDOW:
        raise ValueError("Invalid GEN history window or key")
    by_slot = {d["slot_no"]:d for d in devices if d.get("kind") == "inverter"
               and d.get("member_verified") == 1 and d.get("transport_verified") == 1
               and d.get("slot_no") in (1,2)
               and d.get("device_key") == f'deye_inverter_{d["slot_no"]}'}
    slots = (1,2) if key in COUNTERS else (1,)
    if not set(slots).issubset(by_slot):
        return {"state":"unavailable","reason":"physical_registration_missing","devices":[],"buckets":[]}
    field, source_unit, unit = FIELDS[key]
    started = monotonic()
    db = open_db()
    calls = 0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql, params=()):
            nonlocal calls
            remaining = 8 - (monotonic()-started)
            if remaining <= 0 or not sql.startswith("SELECT "):
                raise TimeoutError("GEN history budget")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],params)
                calls += 1
                return list(cur.fetchall())
        now = query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi = min(hi,now)
        if hi <= lo:
            return {"state":"unavailable","reason":"future_window","devices":[],"buckets":[]}
        origin = grid_start(lo)
        found = {}
        for slot in slots:
            d=by_slot[slot]
            sql = (
                "SELECT m.observed_at_utc,m.value_decimal,m.quality,m.ingest_source,k.unit,b.bucket_no,"
                "EXISTS (SELECT 1 FROM rakurs_decoder_bindings z "
                "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=z.device_id AND e.field_id=z.field_id "
                "AND (e.mapping_revision=z.mapping_revision OR COALESCE(JSON_CONTAINS(z.identity_variants_json,JSON_OBJECT('base_revision',z.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
                "AND e.signal_id <=> z.signal_id "
                "AND e.observed_at_utc=m.observed_at_utc "
                "STRAIGHT_JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
                "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
                "AND f.status='ok' AND f.function_code IN (3,4) "
                "STRAIGHT_JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                "WHERE z.device_id=m.device_id AND z.field_id=m.field_id AND z.enabled=1 "
                "AND z.serial_number=%s) AS evidence_verified "
                "FROM (SELECT k.id AS field_id,TIMESTAMPDIFF(MICROSECOND,%s,x.observed_at_utc) DIV 300000000 AS bucket_no,"
                "MAX(x.observed_at_utc) AS stamp FROM rakurs_modbus_fields k "
                "STRAIGHT_JOIN rakurs_modbus_field_samples x FORCE INDEX (PRIMARY) "
                "ON x.device_id=%s AND x.field_id=k.id "
                "WHERE k.field_key=%s AND k.unit <=> %s AND x.observed_at_utc >= %s AND x.observed_at_utc < %s "
                "GROUP BY k.id,bucket_no) b "
                "JOIN rakurs_modbus_field_samples m FORCE INDEX (PRIMARY) "
                "ON m.device_id=%s AND m.field_id=b.field_id AND m.observed_at_utc=b.stamp "
                "JOIN rakurs_modbus_fields k ON k.id=m.field_id")
            found[slot] = {}
            for row in query(sql,(d["serial_number"],origin,d["id"],field,source_unit,lo,hi,d["id"])):
                index = int(row["bucket_no"])
                if index in found[slot]:
                    raise ValueError("Duplicate GEN interval")
                found[slot][index] = row
        buckets = []
        left = lo
        while left < hi:
            edge = grid_start(left)
            right = min(edge+STEP,hi)
            index = (edge-origin)//STEP
            reports={str(slot):point(key,found[slot].get(index),left,right) for slot in slots}
            buckets.append({"start":left,"end":right,"coordinate":left+(right-left)/2,
                            "reports":reports,"value":combine(key,reports)})
            left = right
        if monotonic()-started > 8:
            raise TimeoutError("GEN history budget")
        return {"state":"available" if any(b["value"]["state"]=="recorded" for b in buckets) else "unavailable",
                "method":"gen_interval_last_v2","source_policy":"sum_counters" if key in COUNTERS else "master_only","max_counter_skew_seconds":MAX_COUNTER_SKEW_SECONDS,"key":key,"unit":unit,"bucket_seconds":300,
                "report_only":True,"aggregation_verified":False,"sign_verified":False,
                "devices":[{"slot":slot,"device_key":by_slot[slot]["device_key"]} for slot in slots],
                "buckets":buckets,"source_cutoff_utc":now,
                "performance":{"select_calls":calls,"elapsed_ms":round((monotonic()-started)*1000,2)}}
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def archive_frame(rows, devices, at, mode):
    """Exact or bounded-prior original field reports for the shared cursor."""
    if mode not in ("exact","prior"):
        raise ValueError("Invalid GEN archive frame mode")
    lower=at if mode=="exact" else at-timedelta(seconds=90)
    registered={d["slot_no"]:d for d in devices if d.get("kind")=="inverter"
                and d.get("member_verified")==1 and d.get("transport_verified")==1
                and d.get("slot_no") in (1,2)
                and d.get("device_key")==f'deye_inverter_{d["slot_no"]}'}
    keys={f:key for key,(f,_,_) in FIELDS.items()}
    if not registered:
        return {}
    # Resolve field IDs once. Seek the latest original row by numeric
    # primary-key prefix, then apply exactly the same evidence predicate.
    # No filtering by quality before the seek and no older-row fallback.
    catalog=rows("SELECT id,field_key FROM rakurs_modbus_fields WHERE field_key IN ("+
                 ",".join(["%s"]*len(keys))+")",tuple(keys))
    lookup={}
    for row in catalog:
        if row["field_key"] not in keys or row["field_key"] in lookup:
            raise ValueError("Ambiguous GEN archive catalog")
        lookup[row["field_key"]]=row["id"]
    if not lookup:
        return {}
    branch=("(SELECT x.device_id,x.field_id,x.observed_at_utc,x.value_decimal,x.quality,x.ingest_source "
            "FROM rakurs_modbus_field_samples x FORCE INDEX (PRIMARY) "
            "WHERE x.device_id=%s AND x.field_id=%s AND x.observed_at_utc BETWEEN %s AND %s "
            "ORDER BY x.observed_at_utc DESC LIMIT 1)")
    sql=("SELECT /*+ MAX_EXECUTION_TIME(1500) */ m.device_id,m.field_id,k.field_key,k.unit,"
         "m.observed_at_utc,m.value_decimal,m.quality,m.ingest_source,"
         "EXISTS (SELECT 1 FROM rakurs_decoder_bindings z "
         "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=z.device_id AND e.field_id=z.field_id "
         "AND (e.mapping_revision=z.mapping_revision OR COALESCE(JSON_CONTAINS(z.identity_variants_json,JSON_OBJECT('base_revision',z.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
         "AND e.signal_id <=> z.signal_id "
         "AND e.observed_at_utc=m.observed_at_utc "
         "STRAIGHT_JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
         "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
         "AND f.status='ok' AND f.function_code IN (3,4) "
         "STRAIGHT_JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
         "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
         "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
         "WHERE z.device_id=m.device_id AND z.field_id=m.field_id AND z.enabled=1 "
         "AND z.serial_number=%s) AS evidence_verified "
         "FROM ("+" UNION ALL ".join(branch for _ in lookup)+") m "
         "STRAIGHT_JOIN rakurs_modbus_fields k ON k.id=m.field_id")
    output={}
    for slot,d in sorted(registered.items()):
        seen=set()
        params=(d["serial_number"],)+tuple(v for field_id in lookup.values() for v in (d["id"],field_id,lower,at))
        for row in rows(sql,params):
            if row["device_id"]!=d["id"] or row["field_key"] not in keys:
                raise ValueError("GEN archive row outside registered device/catalog")
            key=keys[row["field_key"]]
            if key in seen:
                raise ValueError("Duplicate GEN archive field")
            seen.add(key)
            accepted=point(key,row,lower,at+timedelta(microseconds=1))
            if accepted["state"]!="recorded":
                continue
            stamp=accepted["sample_at_utc"]
            output.setdefault(slot,{})[key]={"signal_key":key,"value_decimal":accepted["value_decimal"],
                "unit":FIELDS[key][2],"observed_at_utc":stamp,"quality":"good",
                "ingest_source":"rakurs_verified_decoder","archive_evidence_state":"recorded",
                "register_verified":True,"report_only":True,"sign_verified":False,
                "cursor_lag_us":(at-stamp)//timedelta(microseconds=1)}
    return output
