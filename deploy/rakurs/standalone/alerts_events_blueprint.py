"""Blueprint registration for the alerts/events HTTP surface.

This Blueprint owns the alerts and events routes. The temporary
`standalone.app.events` compatibility delegate remains for direct tests that
still import the old module entry point. It must pass positional and keyword
arguments through unchanged and return the Blueprint handler's result
unchanged.

TODO (post-route-migration cleanup): after direct tests import `events` from
this module, remove the `standalone.app.events` delegate and its compatibility
contract test in `tests/test_rakurs_events_compat.py`.
"""
from flask import Blueprint, abort, jsonify, request
from datetime import datetime
import re

def timeline_rules():
    from .alert_monitor import load_rules
    return jsonify({"rules": list(load_rules().values())})

def alerts():
    from .alert_monitor import public_status
    return jsonify(public_status())

def operational_incidents():
    import sqlite3
    from .alert_monitor import incident_history
    from . import app as legacy_app

    def number(name):
        raw = request.args.get(name)
        if raw is None:
            return None
        if not re.fullmatch(r"[0-9]{1,19}", raw):
            abort(400, description="Некоректний курсор інцидентів")
        return int(raw)

    try:
        return jsonify(incident_history(
            snapshot=number("snapshot"),
            before=number("before"),
            kind=request.args.get("kind", ""),
            search=request.args.get("q", "").strip(),
            limit=number("limit") if "limit" in request.args else 50,
        ))
    except ValueError:
        abort(400, description="Некоректні параметри журналу інцидентів")
    except (OSError, sqlite3.Error, TypeError, KeyError):
        legacy_app.LOGGER.warning("Operational incident journal unavailable")
        return jsonify({"state": "unavailable", "events": []}), 503


def channel_incidents():
    import pymysql
    from .archive_integrity import channel_day
    from . import app as legacy_app

    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу для аналізу опитувань")
    try:
        report = channel_day(
            legacy_app.conn(),
            legacy_app.parallel_registered_devices(),
            day,
        )
        return jsonify(legacy_app.serialize({"data_source": "mysql", **report}))
    except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError):
        legacy_app.LOGGER.warning("Channel incident journal unavailable")
        return jsonify({"state": "unavailable", "reason": "archive_read_or_budget_unavailable"})


blueprint = Blueprint("alerts_events", __name__)

