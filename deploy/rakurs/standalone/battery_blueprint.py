"""Battery-domain Blueprint for read-only API handlers."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pymysql
from flask import Blueprint, abort, jsonify, request


blueprint = Blueprint("rakurs_battery_api", __name__)


def daily_charge_cycles(one, device_id, daily, total):
    """Passport cycles for today's charge = battery_charge_total (p3_0128) now minus at Kyiv midnight.

    The device's own daily register stays out of the figure; with no baseline the card is missing.
    """
    from .counter_estimates import day_start_for, kyiv_day_start
    base = dict(daily or {"key": "p3_0130", "unit": "cycles"})
    missing = {**{k: base.get(k) for k in ("key", "unit", "per_inverter_only", "shared_battery_bank")},
               "state": "missing", "source": "total_counter_delta_from_midnight"}
    nominal = base.get("base_kwh") or (total or {}).get("base_kwh")
    if not total or total.get("state") != "available" or not nominal:
        return missing
    try:
        stamp = total["observed_at_utc"]
        observed = stamp if isinstance(stamp, datetime) else datetime.fromisoformat(str(stamp))
        observed = observed.replace(tzinfo=None)
        start = day_start_for(one, device_id, "battery_charge_total", observed)
        if not start or start["kyiv_day"] != kyiv_day_start(observed)[1]:
            return missing
        charge = Decimal(str(total["charge_kwh"])) - Decimal(start["value"])
    except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError):
        return missing
    if not charge.is_finite() or charge < 0:
        return missing
    return {**base, "state": "available", "source": "total_counter_delta_from_midnight",
            "charge_kwh": round(float(charge), 3), "cycles": round(float(charge) / float(nominal), 4), "base_kwh": float(nominal),
            "charge_field": "p3_0128", "observed_at_utc": stamp, "kyiv_day": start["kyiv_day"], "day_start": start,
            "device_daily_register_kwh": base.get("charge_kwh")}


def battery_engineering_profile():
    from .battery_profile import public_profile
    from .app import latest_modbus_fields, modbus_derived_summary, one, parallel_registered_devices, serialize
    result = public_profile()
    if isinstance(result, dict) and result.get("state") == "configured":
        try:
            devices = [
                d for d in parallel_registered_devices()
                if d.get("kind") == "inverter"
                and d.get("member_verified") == 1
                and d.get("transport_verified") == 1
                and d.get("slot_no") in (1, 2)
            ]
            slots = {}
            for d in sorted(devices, key=lambda x: x["slot_no"]):
                recs = latest_modbus_fields(d["id"], field_keys=("p3_0126", "p3_0128"))
                bat = modbus_derived_summary(recs, d, profile=result).get("battery", {})
                # Deye's own daily charge register (p3_0126) is cleared by the inverter during the day
                # (slave Deye No.2, since 2026-12-23): today's charge is the total since Kyiv midnight.
                bat = dict(bat, p3_0130=daily_charge_cycles(one, d["id"], bat.get("p3_0130"), bat.get("p3_0131")))
                if bat.get("p3_0130", {}).get("state") == "available" or bat.get("p3_0131", {}).get("state") == "available":
                    slots[str(d["slot_no"])] = {
                        "p3_0130": bat.get("p3_0130"),
                        "p3_0131": bat.get("p3_0131"),
                    }
            if slots:
                base_kwh = float(result["profile"]["nominal_kwh"])
                c1 = slots.get("1", {}).get("p3_0130")
                c2 = slots.get("2", {}).get("p3_0130")
                shared_today = None
                if (c1 and c1.get("state") == "available" and c2 and c2.get("state") == "available" and base_kwh > 0
                        and c1.get("kyiv_day") == c2.get("kyiv_day")):
                    sum_chg = round(float(c1["charge_kwh"]) + float(c2["charge_kwh"]), 3)
                    shared_today = {
                        "state": "available",
                        "kyiv_day": c1.get("kyiv_day"),
                        "source": "total_counter_delta_from_midnight",
                        "charge_kwh": sum_chg,
                        "d1_charge_kwh": c1["charge_kwh"],
                        "d2_charge_kwh": c2["charge_kwh"],
                        "base_kwh": base_kwh,
                        "cycles": round(sum_chg / base_kwh, 4),
                    }
                result = dict(
                    result,
                    derived_cycles={
                        "method": "battery_passport_cycles_v1",
                        "base_kwh": base_kwh,
                        "actual_capacity_verified": False,
                        "aggregation_verified": False,
                        "shared_today": shared_today,
                        "slots": slots,
                    },
                )
        except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError, RuntimeError, OSError):
            pass
    return jsonify(serialize(result))


def battery_paired_day():
    from .archive_integrity import channel_day
    from .app import LOGGER, conn, parallel_registered_devices, serialize
    from flask import request

    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу для статистики АКБ")
    try:
        report = channel_day(
            conn(),
            parallel_registered_devices(),
            day,
            battery=True,
        )
        return jsonify(serialize({"data_source": "mysql", **report}))
    except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError):
        LOGGER.warning("Paired battery day unavailable")
        return jsonify({
            "state": "unavailable",
            "reason": "archive_read_or_budget_unavailable",
        })


def bms_report_history():
    from decimal import Decimal
    import re
    from flask import abort, jsonify, request
    from .app import bms_archive_master, checked_utc, rows, serialize
    """Exact stored MASTER reports; no inferred transitions, alarm meanings or SOH."""
    master=bms_archive_master()
    start,end=checked_utc("start"),checked_utc("end")
    if not 0 < (end-start).total_seconds() <= 25*3600:
        abort(400,description="Оберіть інтервал до 25 годин")
    field=request.args.get("field","")
    if field not in ("p3_0122","p3_0123","p3_0161"):
        abort(400,description="Непідтримуваний звіт")
    address={"p3_0122":220,"p3_0123":221,"p3_0161":592}[field]
    # Fetch a bounded, newest-first sample inventory. Rejected samples are
    # retained as gaps, rather than carrying an earlier valid word forward.
    limit=12000
    data=rows(
        "SELECT /*+ MAX_EXECUTION_TIME(2500) */ m.observed_at_utc,m.value_decimal,m.value_text,"
        "e.frame_id,e.poll_id,e.mapping_revision,"
        "CASE WHEN m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
        "AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) AND e.signal_id <=> b.signal_id "
        "AND p.slave_id=%s AND p.transport IN ('gateway','modbus-tcp') "
        "AND p.status='complete' AND p.quality='good' AND p.request_count=p.response_count "
        "AND p.response_count>0 AND p.exception_count=0 "
        "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') AND fp.poll_id IS NOT NULL "
        "AND f.status='ok' AND f.function_code=3 AND f.captured_at_utc=m.observed_at_utc "
        "AND f.start_address<=%s AND f.start_address+f.requested_count>%s "
        "THEN 1 ELSE 0 END AS verified "
        "FROM rakurs_modbus_fields k STRAIGHT_JOIN rakurs_decoder_bindings b "
        "ON b.field_id=k.id AND b.device_id=%s AND b.enabled=1 AND b.function_code=3 "
        "AND b.start_address=%s AND b.word_count=1 AND b.serial_number=%s "
        "STRAIGHT_JOIN rakurs_modbus_field_samples m FORCE INDEX (PRIMARY) "
        "ON m.device_id=b.device_id AND m.field_id=b.field_id "
        "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id AND e.field_id=m.field_id "
        "AND e.observed_at_utc=m.observed_at_utc "
        "LEFT JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id AND f.device_id=e.device_id "
        "LEFT JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE k.field_key=%s AND (%s<>592 OR k.unit='Ah') AND m.observed_at_utc>=%s AND m.observed_at_utc<%s "
        "AND m.observed_at_utc<=UTC_TIMESTAMP(6) ORDER BY m.observed_at_utc DESC LIMIT %s",
        (master["modbus_address"],address,address,master["id"],address,master["serial_number"],field,address,start,end,limit+1))
    truncated=len(data)>limit
    points=[]
    rejected=0
    for r in reversed(data[:limit]):
        value=None
        if r["verified"]:
            try:
                if field=="p3_0161":
                    v=Decimal(str(r["value_decimal"]))
                    if v.is_finite() and 0<=v<=65535 and v==v.to_integral_value():value=int(v)
                else:
                    raw=str(r["value_text"] or "")
                    if re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{4}",raw):
                        value=int(raw,16)
            except (ValueError,ArithmeticError,TypeError):
                pass
        if value is None:rejected+=1
        points.append({"observed_at_utc":r["observed_at_utc"],"value_decimal":value,
                       "quality":"good" if value is not None else "missing",
                       "frame_id":r["frame_id"] if value is not None else None,
                       "poll_id":r["poll_id"] if value is not None else None,
                       "mapping_revision":r["mapping_revision"] if value is not None else None})
    # Render bounded actual observations: first/last, code changes and rejected
    # boundaries. Full samples are exported; a code is not an alarm diagnosis.
    return jsonify(serialize(dict(method="bms_report_history_v1",source_slot=1,device_key=master["device_key"],
        field=field,address=address,unit="А·год" if field=="p3_0161" else "",
        start=start,end=end,points=points,observed=len(points),rejected=rejected,truncated=truncated,
        physical_meaning_verified=False,control_commands=False)))


def battery_analytics():
    from .app import (
        BATTERY_COUNTERS, COUNTER_BOUNDARY_TOLERANCE, LOGGER, battery_analytics_report, battery_counter_comparison,
        battery_period_rollup_view, battery_sample_rows, energy_profile_request,
        hourly_battery_sample_rows, hourly_counter_rows, open_db, parallel_registered_devices,
        profile_bounds, profile_counter_rows, serialize,
    )
    day,period=energy_profile_request()
    raw=request.args.get("capacity_kwh","")
    try:
        capacity=Decimal(raw) if raw else None
        if capacity is not None and (not capacity.is_finite() or not Decimal("0.01")<=capacity<=Decimal(10000)):
            raise ValueError("capacity")
    except (ValueError,ArithmeticError):
        abort(400,description="Некоректна ємність АКБ")
    buckets=profile_bounds(day,period)
    devices=parallel_registered_devices()
    if request.args.get("rollup_only")=="1":
        if period not in ("month","year"):
            abort(400,description="Добовий Rollup-звіт доступний лише для місяця або року")
        return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity)))
    primary=next((d for d in devices if d["slot_no"]==1),None)
    counters={}
    samples={}
    branch=request.args.get("method")=="branch-calendar-v1"
    counter_read=hourly_counter_rows if period=="day" else profile_counter_rows
    # Hourly boundary reads come shortly after the hour, never exactly on it.
    tolerance=COUNTER_BOUNDARY_TOLERANCE if period=="day" else None
    try:
        if primary:
            sample_read=hourly_battery_sample_rows if period=="day" else battery_sample_rows
            if not branch:counters={(int(r["bucket"]),r["signal_key"]):r for r in counter_read(primary["id"],BATTERY_COUNTERS,buckets,tolerance=tolerance)}
            samples={(int(r["bucket"]),r["signal_key"]):r for r in sample_read(primary["id"],buckets)}
    except (TimeoutError,pymysql.MySQLError):
        if branch and period!="day" and request.args.get("net")=="1":
            return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity,"statistics_unavailable")))
        raise
    report=battery_analytics_report(buckets,counters,samples,capacity,primary["device_key"] if primary else None,tolerance)
    if branch:
        from . import counter_estimates as ce
        from .counter_calendar import hourly_windows,battery_branch_calendar
        try:
            hours=hourly_windows(buckets)
            cutoff,estimates,errors=ce.load_estimates(open_db,None,devices,
                [(slot,k) for slot in (1,2) for k in BATTERY_COUNTERS],hours)
            gross=battery_branch_calendar(buckets,estimates,errors,capacity,cutoff=cutoff)
            gross["summary"]["statistics"]=report["summary"]["statistics"]
            gross["statistics_source_slot"]=1
            gross["statistics_source"]=report["source"]
            for b,stats in zip(gross["buckets"],report["buckets"]):b["statistics"]=stats["statistics"]
            report=gross
        except (TimeoutError,pymysql.MySQLError):
            LOGGER.warning("Branch battery counter report unavailable")
            if period!="day" and request.args.get("net")=="1":
                return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity,"counter_unavailable")))
            return jsonify({"state":"unavailable","counter_scope":"branch_gross_sum","buckets":[],"aggregation_verified":False})
    elif request.args.get("compare")=="1":
        secondary=next((d for d in devices if d["slot_no"]==2 and primary
                        and d["id"]!=primary["id"]),None)
        other=None
        if secondary:
            other_counters={(int(r["bucket"]),r["signal_key"]):r
                            for r in counter_read(secondary["id"],BATTERY_COUNTERS,buckets,tolerance=tolerance)}
            other=battery_analytics_report(buckets,other_counters,{},None,secondary["device_key"],tolerance)
            other["source_slot"]=2
        report["counter_comparison"]=battery_counter_comparison(report,other)
    if request.args.get("net")=="battery-v1":
        from .energy_net_analytics import load_day
        try:
            if period!="day":
                report["battery_net_estimate"]={"state":"unavailable","reason":"daily_window_required",
                                               "method":"battery_two_branch_net_v1"}
            else:
                report["battery_net_estimate"]=load_day(open_db,devices,buckets[0][0],buckets[-1][1],
                                                         capacity,battery_only=True,
                                                         counter_hours=report["buckets"] if branch else None)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Independent battery estimate unavailable")
            report["battery_net_estimate"]={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                                           "method":"battery_two_branch_net_v1"}
    if request.args.get("net")=="1":
        from .energy_net_analytics import load_day, unavailable
        try:
            if period=="day":
                report["common_energy_estimate"]=load_day(
                    open_db,devices,buckets[0][0],buckets[-1][1],capacity)
            else:
                from .energy_period_api import load_period
                report["common_energy_estimate"]=load_period(
                    open_db,devices,day.date(),period,capacity)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common energy estimate unavailable")
            report["common_energy_estimate"]=unavailable("archive_read_or_budget_unavailable")
    report["capacity_basis"]="explicit_soc_0_100_scenario" if capacity is not None else None
    return jsonify(serialize({"period":period,"date":day.date().isoformat(),**report}))



# Advisory-only planning. No settings changes, live control or implicit forecast.
def battery_night_plan():
    from .app import (
        NIGHT_MIN_HISTORY, energy_profile_request, night_history_bounds, night_history_profile, night_plan,
        open_db, parallel_registered_devices, profile_bounds, serialize, tou_archive_report,
    )
    import math
    from .pv_forecast import peek_forecast, planning_energy
    day,period=energy_profile_request()
    site=request.args.get("method")=="site-plan-v1"
    def number(key,lo,hi,default=None):
        v=float(request.args.get(key,default))
        if not math.isfinite(v) or not lo<=v<=hi:raise ValueError(key)
        return v
    try:
        if period!="day":raise ValueError("period")
        params={"capacity_kwh":number("capacity_kwh",.01,10000),
                "initial_soc":number("initial_soc",0,100),"reserve_soc":number("reserve_soc",0,100),
                "charge_efficiency":number("charge_efficiency",.5,1,.95),
                "discharge_efficiency":number("discharge_efficiency",.5,1,.95),
                "grid_charge_kw":number("grid_charge_kw",0,40 if site else 1000),"charge_hours":number("charge_hours",0,24),
                "load_factor":number("load_factor",1,3,1.2),"start_hour":number("start_hour",0,23,6)}
        if params["start_hour"]%1:raise ValueError("start_hour")
        mode=request.args.get("pv_mode","zero")
        if mode not in (("zero","manual","cached","hourly") if site else ("zero","manual","cached")):raise ValueError("pv_mode")
        params["pv_mode"]=mode
        zone=ZoneInfo("Europe/Kyiv")
        buckets=[b for b in profile_bounds(day,"day") if b[0].replace(tzinfo=timezone.utc).astimezone(zone).hour>=params["start_hour"]]
        if site:
            horizon=number("horizon_hours",1,48,24)
            history_days=number("history_days",7,30,7)
            if horizon%1 or history_days not in (7,14,30):raise ValueError("planning window")
            params.update(horizon_hours=int(horizon),history_days=int(history_days),
                battery_charge_limit_kw=number("battery_charge_limit_kw",0,40),
                battery_discharge_limit_kw=number("battery_discharge_limit_kw",0,40),
                pv_dc_to_ac_efficiency=number("pv_dc_to_ac_efficiency",.5,1,.95))
            if "missing_load_kw" in request.args:
                params["missing_load_kw"]=number("missing_load_kw",0,40)
            if not buckets:raise ValueError("Empty local start hour")
            for n in (1,2,3):
                if len(buckets)>=horizon:break
                buckets.extend(profile_bounds(day+timedelta(days=n),"day"))
            buckets=buckets[:int(horizon)]
            from .battery_planning import parse_hour_values,parse_grid_windows
            params["tou_reference"]=request.args.get("tou_reference","0")
            if params["tou_reference"] not in ("0","1"):raise ValueError("tou_reference")
            params["load_history_mode"]=request.args.get("load_history_mode","counter")
            if params["load_history_mode"] not in ("counter","common_rollup"):raise ValueError("load_history_mode")
            params["grid_windows"]=parse_grid_windows(request.args.get("grid_windows",""),len(buckets))
            params["hourly_load"]=parse_hour_values(request.args.get("hourly_load",""),len(buckets),40)
            if mode=="hourly":
                params["hourly_pv"]=parse_hour_values(request.args.get("hourly_pv",""),len(buckets),100)
            elif request.args.get("hourly_pv"):
                raise ValueError("Hourly PV requires hourly mode")
        if mode=="manual":
            params["manual_pv_kwh"]=number("manual_pv_kwh",0,10000)
            params["pv_first_hour"]=number("pv_first_hour",0,23,8)
            params["pv_last_hour"]=number("pv_last_hour",1,24,16)
            if params["pv_first_hour"]%1 or params["pv_last_hour"]%1 or params["pv_first_hour"]>=params["pv_last_hour"]:
                raise ValueError("manual PV window")
            solar_hours=[b[0] for b in buckets if params["pv_first_hour"]<=b[0].replace(tzinfo=timezone.utc).astimezone(zone).hour<params["pv_last_hour"]]
            if not solar_hours:raise ValueError("manual PV window outside horizon")
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри нічного заряджання")
    now=datetime.now(timezone.utc)
    devices=parallel_registered_devices()
    primary=next((d for d in devices if d["slot_no"]==1),None)
    branch=site or request.args.get("method")=="branch-calendar-v1"
    load_signature=None
    history_state="not_requested"
    if site and len(params["hourly_load"])==len(buckets):
        # A fully manual scenario does not read the historical archive.
        hours=[{"start":lo,"end":hi,"load_kwh":None,"history_samples":0} for lo,hi,*_ in buckets]
    elif site and params["load_history_mode"]=="common_rollup":
        from .common_load_profile import read_planning_profile
        cutoff=min(day.date(),now.astimezone(zone).date())
        try:
            hours,load_signature=read_planning_profile(open_db,devices,buckets,cutoff,params["history_days"],NIGHT_MIN_HISTORY)
            history_state="available" if any(h["load_kwh"] is not None for h in hours) else "insufficient_coverage"
        except (TimeoutError,pymysql.MySQLError,ValueError,ArithmeticError,KeyError,TypeError):
            history_state="unavailable"
            hours=[{"start":lo,"end":hi,"load_kwh":None,"history_samples":0} for lo,hi,*_ in buckets]
    elif branch:
        from . import counter_estimates as ce
        from .counter_calendar import branch_night_history
        history=night_history_bounds(day,now.astimezone(zone).date(),days=params["history_days"]) if site else night_history_bounds(day,now.astimezone(zone).date())
        try:
            cutoff,estimates,errors=ce.load_estimates(open_db,None,devices,
                [(slot,"load_energy_total") for slot in (1,2)],history,
                **({"site_counters":True} if site else {}))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            estimates,errors={},{"archive":"unavailable"}
        hours=branch_night_history(history,buckets,estimates,errors,NIGHT_MIN_HISTORY)
    else:
        hours=night_history_profile(day,buckets,primary,now.astimezone(zone).date())
    if site:
        for index,h in enumerate(hours):
            h["load_source"]=("common_rollup_history" if params["load_history_mode"]=="common_rollup" else "joint_counter_history") if h["load_kwh"] is not None else "missing_history"
            if index in params["hourly_load"]:
                h["load_kwh"]=params["hourly_load"][index]
                h["load_source"]="explicit_hourly_override"
            elif h["load_kwh"] is None and "missing_load_kw" in params:
                h["load_kwh"]=params["missing_load_kw"]
                h["load_source"]="explicit_manual_assumption"
    updated=None
    forecast={}
    if mode=="cached":
        forecast=peek_forecast(now.timestamp(),planning=True) if site else peek_forecast(now.timestamp())
        updated=forecast.get("updated_at_utc")
        predictions=planning_energy(forecast)
        # Do not silently treat an unknown model boundary as AC or DC.
        if site and forecast.get("power_scope")!="dc_pv_potential":
            predictions={}
        for h in hours:
            stamp=h["start"].replace(tzinfo=timezone.utc).isoformat().replace("+00:00","Z")
            h["pv_kwh"]=predictions.get(stamp)
    elif mode=="manual":
        for h in hours:h["pv_kwh"]=params["manual_pv_kwh"]/len(solar_hours) if h["start"] in solar_hours else 0.
    elif mode=="hourly":
        for index,h in enumerate(hours):
            h["pv_kwh"]=params["hourly_pv"].get(index)
    else:
        for h in hours:h["pv_kwh"]=0.
    if site:
        from .battery_planning import plan
        params["pv_input_scope"]={"zero":"zero","manual":"manual_ac_equivalent","hourly":"manual_ac_equivalent","cached":"dc_pv_potential"}[mode]
        report=plan(hours,params)
        from .battery_planning import compare_tou_reference, forecast_input_diagnostics
        tou={"state":"not_requested","schedule_verified":False,"grid_availability_verified":False,"control_commands":False}
        if params["tou_reference"]=="1":
            try:
                tou=compare_tou_reference(report["hours"],tou_archive_report())
            except (TimeoutError,pymysql.MySQLError,ValueError,ArithmeticError,KeyError,TypeError):
                tou={"state":"unavailable","schedule_verified":False,"grid_availability_verified":False,"control_commands":False}
        forecast_state=forecast.get("state") if mode=="cached" else "not_requested"
        if mode=="cached" and forecast_state=="available" and forecast.get("power_scope")!="dc_pv_potential":
            forecast_state="incompatible_power_scope"
        return jsonify(serialize({"date":day.date().isoformat(),"forecast_updated_at_utc":updated,
            "forecast_state":forecast_state,"tou_reference":tou,
            "forecast_input_diagnostics":forecast_input_diagnostics(hours,forecast,forecast_state),
            "forecast_planning_lookahead_hours":forecast.get("planning_lookahead_hours"),
            "load_history_mode":params["load_history_mode"],"load_history_state":history_state if params["load_history_mode"]=="common_rollup" else "counter_history",
            "load_source_signature":load_signature,
            "input_coverage":{"history_hours":sum(h["load_source"] in ("joint_counter_history","common_rollup_history") for h in hours),
                              "manual_load_hours":sum(h["load_source"] in ("explicit_manual_assumption","explicit_hourly_override") for h in hours),
                              "missing_load_hours":sum(h["load_kwh"] is None for h in hours),
                              "missing_pv_hours":sum(h["pv_kwh"] is None for h in hours)},
            "forecast_model_basis":forecast.get("model_basis"),"forecast_power_scope":forecast.get("power_scope"),
            "forecast_orientation_state":forecast.get("orientation_state"),"history_days":params["history_days"],
            "minimum_history_samples":NIGHT_MIN_HISTORY,"counter_scope":"common_eight_stream_estimate" if params["load_history_mode"]=="common_rollup" else "branch_gross_sum_hypothesis",
            "source_slots":[1,2],**report}))
    return jsonify(serialize({"date":day.date().isoformat(),"forecast_updated_at_utc":updated,
            "forecast_model_basis":forecast.get("model_basis"),"forecast_power_scope":forecast.get("power_scope"),
            "forecast_orientation_state":forecast.get("orientation_state"),
            "source":None if branch else primary["device_key"] if primary else None,
            **({"counter_scope":"branch_gross_sum","physical_scope_verified":False,"aggregation_verified":False,"source_slots":[1,2]} if branch else {}),**night_plan(hours,params)}))


def battery_history():
    from .app import CELL_FRAME_PATTERN, bms_archive_master, checked_utc, one, rows, serialize
    master=bms_archive_master()
    device_id=master["id"]
    scope=dict(source_slot=1,device_key=master["device_key"],module_identity_verified=False)
    # Convert each original unit before comparing synchronous values.
    criteria = (" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                "WHERE m.device_id=%s AND REGEXP_LIKE(s.signal_key,%s,'c') "
                "AND BINARY s.unit IN ('В','V','мВ','mV') AND m.quality='good' AND m.value_decimal>=0 ")
    scale = "m.value_decimal * CASE WHEN s.unit IN ('В','V') THEN 1000 ELSE 1 END"
    if request.args.get("at"):
        stamp = checked_utc("at")
        records = rows("SELECT s.signal_key," + scale + " AS mv" + criteria +
                       "AND m.observed_at_utc=%s", (device_id, CELL_FRAME_PATTERN, stamp))
        modules = {}
        for record in records:
            _, module, key = record["signal_key"].split("_", 2)
            modules.setdefault(module, {})[key] = record["mv"]
        return jsonify(serialize({**scope,"at": stamp, "modules": modules}))
    start, end = checked_utc("start"), checked_utc("end")
    if not 0 < (end-start).total_seconds() <= 25*3600:
        abort(400, description="Оберіть одну добу")
    peak = one(
        "WITH samples AS (SELECT m.observed_at_utc AS stamp,"
        "SUBSTRING_INDEX(SUBSTRING_INDEX(s.signal_key,'_',2),'_',-1) AS module,"
        "SUBSTRING(s.signal_key,LOCATE('_',s.signal_key,5)+1) AS field_key,"
        + scale + " AS mv" + criteria + "AND m.observed_at_utc BETWEEN %s AND %s),"
        "frames AS (SELECT stamp,module,"
        "MIN(CASE WHEN field_key='min_cell_voltage' THEN mv END) AS lo,"
        "MAX(CASE WHEN field_key='max_cell_voltage' THEN mv END) AS hi,"
        "COUNT(DISTINCT CASE WHEN LEFT(field_key,5)='cell_' THEN field_key END) AS n,"
        "MIN(CASE WHEN LEFT(field_key,5)='cell_' THEN mv END) AS cell_lo,"
        "MAX(CASE WHEN LEFT(field_key,5)='cell_' THEN mv END) AS cell_hi "
        "FROM samples GROUP BY stamp,module),"
        "spreads AS (SELECT stamp,module,CASE WHEN hi>=lo THEN hi-lo "
        "WHEN n>=2 THEN cell_hi-cell_lo END AS spread FROM frames) "
        "SELECT stamp,module,spread FROM spreads WHERE spread IS NOT NULL "
        "ORDER BY spread DESC,stamp DESC,CAST(module AS UNSIGNED) LIMIT 1",
        (device_id, CELL_FRAME_PATTERN, start, end))
    # Distinguish "no cell data at all" (extended BMS protocol not received) from
    # "cell data without a complete min/max frame"; the UI said the latter for both.
    present = peak is not None or one("SELECT 1 AS present" + criteria +
                                      "AND m.observed_at_utc BETWEEN %s AND %s LIMIT 1",
                                      (device_id, CELL_FRAME_PATTERN, start, end)) is not None
    return jsonify(serialize({**scope,"peak": peak,"cell_data_present": present}))




def bms_cells():
    """Stored cell-level readings only, independent of the generic signal list limit."""
    from .app import (
        CELL_KEY, MODULE_FIELDS, MODULE_KEY, bms_archive_master, bms_latest_records,
        module_sample_issue, selected_overview_device_id, serialize,
    )
    scope=request.args.getlist("scope")
    if scope and scope!=["modules-v1"]:
        abort(400,description="Невідомий режим архіву BMS")
    master=bms_archive_master() if scope else None
    device_id=master["id"] if master else selected_overview_device_id()
    if device_id is None:
        return jsonify({"values":{}})
    pattern=MODULE_KEY if master else r"^bms_([1-9]|1[0-9]|20)_"+CELL_KEY+"$"
    limit=20*(64+len(MODULE_FIELDS)) if master else 1280
    samples,catalog_keys=bms_latest_records(device_id,pattern,limit)
    catalog_count=len(catalog_keys)
    if master:
        # Validate the latest row only. Never substitute an older good reading.
        from collections import Counter
        values,excluded={},Counter()
        inventory={key:{'state':'missing'} for key in catalog_keys}
        for row in samples:
            issue=module_sample_issue(row)
            if issue:
                excluded[issue]+=1
                inventory[row['signal_key']]={'state':'excluded','reason':issue}
            else:
                values[row["signal_key"]]=serialize(row)
                inventory[row['signal_key']]={'state':'observed'}
        return jsonify(scope="modules-v1",source_slot=1,device_key=master["device_key"],
                       primary_device_id=device_id,module_identity_verified=False,
                       catalog_count=catalog_count,without_sample=catalog_count-len(samples),
                       observed=len(samples),excluded=dict(excluded),values=values,inventory=inventory,
                       groups=sorted({int(k.split("_")[1]) for k in values}))
    return jsonify({"values":{r["signal_key"]:serialize(r) for r in samples},
                    "primary_device_id":device_id})


def battery_tou_settings():
    from .app import serialize, tou_archive_report
    return jsonify(serialize(tou_archive_report()))


blueprint.add_url_rule(
    "/api/v1/bms/report-history",
    endpoint="bms_report_history",
    view_func=bms_report_history,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/bms/history",
    endpoint="battery_history",
    view_func=battery_history,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/bms/cells",
    endpoint="bms_cells",
    view_func=bms_cells,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/battery/analytics",
    endpoint="battery_analytics",
    view_func=battery_analytics,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/battery/night-plan",
    endpoint="battery_night_plan",
    view_func=battery_night_plan,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/battery/profile",
    endpoint="battery_engineering_profile",
    view_func=battery_engineering_profile,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/battery/paired-day",
    endpoint="battery_paired_day",
    view_func=battery_paired_day,
    methods=["GET"],
)

blueprint.add_url_rule(
    "/api/v1/battery/tou-settings",
    endpoint="battery_tou_settings",
    view_func=battery_tou_settings,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
