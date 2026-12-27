"""Parallel-domain Blueprint for the standalone RAKURS API.

HTTP contracts are preserved after the route migration. Shared SQL, validation
and serialization helpers are imported explicitly inside handlers.
"""
from __future__ import annotations

import re
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

import pymysql
from flask import Blueprint, abort, g, jsonify, request


blueprint = Blueprint("rakurs_parallel_api", __name__)


def _paired_comparison_frames(frames, keys):
    """Create common-axis rows from mutually nearest samples.

    Each plotted coordinate is the later timestamp of a valid pair. Original
    timestamps remain attached to each value so the UI can show acquisition
    skew and navigate to the exact archived samples.
    """
    from .temporal_alignment import paired_signal_frames

    ordered = sorted(frames.items())
    rows_by_stamp = {}
    for metric_index, key in enumerate(keys):
        for t1, v1, t2, v2 in paired_signal_frames(ordered, key):
            stamp = max(t1, t2)
            row = rows_by_stamp.setdefault(stamp, {
                "t": stamp,
                "v": [None] * (2 * len(keys)),
                "sample_times": [None] * (2 * len(keys)),
                "pair_skew_seconds": [None] * (2 * len(keys)),
            })
            col = 2 * metric_index
            skew = abs((t1 - t2).total_seconds())
            row["v"][col:col + 2] = [v1, v2]
            row["sample_times"][col:col + 2] = [t1, t2]
            row["pair_skew_seconds"][col:col + 2] = [skew, skew]
    return [rows_by_stamp[stamp] for stamp in sorted(rows_by_stamp)]


def parallel_comparison():
    from .app import (
        checked_utc, insert_exact_sample, inverter_sample_value, one,
        parallel_registered_devices, rows, serialize,
    )
    devices = parallel_registered_devices()
    empty = {"frames": [], "paired_frames": [], "peak": None, "start": None, "end": None}
    if not devices:
        return jsonify(empty)
    ids = [d["id"] for d in devices]
    keys = ("inverter_temperature", "output_power", "pv_power")
    # One primary-key range (device, signal, time) per device and signal. A single
    # IN() join chose the (signal, time) index with a temporary table and filesort,
    # and the MAX() over it took about 1 s; under load both exceeded the 6 s limit.
    pairs = [(device_id, key) for device_id in ids for key in keys]
    unit = ("AND ((s.signal_key='inverter_temperature' AND s.unit IN ('°C','°С')) "
            "OR (s.signal_key<>'inverter_temperature' AND s.unit IN ('кВт','kW'))) ")
    branch = ("FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
              "ON m.device_id=%s AND m.signal_id=s.id ")

    def latest_sql(extra=""):
        return " UNION ALL ".join(
            "(SELECT m.observed_at_utc AS t " + branch + extra + "WHERE s.signal_key=%s " + unit +
            "AND m.value_decimal IS NOT NULL ORDER BY m.observed_at_utc DESC LIMIT 1)" for _ in pairs)

    def latest_args():
        return tuple(v for device_id, key in pairs for v in (device_id, key))
    # Explicit windows already define the end. Preserve the default latest
    # anchor only when no window was supplied; never scan the full archive
    # before a bounded read whose end is known.
    explicit = bool(request.args.get("start") or request.args.get("end"))
    if explicit:
        start, end = checked_utc("start"), checked_utc("end")
        if not 0 < (end-start).total_seconds() <= 86400:
            abort(400, description="Порівняння інверторів: період до 24 годин")
    else:
        end = one("SELECT MAX(x.t) AS t FROM (" + latest_sql() + ") AS x", latest_args())["t"]
        if end is None:
            return jsonify(empty)
        start = end - timedelta(hours=24)
    samples = rows(" UNION ALL ".join(
        "SELECT m.observed_at_utc AS t,m.device_id,s.signal_key,m.value_decimal AS v " + branch +
        "AND m.observed_at_utc BETWEEN %s AND %s WHERE s.signal_key=%s " + unit +
        "AND m.value_decimal IS NOT NULL" for _ in pairs),
        tuple(v for device_id, key in pairs for v in (device_id, start, end, key)))
    samples = sorted(samples, key=lambda r: (r["t"], r["device_id"], r["signal_key"]))
    if explicit and not samples and not one("SELECT 1 AS present FROM (" + latest_sql() + ") AS x LIMIT 1",
                                            latest_args()):
        return jsonify(empty)
    slots = {d["id"]: int(d["slot_no"]) for d in devices}
    frames, conflicts = {}, set()
    for row in samples:
        slot=slots.get(row["device_id"])
        key=row["signal_key"]
        if slot not in (1,2) or key not in keys:
            continue
        value=inverter_sample_value(key,"°C" if key=="inverter_temperature" else "кВт",row["v"])
        if value is not None:
            insert_exact_sample(frames,conflicts,row["t"],slot,key,value)
    from .temporal_alignment import inverter_comparison_preview
    preview=inverter_comparison_preview(frames,keys)
    preview["paired_frames"] = _paired_comparison_frames(frames, keys)
    preview["pairing_method"] = "mutual-nearest-common-axis-v1"
    return jsonify(serialize({"start":start,"end":end,**preview}))

