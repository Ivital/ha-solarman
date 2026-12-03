#!/usr/bin/env python3
"""V75 paired read-only production archive benchmark (not a deployment).
Run as rakurs with the same TLS/database settings as the deployed web app.
One consistent read-only transaction per completed day. No device I/O.
"""
import argparse
import json
import os
from datetime import datetime
from statistics import median
from time import perf_counter
from zoneinfo import ZoneInfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dates", nargs="+", required=True)
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("Europe/Kyiv")).date()
    days = [datetime.strptime(s, "%Y-%m-%d") for s in args.dates]
    if not 1 <= len(days) <= 5 or len(set(days)) != len(days) or any(d.date() >= today for d in days):
        parser.error("Choose 1–5 distinct completed Kyiv calendar days")
    if not 4 <= args.pairs <= 10:
        parser.error("Choose 4–10 paired repetitions")
    if os.environ.get("RAKURS_DB_USER") != "rakurs_web" or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS") != "1":
        parser.error("Dedicated web account and required TLS only")
    from flask import g
    from standalone import app as m

    def measure(loader):
        before_ms = g.get("db_read_ms", 0.0)
        before_n = g.get("db_read_count", 0)
        start = perf_counter()
        result = loader()
        total = (perf_counter() - start) * 1000
        db_ms = g.get("db_read_ms", 0.0) - before_ms
        return result, {"total_ms": total, "db_roundtrip_ms": db_ms,
                        "python_ms": max(0, total - db_ms),
                        "reads": g.get("db_read_count", 0) - before_n}

    def candidate(devices, keys, lo, hi):
        ids = tuple(d["id"] for d in devices)
        keys = tuple(keys)
        assert len(ids) == len(set(ids)) == 2 and keys
        query = ("SELECT m.device_id,s.signal_key,s.unit,m.observed_at_utc AS t,m.value_decimal AS v "
                 "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.signal_id=s.id "
                 "WHERE m.device_id IN (" + ",".join(["%s"] * len(ids)) + ") "
                 "AND s.signal_key IN (" + ",".join(["%s"] * len(keys)) + ") "
                 "AND m.observed_at_utc>=%s AND m.observed_at_utc<%s LIMIT %s")
        result = m.rows(query, ids + keys + (lo, hi, m.INVERTER_ANALYTICS_LIMIT + 1))
        if len(result) <= m.INVERTER_ANALYTICS_LIMIT:
            result.sort(key=lambda r: r["t"])
        return result

    def canonical(samples):
        if len(samples) > m.INVERTER_ANALYTICS_LIMIT:
            return None
        return sorted(samples, key=lambda r: (r["t"], r["device_id"], r["signal_key"], r["unit"], str(r["v"])))

    def benchmark(name, variants, validate):
        labels = list(variants)
        warm = {label: variants[label]() for label in labels}
        validate(warm)
        stats = {label: [] for label in labels}
        for i in range(args.pairs):
            # Rotate the start and reverse alternate blocks; all variants see
            # the same completed archive and a warmed connection.
            j = i % len(labels)
            order = labels[j:] + labels[:j]
            if (i // len(labels)) % 2:
                order = order[::-1]
            values = {}
            for label in order:
                values[label], sample = measure(variants[label])
                stats[label].append(sample)
            validate(values)
        print(json.dumps({"benchmark": name, "parity": True,
                          "repetitions": args.pairs,
                          "samples": stats,
                          "medians": {label: {k: round(median(s[k] for s in samples), 3)
                                               for k in samples[0]}
                                      for label, samples in stats.items()}}), flush=True)
        return warm

    for day in days:
        with m.app.test_request_context():
            db = m.conn()
            try:
                with db.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                    cur.execute("SELECT CURRENT_USER() AS account")
                    assert cur.fetchone()["account"].split("@", 1)[0] == "rakurs_web"
                    cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                    assert cur.fetchone()["Value"], "TLS not negotiated"
                devices = m.parallel_registered_devices()
                assert [int(d["slot_no"]) for d in devices] == [1, 2], "Expected both Deye slots"
                buckets = m.profile_bounds(day, "day")
                lo, hi = buckets[0][0], buckets[-1][1]
                print(json.dumps({"date": day.date().isoformat(), "hours": len(buckets),
                                  "connection_ms": round(g.get("db_connect_ms", 0), 3)}), flush=True)

                def counters(legacy):
                    return m.anomaly_counter_inputs(day, buckets, devices, today, legacy=legacy)

                def validate_counters(values):
                    assert values["legacy"] == values["v74"], "Counter/baseline mismatch"

                inputs = benchmark("anomaly_counter_inputs", {"legacy": lambda: counters(True),
                                    "v74": lambda: counters(False)}, validate_counters)
                profile, history = inputs["v74"]

                for keys, name in ((m.ANOMALY_SAMPLE_KEYS, "anomaly_samples"),
                                   (m.INVERTER_ANALYTICS_KEYS, "inverter_samples")):
                    def validate_samples(values):
                        reference = canonical(values["legacy"])
                        for label, rows in values.items():
                            assert canonical(rows) == reference, (name, label, "sample parity")
                    results = benchmark(name, {
                        "legacy": lambda: m.analytics_sample_rows(devices, keys, lo, hi, legacy=True),
                        "v74": lambda: m.analytics_sample_rows(devices, keys, lo, hi),
                        "candidate": lambda: candidate(devices, keys, lo, hi)}, validate_samples)
                    normalized = {label: canonical(rows) for label, rows in results.items()}
                    sample_count = len(results["legacy"])
                    if normalized["legacy"] is not None:
                        if name == "anomaly_samples":
                            reports = {label: m.anomaly_report(profile, devices, rows, history)
                                       for label, rows in normalized.items()}
                        else:
                            reports = {label: m.inverter_analytics_report(rows, devices, lo, hi)
                                       for label, rows in normalized.items()}
                        assert all(report == reports["legacy"] for report in reports.values()), "Report mismatch"
                    print(json.dumps({"benchmark": name, "rows": sample_count,
                                      "state": "sample_limit" if normalized["legacy"] is None else
                                      "no_data" if not sample_count else "available",
                                      "report_parity": normalized["legacy"] is not None}), flush=True)
            finally:
                db.rollback()
    print("RAKURS_V75_READONLY_PROFILE=PASS")


if __name__ == "__main__":
    main()
