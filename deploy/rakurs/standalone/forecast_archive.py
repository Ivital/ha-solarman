"""Append-only archive of issued weather and PV forecasts.

The PV forecast cache (pv-forecast.json) keeps a bounded causal history of kW
only, and drops all of it when the PV configuration changes. MET weather was
never kept. This archive records every successful issue as it was published:

* pv_forecast  - NOAA GFS physical-topology kW and plane-of-array irradiance
                 per inverter and UTC hour, with issue time and model cycle;
* pv_weather   - the NOAA hourly global horizontal irradiance and temperature
                 that the same PV issue was computed from;
* met_weather  - MET Norway temperature, cloud cover, precipitation and wind.

Rows are never rewritten (INSERT OR IGNORE on the issue key). A configuration
change only gives new rows a new config_id; earlier issues stay readable.
Writes are best-effort: a failed archive write never fails a forecast refresh
or a page. Readers pick, for each hour, the latest issue made at least the
requested lead before the hour, so a past day shows what was known in advance.

No Modbus, no MySQL writes, no provider requests in this module.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import time

ARCHIVE = Path("/var/cache/rakurs-weather/forecast-archive.sqlite3")
SCHEMA_VERSION = 1
RETENTION_DAYS = 400
MAX_LEAD_SECONDS = 7 * 86400
MAX_ROWS_PER_ISSUE = 4000

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS pv_forecast("
    " issued_at REAL NOT NULL, slot INTEGER NOT NULL, start INTEGER NOT NULL,"
    " kw REAL, poa_wh_m2 REAL, model_cycle INTEGER, provider TEXT NOT NULL, config_id TEXT NOT NULL,"
    " source TEXT NOT NULL DEFAULT 'refresh',"
    " PRIMARY KEY(issued_at, slot, start)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS ix_pv_forecast_start ON pv_forecast(start, slot, issued_at)",
    "CREATE TABLE IF NOT EXISTS pv_weather("
    " issued_at REAL NOT NULL, start INTEGER NOT NULL, ghi_wh_m2 REAL, temperature_c REAL,"
    " model_cycle INTEGER, provider TEXT NOT NULL, PRIMARY KEY(issued_at, start)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS ix_pv_weather_start ON pv_weather(start, issued_at)",
    "CREATE TABLE IF NOT EXISTS met_weather("
    " issued_at REAL NOT NULL, start INTEGER NOT NULL, temperature_c REAL, cloud_pct REAL,"
    " precipitation_mm REAL, wind_ms REAL, gust_ms REAL, PRIMARY KEY(issued_at, start)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS ix_met_weather_start ON met_weather(start, issued_at)",
)


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")


def finite(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value) if low <= value <= high else None


def stamp_of(text):
    return int(datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp())


def config_id(config):
    """Short identity of the PV configuration; never the configuration itself."""
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]


def connect(path=None, write=False):
    path = Path(path or ARCHIVE)
    if write:
        if not path.parent.is_dir():
            raise FileNotFoundError("Archive directory missing")
        con = sqlite3.connect(str(path), timeout=5)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    else:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Archive is not a regular file")
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    con.execute("PRAGMA busy_timeout=5000")
    if write:
        con.execute("PRAGMA journal_mode=WAL")
        with con:
            for statement in SCHEMA:
                con.execute(statement)
            con.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            con.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES('created_at_utc',?)", (iso(time.time()),))
    return con


def prune(con, now):
    cutoff = now - RETENTION_DAYS * 86400
    with con:
        for table in ("pv_forecast", "pv_weather", "met_weather"):
            con.execute("DELETE FROM " + table + " WHERE start<?", (cutoff,))


def noaa_weather_rows(payload, issued_at):
    """Hourly GHI (Wh/m2, preceding-hour mean) and mean endpoint temperature."""
    from .pv_topology_forecast import provider_payload
    p = provider_payload(payload)["hourly"]
    temp = dict(zip(p["time"], p["temperature_2m"]))
    first = (int(issued_at) // 3600) * 3600
    out = []
    for i, end in enumerate(p["time"]):
        start = end - 3600
        if not first <= start < issued_at + MAX_LEAD_SECONDS:
            continue
        a = finite(temp.get(start), -90, 65)
        b = finite(temp.get(end), -90, 65)
        out.append((start, finite(p["shortwave_radiation"][i], 0, 2000),
                    (a + b) / 2 if a is not None and b is not None else None))
    return out


def record_pv(result, issued_at, model_cycle, config, payload=None, path=None, now=None):
    """Archive one successful PV issue. Returns the number of new PV rows."""
    issued = float(issued_at)
    provider = str(result.get("provider") or config.get("provider") or "unknown")[:40]
    cid = config_id(config)
    rows = []
    for array in result.get("arrays", []):
        slot = array.get("slot")
        if type(slot) is not int or slot not in (1, 2):
            continue
        for hour in array.get("hours", []):
            start = stamp_of(hour["start_utc"])
            if start % 3600 or not issued - 3600 < start < issued + MAX_LEAD_SECONDS:
                continue
            rows.append((issued, slot, start, finite(hour.get("kw"), 0, 1000), finite(hour.get("gti_w_m2"), 0, 2000),
                         model_cycle if type(model_cycle) is int else None, provider, cid))
    if len(rows) > MAX_ROWS_PER_ISSUE:
        raise ValueError("Too many forecast rows")
    weather = noaa_weather_rows(payload, issued) if payload is not None else []
    con = connect(path, write=True)
    try:
        with con:
            before = con.total_changes
            con.executemany("INSERT OR IGNORE INTO pv_forecast(issued_at,slot,start,kw,poa_wh_m2,model_cycle,provider,config_id)"
                            " VALUES(?,?,?,?,?,?,?,?)", rows)
            added = con.total_changes - before
            con.executemany("INSERT OR IGNORE INTO pv_weather(issued_at,start,ghi_wh_m2,temperature_c,model_cycle,provider)"
                            " VALUES(?,?,?,?,?,?)",
                            [(issued, s, g, t, model_cycle if type(model_cycle) is int else None, provider) for s, g, t in weather])
        prune(con, time.time() if now is None else now)
        return added
    finally:
        con.close()


def record_met(hours, issued_at, path=None, now=None):
    """Archive one fresh MET Norway payload as mapped by model_met."""
    issued = float(issued_at)
    rows = []
    for hour in hours:
        start = stamp_of(hour["start_utc"])
        if start % 3600 or not issued - 3600 < start < issued + MAX_LEAD_SECONDS:
            continue
        wind = finite(hour.get("wind_speed_10m"), 0, 400)
        gust = finite(hour.get("wind_gusts_10m"), 0, 500)
        rows.append((issued, start, finite(hour.get("temperature_2m"), -90, 65), finite(hour.get("cloud_cover"), 0, 100),
                     finite(hour.get("precipitation"), 0, 500),
                     wind / 3.6 if wind is not None else None, gust / 3.6 if gust is not None else None))
    if not rows:
        return 0
    con = connect(path, write=True)
    try:
        with con:
            before = con.total_changes
            con.executemany("INSERT OR IGNORE INTO met_weather(issued_at,start,temperature_c,cloud_pct,precipitation_mm,wind_ms,gust_ms)"
                            " VALUES(?,?,?,?,?,?,?)", rows)
            added = con.total_changes - before
        prune(con, time.time() if now is None else now)
        return added
    finally:
        con.close()


def import_cache_history(cached, config, path=None, now=None):
    """Copy the causal kW history already kept in pv-forecast.json (idempotent)."""
    if not isinstance(cached, dict) or not isinstance(cached.get("history"), list):
        return {"snapshots": 0, "rows": 0}
    provider = "NOAA GFS" if config.get("provider") == "noaa_gfs" else str(config.get("provider") or "unknown")[:40]
    cid = config_id(config)
    rows = []
    snapshots = 0
    for snapshot in cached["history"]:
        issued = snapshot.get("issued_at") if isinstance(snapshot, dict) else None
        if isinstance(issued, bool) or not isinstance(issued, (int, float)) or not math.isfinite(issued):
            continue
        cycle = snapshot.get("model_cycle")
        count = 0
        for row in snapshot.get("rows", []):
            if not isinstance(row, list) or len(row) != 3:
                continue
            slot, start, kw = row
            if type(slot) is not int or slot not in (1, 2) or type(start) is not int or start % 3600:
                continue
            value = finite(kw, 0, 1000)
            if value is None:
                continue
            rows.append((float(issued), slot, start, value, None, cycle if type(cycle) is int else None, provider, cid, "cache_import"))
            count += 1
        snapshots += 1 if count else 0
    con = connect(path, write=True)
    try:
        with con:
            before = con.total_changes
            con.executemany("INSERT OR IGNORE INTO pv_forecast(issued_at,slot,start,kw,poa_wh_m2,model_cycle,provider,config_id,source)"
                            " VALUES(?,?,?,?,?,?,?,?,?)", rows)
            added = con.total_changes - before
            con.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cache_imported_at_utc',?)", (iso(time.time()),))
        prune(con, time.time() if now is None else now)
        return {"snapshots": snapshots, "rows": added}
    finally:
        con.close()


def _latest(con, sql, params):
    out = {}
    for row in con.execute(sql, params):
        out.setdefault(row[0], row)
    return out


def day_forecasts(hours, now, min_lead_hours=3, path=None):
    """Per hour start (UTC seconds): the selected PV and weather issues.

    Completed hours use the latest issue made at least min_lead_hours before
    the hour starts. Hours not yet completed use the latest issue made before
    the hour starts (the forecast as it stands now).
    """
    if not hours:
        return {"state": "empty", "hours": {}}
    lead = int(min_lead_hours) * 3600
    try:
        con = connect(path)
    except FileNotFoundError:
        return {"state": "not_started", "hours": {}}
    try:
        lo, hi = min(hours), max(hours) + 3600
        meta = dict(con.execute("SELECT key,value FROM metadata"))
        first = con.execute("SELECT min(issued_at) FROM pv_forecast").fetchone()[0]
        first_met = con.execute("SELECT min(issued_at) FROM met_weather").fetchone()[0]
        pv = {}
        for slot in (1, 2):
            pv[slot] = {}
            for row in con.execute("SELECT start,issued_at,kw,poa_wh_m2,model_cycle,provider,config_id FROM pv_forecast"
                                   " WHERE slot=? AND start>=? AND start<? ORDER BY start,issued_at DESC", (slot, lo, hi)):
                start, issued = row[0], row[1]
                limit = start - lead if start + 3600 <= now else min(start, now)
                if issued <= limit and start not in pv[slot]:
                    pv[slot][start] = row
        weather = {}
        for row in con.execute("SELECT start,issued_at,ghi_wh_m2,temperature_c FROM pv_weather"
                               " WHERE start>=? AND start<? ORDER BY start,issued_at DESC", (lo, hi)):
            weather.setdefault((row[0], row[1]), row)
        met = {}
        for row in con.execute("SELECT start,issued_at,temperature_c,cloud_pct,precipitation_mm,wind_ms,gust_ms FROM met_weather"
                               " WHERE start>=? AND start<? ORDER BY start,issued_at DESC", (lo, hi)):
            start, issued = row[0], row[1]
            limit = start - lead if start + 3600 <= now else min(start, now)
            if issued <= limit and start not in met:
                met[start] = row
    finally:
        con.close()
    out = {}
    for start in hours:
        completed = start + 3600 <= now
        slots = {}
        issue = None
        for slot in (1, 2):
            row = pv[slot].get(start)
            if row is None:
                slots[slot] = None
                continue
            issue = row[1] if issue is None else max(issue, row[1])
            slots[slot] = {"issued_at_utc": iso(row[1]), "lead_hours": round((start - row[1]) / 3600, 2),
                           "forecast_kwh": row[2], "poa_wh_m2": row[3],
                           "model_cycle_utc": iso(row[4]) if row[4] is not None else None}
        w = weather.get((start, issue)) if issue is not None else None
        m = met.get(start)
        out[start] = {"selection": "prior_lead" if completed else "latest",
                      "pv": slots,
                      "pv_weather": {"ghi_wh_m2": w[2], "temperature_c": w[3]} if w else None,
                      "met": {"issued_at_utc": iso(m[1]), "lead_hours": round((start - m[1]) / 3600, 2),
                              "temperature_c": m[2], "cloud_pct": m[3], "precipitation_mm": m[4],
                              "wind_ms": m[5], "gust_ms": m[6]} if m else None}
    return {"state": "available", "hours": out, "schema_version": meta.get("schema_version"),
            "first_pv_issue_utc": iso(first) if first is not None else None,
            "first_met_issue_utc": iso(first_met) if first_met is not None else None,
            "cache_imported_at_utc": meta.get("cache_imported_at_utc")}


def status(path=None):
    try:
        con = connect(path)
    except FileNotFoundError:
        return {"state": "not_started"}
    try:
        counts = {t: con.execute("SELECT count(*),count(DISTINCT issued_at),min(start),max(start) FROM " + t).fetchone()
                  for t in ("pv_forecast", "pv_weather", "met_weather")}
        meta = dict(con.execute("SELECT key,value FROM metadata"))
    finally:
        con.close()
    return {"state": "available", "schema_version": meta.get("schema_version"),
            **{t: {"rows": c[0], "issues": c[1], "first_hour_utc": iso(c[2]) if c[2] is not None else None,
                   "last_hour_utc": iso(c[3]) if c[3] is not None else None} for t, c in counts.items()}}


def main():
    parser = argparse.ArgumentParser(description="Forecast archive: initialise, import the PV cache history, show status")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true", help="create the archive and copy the PV cache history")
    mode.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status:
        print("FORECAST_ARCHIVE=" + json.dumps(status(), sort_keys=True), flush=True)
        return
    from . import pv_forecast
    connect(write=True).close()
    result = {"snapshots": 0, "rows": 0}
    config = pv_forecast.load_config()
    if config is not None:
        try:
            with pv_forecast.CACHE.open(encoding="utf-8") as stream:
                raw = stream.read(pv_forecast.MAX_CACHE_BYTES + 1)
            cached = json.loads(raw) if len(raw) <= pv_forecast.MAX_CACHE_BYTES else {}
            identity = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
            if isinstance(cached, dict) and cached.get("identity") == identity:
                result = import_cache_history(cached, config)
        except FileNotFoundError:
            pass
    print("FORECAST_ARCHIVE_INIT=" + json.dumps({**result, **status()}, sort_keys=True), flush=True)
    print("PROVIDER_REQUESTS=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")


if __name__ == "__main__":
    main()
