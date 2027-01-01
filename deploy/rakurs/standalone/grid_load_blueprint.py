"""Grid, load and energy Blueprint for the standalone RAKURS API

Route implementations remain contract-compatible with app.py while HTTP
ownership moves into this domain Blueprint.

Shared application helpers are imported explicitly inside handlers.
"""
from __future__ import annotations

import re
from datetime import timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pymysql
from flask import Blueprint, abort, g, jsonify, request


blueprint = Blueprint("rakurs_grid_load_api", __name__)


def load_profile():
    from .app import (
        LOAD_KEYS, LOGGER, cached_grid_report, datetime, open_db, parallel_registered_devices,
        rows, serialize, timed_stage,
    )
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
    except ValueError:
        abort(400, description="Оберіть добу")
    zone = ZoneInfo("Europe/Kyiv")

    def utc_start(local_day):
        return local_day.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)

    start, end = utc_start(day), utc_start(day + timedelta(days=1))
    if request.args.get("net")=="1":
        if request.args.get("device"):
            abort(400,description="Спільний профіль без вибору окремого пристрою")
        from .common_load_profile import load_profile as common_profile, METHOD
        try:
            grid_only=request.args.get("grid_state")=="only"
            devices=parallel_registered_devices()
            if grid_only:
                report=timed_stage("load_grid_state",cached_grid_report,
                    "verified_grid_state",day.date(),devices,
                    lambda:common_profile(open_db,devices,day.date(),grid_state=True))
            else:
                report=timed_stage("load_profile",common_profile,open_db,devices,day.date())
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common load profile unavailable")
            if request.args.get("grid_state")=="only":
                from .common_load_profile import GRID_STATE_METHOD
                return jsonify({"method":GRID_STATE_METHOD,"state":"unavailable","reason":"archive_read_or_budget_unavailable"})
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "start":start,"end":end,"method":METHOD,"scope":"common_eight_stream_estimate",
                    "estimated":True,"aggregation_verified":False,"frames":[],"hours":[],"band":[],
                    "days":[(day-timedelta(days=n)).date().isoformat() for n in range(6,-1,-1)]}
        if grid_only and g.get("read_cache_state")!="hit":
            perf=report.get("archive_performance") or {}
            timings=g.setdefault("analytics_timings",{})
            for label,key in (("grid_history","history_ms"),("grid_evidence","evidence_ms"),
                              ("grid_classify","classification_ms")):
                value=perf.get(key)
                if isinstance(value,(int,float)) and value>=0:
                    timings[label]=value
        return jsonify(serialize(report))
    days = [(day - timedelta(days=n)).date().isoformat() for n in range(6, -1, -1)]
    result = {"start": start, "end": end, "days": days, "hours": [], "band": [], "frames": []}
    devices = parallel_registered_devices()
    if not devices:
        return jsonify(serialize(result))
    device = devices[0]["id"]
    source = (" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
              "WHERE m.device_id=%s AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
              "AND s.unit IN ('кВт','kW') AND m.quality='good' AND m.value_decimal IS NOT NULL ")
    hourly = rows("SELECT DATE(m.observed_at_utc) AS d,HOUR(m.observed_at_utc) AS h,"
                  "MAX(m.value_decimal) AS peak,AVG(m.value_decimal) AS avg_kw" + source +
                  "AND s.signal_key='load_power' GROUP BY DATE(m.observed_at_utc),HOUR(m.observed_at_utc)",
                  (device, utc_start(day - timedelta(days=28)), end))
    maxima, references = {}, {}
    for row in hourly:
        stamp = datetime.combine(row["d"], datetime.min.time()).replace(hour=row["h"], tzinfo=timezone.utc)
        local = stamp.astimezone(zone)
        key = local.date().isoformat(), local.hour
        if key[0] in days:
            maxima[key] = max(maxima.get(key, row["peak"]), row["peak"])
        if local.date() < day.date() and (local.weekday() < 5) == (day.weekday() < 5):
            references.setdefault(local.hour, {}).setdefault(local.date(), []).append(float(row["avg_kw"]))
    result["hours"] = [dict(day=d, hour=h, peak=v) for (d, h), v in sorted(maxima.items())]
    hour = start
    while hour < end:
        h = hour.replace(tzinfo=timezone.utc).astimezone(zone).hour
        values = sorted(sum(v)/len(v) for v in references.get(h, {}).values())
        if len(values) >= 3:
            from statistics import quantiles
            q1, _, q3 = quantiles(values, method="inclusive")
            result["band"].append(dict(start=hour, end=hour+timedelta(hours=1), low=q1, high=q3))
        hour += timedelta(hours=1)
    columns = ",".join("MAX(CASE WHEN s.signal_key=%s THEN m.value_decimal END) AS v"+str(i)
                       for i in range(len(LOAD_KEYS)))
    frames = rows("SELECT m.observed_at_utc AS t," + columns + source +
                  "AND s.signal_key IN (%s,%s,%s,%s) GROUP BY m.observed_at_utc "
                  "HAVING v0 IS NOT NULL ORDER BY m.observed_at_utc",
                  LOAD_KEYS + (device, start, end) + LOAD_KEYS)
    # Preserve the actual timestamp and phase readings of every retained extremum.
    buckets = {}
    for row in frames:
        bucket = row["t"].replace(second=0, microsecond=0)
        buckets.setdefault(bucket, []).append(row)
    for group in buckets.values():
        chosen = [group[0], min(group, key=lambda r:r["v0"]), max(group, key=lambda r:r["v0"]), group[-1]]
        for t, row in sorted({r["t"]:r for r in chosen}.items()):
            result["frames"].append(dict(t=t, v=[row["v"+str(i)] for i in range(4)]))
    return jsonify(serialize(result))

