"""Archive and Modbus Blueprint for the standalone RAKURS API

Route implementations remain contract-compatible with app.py while HTTP
ownership moves into this domain Blueprint.

Shared application helpers are imported explicitly inside handlers.
"""
from __future__ import annotations

from datetime import timedelta

import pymysql
from flask import Blueprint, abort, jsonify, request


blueprint = Blueprint("rakurs_archive_modbus_api", __name__)


def engineering_archive_export():
    from .app import (
        ENGINEERING_EXPORT_LIMIT, ENGINEERING_EXPORT_PAGE, ENGINEERING_EXPORT_SECONDS,
        FIELD_HISTORY_KEYS, KEY_RE, LOGGER, _acquire_engineering_export_lock,
        _release_engineering_export_lock, archive_signal_evidence, checked_utc,
        engineering_csv_stream, field_history_payload, monotonic, open_db,
        parallel_registered_devices, serialize,
    )
    from flask import Response
    if request.method!="GET":abort(405)
    start,end=checked_utc("start"),checked_utc("end")
    requested=request.args.getlist("s")
    if (not start<end<=start+timedelta(days=31) or not 1<=len(requested)<=8
            or len(set(requested))!=len(requested)):
        abort(400,description="Експорт: 1–8 унікальних серій, до 31 доби")
    pairs=[]
    for item in requested:
        parts=item.split("/")
        if len(parts)!=2 or not all(KEY_RE.fullmatch(x) for x in parts):
            abort(400,description="Некоректна архівна серія")
        pairs.append(parts)
    export_lock_fd=_acquire_engineering_export_lock()
    if export_lock_fd is None:
        abort(429,description="Інший інженерний експорт уже виконується")
    # The WSGI response may outlive the Flask request/app context. The stream
    # owns this dedicated connection and never reads via g.mysql.
    db=None
    released=False
    def release():
        nonlocal released
        if released:
            return
        released=True
        try:
            if db is not None and db.open:
                try:
                    db.rollback()
                except (pymysql.MySQLError,OSError):
                    LOGGER.warning("Engineering export read-only rollback unavailable")
                finally:
                    try:
                        if db.open:db.close()
                    except (pymysql.MySQLError,OSError):
                        LOGGER.warning("Engineering export connection close unavailable")
        finally:
            _release_engineering_export_lock(export_lock_fd)
    def query(sql,params=(),single=False):
        with db.cursor() as c:
            c.execute(sql,params)
            return c.fetchone() if single else list(c.fetchall())
    def read_rows(sql,params=()):
        return query(sql,params)
    def read_one(sql,params=()):
        return query(sql,params,True)
    started=monotonic()
    try:
        db=open_db()
        # Keep one consistent read-only snapshot for counts and cursor pages.
        with db.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        devices={d["device_key"]:d for d in parallel_registered_devices(read_rows=read_rows)}
        sources=[]
        expected=0
        def raw_where(device,key,before=None):
            sql=(" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                 "WHERE m.device_id=%s AND s.signal_key=%s AND m.observed_at_utc BETWEEN %s AND %s")
            params=(device["id"],key,start,end)
            if before is not None:
                sql+=" AND m.observed_at_utc<%s"
                params+=(before,)
            return sql,params
        for dk,key in pairs:
            d=devices.get(dk)
            if d is None or (key.startswith("bms_") and d["slot_no"]!=1):
                abort(400,description="Неприпустиме джерело архівної серії")
            if key in FIELD_HISTORY_KEYS:
                count_report=field_history_payload(d,key,start,end,count_only=True,read_rows=read_rows,read_one=read_one)
                if count_report.get("state") in ("unavailable","not_applicable"):
                    abort(409,description="Непідтверджене джерело поля")
                count=count_report["sample_count"]
            else:
                if not read_one("SELECT id FROM rakurs_signals WHERE signal_key=%s",(key,)):
                    abort(400,description="Невідомий сигнал")
                where,args=raw_where(d,key)
                count=int(read_one("SELECT /*+ MAX_EXECUTION_TIME(1500) */ COUNT(*) AS n"+where,args)["n"])
            expected+=count
            if expected>ENGINEERING_EXPORT_LIMIT:
                abort(413,description="Зменште період: до 250 000 записів")
            if monotonic()-started>8:
                abort(503,description="Ліміт підготовки експорту")
            sources.append((d,key,count))
        def page(device,key,before):
            if key in FIELD_HISTORY_KEYS:
                return field_history_payload(device,key,start,end,before=before,page_size=ENGINEERING_EXPORT_PAGE,engineering=True,read_rows=read_rows,read_one=read_one)
            where,args=raw_where(device,key,before)
            sql=("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.observed_at_utc,"
                 "m.value_decimal,m.raw_value,m.quality,m.ingest_source"+where+
                 " ORDER BY m.observed_at_utc DESC LIMIT %s")
            data=read_rows(archive_signal_evidence(sql,include_reference=True)+" ORDER BY observed_at_utc DESC",args+(ENGINEERING_EXPORT_PAGE+1,))
            truncated=len(data)>ENGINEERING_EXPORT_PAGE
            points=list(reversed(data[:ENGINEERING_EXPORT_PAGE]))
            return {"points":points,"truncated":truncated,
                    "next_before":serialize(points[0]["observed_at_utc"]) if truncated else None}
        def body():
            try:
                yield from engineering_csv_stream(sources,expected,page,deadline=started+ENGINEERING_EXPORT_SECONDS)
            finally:
                release()
        response=Response(body(),mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=rakurs-engineering-archive.csv",
                             "X-Accel-Buffering":"no","X-RAKURS-Expected-Records":str(expected)})
        # Also release if a WSGI server closes an unstarted generator.
        response.call_on_close(release)
        return response
    except BaseException:
        release()
        raise

