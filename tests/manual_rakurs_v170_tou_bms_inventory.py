"""One bounded read-only TOU and battery settings inventory; no inferred settings."""
from datetime import datetime, timedelta, timezone
from time import perf_counter
import json

# Exact identifiers from deploy/rakurs/modbus_full_catalog.json, not a
# commissioned mapping. Raw words are deliberately not interpreted.
FIELDS = {f"p3_{i:04d}" for i in (
    *range(65, 96), 17, 21, 27, 28, 29, *range(33, 39),
    *range(41, 49), *range(113, 126), 154, 157)}
ADDRESSES = sorted({*range(146, 178), 98, 102, 108, 109, 111,
                    *range(115, 121), *range(123, 131),
                    *range(210, 224), 587})
# Bounded exact index probes; do not skip newer bad records to manufacture freshness.
# FC3 raw candidates are not decoded proof. Retain all observed metadata.
LOOKBACK_DAYS = 14
BATCH_SIZE = 8
# Independent constant-key range lookups avoid the lateral join optimizer
# entirely. The outer UNION only processes at most BATCH_SIZE candidate rows.
POINT_SQL = """
(SELECT r.frame_id,r.poll_id,r.observed_at_utc,r.register_address,
        r.raw_uint16,r.quality,r.ingest_source
 FROM rakurs_modbus_register_samples r FORCE INDEX (ix_raw_register_device_time)
 WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s
   AND r.observed_at_utc >= %s AND r.observed_at_utc <= %s
 ORDER BY r.observed_at_utc DESC LIMIT 1)
"""

def raw_query(batch, device_id, start, end):
    if not 1 <= len(batch) <= BATCH_SIZE:
        raise ValueError("Invalid raw batch")
    sql = ("SELECT /*+ MAX_EXECUTION_TIME(2000) */ * FROM (" +
           " UNION ALL ".join([POINT_SQL] * len(batch)) +
           ") AS candidates ORDER BY register_address")
    args = tuple(v for address in batch for v in (device_id, address, start, end))
    return sql, args

def raw_batches(web, device_id, start, end):
    for pos in range(0, len(ADDRESSES), BATCH_SIZE):
        batch = ADDRESSES[pos:pos+BATCH_SIZE]
        began = perf_counter()
        try:
            sql, args = raw_query(batch, device_id, start, end)
            result = web.rows(sql, args)
        except Exception as exc:
            emit("RAW_BATCH_FAILED", {"device_id": device_id, "addresses": batch,
                                      "error": type(exc).__name__, "detail": str(exc)})
            raise
        emit("RAW_BATCH", {"device_id": device_id, "addresses": batch,
                           "returned": len(result), "elapsed_ms": round((perf_counter()-began)*1000, 2)})
        yield from result


def emit(name, value):
    print(name, json.dumps(value, ensure_ascii=False, default=str), flush=True)

def main():
    from standalone import app as web
    end = datetime.now(timezone.utc).replace(tzinfo=None)
    start = end - timedelta(days=LOOKBACK_DAYS)
    emit("RAW_SEARCH_SCOPE", {"from_utc": start.isoformat()+"Z", "to_utc": end.isoformat()+"Z",
                              "function_code": 3, "batch_size": BATCH_SIZE,
                              "raw_candidates_only": True})
    with web.app.app_context():
        devices = web.parallel_registered_devices()
        if {d["slot_no"] for d in devices} != {1, 2} or len(devices) != 2:
            raise RuntimeError("Expected two registered slots")
        for device in devices:
            slot = device["slot_no"]
            if (device["device_key"] != f"deye_inverter_{slot}"
                    or device["model"] != "SUN-20K-SG05LP3-EU-SM2"
                    or device["kind"] != "inverter"
                    or device["member_verified"] != 1 or device["transport_verified"] != 1):
                raise RuntimeError("Unverified device registration")
            began = perf_counter()
            catalog = [r for r in web.latest_modbus_fields(device["id"])
                       if r["field_key"] in FIELDS]
            web.modbus_coverage(catalog)
            keys = {r["field_key"] for r in catalog}
            emit("DECODED_INVENTORY", {"slot": slot, "catalog_fields": len(catalog),
                                      "elapsed_ms": round((perf_counter()-began)*1000, 2)})
            for row in catalog:
                emit("FIELD", {"slot": slot, **row})
            raw = []
            for row in raw_batches(web, device["id"], start, end):
                raw.append(row)
                emit("RAW_UNINTERPRETED_FC3", {"slot": slot, **row})
            emit("TOU_BMS_INVENTORY", {
                "slot": slot, "elapsed_ms": round((perf_counter()-began)*1000, 2),
                "catalog_fields": len(catalog), "missing_catalog_keys": sorted(FIELDS-keys),
                "active": sum(bool(r["binding_active"]) for r in catalog),
                "verified": sum(bool(r["physical_verified"]) for r in catalog),
                "fresh": sum(r["coverage_state"]=="fresh" for r in catalog),
                "raw_addresses": len(raw),
                "missing_raw_addresses": sorted(set(ADDRESSES)-{r["register_address"] for r in raw}),
                "schedule_verified": False, "physical_limits_verified": False,
            })
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nTOU_BMS_INVENTORY_COMPLETE=PASS")

if __name__ == "__main__":
    main()
