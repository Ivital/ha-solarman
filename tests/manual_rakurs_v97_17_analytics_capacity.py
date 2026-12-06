"""Bounded read-only audit of daily analytical inputs, not an endpoint benchmark.

Use the previous complete Kyiv calendar day and the current partial day.
Count every source/quality separately; do not remove historical data or infer
physical validity from a source label.
"""
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

from standalone import app as web


def emit(label, value):
    print(label, json.dumps(value, default=str, ensure_ascii=False), flush=True)


def main():
    started = monotonic()
    db = web.open_db()
    times = []
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

        def read(sql, args=()):
            assert sql.startswith("SELECT ")
            t = monotonic()
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME(2500) */ " + sql[7:], args)
                result = list(cur.fetchall())
            times.append((monotonic()-t)*1000)
            return result

        now = read("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        zone = ZoneInfo("Europe/Kyiv")
        today = now.replace(tzinfo=timezone.utc).astimezone(zone).date()

        def boundary(day):
            return datetime.combine(day, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)

        inverter = set(web.INVERTER_ANALYTICS_KEYS)
        anomaly = set(web.ANOMALY_SAMPLE_KEYS)
        counters = set(web.ENERGY_COUNTERS)
        load = set(web.LOAD_KEYS)
        grid = {r[0] for r in web.GRID_ANALYSIS_SIGNALS}
        battery = set(web.BATTERY_COUNTERS) | {"battery_soc", "battery_power", "battery_current", "battery_voltage"}
        groups = {"inverter": inverter, "anomaly": anomaly, "counters": counters,
                  "load": load, "grid": grid, "battery": battery}
        keys = sorted(set().union(*groups.values()))
        emit("ANALYTICS_CONTRACT", {"limit": web.INVERTER_ANALYTICS_LIMIT,
                                   "signal_groups": {k:sorted(v) for k,v in groups.items()}})
        for day in (today-timedelta(days=1), today):
            start = boundary(day)
            end = min(boundary(day+timedelta(days=1)), now)
            if end<=start:
                continue
            emit("WINDOW", {"day":day, "start":start, "end":end,
                            "complete":end==boundary(day+timedelta(days=1))})
            all_rows = []
            for did in (1,2):
                data = read(
                    "SELECT s.signal_key,m.quality,m.ingest_source,COUNT(*) AS n,"
                    "COUNT(m.value_decimal) AS numeric_n,MIN(m.observed_at_utc) AS first_at,"
                    "MAX(m.observed_at_utc) AS last_at,MIN(m.value_decimal) AS minimum,"
                    "MAX(m.value_decimal) AS maximum "
                    "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
                    "ON m.device_id=%s AND m.signal_id=s.id "
                    "AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
                    "WHERE s.signal_key IN ("+",".join(["%s"]*len(keys))+") "
                    "GROUP BY s.signal_key,m.quality,m.ingest_source",
                    (did,start,end,*keys))
                for row in data:
                    row["device_id"]=did
                    emit("INPUT", row)
                all_rows.extend(data)
            for group, selected in groups.items():
                data=[r for r in all_rows if r["signal_key"] in selected]
                counts=Counter()
                sources=Counter()
                quality=Counter()
                for r in data:
                    counts[r["device_id"]]+=r["n"]
                    sources[str(r["ingest_source"])]+=r["n"]
                    quality[str(r["quality"])]+=r["n"]
                n=sum(counts.values())
                result={"group":group,"samples":n,"per_device":counts,"sources":sources,
                        "quality":quality,"null_values":sum(r["n"]-r["numeric_n"] for r in data),
                        "non_good":sum(r["n"] for r in data if r["quality"]!="good")}
                if group in ("inverter","anomaly"):
                    result.update(limit=web.INVERTER_ANALYTICS_LIMIT,
                                  exceeds_limit=n>web.INVERTER_ANALYTICS_LIMIT)
                emit("GROUP_SUMMARY", result)
            # Cell telemetry is a different source contract; never equate
            # absence of commissioned module bindings with historic absence.
            for did in (1,2):
                data=read(
                    "SELECT m.quality,m.ingest_source,COUNT(*) AS n,"
                    "COUNT(DISTINCT s.id) AS signals "
                    "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
                    "ON m.device_id=%s AND m.signal_id=s.id "
                    "AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
                    "WHERE REGEXP_LIKE(s.signal_key,%s,'c') "
                    "GROUP BY m.quality,m.ingest_source",
                    (did,start,end,web.CELL_FRAME_PATTERN))
                emit("CELL_HISTORY_SOURCE", {"device_id":did,"rows":data})
        emit("PERFORMANCE", {"selects":len(times),"max_sql_ms":round(max(times),3),
                             "elapsed_seconds":round(monotonic()-started,3)})
        print("V97_17_ANALYTICS_INPUT_AUDIT=COMPLETE",flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()


if __name__=="__main__":
    main()