def load_phase_history():
    from .app import LOGGER, checked_utc, open_db, parallel_registered_devices, serialize
    from .common_load_profile import read_phase_history,LOAD_PHASE_METHOD
    lo,hi=checked_utc("start"),checked_utc("end")
    if not lo<hi<=lo+timedelta(hours=1) or lo.minute%5 or lo.second or lo.microsecond or hi.minute%5 or hi.second or hi.microsecond:
        abort(400,description="Оберіть UTC5 інтервал до однієї години")
    try:
        report=read_phase_history(open_db,parallel_registered_devices(),lo,hi)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
        LOGGER.warning("Load phase history unavailable: %s",type(exc).__name__)
        report={"method":LOAD_PHASE_METHOD,"state":"unavailable","reason":"archive_read_or_evidence_error",
                "start":lo,"end":hi,"buckets":[],"aggregation_verified":False}
    return jsonify(serialize(report))

def load_phase_frame():
    from .app import LOGGER, datetime, parallel_registered_devices, rows, serialize
    from .common_load_profile import load_comparison_report,read_load_interval_comparison
    try:
        def utc(name):
            value=request.args.get(name,"")
            if len(value)>40 or not value.endswith("Z"):
                raise ValueError("UTC required")
            return datetime.fromisoformat(value[:-1]+"+00:00").astimezone(timezone.utc).replace(tzinfo=None)
        lo,hi=utc("start"),utc("end")
        if hi-lo!=timedelta(minutes=5) or lo.minute%5 or lo.second or lo.microsecond or hi>datetime.now(timezone.utc).replace(tzinfo=None) or lo.year<2000:
            raise ValueError("Invalid interval")
    except (ValueError,OverflowError):
        abort(400,description="Оберіть завершений п’ятихвилинний інтервал UTC")
    try:
        report=read_load_interval_comparison(rows,parallel_registered_devices(),lo,hi)
    except pymysql.MySQLError:
        LOGGER.warning("Load phase frame unavailable")
        report=load_comparison_report({"state":"database_read_unavailable"},lo,hi)
    return jsonify(serialize(report))

def grid_ct_evidence():
    from .app import (
        LOGGER, datetime, latest_modbus_fields, open_db, parallel_registered_devices, serialize,
    )
    from .common_load_profile import read_ct_signed,zero_export_setting,CT_METHOD
    from .paired_snapshot import physical_pair
    try:
        day=datetime.strptime(request.args.get("day",""),"%Y-%m-%d")
        window=request.args.get("window","0")
        if window not in ("0","1","2","3") or not 2000<=day.year<=2100:
            raise ValueError("window")
    except ValueError:
        abort(400,description="Оберіть добу та шестигодинний інтервал")
    zone=ZoneInfo("Europe/Kyiv")
    lo,hi=((day+timedelta(hours=h)).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
           for h in (6*int(window),6*(int(window)+1)))
    devices=parallel_registered_devices()
    pair=physical_pair(devices)
    result={"method":CT_METHOD,"state":"unavailable","reason":"pair_unverified",
            "source_slot":1,"physical_direction_verified":False,"continuous_compliance_established":False}
    settings=[zero_export_setting([],slot) for slot in (1,2)]
    if pair is not None:
        try:
            result=read_ct_signed(open_db,devices,lo,hi)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
            errno=exc.args[0] if isinstance(exc,pymysql.MySQLError) and exc.args and isinstance(exc.args[0],int) else None
            result["reason"]="sql_timeout" if errno in (3024,1317) else "query_budget" if isinstance(exc,TimeoutError) else "archive_read_or_evidence_error"
            LOGGER.warning("CT evidence unavailable: %s type=%s errno=%s",result["reason"],type(exc).__name__,errno)
        for index,slot in enumerate((1,2)):
            try:
                settings[index]=zero_export_setting(latest_modbus_fields(pair[slot]["id"],field_key="p3_0023"),slot)
            except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
                LOGGER.warning("Zero Export setpoint unavailable: %s",type(exc).__name__)
    return jsonify(serialize({**result,"settings":settings,"settings_scope":"latest_observed_not_historical",
                             "mode_verified":False,"selected_day":day.date().isoformat(),"window":int(window)}))