def inverter_analytics():
    from .app import (
        INVERTER_ANALYTICS_KEYS, INVERTER_ANALYTICS_LIMIT, analytics_sample_rows, datetime,
        inverter_analytics_report, materialized_daily_report, parallel_registered_devices,
        profile_bounds, serialize, timed_stage,
    )
    day=request.args.get("date","")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day):
            raise ValueError("date")
        selected=datetime.strptime(day,"%Y-%m-%d")
        if not 2000<=selected.year<=2100:raise ValueError("year")
    except ValueError:
        abort(400,description="Некоректна дата")
    buckets=profile_bounds(selected,"day")
    start,end=buckets[0][0],buckets[-1][1]
    devices=parallel_registered_devices()
    aligned=request.args.get("alignment")=="bounded-v1"
    if not devices:return jsonify(serialize(inverter_analytics_report([],[],start,end,aligned=aligned)))
    if aligned:
        cached=materialized_daily_report("inverter",selected,devices)
        if cached is not None:return jsonify(cached)
    # V74 uses an equality range per device and signal. Production parity and
    # latency measurements favor it over the packed JSON aggregate.
    samples=timed_stage("samples",analytics_sample_rows,devices,INVERTER_ANALYTICS_KEYS,start,end,False,True,False)
    if len(samples)>INVERTER_ANALYTICS_LIMIT:
        return jsonify({"state":"sample_limit","limit":INVERTER_ANALYTICS_LIMIT,"inverters":[],"comparisons":{}})
    report=timed_stage("report",inverter_analytics_report,samples,devices,start,end,aligned=aligned)
    return timed_stage("encoding",lambda:jsonify(serialize(report)))

def parallel_anomalies():
    from .app import (
        INVERTER_ANALYTICS_LIMIT, anomaly_counter_inputs, anomaly_diagnostic_context,
        anomaly_report, anomaly_sample_rows, datetime, energy_profile_request,
        parallel_registered_devices, profile_bounds, serialize, telemetry_observations,
        timed_stage,
    )
    day,period=energy_profile_request()
    if period!="day":abort(400,description="Діагностика аномалій: оберіть добу")
    buckets=profile_bounds(day,"day")
    devices=timed_stage("inventory",parallel_registered_devices)
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    profile,history=timed_stage("counters_baseline",anomaly_counter_inputs,day,buckets,devices,today)
    samples=timed_stage("samples",anomaly_sample_rows,devices,buckets[0][0],buckets[-1][1])
    if len(samples)>INVERTER_ANALYTICS_LIMIT:samples=None
    context=None
    if request.args.get("diagnostics")=="context-v1":
        from .pv_profile import public_profile
        try:topology=public_profile().get("topology",{})
        except (OSError,ValueError,KeyError,TypeError):topology={}
        context=anomaly_diagnostic_context(topology,telemetry_observations(),datetime.now(timezone.utc).replace(tzinfo=None))
    report=timed_stage("report",anomaly_report,profile,devices,samples,history,aligned=request.args.get("alignment")=="bounded-v1" or context is not None,context=context)
    return timed_stage("encoding",lambda:jsonify(serialize(report)))

def parallel_topology():
    from .app import describe_topology, parallel_registered_devices
    devices = parallel_registered_devices()
    return jsonify({
        "data_source": "mysql",
        "profile": "deye_sun20k_sg05lp3_eu_sm2_parallel2_shared_battery",
        "snapshot_api": 1,
        **describe_topology(devices),
    })

