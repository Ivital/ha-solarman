"""One bounded read-only TOU and battery settings inventory; no inferred settings."""
from datetime import datetime, timezone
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
SQL = """
SELECT latest.frame_id,latest.poll_id,latest.observed_at_utc,
       latest.register_address,latest.raw_uint16,latest.quality,latest.ingest_source
FROM JSON_TABLE(%s,'$[*]' COLUMNS (address INT PATH '$')) AS cat
JOIN LATERAL (
    SELECT r.frame_id,r.poll_id,r.observed_at_utc,r.register_address,
           r.raw_uint16,r.quality,r.ingest_source
    FROM rakurs_modbus_register_samples r
    WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=cat.address
      AND r.quality='good' AND r.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')
    ORDER BY r.observed_at_utc DESC,r.poll_id DESC,r.frame_id DESC LIMIT 1
) AS latest ON TRUE
ORDER BY latest.register_address
"""

def emit(name, value):
    print(name, json.dumps(value, ensure_ascii=False, default=str), flush=True)

def main():
    from standalone import app as web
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
            raw = web.rows(SQL, (json.dumps(ADDRESSES), device["id"]))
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
            for row in catalog:
                emit("FIELD", {"slot": slot, **row})
            for row in raw:
                emit("RAW_UNINTERPRETED_FC3", {"slot": slot, **row})
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nTOU_BMS_INVENTORY_COMPLETE=PASS")

if __name__ == "__main__":
    main()
