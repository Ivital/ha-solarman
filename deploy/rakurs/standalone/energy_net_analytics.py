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


INTERACTIVE_DAY_BUDGET_SECONDS=8
ROLLUP_DAY_BUDGET_SECONDS=13


def load_day(open_db,devices,lo,hi,capacity,*,include_provenance=False,include_load_profile=False,battery_only=False,counter_hours=None,background_rollup=False):
    """Isolated read-only consistent snapshot; bounded query and row budgets.

    Keep the ordinary battery endpoint's transaction and counters untouched.
    """
    if background_rollup and (not include_provenance or not include_load_profile or battery_only):
        raise ValueError("Background budget reserved for full daily rollup")
    started=monotonic()
    deadline=started+(ROLLUP_DAY_BUDGET_SECONDS if background_rollup else INTERACTIVE_DAY_BUDGET_SECONDS)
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


MPPT_YIELD_METHOD = "mppt_strict_completed_hour_integral_v1"


def mppt_yield_summary(streams, trackers, lo, hi, cutoff):
    """Integrate archived DC power only on fully covered completed hours.

    Current passport capacity is a normalization basis, not a historical
    installation certificate. Never infer tracker energy from inverter counters
    or from the sampled five-minute chart. Invalid samples are barriers.
    """
    from datetime import timedelta
    from .energy_integral_audit import integrate
    if not lo < hi <= lo + timedelta(hours=25) or hi-lo != timedelta(hours=(hi-lo)//timedelta(hours=1)):
        raise ValueError("Expected complete calendar hour axis")
    keys=[(t["slot"],t["mppt"]) for t in trackers]
    if len(set(keys))!=len(keys) or not keys or any(
        s not in (1,2) or n not in (1,2) for s,n in keys):
        raise ValueError("Invalid active MPPT inventory")
    capacities={k:D(str(t["kwp"])) for k,t in zip(keys,trackers)}
    if any(not v.is_finite() or v<=0 for v in capacities.values()):
        raise ValueError("Invalid DC capacity")
    completed=(min(hi,max(lo,cutoff))-lo)//timedelta(hours=1)
    calendar=(hi-lo)//timedelta(hours=1)
    hours=[]
    for i in range(completed):
        a=lo+timedelta(hours=i)
        b=a+timedelta(hours=1)
        vals={}
        for key in [*keys,*[(s,0) for s in sorted({s for s,n in keys})]]:
            result=integrate(streams.get(key,[]),a,b,nonnegative=True)
            vals[key]=result["positive"] if result is not None else None
        hours.append((a,b,vals))
    def totals(key):
        values=[v[key] for _,_,v in hours if v[key] is not None]
        return len(values),sum(values,D(0)) if values else None
    out=[]
    for key in keys:
        count,energy=totals(key)
        out.append({"id":f"{key[0]}-{key[1]}","slot":key[0],"mppt":key[1],
                    "kwp":capacities[key],"covered_hours":count,"expected_hours":completed,
                    "estimated_kwh":energy,
                    "specific_kwh_kwp":energy/capacities[key] if energy is not None else None,
                    "state":"complete" if count and count==completed else "partial" if count else "missing",
                    "missing_hour_starts":[a for a,_,v in hours if v[key] is None]})
    comparisons=[]
    for slot in sorted({s for s,n in keys}):
        installed=[k for k in keys if k[0]==slot]
        common=[v for _,_,v in hours if all(v[k] is not None for k in [*installed,(slot,0)])]
        m=sum((sum(v[k] for k in installed) for v in common),D(0)) if common else None
        p=sum((v[slot,0] for v in common),D(0)) if common else None
        comparisons.append({"slot":slot,"active_mppt":len(installed),"common_hours":len(common),
                            "expected_hours":completed,"mppt_kwh":m,"pv_report_kwh":p,
                            "pv_minus_mppt_kwh":p-m if common else None})
    common=[v for _,_,v in hours if all(v[k] is not None for k in keys)]
    common_kwh=sum((sum(v[k] for k in keys) for v in common),D(0)) if common else None
    return {"method":MPPT_YIELD_METHOD,"state":"estimated" if any(t["covered_hours"] for t in out) else "unavailable",
            "first":lo,"last":hi,"source_cutoff_utc":cutoff,"calendar_hours":calendar,"completed_hours":completed,
            "trackers":out,"inverter_comparisons":comparisons,"common_tracker_hours":len(common),
            "common_tracker_kwh":common_kwh,"total_kwp":sum(capacities.values(),D(0)),
            "common_specific_kwh_kwp":common_kwh/sum(capacities.values(),D(0)) if common else None,
            "capacity_basis":"current_installed_topology","estimated":True,
            "physical_energy_verified":False,"physical_topology_verified":False,
            "counter_energy":False,"forecast_energy":False,"max_power_gap_seconds":120}


def load_mppt_yield(open_db, devices, topology, lo, hi):
    from datetime import timedelta
    from .paired_snapshot import physical_pair
    from .energy_integral_audit import query_common_points
    from .pv_profile import topology_summary
    from .site_measurement import PV_FIELDS
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Invalid MPPT window")
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Expected registered pair")
    trackers=[t for t in topology_summary(topology)["trackers"] if t["strings"]>0]
    fields={(t["slot"],t["mppt"]):PV_FIELDS[t["mppt"]][0] for t in trackers}
    fields.update({(s,0):"p3_0220" for s in {t["slot"] for t in trackers}})
    started=monotonic()
    db=open_db()
    calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            nonlocal calls
            remaining=8-(monotonic()-started)
            if remaining<=0 or not sql.startswith("SELECT "):
                raise TimeoutError("MPPT yield budget")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                calls+=1
                return list(cur.fetchall())
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        completed=(min(hi,max(lo,cutoff))-lo)//timedelta(hours=1)
        end=lo+timedelta(hours=completed)
        streams={}
        if end>lo:
            selected={}
            # Resolve only active tracker powers and corresponding inverter PV.
            # Inactive channels are not queried and cannot contribute coverage.
            for key,field in fields.items():
                slot,n=key
                bindings=query("SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,"
                    "b.start_address,b.word_count,b.serial_number AS source_serial,b.identity_words_json,"
                    "b.identity_variants_json,b.function_code,f.field_key,f.unit "
                    "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                    "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                    "WHERE b.device_id=%s AND f.field_key=%s AND b.enabled=1 AND b.function_code=3 LIMIT 2",(slot,field))
                if len(bindings)>1:
                    raise ValueError("Ambiguous power binding")
                if bindings:
                    b=bindings[0]
                    if b["source_serial"]!=pair[slot]["serial_number"] or b["unit"]!="W":
                        raise ValueError("Unexpected power binding")
                    selected[key]=b
            for key,b in selected.items():
                streams[key]=query_common_points(query,b,lo,end,cutoff,strict_span=True)
        report=mppt_yield_summary(streams,trackers,lo,hi,cutoff)
        elapsed=monotonic()-started
        if elapsed>8:
            raise TimeoutError("MPPT yield budget")
        report["performance"]={"select_calls":calls,"elapsed_ms":round(elapsed*1000,2)}
        report["streams"]=[{"slot":s,"mppt":n,"field_key":f,"rows":len(streams.get((s,n),[]))}
                           for (s,n),f in sorted(fields.items())]
        return report
    finally:
        try:
            if getattr(db,"open",True):
                db.rollback()
        finally:
            db.close()