def parallel_site_rollup():
    from .app import (
        LOGGER, conn, energy_profile_request, parallel_registered_devices, rows, serialize,
    )
    from .site_rollup_store import period_report
    from .site_rollup import SCHEMA
    day,period=energy_profile_request()
    db=conn()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
            return rows("SELECT /*+ MAX_EXECUTION_TIME(1500) */ "+sql[7:],args)
        report=period_report(query,parallel_registered_devices(),day.date(),period)
        return jsonify(serialize({"data_source":"mysql",**report}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Persisted site rollup unavailable")
        return jsonify({"state":"unavailable","schema":SCHEMA,"reason":"rollup_unavailable_or_not_provisioned","scenarios":{}})
    finally:
        db.rollback()

def parallel_site_history():
    from .app import LOGGER, checked_utc, open_db, parallel_registered_devices, serialize
    from .site_history import load,csv_rows,MAX_WINDOW,METHOD,data_revision
    from flask import Response
    start,end=checked_utc("start"),checked_utc("end")
    fmt=request.args.get("format","json")
    expected_revision=request.args.get("data_revision")
    if (fmt not in ("json","csv") or not start<end<=start+MAX_WINDOW
            or (expected_revision is not None and (fmt!="csv" or not re.fullmatch("[a-f0-9]{64}",expected_revision)))):
        abort(400,description="Спільна історія: до 25 годин, JSON або CSV")
    try:
        report=load(open_db,parallel_registered_devices(),start,end,use_materialized=True)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Site history unavailable")
        return jsonify({"state":"unavailable","method":METHOD,"reason":"archive_read_or_budget_unavailable","scenarios":{}})
    if report.get("scenarios"):
        report["data_revision"]=data_revision(report)
    if fmt=="csv":
        if not report.get("scenarios"):
            return jsonify(serialize(report)),409
        if expected_revision is not None and expected_revision!=report["data_revision"]:
            return jsonify({"state":"revision_changed","reason":"archive_changed_since_graph","data_revision":report["data_revision"]}),409
        return Response(csv_rows(report),mimetype="text/csv",
                        headers={"Content-Disposition":"attachment; filename=rakurs-site-history.csv","Cache-Control":"no-store",
                                 "X-RAKURS-Data-Revision":report["data_revision"]})
    return jsonify(serialize({"data_source":"mysql",**report}))

def parallel_gen_history():
    from .app import (
        LOGGER, checked_key, checked_utc, open_db, parallel_registered_devices, serialize,
    )
    from .gen_history import load_history, FIELDS, MAX_WINDOW
    key=checked_key()
    start,end=checked_utc("start"),checked_utc("end")
    if key not in FIELDS or not start < end <= start+MAX_WINDOW:
        abort(400,description="GEN: показник та період до 25 годин")
    try:
        report=load_history(open_db,parallel_registered_devices(),key,start,end)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
        LOGGER.warning("GEN history unavailable")
        report={"state":"unavailable","reason":"archive_read_or_budget_unavailable","devices":[],"buckets":[]}
    return jsonify(serialize({"data_source":"mysql",**report}))

def parallel_mppt_yield():
    """Opt-in strict DC power integral; independent of forecast and chart samples."""
    from .app import (
        LOGGER, energy_profile_request, open_db, parallel_registered_devices, profile_bounds,
        serialize,
    )
    from .energy_net_analytics import load_mppt_yield, MPPT_YIELD_METHOD
    from .pv_profile import load_topology
    day,period=energy_profile_request()
    if period!="day" or day.year<2025:
        abort(400,description="MPPT: питомий виробіток за одну добу від 2025 року")
    buckets=profile_bounds(day,"day")
    base={"data_source":"mysql","date":day.date().isoformat(),"method":MPPT_YIELD_METHOD,
          "estimated":True,"physical_energy_verified":False,"physical_topology_verified":False,
          "counter_energy":False,"forecast_energy":False}
    try:
        topology=load_topology()
        if topology is None:
            return jsonify({**base,"state":"unavailable","reason":"pv_topology_missing","trackers":[]})
        report=load_mppt_yield(open_db,parallel_registered_devices(),topology,buckets[0][0],buckets[-1][1])
        return jsonify(serialize({**base,**report}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
        LOGGER.warning("MPPT yield unavailable")
        return jsonify({**base,"state":"unavailable","reason":"archive_read_or_budget_unavailable","trackers":[]})

def parallel_mppt_history():
    from .app import (
        LOGGER, archive_signal_evidence, checked_utc, open_db, parallel_registered_devices,
        serialize,
    )
    from .mppt_history import load_history, MAX_WINDOW
    from .pv_profile import public_profile
    start, end = checked_utc("start"), checked_utc("end")
    if not start < end <= start + MAX_WINDOW:
        abort(400, description="MPPT: період до 25 годин")
    try:
        topology = public_profile()["topology"]
        if topology.get("state") != "configured":
            return jsonify({"data_source":"mysql","state":"unavailable","reason":"pv_topology_missing","trackers":[],"buckets":[]})
        report = load_history(open_db, parallel_registered_devices(), topology, start, end, archive_signal_evidence)
    except (pymysql.MySQLError, ValueError, TimeoutError, ArithmeticError, KeyError, TypeError, OSError):
        LOGGER.warning("MPPT history unavailable")
        report = {"state":"unavailable","reason":"archive_read_or_budget_unavailable","trackers":[],"buckets":[]}
    return jsonify(serialize({"data_source":"mysql",**report}))

def parallel_archive_frame():
    """Exact by default; opt-in bounded prior samples retain measured timestamps."""
    from .app import (
        GEN_OVERVIEW_KEYS, LOGGER, OVERVIEW_GRID_KEYS, PARALLEL_SIGNAL_KEYS,
        archive_signal_evidence, checked_utc, datetime, parallel_registered_devices, rows,
        serialize,
    )
    at = checked_utc("at")
    mode=request.args.get("mode","exact")
    if mode not in ("exact","prior"):
        abort(400, description="Некоректний режим кадру")
    devices = parallel_registered_devices()
    output = [{"device_key":d["device_key"],"slot_no":d["slot_no"],"values":{}} for d in devices]
    keys = PARALLEL_SIGNAL_KEYS
    mppt_keys = tuple(f"pv{n}_{field}" for n in (1, 2) for field in ("power", "voltage", "current"))
    if request.args.get("group") == "mppt":
        keys = mppt_keys
    elif request.args.get("group") == "overview":
        keys = (*keys, *mppt_keys, *GEN_OVERVIEW_KEYS, *OVERVIEW_GRID_KEYS)
    if devices:
        ids = tuple(d["id"] for d in devices)
        if mode=="prior":
            # Each branch is an independent bounded index lookup. Avoid the
            # correlated scalar subquery: production MySQL returned an older
            # row despite an exact sample at the cursor. One round trip, at
            # most 2 x len(keys) results, no window scan or interpolation.
            keys=tuple(dict.fromkeys(keys))
            catalog=rows("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+
                         ",".join(["%s"]*len(keys))+")",keys)
            lookup={r["signal_key"]:r["id"] for r in catalog}
            pairs=[(device_id,lookup[key]) for device_id in ids for key in keys if key in lookup]
            # Numeric PK seeks, as in parallel_latest_batch. Resolve the
            # latest row first, including NULL/bad quality, then annotate
            # its original evidence. Never search backwards for a good row.
            branch_sql=(
                "(SELECT x.device_id,x.signal_id,x.value_decimal,x.quality,"
                "x.observed_at_utc,x.ingest_source FROM rakurs_samples x "
                "FORCE INDEX (PRIMARY) WHERE x.device_id=%s AND x.signal_id=%s "
                "AND x.observed_at_utc BETWEEN %s AND %s "
                "ORDER BY x.observed_at_utc DESC LIMIT 1)")
            lower=at-timedelta(seconds=90)
            params=tuple(v for device_id,signal_id in pairs for v in (device_id,signal_id,lower,at))
            cursor_sql=("SELECT x.*,s.signal_key,s.unit FROM ("+
                        " UNION ALL ".join(branch_sql for _ in pairs)+
                        ") AS x STRAIGHT_JOIN rakurs_signals s ON s.id=x.signal_id")
            samples=rows(archive_signal_evidence(cursor_sql),params) if pairs else []
        else:
            samples = rows(
            archive_signal_evidence("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.value_decimal,m.quality,m.observed_at_utc,m.ingest_source "
            "FROM rakurs_samples AS m JOIN rakurs_signals AS s ON s.id=m.signal_id "
            "WHERE m.device_id IN ("+",".join(["%s"]*len(ids))+") "
            "AND m.observed_at_utc=%s AND s.signal_key IN ("+
            ",".join(["%s"]*len(keys))+")"),
            ids+(at,)+keys)
        by_id = {d["id"]:item for d,item in zip(devices,output)}
        for sample in samples:
            item = by_id.get(sample["device_id"])
            if item is not None:
                if mode=="prior":
                    stamp=sample["observed_at_utc"]
                    if not isinstance(stamp,datetime) or not at-timedelta(seconds=90)<=stamp<=at:
                        continue
                    sample["cursor_lag_us"]=(at-stamp)//timedelta(microseconds=1)
                sample.pop("signal_id",None)
                item["values"][sample["signal_key"]] = sample
    if request.args.get("group") == "overview":
        from .gen_history import archive_frame, FIELDS
        # Do not fall back to unverified signal rows for GEN, including
        # field-only channels with no registered signal ID.
        for item in output:
            for key in FIELDS:
                item["values"].pop(key,None)
        try:
            reports=archive_frame(rows,devices,at,mode)
            for item in output:
                item["values"].update(reports.get(item["slot_no"],{}))
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
            LOGGER.warning("GEN archive frame unavailable")
    return jsonify(serialize({"data_source":"mysql","at":at,"devices":output,
                              "aggregate_verified":False,"frame_mode":mode}))

def parallel_snapshot():
    from .app import (
        LOGGER, annotate_freshness, cached_read, datetime, describe_topology,
        parallel_latest_batch, parallel_registered_devices, physical_metadata_reports,
        read_cache_ttl, rows, serialize, timed_stage,
    )
    devices = parallel_registered_devices()
    output = describe_topology(devices)["devices"]
    by_key = {d["device_key"]:dict(d, values={}, telemetry_error=False) for d in output}
    # Registry membership is resolved fresh. Snapshot caching is opt-in;
    # cache unannotated rows and recalculate freshness on every response.
    snapshot_key = ("parallel_snapshot", tuple((d["id"], d["device_key"]) for d in devices))
    include_mppt = request.args.get("mppt") == "1"
    include_generator = request.args.get("generator") == "1"
    options = {**({"include_mppt": True} if include_mppt else {}), **({"include_generator": True} if include_generator else {})}
    if options:
        snapshot_key = (*snapshot_key, tuple(options))
    samples = timed_stage("snapshot_latest",cached_read,snapshot_key,
                          read_cache_ttl("RAKURS_SNAPSHOT_CACHE_SECONDS", 0),
                          lambda: parallel_latest_batch(devices, **options))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for sample in samples:
        device = by_key.get(sample["device_key"])
        if device is None:
            continue
        annotate_freshness(sample, now)
        device["values"].setdefault(sample["signal_key"], sample)
    if request.args.get("diagnostics") == "1":
        for registered in devices:
            device = by_key.get(registered["device_key"])
            if device is None:
                continue
            reports = physical_metadata_reports(
                registered["id"], {"inverter_alarm", "inverter_fault", "inverter_status"}
            )
            for key, sample in reports.items():
                annotate_freshness(sample, now)
                device["values"][key] = sample
    response={"data_source":"mysql","snapshot_api":1,
              "devices":list(by_key.values()),"aggregation_verified":False}
    # Opt-in on the existing authenticated endpoint, so existing consumers
    # and independent latest readings are not changed by this release.
    if request.args.get("paired")=="1":
        from .paired_snapshot import load_live_paired_snapshot, apply_coherent_core, unavailable
        include_site=request.args.get("site")=="1"
        try:
            response["paired_snapshot"]=timed_stage("snapshot_pair",load_live_paired_snapshot,
                rows,devices,**({"site_fields":True} if include_site else {}))
        except pymysql.MySQLError:
            LOGGER.warning("Paired snapshot read unavailable")
            response["paired_snapshot"]=unavailable("database_read_unavailable")
        apply_coherent_core(response["devices"], response["paired_snapshot"],
                            annotate_freshness, datetime.now(timezone.utc).replace(tzinfo=None))
        if include_site:
            from .site_measurement import build
            from .pv_profile import load_topology
            try:
                topology=load_topology()
            except (OSError,ValueError,TypeError,KeyError):
                topology=None
            response["site_measurement"]=timed_stage("snapshot_site",build,response["paired_snapshot"],topology)
            from .archive_integrity import grid_observation
            for device in response["site_measurement"].get("devices",[]):
                device["grid_observation"] = grid_observation(device)
    return jsonify(serialize(response))

def parallel_device_latest():
    from .app import (
        annotate_freshness, datetime, parallel_latest_batch, parallel_selected_device,
        serialize,
    )
    selected = parallel_selected_device()
    options = {**({"include_mppt": True} if request.args.get("mppt")=="1" else {}), **({"include_generator": True} if request.args.get("generator")=="1" else {})}
    samples = parallel_latest_batch([selected], **options)
    latest = {}
    for sample in samples:
        latest.setdefault(sample["signal_key"], sample)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    for sample in latest.values():
        annotate_freshness(sample, now_utc)
    return jsonify({
        "data_source": "mysql", 
        "device_key": selected["device_key"],
        "values": serialize(latest),
        "total_values": None,
        "shared_battery_soc": None,
        "aggregation_verified": False,
    })

def parallel_device_events():
    from .app import parallel_selected_device, rows, serialize
    selected = parallel_selected_device()
    entries = rows(
        "SELECT e.observed_at_utc, e.severity, e.event_code, e.message, "
        "e.source, d.device_key "
        "FROM rakurs_device_events AS e "
        "JOIN rakurs_devices AS d ON d.id=e.device_id "
        "WHERE e.device_id=%s ORDER BY e.observed_at_utc DESC LIMIT 50",
        (selected["id"],),
    )
    return jsonify({
        "data_source": "mysql", "device_key": selected["device_key"],
        "events": serialize(entries),
    })

def parallel_device_history():
    from .app import (
        FIELD_HISTORY_KEYS, MAX_HISTORY, PARALLEL_SIGNAL_KEYS, chart_payload, checked_key,
        datetime, device_archive_end, field_history_payload, parallel_selected_device, rows,
        serialize,
    )
    selected = parallel_selected_device()
    key = checked_key()
    if key not in PARALLEL_SIGNAL_KEYS and key not in FIELD_HISTORY_KEYS:
        abort(400, description="Непідтверджений сигнал профілю")
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        abort(400, description="Некоректний проміжок часу")
    if not 1 <= hours <= 168:
        abort(400, description="Доступно 1–168 годин")
    anchor = request.args.get("anchor","now")
    if anchor not in {"now","latest"}:
        abort(400,description="Некоректний період")
    if key in FIELD_HISTORY_KEYS:
        end=device_archive_end(selected["id"]) if anchor=="latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","hours":hours,
                        **field_history_payload(selected,key,end-timedelta(hours=hours) if end else None,end,
                                                auto=request.args.get("resolution")=="auto")})
    if request.args.get("resolution") == "auto":
        end = device_archive_end(selected["id"]) if anchor == "latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","device_key":selected["device_key"],"signal_key":key,
                        "hours":hours,"aggregation_verified":False,
                        **chart_payload(selected["id"],key,end-timedelta(hours=hours) if end else None,end)})
    cutoff = "%s" if anchor == "latest" else "UTC_TIMESTAMP(6)"
    end = device_archive_end(selected["id"]) if anchor == "latest" else None
    cutoff_args = (end,) if anchor == "latest" else ()
    data = rows(
        "SELECT m.observed_at_utc, m.value_decimal, m.quality, s.unit, m.ingest_source "
        "FROM rakurs_samples AS m FORCE INDEX (PRIMARY) "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        ""
        "AND m.observed_at_utc >= " + cutoff + " - INTERVAL %s HOUR "
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (selected["id"], key) + cutoff_args + (hours, MAX_HISTORY + 1),
    )
    truncated = len(data) > MAX_HISTORY
    points = data[:MAX_HISTORY]
    points.reverse()
    return jsonify({
        "data_source": "mysql", "device_key": selected["device_key"],
        "signal_key": key, "hours": hours,
        "points": serialize(points), "truncated": truncated,
        "aggregation_verified": False,
    })

