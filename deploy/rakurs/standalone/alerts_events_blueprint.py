"""Blueprint registration for the alerts/events HTTP surface.

The first migration slice deliberately delegates to the existing handlers.
This keeps SQL, validation, response schemas, and instrumentation unchanged
while moving route ownership out of app.py.
"""
from flask import Blueprint, abort, jsonify, request
from datetime import datetime
import re

def timeline_rules():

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

_LOCAL_HANDLERS = {
    "timeline_rules": timeline_rules,
    "alerts": alerts,
    "operational_incidents": operational_incidents,
    "channel_incidents": channel_incidents,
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
