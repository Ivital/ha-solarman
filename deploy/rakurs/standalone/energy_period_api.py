"""Bounded read of materialized daily estimates for month and year reports.

Never reads raw telemetry, writes to MySQL, or reuses incompatible mappings.
The current-day cutoff and coverage remain explicit, even if refresh fails.
"""
from time import monotonic

from .energy_integral_audit import select_bindings, seconds
from .energy_period_rollup import aggregate,period_dates,source_signature,utc_value
from .energy_rollup_store import read_records


def load_period(open_db,devices,day,period,capacity):
    start,end=period_dates(day,period)
    begun=monotonic()
    db=open_db()
    calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

        def query(sql,args=()):
            nonlocal calls
            if monotonic()-begun>5:
                raise TimeoutError("Period estimate budget exceeded")
            if not sql.startswith("SELECT "):
                raise ValueError("Expected SELECT")
            calls+=1
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME(1500) */ "+sql[7:],args)
                return list(cur.fetchall())

        now=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        selected=select_bindings(query,devices,common_only=True)
        signature=source_signature(devices,[
            {"device_id":did,"channel":channel,"field_key":b["field_key"],
             "mapping_revision":b["mapping_revision"]}
            for (did,channel),b in sorted(selected.items())])
        records=read_records(query,start,end,now,signature)
        result=aggregate(records,day,period,now,capacity,expected_signature=signature)
        cutoffs=[utc_value(d["source_cutoff"]) for d in result["days"]
                 if d["state"]=="estimated"]
        latest=max(cutoffs,default=None)
        result.update(source="stored_daily_rollups",grid_source="native_grid_report",
                      latest_covered_day_cutoff_utc=latest,
                      cutoff_lag_seconds=seconds(result["last"]-latest) if latest else None,
                      reason=None if result["state"]=="estimated" else "no_compatible_daily_rollups",
                      performance={"select_calls":calls,
                                   "total_before_close_ms":round((monotonic()-begun)*1000,2)})
        if monotonic()-begun>5:
            raise TimeoutError("Period estimate budget exceeded")
        return result
    finally:
        try:
            db.rollback()
        finally:
            db.close()
