"""Opt-in daily net energy estimate from the common covered archive.

This report is not a meter reading, physical efficiency, measured capacity
or a certified aggregation. Missing time is never extrapolated.
"""
from decimal import Decimal as D
from time import monotonic

from .energy_integral_audit import audit

from .energy_common_window import COVERAGE_METHOD


def unavailable(reason):
    return {"state":"unavailable","reason":reason,"estimated":True,
            "aggregation_verified":False,"physical_loss_verified":False,
            "physical_efficiency_verified":False,"physical_capacity_verified":False,
            "net_charge_kwh":None,"net_discharge_kwh":None,"net_throughput_kwh":None,
            "equivalent_cycles_estimate":None,"balance_residual_kwh":None}


def summarize(result,capacity):
    out=unavailable("no_common_coverage")
    out.update({"first":result["first"],"last":result["last"],
                "coverage_pct":result["coverage_pct"],"covered_seconds":result["covered_seconds"],
                "excluded_seconds":result["excluded_seconds"],"method":COVERAGE_METHOD,
                "scope":"covered_segments_only","capacity_kwh":capacity})
    if result["state"]!="estimated" or result["covered_seconds"]<=0:
        return out
    net=result["net"]
    battery=net["battery"]
    charge=battery["negative_kwh"]
    discharge=battery["positive_kwh"]
    gross=result["directional_cancellation"]["battery"]
    gross_turnover=gross["gross_positive_kwh"]+gross["gross_negative_kwh"]
    out.update({"state":"estimated","reason":None,
                "net_charge_kwh":charge,"net_discharge_kwh":discharge,
                "net_throughput_kwh":charge+discharge,
                "gross_branch_throughput_kwh":gross_turnover,
                "opposing_flow_turnover_kwh":max(D(0),gross_turnover-charge-discharge),
                "net_charge_balance_kwh":charge-discharge,
                "equivalent_cycles_estimate":(charge+discharge)/(2*capacity) if capacity is not None else None,
                "pv_kwh":net["pv"]["positive_kwh"],"load_kwh":net["load"]["positive_kwh"],
                "grid_import_estimate_kwh":net["grid"]["positive_kwh"],
                "grid_export_candidate_kwh":net["grid"]["negative_kwh"],
                "balance_residual_kwh":result["balance_residual_kwh"],
                "grid_source":"native_grid_report"})
    return out


def battery_common_hours(streams, calendar, lo, cutoff):
    """Compare counter increments to gross power, never to net battery energy.

    Separate read transactions. Only completed calendar hours with four
    counter increments and uninterrupted joint power support qualify.
    """
    from bisect import bisect_left, bisect_right
    from datetime import timedelta
    from .energy_common_window import battery_net_report

    stamps = {k: [t for t, _ in points] for k, points in streams.items()}
    keys = ("counter_charge", "counter_discharge", "gross_charge", "gross_discharge",
            "net_charge", "net_discharge", "counter_minus_gross", "opposing_turnover")
    totals = dict.fromkeys(keys, D(0))
    rows = []
    cursor = lo
    matched = exact = 0
    for hour in calendar:
        start, end = hour["start"], hour["end"]
        if start != cursor or end-start != timedelta(hours=1) or end-lo > timedelta(hours=25):
            raise ValueError("Invalid battery calendar axis")
        cursor = end
        row = dict(start=start, end=end, counter_state=hour["state"], power_seconds=None,
                   **dict.fromkeys(keys))
        rows.append(row)
        if end > cutoff:
            row["state"] = "unfinished"
            continue
        # Preserve the bracketing sample and rejected-sample barriers on both sides.
        window = {k: streams[k][max(0, bisect_right(ts,start)-1):bisect_left(ts,end)+1]
                  for k, ts in stamps.items()}
        power = battery_net_report(window,start,end)
        row["power_seconds"] = power["covered_seconds"]
        energy = hour.get("energy")
        if (hour["state"] not in ("estimated","exact") or not energy or
                energy["seconds"] != 3600 or hour["matched_hours"] != 1):
            row["state"] = "counter_gap"
            continue
        if power["covered_seconds"] != 3600:
            row["state"] = "power_gap"
            continue
        c, d = energy["charge_kwh"], energy["discharge_kwh"]
        gc, gd = power["gross_branch_charge_kwh"], power["gross_branch_discharge_kwh"]
        nc, nd = power["net_charge_kwh"], power["net_discharge_kwh"]
        if min(c,d) < 0 or abs((gc-nc)-(gd-nd)) > D("1e-9"):
            raise ValueError("Invalid battery flow accounting")
        matched += 1
        exact += int(hour["state"] == "exact")
        row["state"] = "matched"
        for key,value in zip(keys,(c,d,gc,gd,nc,nd,c+d-gc-gd,power["opposing_flow_turnover_kwh"])):
            row[key] = value
            totals[key] += value
    return dict(method="battery_common_hours_v1", unit="kWh", matched=matched,
                exact=exact, estimated=matched-exact, excluded=len(rows)-matched,
                physical_verified=False, same_snapshot=False, hours=rows,
                totals=totals if matched else None)