def archive_series_coverage_route():
    from .app import (
        ARCHIVE_COVERAGE_MAX_HOURS, ARCHIVE_COVERAGE_MAX_ROWS, FIELD_HISTORY_KEYS, LOGGER,
        archive_series_coverage, checked_key, checked_utc, conn, field_history_device,
        field_history_payload, rows, selected_overview_device_id, serialize,
    )
    key=checked_key()
    start,end=checked_utc("start"),checked_utc("end")
    raw_threshold=request.args.get("gap_seconds","120")
    if raw_threshold not in ("60","120","300","900") or not start<end<=start+timedelta(hours=ARCHIVE_COVERAGE_MAX_HOURS):
        abort(400,description="Покриття: до 25 годин; поріг 60, 120, 300 або 900 секунд")
    threshold=int(raw_threshold)
    db=conn()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        if key in FIELD_HISTORY_KEYS:
            data=field_history_payload(field_history_device(),key,start,end,page_size=ARCHIVE_COVERAGE_MAX_ROWS)
            if data.get("state") in ("unavailable","not_applicable"):
                return jsonify({"state":"unavailable","reason":data.get("reason")}),409
            if data["truncated"]:
                abort(413,description="Покриття: скоротіть період")
            points=data["points"]
            source="current_binding_filtered_fields"
        else:
            device=selected_overview_device_id()
            if device is None:
                return jsonify({"state":"unavailable","reason":"device_missing"}),409
            points=rows("SELECT /*+ MAX_EXECUTION_TIME(2500) */ m.observed_at_utc,m.value_decimal,m.quality "
                        "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                        "WHERE m.device_id=%s AND s.signal_key=%s AND m.observed_at_utc BETWEEN %s AND %s "
                        "ORDER BY m.observed_at_utc LIMIT %s",
                        (device,key,start,end,ARCHIVE_COVERAGE_MAX_ROWS+1))
            if len(points)>ARCHIVE_COVERAGE_MAX_ROWS:
                abort(413,description="Покриття: скоротіть період")
            source="stored_signal_samples"
        result=archive_series_coverage(points,start,end,threshold)
        return jsonify(serialize({"state":"available" if points else "empty","data_source":"mysql",
                                  "source":source,"signal_key":key,**result}))
    except (pymysql.MySQLError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Archive series coverage unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable"}),503
    finally:
        if db.open:
            db.rollback()

def archive_gap_report():
    from .app import LOGGER, checked_utc, open_db, parallel_registered_devices, serialize
    from .archive_integrity import load, MAX_WINDOW
    start,end=checked_utc("start"),checked_utc("end")
    if not start<end<=start+MAX_WINDOW:
        abort(400,description="Діагностика архіву: до 10 хвилин")
    try:
        return jsonify(serialize({"data_source":"mysql",**load(open_db,parallel_registered_devices(),start,end)}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Archive gap diagnostics unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable","gaps":[],"batches":[]})

def modbus_extended_day():
    from .app import (
        LOGGER, conn, datetime, parallel_registered_devices, parallel_selected_device,
        serialize,
    )
    from .archive_integrity import channel_day
    device = parallel_selected_device()
    try:
        day = datetime.strptime(request.args.get("day",""),"%Y-%m-%d").date()
        if not 2000<=day.year<=2100:
            raise ValueError
    except ValueError:
        abort(400,description="Оберіть добу для аналізу розширених адрес")
    try:
        devices = parallel_registered_devices()
        if not any(d["slot_no"]==device["slot_no"] and d["id"]==device["id"]
                   and d["device_key"]==device["device_key"] for d in devices):
            raise ValueError("Device changed")
        report = channel_day(conn(),devices,day,extended_slot=device["slot_no"])
        return jsonify(serialize(dict(report,data_source="mysql",device_key=device["device_key"])))
    except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Extended register history unavailable")
        return jsonify(dict(state="unavailable",reason="archive_read_or_budget_unavailable"))

def device_diagnostics():
    from .app import (
        DEVICE_DIAGNOSTIC_FIELDS, DEVICE_DIAGNOSTIC_BMS, INVERTER_LOSS_FIELD_KEYS,
        device_diagnostic_fields, latest_modbus_fields, modbus_derived_summary,
        parallel_selected_device, serialize,
    )
    scope=request.args.get("scope","inverter")
    if scope not in ("inverter","bms"):
        abort(400,description="Некоректна область діагностики")
    d=parallel_selected_device()
    slot=d["slot_no"]
    if (slot not in (1,2) or d["device_key"]!=f"deye_inverter_{slot}" or
            d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or
            d["member_verified"]!=1 or d["transport_verified"]!=1 or
            (scope=="bms" and slot!=1)):
        abort(404,description="Немає підтвердженого джерела діагностики")
    req_keys=tuple(key for key in DEVICE_DIAGNOSTIC_FIELDS if (key in DEVICE_DIAGNOSTIC_BMS)==(scope=="bms"))
    if scope=="inverter":
        req_keys=req_keys+INVERTER_LOSS_FIELD_KEYS
    records=latest_modbus_fields(d["id"],field_keys=req_keys)
    payload=dict(method="device-diagnostics-archive-v1",data_source="mysql",
        scope=scope,slot=slot,device_key=d["device_key"],transport_unit_id=d["modbus_address"],
        fields=device_diagnostic_fields(records,d,scope),
        atomic_snapshot=False,firmware_semantics_verified=False,physical_state_verified=False,
        control_commands=False)
    if scope=="inverter":
        losses=modbus_derived_summary(records,d)["losses"]
        losses["p3_0142"]=daily_losses(d["id"],losses.get("p3_0142"),losses.get("p3_0143"))
        payload["derived_losses"]=losses
    return jsonify(serialize(payload))


def daily_losses(device_id, reported, total):
    """Replace Deye's own daily loss field (built from registers 514–536, which slave Deye No.2
    clears during the day) with the change of the cumulative balance since Kyiv midnight."""
    from datetime import datetime
    from .app import one
    from .counter_estimates import daily_loss_from_totals
    reported=dict(reported or {"key":"p3_0142","unit":"kWh"})
    missing={"key":"p3_0142","unit":"kWh","state":"missing","value":None,
             "source":"total_counter_delta_from_midnight","device_daily_value":reported.get("value")}
    if not total or total.get("state")!="available" or not total.get("observed_at_utc"):
        return missing
    try:
        stamp=total["observed_at_utc"]
        observed=(stamp if isinstance(stamp,datetime) else datetime.fromisoformat(str(stamp))).replace(tzinfo=None)
        result=daily_loss_from_totals(one,device_id,total.get("components") or {},observed)
    except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
        result=None
    if result is None:
        return missing
    return {**missing,"state":"available","value":float(round(result["value"],3)),"observed_at_utc":stamp,
            "kyiv_day":result["kyiv_day"],"day_start_values":result["day_start_values"]}

def modbus_fields():
    from .app import (
        modbus_catalog_counts, modbus_inventory_response, parallel_registered_devices, rows,
        selected_overview_device_id,
    )
    if request.args.get("summary")=="1":
        fields=rows("SELECT registers_json FROM rakurs_modbus_fields")
        return jsonify({"data_source":"mysql","catalog":modbus_catalog_counts(fields)})
    selected = selected_overview_device_id()
    device=next((d for d in parallel_registered_devices() if d.get("id")==selected),{}) if selected is not None else {}
    return modbus_inventory_response(device,selected)


blueprint.add_url_rule(
    "/api/v1/archive/engineering.csv",
    endpoint="engineering_archive_export",
    view_func=engineering_archive_export,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/archive/series-coverage",
    endpoint="archive_series_coverage_route",
    view_func=archive_series_coverage_route,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/archive/gaps",
    endpoint="archive_gap_report",
    view_func=archive_gap_report,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/modbus/extended-day",
    endpoint="modbus_extended_day",
    view_func=modbus_extended_day,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/device/diagnostics",
    endpoint="device_diagnostics",
    view_func=device_diagnostics,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/modbus-fields",
    endpoint="modbus_fields",
    view_func=modbus_fields,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