def events():
    from . import app as legacy_app

    offset, limit = legacy_app.parallel_page_options(100)
    severity = request.args.get("severity", "")
    if severity not in {"", "info", "warning", "critical"}:
        abort(400, description="Некоректний рівень події")
    device = request.args.get("device", "")
    if device and not legacy_app.KEY_RE.fullmatch(device):
        abort(400, description="Некоректний пристрій")
    cursor_mode = request.args.get("method") == "keyset-v1"
    if cursor_mode and offset:
        abort(400, description="Курсорна пагінація не використовує OFFSET")
    search = request.args.get("q", "").strip()
    if len(search) > 120 or any(ord(c) < 32 for c in search):
        abort(400, description="Некоректний пошук подій")
    filters, args = [], []
    if search:
        literal = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        filters.append("(e.message LIKE %s ESCAPE '!' OR e.event_code LIKE %s ESCAPE '!')")
        args.extend((literal, literal))
    if device:
        filters.append("d.device_key=%s")
        args.append(device)
    if severity:
        levels = {"critical": ("error", "critical", "alarm"),
                  "warning": ("warning", "warn"),
                  "info": ("info",)}[severity]
        filters.append("LOWER(e.severity) IN (" + ",".join(["%s"] * len(levels)) + ")")
        args.extend(levels)
    if request.args.get("start"):
        filters.append("e.observed_at_utc >= %s")
        args.append(legacy_app.checked_utc("start"))
    if request.args.get("end"):
        filters.append("e.observed_at_utc <= %s")
        args.append(legacy_app.checked_utc("end"))
    if cursor_mode:
        def unsigned(name, minimum):
            raw = request.args.get(name, "")
            if (not re.fullmatch(r"[0-9]{1,20}", raw)
                    or not minimum <= int(raw) <= 18446744073709551615):
                abort(400, description="Некоректний курсор подій")
            return int(raw)

        has_snapshot = "snapshot" in request.args
        has_id = "before_id" in request.args
        has_time = "before_at" in request.args
        if has_id != has_time or (has_id and not has_snapshot):
            abort(400, description="Неповний курсор подій")
        snapshot = (
            unsigned("snapshot", 0)
            if has_snapshot
            else int(legacy_app.one(
                "SELECT COALESCE(MAX(id),0) AS id FROM rakurs_device_events"
            )["id"])
        )
        filters.append("e.id <= %s")
        args.append(snapshot)
        if has_id:
            before_id = unsigned("before_id", 1)
            if before_id > snapshot:
                abort(400, description="Курсор поза межами вибірки")
            before = legacy_app.checked_utc("before_at")
            filters.append(
                "(e.observed_at_utc < %s OR "
                "(e.observed_at_utc = %s AND e.id < %s))"
            )
            args.extend((before, before, before_id))
        where = "WHERE " + " AND ".join(filters) + " "
        result = legacy_app.rows(
            "SELECT /*+ MAX_EXECUTION_TIME(3500) */ "
            "e.id,e.observed_at_utc,e.severity,e.event_code,e.message,d.device_key "
            "FROM rakurs_device_events AS e "
            "JOIN rakurs_devices AS d ON d.id=e.device_id "
            + where
            + "ORDER BY e.observed_at_utc DESC,e.id DESC LIMIT %s",
            tuple(args) + (limit + 1,),
        )
        items = [dict(row, id=str(row["id"])) for row in result[:limit]]
        more = len(result) > limit
        next_cursor = (
            {"before_at": items[-1]["observed_at_utc"],
             "before_id": items[-1]["id"]}
            if more else None
        )
        return jsonify(legacy_app.serialize(dict(
            data_source="mysql",
            method="keyset-v1",
            events=items,
            snapshot=str(snapshot),
            limit=limit,
            has_more=more,
            next_cursor=next_cursor,
        )))

    where = "WHERE " + " AND ".join(filters) + " " if filters else ""
    result = legacy_app.rows(
        "SELECT e.observed_at_utc,e.severity,e.event_code,e.message,"
        "d.device_key FROM rakurs_device_events AS e "
        "JOIN rakurs_devices AS d ON d.id=e.device_id "
        + where
        + "ORDER BY e.observed_at_utc DESC,e.id DESC LIMIT %s OFFSET %s",
        tuple(args) + (limit + 1, offset),
    )
    return jsonify({
        "data_source": "mysql",
        "events": legacy_app.serialize(result[:limit]),
        "limit": limit,
        "offset": offset,
        "has_more": len(result) > limit,
    })


_LOCAL_HANDLERS = {
    "timeline_rules": timeline_rules,
    "alerts": alerts,
    "operational_incidents": operational_incidents,
    "channel_incidents": channel_incidents,
    "events": events,
}

_ROUTES = (
    ("/api/v1/alerts/timeline-rules", "timeline_rules"),
    ("/api/v1/alerts", "alerts"),
    ("/api/v1/alerts/incidents", "operational_incidents"),
    ("/api/v1/alerts/channels", "channel_incidents"),
    ("/api/v1/events", "events"),
)


def _legacy_handler(name):
    def dispatch(*args, **kwargs):
        from . import app as legacy_app
        return getattr(legacy_app, name)(*args, **kwargs)

    dispatch.__name__ = name
    dispatch.__doc__ = f"Compatibility dispatch for {name}."
    return dispatch


def _handler(name):
    return _LOCAL_HANDLERS.get(name) or _legacy_handler(name)

for _path, _endpoint in _ROUTES:
    blueprint.add_url_rule(
        _path,
        endpoint=_endpoint,
        view_func=_handler(_endpoint),
        methods=["GET"],
    )


def register(app):
    app.register_blueprint(blueprint)
