#!/usr/bin/env python3
"""V76 local Flask API profile. No HTTP listener, login, polling or deployment.
Run as the service account against the deployed V75 application.
Only fixed GET scenarios; exclude forecast refresh and administrative writes.
Outputs timings, byte counts and opaque SQL shape fingerprints, not payloads.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from statistics import median
from time import perf_counter, sleep, time
from unittest.mock import patch
from zoneinfo import ZoneInfo


def scenarios(day, device, start, end):
    date = day.date().isoformat()
    month = date[:7]
    period = {"date": date, "period": "day"}
    span = {"start": start, "end": end}
    selected = {"device": device}
    cases = [
        ("catalog", "catalog", {}),
        ("status", "status", {}),
        ("signals", "signals", {}),
        ("devices", "devices", {}),
        ("batches", "batches", {}),
        ("config", "config", {}),
        ("latest", "latest", {"keys": "pv_power,load_power,battery_soc,grid_power"}),
        ("history_24h", "history", {"key": "pv_power", "hours": 24, "anchor": "latest"}),
        ("history_day", "history/range", {**span, "key": "pv_power", "resolution": "auto"}),
        ("events", "events", {"limit": 50}),
        ("alerts", "alerts", {}),
        ("alert_rules", "alerts/timeline-rules", {}),
        ("parallel", "parallel", {}),
        ("snapshot", "parallel/snapshot", {}),
        ("frame", "parallel/frame", {"at": start}),
        ("comparison", "parallel/comparison", span),
        ("inverter_analytics", "parallel/inverter-analytics", {"date": date}),
        ("anomalies", "parallel/anomalies", period),
        ("health", "parallel/health", {}),
        ("load_profile", "load/profile", {"day": date}),
        ("grid_day", "grid/day", {"day": date}),
        ("bms_cells", "bms/cells", {}),
        ("bms_day", "bms/history", span),
        ("modbus_fields", "modbus-fields", {}),
        ("energy_day", "energy", {"period": "day"}),
        ("energy_profile", "energy/profile", period),
        ("energy_month", "energy/profile", {**period, "period": "month"}),
        ("energy_balance", "energy/balance", period),
        ("hourly_balance", "energy/hourly", {"day": date, "compare": 1}),
        ("heatmap", "energy/heatmap", {"month": month, "metric": "pv", "format": "compact-v1"}),
        ("battery_analytics", "battery/analytics", period),
        ("night_plan_zero_pv", "battery/night-plan", {**period, "capacity_kwh": 40,
            "initial_soc": 60, "reserve_soc": 20, "grid_charge_kw": 0, "charge_hours": 0, "pv_mode": "zero"}),
        ("solar_calendar", "solar/calendar", {"month": month}),
        ("weather_status", "weather/status", {}),
        ("weather_history", "weather/history", period),
        ("weather_solar", "weather/solar", period),
        ("pv_profile", "weather/pv-profile", {}),
        ("pv_comparison", "weather/pv-comparison", period),
        ("forecast_accuracy", "weather/pv-forecast/accuracy", period),
    ]
    for suffix, args in (("latest", {}), ("events", {}), ("history", {"key": "pv_power", "hours": 24}),
                         ("modbus-fields", {}), ("polls", {"limit": 20}),
                         ("raw", {"limit": 100}), ("bits", {"limit": 100}), ("frames", {"limit": 20})):
        cases.append(("device_" + suffix.replace("-", "_"), "parallel/" + suffix, {**selected, **args}))
    return cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--date", required=True)
    p.add_argument("--repetitions", type=int, default=3, choices=range(2, 6))
    args = p.parse_args()
    day = datetime.strptime(args.date, "%Y-%m-%d")
    if not 2025 <= day.year or day.date() >= datetime.now(ZoneInfo("Europe/Kyiv")).date():
        p.error("Use a completed Kyiv archive date since 2025")
    if os.environ.get("RAKURS_DB_USER") != "rakurs_web" or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS") != "1":
        p.error("Dedicated web account and mandatory TLS required")
    from standalone import app as m
    from standalone import mfa
    from flask import g
    original_open, original_read = m.open_db, m._read_query
    setup_ms = []
    trace = []

    def guarded_open():
        db = original_open()
        began = perf_counter()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SET SESSION max_execution_time=5000")
                cur.execute("SELECT @@session.transaction_read_only AS ro, CURRENT_USER() AS account")
                row = cur.fetchone()
                if int(row["ro"]) != 1 or row["account"].split("@", 1)[0] != "rakurs_web":
                    raise RuntimeError("Read-only account guard failed")
                cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                if not cur.fetchone()["Value"]:
                    raise RuntimeError("TLS guard failed")
            setup_ms.append((perf_counter()-began)*1000)
            return db
        except BaseException:
            db.close()
            raise

    def traced_read(sql, params, single=False):
        # Exact parameters are used only for in-memory duplicate detection.
        # Neither parameter values nor SQL text are emitted.
        shape = sha256(" ".join(sql.split()).encode()).hexdigest()[:16]
        identity = (shape, repr(params))
        started = perf_counter()
        try:
            return original_read(sql, params, single)
        finally:
            trace.append((identity, (perf_counter()-started)*1000))

    def timing(header, name):
        found = re.search(r"(?:^|,\s*)" + re.escape(name) + r";dur=([0-9.]+)", header)
        return float(found[1]) if found else None

    with patch.object(m, "open_db", guarded_open), patch.object(m, "_read_query", traced_read):
        with m.app.app_context():
            users = m.rows("SELECT id,session_version,role FROM rakurs_users WHERE is_active=1 ORDER BY id LIMIT 100")
            account = next((u for u in users if u["role"] != "admin"), None)
            if account is None and not mfa.required():
                account = next(iter(users), None)
            if account is None:
                raise SystemExit("STOP: no eligible account without MFA bypass")
            devices = m.parallel_registered_devices()
            if [int(d["slot_no"]) for d in devices] != [1, 2]:
                raise SystemExit("STOP: expected both registered slots")
            buckets = m.profile_bounds(day, "day")
        start, end = [t.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
                      for t in (buckets[0][0], buckets[-1][1])]
        cases = scenarios(day, devices[0]["device_key"], start, end)
        client = m.app.test_client()
        with client.session_transaction(base_url="https://localhost") as session:
            session["uid"] = account["id"]
            session["ver"] = account["session_version"]
            session["at"] = int(time())
        results = {name: [] for name, _, _ in cases}
        failures = []
        for repeat in range(args.repetitions):
            for name, route, query in (cases if repeat % 2 == 0 else cases[::-1]):
                trace.clear()
                setup_ms.clear()
                began = perf_counter()
                response = client.get("/api/v1/" + route, query_string=query, base_url="https://localhost")
                elapsed = (perf_counter()-began)*1000
                header = response.headers.get("Server-Timing", "")
                if response.status_code != 200 or not response.is_json or timing(header, "app") is None:
                    failures.append({"case": name, "http": response.status_code, "timing_present": bool(header)})
                    print(json.dumps({"failure": failures[-1]}), flush=True)
                    if response.status_code in (401, 403):
                        raise SystemExit("STOP: authentication/authorization failed")
                    continue
                identities = Counter(identity for identity, _ in trace)
                duplicate_shapes = Counter()
                for (shape, _), count in identities.items():
                    if count > 1:
                        duplicate_shapes[shape] += count-1
                row = {"total_ms": round(elapsed, 3), "app_ms": timing(header, "app"),
                       "dbconnect_ms_including_guard": timing(header, "dbconnect"),
                       "guard_ms": round(sum(setup_ms), 3), "dbread_ms": timing(header, "dbread"),
                       "reads": len(trace), "duplicate_reads": sum(duplicate_shapes.values()),
                       "duplicate_shapes": dict(duplicate_shapes), "bytes": len(response.get_data()),
                       "server_timing": header}
                results[name].append(row)
                print(json.dumps({"case": name, "repeat": repeat+1, **row}), flush=True)
                sleep(.05)
        summaries = []
        for name, samples in results.items():
            if not samples:
                continue
            metrics = ("total_ms", "app_ms", "dbconnect_ms_including_guard", "guard_ms", "dbread_ms", "reads", "duplicate_reads", "bytes")
            summaries.append({"case": name, "successful_repetitions": len(samples),
                **{key: round(median(s[key] for s in samples), 3) for key in metrics}})
        summaries.sort(key=lambda s: s["app_ms"], reverse=True)
        print(json.dumps({"summary": summaries, "scenarios": len(cases), "failures": failures,
                          "scope": "local Flask test client; no browser, Nginx, Gunicorn or network latency to HTTP client"}), flush=True)
        if failures:
            raise SystemExit("RAKURS_V76_API_PROFILE=INCOMPLETE")
    print("RAKURS_V76_API_PROFILE=PASS")


if __name__ == "__main__":
    main()
