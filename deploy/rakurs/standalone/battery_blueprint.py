"""Battery-domain Blueprint for small, read-only API handlers."""
from datetime import datetime
from flask import Blueprint, abort, jsonify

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


def battery_tou_settings():
    from . import app as legacy_app
    return jsonify(legacy_app.serialize(legacy_app.tou_archive_report()))


blueprint.add_url_rule(
    "/api/v1/bms/report-history",
    endpoint="bms_report_history",
    view_func=bms_report_history,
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