def load_day(open_db,devices,lo,hi,capacity,*,include_provenance=False,include_load_profile=False,battery_only=False,counter_hours=None):
    """Isolated read-only consistent snapshot; bounded query and row budgets.

    Keep the ordinary battery endpoint's transaction and counters untouched.
    """
    started=monotonic()
    deadline=started+8
    db=open_db()
    connected=monotonic()
    sql_seconds=0.
    sql_calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

        def query(sql,args=()):
            nonlocal sql_seconds,sql_calls
            remaining=deadline-monotonic()
            if remaining<=0:
                raise TimeoutError("Daily estimate budget exceeded")
            if not sql.startswith("SELECT "):
                raise ValueError("Expected SELECT")
            limit=min(1500,max(1,int(remaining*1000)))
            sql="SELECT /*+ MAX_EXECUTION_TIME("+str(limit)+") */ "+sql[7:]
            query_started=monotonic()
            try:
                with db.cursor() as cur:
                    cur.execute(sql,args)
                    return list(cur.fetchall())
            finally:
                sql_seconds+=monotonic()-query_started
                sql_calls+=1

        source_cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi=min(hi,source_cutoff)
        if hi<=lo:
            return unavailable("future_or_empty_day")
        if battery_only:
            if include_provenance or include_load_profile:
                raise ValueError("Battery-only report has separate scope")
            from .energy_integral_audit import select_bindings,query_common_points
            from .energy_common_window import battery_net_report
            selected=select_bindings(query,devices,common_only=True,site_balance=True)
            streams={k:query_common_points(query,b,lo,hi,source_cutoff,strict_span=True)
                     for k,b in selected.items() if k[1]=="battery"}
            result=battery_net_report(streams,lo,hi,capacity)
            if counter_hours is not None:
                result["comparison"]=battery_common_hours(streams,counter_hours,lo,hi)
        else:
            result=audit(query,devices,lo,hi,common_only=True,include_hours=False,
                         source_cutoff=source_cutoff,include_load_profile=include_load_profile)
        finished=monotonic()
        if finished>deadline:
            raise TimeoutError("Daily estimate budget exceeded")
        report=result if battery_only else summarize(result,capacity)
        if include_load_profile and report["state"]=="estimated":
            report["load_profile"]=result["load_profile"]
        if include_provenance:
            from .energy_period_rollup import source_signature
            report["source_signature"]=source_signature(devices,result["streams"])
        report["performance"]={"connect_ms":round((connected-started)*1000,2),
                               "select_ms":round(sql_seconds*1000,2),
                               "other_ms":round(max(0.,finished-connected-sql_seconds)*1000,2),
                               "select_calls":sql_calls,
                               "total_before_close_ms":round((finished-started)*1000,2)}
        return report
    finally:
        try:
            db.rollback()
        finally:
            db.close()
