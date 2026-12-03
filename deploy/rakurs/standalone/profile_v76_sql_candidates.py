#!/usr/bin/env python3
"""Compare V76 SQL candidates with installed V75. Never deploy or write data.
Run against the installed app with a dedicated read-only TLS account.
Only timing, row counts and parity are printed; no sample values or SQL.
"""
import argparse
from datetime import datetime
import json
import os
from statistics import median
from time import perf_counter
from zoneinfo import ZoneInfo


def calendar_batch(m, requests, buckets):
    """Scan device/signal ranges once; assign exact calendar boundaries later."""
    if not buckets or not requests:
        return []
    if len(requests) > 2 or len({d for d, _ in requests}) != len(requests):
        raise ValueError("Expected distinct registered slots")
    if any(lo >= hi for lo, hi, *_ in buckets) or any(
        a[1] != b[0] for a, b in zip(buckets, buckets[1:])
    ):
        raise ValueError("Expected contiguous calendar windows")
    bounds = " UNION ALL ".join(
        "SELECT %s AS bucket,CAST(%s AS DATETIME(6)) AS lo,CAST(%s AS DATETIME(6)) AS hi"
        for _ in buckets
    )
    params = [x for i, (lo, hi, *_) in enumerate(buckets) for x in (i, lo, hi)]
    parts = []
    for device_id, keys in requests:
        keys = tuple(dict.fromkeys(keys))
        if not keys:
            continue
        marks = ",".join(["%s"] * len(keys))
        parts.append(
            "SELECT m.device_id,s.id AS sid,s.signal_key,s.unit,m.observed_at_utc AS t,"
            "m.value_decimal AS v FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m "
            "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc BETWEEN %s AND %s "
            "WHERE s.signal_key IN (" + marks + ")"
        )
        params.extend((device_id, buckets[0][0], buckets[-1][1], *keys))
    if not parts:
        return []
    return m.rows(
        "WITH bounds AS (" + bounds + "), raw AS (" + " UNION ALL ".join(parts) + "), "
        "ordered AS (SELECT raw.*,LAG(v) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev,"
        "LAG(t) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev_at FROM raw) "
        "SELECT device_id,b.bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,"
        "MIN(t) AS first_at,MAX(t) AS last_at,MIN(v) AS opening,MAX(v) AS closing,"
        "SUM(CASE WHEN prev_at>=b.lo AND prev>v THEN 1 ELSE 0 END) AS decreases,"
        "MAX(CASE WHEN prev_at>=b.lo THEN TIMESTAMPDIFF(MICROSECOND,prev_at,t) END) AS max_gap_us "
        "FROM ordered STRAIGHT_JOIN bounds b ON t BETWEEN b.lo AND b.hi "
        "GROUP BY device_id,b.bucket,signal_key,unit", tuple(params)
    )


def legacy_calendar(m, requests, buckets):
    return [dict(row, device_id=d) for d, keys in requests
            for row in m.profile_counter_rows(d, keys, buckets)]


def signal_rows(m, candidate=False):
    predicate = ("(SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id LIMIT 1)=1"
                 if candidate else
                 "EXISTS (SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id)")
    return m.rows("SELECT DISTINCT s.signal_key,s.label_uk,s.unit "
                  "FROM rakurs_signals AS s WHERE " + predicate +
                  " ORDER BY s.label_uk,s.signal_key,s.unit LIMIT 500")


