"""Weather and PV Blueprint for the standalone RAKURS API

Route implementations remain contract-compatible with app.py while HTTP
ownership moves into this domain Blueprint.

Shared application helpers are imported explicitly inside handlers.
"""
from __future__ import annotations

import os
import re
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

import pymysql
from flask import Blueprint, abort, jsonify, request


blueprint = Blueprint("rakurs_weather_pv_api", __name__)


def solar_calendar():
    from .app import datetime, parallel_registered_devices, rows, serialize
    month = request.args.get("month", "")
    if not re.fullmatch(r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])", month):
        abort(400, description="Некоректний місяць")
    zone = ZoneInfo("Europe/Kyiv")
    opening = datetime.strptime(month, "%Y-%m").replace(tzinfo=zone)
    following = (opening + timedelta(days=32)).replace(day=1)
    devices = parallel_registered_devices()
    ids = tuple(d["id"] for d in devices)
    days = {}
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    if ids:
        # UTC hour buckets remain distinct during the autumn clock change. The day's energy is the
        # cumulative pv_energy_total minus its value at Kyiv midnight: Deye's own daily register is
        # cleared by the inverter during the day (slave Deye No.2, since 2026-12-23). The read starts
        # 6 h before the month so the first day has its midnight baseline; there is no PV at night,
        # so the last sample at or before midnight is the midnight value.
        from .counter_estimates import DAY_START_MAX_SPAN
        utc_bounds = tuple(d.astimezone(timezone.utc).replace(tzinfo=None) for d in (opening, following))
        hourly = rows(
            "WITH ranked AS (SELECT m.device_id,m.observed_at_utc,m.value_decimal,"
            "ROW_NUMBER() OVER (PARTITION BY m.device_id,DATE(m.observed_at_utc),"
            "HOUR(m.observed_at_utc) ORDER BY m.observed_at_utc DESC) AS ordinal "
            "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
            "WHERE s.signal_key='pv_energy_total' AND m.quality='good' AND m.value_decimal>=0 "
            "AND m.ingest_source='rakurs_verified_decoder' "
            "AND m.observed_at_utc >= %s AND m.observed_at_utc < %s AND m.observed_at_utc <= %s AND m.device_id IN ("
            + ",".join(["%s"]*len(ids)) + ")) SELECT device_id,observed_at_utc,value_decimal "
            "FROM ranked WHERE ordinal=1 ORDER BY observed_at_utc",
            (utc_bounds[0]-DAY_START_MAX_SPAN, utc_bounds[1], now) + ids)
        slots = {d["id"]:str(d["slot_no"]) for d in devices}
        baseline = {}
        for row in hourly:
            stamp=row["observed_at_utc"]
            local = stamp.replace(tzinfo=timezone.utc).astimezone(zone)
            local_day = local.date().isoformat()
            slot = slots[row["device_id"]]
            midnight = datetime(local.year,local.month,local.day,tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
            if stamp < utc_bounds[0]:
                baseline[slot] = (stamp,row["value_decimal"])
                continue
            # Last sample of the previous local day (or of the 6 h before the month) is this day's start.
            start = baseline.get((slot,local_day))
            if start is None:
                prior = baseline.get(slot)
                start = prior if prior is not None and midnight-DAY_START_MAX_SPAN <= prior[0] <= midnight else False
                baseline[(slot,local_day)] = start
            baseline[slot] = (stamp,row["value_decimal"])
            item = days.setdefault(local_day, {}).setdefault(slot, {"hours":0})
            item["hours"] += 1
            item["last_at_utc"] = stamp
            if start and row["value_decimal"] >= start[1]:
                item["kwh"] = row["value_decimal"]-start[1]
                item["day_start_at_utc"] = start[0]
            else:
                item.pop("kwh",None)
    # Historical specific yield depends on confirmed physical DC capacity,
    # not on permission to send coordinates to an external weather provider.
    from .pv_profile import load as load_profile
    try:
        profile = load_profile()
    except (OSError, ValueError, TypeError, KeyError):
        profile = None
    kwp = {str(a["slot"]):a["kwp"] for a in (profile or {}).get("arrays", [])
           if "kwp" in a["confirmed"] and a["kwp"] is not None}
    from .pv_profile import load_topology,topology_summary
    try:
        topology=load_topology()
        if topology is not None:
            kwp={str(i["slot"]):i["kwp"] for i in topology_summary(topology)["inverters"] if i["kwp"]>0}
    except (OSError,ValueError,TypeError,KeyError):
        kwp={}
    coverage={}
    for i in range((following.date()-opening.date()).days):
        local=opening+timedelta(days=i)
        lo=local.astimezone(timezone.utc).replace(tzinfo=None)
        hi=(local+timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
        key=local.date().isoformat()
        expected=int((hi-lo).total_seconds()/3600)
        elapsed=max(0,min(expected,int((now-lo).total_seconds()//3600)))
        row=days.get(key,{})
        # A present partial UTC hour is not a completed hour.
        slots={}
        for slot in ("1","2"):
            r=row.get(slot,{})
            last=r.get("last_at_utc")
            active=last is not None and last.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)>now
            count=max(0,r.get("hours",0)-int(active))
            slots[slot]={"recorded_completed_hours":count,"missing_completed_hours":max(0,elapsed-count)}
        state="future" if lo>now else "ongoing" if now<hi else "complete" if all(x["recorded_completed_hours"]==expected for x in slots.values()) else "missing" if not row else "partial"
        coverage[key]={"state":state,"calendar_hours":expected,"completed_hours":elapsed,"slots":slots}
    return jsonify(serialize({"days":days,"kwp":kwp,"coverage":coverage,"as_of_utc":now,
        "method":"total_counter_delta_from_midnight_v1","physical_energy_verified":False}))

def weather_source_status():
    from .weather_status import report
    from .pv_forecast import forecast_readiness,peek_forecast,load_config as load_pv_config
    result=report()
    result["pv_forecast_readiness"]=forecast_readiness()
    forecast=peek_forecast()
    try:
        config=load_pv_config()
        provider=config.get("provider") if config else None
    except (OSError,ValueError,TypeError,KeyError):
        provider=None
    # Never return configuration, credentials or raw payloads.
    result["pv_forecast"]={k:forecast.get(k) for k in ("state","provider","common_hours","complete","updated_at_utc","model_cycle_utc","cache_age_seconds","refresh_error")}
    result["pv_forecast"]["configured_provider"]=provider
    result["pv_forecast"]["provider_requests"]=False
    return jsonify(result)

def weather_history():
    from .app import datetime
    import sqlite3
    from .weather_history import report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
    except ValueError:
        abort(400,description="Некоректна дата погодного архіву")
    try:
        return jsonify(report(day,period))
    except (OSError,ValueError,sqlite3.Error):
        return jsonify({"state":"unavailable","source":"NASA POWER","buckets":[]})

def solar_resource():
    from .app import datetime
    import sqlite3
    from .solar_resource import report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
    except ValueError:
        abort(400,description="Некоректна дата сонячного архіву")
    try:
        return jsonify(report(day,period))
    except (OSError,ValueError,sqlite3.Error):
        return jsonify({"state":"unavailable","buckets":[]})

def pv_engineering_profile():
    from .pv_profile import public_profile
    return jsonify(public_profile())

def solar_poa():
    from .app import datetime
    import sqlite3
    from .solar_resource import scenario_parameters,scenario_report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
        from .pv_profile import arguments
        args=arguments(request.args)
        if args.get("basis")=="geometry_plane":
            from .solar_resource import optimization_parameters
            params=optimization_parameters(args)
        else:
            params=scenario_parameters(args)
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри сонячного сценарію")
    try:
        return jsonify(scenario_report(day,period,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","buckets":[]})

def solar_poa_optimize():
    from .app import datetime
    import sqlite3
    from .solar_resource import optimization_parameters,optimization_report
    period=request.args.get("period","month")
    raw=request.args.get("date","")
    try:
        if period not in {"month","season","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри оптимізації нахилу")
    try:
        return jsonify(optimization_report(day,period,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","arrays":[]})

def solar_pv_comparison():
    from .app import (
        COUNTER_BOUNDARY_TOLERANCE, datetime, energy_profile_request, hourly_counter_rows,
        parallel_registered_devices, profile_bounds, profile_counter_rows,
        pv_resource_comparison, serialize,
    )
    import sqlite3
    from .solar_resource import optimization_parameters,hourly_potential
    from .pv_profile import arguments
    day,period=energy_profile_request()
    try:
        if day.year<2025:raise ValueError("year")
        params=optimization_parameters(arguments(request.args))
    except (OSError,ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри сценарію PV")
    buckets=profile_bounds(day,period)
    lo=int(buckets[0][0].replace(tzinfo=timezone.utc).timestamp())
    hi=int(buckets[-1][1].replace(tzinfo=timezone.utc).timestamp())
    cutoff=datetime.now(timezone.utc).replace(tzinfo=None) if request.args.get("coverage")=="completed-v1" else None
    resource_state="available"
    try:potential=hourly_potential(lo,hi,params)
    except (OSError,ValueError,sqlite3.Error,KeyError):
        if cutoff is None:return jsonify({"state":"unavailable","buckets":[]})
        potential={}
        resource_state="unavailable"
    # Geometry plane IDs are not physical device IDs.
    from .pv_profile import load_topology,inverter_potential
    try:
        topology=load_topology()
        if topology is not None:
            if request.args.get("basis")!="geometry_plane":
                abort(400,description="Потрібна явна геометрична модель PV")
            params,potential=inverter_potential(topology,params,potential)
        elif request.args.get("basis")=="geometry_plane":
            abort(400,description="Фізична топологія PV не налаштована")
    except (OSError,ValueError,TypeError,KeyError):
        abort(400,description="Для порівняння потрібні паспортні DC потужності площин без AC-лімітів площин")
    devices=parallel_registered_devices()
    counters={}
    read=hourly_counter_rows if period=="day" else profile_counter_rows
    for d in devices:
        # Scheduled boundary reads land 0-15 s after the hour: accept them.
        for r in read(d["id"],["pv_energy_total"],buckets,tolerance=COUNTER_BOUNDARY_TOLERANCE):
            counters[(d["id"],int(r["bucket"]))]=r
    return jsonify(serialize({"period":period,"date":day.date().isoformat(),
        **({"resource_state":resource_state} if cutoff is not None else {}),
        **pv_resource_comparison(buckets,devices,counters,potential,params,cutoff=cutoff,tolerance=COUNTER_BOUNDARY_TOLERANCE)}))

def solar_pv_topology_history():
    """Fixed installed-topology reference; separate from editable scenarios."""
    from .app import (
        COUNTER_BOUNDARY_TOLERANCE, LOGGER, datetime, energy_profile_request,
        hourly_counter_batch_rows, parallel_registered_devices, profile_bounds,
        pv_resource_comparison, serialize,
    )
    import sqlite3
    from . import pv_topology_forecast as tf, pv_profile as pv, solar_forecast as weather
    day,period=energy_profile_request()
    if period!="day" or day.year<2025:
        abort(400,description="Фізична модель PV: лише доба від 2025 року")
    buckets=profile_bounds(day,"day")
    cutoff=datetime.now(timezone.utc).replace(tzinfo=None)
    completed=[b for b in buckets if b[1]<=cutoff]
    base={"date":day.date().isoformat(),"period":"day","calendar_hours":len(buckets),
          "completed_hours":len(completed),"future_or_ongoing_hours":len(buckets)-len(completed),
          "model_basis":"physical_topology","physical_boundary_verified":False,
          "actual_mppt_energy_verified":False,"archive_provenance_verified":False,
          "provider_requests":False}
    if not completed:
        return jsonify({**base,"state":"unavailable","reason":"no_completed_hours","hours":[],"tracker_summary":[]})
    lo=int(completed[0][0].replace(tzinfo=timezone.utc).timestamp())
    hi=int(completed[-1][1].replace(tzinfo=timezone.utc).timestamp())
    try:
        topology,profile,site=pv.load_topology(),pv.load(),weather.load_config()
        if topology is None or profile is None or site is None:
            return jsonify({**base,"state":"unavailable","reason":"configuration_missing","hours":[],"tracker_summary":[]})
        report=tf.historical_model(topology,profile,site,lo,hi)
    except (OSError,ValueError,TypeError,sqlite3.Error,KeyError,ArithmeticError):
        return jsonify({**base,"state":"unavailable","reason":"resource_or_configuration_invalid","hours":[],"tracker_summary":[]})
    # Preserve per-inverter counter comparison separately from DC model.
    # No estimated MPPT energy is ever relabelled as measured output.
    comparison=None
    if report["state"]=="available":
        summary=pv.topology_summary(topology)
        params={"arrays":[{"slot":a["slot"],"kwp":a["kwp"]} for a in summary["inverters"]],
                "thermal":True,"basis":"physical_inverter","power_scope":"dc_pv_potential"}
        potential={}
        for h in report["hours"]:
            if h["state"]!="available":continue
            stamp=int(datetime.fromisoformat(h["start_utc"].replace("Z","+00:00")).timestamp())
            planes={p["plane"]:p["poa_wh_m2"] for p in h["planes"]}
            potential[stamp]={}
            for inv in h["inverters"]:
                slot=inv["slot"];kwp=params["arrays"][slot-1]["kwp"]
                poa=sum(planes[t["plane"]]*t["kwp"] for t in h["trackers"] if t["slot"]==slot)/kwp
                energy=inv["estimated_kwh"]
                potential[stamp][slot]={"poa_wh_m2":poa,"specific_kwh_kwp":energy/kwp,"scenario_kwh":energy}
        try:
            devices=parallel_registered_devices()
            counters={}
            for r in hourly_counter_batch_rows([(d["id"],["pv_energy_total"]) for d in devices],completed,tolerance=COUNTER_BOUNDARY_TOLERANCE):
                counters[(r["device_id"],int(r["bucket"]))]=r
            comparison=pv_resource_comparison(completed,devices,counters,potential,params,cutoff=cutoff,tolerance=COUNTER_BOUNDARY_TOLERANCE)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Physical PV historical counter comparison unavailable")
    return jsonify(serialize({**base,**report,"counter_comparison":comparison}))

def solar_poa_multiyear():
    import sqlite3
    from .solar_resource import optimization_parameters,multiyear_optimization
    try:
        raw=request.args.get("years","")
        if not re.fullmatch(r"[0-9]{4}(?:,[0-9]{4}){1,2}",raw):
            raise ValueError("Invalid years")
        years=list(map(int,raw.split(",")))
        if years!=sorted(set(years)) or not all(2025<=y<=2100 for y in years):
            raise ValueError("Invalid years")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри багаторічної оптимізації")
    try:
        return jsonify(multiyear_optimization(years,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","arrays":[]})

def solar_poa_compare():
    import sqlite3
    from .solar_resource import optimization_parameters,matched_year_report
    try:
        first=request.args.get("year","")
        second=request.args.get("compare_year","")
        if not re.fullmatch(r"[0-9]{4}",first) or not re.fullmatch(r"[0-9]{4}",second):
            raise ValueError("Invalid comparison years")
        years=int(first),int(second)
        if not all(2025<=y<=2100 for y in years) or years[0]==years[1]:
            raise ValueError("Invalid comparison years")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри міжрічного порівняння")
    try:
        return jsonify(matched_year_report(*years,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","years":list(years)})

def independent_pv_forecast_accuracy():
    from .app import (
        COUNTER_BOUNDARY_TOLERANCE, datetime, energy_profile_request, hourly_counter_rows,
        parallel_registered_devices, profile_bounds, pv_forecast_accuracy_report, serialize,
    )
    from .pv_forecast import forecast_history_details,LEAD_BANDS
    day,period=energy_profile_request()
    if period!="day":abort(400,description="Оцінка прогнозу: лише доба")
    now=datetime.now(timezone.utc).timestamp()
    lead_band=request.args.get("lead_band","all")
    if lead_band not in LEAD_BANDS:abort(400,description="Некоректний горизонт прогнозу")
    days=request.args.get("days","1")
    if days not in ("1","7"):abort(400,description="Оцінка прогнозу: 1 або 7 діб")
    days=int(days)
    first=day-timedelta(days=days-1)
    state,predictions,diagnostics=forecast_history_details(now,lead_band=lead_band)
    buckets=[b for i in range(days) for b in profile_bounds(first+timedelta(days=i),"day")]
    devices=parallel_registered_devices() if predictions else []
    counters={}
    if any((slot,int(lo.replace(tzinfo=timezone.utc).timestamp())) in predictions for slot in (1,2) for lo,_,_,_ in buckets):
        for d in devices:
            for r in hourly_counter_rows(d["id"],["pv_energy_total"],buckets,tolerance=COUNTER_BOUNDARY_TOLERANCE):
                counters[(d["id"],int(r["bucket"]))]=r
    from .solar_forecast import load_config as load_site_config
    try:
        site=load_site_config()
        location=(site["latitude"],site["longitude"]) if site else None
    except (OSError,ValueError,TypeError,KeyError):
        location=None
    report=pv_forecast_accuracy_report(buckets,devices,counters,predictions,now,lead_band,diagnostics,location,COUNTER_BOUNDARY_TOLERANCE)
    return jsonify(serialize({"date":day.date().isoformat(),"from_date":first.date().isoformat(),
        "days":days,"history_state":state,"history_diagnostics":diagnostics,**report}))

def forecast_archive_day():
    """One Kyiv day: archived forecast issued in advance beside measured PV.

    Forecast per hour: completed hours use the latest issue made at least
    lead hours before the hour; other hours the latest issue so far. Fact:
    pv_energy_total per inverter between the scheduled boundary reads (within
    COUNTER_BOUNDARY_TOLERANCE after each hour). Reasons are reported per hour
    so the page can say why an hour has no fact (no reads: link or power gap).
    """
    from .app import (
        COUNTER_BOUNDARY_TOLERANCE, LOGGER, datetime, energy_profile_request, hourly_counter_rows,
        parallel_registered_devices, profile_bounds, profile_reading, counter_window,
        counter_window_complete, serialize,
    )
    import sqlite3
    from . import forecast_archive
    day,period=energy_profile_request()
    if period!="day":abort(400,description="Архів прогнозу: лише доба")
    lead=request.args.get("lead","3")
    if lead not in ("1","3","6","12","24"):abort(400,description="Некоректний горизонт прогнозу")
    lead=int(lead)
    now=datetime.now(timezone.utc).timestamp()
    buckets=profile_bounds(day,"day")
    starts=[int(lo.replace(tzinfo=timezone.utc).timestamp()) for lo,_,_,_ in buckets]
    try:
        archive=forecast_archive.day_forecasts(starts,now,lead)
    except (OSError,ValueError,sqlite3.Error):
        archive={"state":"unavailable","hours":{}}
    devices=[]
    counters={}
    counter_state="available"
    completed=[(i,b) for i,b in enumerate(buckets) if b[1].replace(tzinfo=timezone.utc).timestamp()<=now]
    if completed:
        try:
            devices=parallel_registered_devices()
            for d in devices:
                for r in hourly_counter_rows(d["id"],["pv_energy_total"],buckets,tolerance=COUNTER_BOUNDARY_TOLERANCE):
                    counters[(d["id"],int(r["bucket"]))]=r
        except (pymysql.MySQLError,ValueError,TimeoutError) as exc:
            LOGGER.warning("Forecast archive counter read unavailable: %s",type(exc).__name__)
            counter_state="unavailable"
    slots={d["slot_no"]:d["id"] for d in devices}
    nasa={}
    nasa_state="not_imported"
    try:
        from .weather_history import report as nasa_report
        history=nasa_report(day.date(),"day")
        nasa_state=history.get("state","unavailable")
        for b in history.get("buckets",[]):
            if b.get("temperature_c") is not None or b.get("ghi_wh_m2") is not None:
                nasa[forecast_archive.stamp_of(b["start"])]={"temperature_c":b.get("temperature_c"),"ghi_wh_m2":b.get("ghi_wh_m2"),
                    "precipitation_mm":b.get("precipitation_mm"),"wind_ms":b.get("wind_ms")}
    except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):
        nasa_state="unavailable"
    hours=[]
    totals={"matched_hours":0,"forecast_kwh":0.,"actual_kwh":0.}
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        start=starts[i]
        end=start+3600
        state="completed" if end<=now else "ongoing" if start<=now else "future"
        chosen=archive.get("hours",{}).get(start) or {}
        pv=chosen.get("pv") or {}
        actual={}
        for slot in (1,2):
            entry={"kwh":None,"status":state if state!="completed" else "missing","boundary_offsets_seconds":None}
            if state=="completed":
                if counter_state!="available":entry["status"]="unavailable"
                elif slot not in slots:entry["status"]="device_unregistered"
                else:
                    reading=profile_reading(counters.get((slots[slot],i)),lo,hi,COUNTER_BOUNDARY_TOLERANCE)
                    window=counter_window(reading)
                    if reading["status"]=="full" and counter_window_complete(window,lo,hi,COUNTER_BOUNDARY_TOLERANCE):
                        entry.update(kwh=float(window[2]),status="full",boundary_offsets_seconds=reading.get("boundary_offsets_seconds"))
                    else:
                        entry["status"]=reading["status"] if reading["status"]!="full" else "invalid_window"
            actual[str(slot)]=entry
        forecast_parts=[(pv.get(s) or {}).get("forecast_kwh") for s in (1,2)]
        forecast_kwh=sum(forecast_parts) if all(v is not None for v in forecast_parts) else None
        actual_parts=[actual[str(s)]["kwh"] for s in (1,2)]
        actual_kwh=sum(actual_parts) if all(v is not None for v in actual_parts) else None
        if forecast_kwh is not None and actual_kwh is not None and chosen.get("selection")=="prior_lead":
            totals["matched_hours"]+=1;totals["forecast_kwh"]+=forecast_kwh;totals["actual_kwh"]+=actual_kwh
        hours.append({"start":lo,"end":hi,"label":label,"local_key":local_key,"state":state,
                      "selection":chosen.get("selection"),
                      "forecast":{str(s):pv.get(s) for s in (1,2)},"forecast_kwh":forecast_kwh,
                      "actual":actual,"actual_kwh":actual_kwh,
                      "pv_weather":chosen.get("pv_weather"),"met":chosen.get("met"),"nasa":nasa.get(start)})
    n=totals["matched_hours"]
    errors=[abs(h["forecast_kwh"]-h["actual_kwh"]) for h in hours
            if h["forecast_kwh"] is not None and h["actual_kwh"] is not None and h["selection"]=="prior_lead"]
    summary={"matched_hours":n,"forecast_kwh":totals["forecast_kwh"] if n else None,"actual_kwh":totals["actual_kwh"] if n else None,
             "mae_kwh":sum(errors)/n if n else None,
             "wape_pct":100*sum(errors)/totals["actual_kwh"] if n and totals["actual_kwh"]>0 else None}
    meta={k:v for k,v in archive.items() if k!="hours"}
    return jsonify(serialize({"date":day.date().isoformat(),"timezone":"Europe/Kyiv","min_lead_hours":lead,
        "boundary_tolerance_seconds":COUNTER_BOUNDARY_TOLERANCE.total_seconds(),
        "archive":meta,"counter_state":counter_state,"nasa_state":nasa_state,
        "summary":summary,"hours":hours,"archive_provenance_verified":False}))

def independent_pv_forecast():
    from .pv_forecast import forecast, peek_forecast
    if request.args.get("cached") == "1":
        # Overview consumes only the existing scheduled publication; no provider
        # refresh, cache lock or cache write is allowed on this request.
        result = peek_forecast()
        return jsonify({**result, "arrays": result.get("arrays", [])})
    return jsonify(forecast())

def solar_forecast():
    from .solar_forecast import forecast
    return jsonify(forecast())

def history_range():
    """Bounded historical export, preserving the selected Deye device."""
    from .app import (
        FIELD_HISTORY_KEYS, LOGGER, MAX_HISTORY, chart_payload, checked_key, checked_utc,
        compact_common_history, field_history_device, field_history_payload, one, open_db,
        parallel_registered_devices, rows, selected_overview_device_id, serialize, timed_stage,
    )
    key = checked_key()
    start = checked_utc("start")
    end = checked_utc("end")
    seconds = (end-start).total_seconds()
    if seconds <= 0 or seconds > 31*86400:
        abort(400, description="Діапазон має бути 1 секунда — 31 доба")
    if request.args.get("net")=="1" and request.args.get("method")=="paired-v1":
        from .paired_history import load_history as load_paired_history, MAX_WINDOW
        if key not in ("pv_power","battery_power","grid_power","load_power","battery_soc"):
            abort(400,description="Непідтримуваний парний показник")
        if end-start>MAX_WINDOW or any(request.args.get(k) for k in ("device","around","before")):
            abort(400,description="Парний архів: до 10 хвилин, без вибору пристрою")
        try:
            report=load_paired_history(open_db,parallel_registered_devices(),start,end)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Paired history unavailable")
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "points":[],"aggregation_verified":False,"physical_loss_verified":False}
        return jsonify(serialize({"data_source":"mysql","signal_key":key,
                                  "scope":"physical_paired_history",**report}))
    if request.args.get("net")=="1":
        from .common_power_history import load_history, MAX_WINDOW
        if key not in ("pv_power","battery_power","grid_power","load_power"):
            abort(400,description="Непідтримуваний спільний показник")
        if end-start>MAX_WINDOW or any(request.args.get(k) for k in ("device","around","before")):
            abort(400,description="Спільний архів: до 25 годин, без вибору окремого пристрою")
        minute_grid=request.args.get("grid")=="utc1"
        if minute_grid and (request.args.get("method")!="aligned-v1" or end-start>timedelta(hours=24)):
            abort(400,description="Хвилинна сітка: лише вирівняна історія, до 24 годин")
        try:
            if request.args.get("method")=="aligned-v1":
                devices=parallel_registered_devices()
                def live(lo,hi):
                    return load_history(open_db,devices,lo,hi,aligned=True)
                report=None
                cache_file=os.environ.get("RAKURS_HISTORY_CACHE_FILE")
                if minute_grid:
                    # One-minute buckets are calculated live; the cache holds 5-minute buckets only.
                    report=load_history(open_db,devices,start,end,aligned=True,utc_grid=True,bucket_seconds=60)
                elif cache_file:
                    from .history_cache import cached_report,replay_events
                    report=cached_report(cache_file,live,start,end,
                                         one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"],
                                         utc_grid=request.args.get("grid")=="utc5",
                                         replay_probe=lambda a,b,t:replay_events(open_db,a,b,t))
                if report is None:
                    # A cache miss must preserve the requested UTC grid, too.
                    report=(load_history(open_db,devices,start,end,aligned=True,utc_grid=True)
                            if request.args.get("grid")=="utc5" else live(start,end))
            else:
                report=load_history(open_db,parallel_registered_devices(),start,end)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common power history unavailable")
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "buckets":[],"estimated":True,"aggregation_verified":False,
                    "physical_loss_verified":False}
        payload=serialize({"data_source":"mysql","signal_key":key,
                           "scope":"common_eight_stream_history",**report})
        if request.args.get("method")=="aligned-v1" and request.args.get("format")=="common-compact-v1":
            payload=timed_stage("commonpack",compact_common_history,payload)
        return jsonify(payload)
    timeline = request.args.get("purpose") == "state-timeline-v1"
    if timeline and (seconds > 7*86400+0.001 or request.args.get("around") or request.args.get("resolution") or request.args.get("net")):
        abort(400,description="Історія станів: сирі записи, до 7 діб")
    page_size = 5000 if timeline else MAX_HISTORY
    around=checked_utc("around") if request.args.get("around") else None
    before=checked_utc("before") if request.args.get("before") else None
    if before is not None and not start<before<=end:
        abort(400,description="Некоректний курсор архіву")
    if around is not None and (before is not None or not start<=around<=end):
        abort(400,description="Некоректний центр архіву")
    if key in FIELD_HISTORY_KEYS:
        return jsonify({"data_source":"mysql",**field_history_payload(
            field_history_device(),key,start,end,auto=request.args.get("resolution")=="auto" and before is None,
            before=before,around=around,page_size=page_size)})
    selected = selected_overview_device_id()
    if selected is None:
        return jsonify({"data_source":"mysql","signal_key":key,
                        "points":[],"truncated":False})
    if around is not None:
        at = around
        sql = ("SELECT m.observed_at_utc,m.value_decimal,m.quality,s.unit,m.ingest_source FROM rakurs_samples m FORCE INDEX (PRIMARY) "
               "JOIN rakurs_signals s ON s.id=m.signal_id WHERE m.device_id=%s AND s.signal_key=%s ")
        preceding = rows(sql+"AND m.observed_at_utc BETWEEN %s AND %s AND m.observed_at_utc<=%s "
                         "ORDER BY m.observed_at_utc DESC LIMIT 4",(selected,key,start,end,at))
        following = rows(sql+"AND m.observed_at_utc BETWEEN %s AND %s AND m.observed_at_utc>%s "
                         "ORDER BY m.observed_at_utc LIMIT 3",(selected,key,start,end,at))
        return jsonify({"data_source":"mysql","signal_key":key,"primary_device_id":selected,
                        "start":serialize(start),"end":serialize(end),"resolution":"raw_neighbors",
                        "points":serialize(preceding[::-1]+following)})
    if request.args.get("resolution") == "auto" and before is None:
        return jsonify({"data_source":"mysql","signal_key":key,"primary_device_id":selected,
                        **chart_payload(selected,key,start,end)})
    data=rows(
        "SELECT m.observed_at_utc,m.value_decimal,m.raw_value,m.quality,s.unit,m.ingest_source "
        "FROM rakurs_samples AS m FORCE INDEX (PRIMARY) "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        "AND m.observed_at_utc >= %s AND m.observed_at_utc <= %s "
        + ("AND m.observed_at_utc < %s " if before is not None else "") +
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (selected,key,start,end)+((before,) if before is not None else ())+(page_size+1,))
    truncated=len(data)>page_size
    result=data[:page_size]
    result.reverse()
    return jsonify({"data_source":"mysql","signal_key":key,
                    "points":serialize(result),"truncated":truncated,
                    "next_before":serialize(result[0]["observed_at_utc"]) if truncated and result else None,
                    "primary_device_id":selected,
                    "start":serialize(start),"end":serialize(end)})


blueprint.add_url_rule(
    "/api/v1/solar/calendar",
    endpoint="solar_calendar",
    view_func=solar_calendar,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/status",
    endpoint="weather_source_status",
    view_func=weather_source_status,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/history",
    endpoint="weather_history",
    view_func=weather_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/solar",
    endpoint="solar_resource",
    view_func=solar_resource,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/pv-profile",
    endpoint="pv_engineering_profile",
    view_func=pv_engineering_profile,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/poa",
    endpoint="solar_poa",
    view_func=solar_poa,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/poa/optimize",
    endpoint="solar_poa_optimize",
    view_func=solar_poa_optimize,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/pv-comparison",
    endpoint="solar_pv_comparison",
    view_func=solar_pv_comparison,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/pv-topology-history",
    endpoint="solar_pv_topology_history",
    view_func=solar_pv_topology_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/poa/multiyear",
    endpoint="solar_poa_multiyear",
    view_func=solar_poa_multiyear,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/poa/compare",
    endpoint="solar_poa_compare",
    view_func=solar_poa_compare,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/pv-forecast/accuracy",
    endpoint="independent_pv_forecast_accuracy",
    view_func=independent_pv_forecast_accuracy,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/forecast-archive",
    endpoint="forecast_archive_day",
    view_func=forecast_archive_day,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/weather/pv-forecast",
    endpoint="independent_pv_forecast",
    view_func=independent_pv_forecast,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/solar-forecast",
    endpoint="solar_forecast",
    view_func=solar_forecast,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/history/range",
    endpoint="history_range",
    view_func=history_range,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