def grid_day():
    from .app import (
        GRID_ANALYSIS_SIGNALS, LOGGER, cached_grid_report, conn, datetime, grid_plot,
        parallel_registered_devices, rows, serialize,
    )
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
        if not 2000<=day.year<=2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу")
    zone = ZoneInfo("Europe/Kyiv")
    start, end = (d.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
                  for d in (day, day+timedelta(days=1)))
    devices = parallel_registered_devices()
    slot=request.args.get("slot","1")
    if slot not in ("1","2"):
        abort(400,description="Некоректне джерело напруги")
    device=next((d for d in devices if str(d["slot_no"])==slot),None)
    result = {"start":start, "end":end, "frames":[], "plot":[], "gaps":[], "peak":None,
              "slot_no":int(slot),"device_key":device["device_key"] if device else None}
    if not device:
        return jsonify(serialize(result))
    if request.args.get("method") == "verified-v1":
        from .archive_integrity import channel_day
        try:
            def read_verified():
                report = channel_day(conn(),devices,day.date(),grid_slot=int(slot))
                frames = report.pop("records",[])
                result.update(report)
                result.update(data_source="mysql", cutoff=result["end"], end=end)
                return grid_plot(result,frames)
            return jsonify(serialize(cached_grid_report("verified_grid_day",
                day.date(),devices,read_verified,slot=int(slot))))
        except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
            LOGGER.warning("Verified phase archive unavailable")
            return jsonify({"state":"unavailable","slot_no":int(slot)})
    else:
        result["scope"]="legacy_signal_archive"
        # A row is one exact UTC timestamp. Each value keeps its physical unit.
        columns = ",".join("MAX(CASE WHEN s.signal_key=%s AND s.unit IN (%s,%s) "
                           "THEN m.value_decimal END) AS v"+str(i) for i in range(6))
        keys = tuple(entry[0] for entry in GRID_ANALYSIS_SIGNALS)
        frames = rows("SELECT m.observed_at_utc AS t,"+columns+
                      " FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                      "WHERE m.device_id=%s AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
                      "AND s.signal_key IN (%s,%s,%s,%s,%s,%s) AND m.quality='good' AND m.value_decimal IS NOT NULL "
                      "GROUP BY m.observed_at_utc HAVING v0 IS NOT NULL OR v1 IS NOT NULL OR v2 IS NOT NULL "
                      "ORDER BY m.observed_at_utc",
                      tuple(v for entry in GRID_ANALYSIS_SIGNALS for v in entry)+(device["id"],start,end)+keys)
    return jsonify(serialize(grid_plot(result, frames)))


def grid_phase_vector():
    from .app import LOGGER, checked_utc, conn, datetime, parallel_registered_devices, serialize
    from .archive_integrity import PHASOR_METHOD, selected_phase_vector
    if set(request.args)!={"slot","scope","at","frame"} or any(len(request.args.getlist(k))!=1 for k in request.args):
        abort(400,description="Оберіть один архівний кадр")
    slot,scope,frame=request.args["slot"],request.args["scope"],request.args["frame"]
    at=checked_utc("at")
    if (slot not in ("1","2") or scope not in ("grid","output")
            or scope=="grid" and slot!="1" or not re.fullmatch(r"[1-9][0-9]{0,14}",frame)
            or not 2000<=at.year<=2100 or at>datetime.now(timezone.utc).replace(tzinfo=None)):
        abort(400,description="Некоректне джерело або час кадру")
    try:
        report=selected_phase_vector(conn(),parallel_registered_devices(),int(slot),scope,at,int(frame))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Selected phase vector unavailable")
        report={"method":PHASOR_METHOD,"state":"unavailable","data_source":"mysql","source_slot":int(slot),
                "scope":scope,"at":at,"frame_id":int(frame),"physical_verified":False,
                "phase_voltage_angles_measured":False,"q_polarity_verified":False,
                "q_phase_accuracy_verified":False,"control_commands":False}
    return jsonify(serialize(report))

