"""Bounded interval samples for installed MPPTs, no interpolation or rollup writes."""
from datetime import timedelta
from decimal import Decimal
from time import monotonic

STEP = timedelta(minutes=5)
MAX_WINDOW = timedelta(hours=25)
FIELDS = {"power": "кВт", "voltage": "В", "current": "А"}


def grid_start(t):
    return t.replace(minute=t.minute // 5 * 5, second=0, microsecond=0)


def build_samples(rows_by_tracker, trackers, lo, hi):
    """Latest complete triplet only when all three retained rows share a timestamp.

    Coordinates are clipped UTC five-minute interval midpoints, NOT measurement
    timestamps. An incomplete, mismatched or invalid triplet is missing, not zero.
    """
    if not lo < hi <= lo + MAX_WINDOW:
        raise ValueError("Invalid MPPT window")
    result = []
    left = lo
    while left < hi:
        edge = grid_start(left)
        right = min(edge + STEP, hi)
        index = (edge - grid_start(lo)) // STEP
        values = {}
        for tr in trackers:
            key = tr["id"]
            samples = rows_by_tracker.get(key, {}).get(index, {})
            stamps = [r["observed_at_utc"] for r in samples.values()]
            valid = set(samples) == set(FIELDS) and len(set(stamps)) == 1 and left <= stamps[0] < right
            if valid:
                for name, unit in FIELDS.items():
                    row = samples[name]
                    value = row.get("value_decimal")
                    if (row.get("archive_evidence_state") != "recorded" or row.get("quality") != "good"
                            or row.get("ingest_source") != "rakurs_verified_decoder"
                            or row.get("unit") != unit or value is None
                            or not Decimal(str(value)).is_finite() or Decimal(str(value)) < 0):
                        valid = False
                        break
            values[key] = {"sample_at_utc": stamps[0] if valid else None,
                           "values": {k: samples[k]["value_decimal"] if valid else None for k in FIELDS},
                           "state": "recorded" if valid else "missing"}
        result.append({"start": left, "end": right, "coordinate": left + (right-left)/2, "trackers": values})
        left = right
    return result


def load_history(open_db, devices, topology, lo, hi, evidence_sql):
    if not lo < hi <= lo + MAX_WINDOW:
        raise ValueError("Invalid MPPT window")
    by_slot = {d["slot_no"]: d for d in devices if d.get("kind") == "inverter"
               and d.get("member_verified") == 1 and d.get("transport_verified") == 1}
    trackers = [{"id": f'{t["slot"]}-{t["mppt"]}', "slot": t["slot"], "mppt": t["mppt"],
                 "device_key": by_slot[t["slot"]]["device_key"], "kwp": t["kwp"]}
                for t in topology["trackers"] if t["strings"] > 0 and t["slot"] in by_slot]
    if not trackers or len(by_slot) != 2 or len(trackers) != sum(t["strings"] > 0 for t in topology["trackers"]):
        return {"state": "unavailable", "reason": "physical_registration_missing", "trackers": [], "buckets": []}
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
                raise TimeoutError("MPPT history budget")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:], params)
                calls += 1
                return list(cur.fetchall())
        now = query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi = min(hi, now)
        if hi <= lo:
            return {"state": "unavailable", "reason": "future_window", "trackers": trackers, "buckets": []}
        origin = grid_start(lo)
        found = {}
        # Index-bounded scan per signal. Only latest candidate in each interval
        # is checked against retained evidence; do not silently backfill bad data.
        for tr in trackers:
            did = by_slot[tr["slot"]]["id"]
            found[tr["id"]] = {}
            for name in FIELDS:
                key = f'pv{tr["mppt"]}_{name}'
                sql = ("SELECT m.device_id,sg.id AS signal_id,sg.signal_key,sg.unit,m.value_decimal,"
                       "m.quality,m.ingest_source,m.observed_at_utc,b.bucket_no FROM ("
                       "SELECT s.id AS signal_id,TIMESTAMPDIFF(MICROSECOND,%s,x.observed_at_utc) DIV 300000000 AS bucket_no,"
                       "MAX(x.observed_at_utc) AS stamp FROM rakurs_signals s "
                       "STRAIGHT_JOIN rakurs_samples x FORCE INDEX (PRIMARY) ON x.device_id=%s AND x.signal_id=s.id "
                       "WHERE s.signal_key=%s AND x.observed_at_utc>=%s AND x.observed_at_utc<%s "
                       "GROUP BY s.id,bucket_no) b "
                       "JOIN rakurs_samples m FORCE INDEX (PRIMARY) ON m.device_id=%s AND m.signal_id=b.signal_id AND m.observed_at_utc=b.stamp "
                       "JOIN rakurs_signals sg ON sg.id=b.signal_id")
                data = query(evidence_sql(sql), (origin,did,key,lo,hi,did))
                for r in data:
                    index = int(r["bucket_no"])
                    bucket = found[tr["id"]].setdefault(index,{})
                    if name in bucket:
                        raise ValueError("Duplicate MPPT interval")
                    bucket[name] = r
        buckets = build_samples(found, trackers, lo, hi)
        if monotonic()-started > 8:
            raise TimeoutError("MPPT history budget")
        return {"state":"available" if any(v["state"]=="recorded" for b in buckets for v in b["trackers"].values()) else "unavailable",
                "method":"mppt_interval_last_v1","bucket_seconds":300,"trackers":trackers,"buckets":buckets,
                "source_cutoff_utc":now,"performance":{"select_calls":calls,"elapsed_ms":round((monotonic()-started)*1000,2)}}
    finally:
        try:
            db.rollback()
        finally:
            db.close()