def parallel_live_health():
    """Observation-only health: no connection/collector activity is inferred.

    A recent poll is evidence of archived communication, NOT proof that a
    continuously running collector process is healthy.
    """
    from .app import (
        datetime, latest_physical_read, one, parallel_registered_devices, raw_capture_health,
        serialize,
    )
    devices = parallel_registered_devices()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    entries = []
    for device in devices:
        last = one(
            "SELECT observed_at_utc,finished_at_utc,status,quality,"
            "response_count,exception_count,transport,slave_id,poll_uid,ingest_source,request_count "
            "FROM rakurs_modbus_poll_runs "
            "WHERE device_id=%s AND ingest_source='rakurs_poll_worker' "
            "ORDER BY observed_at_utc DESC,id DESC LIMIT 1",
            (device["id"],),
        )
        age = None
        freshness = "no_data"
        if last and isinstance(last.get("observed_at_utc"), datetime):
            observed = last["observed_at_utc"]
            if observed.tzinfo is not None:
                observed = observed.astimezone(timezone.utc).replace(tzinfo=None)
            age = (now - observed).total_seconds()
            freshness = ("invalid_time" if age < -60 else
                         "recent" if age <= 120 else
                         "delayed" if age <= 600 else "stale")
        entries.append({
            "device_key": device["device_key"],
            "slot_no": device.get("slot_no"),
            "member_verified": bool(device.get("member_verified")),
            "transport_verified": bool(device.get("transport_verified")),
            "age_seconds": max(0, int(age)) if age is not None else None,
            "freshness_state": freshness,
            "last_poll": serialize(last),
            "raw_capture": raw_capture_health(device,last),
            "physical_read": latest_physical_read(device,now),
            "collector_process_confirmed": False,
        })
    return jsonify({
        "data_source": "mysql", "expected_inverters": 2,
         "collector_process_confirmed": False,
        "devices": entries, "shared_battery_soc_verified": False,
        "warning": "Recent polls do not confirm collector process health; "
                   "no physical Master/Slave or BMS source is inferred.",
    })