def energy_profile():
    from .app import (
        LOGGER, bounded_counter_profile, build_energy_profile, energy_profile_request,
        materialized_daily_report, serialize,
    )
    day,period=energy_profile_request()
    method=request.args.get("method")
    if method in ("bounded-v1","calendar-v1","branch-calendar-v1"):
        branch=method=="branch-calendar-v1"
        try:
            if branch and period=="day":
                cached=materialized_daily_report("energy",day)
                if cached is not None:return jsonify(cached)
            return jsonify(serialize(bounded_counter_profile(day,period,compare=branch,calendar=method!="bounded-v1",branch_sum=branch)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Bounded counter profile unavailable")
            return jsonify({"state":"unavailable","method":"bounded_linear_counter_boundary_v1",
                            "reason":"archive_read_or_budget_unavailable","buckets":[],"aggregation_verified":False})
    return jsonify(serialize(build_energy_profile(day,period)))

def energy_hour_boundaries():
    """Day diagnostic: independent counter deltas, not a physical site total."""
    from .app import (
        LOGGER, energy_profile_request, monotonic, open_db, parallel_registered_devices,
        profile_bounds, serialize,
    )
    from .counter_boundary_reader import read_day, METHOD
    day,period=energy_profile_request()
    if period!="day":
        abort(400,description="Погодинні записи: виберіть добу")
    calendar=profile_bounds(day,"day")
    db=open_db()
    started=monotonic()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            c.execute("SELECT UTC_TIMESTAMP(6) AS cutoff")
            cutoff=c.fetchone()["cutoff"]
            def query(sql,args=()):
                if not sql.startswith("SELECT ") or monotonic()-started>8:
                    raise TimeoutError("Boundary archive read budget")
                c.execute(sql,args)
                return c.fetchall()
            devices=parallel_registered_devices(query)
            report=read_day(query,devices,calendar[0][0],calendar[-1][1],cutoff)
        return jsonify(serialize({"date":day.date().isoformat(),**report}))
    except (ValueError,TimeoutError,pymysql.MySQLError):
        LOGGER.warning("Hourly boundary inventory unavailable")
        return jsonify({"date":day.date().isoformat(),"method":METHOD,"state":"unavailable",
                        "reason":"archive_read_or_validation_unavailable","aggregation_verified":False})
    finally:
        try:db.rollback()
        finally:db.close()

def energy_balance():
    from .app import (
        LOGGER, balance_report, bounded_counter_profile, bounded_site_counter_balance,
        build_energy_profile, energy_profile_request, materialized_daily_report, serialize,
    )
    method=request.args.get("method")
    if method=="night-baseline-v1":
        from datetime import datetime
        from .app import night_residual_baseline
        try:
            return jsonify(serialize(night_residual_baseline(datetime.now(ZoneInfo("Europe/Kyiv")).date())))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Night residual baseline unavailable")
            return jsonify({"state":"unavailable","method":"night_residual_median_v1","baseline_kw":None,
                            "reason":"archive_read_or_budget_unavailable"})
    day,period=energy_profile_request()
    if method=="site-counter-v1":
        try:
            return jsonify(serialize(bounded_site_counter_balance(day,period)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Site counter balance unavailable")
            return jsonify({"state":"unavailable","method":"site_counter_calendar_v1",
                            "reason":"archive_read_or_budget_unavailable","scenarios":{},"aggregation_verified":False})
    if method in ("bounded-v1","calendar-v1","branch-calendar-v1"):
        from .counter_estimates import balance
        try:
            calendar=method in ("calendar-v1","branch-calendar-v1")
            if method=="branch-calendar-v1" and period=="day":
                cached=materialized_daily_report("energy",day)
                if cached is not None:return jsonify(cached)
            report=bounded_counter_profile(day,period,compare=True,calendar=calendar,branch_sum=method=="branch-calendar-v1")
            return jsonify(serialize(report if calendar else balance(report)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Bounded counter balance unavailable")
            return jsonify({"state":"unavailable","method":"bounded_linear_counter_boundary_v1",
                            "reason":"archive_read_or_budget_unavailable","buckets":[],"aggregation_verified":False})
    return jsonify(serialize(balance_report(build_energy_profile(day,period,compare_shared=True))))

def cached_branch_heatmap(devices,members,buckets,db_factory):
    """Closed Kyiv days from the materialized day files; the rest from MySQL in contiguous runs.

    Counters qualify exactly as in the branch calendar and site balance (site_counters=True):
    an allowed same-rule revision change is not a barrier, a physical rule change is (B14).

    The archive read of a whole month (evidence joins for ~57 000 samples per stream) exceeds
    the 24 s budget late in the month; closed days are immutable apart from archive imports,
    which rebuild their day file.
    """
    from .app import app, datetime
    from . import counter_estimates as ce
    from . import daily_report_cache as cache
    zone=ZoneInfo("Europe/Kyiv")
    path=cache.configured_path() if not app.testing and request.args.get("fresh")!="1" else None
    signature=None
    if path is not None:
        try:
            # Commissioned revision families of every counter (B19): a changed family is a new cache key.
            signature,_=cache.site_ledger_signature(db_factory,devices)
        except ValueError:
            path=None
    today=datetime.now(zone).date()
    days={}
    for i,(lo,*_) in enumerate(buckets):
        days.setdefault(lo.replace(tzinfo=timezone.utc).astimezone(zone).date(),[]).append(i)
    results={tuple(m):[None]*len(buckets) for m in members}
    cached=[];live=[];runs=[]
    for day,indices in days.items():
        got=None
        if path is not None and day<today:
            got=cache.read_heatmap_day(path,day,signature,tuple(buckets[i] for i in indices),members)
        if got is not None:
            cached.append(day.isoformat())
            for member,readings in got.items():
                for i,r in zip(indices,readings):results[member][i]=r
            continue
        live.append(day.isoformat())
        if runs and runs[-1][-1]+1==indices[0]:runs[-1].extend(indices)
        else:runs.append(list(indices))
    cutoff=None;errors={}
    for run in runs:
        # Strict commissioned-revision qualification, the same as the balance calendar (B14).
        c,res,err=ce.load_estimates(db_factory,None,devices,members,tuple(buckets[i] for i in run),site_counters=True)
        cutoff=c if cutoff is None else max(cutoff,c)
        errors.update(err)
        for member in results:
            for i,r in zip(run,res[member]):results[member][i]=r
    if cutoff is None:
        cutoff=datetime.now(timezone.utc).replace(tzinfo=None)
    return cutoff,results,errors,{"origin":"materialized_heatmap_days","materialized_days":cached,"live_days":live}


def energy_heatmap():
    from .app import (
        HEATMAP_METRICS, LOGGER, datetime, energy_heatmap_report, exact_heatmap_json,
        heatmap_month_bounds, heatmap_range_rows, open_db, parallel_registered_devices,
        serialize, timed_stage,
    )
    month=request.args.get("month","")
    metric=request.args.get("metric","pv")
    wire_format=request.args.get("format","full")
    if wire_format not in {"full","compact-v1"}:
        abort(400,description="Некоректний формат теплової карти")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}",month) or metric not in HEATMAP_METRICS:raise ValueError("parameters")
        opening=datetime.strptime(month,"%Y-%m")
        if not 2000<=opening.year<=2100:raise ValueError("year")
    except ValueError:
        abort(400,description="Некоректний місяць або показник")
    buckets=heatmap_month_bounds(month)
    devices=timed_stage("inventory",parallel_registered_devices)
    method=request.args.get("method")
    if method in ("bounded-v1","branch-bounded-v1"):
        if wire_format!="full":abort(400,description="Оцінки меж: використовуйте повний формат")
        from . import counter_estimates as ce
        branch=method=="branch-bounded-v1"
        members=ce.branch_heatmap_members(metric) if branch else HEATMAP_METRICS[metric]
        try:
            db_factory=(lambda:open_db(read_timeout=15)) if branch else open_db
            if branch:
                cutoff,result,errors,materialized=cached_branch_heatmap(devices,members,buckets,db_factory)
            else:
                cutoff,result,errors=ce.load_estimates(db_factory,None,devices,members,buckets,minute_boundaries=branch)
                materialized=None
            report=ce.heatmap(devices,buckets,cutoff,result,errors,metric,members)
            if materialized is not None:
                report["report_cache"]=materialized
            if branch:
                report.update(counter_scope="branch_gross_sum" if len(members)==2 else "single_branch",
                              physical_scope_verified=False,source_slots=[slot for slot,_ in members])
            return jsonify(serialize({"month":month,**report}))
        except (TimeoutError,pymysql.MySQLError,ValueError) as exc:
            LOGGER.warning("Bounded counter heatmap unavailable: month=%s metric=%s error=%s args=%s",
                           month,metric,type(exc).__name__,exc.args[:2])
            return jsonify({"state":"unavailable","method":ce.METHOD,"reason":"archive_read_or_budget_unavailable",
                            "cells":[],"aggregation_verified":False})
    slots={int(d["slot_no"]):d for d in devices}
    found={}
    selected=[(slot,key,slots[slot]["id"]) for slot,key in HEATMAP_METRICS[metric] if slot in slots]
    by_id={device_id:slot for slot,_,device_id in selected}
    for r in timed_stage("counters",heatmap_range_rows,[(device_id,[key]) for _,key,device_id in selected],buckets):
        found[(by_id[r["device_id"]],r["signal_key"],int(r["bucket"]))]=r
    report={"month":month,**timed_stage("report",energy_heatmap_report,buckets,metric,devices,found,compact=wire_format=="compact-v1")}
    return timed_stage("encoding",exact_heatmap_json,report)

def hourly_balance():
    from .app import (
        ENERGY_COUNTERS, LOGGER, app, bounded_counter_profile, datetime,
        materialized_daily_report, parallel_registered_devices, rows, serialize,
    )
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
    except ValueError:
        abort(400, description="Оберіть добу")
    if not 2000 <= day.year <= 2100:
        abort(400, description="Дата поза діапазоном")
    zone = ZoneInfo("Europe/Kyiv")
    hour = timedelta(hours=1)
    def midnight(d):
        return d.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    start, end = midnight(day), midnight(day+timedelta(days=1))
    prior = midnight(day-timedelta(days=1))
    compare = request.args.get("compare") == "1"
    if request.args.get("method")=="branch-calendar-v1":
        from .counter_calendar import hourly_branch_report
        try:
            # The existing daily report contains exactly the hourly branch
            # ledger consumed here. Use only the already validated, bounded
            # cache, never a partially materialized or mixed-source comparison.
            cached=prior_cached=None
            if not app.testing and request.args.get("fresh")!="1":
                from .daily_report_cache import configured_path
                path=configured_path()
                if path is not None and path.is_file():
                    registered=parallel_registered_devices()
                    cached=materialized_daily_report("energy",day,registered)
                    if compare and cached is not None:
                        prior_cached=materialized_daily_report("energy",day-timedelta(days=1),registered)
            if cached is not None and (not compare or prior_cached is not None):
                try:
                    from .counter_calendar import hourly_cached_branch_report
                    return jsonify(serialize(hourly_cached_branch_report(cached,prior_cached)))
                except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
                    LOGGER.warning("Cached hourly balance rejected; reading archive")
            if g.get("read_cache_state")=="materialized_daily_report":
                g.pop("read_cache_state",None)
            from .paired_snapshot import physical_pair
            if physical_pair(parallel_registered_devices()) is None:
                # An expected registration state, not a server fault.
                return jsonify({"state":"unavailable","reason":"physical_pair_not_verified","hours":[],
                                "counter_scope":"branch_gross_sum","aggregation_verified":False})
            report=bounded_counter_profile(day,"day",compare=True,calendar=True,branch_sum=True)
            previous=None;comparison_error=None
            if compare:
                # The previous day only feeds the comparison; its failure must not remove the current day.
                try:
                    previous=bounded_counter_profile(day-timedelta(days=1),"day",compare=True,calendar=True,branch_sum=True)
                except (TimeoutError,pymysql.MySQLError):
                    LOGGER.warning("Previous day comparison unavailable")
                    comparison_error="comparison_read_unavailable"
            return jsonify(serialize(hourly_branch_report(report,previous,comparison_error)))
        except (TimeoutError,pymysql.MySQLError):
            LOGGER.warning("Branch hourly balance unavailable")
            return jsonify({"state":"unavailable","hours":[],"aggregation_verified":False})
    devices = parallel_registered_devices()
    channels = {"pv1":None,"pv2":None}
    for d in devices:
        channels["pv"+str(d["slot_no"])] = (d,"pv_energy_total")
    for k in ENERGY_COUNTERS[1:]:
        channels[k] = (devices[0], k) if devices else None
    first = prior if compare else start
    by_hour = {}
    for device in devices:
        keys = [source[1] for source in channels.values() if source and source[0]["id"]==device["id"]]
        marks = ",".join(["%s"]*len(keys))
        samples = rows("SELECT s.signal_key,s.unit,m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v "
                       "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                       "WHERE m.device_id=%s AND s.signal_key IN ("+marks+") "
                       "AND m.observed_at_utc BETWEEN %s AND %s ORDER BY m.observed_at_utc",
                       (device["id"],)+tuple(keys)+(first,end))
        for r in samples:
            t = r["t"]
            h = t.replace(minute=0,second=0,microsecond=0)
            channel = "pv"+str(device["slot_no"]) if r["signal_key"]=="pv_energy_total" else r["signal_key"]
            value = None
            if r["unit"] in {"кВт·год","кВт⋅год","кВт*год","kWh","кВт·г"} and r["v"] is not None:
                try:
                    candidate = Decimal(str(r["v"]))
                    if candidate.is_finite() and candidate >= 0:
                        value = candidate
                except (ValueError, ArithmeticError):
                    pass
            for bucket in ([h-hour,h] if t==h else [h]):
                by_hour.setdefault((bucket,channel),{})[t-bucket] = value

    def delta(samples, lo=None, hi=None):
        items = [(t,v) for t,v in samples.items() if lo is None or lo<=t<=hi]
        result = {"value":None,"status":"missing"}
        if not items:
            return result
        a,opening = items[0]
        b,closing = items[-1]
        result.update(opening=opening,closing=closing)
        if any(v is None for t,v in items):
            result["status"]="invalid"
        elif any(y[1]<x[1] for x,y in zip(items,items[1:])):
            result["status"]="reset"
        elif b>a:
            result.update(value=closing-opening,status="full" if a==timedelta() and b==hour else "partial")
        return result

    # Match Kyiv wall-clock hours, including the fold on the autumn transition.
    def key(h):
        local = h.replace(tzinfo=timezone.utc).astimezone(zone)
        return local.hour,local.fold
    prior_hours = {}
    h = prior
    while h<start:
        prior_hours[key(h)] = h
        h += hour
    output = []
    h = start
    while h<end:
        local = h.replace(tzinfo=timezone.utc).astimezone(zone)
        bucket = {"start":h,"end":h+hour,"label":local.strftime("%H:%M"),"offset":local.strftime("%z"),
                  "channels":{},"comparison":{}}
        previous = prior_hours.get(key(h))
        for channel in channels:
            samples = by_hour.get((h,channel),{})
            reading = delta(samples)
            if samples:
                reading.update(first_at=h+min(samples),last_at=h+max(samples))
            bucket["channels"][channel] = reading
        if compare and previous is not None:
            for name,members in [("pv",["pv1","pv2"])]+[(c,[c]) for c in ENERGY_COUNTERS[1:]]:
                sets = [by_hour.get((base,c),{}) for base in (h,previous) for c in members]
                common = set.intersection(*(set(s) for s in sets))
                if len(common)<2:
                    continue
                lo,hi = min(common),max(common)
                vals = [delta(s,lo,hi)["value"] for s in sets]
                if None not in vals:
                    n=len(members)
                    bucket["comparison"][name]={"current":sum(vals[:n]),"previous":sum(vals[n:]),
                        "seconds":(hi-lo).total_seconds(),"first_at":h+lo,"last_at":h+hi,
                        "prior_first":previous+lo,"prior_last":previous+hi}
        output.append(bucket)
        h += hour
    sources = {c:{"device":d[0]["device_key"],"key":d[1]} for c,d in channels.items() if d}
    return jsonify(serialize({"hours":output,"sources":sources,"prior_day":(day-timedelta(days=1)).date().isoformat()}))

def energy():
    """Read-only observed counter differences; never sum shared device reports."""
    from .app import (
        ENERGY_COUNTERS, checked_utc, daily_pv_readings, datetime, energy_period,
        energy_profile_request, one, rows, selected_overview_device_id, serialize,
    )
    period = request.args.get("period", "day")
    if period not in {"day", "month", "year", "all", "range"}:
        abort(400, description="Некоректний період енергії")
    # Explicit calendar selection follows the same Kyiv period as site V2.
    # Undated clients retain their latest-device anchor.
    meta = {"period": period}
    if "date" in request.args:
        from .site_rollup import site_period_dates
        from .energy_period_rollup import utc_midnight
        if len(request.args.getlist("date")) != 1 or "start" in request.args or "end" in request.args:
            abort(400, description="Неоднозначні межі календарного звіту")
        day, _ = energy_profile_request()
        first, following = site_period_dates(day.date(), period)
        start, exclusive = utc_midnight(first), utc_midnight(following)
        meta.update(date=day.date().isoformat(), start=start, period_end=exclusive)
    empty = {**meta, "counters": [], "anchor": None, "aggregate_verified": False}
    device_id = selected_overview_device_id()
    if device_id is None:
        return jsonify(serialize(empty))
    if period == "range":
        start, anchor = checked_utc("start"), checked_utc("end")
        if not 0 < (anchor-start).total_seconds() <= 31*86400:
            abort(400, description="Некоректний часовий інтервал")
        # The explicit range already supplies the anchor. Keep the former
        # empty-device contract using an indexed existence read, not MAX
        # over millions of observations whose result would be discarded.
        if not one("SELECT 1 AS present FROM rakurs_samples FORCE INDEX (PRIMARY) "
                   "WHERE device_id=%s LIMIT 1", (device_id,)):
            return jsonify(serialize(empty))
    else:
        latest_row = one("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples "
                         "WHERE device_id=%s", (device_id,))
        anchor = latest_row.get("stamp") if latest_row else None
        if not isinstance(anchor, datetime):
            return jsonify(serialize(empty))
        if anchor.tzinfo is not None:
            anchor = anchor.astimezone(timezone.utc).replace(tzinfo=None)
        if "date" in meta:
            # SQL BETWEEN is inclusive at DATETIME(6) resolution.
            anchor = min(anchor, exclusive-timedelta(microseconds=1))
            if anchor < start:
                return jsonify(serialize(empty))
        elif period == "all":
            opening = one("SELECT MIN(observed_at_utc) AS stamp FROM rakurs_samples WHERE device_id=%s",(device_id,))
            start = (opening or {}).get("stamp") or anchor
        else:
            start = energy_period(anchor, period)
    placeholders = ",".join("%s" for _ in ENERGY_COUNTERS)
    # MySQL 8 window functions: inspect all stored numeric counter samples
    # within the requested period, including any decreases/resets.
    data = rows(
        "WITH ordered AS ("
        "SELECT s.signal_key,s.unit,m.observed_at_utc,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS value_decimal,"
        "LAG(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS prev,"
        "FIRST_VALUE(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS opening_value,"
        "ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY m.observed_at_utc DESC) AS last_rank "
        "FROM rakurs_signals s JOIN rakurs_samples m ON m.signal_id=s.id "
        "WHERE m.device_id=%s AND s.signal_key IN (" + placeholders + ") "
        "AND m.observed_at_utc BETWEEN %s AND %s) "
        "SELECT signal_key,unit,COUNT(*) AS samples,COUNT(value_decimal) AS valid_samples,MIN(observed_at_utc) AS first_at,"
        "MAX(observed_at_utc) AS last_at,MAX(CASE WHEN last_rank=1 THEN value_decimal END) AS closing_value,"
        "MAX(opening_value) AS opening_value,SUM(CASE WHEN prev>value_decimal THEN 1 ELSE 0 END) AS decreases "
        "FROM ordered GROUP BY signal_key,unit",
        (device_id,) + ENERGY_COUNTERS + (start, anchor))
    result = []
    for item in data:
        first, last = item["opening_value"], item["closing_value"]
        valid = (item["samples"] >= 2 and item["valid_samples"] == item["samples"] and not item["decreases"] and
                 first is not None and last is not None and last >= first and
                 item["unit"] in {"кВт·год", "кВт⋅год", "кВт*год", "kWh", "кВт·г"})
        result.append({"key": item["signal_key"], "unit": item["unit"],
                       "value": last-first if valid else None,
                       "samples": item["samples"], "first_at": item["first_at"],
                       "last_at": item["last_at"], "decreases": item["decreases"],
                       "coverage_seconds": max(0,(item["last_at"]-item["first_at"]).total_seconds()),
                       "requested_seconds": max(0,(anchor-start).total_seconds())})
    detail=request.args.get("daily_details")=="1" and period=="range"
    daily = daily_pv_readings(device_id,start,anchor,details=True) if detail else daily_pv_readings(device_id,start,anchor) if period=="range" else []
    return jsonify(serialize({**meta, "anchor": anchor, "start": start,
                              "daily": [{"day":r["day"],"value":r["value"]} for r in daily if r["value"] is not None] if detail else daily,
                              **({"daily_details":daily} if detail else {}), "counters": result, "aggregate_verified": False}))

def grid_protection_settings():
    from .app import (
        grid_protection_comparisons, grid_protection_fields, latest_modbus_fields,
        parallel_registered_devices, serialize,
    )
    slots = {}
    for d in parallel_registered_devices():
        slot = d["slot_no"]
        if (slot not in (1,2) or d["device_key"] != f"deye_inverter_{slot}" or
                d["kind"] != "inverter" or d["model"] != "SUN-20K-SG05LP3-EU-SM2" or
                d["member_verified"] != 1 or d["transport_verified"] != 1):
            continue
        key = str(slot)
        if key in slots:
            raise ValueError("Duplicate verified grid protection slot")
        slots[key] = grid_protection_fields(latest_modbus_fields(d["id"]))
    return jsonify(serialize(dict(method="grid-protection-archive-v1", data_source="mysql",
        slots=slots, comparisons=grid_protection_comparisons(slots), age_limit_seconds=600,
        atomic_snapshot=False, voltage_basis_verified=False, firmware_semantics_verified=False,
        physical_protection_verified=False, reconnect_observed=False,
        history_thresholds_changed=False, control_commands=False)))


blueprint.add_url_rule(
    "/api/v1/load/profile",
    endpoint="load_profile",
    view_func=load_profile,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/load/phase-history",
    endpoint="load_phase_history",
    view_func=load_phase_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/load/phase-frame",
    endpoint="load_phase_frame",
    view_func=load_phase_frame,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/grid/ct-evidence",
    endpoint="grid_ct_evidence",
    view_func=grid_ct_evidence,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/grid/phase-vector",
    endpoint="grid_phase_vector",
    view_func=grid_phase_vector,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/grid/day",
    endpoint="grid_day",
    view_func=grid_day,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy/profile",
    endpoint="energy_profile",
    view_func=energy_profile,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy/hour-boundaries",
    endpoint="energy_hour_boundaries",
    view_func=energy_hour_boundaries,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy/balance",
    endpoint="energy_balance",
    view_func=energy_balance,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy/heatmap",
    endpoint="energy_heatmap",
    view_func=energy_heatmap,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy/hourly",
    endpoint="hourly_balance",
    view_func=hourly_balance,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/energy",
    endpoint="energy",
    view_func=energy,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/grid/protection-settings",
    endpoint="grid_protection_settings",
    view_func=grid_protection_settings,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
