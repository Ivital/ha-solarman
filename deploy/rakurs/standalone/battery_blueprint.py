"""Battery-domain Blueprint for small, read-only API handlers."""
from datetime import datetime
from flask import Blueprint, abort, jsonify

# The advanced handlers are copied here while the app module still owns their
# shared read helpers; app.py imports this module only after definitions exist.
from .app import *


blueprint = Blueprint("rakurs_battery_api", __name__)


def battery_engineering_profile():
    from .battery_profile import public_profile
    return jsonify(public_profile())


def battery_paired_day():
    import pymysql
    from .archive_integrity import channel_day
    from . import app as legacy_app
    from flask import request

    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу для статистики АКБ")
    try:
        report = channel_day(
            legacy_app.conn(),
            legacy_app.parallel_registered_devices(),
            day,
            battery=True,
        )
        return jsonify(legacy_app.serialize({"data_source": "mysql", **report}))
    except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError):
        legacy_app.LOGGER.warning("Paired battery day unavailable")
        return jsonify({
            "state": "unavailable",
            "reason": "archive_read_or_budget_unavailable",
        })


def bms_report_history():
    from decimal import Decimal
    import re
    from flask import abort, jsonify, request
    from . import app as legacy_app
    """Exact stored MASTER reports; no inferred transitions, alarm meanings or SOH."""
    master=legacy_app.bms_archive_master()
    start,end=legacy_app.checked_utc("start"),legacy_app.checked_utc("end")
    if not 0 < (end-start).total_seconds() <= 25*3600:
        abort(400,description="Оберіть інтервал до 25 годин")
    field=request.args.get("field","")
    if field not in ("p3_0122","p3_0123","p3_0161"):
        abort(400,description="Непідтримуваний звіт")
    address={"p3_0122":220,"p3_0123":221,"p3_0161":592}[field]
    # Fetch a bounded, newest-first sample inventory. Rejected samples are
    # retained as gaps, rather than carrying an earlier valid word forward.
    limit=12000
    data=legacy_app.rows(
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
    return jsonify(legacy_app.serialize(dict(method="bms_report_history_v1",source_slot=1,device_key=master["device_key"],
        field=field,address=address,unit="А·год" if field=="p3_0161" else "",
        start=start,end=end,points=points,observed=len(points),rejected=rejected,truncated=truncated,
        physical_meaning_verified=False,control_commands=False)))


def battery_analytics():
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
    try:
        if primary:
            sample_read=hourly_battery_sample_rows if period=="day" else battery_sample_rows
            if not branch:counters={(int(r["bucket"]),r["signal_key"]):r for r in counter_read(primary["id"],BATTERY_COUNTERS,buckets)}
            samples={(int(r["bucket"]),r["signal_key"]):r for r in sample_read(primary["id"],buckets)}
    except (TimeoutError,pymysql.MySQLError):
        if branch and period!="day" and request.args.get("net")=="1":
            return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity,"statistics_unavailable")))
        raise
    report=battery_analytics_report(buckets,counters,samples,capacity,primary["device_key"] if primary else None)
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
                            for r in counter_read(secondary["id"],BATTERY_COUNTERS,buckets)}
            other=battery_analytics_report(buckets,other_counters,{},None,secondary["device_key"])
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
NIGHT_HISTORY_DAYS=7
NIGHT_MIN_HISTORY=3


def battery_night_plan():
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




# V62 screening thresholds, not manufacturer limits or fault diagnoses.
ANOMALY_RULES={
    "balance_residual":{"absolute":Decimal("0.5"),"relative":Decimal("0.10"),"unit":"kWh"},
    "shared_counter_difference":{"absolute":Decimal("0.1"),"relative":Decimal("0.05"),"unit":"kWh"},
    "mppt_power_residual":{"absolute":Decimal("0.2"),"relative":Decimal("0.10"),"unit":"kW"},
    "pv_sum_residual":{"absolute":Decimal("0.3"),"relative":Decimal("0.10"),"unit":"kW"},
    "pv_pair_difference":{"absolute":Decimal("1"),"relative":Decimal("0.50"),"unit":"kW"},
    "soc_pair_difference":{"absolute":Decimal("5"),"relative":Decimal("0"),"unit":"percentage_points"},
    "load_above_history":{"absolute":Decimal("1"),"relative":Decimal("1"),"unit":"kWh"},
}
ANOMALY_SAMPLE_KEYS=(*INVERTER_ANALYTICS_KEYS,"battery_soc")


def battery_tou_settings():
    from . import app as legacy_app
    return jsonify(legacy_app.serialize(legacy_app.tou_archive_report()))


blueprint.add_url_rule(
    "/api/v1/bms/report-history",
    endpoint="bms_report_history",
    view_func=bms_report_history,
    methods=["GET"],
)
def _sync_advanced_helpers():
    from . import app as legacy_app

    for name in (
        "parallel_registered_devices", "battery_sample_rows",
        "profile_counter_rows", "hourly_battery_sample_rows",
        "hourly_counter_rows", "battery_analytics_report",
        "battery_period_rollup_view", "open_db", "serialize",
        "rows", "request", "abort", "jsonify",
        "night_history_profile",
    ):
        if name in vars(legacy_app):
            globals()[name] = getattr(legacy_app, name)


def _advanced_route(name):
    def dispatch(*args, **kwargs):
        _sync_advanced_helpers()
        return globals()[name](*args, **kwargs)

    dispatch.__name__ = name
    return dispatch


blueprint.add_url_rule(
    "/api/v1/battery/analytics",
    endpoint="battery_analytics",
    view_func=_advanced_route("battery_analytics"),
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/battery/night-plan",
    endpoint="battery_night_plan",
    view_func=_advanced_route("battery_night_plan"),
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