def parallel_candidate_review():
    from .app import archived_candidate_review, parallel_selected_device, serialize
    selected=parallel_selected_device()
    cycle_id=request.args.get("cycle_id","")
    try:
        result=archived_candidate_review(selected,cycle_id)
    except ValueError:
        abort(400,description="Некоректний або непідтверджений цикл Modbus")
    return jsonify(serialize(result or {"capture_state":"not_found",
                    "profile_verified":False,"live_ingest_allowed":False,"database_writes":0}))

def parallel_wide_review():
    """Authenticated read-only archive evidence; never a live reading.

    Match the existing raw register and frame readers. Both established
    account roles may inspect the commissioned pair; no control permission
    is granted. Unknown or absent roles fail closed before any evidence read.
    """
    from .app import LOGGER, serialize, timed_stage
    if (g.get("rakurs_user") or {}).get("role") not in ("viewer","admin"):
        abort(403,description="Інженерний перегляд потребує авторизованого доступу")
    from .paired_snapshot import wide_cycle_report,WIDE_REVIEW_UID
    cycle=request.args.get("cycle")
    if (len(request.args.getlist("cycle"))>1 or
            set(request.args)-{"cycle"} or
            (cycle is not None and not WIDE_REVIEW_UID.fullmatch(cycle))):
        abort(400,description="Некоректний ідентифікатор завершеного циклу")
    from . import app as shared_app
    try:
        result=timed_stage("wide_review",wide_cycle_report,shared_app,
                           cycle,archived=cycle is not None)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,TypeError,KeyError):
        LOGGER.warning("Wide review unavailable or invalid evidence")
        result={"state":"PARTIAL","reason":"archive_read_or_evidence_unavailable",
                "cycle":cycle}
    return jsonify(serialize(result))

