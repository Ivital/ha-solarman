"""Core Blueprint for the standalone RAKURS read-only API.

The handlers use the existing app data helpers so SQL, serialization and
database transport policy remain centralized during the migration.

Shared application helpers are imported explicitly inside handlers.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pymysql
from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for

# Cumulative totals whose Kyiv-midnight value /latest adds as "day_start", and the daily
# figures /latest derives from them instead of Deye's own daily registers.
DAILY_FROM_TOTAL = {
    "load_energy_today": "load_energy_total", "pv_energy_today": "pv_energy_total",
    "grid_import_today": "grid_import_total", "grid_export_today": "grid_export_total",
    "battery_charge_today": "battery_charge_total", "battery_discharge_today": "battery_discharge_total",
    "generator_energy_today": "generator_energy_total", "generator_day_hours": "generator_total_hours",
}
DAY_START_TOTALS = tuple(dict.fromkeys(DAILY_FROM_TOTAL.values()))

blueprint = Blueprint("rakurs_core", __name__)


def devices():
    from .app import rows, serialize

    result = rows(
        "SELECT device_key,kind,model,commissioned_at_utc "
        "FROM rakurs_devices ORDER BY device_key LIMIT 100"
    )
    return jsonify({
        "data_source": "mysql",
        "devices": serialize(result),
    })

def batches():
    from .app import rows, serialize

    result = rows(
        "SELECT b.started_at_utc,b.finished_at_utc,b.received_count,"
        "b.accepted_count,b.rejected_count,b.status,b.error_code,d.device_key "
        "FROM rakurs_ingest_batches AS b "
        "JOIN rakurs_devices AS d ON d.id=b.device_id "
        "ORDER BY b.started_at_utc DESC LIMIT 50"
    )
    return jsonify({
        "data_source": "mysql",
        "batches": serialize(result),
    })

def index():
    from .app import (
        HOME_METRICS, _display_decimal, current_selected_signal_rows,
        selected_overview_device_id,
    )
    if "ux" in request.args:
        from urllib.parse import urlencode
        args = [(key, value) for key, value in request.args.items(multi=True) if key != "ux" and not key.startswith("utm_")]
        return redirect(url_for("rakurs_core.index") + ("?" + urlencode(args) if args else ""), code=302)
    selected = selected_overview_device_id()
    readings = current_selected_signal_rows(selected,tuple(key for key, _, _ in HOME_METRICS))
    latest = {item["signal_key"]: item for item in readings}
    cards = []
    for key, label, icon in HOME_METRICS:
        item = latest.get(key)
        cards.append({
            "label": label, "icon": icon,
            "value": _display_decimal(item["value_decimal"])
            if item and item["value_decimal"] is not None else "—",
            "unit": (item["unit"] or "") if item else "",
            "quality": item["quality"] if item else None,
        })
    return render_template("index.html", initial_cards=cards)

DEYE_LABEL_FIXES = {
    "bms_charge_current": "BMS — ліміт струму заряду (задає BMS)",
    "bms_discharge_current": "BMS — ліміт струму розряду (задає BMS)",
}

def deye_snapshot():
    from .app import (
        DEYE_SUMMARY, _display_decimal, current_selected_signal_rows, rows,
        selected_overview_device_id,
    )
    device_id = selected_overview_device_id()
    # The unscoped form runs one correlated subquery over every signal and
    # exceeds the 6 s read timeout on the production archive. Pass the
    # catalog keys explicitly, as the web API does, so each signal is one
    # primary-key lookup.
    keys = tuple(r["signal_key"] for r in rows("SELECT signal_key FROM rakurs_signals ORDER BY id"))
    result = current_selected_signal_rows(device_id, keys)
    lookup = {item["signal_key"]: item for item in result}
    summary = [{
        "label": label,
        "value": _display_decimal(lookup[key]["value_decimal"]) if key in lookup else "—",
        "unit": (lookup[key]["unit"] or "") if key in lookup else "",
    } for key, label in DEYE_SUMMARY]
    for item in result:
        item["display_value"] = _display_decimal(item["value_decimal"])
        # Registers 218/219 are the limits the BMS sets, not measured currents.
        if item["signal_key"] in DEYE_LABEL_FIXES:
            item["label_uk"] = DEYE_LABEL_FIXES[item["signal_key"]]
    stamp = result[0]["observed_at_utc"] if result else None
    # No device argument means slot 1 (see selected_overview_device_id).
    slot = 1
    if request.args.get("device", "").strip():
        from .app import parallel_registered_devices
        slot = next((d.get("slot_no") for d in parallel_registered_devices() if d["id"] == device_id), None)
    return render_template(
        "deye_server.html", section="overview", title=f"Огляд Deye №{slot}" if slot else "Огляд Deye",
        summary=summary, fields=result, count=len(result),
        timestamp=stamp.strftime("%d.%m.%Y %H:%M:%S") if hasattr(stamp, "strftime") else stamp,
    )

def deye_modbus_snapshot():
    from .app import (
        _display_decimal, latest_modbus_fields, modbus_coverage, selected_overview_device_id,
    )
    device_id = selected_overview_device_id()
    result=latest_modbus_fields(device_id if device_id is not None else -1)
    modbus_coverage(result)
    for item in result:
        addresses = json.loads(item["registers_json"] or "[]")
        item["register_display"] = ", ".join(
            f"0x{int(address):04X}" for address in addresses
        ) or "Розрахунковий"
        item["display_value"] = (
            str(item["value_text"]) if item["value_text"] is not None
            else _display_decimal(item["value_decimal"])
        )
    return render_template(
        "deye_server.html", section="modbus", title="Усі параметри Modbus",
        fields=result, count=len(result), summary=[], timestamp=None,
    )

def catalog():
    from .app import catalog_data
    return jsonify(catalog_data())

def status():
    from .app import (
        HOST, SCHEMA, cached_read, collector_health, mysql_transport_state, poll_error_share,
        read_cache_ttl, serialize, status_inventory, telemetry_observations,
    )
    devices, signals, sample = cached_read(
        ("status_inventory",), read_cache_ttl("RAKURS_STATUS_CACHE_SECONDS", 5),
        status_inventory)
    total_signals = signals["n"] if signals else 0
    # Always check live collector health, even on an inventory cache hit.
    collector = collector_health()
    observation = telemetry_observations()
    collector["telemetry_decoder_ready"]=observation["decoder_ready"]
    try:
        collector["poll_error_1h"]=cached_read(("poll_error_1h",), 60, poll_error_share)
    except Exception:
        collector["poll_error_1h"]=None
    return jsonify({
        "data_source": "mysql", "mode": "real", "database": SCHEMA,
        "mysql_host": HOST,
        "registered_devices": devices["n"] if devices else 0,
        # Legacy aliases describe stored inventory only, not physical verification.
        "verified_signals": total_signals,
        "displayed_signals": total_signals,
        "has_real_samples": bool(sample),
        "has_stored_samples": bool(sample),
        "stored_signal_count": total_signals,
        # The current archive mixes unverified sources; raw probes are not decoded ingest.
        "stored_samples_provenance_verified": False,
        "live_telemetry_ready": observation["live_ready"],
        "telemetry_observation":serialize(observation),
        "collector_active": collector["collector_active"],
        "collector": serialize(collector), "physical_topology_verified": False,
        "register_semantics_verified": False,
        "home_assistant_dependency": False,
        "mysql_transport": mysql_transport_state(),
    })

def signals():
    from .app import serialize, signal_catalog_rows
    return jsonify({"data_source": "mysql", "signals": serialize(signal_catalog_rows())})

def daily_from_total(daily, total):
    """Today's energy = cumulative total now minus the total at Kyiv midnight of the same sample.

    None (the device's own report is kept) unless both rows come from the verified decoder and
    the day start belongs to the total's own Kyiv day.
    """
    from .counter_estimates import kyiv_day_start
    if not daily or not total or daily.get("ingest_source")!="rakurs_verified_decoder" or \
            total.get("ingest_source")!="rakurs_verified_decoder" or not total.get("day_start"):
        return None
    try:
        observed=datetime.fromisoformat(str(total["observed_at_utc"])).replace(tzinfo=None)
        start=total["day_start"]
        if start.get("kyiv_day")!=kyiv_day_start(observed)[1]:
            return None
        value=Decimal(str(total["value_decimal"]))-Decimal(str(start["value"]))
    except (ValueError,TypeError,KeyError,ArithmeticError):
        return None
    if not value.is_finite() or value<0:
        return None
    return {**daily,"value_decimal":str(value),"raw_value":str(value),"observed_at_utc":total["observed_at_utc"],
            "day_from_total":True,"day_start":start,"device_daily_register":daily.get("value_decimal")}


def latest():
    from .app import (
        KEY_RE, MAX_KEYS, current_selected_signal_rows, one, physical_metadata_reports,
        selected_overview_device_id, serialize, timed_stage,
    )
    value = request.args.get("keys", "")
    keys = list(dict.fromkeys(k.strip() for k in value.split(",") if k.strip()))
    if not keys or len(keys) > MAX_KEYS or any(not KEY_RE.fullmatch(k) for k in keys):
        return jsonify({"error": "Некоректний перелік сигналів"}), 400
    device_id = selected_overview_device_id()
    # Shared BMS metadata is obtained only by the proven metadata path;
    # skip unrelated legacy signal history lookup entirely for these keys.
    shared_metadata={"bms_current","battery_alarm","battery_fault","battery_bms_type"}
    # Grid status and PF may only come from current exact local field reports.
    signal_keys=tuple(k for k in keys if k not in shared_metadata and k not in ("grid_power_factor","grid_status"))
    # A requested daily figure needs its cumulative total, read in the same lookup.
    helper_keys=tuple(DAILY_FROM_TOTAL[k] for k in signal_keys if k in DAILY_FROM_TOTAL and DAILY_FROM_TOTAL[k] not in signal_keys)
    found = {item["signal_key"]:serialize(item)
             for item in timed_stage("latest_signals",current_selected_signal_rows,device_id,signal_keys+helper_keys)} if signal_keys else {}
    for key,item in timed_stage("latest_metadata",physical_metadata_reports,device_id,keys).items():
        if key not in found or found[key].get("ingest_source")!="rakurs_verified_decoder":
            found[key]=serialize(item)
    # An unverified or absent SOH is not a numeric health estimate.
    if "battery_soh" in found:
        soh=found["battery_soh"]
        try:
            value=Decimal(str(soh.get("value_decimal")))
            valid=(soh.get("register_verified") is True and soh.get("quality")=="good" and
                   soh.get("ingest_source")=="rakurs_verified_decoder" and soh.get("unit")=="%" and
                   value.is_finite() and 0<value<=100)
        except (ArithmeticError,ValueError,TypeError):
            valid=False
        if not valid:
            del found["battery_soh"]
        else:
            soh.update(report_only=True,system_soh_verified=False,capacity_weighted_soh_verified=False)
    for key,item in found.items():
        if key in ("grid_power","load_power","battery_power","battery_current") and item.get("ingest_source")=="rakurs_verified_decoder":
            item["report_only"]=True
            item["sign_verified"]=False
    # Daily figures are derived from cumulative totals: Deye's own *_today registers are
    # cleared by the inverter during the day (slave Deye No.2, since 2026-12-23).
    from .counter_estimates import day_start_for
    for key in DAY_START_TOTALS:
        item=found.get(key)
        stamp=item.get("observed_at_utc") if item else None
        if not stamp or item.get("ingest_source")!="rakurs_verified_decoder" or device_id is None:
            continue
        try:
            observed=datetime.fromisoformat(str(stamp)).replace(tzinfo=None)
            reading=day_start_for(one,device_id,key,observed)
        except (ValueError,TypeError,ArithmeticError,pymysql.MySQLError,TimeoutError):
            reading=None
        if reading:
            item["day_start"]=reading
    for key,total_key in DAILY_FROM_TOTAL.items():
        daily,total=found.get(key),found.get(total_key)
        derived=daily_from_total(daily,total)
        if derived is not None:
            found[key]=derived
    for key in helper_keys:
        found.pop(key,None)
    return jsonify({"data_source": "mysql", "values": found,
                    "primary_device_id": device_id,
                    "aggregate_verified": False})

def history():
    from .app import (
        FIELD_HISTORY_KEYS, MAX_HISTORY, chart_payload, checked_key, datetime,
        device_archive_end, field_history_device, field_history_payload, one, rows,
        selected_overview_device_id, serialize, timed_stage,
    )
    key = checked_key()
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        return jsonify({"error": "Некоректний проміжок часу"}), 400
    if not 1 <= hours <= 168:
        return jsonify({"error": "Доступно 1–168 годин"}), 400
    anchor = request.args.get("anchor", "now")
    if anchor not in {"now", "latest"}:
        abort(400, description="Некоректна прив'язка періоду")
    if key in FIELD_HISTORY_KEYS:
        device=field_history_device()
        end=device_archive_end(device["id"]) if device and anchor=="latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","hours":hours,
                        **field_history_payload(device,key,end-timedelta(hours=hours) if end else None,end,
                                                auto=request.args.get("resolution")=="auto")})
    device_id = timed_stage("history_device",selected_overview_device_id)
    if device_id is None:
        return jsonify({"data_source": "mysql", "signal": None,
                        "hours": hours, "points": [], "truncated": False})
    signal = timed_stage("history_signal",one,
        "SELECT s.signal_key,s.label_uk,s.unit FROM rakurs_signals AS s "
        "STRAIGHT_JOIN rakurs_samples AS m FORCE INDEX (PRIMARY) ON m.signal_id=s.id "
        "WHERE m.device_id=%s AND s.signal_key=%s LIMIT 1",
        (device_id, key),
    )
    if signal is None:
        return jsonify({"data_source": "mysql", "signal": None,
                        "hours": hours, "points": [], "truncated": False,
                        "primary_device_id": device_id,
                        "aggregate_verified": False})
    if request.args.get("resolution") == "auto":
        end = timed_stage("history_anchor",device_archive_end,device_id) if anchor == "latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        start = end-timedelta(hours=hours) if end else None
        return jsonify({"data_source":"mysql","signal":signal,"hours":hours,
                        "primary_device_id":device_id,"aggregate_verified":False,
                        **chart_payload(device_id,key,start,end)})
    # All signals of the selected device share one archive endpoint; do not
    # move the window independently for every graph.
    cutoff = "%s" if anchor == "latest" else "UTC_TIMESTAMP(6)"
    end = timed_stage("history_anchor",device_archive_end,device_id) if anchor == "latest" else None
    cutoff_args = (end,) if anchor == "latest" else ()
    data = timed_stage("history_raw",rows,
        "SELECT m.observed_at_utc,m.received_at_utc,m.value_decimal,"
        "m.raw_value,m.quality,m.ingest_source FROM rakurs_samples AS m FORCE INDEX (PRIMARY) "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        "AND m.observed_at_utc>=" + cutoff + "-INTERVAL %s HOUR "
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (device_id, key) + cutoff_args + (hours, MAX_HISTORY + 1),
    )
    truncated = len(data) > MAX_HISTORY
    points = data[:MAX_HISTORY]
    points.reverse()
    return jsonify({
        "data_source": "mysql", "signal": signal, "hours": hours,
        "points": serialize(points), "truncated": truncated,
        "primary_device_id": device_id, "aggregate_verified": False,
    })


blueprint.add_url_rule(
    "/api/v1/devices",
    endpoint="devices",
    view_func=devices,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/batches",
    endpoint="batches",
    view_func=batches,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/",
    endpoint="index",
    view_func=index,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/deye",
    endpoint="deye_snapshot",
    view_func=deye_snapshot,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/deye/modbus",
    endpoint="deye_modbus_snapshot",
    view_func=deye_modbus_snapshot,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/catalog",
    endpoint="catalog",
    view_func=catalog,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/status",
    endpoint="status",
    view_func=status,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/signals",
    endpoint="signals",
    view_func=signals,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/latest",
    endpoint="latest",
    view_func=latest,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/history",
    endpoint="history",
    view_func=history,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