def modbus_rows(m, device, candidate=False, extended=False):
    fields = ("f.field_key,f.group_name,f.field_name,f.platform,f.unit,f.registers_json,f.derived,f.verified,"
              if extended else "f.field_key,f.group_name,f.field_name,f.unit,f.registers_json,")
    opening = ("SELECT " + fields + "m.value_decimal,m.value_text,m.quality,m.observed_at_utc "
               "FROM rakurs_modbus_fields AS f ")
    join = (
        "LEFT JOIN rakurs_modbus_field_samples AS m ON m.device_id=%s AND m.field_id=f.id "
        "AND m.observed_at_utc=(SELECT mx.observed_at_utc FROM rakurs_modbus_field_samples mx "
        "WHERE mx.device_id=%s AND mx.field_id=f.id ORDER BY mx.observed_at_utc DESC LIMIT 1) "
        if candidate else
        "LEFT JOIN (SELECT field_id,MAX(observed_at_utc) AS latest_at "
        "FROM rakurs_modbus_field_samples WHERE device_id=%s GROUP BY field_id) "
        "AS recent ON recent.field_id=f.id LEFT JOIN rakurs_modbus_field_samples AS m "
        "ON m.device_id=%s AND m.field_id=recent.field_id AND m.observed_at_utc=recent.latest_at "
    )
    return m.rows(opening + join + "ORDER BY f.id LIMIT 700", (device, device))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--months", nargs="+", required=True)
    parser.add_argument("--pairs", type=int, default=6, choices=range(4, 9))
    args = parser.parse_args()
    months = [datetime.strptime(s, "%Y-%m") for s in args.months]
    current = datetime.now(ZoneInfo("Europe/Kyiv")).date().replace(day=1)
    if not 1 <= len(months) <= 3 or len(set(months)) != len(months) or any(d.date() >= current for d in months):
        parser.error("Select 1–3 distinct completed months")
    if os.environ.get("RAKURS_DB_USER") != "rakurs_web" or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS") != "1":
        parser.error("Dedicated web account and mandatory TLS required")
    from standalone import app as m
    from flask import g

    def normalized(rows):
        # Preserve multiplicity, NULL, Decimal and exact microsecond timestamps.
        return sorted(rows, key=lambda r: json.dumps(m.serialize(r), sort_keys=True))

    def benchmark(name, reference, candidate, ordered=False):
        funcs = {"v75": reference, "candidate": candidate}
        compare = (lambda v: v) if ordered else normalized
        first = {label: compare(fn()) for label, fn in funcs.items()}
        if first["v75"] != first["candidate"]:
            raise SystemExit("STOP: parity mismatch " + name)
        stats = {label: [] for label in funcs}
        counts = {label: [] for label in funcs}
        for i in range(args.pairs):
            values = {}
            for label in (("v75", "candidate") if i % 2 == 0 else ("candidate", "v75")):
                reads = g.get("db_read_count", 0)
                start = perf_counter()
                result = funcs[label]()
                stats[label].append((perf_counter()-start)*1000)
                counts[label].append(g.get("db_read_count", 0)-reads)
                values[label] = compare(result)
            if values["v75"] != values["candidate"] or values["v75"] != first["v75"]:
                raise SystemExit("STOP: parity or snapshot mismatch " + name)
        med = {k: round(median(v), 3) for k, v in stats.items()}
        print(json.dumps({"benchmark": name, "parity": True, "rows": len(first["v75"]),
                          "median_ms": med, "reads": counts, "trials_ms": stats,
                          "reduction_pct": round(100*(1-med["candidate"]/med["v75"]), 2)
                          if med["v75"] else None}), flush=True)

    def snapshot():
        db = m.conn()
        with db.cursor() as cur:
            cur.execute("SET SESSION max_execution_time=10000")
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT CURRENT_USER() AS account")
            if cur.fetchone()["account"].split("@", 1)[0] != "rakurs_web":
                raise SystemExit("STOP: incorrect account")
            cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
            if not cur.fetchone()["Value"]:
                raise SystemExit("STOP: TLS not negotiated")
        return db

    with m.app.test_request_context():
        db = snapshot()
        try:
            devices = m.parallel_registered_devices()
            if [int(d["slot_no"]) for d in devices] != [1, 2]:
                raise SystemExit("STOP: expected both registered slots")
            benchmark("signals", lambda: signal_rows(m), lambda: signal_rows(m, True), ordered=True)
            for slot, device in [(int(d["slot_no"]), d["id"]) for d in devices] + [(0, -1)]:
                for extended in (False, True):
                    benchmark(f"modbus_slot_{slot}_extended_{int(extended)}",
                              lambda: modbus_rows(m, device, False, extended),
                              lambda: modbus_rows(m, device, True, extended), ordered=True)
        finally:
            db.rollback()
    for month in months:
        with m.app.test_request_context():
            db = snapshot()
            try:
                devices = m.parallel_registered_devices()
                if [int(d["slot_no"]) for d in devices] != [1, 2]:
                    raise SystemExit("STOP: expected both registered slots")
                requests = [(devices[0]["id"], m.ENERGY_COUNTERS),
                            (devices[1]["id"], ("pv_energy_total",))]
                bounds = m.profile_bounds(month, "month")
                label = month.strftime("%Y-%m")
                benchmark("calendar_month_" + label,
                          lambda: legacy_calendar(m, requests, bounds),
                          lambda: calendar_batch(m, requests, bounds))
                # Compare existing heatmap predecessor query with the
                # earlier bucket-window algorithm; choose by measurement.
                hourly = m.heatmap_month_bounds(label)
                pv = [(d["id"], ("pv_energy_total",)) for d in devices]
                benchmark("heatmap_pv_" + label,
                          lambda: m.heatmap_range_rows(pv, hourly),
                          lambda: m.hourly_counter_batch_rows(pv, hourly))
            finally:
                db.rollback()
    print("RAKURS_V76_SQL_CANDIDATES=PASS")


if __name__ == "__main__":
    main()