def parallel_live_polls():
    from .app import one, parallel_page_options, parallel_selected_device, rows, serialize
    selected = parallel_selected_device()
    offset, limit = parallel_page_options(100)
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_poll_runs "
        "WHERE device_id=%s ", (selected["id"],),
    )
    polls = rows(
        "SELECT poll_uid,observed_at_utc,finished_at_utc,status,quality,"
        "transport,slave_id,request_count,response_count,exception_count "
        "FROM rakurs_modbus_poll_runs "
        "WHERE device_id=%s "
        "ORDER BY observed_at_utc DESC,id DESC LIMIT %s OFFSET %s",
        (selected["id"], limit, offset),
    )
    return jsonify({
        "data_source":"mysql",
        "device_key":selected["device_key"],"offset":offset,"limit":limit,
        "total":total["n"] if total else 0,"polls":serialize(polls),
    })

def parallel_raw_latest():
    from .app import latest_raw_register_rows, parallel_selected_device, serialize
    from .full_register_scan import catalog_addresses
    selected=parallel_selected_device()
    values=latest_raw_register_rows(selected["id"])
    planned=catalog_addresses()
    found={r["register_address"] for r in values if r["register_address"] in planned}
    return jsonify({"device_key":selected["device_key"],"total":len(values),
                    "catalog_addresses":len(planned),"observed_addresses":len(found),
                    "raw_registers":serialize(values)})

def parallel_live_raw():
    from .app import one, parallel_live_poll, parallel_page_options, rows, serialize
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(500)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"raw_registers":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_register_samples "
        "WHERE device_id=%s AND poll_id=%s ",
        (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT frame_id,observed_at_utc,function_code,register_address,"
        "raw_uint16,quality,ingest_source "
        "FROM rakurs_modbus_register_samples "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY frame_id,register_address LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,
                    "raw_registers":serialize(records)})

def parallel_live_bits():
    from .app import one, parallel_live_poll, parallel_page_options, rows, serialize
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(500)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"bits":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_bit_samples "
        "WHERE device_id=%s AND poll_id=%s ",
        (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT frame_id,observed_at_utc,function_code,bit_address,"
        "bit_value,quality,ingest_source FROM rakurs_modbus_bit_samples "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY frame_id,bit_address LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,"bits":serialize(records)})

def parallel_live_frames():
    from .app import one, parallel_live_poll, parallel_page_options, rows, serialize
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(100)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"frames":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_frames "
        "WHERE device_id=%s AND poll_id=%s", (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT sequence_no,captured_at_utc,function_code,start_address,"
        "requested_count,status,exception_code,error_code,"
        "HEX(request_bytes) AS request_hex,HEX(response_bytes) AS response_hex "
        "FROM rakurs_modbus_frames "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY sequence_no LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,"frames":serialize(records)})

def parallel_device_modbus():
    from .app import modbus_inventory_response, parallel_selected_device
    device = parallel_selected_device()
    return modbus_inventory_response(device,device["id"])


blueprint.add_url_rule(
    "/api/v1/parallel/comparison",
    endpoint="parallel_comparison",
    view_func=parallel_comparison,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/inverter-analytics",
    endpoint="inverter_analytics",
    view_func=inverter_analytics,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/anomalies",
    endpoint="parallel_anomalies",
    view_func=parallel_anomalies,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel",
    endpoint="parallel_topology",
    view_func=parallel_topology,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/site-rollup",
    endpoint="parallel_site_rollup",
    view_func=parallel_site_rollup,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/site-history",
    endpoint="parallel_site_history",
    view_func=parallel_site_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/gen-history",
    endpoint="parallel_gen_history",
    view_func=parallel_gen_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/mppt-yield",
    endpoint="parallel_mppt_yield",
    view_func=parallel_mppt_yield,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/mppt-history",
    endpoint="parallel_mppt_history",
    view_func=parallel_mppt_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/frame",
    endpoint="parallel_archive_frame",
    view_func=parallel_archive_frame,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/snapshot",
    endpoint="parallel_snapshot",
    view_func=parallel_snapshot,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/latest",
    endpoint="parallel_device_latest",
    view_func=parallel_device_latest,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/events",
    endpoint="parallel_device_events",
    view_func=parallel_device_events,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/history",
    endpoint="parallel_device_history",
    view_func=parallel_device_history,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/health",
    endpoint="parallel_live_health",
    view_func=parallel_live_health,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/candidate-review",
    endpoint="parallel_candidate_review",
    view_func=parallel_candidate_review,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/wide-review",
    endpoint="parallel_wide_review",
    view_func=parallel_wide_review,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/polls",
    endpoint="parallel_live_polls",
    view_func=parallel_live_polls,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/raw-latest",
    endpoint="parallel_raw_latest",
    view_func=parallel_raw_latest,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/raw",
    endpoint="parallel_live_raw",
    view_func=parallel_live_raw,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/bits",
    endpoint="parallel_live_bits",
    view_func=parallel_live_bits,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/frames",
    endpoint="parallel_live_frames",
    view_func=parallel_live_frames,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/parallel/modbus-fields",
    endpoint="parallel_device_modbus",
    view_func=parallel_device_modbus,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
